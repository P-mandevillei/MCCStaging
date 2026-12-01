"""Qt-independent conversion, expression evaluation, staging and CSV export."""

from __future__ import annotations

import ast
import builtins
from dataclasses import dataclass, field
import inspect
import math
import numbers
import sys
import types
from typing import Callable
import weakref

import numpy as np
import pandas as pd

from Patient import Patient, PatientStatus
from MccStagingFlowchart import MccStagingFlowchart


PATIENT_FIELDS = tuple(inspect.signature(Patient).parameters)
MAPPING_FIELDS = ("id", *PATIENT_FIELDS)
FIELD_LABELS = {
    "has_dist_met": "Distant metastases?",
    "dist_met_path_confirmed": "Distant mets confirmed by pathology?",
    "has_in_transit_met": "In-transit metastases?",
    "in_transit_met_path_confirmed": "In-transit mets confirmed by pathology?",
    "slnb_performed_success": "SLNB performed successfully?",
    "slnb_pos": "SLNB positive?",
    "lnd_performed_success": "LND performed successfully?",
    "lnd_pos": "LND positive?",
    "other_ln_bx_performed_success": "Other node biopsy performed?",
    "other_ln_bx_pos": "Other node biopsy positive?",
    "has_known_primary": "Known primary site?",
    "image_ln_pos": "Node positive on imaging?",
    "palp_ln_pos": "Node positive on clinical exam?",
    "deep_penetration": "Invades locally?",
    "primary_size": "Primary tumor size (cm)",
}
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


class _InvalidCell(InvalidValue):
    def _undefined(self, *args):
        raise ValueError(self.message)

    # Predicates may inspect an invalid cell, but actually using its value must
    # retain the original conversion error rather than treating it as truthy.
    __bool__ = __int__ = __float__ = __index__ = __str__ = _undefined
    __iter__ = __abs__ = __round__ = __neg__ = __pos__ = _undefined
    __eq__ = __ne__ = __lt__ = __le__ = __gt__ = __ge__ = _undefined
    __add__ = __radd__ = __sub__ = __rsub__ = _undefined
    __mul__ = __rmul__ = __truediv__ = __rtruediv__ = _undefined
    __floordiv__ = __rfloordiv__ = __mod__ = __rmod__ = _undefined


def _cast_datatype(value, datatype):
    """Scalar casting shared by the table conversions and mapping predicates."""
    if datatype == "Text":
        return str(value)
    if datatype == "Boolean":
        token = str(value).strip().lower()
        if token in ("true", "yes", "1", "1.0"):
            return True
        if token in ("false", "no", "0", "0.0"):
            return False
        raise ValueError("expected true/false, yes/no or 1/0")
    if datatype not in ("Number", "Integer"):
        raise ValueError(f"Unknown scalar datatype: {datatype}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("expected a finite number")
    if datatype == "Integer":
        if not number.is_integer():
            raise ValueError("expected a whole number")
        return int(number)
    return number


def _can_cast(value, datatype):
    try:
        if isinstance(value, InvalidValue) or is_missing(value):
            return False
        _cast_datatype(value, datatype)
        return True
    except Exception:
        return False


def is_int(value) -> bool:
    """Whether a nonmissing value casts to a finite integer without truncation."""
    return _can_cast(value, "Integer")


def is_number(value) -> bool:
    """Whether a nonmissing value casts to a finite number."""
    return _can_cast(value, "Number")


def is_text(value) -> bool:
    """Whether a nonmissing value can be converted to text, including numbers."""
    return _can_cast(value, "Text")


def is_bool(value) -> bool:
    """Whether a value is true/false, yes/no or 1/0, ignoring case/whitespace."""
    return _can_cast(value, "Boolean")


def _mapping_value(value):
    if isinstance(value, InvalidValue):
        return _InvalidCell(value.message)
    return _MISSING_CELL if is_missing(value) else value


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
            return _cast_datatype(value, datatype)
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
        if isinstance(value, InvalidValue):
            raise ValueError(value.message)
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


HELPERS = {"is_missing": is_missing, "is_int": is_int, "is_number": is_number,
           "is_text": is_text, "is_bool": is_bool, "int": int, "float": float, "str": str,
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
        # Missing values propagate only when actually used. Explicit is_missing
        # guards and short-circuit branches still get to supply their own result.
        columns = {c: _mapping_value(row[c]) for c in self.dependencies}
        environment = {c: value for c, value in columns.items() if c.isidentifier() and c not in RESERVED}
        environment.update(HELPERS, col=columns, status=PatientStatus)
        try:
            with np.errstate(divide="raise", invalid="raise", over="raise"):
                value = eval(self.code, {"__builtins__": {}}, environment)
            if isinstance(value, InvalidValue):
                raise ValueError(value.message)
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


def validate_script(source):
    tree = ast.parse(source, filename="<mapping rules>")
    for node in ast.walk(tree):
        modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                   else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
        if isinstance(node, ast.ImportFrom) and node.level:
            raise ValueError("Mapping scripts cannot use relative imports.")
        for module in modules:
            if module.split(".", 1)[0] not in sys.stdlib_module_names:
                raise ValueError(f"Only Python standard-library imports are supported: {module!r}.")
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    if not functions.intersection({"map_patient", *PATIENT_FIELDS}):
        raise ValueError("Define map_patient(row), or functions named after Patient fields, such as primary_size(row).")
    return tree


class ScriptRow(dict):
    """Expose ordinary column values and treat absent columns as empty cells."""

    def __getitem__(self, name):
        return super().get(name, _MISSING_CELL)

    def get(self, name, default=_MISSING_CELL):
        return self[name] if name in self else default


class MappingProgram:
    def __init__(self, source):
        tree = validate_script(source)

        def import_standard(name, globals=None, locals=None, fromlist=(), level=0):
            if level or name.split(".", 1)[0] not in sys.stdlib_module_names:
                raise ImportError(f"Only Python standard-library imports are supported: {name!r}.")
            return builtins.__import__(name, globals, locals, fromlist, level)

        # A real module namespace supports stdlib decorators such as dataclass,
        # including postponed annotations, while each preview/run stays separate.
        module_name = f"_mcc_mapping_{id(self)}"
        module = types.ModuleType(module_name)
        self.namespace = module.__dict__
        self.namespace.update(HELPERS, __builtins__=dict(vars(builtins), __import__=import_standard),
                              status=PatientStatus)
        sys.modules[module_name] = module
        self._cleanup = weakref.finalize(self, sys.modules.pop, module_name, None)
        exec(compile(tree, "<mapping rules>", "exec"), self.namespace)
        for name in ("map_patient", *PATIENT_FIELDS):
            if name in self.namespace and not callable(self.namespace[name]):
                raise ValueError(f"{name} must be a function accepting row.")

    def patient(self, row, status_mapping):
        context = ScriptRow({name: _mapping_value(value) for name, value in row.items()})
        values = {name: PatientStatus(PatientStatus.UNKNOWN) for name in PATIENT_FIELDS}
        errors = []
        callback = self.namespace.get("map_patient")
        if callback:
            try:
                returned = callback(context)
                if not isinstance(returned, dict):
                    raise ValueError("map_patient(row) must return a dictionary of Patient fields and values.")
                for name, value in returned.items():
                    if name not in values:
                        errors.append(f"Unknown Patient field returned by map_patient: {name!r}")
                    else:
                        try:
                            values[name] = status_mapping.normalize(value)
                        except Exception as exc:
                            errors.append(f"{name}: {exc}")
            except _MissingCellError:
                pass
            except Exception as exc:
                errors.append(f"map_patient: {type(exc).__name__}: {exc}")
        for name in PATIENT_FIELDS:
            callback = self.namespace.get(name)
            if callback:
                try:
                    values[name] = status_mapping.normalize(callback(context))
                except _MissingCellError:
                    values[name] = status_mapping.normalize(None)
                except Exception as exc:
                    errors.append(f"{name}: {type(exc).__name__}: {exc}")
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
    nodes: list[bool | None] | None = None
    visited: list[int] = field(default_factory=list)
    terminal: str = ""
    id: str | None = None

    @property
    def row_id(self) -> str:
        return self.id if self.id is not None else str(self.position + 1)


def row_identifier(row, expression, position):
    """IDs retain text and bypass PatientStatus/boolean conversions."""
    value = expression.evaluate(row) if expression else None
    return str(position + 1) if is_missing(value) else str(value)


def stage_rows(frame: pd.DataFrame, mappings: dict[str, str], status_mapping=StatusMapping(),
               excluded: set[int] | None = None,
               progress: Callable[[int, int], None] | None = None,
               cancelled: Callable[[], bool] | None = None, script: str | None = None,
               id_source: pd.DataFrame | None = None) -> list[RowResult]:
    expressions, compilation_errors = compile_mappings(mappings, frame.columns)
    program = None
    if script is not None:
        expressions, compilation_errors = {}, {}
        try:
            program = MappingProgram(script)
        except Exception as exc:
            compilation_errors["script"] = f"{type(exc).__name__}: {exc}"
    id_source = frame if id_source is None else id_source
    id_expression = None
    if mappings.get("id", "").strip():
        try:
            id_expression = Expression(mappings["id"], tuple(id_source.columns))
        except (ValueError, SyntaxError) as exc:
            compilation_errors["id"] = str(exc)
    results = []
    for position in range(len(frame)):
        result = RowResult(position)
        results.append(result)
        id_error = ""
        if id_expression:
            try:
                result.id = row_identifier(id_source.iloc[position], id_expression, position)
            except Exception as exc:
                id_error = f"id: {exc}"
        if position in (excluded or set()):
            result.outcome = "SKIPPED"
            result.error = "Hidden row excluded from this run"
        elif cancelled and cancelled():
            result.outcome = "CANCELLED"
            result.error = "Run cancelled before this row was staged"
        else:
            try:
                patient, errors = (program.patient(frame.iloc[position], status_mapping) if program
                                   else patient_from_row(frame.iloc[position], expressions, status_mapping))
                result.patient = patient
                errors = [f"{name}: {error}" for name, error in compilation_errors.items()] + errors
                if id_error:
                    errors.append(id_error)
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


def export_records(results: list[RowResult], detailed=False) -> list[dict]:
    """Preserve source order and every source row, including failures/skips."""
    records = []
    for result in results:
        stage_type = result.stage_type if result.outcome == "OK" else result.outcome
        if result.outcome == "ERROR":
            stage_type += ": " + result.error
        record = {"id": result.row_id, "stage_type": stage_type, "stage_number": result.stage_number}
        if detailed:
            record.update(source_row=result.position + 1, outcome=result.outcome, error=result.error)
            record.update({name: getattr(result.patient, name)() if result.patient else None
                           for name in PATIENT_FIELDS})
            record.update({f"n{i}": int(result.nodes[i - 1]) if result.nodes and result.nodes[i - 1] is not None else None
                           for i in range(1, 15)})
            record["visited_nodes"] = ",".join(f"n{i}" for i in result.visited)
        records.append(record)
    return records


def export_columns(detailed=False):
    columns = ["id", "stage_type", "stage_number"]
    if detailed:
        columns += ["source_row", "outcome", "error", *PATIENT_FIELDS,
                    *(f"n{i}" for i in range(1, 15)), "visited_nodes"]
    return columns


def export_frame(results: list[RowResult], detailed=False) -> pd.DataFrame:
    return pd.DataFrame.from_records(export_records(results, detailed), columns=export_columns(detailed))
