"""Qt-independent conversion, expression evaluation, staging and CSV export."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import inspect
import math
import numbers
from typing import Callable

import numpy as np
import pandas as pd

from Patient import Patient, PatientStatus
from MccStagingFlowchart import MccStagingFlowchart


PATIENT_FIELDS = tuple(inspect.signature(Patient).parameters)
STATUS_CODES = {name: getattr(PatientStatus, name) for name in
                ("YES", "NO", "UNKNOWN", "NA", "UNSET")}
DATATYPES = ("Auto", "Text", "Number", "Integer", "Boolean")
NODE_METHODS = (
    "decide_dist_met", "decide_dist_met_path", "decide_in_transit_met",
    "decide_in_transit_met_path", "decide_ln_path",
    "decide_ln_eval_performed_success_or_unknown_primary",
    "decide_ln_path_or_unknown_primary", "decide_clinically_pos_ln",
    "decide_unknown_primary", "decide_local_invasion",
    "decide_primary_strictly_larger_than_2cm", "decide_clinically_pos_ln",
    "decide_local_invasion", "decide_primary_strictly_larger_than_2cm",
)
NODE_LABELS = (
    "Distant metastasis?", "Distant metastasis confirmed pathologically?",
    "In-transit metastasis?", "In-transit metastasis confirmed pathologically?",
    "Pathological lymph node disease?", "LN evaluation or unknown primary?",
    "Pathological LN disease or unknown primary?", "Clinically positive nodes?",
    "Unknown primary?", "Local invasion?", "Primary larger than 2 cm?",
    "Clinically positive nodes?", "Local invasion?", "Primary larger than 2 cm?",
)


class _MissingCellError(Exception):
    """An operation needed a value that is absent from this source row."""


class _MissingCell:
    """Distinguish errors caused by empty cells from unrelated expression bugs."""

    def _undefined(self, *args):
        raise _MissingCellError

    __bool__ = __int__ = __float__ = __index__ = __str__ = _undefined
    __iter__ = __abs__ = __round__ = __neg__ = __pos__ = _undefined
    __eq__ = __ne__ = __lt__ = __le__ = __gt__ = __ge__ = _undefined
    __add__ = __radd__ = __sub__ = __rsub__ = _undefined
    __mul__ = __rmul__ = __truediv__ = __rtruediv__ = _undefined
    __floordiv__ = __rfloordiv__ = __mod__ = __rmod__ = _undefined


_MISSING_CELL = _MissingCell()


def is_missing(value) -> bool:
    if isinstance(value, _MissingCell):
        return True
    if isinstance(value, str):
        return not value.strip()
    return bool(pd.isna(value)) if pd.api.types.is_scalar(value) else False


@dataclass(frozen=True)
class InvalidValue:
    message: str


def convert_column(series: pd.Series, datatype: str) -> pd.Series:
    """Keep invalid cells as explicit errors, so other rows can still stage."""
    if datatype not in DATATYPES:
        raise ValueError(f"Unknown datatype: {datatype}")
    nonmissing = series[~series.map(is_missing)]
    if datatype == "Auto":
        if len(nonmissing) and pd.to_numeric(nonmissing, errors="coerce").notna().all():
            datatype = "Number"
        elif len(nonmissing) and nonmissing.astype(str).str.strip().str.lower().isin(["true", "false"]).all():
            datatype = "Boolean"
        else:
            datatype = "Text"

    def convert(value):
        if is_missing(value):
            return pd.NA
        try:
            if datatype == "Text":
                return str(value)
            if datatype == "Boolean":
                token = str(value).strip().lower()
                if token in ("true", "yes", "1", "1.0"):
                    return True
                if token in ("false", "no", "0", "0.0"):
                    return False
                raise ValueError("expected true/false, yes/no or 1/0")
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("expected a finite number")
            if datatype == "Integer":
                if not number.is_integer():
                    raise ValueError("expected a whole number")
                return int(number)
            return number
        except (ValueError, TypeError, OverflowError) as exc:
            return InvalidValue(f"Column {series.name!r}: {value!r} is not {datatype.lower()} ({exc})")

    return series.map(convert).astype(object)


def read_csv(path: str) -> pd.DataFrame:
    # Preserve leading zeros and original text; types are selected in the UI.
    frame = pd.read_csv(path, dtype="string", encoding="utf-8-sig")
    if not len(frame.columns):
        raise ValueError("The CSV has no columns.")
    return frame.reset_index(drop=True)


@dataclass(frozen=True)
class StatusMapping:
    true: int = PatientStatus.YES
    false: int = PatientStatus.NO
    missing: int = PatientStatus.UNKNOWN

    def normalize(self, value) -> PatientStatus:
        if is_missing(value):
            code = self.missing
        elif isinstance(value, (bool, np.bool_)):
            code = self.true if value else self.false
        elif isinstance(value, numbers.Real):
            code = float(value)
            if not math.isfinite(code):
                raise ValueError("Expression returned a non-finite number")
        else:
            raise ValueError(
                f"Expected a status code, boolean, number or missing value; got {value!r}. "
                "Select a column datatype or use an expression to translate it."
            )
        return PatientStatus(code)


HELPERS = {"is_missing": is_missing, "int": int, "float": float, "str": str,
           "bool": bool, "abs": abs, "min": min, "max": max, "round": round}
RESERVED = set(HELPERS) | {"status", "col"}
ALLOWED_AST = (
    ast.Expression, ast.Constant, ast.Name, ast.Load, ast.Attribute, ast.Subscript,
    ast.Call, ast.IfExp, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not,
    ast.USub, ast.UAdd, ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div,
    ast.FloorDiv, ast.Mod, ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE,
    ast.Gt, ast.GtE, ast.Is, ast.IsNot, ast.In, ast.NotIn, ast.Tuple, ast.List,
)


@dataclass
class Expression:
    source: str
    columns: tuple[str, ...]
    dependencies: set[str] = field(init=False, default_factory=set)
    code: object = field(init=False, repr=False)

    def __post_init__(self):
        tree = ast.parse(self.source, mode="eval")
        for node in ast.walk(tree):
            if not isinstance(node, ALLOWED_AST):
                raise ValueError(f"Unsupported expression element: {type(node).__name__}")
            if isinstance(node, ast.Name):
                if node.id not in RESERVED:
                    if node.id not in self.columns or node.id.startswith("__"):
                        raise ValueError(f"Unknown column or name: {node.id!r}; use col[\"column name\"]")
                    self.dependencies.add(node.id)
            if isinstance(node, ast.Attribute):
                if not (isinstance(node.value, ast.Name) and node.value.id == "status"
                        and node.attr in STATUS_CODES):
                    raise ValueError("Only status.YES / NO / UNKNOWN / NA / UNSET attributes are allowed")
            if isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.func.id not in HELPERS:
                    raise ValueError("Only the documented conversion helpers may be called")
            if isinstance(node, ast.Subscript):
                if not (isinstance(node.value, ast.Name) and node.value.id == "col"
                        and isinstance(node.slice, ast.Constant)
                        and isinstance(node.slice.value, str)):
                    raise ValueError('Column access must use col["column name"]')
                if node.slice.value not in self.columns:
                    raise ValueError(f"Unknown column: {node.slice.value!r}")
                self.dependencies.add(node.slice.value)
        self.code = compile(tree, "<patient mapping>", "eval")

    def evaluate(self, row: pd.Series):
        for column in self.dependencies:
            if isinstance(row[column], InvalidValue):
                raise ValueError(row[column].message)
        # Missing values propagate only when actually used. Explicit is_missing
        # guards and short-circuit branches still get to supply their own result.
        columns = {c: _MISSING_CELL if is_missing(row[c]) else row[c] for c in self.dependencies}
        environment = {c: value for c, value in columns.items() if c.isidentifier() and c not in RESERVED}
        environment.update(HELPERS, col=columns, status=PatientStatus)
        try:
            with np.errstate(divide="raise", invalid="raise", over="raise"):
                value = eval(self.code, {"__builtins__": {}}, environment)
            return pd.NA if isinstance(value, _MissingCell) else value
        except _MissingCellError:
            return pd.NA


def column_expression(column: str) -> str:
    return f"col[{column!r}]"


def compile_mappings(mappings: dict[str, str], columns) -> tuple[dict[str, Expression], dict[str, str]]:
    compiled, errors = {}, {}
    for name in PATIENT_FIELDS:
        expression = mappings.get(name, "").strip()
        if expression:
            try:
                compiled[name] = Expression(expression, tuple(columns))
            except (ValueError, SyntaxError) as exc:
                errors[name] = str(exc)
    return compiled, errors


def patient_from_row(row: pd.Series, expressions: dict[str, Expression],
                     mapping: StatusMapping) -> tuple[Patient, list[str]]:
    # Workbench fields without a mapping represent unknown data. Keep these
    # independent of each other and the original Patient API's mutable defaults.
    values = {name: PatientStatus(PatientStatus.UNKNOWN) for name in PATIENT_FIELDS}
    errors = []
    for name, expression in expressions.items():
        try:
            values[name] = mapping.normalize(expression.evaluate(row))
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    return Patient(**values), errors


def decision_trace(nodes: list[bool]) -> tuple[list[int], str]:
    """Follow only visited branches of the existing stage() implementation."""
    transitions = {
        1: (3, 2), 2: ("clinical_iv", "path_iv"), 3: (6, 4),
        4: (5, "path_iiib_transit"), 5: ("clinical_iii_transit", "path_iiib_nodes"),
        6: (12, 7), 7: (10, 8), 8: ("path_iiia_negative", 9),
        9: ("path_iiib_known", "path_iiia_unknown"), 10: (11, "path_iib"),
        11: ("path_i", "path_iia"), 12: (13, "clinical_iii"),
        13: (14, "clinical_iib"), 14: ("clinical_i", "clinical_iia"),
    }
    visited, current = [], 1
    while isinstance(current, int):
        visited.append(current)
        current = transitions[current][int(nodes[current - 1])]
    return visited, current


@dataclass
class RowResult:
    position: int
    patient: Patient | None = None
    stage_type: str = ""
    stage_number: str = ""
    outcome: str = "ERROR"
    error: str = ""
    nodes: list[bool] | None = None
    visited: list[int] = field(default_factory=list)
    terminal: str = ""


def stage_rows(frame: pd.DataFrame, mappings: dict[str, str], status_mapping=StatusMapping(),
               excluded: set[int] | None = None,
               progress: Callable[[int, int], None] | None = None,
               cancelled: Callable[[], bool] | None = None) -> list[RowResult]:
    expressions, compilation_errors = compile_mappings(mappings, frame.columns)
    results = []
    for position in range(len(frame)):
        result = RowResult(position)
        results.append(result)
        if position in (excluded or set()):
            result.outcome = "SKIPPED"
            result.error = "Hidden row excluded from this run"
        elif cancelled and cancelled():
            result.outcome = "CANCELLED"
            result.error = "Run cancelled before this row was staged"
        else:
            try:
                patient, errors = patient_from_row(frame.iloc[position], expressions, status_mapping)
                result.patient = patient
                errors = [f"{name}: {error}" for name, error in compilation_errors.items()] + errors
                if errors:
                    raise ValueError("Mapping errors:\n" + "\n".join(errors))
                # Call the original API for every successfully mapped patient.
                valid, stage, nodes, message = MccStagingFlowchart(patient).stage()
                if not valid:
                    raise ValueError("Patient validation failed:\n" + message)
                result.nodes = [bool(n) for n in nodes]
                result.stage_type = "Pathological" if stage.is_path() else "Clinical"
                result.stage_number = stage.stage()
                result.visited, result.terminal = decision_trace(result.nodes)
                result.outcome = "OK"
            except Exception as exc:
                result.error = f"{type(exc).__name__}: {exc}"
                # stage() may raise after validation; retain diagnostic nodes.
                # Retain computable nodes for diagnostic full exports.
                if result.patient is not None:
                    try:
                        if result.patient.validate()[0] and not result.error.startswith("ValueError: Mapping errors"):
                            result.nodes = [bool(getattr(result.patient, method)()) for method in NODE_METHODS]
                            result.visited, result.terminal = decision_trace(result.nodes)
                    except Exception:
                        pass
        if progress:
            progress(position + 1, len(frame))
    return results


def export_frame(results: list[RowResult], detailed=False) -> pd.DataFrame:
    """Preserve source order and every source row, including failures/skips."""
    records = []
    for result in results:
        stage_type = result.stage_type if result.outcome == "OK" else result.outcome
        if result.outcome == "ERROR":
            stage_type += ": " + result.error
        record = {"stage_type": stage_type, "stage_number": result.stage_number}
        if detailed:
            record.update(source_row=result.position + 1, outcome=result.outcome, error=result.error)
            record.update({name: getattr(result.patient, name)() if result.patient else None
                           for name in PATIENT_FIELDS})
            record.update({f"n{i}": int(result.nodes[i - 1]) if result.nodes else None
                           for i in range(1, 15)})
            record["visited_nodes"] = ",".join(f"n{i}" for i in result.visited)
        records.append(record)
    columns = ["stage_type", "stage_number"]
    if detailed:
        columns += ["source_row", "outcome", "error", *PATIENT_FIELDS,
                    *(f"n{i}" for i in range(1, 15)), "visited_nodes"]
    return pd.DataFrame.from_records(records, columns=columns)
