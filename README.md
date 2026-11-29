# MCC Staging Workbench

A local PySide6 desktop UI for mapping CSV data to `Patient` objects and running
`MccStagingFlowchart.stage()`. The existing Patient and flowchart APIs are used
directly. CSV data is processed locally.

## Run

```bash
uv sync
uv run python main.py
# Optionally open a CSV at startup:
uv run python main.py examples/sample_patients.csv
```

Python 3.12+ and PySide6 6.8+ are required. You can also install the dependencies
from `pyproject.toml` into an environment and run `python -m mcc_ui`.

Windows and macOS are the deployment targets; the UI uses portable Qt widgets
and repository-relative asset paths. On the older Linux development host, use
Python 3.12 or 3.13: dependency markers select Qt 6.8/6.9 wheels compatible with
glibc 2.31. Windows and macOS retain the full PySide6 6.x version range. See the
[PySide6 6.9.3 wheel platforms](https://pypi.org/project/PySide6/6.9.3/).

## Workflow

1. **Import CSV.** The upper left shows the data and a draggable list of columns.
   Choose Auto, Text, Number, Integer or Boolean for each column. Auto infers
   numeric columns and true/false columns; otherwise it keeps text. Invalid
   conversions are marked in the table and reported for affected mappings.
2. **Map Patient fields on the right.** Drag a column name (or a table cell) onto
   a field. A drop inserts an expression such as `col['primary_size']`. Edit that
   expression to add conditions or combine columns. The value beside each field
   previews the selected row. “Match identical column names” is useful for the
   supplied sample CSV. Clearing a field leaves its Patient default, UNSET.
3. **Hide irrelevant rows.** Select one or several rows and click “Hide selected
   rows.” “Show all rows” restores them. Hidden rows are excluded when “Skip
   hidden rows when staging” is checked. Uncheck it to stage the entire CSV.
   Sorting and hiding preserve source row identities.
4. **Auto-stage.** Staging runs in a background thread. Mapping, validation and
   staging exceptions are kept per row; other rows continue. Cancel marks
   remaining rows CANCELLED. Select any row to see its specific error or the
   original staging chart with its actual visited route and final stage
   highlighted in pink. Use Fit chart, +/−, Ctrl+wheel and drag to inspect it.
   All computed node values and Patient values appear beside the chart.
5. **Export CSV.** Choose staging only or detailed results. Changing a mapping,
   datatype, row-hiding setting or input CSV invalidates results; run again
   before exporting.

The bottom panel also has a Run output log and an All results table. Selecting
an All results entry opens that row's diagnostics, including hidden/skipped rows.
Row numbers refer to the CSV's data rows, starting at 1 (excluding the header).

## Expressions and status values

Basic column mappings and advanced expressions share the same evaluator:

```python
col['tumor size']
primary_size > 2
status.YES if positive_nodes > 0 else status.NO
status.NA if site in (18, 20) else col['tumor size']
status.UNKNOWN if is_missing(size) else float(size)
```

Column names that are valid Python identifiers can be used directly. Use
`col['column name']` for names with spaces, keywords or names reserved by helpers.
Expressions may return a boolean, a status code, a positive number (for counts
or measurements), or a missing value. Boolean true maps to YES, false to NO,
and missing values to UNKNOWN by default. Expand “Boolean / missing-value
mapping” to change these three conversions. Literal numeric status codes are
not remapped:

| Constant | Code |
| --- | --- |
| `status.YES` | 1 |
| `status.NO` | 0 |
| `status.UNKNOWN` | -1 |
| `status.NA` | -2 |
| `status.UNSET` | -3 |

Supported syntax includes arithmetic, comparisons, `and/or/not`, membership and
Python conditional expressions. Helpers: `is_missing`, `int`, `float`, `str`,
`bool`, `abs`, `min`, `max`, `round`. Guard nullable conditions with
`is_missing(column)`; a Python boolean condition cannot interpret `pd.NA`.
Text codes such as “positive” require an explicit expression or Boolean datatype.
Imports, statements, comprehensions, arbitrary function calls and object
attributes other than the listed status constants are rejected. This expression
subset is intended for local mapping rules, not as a resource-limited sandbox.

Patient validation remains authoritative. For example, mapping known positive
SLNB results also requires a matching `slnb_performed_success`; an unknown primary
requires `primary_size = status.NA`. The workbench does not infer additional
clinical facts from incomplete mappings.

## Export format

Both formats contain **every source row in its original order**, including
unsuccessful, hidden/skipped and cancelled rows. No dataframe index is written.

- **Staging only:** exactly `stage_type` and `stage_number`. Successful types are
  Clinical or Pathological. Stage numbers retain API labels such as I, IIA, IIB,
  IIIA and IV. Failure types contain `ERROR: <message>` with an empty stage;
  omitted rows contain SKIPPED or CANCELLED with an empty stage.
- **Detailed:** the same stage columns plus `source_row`, `outcome`, `error`,
  all 15 Patient instance variables as numeric codes/values, `n1` through `n14`
  as 0/1, and `visited_nodes` in traversal order. Nodes unavailable because of
  validation/mapping errors remain empty. Computable node values are retained if
  `stage()` raises after validation. Rows not processed have empty Patient/node
  fields.

The original chart is loaded from `staging_flowchart.png` relative to this
repository. Its overlay coordinates match that image. A labeled vector fallback
is provided if the image is unavailable.

## Tests

```bash
uv run python -m unittest discover -s tests -v
```

The engine tests cover types, expressions, missing values, validation errors,
staging exceptions, cancellation, exports and all 16,384 boolean decision traces.
The offscreen Qt integration tests cover drag/drop, import, background staging,
row-specific diagnostics, hiding/sorting, result invalidation, export and all
chart endpoints. Qt tests are skipped if PySide6 is unavailable.
