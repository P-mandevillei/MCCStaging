import csv
import json
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from Patient import Patient, PatientStatus
from mcc_ui.engine import (
    PATIENT_FIELDS, RowResult, StatusMapping, convert_column, decision_trace, export_frame, export_records, read_csv, stage_rows,
)
from mcc_ui.fileio import (
    ANALYSIS_FILES, read_analysis, read_datatypes, read_results, read_rules, resolve_datatypes, resolve_rules,
    save_analysis, save_datatypes, save_results, save_rules,
)


class FileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_datatypes_round_trip_missing_columns_and_validation(self):
        path = self.root / "types.json"
        values = {"patient's size": "Number", "old column": "Text"}
        save_datatypes(path, values)
        self.assertEqual(read_datatypes(path), values)
        selected, warnings = resolve_datatypes(read_datatypes(path), ["patient's size", "new column"])
        self.assertEqual(selected, {"patient's size": "Number", "new column": "Auto"})
        self.assertIn("old column", warnings[0])
        path.write_text('{"size": "invalid"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            read_datatypes(path)

    def test_expression_rules_round_trip_partial_profile_and_missing_columns(self):
        path = self.root / "rules.py"
        mappings = {"primary_size": "col[\"patient's size\"]", "has_dist_met": "status.NO"}
        save_rules(path, mappings, StatusMapping(missing=-2))
        profile = read_rules(path)
        self.assertEqual(profile.mappings, mappings)
        self.assertEqual(profile.status_mapping.missing, -2)
        resolved, warnings = resolve_rules(profile, ["other column"])
        self.assertEqual(resolved["primary_size"], "status.UNKNOWN")
        self.assertEqual(resolved["has_dist_met"], "status.NO")
        self.assertEqual(resolved["deep_penetration"], "")
        self.assertIn("patient's size", warnings[0])
        path.write_text('MAPPINGS = {"primary_size": "open(\'file\')"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            read_rules(path)

    def test_cast_helpers_in_imported_rules_are_not_mistaken_for_column_names(self):
        path = self.root / "guarded.py"
        mappings = {"primary_size": "float(size) if is_number(size) else status.UNKNOWN",
                    "has_dist_met": "is_bool(flag) and is_text(flag) and is_int(count)"}
        save_rules(path, mappings)
        resolved, warnings = resolve_rules(read_rules(path), ["size", "flag", "count"])
        self.assertFalse(warnings)
        self.assertEqual(resolved["primary_size"], mappings["primary_size"])
        self.assertEqual(resolved["has_dist_met"], mappings["has_dist_met"])

    def test_full_script_preserves_functions_and_standard_library_imports(self):
        source = '''import math

def clean(value):
    return round(float(value), 2)

def primary_size(row):
    if is_missing(row["size"]):
        return status.UNKNOWN
    return clean(row["size"])

def map_patient(row):
    result = {}
    for name in ("has_dist_met", "has_known_primary"):
        result[name] = row[name]
    return result
'''
        path = self.root / "script.py"
        save_rules(path, {}, StatusMapping(missing=-2), source)
        profile = read_rules(path)
        self.assertIn(source.strip(), profile.source)
        self.assertEqual(profile.status_mapping.missing, -2)
        _, warnings = resolve_rules(profile, ["has_known_primary"])
        self.assertIn("size", warnings[0])
        bad = self.root / "external.py"
        bad.write_text("import pandas\ndef primary_size(row):\n    return 2\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "standard-library"):
            read_rules(bad)

    def test_mapping_import_does_not_execute_module_statements(self):
        path = self.root / "script.py"
        marker = self.root / "marker.txt"
        path.write_text(f"open({str(marker)!r}, 'w').write('executed')\ndef primary_size(row):\n    return 2\n", encoding="utf-8")
        self.assertIsNotNone(read_rules(path).source)
        self.assertFalse(marker.exists())

    def test_results_round_trip_both_formats_with_failures_and_source_ids(self):
        nodes = [False] * 14
        visited, terminal = decision_trace(nodes)
        patient = Patient(**{name: PatientStatus(PatientStatus.UNKNOWN) for name in PATIENT_FIELDS})
        results = [RowResult(4, patient=patient, stage_type="Clinical", stage_number="I", outcome="OK",
                             nodes=nodes, visited=visited, terminal=terminal),
                   RowResult(7, error="Invalid values, including a comma\nand a newline"),
                   RowResult(9, outcome="SKIPPED"), RowResult(10, outcome="CANCELLED")]
        for detailed in (False, True):
            with self.subTest(detailed=detailed):
                path = self.root / "results.csv"
                save_results(path, results, detailed)
                imported = read_results(path)
                self.assertEqual([r.outcome for r in imported.results], ["OK", "ERROR", "SKIPPED", "CANCELLED"])
                self.assertEqual(imported.results[1].error, results[1].error)
                if detailed:
                    self.assertEqual(export_records(imported.results, True), export_records(results, True))
                    self.assertTrue(imported.has_source_rows)
                else:
                    self.assertEqual(imported.results[0].position, 0)
                    self.assertIsNone(imported.results[0].nodes)
                    self.assertFalse(imported.has_source_rows)

    def test_partial_result_columns_preserve_available_fields_and_unknowns(self):
        path = self.root / "partial.csv"
        path.write_text("source_row,stage_number,primary_size,n1,visited_nodes\n7,IV,3.2,1,n1\n", encoding="utf-8")
        imported = read_results(path)
        result = imported.results[0]
        self.assertEqual((result.position, result.stage_type, result.stage_number), (6, "", "IV"))
        self.assertTrue(result.patient.has_dist_met.is_unknown())
        self.assertEqual(result.patient.primary_size(), 3.2)
        self.assertEqual(result.nodes, [True] + [None] * 13)
        self.assertEqual(result.visited, [1])
        self.assertTrue(imported.warnings)
        save_results(path, imported.results, True)
        with path.open(newline="", encoding="utf-8") as stream:
            record = next(csv.DictReader(stream))
        self.assertEqual(record["n1"], "1")
        self.assertEqual(record["n2"], "")
        self.assertEqual(record["has_dist_met"], "-1")

    def test_detailed_results_preserve_integer_and_float_patient_types(self):
        values = {name: PatientStatus(PatientStatus.UNKNOWN) for name in PATIENT_FIELDS}
        values.update(slnb_pos=PatientStatus(0.0), primary_size=PatientStatus(2.0))
        results = [RowResult(0, patient=Patient(**values), stage_type="Clinical", stage_number="I", outcome="OK")]
        path = self.root / "results.csv"
        save_results(path, results, detailed=True)
        original = path.read_bytes()
        imported = read_results(path).results
        self.assertIsInstance(imported[0].patient.slnb_pos(), float)
        self.assertIsInstance(imported[0].patient.primary_size(), float)
        self.assertIsInstance(imported[0].patient.has_dist_met(), int)
        pd.testing.assert_frame_equal(export_frame(imported, True), export_frame(results, True))
        save_results(path, imported, detailed=True)
        self.assertEqual(path.read_bytes(), original)

    def test_results_reject_duplicate_identities_and_malformed_values(self):
        path = self.root / "bad.csv"
        for source in ("source_row,stage_type\n1,Clinical\n1,Clinical\n",
                       "stage_type,n1\nClinical,banana\n", "unrelated\nvalue\n"):
            with self.subTest(source=source):
                path.write_text(source, encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_results(path)

    def test_id_mapping_round_trip_in_expressions_and_scripts(self):
        path = self.root / "rules.py"
        mappings = {"id": "col['record']", "primary_size": "2"}
        for source in (None, "def primary_size(row):\n    return 2\n"):
            with self.subTest(script=source is not None):
                save_rules(path, mappings, source=source)
                profile = read_rules(path)
                self.assertEqual(profile.mappings["id"], mappings["id"])
                resolved, warnings = resolve_rules(profile, ["record"])
                self.assertEqual(resolved["id"], mappings["id"])
                self.assertFalse(warnings)
                resolved, warnings = resolve_rules(profile, [])
                self.assertEqual(resolved["id"], "")
                self.assertIn("row number", warnings[0])

    def test_ids_round_trip_in_both_result_formats_and_legacy_fallback(self):
        path = self.root / "results.csv"
        results = [RowResult(0, id="001", stage_type="Clinical", stage_number="I", outcome="OK"),
                   RowResult(1, id="patient-B", outcome="SKIPPED")]
        for detailed in (False, True):
            with self.subTest(detailed=detailed):
                save_results(path, results, detailed)
                imported = read_results(path)
                self.assertTrue(imported.has_ids)
                self.assertEqual([r.row_id for r in imported.results], ["001", "patient-B"])
        path.write_text("stage_type,stage_number\nClinical,I\nPathological,IV\n", encoding="utf-8")
        imported = read_results(path)
        self.assertFalse(imported.has_ids)
        self.assertEqual([r.row_id for r in imported.results], ["1", "2"])

    def make_analysis(self, path, source=None):
        raw = read_csv(str(Path(__file__).resolve().parents[1] / "examples" / "sample_patients.csv"))
        raw["record"] = pd.Series(["001", "002", "003", "004", "005"], dtype="string")
        datatypes = dict.fromkeys(raw.columns, "Auto")
        frame = pd.DataFrame({name: convert_column(raw[name], datatypes[name]) for name in raw.columns})
        mappings = {name: f"col[{name!r}]" for name in raw.columns if name in PATIENT_FIELDS}
        mappings["id"] = "col['record']"
        status = StatusMapping(missing=-2)
        results = stage_rows(frame, mappings, status, {1}, script=source, id_source=raw)
        save_analysis(path, raw, datatypes, mappings, results, status, source,
                      hidden_rows={1}, skip_hidden=True, selected_position=2)
        return raw, datatypes, mappings, status, results

    def test_analysis_folder_round_trip_is_portable_and_reproduces_results(self):
        original = self.root / "analysis"
        raw, datatypes, mappings, status, results = self.make_analysis(original)
        self.assertEqual({path.name for path in original.iterdir()}, set(ANALYSIS_FILES))
        moved = self.root / "moved analysis"
        original.rename(moved)
        analysis = read_analysis(moved)
        pd.testing.assert_frame_equal(analysis.raw, raw)
        self.assertEqual(analysis.datatypes, datatypes)
        self.assertEqual(analysis.rules.mappings["id"], mappings["id"])
        self.assertEqual(analysis.rules.status_mapping, status)
        self.assertEqual(analysis.hidden_rows, {1})
        self.assertTrue(analysis.skip_hidden)
        self.assertTrue(analysis.results_attached)
        self.assertEqual(analysis.selected_position, 2)
        self.assertEqual(export_records(analysis.results, True), export_records(results, True))
        rerun = stage_rows(analysis.frame, analysis.rules.mappings, analysis.rules.status_mapping,
                           analysis.hidden_rows, id_source=analysis.raw)
        self.assertEqual(export_records(rerun, True), export_records(results, True))

    def test_analysis_script_round_trip_does_not_execute_code_on_read(self):
        marker = self.root / "marker.txt"
        source = (f"with open({str(marker)!r}, 'w') as marker:\n    marker.write('executed')\n"
                  "def primary_size(row):\n    return row['primary_size']\n"
                  "def has_known_primary(row):\n    return row['has_known_primary']\n")
        folder = self.root / "script-analysis"
        *_, results = self.make_analysis(folder, source)
        marker.unlink()  # Staging above executes the script; reading must not.
        analysis = read_analysis(folder)
        self.assertFalse(marker.exists())
        self.assertIn(source.strip(), analysis.rules.source)
        self.assertEqual(analysis.rules.mappings["id"], "col['record']")
        self.assertEqual(export_records(analysis.results, True), export_records(results, True))

    def test_analysis_export_keeps_existing_folder_and_cleans_up_failure(self):
        folder = self.root / "analysis"
        raw, datatypes, mappings, status, results = self.make_analysis(folder)
        before = {path.name: path.read_bytes() for path in folder.iterdir()}
        with self.assertRaises(FileExistsError):
            save_analysis(folder, raw, datatypes, mappings, results, status)
        self.assertEqual({path.name: path.read_bytes() for path in folder.iterdir()}, before)
        destination = self.root / "invalid"
        with self.assertRaises(ValueError):
            save_analysis(destination, raw, datatypes, mappings, results, status, hidden_rows={999})
        self.assertFalse(destination.exists())
        self.assertFalse(list(self.root.glob(".mcc-analysis-*")))

    def test_analysis_preserves_results_that_are_separate_from_source(self):
        raw, datatypes, mappings, status, _ = self.make_analysis(self.root / "original")
        results = [RowResult(99, id="unrelated", stage_type="Clinical", stage_number="IV", outcome="OK")]
        folder = self.root / "detached"
        save_analysis(folder, raw, datatypes, mappings, results, status,
                      results_attached=False, skip_hidden=False)
        analysis = read_analysis(folder)
        self.assertFalse(analysis.results_attached)
        self.assertFalse(analysis.skip_hidden)
        self.assertEqual(analysis.results[0].position, 99)
        self.assertEqual(analysis.results[0].row_id, "unrelated")

    def test_analysis_rejects_incomplete_or_conflicting_files_and_invalid_settings(self):
        folder = self.root / "analysis"
        self.make_analysis(folder)
        staging = folder / "staging_results.csv"
        original = staging.read_bytes()
        staging.unlink()
        with self.assertRaisesRegex(ValueError, "missing.*staging_results"):
            read_analysis(folder)
        staging.write_bytes(original.replace(b"Clinical,I", b"Clinical,IV", 1))
        with self.assertRaisesRegex(ValueError, "do not match"):
            read_analysis(folder)
        staging.write_bytes(original)
        manifest = folder / "analysis.json"
        settings = json.loads(manifest.read_text(encoding="utf-8"))
        for key, value in (("version", 2), ("hidden_rows", [0]), ("skip_hidden", "yes"),
                           ("results_attached", 1), ("selected_source_row", 999)):
            with self.subTest(key=key):
                manifest.write_text(json.dumps({**settings, key: value}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_analysis(folder)


if __name__ == "__main__":
    unittest.main()
