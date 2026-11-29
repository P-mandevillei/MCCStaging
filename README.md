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

The workspace has three panes: CSV data, Patient mappings, and Output and errors.
Drag the borders to resize them, or drag a pane title to move or float it.
Close a pane with its × button and restore it from **Panes** on the toolbar.
**Panes → Reset layout** restores all three to their original positions.

1. **Import CSV.** Each source column has a datatype dropdown directly below
   its name in the table header. Choose Auto, Text, Number, Integer or Boolean
   while viewing the data. The selectors follow column resizing and scrolling.
   Click a column name to sort, or drag it onto a Patient field. Auto infers
   numeric columns and true/false columns; otherwise it keeps text. Invalid
   conversions are marked in the table and reported for affected mappings.
   Press **Ctrl+F** in the CSV pane (or click **Find**) to search column names.
   Matching ignores case and accepts part of a name; the table scrolls to and
   highlights the current match. Use **Enter / Shift+Enter** or the arrow buttons
   to cycle through matches, and **Esc** to close search.
2. **Map Patient fields on the right.** Drag a column name (or a table cell) onto
   a field. A drop inserts an expression such as `col['primary_size']`. Edit that
   expression to add conditions or combine columns. The value beside each field
   previews the selected row. “Match columns” is useful for the
   supplied sample CSV. Clearing a field defaults it to `status.UNKNOWN`.
3. **Hide irrelevant rows.** Select rows in the table and click “Hide rows.”
   “Show all” restores them. Hidden rows are excluded when “Skip hidden” is
   checked. Uncheck it to stage the entire CSV.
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

**Run output** also records complete Python snippets for importing, changing
datatypes or mappings, excluding rows, staging, and exporting. Each snippet
includes the absolute input path and current settings. **Copy command** copies
the latest snippet; select an earlier snippet in the log to copy an older
operation. Paste into a Python session or script with the project dependencies
installed. Staging snippets assign `results`; inspect them with
`export_frame(results, detailed=True)`. Export snippets recreate the run and
write the requested CSV. Cancelled runs include the interruption boundary for
replay. Source cell values are not embedded in commands; replay reads the source
file again, so keep the input file unchanged to reproduce the same results.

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
`bool`, `abs`, `min`, `max`, `round`. Empty cells (including whitespace) and
operations requiring their values, such as `int(size)` or a condition on `size`,
use the missing-value mapping, which defaults to `status.UNKNOWN`. Unmapped
Patient fields also default to UNKNOWN. Use `is_missing(column)` to explicitly
choose another result, such as `status.NA if is_missing(size) else float(size)`.
Short-circuit branches that do not use the empty cell keep their own result.
Invalid expressions, nonempty invalid values and unrelated calculation errors
are still reported. Patient consistency validation still applies.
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
