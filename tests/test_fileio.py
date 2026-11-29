import csv
from pathlib import Path
import tempfile
import unittest

from Patient import Patient, PatientStatus
from mcc_ui.engine import PATIENT_FIELDS, RowResult, StatusMapping, decision_trace, export_records
from mcc_ui.fileio import (
    read_datatypes, read_results, read_rules, resolve_datatypes, resolve_rules,
    save_datatypes, save_results, save_rules,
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

    def test_results_reject_duplicate_identities_and_malformed_values(self):
        path = self.root / "bad.csv"
        for source in ("source_row,stage_type\n1,Clinical\n1,Clinical\n",
                       "stage_type,n1\nClinical,banana\n", "unrelated\nvalue\n"):
            with self.subTest(source=source):
                path.write_text(source, encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_results(path)


if __name__ == "__main__":
    unittest.main()
