"""Portable settings and result files; script imports validate without execution."""

from __future__ import annotations

import ast
import csv
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from pprint import pformat
from tempfile import TemporaryDirectory

import pandas as pd

from Patient import Patient, PatientStatus
from .engine import (
    DATATYPES, MAPPING_FIELDS, PATIENT_FIELDS, RESERVED, STATUS_CODES, Expression, RowResult,
    StatusMapping, convert_column, decision_trace, export_columns, export_records, read_csv, validate_script,
)


@dataclass
class RuleProfile:
    mappings: dict[str, str]
    status_mapping: StatusMapping = StatusMapping()
    warnings: list[str] = field(default_factory=list)
    source: str | None = None


@dataclass
class ImportedResults:
    results: list[RowResult]
    has_source_rows: bool
    warnings: list[str] = field(default_factory=list)
    has_ids: bool = False


@dataclass
class AnalysisFolder:
    source_path: Path
    raw: pd.DataFrame
    frame: pd.DataFrame
    datatypes: dict[str, str]
    rules: RuleProfile
    results: list[RowResult]
    hidden_rows: set[int]
    skip_hidden: bool
    results_attached: bool
    selected_position: int | None
    warnings: list[str] = field(default_factory=list)


ANALYSIS_FILES = (
    "source.csv", "datatypes.json", "mapping_rules.py", "staging_results.csv",
    "detailed_results.csv", "analysis.json",
)


def read_datatypes(path):
    values = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(values, dict) or any(not isinstance(k, str) or v not in DATATYPES
                                           for k, v in values.items()):
        raise ValueError("Datatypes must be a JSON object mapping column names to Auto, Text, Number, Integer or Boolean.")
    return values


def save_datatypes(path, datatypes):
    Path(path).write_text(json.dumps(datatypes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def resolve_datatypes(datatypes, columns):
    columns = tuple(columns)
    ignored = sorted(set(datatypes) - set(columns))
    warnings = [f"Ignored datatype selections for absent columns: {', '.join(ignored)}."] if ignored else []
    return {name: datatypes.get(name, "Auto") for name in columns}, warnings


def rule_columns(expression):
    tree = ast.parse(expression, mode="eval")
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id not in RESERVED}
    names.update(node.slice.value for node in ast.walk(tree)
                 if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                 and node.value.id == "col" and isinstance(node.slice, ast.Constant)
                 and isinstance(node.slice.value, str))
    # Validate using the declared references before comparing them with a CSV.
    return Expression(expression, tuple(names)).dependencies


def read_rules(path):
    source = Path(path).read_text(encoding="utf-8-sig")
    tree = ast.parse(source)
    if any(isinstance(node, ast.FunctionDef) and node.name in ("map_patient", *PATIENT_FIELDS)
           for node in tree.body):
        validate_script(source)
        options, mappings = {}, {}
        for node in tree.body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "STATUS_MAPPING"):
                options = ast.literal_eval(node.value)
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "ID_MAPPING"):
                expression = ast.literal_eval(node.value)
                if not isinstance(expression, str):
                    raise ValueError("ID_MAPPING must be an expression string.")
                if expression.strip():
                    rule_columns(expression)
                mappings["id"] = expression
        return RuleProfile(mappings, _status_mapping(options), source=source)
    settings = {}
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id.lower() in ("mappings", "status_mapping")):
            raise ValueError("Use only MAPPINGS and optional STATUS_MAPPING dictionary assignments in the .py file.")
        name = node.targets[0].id.lower()
        if name in settings:
            raise ValueError(f"Duplicate {name} assignment.")
        settings[name] = ast.literal_eval(node.value)
    mappings = settings.get("mappings")
    if not isinstance(mappings, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                             for k, v in mappings.items()):
        raise ValueError("MAPPINGS must be a dictionary of Patient field names and expression strings.")
    warnings = [f"Ignored unrecognized Patient field: {name}." for name in mappings if name not in MAPPING_FIELDS]
    mappings = {name: value for name, value in mappings.items() if name in MAPPING_FIELDS}
    for name, expression in mappings.items():
        if expression.strip():
            try:
                rule_columns(expression)
            except (ValueError, SyntaxError) as exc:
                raise ValueError(f"Invalid rule for {name}: {exc}") from exc
    options = settings.get("status_mapping", {})
    return RuleProfile(mappings, _status_mapping(options), warnings)


def _status_mapping(options):
    if not isinstance(options, dict) or any(k not in ("true", "false", "missing") or
                                            type(v) is not int or v not in STATUS_CODES.values()
                                            for k, v in options.items()):
        raise ValueError("STATUS_MAPPING accepts true, false and missing with numeric status codes.")
    return StatusMapping(**options)


def save_rules(path, mappings, status_mapping=StatusMapping(), source=None):
    if source is not None:
        validate_script(source)
        # Persist the current conversion settings as well as the script body.
        options = {name: getattr(status_mapping, name) for name in ("true", "false", "missing")}
        existing, existing_id = None, None
        for node in ast.parse(source).body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "STATUS_MAPPING"):
                existing = ast.literal_eval(node.value)
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "ID_MAPPING"):
                existing_id = ast.literal_eval(node.value)
        text = source if existing == options else source.rstrip() + f"\n\nSTATUS_MAPPING = {options!r}\n"
        if existing_id != mappings.get("id", ""):
            text = text.rstrip() + f"\n\nID_MAPPING = {mappings.get('id', '')!r}\n"
        Path(path).write_text(text, encoding="utf-8")
        return
    options = {name: getattr(status_mapping, name) for name in ("true", "false", "missing")}
    Path(path).write_text(
        '# MCC mapping rules. Edit expression strings; blank fields default to UNKNOWN.\n'
        f'MAPPINGS = {pformat(mappings, sort_dicts=False)}\n\n'
        '# Boolean and empty-value conversions: YES=1, NO=0, UNKNOWN=-1, NA=-2, UNSET=-3.\n'
        f'STATUS_MAPPING = {options!r}\n', encoding="utf-8",
    )


def resolve_rules(profile, columns):
    available = set(columns)
    mappings = dict.fromkeys(MAPPING_FIELDS, "")
    warnings = list(profile.warnings)
    if profile.source:
        references = set()
        for node in ast.walk(ast.parse(profile.source)):
            if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "row"
                    and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)):
                references.add(node.slice.value)
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "row"
                    and node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                references.add(node.args[0].value)
        if references - available:
            warnings.append("Script columns absent from this CSV are treated as empty: " +
                            ", ".join(sorted(references - available)) + ".")
        if "id" in profile.mappings:
            id_mappings, id_warnings = resolve_rules(RuleProfile({"id": profile.mappings["id"]}), columns)
            mappings["id"] = id_mappings["id"]
            warnings.extend(id_warnings)
        return mappings, warnings
    for name, expression in profile.mappings.items():
        try:
            missing = rule_columns(expression) - available if expression.strip() else set()
        except (ValueError, SyntaxError) as exc:
            # A profile may have been edited in the UI before opening its CSV.
            # Keep that edit available for correction, without blocking CSV import.
            mappings[name] = expression
            warnings.append(f"{name}: expression needs correction ({exc}).")
            continue
        if missing:
            fallback = "row number" if name == "id" else "status.UNKNOWN"
            warnings.append(f"{name}: absent columns {', '.join(sorted(missing))}; using {fallback}.")
            mappings[name] = "" if name == "id" else "status.UNKNOWN"
        else:
            mappings[name] = expression
    return mappings, warnings


def _number(value, context, *, preserve_float=False):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{context}: expected a numeric value, got {value!r}.") from exc
    if not math.isfinite(number):
        raise ValueError(f"{context}: expected a finite number.")
    # CSV distinguishes the exported integer 0 from the floating-point 0.0.
    # Preserve that distinction for Patient values, while source_row continues
    # accepting whole-valued forms such as 1.0 as an integer row identity.
    if preserve_float and ("." in value or "e" in value.lower()):
        return number
    return int(number) if number.is_integer() else number


def read_results(path):
    results, warnings, seen = [], [], set()
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames or []
        if len(columns) != len(set(columns)):
            raise ValueError("Results CSV has duplicate column names.")
        if not set(columns).intersection(export_columns(True)):
            raise ValueError("No recognized result columns were found.")
        missing = set(export_columns(True)) - set(columns)
        if missing:
            warnings.append("Missing result columns use empty/UNKNOWN values; charts require all 14 node values.")
        has_source_rows = "source_row" in columns
        has_ids = "id" in columns
        for index, raw in enumerate(reader):
            if None in raw:
                raise ValueError(f"CSV row {index + 2} has more values than column headers.")
            row = {key: (value or "").strip() for key, value in raw.items()}
            if not any(row.values()):
                continue
            source = _number(row["source_row"], f"CSV row {index + 2}, source_row") if row.get("source_row") else index + 1
            if not isinstance(source, int) or source < 1 or source in seen:
                raise ValueError(f"CSV row {index + 2}: source_row must be a unique positive integer.")
            seen.add(source)
            if has_source_rows and not row.get("source_row"):
                has_source_rows = False
            kind, stage = row.get("stage_type", ""), row.get("stage_number", "")
            outcome = row.get("outcome", "").upper()
            error = row.get("error", "")
            if kind.startswith("ERROR:"):
                error = error or kind.partition(":")[2].strip()
                outcome, kind = outcome or "ERROR", ""
            elif kind.upper() in ("ERROR", "SKIPPED", "CANCELLED", "UNKNOWN"):
                outcome, kind = outcome or kind.upper(), ""
            if not outcome:
                outcome = "ERROR" if error else "OK" if kind or stage else "UNKNOWN"
            if outcome not in ("OK", "ERROR", "SKIPPED", "CANCELLED", "UNKNOWN"):
                raise ValueError(f"CSV row {index + 2}: unrecognized outcome {outcome!r}.")
            result = RowResult(source - 1, stage_type=kind, stage_number=stage, outcome=outcome, error=error)
            result.id = raw["id"] if row.get("id") else None
            if any(row.get(name) for name in PATIENT_FIELDS):
                values = {name: PatientStatus(_number(row[name], f"CSV row {index + 2}, {name}", preserve_float=True))
                          if row.get(name) else PatientStatus(PatientStatus.UNKNOWN) for name in PATIENT_FIELDS}
                result.patient = Patient(**values)
            nodes = []
            for number in range(1, 15):
                value = row.get(f"n{number}", "").lower()
                if value not in ("", "0", "1", "0.0", "1.0", "true", "false"):
                    raise ValueError(f"CSV row {index + 2}, n{number}: expected 0/1, true/false or empty.")
                nodes.append(None if not value else value in ("1", "1.0", "true"))
            result.nodes = nodes if any(value is not None for value in nodes) else None
            if result.nodes and all(value is not None for value in nodes):
                result.visited, result.terminal = decision_trace(nodes)
            elif row.get("visited_nodes"):
                for token in row["visited_nodes"].split(","):
                    value = token.strip().removeprefix("n")
                    if not value.isdigit() or not 1 <= int(value) <= 14 or int(value) in result.visited:
                        raise ValueError(f"CSV row {index + 2}: invalid visited_nodes list.")
                    result.visited.append(int(value))
            results.append(result)
    return ImportedResults(results, has_source_rows, warnings, has_ids)


def save_results(path, results, detailed=False):
    with Path(path).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=export_columns(detailed))
        writer.writeheader()
        writer.writerows(export_records(results, detailed))


def read_analysis(path):
    """Validate an entire portable analysis without executing mapping scripts."""
    folder = Path(path).resolve()
    missing = [name for name in ANALYSIS_FILES if not (folder / name).is_file()]
    if missing:
        raise ValueError("Analysis folder is missing: " + ", ".join(missing) + ".")
    settings = json.loads((folder / "analysis.json").read_text(encoding="utf-8-sig"))
    if (not isinstance(settings, dict) or type(settings.get("version")) is not int
            or settings["version"] != 1):
        raise ValueError("Unsupported analysis folder version; expected version 1.")
    raw = read_csv(str(folder / "source.csv"))
    datatypes, warnings = resolve_datatypes(read_datatypes(folder / "datatypes.json"), raw.columns)
    rules = read_rules(folder / "mapping_rules.py")
    rules.mappings, rule_warnings = resolve_rules(rules, raw.columns)
    warnings.extend(rule_warnings)
    rules.warnings = []  # Already included in the folder's combined warnings.
    frame = pd.DataFrame({name: convert_column(raw[name], datatypes[name]) for name in raw.columns})
    hidden = settings.get("hidden_rows")
    if (not isinstance(hidden, list) or any(type(row) is not int or not 1 <= row <= len(raw) for row in hidden)
            or len(hidden) != len(set(hidden))):
        raise ValueError("Analysis hidden_rows must be unique source row numbers within the CSV.")
    for option in ("skip_hidden", "results_attached"):
        if type(settings.get(option)) is not bool:
            raise ValueError(f"Analysis {option} must be true or false.")
    selected = settings.get("selected_source_row")
    if selected is not None and (type(selected) is not int or not 1 <= selected <= len(raw)):
        raise ValueError("Analysis selected_source_row must be a source row number or null.")
    detailed = read_results(folder / "detailed_results.csv")
    staging = read_results(folder / "staging_results.csv")
    if export_records(detailed.results) != export_records(staging.results):
        raise ValueError("The staging-only and detailed results do not match.")
    if settings["results_attached"] and (
            not detailed.has_source_rows or any(result.position >= len(raw) for result in detailed.results)):
        raise ValueError("Analysis results refer to source rows outside the CSV.")
    warnings.extend(detailed.warnings)
    return AnalysisFolder(
        folder / "source.csv", raw, frame, datatypes, rules, detailed.results,
        {row - 1 for row in hidden}, settings["skip_hidden"], settings["results_attached"],
        selected - 1 if selected is not None else None, warnings,
    )


def save_analysis(path, raw, datatypes, mappings, results, status_mapping=StatusMapping(), source=None,
                  *, hidden_rows=(), skip_hidden=True, results_attached=True, selected_position=None):
    """Publish a complete snapshot in a new folder; leave existing folders intact."""
    destination = Path(path).resolve()
    if destination.exists():
        raise FileExistsError("The analysis folder already exists. Choose a new folder name.")
    if not len(raw.columns) or not results:
        raise ValueError("Load a source CSV and generate or import results before exporting an analysis.")
    settings = {
        "version": 1,
        "hidden_rows": [row + 1 for row in sorted(hidden_rows)],
        "skip_hidden": skip_hidden,
        "results_attached": results_attached,
        "selected_source_row": selected_position + 1 if selected_position is not None else None,
    }
    # Stage all files beside the destination so failed exports cannot leave a
    # partially written analysis, and the final rename stays on the same volume.
    with TemporaryDirectory(prefix=".mcc-analysis-", dir=destination.parent) as temporary:
        folder = Path(temporary) / "analysis"
        folder.mkdir()
        raw.to_csv(folder / "source.csv", index=False, encoding="utf-8")
        save_datatypes(folder / "datatypes.json", datatypes)
        save_rules(folder / "mapping_rules.py", mappings, status_mapping, source)
        save_results(folder / "staging_results.csv", results)
        save_results(folder / "detailed_results.csv", results, detailed=True)
        (folder / "analysis.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        read_analysis(folder)
        folder.rename(destination)
    return destination
