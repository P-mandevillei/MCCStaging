import itertools
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from Patient import PatientStatus
from mcc_ui.engine import (
    PATIENT_FIELDS, Expression, InvalidValue, MappingProgram, StatusMapping, column_expression,
    compile_mappings, convert_column, decision_trace, export_frame,
    is_bool, is_int, is_number, is_text, patient_from_row, read_csv, stage_rows,
)


class DatatypeHelperTests(unittest.TestCase):
    def test_castability_not_existing_python_type(self):
        # Expected results are Integer, Number, Text, Boolean, respectively.
        cases = [
            ("2.34", (False, True, True, False)),
            ("2", (True, True, True, False)),
            ("2.0", (True, True, True, False)),
            (" -2e3 ", (True, True, True, False)),
            (" 1.0 ", (True, True, True, True)),
            (2.34, (False, True, True, False)),
            (2, (True, True, True, False)),
            (True, (True, True, True, True)),
            (False, (True, True, True, True)),
            (0, (True, True, True, True)),
            ("FALSE", (False, False, True, True)),
            (" yes ", (False, False, True, True)),
            ("hello", (False, False, True, False)),
            ("NaN", (False, False, True, False)),
            (float("inf"), (False, False, True, False)),
            (None, (False, False, False, False)),
            (pd.NA, (False, False, False, False)),
            (float("nan"), (False, False, False, False)),
            ("", (False, False, False, False)),
            ("  ", (False, False, False, False)),
            (InvalidValue("bad conversion"), (False, False, False, False)),
        ]
        for value, expected in cases:
            with self.subTest(value=repr(value)):
                actual = tuple(helper(value) for helper in (is_int, is_number, is_text, is_bool))
                self.assertEqual(actual, expected)
                self.assertTrue(all(type(result) is bool for result in actual))

    def test_conversion_failures_return_false(self):
        class Uncastable:
            def __float__(self):
                raise RuntimeError("cannot convert")
            def __str__(self):
                raise RuntimeError("cannot stringify")
        for helper in (is_int, is_number, is_text, is_bool):
            self.assertFalse(helper(Uncastable()))

    def test_helpers_in_expressions_guard_empty_and_invalid_values(self):
        for value in ("2.34", "bad", "", None, pd.NA, InvalidValue("bad column")):
            row = {"size": value}
            guarded = Expression("float(size) if is_number(size) else status.UNKNOWN", ("size",))
            self.assertEqual(guarded.evaluate(row), 2.34 if isinstance(value, str) and value == "2.34" else -1)
        for source in ("size", "bool(size)", "str(size)", "size == 2", "size + 1"):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "bad column"):
                Expression(source, ("size",)).evaluate({"size": InvalidValue("bad column")})
        self.assertTrue(Expression("is_number(col['is_number'])", ("is_number",)).evaluate({"is_number": "2.34"}))

    def test_helpers_available_in_full_python_scripts(self):
        source = '''def primary_size(row):
    value = row["size"]
    return float(value) if is_number(value) else status.UNKNOWN
def has_dist_met(row):
    return is_int(row["size"]) and is_text(row["size"]) and is_bool(row["flag"])
'''
        program = MappingProgram(source)
        patient, errors = program.patient({"size": "2.34", "flag": "yes"}, StatusMapping())
        self.assertFalse(errors)
        self.assertEqual(patient.primary_size(), 2.34)
        self.assertTrue(patient.has_dist_met.is_no())
        patient, errors = program.patient({"size": InvalidValue("bad column")}, StatusMapping())
        self.assertFalse(errors)
        self.assertTrue(patient.primary_size.is_unknown())
        self.assertTrue(patient.has_dist_met.is_no())


class MappingTests(unittest.TestCase):
    def test_cast_helpers_agree_with_column_datatypes(self):
        values = pd.Series(["2.34", "2.0", "yes", "FALSE", "hello", "", pd.NA], name="value", dtype=object)
        for helper, datatype in ((is_int, "Integer"), (is_number, "Number"), (is_text, "Text"), (is_bool, "Boolean")):
            converted = convert_column(values, datatype)
            for source, result in zip(values, converted):
                with self.subTest(datatype=datatype, value=repr(source)):
                    expected = not isinstance(result, InvalidValue) and not pd.isna(result)
                    self.assertEqual(helper(source), expected)

    def test_datatypes_preserve_missing_and_mark_invalid_cells(self):
        source = pd.Series(["1", "2.5", "bad", pd.NA, ""], name="size")
        numbers = convert_column(source, "Number")
        self.assertEqual(numbers.iloc[1], 2.5)
        self.assertIsInstance(numbers.iloc[2], InvalidValue)
        self.assertTrue(pd.isna(numbers.iloc[3]))
        self.assertTrue(pd.isna(numbers.iloc[4]))
        self.assertIsInstance(convert_column(source, "Integer").iloc[1], InvalidValue)
        booleans = convert_column(pd.Series(["yes", "false", "bad"]), "Boolean")
        self.assertEqual(booleans.iloc[:2].tolist(), [True, False])
        self.assertIsInstance(booleans.iloc[2], InvalidValue)

    def test_csv_keeps_source_text_and_leading_zeroes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.csv"
            path.write_text("id,value\n001,\n002,2\n")
            frame = read_csv(str(path))
            self.assertEqual(frame.iloc[0]["id"], "001")
            self.assertTrue(pd.isna(frame.iloc[0]["value"]))

    def test_boolean_and_missing_normalization(self):
        default = StatusMapping()
        for value, expected in [(True, 1), (np.bool_(False), 0), (None, -1),
                                (pd.NA, -1), (float("nan"), -1), ("", -1), (3.5, 3.5)]:
            self.assertEqual(default.normalize(value)(), expected)
        changed = StatusMapping(true=-2, false=-1, missing=0)
        self.assertEqual(changed.normalize(True)(), -2)
        self.assertEqual(changed.normalize(False)(), -1)
        self.assertEqual(changed.normalize(None)(), 0)
        self.assertEqual(changed.normalize(1)(), 1)  # Numeric status codes stay literal.
        for invalid in ["yes", float("inf"), -4, [], {}]:
            with self.assertRaises((ValueError, TypeError)):
                default.normalize(invalid)

    def test_drag_mapping_and_advanced_mapping_use_the_same_evaluator(self):
        row = pd.Series({"size cm": 3.4, "site": 18, "positive": True})
        basic = Expression(column_expression("size cm"), tuple(row.index))
        self.assertEqual(basic.evaluate(row), 3.4)
        advanced = Expression("status.NA if site in (18, 20) else col['size cm']", tuple(row.index))
        self.assertEqual(advanced.evaluate(row), -2)
        self.assertTrue(Expression("positive and col['size cm'] > 2", tuple(row.index)).evaluate(row))

    def test_missing_comparisons_and_guarded_conditions(self):
        row = pd.Series({"size": pd.NA})
        value = Expression("size > 2", ("size",)).evaluate(row)
        self.assertEqual(StatusMapping().normalize(value)(), -1)
        expression = Expression("status.NA if is_missing(size) else int(size)", ("size",))
        self.assertEqual(expression.evaluate(row), -2)

    def test_empty_cells_propagate_unknown_through_user_logic(self):
        sources = (
            "size", "col['size']", "int(size)", "float(size)", "bool(size)",
            "str(size)", "status.YES if size > 2 else status.NO", "not size",
            "size > 2 and other > 0", "other / size", "size // other", "other % size",
            "round(size, 1)", "abs(size)", "min(size, other)", "max(other, size)",
            "min(size)", "size in (1, 2)", "2 in (size,)", "size + 1", "-size",
        )
        for empty in (pd.NA, None, float("nan"), "", "  "):
            row = pd.Series({"size": empty, "other": 2}, dtype=object)
            for source in sources:
                with self.subTest(empty=repr(empty), source=source):
                    compiled, errors = compile_mappings({"primary_size": source}, row.index)
                    self.assertFalse(errors)
                    patient, errors = patient_from_row(row, compiled, StatusMapping())
                    self.assertFalse(errors)
                    self.assertTrue(patient.primary_size.is_unknown())

    def test_explicit_missing_rules_and_unused_branches_take_priority(self):
        row = pd.Series({"size": pd.NA, "other": 2}, dtype=object)
        cases = (
            ("status.NA if is_missing(size) else float(size)", -2),
            ("0 if is_missing(col['size']) else int(col['size'])", 0),
            ("status.YES if other > 0 else int(size)", 1),
            ("False and size", 0), ("True or size", 1), ("status.UNSET", -3),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                compiled, _ = compile_mappings({"primary_size": source}, row.index)
                patient, errors = patient_from_row(row, compiled, StatusMapping())
                self.assertFalse(errors)
                self.assertEqual(patient.primary_size(), expected)
        compiled, _ = compile_mappings({"primary_size": "int(size)"}, row.index)
        patient, errors = patient_from_row(row, compiled, StatusMapping(missing=-2))
        self.assertFalse(errors)
        self.assertTrue(patient.primary_size.is_na())
        self.assertTrue(patient.has_dist_met.is_unknown())

    def test_missing_cells_do_not_suppress_unrelated_errors(self):
        row = pd.Series({"size": pd.NA, "bad": "not a number", "other": 2}, dtype=object)
        for source in ("int(bad) if is_missing(size) else 2", "other / 0 + size",
                       "1 / 0 if is_missing(size) else 2"):
            with self.subTest(source=source):
                compiled, _ = compile_mappings({"primary_size": source}, row.index)
                _, errors = patient_from_row(row, compiled, StatusMapping())
                self.assertTrue(errors)
                self.assertIn("primary_size", errors[0])

    def test_names_and_expression_restrictions(self):
        row = pd.Series({"status": 3, "class": 4, "some field": 5})
        for column in row.index:
            expression = Expression(column_expression(column), tuple(row.index))
            self.assertEqual(expression.evaluate(row), row[column])
        for source in ["__import__('os')", "col.__class__", "status.__dict__",
                       "open('x')", "[x for x in col]", "lambda: 1", "missing_name",
                       "col['missing']", "col[1]", "int.__call__(1)", "2 ** 999"]:
            with self.subTest(source=source), self.assertRaises((ValueError, SyntaxError)):
                Expression(source, tuple(row.index))

    def test_unused_bad_datatype_does_not_break_other_mappings(self):
        row = pd.Series({"unused": InvalidValue("bad"), "size": 2})
        compiled, errors = compile_mappings({"primary_size": "size"}, row.index)
        self.assertFalse(errors)
        patient, errors = patient_from_row(row, compiled, StatusMapping())
        self.assertFalse(errors)
        self.assertEqual(patient.primary_size(), 2)
        self.assertTrue(patient.has_dist_met.is_unknown())
        compiled, _ = compile_mappings({"primary_size": "unused"}, row.index)
        self.assertIn("bad", patient_from_row(row, compiled, StatusMapping())[1][0])

    def test_unmapped_defaults_are_independent_objects(self):
        patient, _ = patient_from_row(pd.Series(dtype=object), {}, StatusMapping())
        other, _ = patient_from_row(pd.Series(dtype=object), {}, StatusMapping())
        self.assertTrue(all(getattr(patient, name).is_unknown() for name in PATIENT_FIELDS))
        patient.has_dist_met.set(1)
        self.assertTrue(other.has_dist_met.is_unknown())


class StagingTests(unittest.TestCase):
    def frame_and_mappings(self):
        frame = pd.DataFrame({"size": [1.2, 3.5, 2, 2], "met": [False, False, True, False],
                              "confirmed": [False, False, True, True]})
        mappings = {"has_known_primary": "True", "primary_size": "size",
                    "has_dist_met": "met", "dist_met_path_confirmed": "confirmed"}
        return frame, mappings

    def test_batch_stages_valid_rows_and_keeps_validation_failure(self):
        frame, mappings = self.frame_and_mappings()
        calls = []
        results = stage_rows(frame, mappings, progress=lambda a, b: calls.append((a, b)))
        self.assertEqual([r.outcome for r in results], ["OK", "OK", "OK", "ERROR"])
        self.assertEqual([r.stage_number for r in results], ["I", "IIA", "IV", ""])
        self.assertEqual(results[2].stage_type, "Pathological")
        self.assertEqual(results[0].visited, [1, 3, 6, 12, 13, 14])
        self.assertIn("validation failed", results[3].error)
        self.assertEqual(calls[-1], (4, 4))

    def test_expression_errors_are_reported_for_each_source_row(self):
        frame, mappings = self.frame_and_mappings()
        mappings["primary_size"] = "size / 0"
        results = stage_rows(frame, mappings)
        self.assertTrue(all(r.outcome == "ERROR" for r in results))
        self.assertIn("primary_size", results[0].error)
        mappings["primary_size"] = "not_valid +"
        self.assertIn("Mapping errors", stage_rows(frame, mappings)[0].error)

    def test_empty_cells_in_conditions_stage_and_export_unknown(self):
        frame = pd.DataFrame({"size": [pd.NA, "", 3], "known": [True, True, True]})
        mappings = {"has_known_primary": "known", "primary_size": "size",
                    "has_dist_met": "status.YES if int(size) > 5 else status.NO"}
        results = stage_rows(frame, mappings)
        self.assertEqual([r.outcome for r in results], ["OK", "OK", "OK"])
        self.assertTrue(results[0].patient.has_dist_met.is_unknown())
        self.assertTrue(results[1].patient.primary_size.is_unknown())
        self.assertTrue(results[2].patient.has_dist_met.is_no())
        exported = export_frame(results, detailed=True)
        self.assertEqual(exported.has_dist_met.tolist(), [-1, -1, 0])
        self.assertEqual(exported.primary_size.tolist(), [-1, -1, 3])

    def test_complex_python_rules_stdlib_helpers_and_missing_columns(self):
        script = '''import math
def square_root(value):
    return math.sqrt(float(value))
def map_patient(row):
    values = {}
    for field in ("has_known_primary", "has_dist_met"):
        values[field] = row[field]
    return values
def has_known_primary(row):
    return True
def primary_size(row):
    return square_root(row["size"])
def has_dist_met(row):
    return bool(row["missing column"])
'''
        results = stage_rows(pd.DataFrame({"size": [4, 9, pd.NA]}), {}, script=script)
        self.assertEqual([r.outcome for r in results], ["OK", "OK", "OK"])
        self.assertEqual([r.patient.primary_size() for r in results], [2, 3, -1])
        self.assertTrue(all(r.patient.has_dist_met.is_unknown() for r in results))
        self.assertEqual([r.stage_number for r in results], ["I", "IIA", "I"])

    def test_complex_script_errors_are_reported_without_external_dependencies(self):
        with self.assertRaisesRegex(ValueError, "standard-library"):
            MappingProgram("import pandas\ndef primary_size(row):\n    return 2\n")
        frame = pd.DataFrame({"size": [1, 2]})
        script = "def has_known_primary(row):\n    return True\ndef primary_size(row):\n    return int('bad')\n"
        results = stage_rows(frame, {}, script=script)
        self.assertTrue(all(r.outcome == "ERROR" for r in results))
        self.assertIn("primary_size: ValueError", results[0].error)

    def test_stage_api_exception_is_reported_and_retains_nodes(self):
        frame = pd.DataFrame({"positive": [1]})
        mappings = {"has_known_primary": "True", "primary_size": "2",
                    "slnb_performed_success": "True", "slnb_pos": "positive"}
        with patch("mcc_ui.engine.MccStagingFlowchart.stage", side_effect=ValueError("stage failure")):
            result = stage_rows(frame, mappings)[0]
        self.assertEqual(result.outcome, "ERROR")
        self.assertIn("stage failure", result.error)
        self.assertEqual(len(result.nodes), 14)
        self.assertEqual(result.terminal, "path_iiia_negative")

    def test_exports_have_exact_schema_and_keep_row_order_and_errors(self):
        frame, mappings = self.frame_and_mappings()
        results = stage_rows(frame, mappings, excluded={1})
        simple = export_frame(results)
        self.assertEqual(list(simple.columns), ["id", "stage_type", "stage_number"])
        self.assertEqual(simple.id.tolist(), ["1", "2", "3", "4"])
        self.assertEqual(len(simple), len(frame))
        self.assertEqual(simple.iloc[1].stage_type, "SKIPPED")
        self.assertTrue(simple.iloc[3].stage_type.startswith("ERROR:"))
        detailed = export_frame(results, detailed=True)
        self.assertEqual(detailed.source_row.tolist(), [1, 2, 3, 4])
        self.assertTrue(set(PATIENT_FIELDS).issubset(detailed.columns))
        self.assertTrue({f"n{i}" for i in range(1, 15)}.issubset(detailed.columns))
        self.assertEqual(detailed.iloc[0].n1, 0)
        self.assertEqual(detailed.iloc[0].has_dist_met, 0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "results.csv"
            detailed.to_csv(path, index=False)
            restored = pd.read_csv(path)
            self.assertEqual(restored.error.iloc[3], results[3].error)

    def test_ids_preserve_original_text_and_do_not_become_patient_fields(self):
        frame, mappings = self.frame_and_mappings()
        raw = frame.copy()
        raw["record"] = ["001", "patient-B", None, "004"]
        frame["record"] = [1, 2, 3, 4]
        mappings["id"] = column_expression("record")
        results = stage_rows(frame, mappings, excluded={1}, id_source=raw)
        self.assertEqual([r.row_id for r in results], ["001", "patient-B", "3", "004"])
        self.assertEqual(results[1].outcome, "SKIPPED")
        self.assertNotIn("id", PATIENT_FIELDS)
        self.assertEqual(export_frame(results).id.tolist(), ["001", "patient-B", "3", "004"])

    def test_cancellation_marks_unprocessed_rows(self):
        frame, mappings = self.frame_and_mappings()
        results = stage_rows(frame, mappings, cancelled=lambda: True)
        self.assertTrue(all(r.outcome == "CANCELLED" for r in results))
        self.assertEqual(len(results), len(frame))

    def test_all_boolean_traces_terminate_on_known_chart_nodes(self):
        terminals = set()
        for nodes in itertools.product((False, True), repeat=14):
            visited, terminal = decision_trace(list(nodes))
            self.assertEqual(visited[0], 1)
            self.assertEqual(len(visited), len(set(visited)))
            terminals.add(terminal)
        self.assertEqual(len(terminals), 15)

    def test_real_patients_match_all_fifteen_chart_endpoints(self):
        base = {"has_known_primary": "True", "primary_size": "1",
                "has_dist_met": "False", "has_in_transit_met": "False",
                "slnb_performed_success": "False", "slnb_pos": "status.UNKNOWN",
                "image_ln_pos": "False", "deep_penetration": "False"}
        evaluated = {"slnb_performed_success": "True", "slnb_pos": "0"}
        cases = [
            ("path_iv", "Pathological", "IV", {"has_dist_met": "True", "dist_met_path_confirmed": "True"}),
            ("clinical_iv", "Clinical", "IV", {"has_dist_met": "True"}),
            ("path_iiib_transit", "Pathological", "IIIB", {"has_in_transit_met": "True", "in_transit_met_path_confirmed": "True"}),
            ("path_iiib_nodes", "Pathological", "IIIB", {"has_in_transit_met": "True", "slnb_performed_success": "True", "slnb_pos": "1"}),
            ("clinical_iii_transit", "Clinical", "III", {"has_in_transit_met": "True"}),
            ("clinical_iii", "Clinical", "III", {"image_ln_pos": "True"}),
            ("clinical_iib", "Clinical", "IIB", {"deep_penetration": "True"}),
            ("clinical_iia", "Clinical", "IIA", {"primary_size": "3"}),
            ("clinical_i", "Clinical", "I", {}),
            ("path_i", "Pathological", "I", evaluated),
            ("path_iia", "Pathological", "IIA", {**evaluated, "primary_size": "3"}),
            ("path_iib", "Pathological", "IIB", {**evaluated, "deep_penetration": "True"}),
            ("path_iiia_negative", "Pathological", "IIIA", {**evaluated, "slnb_pos": "1"}),
            ("path_iiia_unknown", "Pathological", "IIIA", {"has_known_primary": "False", "primary_size": "status.NA", "image_ln_pos": "True"}),
            ("path_iiib_known", "Pathological", "IIIB", {**evaluated, "slnb_pos": "1", "image_ln_pos": "True"}),
        ]
        for terminal, stage_type, number, overrides in cases:
            with self.subTest(terminal=terminal):
                result = stage_rows(pd.DataFrame({"unused": [0]}), base | overrides)[0]
                self.assertEqual(result.outcome, "OK", result.error)
                self.assertEqual((result.terminal, result.stage_type, result.stage_number),
                                 (terminal, stage_type, number))


if __name__ == "__main__":
    unittest.main()
