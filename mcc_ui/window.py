"""PySide6 workbench: CSV table, Patient mapping editor and row diagnostics."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
from PySide6.QtCore import (
    QAbstractTableModel, QMimeData, QModelIndex, QSortFilterProxyModel,
    Qt, QThread, QTimer, Signal,
)
from PySide6.QtGui import QColor, QDrag, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog,
    QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSplitter,
    QStackedWidget, QTabWidget, QTableView, QTableWidget, QTableWidgetItem,
    QTextBrowser, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .chart import ChartView
from .engine import (
    DATATYPES, NODE_LABELS, PATIENT_FIELDS, STATUS_CODES, InvalidValue,
    RowResult, StatusMapping, column_expression, compile_mappings, convert_column,
    export_frame, is_missing, patient_from_row, read_csv, stage_rows,
)


COLUMN_MIME = "application/x-mcc-csv-column"


def column_mime(name):
    mime = QMimeData()
    mime.setData(COLUMN_MIME, json.dumps(name).encode())
    mime.setText(column_expression(name))
    return mime


class ColumnList(QTreeWidget):
    def startDrag(self, actions):
        item = self.currentItem()
        if item:
            drag = QDrag(self)
            drag.setMimeData(column_mime(item.text(0)))
            drag.exec(Qt.DropAction.CopyAction)


class MappingEdit(QLineEdit):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setPlaceholderText("Default UNSET · drop a column or enter Python")
        self.setClearButtonEnabled(True)
        self.setToolTip('Drop a column here, or enter an expression such as status.YES if size > 2 else status.NO')

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(COLUMN_MIME):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(COLUMN_MIME):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasFormat(COLUMN_MIME):
            name = json.loads(bytes(event.mimeData().data(COLUMN_MIME)))
            self.setText(column_expression(name))
            event.acceptProposedAction()
        else:
            super().dropEvent(event)


class CsvModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.frame = pd.DataFrame()
        self.results: dict[int, RowResult] = {}

    def set_frame(self, frame):
        self.beginResetModel()
        self.frame = frame
        self.results = {}
        self.endResetModel()

    def set_results(self, results):
        self.results = {r.position: r for r in results}
        if self.rowCount() and self.columnCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, self.columnCount() - 1))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.frame)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.frame.columns) + 1

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        result = self.results.get(index.row())
        if role == Qt.ItemDataRole.BackgroundRole and result:
            return QColor("#fff0f1" if result.outcome == "ERROR" else
                          "#ecfdf5" if result.outcome == "OK" else "#f1f5f9")
        if index.column() == 0:
            if role == Qt.ItemDataRole.DisplayRole:
                return (f"{result.stage_type} {result.stage_number}" if result.outcome == "OK"
                        else result.outcome) if result else "—"
            if role == Qt.ItemDataRole.ToolTipRole and result:
                return result.error or f"{result.stage_type} Stage {result.stage_number}"
            return None
        value = self.frame.iloc[index.row(), index.column() - 1]
        if role == Qt.ItemDataRole.ToolTipRole and isinstance(value, InvalidValue):
            return value.message
        if role == Qt.ItemDataRole.ForegroundRole and isinstance(value, InvalidValue):
            return QColor("#be123c")
        if role == Qt.ItemDataRole.DisplayRole:
            if isinstance(value, InvalidValue):
                return "⚠ Type error"
            return "" if is_missing(value) else str(value)
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return str(section + 1)
        return "Staging result" if section == 0 else str(self.frame.columns[section - 1])

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and index.column() > 0:
            flags |= Qt.ItemFlag.ItemIsDragEnabled
        return flags

    def mimeTypes(self):
        return [COLUMN_MIME, "text/plain"]

    def mimeData(self, indexes):
        for index in indexes:
            if index.column() > 0:
                return column_mime(str(self.frame.columns[index.column() - 1]))
        return QMimeData()

    def supportedDragActions(self):
        return Qt.DropAction.CopyAction


class RowFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.hidden: set[int] = set()

    def filterAcceptsRow(self, source_row, source_parent):
        return source_row not in self.hidden

    def set_hidden(self, hidden):
        self.hidden = set(hidden)
        self.invalidateRowsFilter()


class StagingWorker(QThread):
    progress = Signal(int, int)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, frame, mappings, status_mapping, excluded, parent=None):
        super().__init__(parent)
        self.frame = frame
        self.mappings = mappings
        self.status_mapping = status_mapping
        self.excluded = excluded

    def run(self):
        try:
            last_percent = -1

            def update(done, total):
                nonlocal last_percent
                percent = int(100 * done / max(total, 1))
                if percent != last_percent or done == total:
                    self.progress.emit(done, total)
                    last_percent = percent

            self.completed.emit(stage_rows(
                self.frame, self.mappings, self.status_mapping, self.excluded,
                update, self.isInterruptionRequested,
            ))
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("MCC Staging Workbench")
        self.resize(1500, 1050)
        self.raw = pd.DataFrame()
        self.types = {}
        self.results: list[RowResult] = []
        self.current_position = None
        self.worker = None
        self.close_pending = False
        self.editors = {}
        self.previews = {}
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(150)
        self.preview_timer.timeout.connect(self.preview)
        self._build()

    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(18, 14, 18, 14)
        title = QLabel("MCC Staging Workbench")
        title.setObjectName("title")
        subtitle = QLabel("Import a CSV, map Patient fields, then inspect each staging decision.")
        subtitle.setObjectName("muted")
        layout.addWidget(title)
        layout.addWidget(subtitle)

        actions = QHBoxLayout()
        self.import_button = QPushButton("Import CSV…")
        self.import_button.clicked.connect(self.choose_csv)
        self.file_label = QLabel("No CSV loaded")
        self.file_label.setObjectName("muted")
        self.stage_button = QPushButton("Auto-stage")
        self.stage_button.setObjectName("primary")
        self.stage_button.setEnabled(False)
        self.stage_button.clicked.connect(self.start_staging)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_staging)
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(170)
        self.progress_bar.setValue(0)
        for widget in (self.import_button, self.file_label):
            actions.addWidget(widget)
        actions.addStretch()
        for widget in (self.progress_bar, self.cancel_button, self.stage_button):
            actions.addWidget(widget)
        layout.addLayout(actions)

        vertical = QSplitter(Qt.Orientation.Vertical)
        top = QSplitter(Qt.Orientation.Horizontal)
        self.left = self._data_panel()
        self.right = self._mapping_panel()
        top.addWidget(self.left)
        top.addWidget(self.right)
        top.setSizes([800, 650])
        vertical.addWidget(top)
        vertical.addWidget(self._output_panel())
        vertical.setSizes([550, 380])
        vertical.setChildrenCollapsible(False)
        layout.addWidget(vertical)
        self.statusBar().showMessage("Ready · no data leaves this application")

        self.setStyleSheet("""
            QMainWindow { background: #f4f7fa; }
            QWidget { color: #182838; font-size: 12px; }
            QLabel#title { font-size: 24px; font-weight: 700; }
            QLabel#muted { color: #64748b; }
            QGroupBox { font-weight: 600; border: 1px solid #d4dee8;
                        border-radius: 6px; margin-top: 14px; padding-top: 14px; }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; }
            QLineEdit, QComboBox, QPlainTextEdit, QTextBrowser, QTreeWidget,
            QTableView { background: white; border: 1px solid #d4dee8;
                         border-radius: 3px; padding: 3px; }
            QLineEdit[invalid="true"] { border: 1px solid #e11d48; background: #fff1f2; }
            QPushButton, QToolButton { padding: 6px 11px; border: 1px solid #b9c8d6;
                                      border-radius: 4px; background: #fff; }
            QPushButton#primary { background: #0f766e; color: white; font-weight: 700; }
            QPushButton:disabled { color: #94a3b8; background: #edf2f7; }
            QHeaderView::section { background: #eaf0f5; padding: 6px; border: 0; }
            QSplitter::handle { background: #dbe4ec; }
        """)

    def _data_panel(self):
        panel = QGroupBox("1 · CSV data")
        layout = QVBoxLayout(panel)
        self.columns = ColumnList()
        self.columns.setHeaderLabels(["Column · drag to a Patient field →", "Datatype"])
        self.columns.setRootIsDecorated(False)
        self.columns.setDragEnabled(True)
        self.columns.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.columns.setMaximumHeight(175)
        self.columns.setMinimumHeight(90)
        self.columns.setColumnWidth(0, 370)
        layout.addWidget(self.columns)
        row_actions = QHBoxLayout()
        self.hide_button = QPushButton("Hide selected rows")
        self.hide_button.clicked.connect(self.hide_selected)
        self.show_button = QPushButton("Show all rows")
        self.show_button.clicked.connect(lambda: self.set_hidden(set()))
        self.skip_hidden = QCheckBox("Skip hidden rows when staging")
        self.skip_hidden.setChecked(True)
        self.skip_hidden.toggled.connect(self.invalidate_results)
        for widget in (self.hide_button, self.show_button, self.skip_hidden):
            row_actions.addWidget(widget)
        layout.addLayout(row_actions)
        self.row_count = QLabel("0 rows")
        self.row_count.setObjectName("muted")
        layout.addWidget(self.row_count)
        self.model = CsvModel(self)
        self.proxy = RowFilter(self)
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setDragEnabled(True)
        self.table.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
        self.table.horizontalHeader().setDefaultSectionSize(150)
        self.table.setColumnWidth(0, 180)
        self.table.setWordWrap(False)
        self.table.setAlternatingRowColors(True)
        self.table.selectionModel().currentRowChanged.connect(self.row_selected)
        layout.addWidget(self.table)
        return panel

    def _mapping_panel(self):
        panel = QGroupBox("2 · Patient instance variables")
        layout = QVBoxLayout(panel)
        hint = QLabel("Drop a column onto a field. Edit the same expression for advanced rules.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        shortcuts = QHBoxLayout()
        match_button = QPushButton("Match identical column names")
        match_button.clicked.connect(self.match_names)
        clear_button = QPushButton("Clear mappings")
        clear_button.clicked.connect(lambda: [edit.clear() for edit in self.editors.values()])
        shortcuts.addWidget(match_button)
        shortcuts.addWidget(clear_button)
        layout.addLayout(shortcuts)

        mapping_toggle = QToolButton()
        mapping_toggle.setText("Boolean / missing-value mapping")
        mapping_toggle.setCheckable(True)
        mapping_toggle.setArrowType(Qt.ArrowType.RightArrow)
        mapping_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        layout.addWidget(mapping_toggle)
        self.status_options = QWidget()
        option_layout = QFormLayout(self.status_options)
        self.status_combos = {}
        for kind, default in (("true", "YES"), ("false", "NO"), ("missing", "UNKNOWN")):
            combo = QComboBox()
            for name, code in STATUS_CODES.items():
                combo.addItem(f"{name} ({code})", code)
            combo.setCurrentIndex(list(STATUS_CODES).index(default))
            combo.currentIndexChanged.connect(self.mapping_changed)
            self.status_combos[kind] = combo
            option_layout.addRow(kind.capitalize(), combo)
        self.status_options.hide()
        mapping_toggle.toggled.connect(self.status_options.setVisible)
        mapping_toggle.toggled.connect(lambda checked: mapping_toggle.setArrowType(
            Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow))
        layout.addWidget(self.status_options)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        fields = QWidget()
        form = QFormLayout(fields)
        for name in PATIENT_FIELDS:
            edit = MappingEdit()
            edit.setFont(QFont("Monospace", 10))
            edit.textChanged.connect(self.mapping_changed)
            value = QLabel("UNSET")
            value.setMinimumWidth(72)
            value.setObjectName("muted")
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            row.addWidget(value)
            label = QLabel(name)
            label.setToolTip(name)
            form.addRow(label, row)
            self.editors[name] = edit
            self.previews[name] = value
        scroll.setWidget(fields)
        layout.addWidget(scroll, 1)
        self.preview_note = QLabel("Select a CSV row to preview mapped values.")
        self.preview_note.setWordWrap(True)
        layout.addWidget(self.preview_note)

        help_toggle = QToolButton()
        help_toggle.setText("Expression reference")
        help_toggle.setCheckable(True)
        layout.addWidget(help_toggle)
        reference = QTextBrowser()
        reference.setMaximumHeight(185)
        reference.setHtml("""
            <b>Basic mapping is a Python expression:</b> <code>col['size']</code><br>
            Columns that are Python identifiers also work directly: <code>size &gt; 2</code>.<br>
            <code>status.YES if nodes &gt; 0 else status.NO</code><br>
            <code>status.NA if site in (18, 20) else col['tumor size']</code><br>
            <code>status.UNKNOWN if is_missing(size) else size</code><br>
            Status: YES=1, NO=0, UNKNOWN=-1, NA=-2, UNSET=-3.<br>
            Booleans and missing results use the optional mapping above. Numeric results
            remain status codes or positive measurements/counts. Blank fields keep UNSET.<br>
            Helpers: <code>is_missing, int, float, str, bool, abs, min, max, round</code>.<br>
            Supports arithmetic, comparisons, <code>and/or/not</code>, membership and
            <code>x if condition else y</code>. Guard missing conditions with
            <code>is_missing</code>. Use <code>col['...']</code> for spaces, keywords or
            names reserved by helpers. Imports, arbitrary calls and statements are unavailable.
        """)
        reference.hide()
        help_toggle.toggled.connect(reference.setVisible)
        layout.addWidget(reference)
        return panel

    def _output_panel(self):
        panel = QGroupBox("3 · Output and errors")
        layout = QVBoxLayout(panel)
        self.output_tabs = QTabWidget()
        selected = QWidget()
        selected_layout = QVBoxLayout(selected)
        controls = QHBoxLayout()
        self.selection_title = QLabel("Select a row to inspect its result")
        self.selection_title.setWordWrap(True)
        controls.addWidget(self.selection_title, 1)
        self.chart = ChartView()
        for text, callback in (("−", lambda: self.chart.zoom(1 / 1.25)),
                               ("+", lambda: self.chart.zoom(1.25)), ("Fit chart", self.chart.fit_chart)):
            button = QPushButton(text)
            button.clicked.connect(callback)
            controls.addWidget(button)
        selected_layout.addLayout(controls)
        content = QSplitter(Qt.Orientation.Horizontal)
        self.detail_stack = QStackedWidget()
        self.detail_stack.addWidget(self.chart)
        self.row_error = QPlainTextEdit()
        self.row_error.setReadOnly(True)
        self.detail_stack.addWidget(self.row_error)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setFont(QFont("Monospace", 10))
        content.addWidget(self.detail_stack)
        content.addWidget(self.details)
        content.setSizes([1000, 330])
        selected_layout.addWidget(content)
        self.output_tabs.addTab(selected, "Selected row")
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(20000)
        self.log.setPlaceholderText("Import, mapping, validation and staging messages appear here.")
        self.output_tabs.addTab(self.log, "Run output")
        self.result_table = QTableWidget(0, 4)
        self.result_table.setHorizontalHeaderLabels(["Source row", "Outcome", "Stage", "Error"])
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.horizontalHeader().setStretchLastSection(True)
        self.result_table.cellClicked.connect(self.result_selected)
        self.output_tabs.addTab(self.result_table, "All results")
        layout.addWidget(self.output_tabs)
        exports = QHBoxLayout()
        self.summary = QLabel("No staging run yet")
        exports.addWidget(self.summary, 1)
        self.export_mode = QComboBox()
        self.export_mode.addItems(["Staging only · 2 columns", "Staging + Patient fields + node values"])
        exports.addWidget(self.export_mode)
        self.export_button = QPushButton("Export CSV…")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.choose_export)
        exports.addWidget(self.export_button)
        layout.addLayout(exports)
        return panel

    def choose_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import CSV", "", "CSV files (*.csv);;All files (*)")
        if path:
            self.load_csv(path)

    def load_csv(self, path):
        try:
            frame = read_csv(path)
        except Exception as exc:
            self.log.appendPlainText(f"Import failed: {type(exc).__name__}: {exc}")
            self.output_tabs.setCurrentIndex(1)
            return False
        self.raw = frame
        self.types = {c: "Auto" for c in frame.columns}
        self.current_position = None
        self.proxy.set_hidden(set())
        self.columns.clear()
        for column in frame.columns:
            item = QTreeWidgetItem([column, ""])
            self.columns.addTopLevelItem(item)
            datatype = QComboBox()
            datatype.addItems(DATATYPES)
            datatype.currentTextChanged.connect(lambda kind, c=column: self.change_type(c, kind))
            self.columns.setItemWidget(item, 1, datatype)
        self.rebuild_frame()
        self.file_label.setText(Path(path).name)
        self.file_label.setToolTip(str(path))
        self.stage_button.setEnabled(len(frame) > 0)
        self.log.appendPlainText(f"Imported {Path(path).name}: {len(frame)} rows, {len(frame.columns)} columns.")
        self.log.appendPlainText("Source row numbers count data rows, starting at 1. Drag a column to map a field.")
        if len(frame):
            self.table.selectRow(0)
        return True

    def rebuild_frame(self):
        position = self.current_position
        frame = pd.DataFrame({c: convert_column(self.raw[c], self.types[c]) for c in self.raw.columns})
        self.model.set_frame(frame)
        self.invalidate_results()
        self.update_counts()
        if position is not None:
            index = self.proxy.mapFromSource(self.model.index(position, 0))
            if index.isValid():
                self.table.selectRow(index.row())
        self.preview_timer.start()

    def change_type(self, column, datatype):
        self.types[column] = datatype
        self.rebuild_frame()
        self.log.appendPlainText(f"Datatype: {column} → {datatype}. Invalid cells are marked in the table.")

    def mappings(self):
        return {name: edit.text() for name, edit in self.editors.items()}

    def match_names(self):
        for name, editor in self.editors.items():
            if name in self.raw.columns:
                editor.setText(column_expression(name))

    def status_mapping(self):
        return StatusMapping(**{name: combo.currentData() for name, combo in self.status_combos.items()})

    def mapping_changed(self, *_):
        self.invalidate_results()
        self.preview_timer.start()

    def invalidate_results(self, *_):
        had_results = bool(self.results)
        self.results = []
        if hasattr(self, "export_button"):
            self.export_button.setEnabled(False)
            self.result_table.setRowCount(0)
            self.model.set_results([])
            self.summary.setText("Mappings/data changed · run Auto-stage" if had_results else "No staging run yet")
            self.selection_title.setText("Run Auto-stage to inspect the selected row")
            self.row_error.setPlainText("Run Auto-stage to generate a result for this row.")
            self.detail_stack.setCurrentIndex(1)
            self.details.clear()

    def hide_selected(self):
        positions = {self.proxy.mapToSource(i).row() for i in self.table.selectionModel().selectedRows()}
        self.set_hidden(self.proxy.hidden | positions)

    def set_hidden(self, hidden):
        self.proxy.set_hidden(hidden)
        self.invalidate_results()
        self.update_counts()
        if self.current_position in hidden:
            self.current_position = None
            self.details.clear()
            self.preview_timer.start()

    def update_counts(self):
        total = len(self.raw)
        self.row_count.setText(f"{total - len(self.proxy.hidden)} visible / {total} source rows · {len(self.proxy.hidden)} hidden")

    def row_selected(self, current, previous=QModelIndex()):
        if not current.isValid():
            return
        self.current_position = self.proxy.mapToSource(current).row()
        self.preview()
        self.show_row_result(self.current_position)

    def preview(self):
        compiled, errors = compile_mappings(self.mappings(), self.model.frame.columns)
        for name, editor in self.editors.items():
            editor.setProperty("invalid", name in errors)
            editor.style().unpolish(editor)
            editor.style().polish(editor)
            if name in errors:
                editor.setToolTip(errors[name])
            else:
                editor.setToolTip(editor.text() or "No mapping: Patient default UNSET")
        if self.current_position is None or self.current_position >= len(self.model.frame):
            for name, badge in self.previews.items():
                badge.setText("ERROR" if name in errors else "—")
            self.preview_note.setText("Select a CSV row to preview mapped values.")
            return
        patient, row_errors = patient_from_row(
            self.model.frame.iloc[self.current_position], compiled, self.status_mapping())
        for name, badge in self.previews.items():
            error = errors.get(name) or next((e for e in row_errors if e.startswith(name + ":")), "")
            badge.setText("ERROR" if error else str(getattr(patient, name)))
            badge.setToolTip(error or str(getattr(patient, name)()))
        count = len(errors) + len(row_errors)
        self.preview_note.setText(f"Preview · source row {self.current_position + 1}" +
                                 (f" · {count} mapping error(s)" if count else ""))

    def show_row_result(self, position):
        if not self.results or position >= len(self.results):
            self.selection_title.setText(f"Source row {position + 1} · not staged")
            self.row_error.setPlainText("Run Auto-stage to generate a result for this row.")
            self.detail_stack.setCurrentIndex(1)
            return
        result = self.results[position]
        self.selection_title.setText(
            f"Source row {position + 1} · {result.stage_type} Stage {result.stage_number} · pink = actual path"
            if result.outcome == "OK" else f"Source row {position + 1} · {result.outcome}")
        if result.outcome == "OK":
            self.chart.show_result(result)
            self.detail_stack.setCurrentIndex(0)
        else:
            self.row_error.setPlainText(result.error)
            self.detail_stack.setCurrentIndex(1)
        lines = []
        if result.nodes:
            lines += ["DECISION PATH", " → ".join(f"n{i}={'YES' if result.nodes[i - 1] else 'NO'}"
                                                 for i in result.visited), ""]
        if result.patient:
            lines += ["PATIENT FIELDS"]
            lines += [f"{name}: {getattr(result.patient, name)} ({getattr(result.patient, name)()})"
                      for name in PATIENT_FIELDS]
        if result.nodes:
            lines += ["", "ALL NODE VALUES (* visited)"]
            lines += [f"{'*' if i in result.visited else ' '} n{i}: {int(value)} · {NODE_LABELS[i - 1]}"
                      for i, value in enumerate(result.nodes, 1)]
        self.details.setPlainText("\n".join(lines))

    def result_selected(self, row, column):
        index = self.proxy.mapFromSource(self.model.index(row, 0))
        if index.isValid():
            self.table.selectRow(index.row())
        self.current_position = row
        self.preview()
        self.show_row_result(row)
        self.output_tabs.setCurrentIndex(0)

    def start_staging(self):
        if self.worker or not len(self.raw):
            return
        self.preview_timer.stop()
        self.preview()
        self.invalidate_results()
        self.progress_bar.setValue(0)
        excluded = set(self.proxy.hidden) if self.skip_hidden.isChecked() else set()
        self.log.appendPlainText(f"Starting Auto-stage · {len(self.raw) - len(excluded)} rows; {len(excluded)} hidden rows skipped.")
        self.output_tabs.setCurrentIndex(1)
        self.worker = StagingWorker(self.model.frame.copy(deep=True), self.mappings(),
                                    self.status_mapping(), excluded, self)
        self.worker.progress.connect(self.update_progress)
        self.worker.completed.connect(self.staging_complete)
        self.worker.failed.connect(self.staging_failed)
        self.worker.finished.connect(self.worker_finished)
        self.set_running(True)
        self.worker.start()

    def set_running(self, running):
        for widget in (self.left, self.right, self.import_button, self.stage_button):
            widget.setEnabled(not running)
        self.stage_button.setEnabled(not running and bool(len(self.raw)))
        self.cancel_button.setEnabled(running)
        self.export_button.setEnabled(not running and bool(self.results))

    def update_progress(self, done, total):
        self.progress_bar.setValue(int(100 * done / max(total, 1)))
        self.statusBar().showMessage(f"Staging {done} / {total} source rows")

    def cancel_staging(self):
        if self.worker:
            self.worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self.log.appendPlainText("Cancellation requested. Remaining rows will be marked CANCELLED.")

    def staging_complete(self, results):
        self.results = results
        self.model.set_results(results)
        counts = {outcome: sum(r.outcome == outcome for r in results)
                  for outcome in ("OK", "ERROR", "SKIPPED", "CANCELLED")}
        summary = " · ".join(f"{count} {outcome.lower()}" for outcome, count in counts.items())
        self.summary.setText(summary)
        self.log.appendPlainText("Finished · " + summary)
        self.result_table.setRowCount(len(results))
        for i, result in enumerate(results):
            stage = f"{result.stage_type} {result.stage_number}".strip()
            for j, text in enumerate((str(result.position + 1), result.outcome, stage, result.error)):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.result_table.setItem(i, j, item)
            if result.outcome == "ERROR":
                self.log.appendPlainText(f"\nSource row {result.position + 1}: {result.error}")
        self.result_table.resizeColumnToContents(0)
        self.result_table.resizeColumnToContents(1)
        self.result_table.resizeColumnToContents(2)
        self.progress_bar.setValue(100)
        self.statusBar().showMessage(summary)
        if self.current_position is not None:
            self.show_row_result(self.current_position)
            self.output_tabs.setCurrentIndex(0)

    def staging_failed(self, message):
        self.log.appendPlainText("Run failed: " + message)
        self.summary.setText("Run failed · see Run output")
        self.output_tabs.setCurrentIndex(1)

    def worker_finished(self):
        worker, self.worker = self.worker, None
        if worker:
            worker.deleteLater()
        self.set_running(False)
        if self.close_pending:
            self.close()

    def choose_export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export staging CSV", "staging_results.csv", "CSV files (*.csv)")
        if path:
            if not path.lower().endswith(".csv"):
                path += ".csv"
            self.save_export(path, self.export_mode.currentIndex() == 1)

    def save_export(self, path, detailed=False):
        try:
            export_frame(self.results, detailed).to_csv(path, index=False)
        except Exception as exc:
            self.log.appendPlainText(f"Export failed: {type(exc).__name__}: {exc}")
            self.output_tabs.setCurrentIndex(1)
            return False
        self.log.appendPlainText(f"Exported {len(self.results)} rows to {path}. Source order preserved, including unsuccessful rows.")
        self.statusBar().showMessage(f"Exported {Path(path).name}")
        return True

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            self.close_pending = True
            self.cancel_staging()
            self.statusBar().showMessage("Finishing the current row before closing…")
            event.ignore()
        else:
            event.accept()
