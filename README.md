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

On macOS, open Terminal in the downloaded project folder and run:

```bash
bash run_macos.command
# Optionally open a CSV at startup:
bash run_macos.command "/path/to/patients.csv"
```

The launcher reuses uv if installed, or downloads it using the
[official uv installer](https://docs.astral.sh/uv/getting-started/installation/).
uv prepares Python and the app dependencies automatically. The first launch
requires an internet connection and may take a few minutes. Subsequent launches
reuse the installed environment. Keep the complete project folder together.
To launch by double-clicking in Finder, first run `chmod +x run_macos.command`
in Terminal, then double-click `run_macos.command`.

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

1. **File → Import source CSV.** Each source column has a datatype dropdown directly below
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
   Map **id** to the column identifying each patient; its original text is
   preserved, including leading zeros. An empty mapping or ID uses the data row
   number. Field labels use readable questions; hover over a label to see its
   internal field name, which is still used in mapping scripts and exports.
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
5. **File → Results → Export staging only / Export detailed results.** Changing a mapping,
   datatype, row-hiding setting or input CSV invalidates results; run again
   before exporting.

The bottom panel also has a Run output log and an All results table. Selecting
an All results entry opens that row's diagnostics, including hidden/skipped rows.
Row numbers refer to the CSV's data rows, starting at 1 (excluding the header).
Selected results and the All results table display the mapped **id**. Both export
formats include an `id` column. Imported results with IDs match the current
source by ID, including reordered or partial files; ambiguous or unmatched IDs
remain separate. Results without an `id` column use row numbers.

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

## Reusing settings and results

The **File** menu groups all transfers without adding controls to the panes:

- **Analysis folder → Export folder:** choose a parent directory to create a new
  `<source>_analysis` folder containing `source.csv`, `datatypes.json`,
  `mapping_rules.py`, `staging_results.csv`, `detailed_results.csv`, and
  `analysis.json`. Export is available once a source CSV and current results are
  loaded. The source is a snapshot of the loaded data; the metadata preserves
  hidden rows, the Skip hidden setting, result-to-source links, and the selected
  source row. Existing folders are kept; subsequent exports get a numbered suffix.
- **Analysis folder → Import folder:** select that folder to restore the entire
  analysis, including saved diagnostics and charts. You can move the folder or
  share it with another workbench installation; the original CSV path is not
  needed. All files are validated before replacing the current session. Auto-stage
  reruns the restored settings; import itself restores the saved results.
- **Datatypes → Import / Export:** JSON mapping column names to Auto, Text,
  Number, Integer or Boolean. Import matches names, ignores absent columns, and
  uses Auto for source columns absent from the settings file. A profile loaded
  before a source CSV is applied when that CSV is opened.
- **Mapping rules → Import / Export:** editable `.py` files. Simple files contain
  `MAPPINGS = {"id": "col['record']", "primary_size": "col['size']", ...}` and an optional
  `STATUS_MAPPING = {"true": 1, "false": 0, "missing": -1}`. Missing Patient fields
  default to UNKNOWN. Expressions referencing columns absent from the source CSV
  are replaced with `status.UNKNOWN`, with a report in Run output.
- **Results → Import CSV:** accepts either export format, including partial files.
  Missing diagnostic columns remain empty/UNKNOWN; available Patient and node
  values are retained. Charts require all 14 node values. Results can be reviewed
  and exported without loading a source CSV. With a source CSV, explicit
  `source_row` values link results to their original rows; staging-only files
  link by row order when row counts match. Incompatible files remain separate
  from the source table. Invalid files leave the current results/settings intact.

See Run output for copyable Python commands and missing-column reports.

## Full Python mapping scripts

Mapping `.py` files may also define functions, helpers, loops, conditionals and
Python standard-library imports. No third-party dependencies are supported.
Define functions named after Patient fields, each taking `row`:

```python
import math

def primary_size(row):
    value = row['primary_size']
    if is_missing(value):
        return status.UNKNOWN
    number = float(value)
    return number if math.isfinite(number) else status.UNKNOWN

def has_known_primary(row):
    return row['has_known_primary']
```

`row` contains the values converted by the table's datatype selectors. Absent
columns behave like empty cells. `status`, `is_missing`, `is_int`, `is_number`,
`is_text` and `is_bool` are available without
imports. Helpers and field functions may reference each other. Each field
function handles missing input independently, using the selected missing-value
conversion (UNKNOWN by default).

For shared logic, define `map_patient(row)` returning a dictionary of Patient
field names and computed values. Named field functions, if also defined, override
those returned values. If an empty value interrupts `map_patient` before it
returns, its fields default to UNKNOWN; use `is_missing` guards or separate field
functions to isolate missing-value handling. Other Python exceptions are reported
per source row. Scripts execute local Python during previews and staging; they
are not an isolation sandbox.

The mapping pane shows the active script and its computed field values. **View
script** displays the source; **Clear mappings** returns to expression editing.
Export preserves the complete Python source and current status conversions.
For full scripts, the optional `ID_MAPPING = "col['record']"` assignment stores
the separate index mapping; it remains editable in the mapping pane.
An example combining both function styles is in `examples/mapping_rules.py`.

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
Python conditional expressions. Helpers: `is_missing`, `is_int`, `is_number`,
`is_text`, `is_bool`, `int`, `float`, `str`,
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

### Checking whether a value can be cast

These predicates are available in field expressions and full Python scripts
without imports. They check convertibility, rather than the current Python type,
and follow the table datatype selectors:

| Helper | Returns True for | Returns False for |
| --- | --- | --- |
| `is_int(value)` | Whole numbers such as `2`, `"2"`, `"2.0"`, `"1e3"` | `"2.34"`, `"hello"`, infinity |
| `is_number(value)` | Finite numbers such as `2.34`, `"2.34"`, `"-2e3"` | `"hello"`, `"NaN"`, infinity |
| `is_text(value)` | Nonmissing values that can be stringified, including `"hello"` and `2.34` | Empty or invalid cells |
| `is_bool(value)` | Booleans and true/false, yes/no, 1/0 tokens (including `"1.0"` / `"0.0"`), ignoring case and surrounding whitespace | `"hello"`, `2`, arbitrary truthy strings |

All four return False for empty/whitespace cells, None, missing values and datatype
errors. They return booleans without raising conversion errors. Use them to guard
casts, for example:

```python
float(col['size']) if is_number(col['size']) else status.UNKNOWN
int(float(col['count'])) if is_int(col['count']) else status.UNKNOWN
```

The checks accept the app's casting rules: `is_int("2.0")` is True, so use
`int(float(value))` to convert that representation in Python. `is_bool` recognizes
meaningful Boolean tokens; Python's built-in `bool("false")` remains True because
the string is nonempty.

## Export format

Both formats contain **every source row in its original order**, including
unsuccessful, hidden/skipped and cancelled rows. No dataframe index is written.

- **Staging only:** `id`, `stage_type` and `stage_number`. Successful types are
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
