"""PySide6 workbench: CSV table, Patient mapping editor and row diagnostics."""

from __future__ import annotations

import json
from pathlib import Path
from pprint import pformat

import pandas as pd
from PySide6.QtCore import (
    QAbstractTableModel, QMimeData, QModelIndex, QSignalBlocker, QSortFilterProxyModel,
    Qt, QThread, QTimer, Signal,
)
from PySide6.QtGui import QColor, QDrag, QFont, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QApplication, QAbstractButton, QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDockWidget, QFileDialog,
    QFormLayout, QHeaderView, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSplitter,
    QSizePolicy, QToolBar,
    QStackedWidget, QTabBar, QTabWidget, QTableView, QTableWidget, QTableWidgetItem,
    QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

from .chart import ChartView
from .engine import (
    DATATYPES, FIELD_LABELS, MAPPING_FIELDS, NODE_LABELS, PATIENT_FIELDS, STATUS_CODES,
    Expression, InvalidValue, MappingProgram,
    RowResult, StatusMapping, column_expression, compile_mappings, convert_column,
    export_frame, is_missing, patient_from_row, read_csv, row_identifier, stage_rows,
)
from .fileio import (
    read_analysis, read_datatypes, read_results, read_rules, resolve_datatypes, resolve_rules,
    save_analysis, save_datatypes, save_results, save_rules,
)


COLUMN_MIME = "application/x-mcc-csv-column"


class FileLabel(QLabel):
    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        size.setWidth(0)
        return size


def column_mime(name):
    mime = QMimeData()
    mime.setData(COLUMN_MIME, json.dumps(name).encode())
    mime.setText(column_expression(name))
    return mime


class DatatypeHeader(QHeaderView):
    """Keep column names sortable/draggable above inline datatype selectors."""

    datatype_changed = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.selectors = {}
        self._drag_start = None
        self._drag_column = None
        self.search_section = -1
        self.setMinimumSectionSize(95)
        self.setSectionsClickable(True)
        self.sectionResized.connect(self.position_selectors)
        self.sectionMoved.connect(self.position_selectors)
        self.geometriesChanged.connect(self.position_selectors)

    def selector_height(self):
        return max(22, self.fontMetrics().height() + 8)

    def sizeHint(self):
        size = super().sizeHint()
        size.setHeight(size.height() + self.selector_height() + 4)
        return size

    def paintSection(self, painter, rect, logical_index):
        super().paintSection(painter, rect.adjusted(0, 0, 0, -self.selector_height() - 4),
                             logical_index)
        if logical_index == self.search_section:
            painter.save()
            painter.fillRect(rect, QColor(15, 118, 110, 25))
            painter.setPen(QColor("#0f766e"))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
            painter.restore()

    def highlight_search(self, section):
        self.search_section = section
        self.viewport().update()

    def set_columns(self, datatypes):
        for name in self.selectors.keys() - datatypes.keys():
            combo = self.selectors.pop(name)
            combo.hide()
            combo.deleteLater()
        for name, datatype in datatypes.items():
            if name not in self.selectors:
                combo = QComboBox(self.viewport())
                combo.setCursor(Qt.CursorShape.PointingHandCursor)
                combo.addItems(DATATYPES)
                combo.setToolTip(f"Datatype for {name}. Drag the column name to a Patient field.")
                combo.setAccessibleName(f"Datatype for {name}")
                combo.currentTextChanged.connect(
                    lambda kind, column=name: self.datatype_changed.emit(column, kind))
                self.selectors[name] = combo
            combo = self.selectors[name]
            # Rebuilding a frame must preserve the active editor and avoid
            # triggering another conversion while syncing its selected type.
            with QSignalBlocker(combo):
                combo.setCurrentText(datatype)
        self._columns = tuple(datatypes)
        self.position_selectors()
        self.updateGeometry()

    def position_selectors(self, *_):
        height = self.selector_height()
        for section, name in enumerate(getattr(self, "_columns", ()), 1):
            combo = self.selectors[name]
            x = self.sectionViewportPosition(section)
            width = self.sectionSize(section)
            # Let the viewport clip offscreen editors. Hiding a focused combo
            # while scrolling would move focus and scroll the table back to it.
            visible = section < self.count() and not self.isSectionHidden(section)
            combo.setVisible(visible)
            if visible:
                combo.setGeometry(x + 4, self.height() - height - 3, max(0, width - 8), height)

    def paintEvent(self, event):
        # Also covers offsets changed by table scrolling or model resets.
        self.position_selectors()
        super().paintEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.position_selectors()

    def mousePressEvent(self, event):
        self._drag_start = None
        self._drag_column = None
        section = self.logicalIndexAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and section > 0:
            x = event.position().x() - self.sectionViewportPosition(section)
            # Leave the resize handles and dropdowns to their normal controls.
            if 4 < x < self.sectionSize(section) - 4:
                self._drag_start = event.position().toPoint()
                self._drag_column = self.model().headerData(section, Qt.Orientation.Horizontal)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self._drag_start is not None and event.buttons() & Qt.MouseButton.LeftButton
                and (event.position().toPoint() - self._drag_start).manhattanLength()
                >= QApplication.startDragDistance()):
            name = self._drag_column
            self._drag_start = None
            drag = QDrag(self)
            drag.setMimeData(column_mime(name))
            drag.exec(Qt.DropAction.CopyAction)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_start = None
        super().mouseReleaseEvent(event)


class ColumnSearch(QWidget):
    """Find source headers without changing the selected rows or table data."""

    def __init__(self, table, parent):
        super().__init__(parent)
        self.table = table
        self.matches = []
        self.match_index = -1
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.query = QLineEdit()
        self.query.setPlaceholderText("Find column…")
        self.query.setAccessibleName("Find column by name")
        self.query.setClearButtonEnabled(True)
        self.query.textChanged.connect(self.refresh)
        self.query.returnPressed.connect(lambda: self.move_match(1))
        layout.addWidget(self.query, 1)
        self.count = QLabel()
        layout.addWidget(self.count)
        self.previous = QPushButton("↑")
        self.next = QPushButton("↓")
        self.dismiss = QPushButton("×")
        for button, tooltip, callback in (
            (self.previous, "Previous matching column (Shift+Enter)", lambda: self.move_match(-1)),
            (self.next, "Next matching column (Enter)", lambda: self.move_match(1)),
            (self.dismiss, "Close search (Esc)", self.close_search),
        ):
            button.setToolTip(tooltip)
            button.setAccessibleName(tooltip)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(callback)
            layout.addWidget(button)
        self.find_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Find), parent)
        self.find_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.find_shortcut.activated.connect(self.open_search)
        self.escape_shortcut = QShortcut(QKeySequence("Esc"), self)
        self.escape_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape_shortcut.activated.connect(self.close_search)
        self.previous_shortcut = QShortcut(QKeySequence("Shift+Return"), self)
        self.previous_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.previous_shortcut.activated.connect(lambda: self.move_match(-1))
        table.model().modelReset.connect(self.refresh)
        table.model().columnsInserted.connect(self.refresh)
        table.model().columnsRemoved.connect(self.refresh)
        table.model().headerDataChanged.connect(self.refresh)
        table.horizontalHeader().sectionMoved.connect(self.refresh)
        self.hide()
        self.refresh()

    def open_search(self):
        self.show()
        self.refresh()
        self.query.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.query.selectAll()

    def close_search(self):
        self.hide()
        self.table.horizontalHeader().highlight_search(-1)
        self.table.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def refresh(self, *_):
        query = self.query.text().strip().casefold()
        model = self.table.model()
        header = self.table.horizontalHeader()
        self.matches = sorted(
            (section for section in range(1, model.columnCount())
             if query and query in str(model.headerData(section, Qt.Orientation.Horizontal)).casefold()),
            key=header.visualIndex,
        )
        self.match_index = -1
        self.previous.setEnabled(bool(self.matches))
        self.next.setEnabled(bool(self.matches))
        self.count.setToolTip("")
        header.highlight_search(-1)
        if self.matches and not self.isHidden():
            self.move_match(1)
        else:
            self.count.setText("No matches" if query else "")

    def move_match(self, direction):
        if not self.matches:
            return
        self.match_index = (self.match_index + direction) % len(self.matches)
        section = self.matches[self.match_index]
        header = self.table.horizontalHeader()
        bar = self.table.horizontalScrollBar()
        if self.table.horizontalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel:
            bar.setValue(header.sectionPosition(section)
                         - max(0, (self.table.viewport().width() - header.sectionSize(section)) // 2))
        else:
            bar.setValue(sum(not header.isSectionHidden(header.logicalIndex(i))
                             for i in range(header.visualIndex(section))))
        header.highlight_search(section)
        self.count.setText(f"{self.match_index + 1}/{len(self.matches)}")
        self.count.setToolTip(str(self.table.model().headerData(section, Qt.Orientation.Horizontal)))


class MappingEdit(QLineEdit):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setPlaceholderText("Default UNKNOWN · drop a column or enter Python")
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

    def __init__(self, frame, mappings, status_mapping, excluded, parent=None, script=None, id_source=None):
        super().__init__(parent)
        self.frame = frame
        self.mappings = mappings
        self.status_mapping = status_mapping
        self.excluded = excluded
        self.script = script
        self.id_source = id_source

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
                update, self.isInterruptionRequested, script=self.script, id_source=self.id_source,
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
        self.result_lookup = {}
        self.results_attached = True
        self.pending_types = None
        self.pending_rules = None
        self.script_source = None
        self.script_path = None
        self.current_position = None
        self.worker = None
        self.source_path = None
        self.run_command = ""
        self.last_command = ""
        self.close_pending = False
        self.editors = {}
        self.previews = {}
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(150)
        self.preview_timer.timeout.connect(self.preview)
        self._build()

    def _build(self):
        # A hidden central widget lets the three docks use the whole workspace.
        central = QWidget()
        self.setCentralWidget(central)
        central.hide()
        self.setDockNestingEnabled(True)
        actions = QToolBar("Actions", self)
        actions.setObjectName("actions_toolbar")
        actions.setMovable(False)
        actions.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.addToolBar(actions)
        self.import_button = QToolButton()
        self.import_button.setText("File")
        self.import_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        file_menu = QMenu(self)
        file_menu.addAction("Import source CSV…", self.choose_csv)
        for label, file_filter, extension, default, reader, writer in (
            ("Datatypes", "JSON files (*.json)", ".json", "datatypes.json", self.load_datatypes, self.save_datatypes),
            ("Mapping rules", "Python files (*.py)", ".py", "mapping_rules.py", self.load_rules, self.save_rules),
        ):
            menu = file_menu.addMenu(label)
            menu.addAction("Import…", lambda checked=False, r=reader, f=file_filter:
                           self.choose_transfer(r, f))
            menu.addAction("Export…", lambda checked=False, w=writer, f=file_filter, e=extension, d=default:
                           self.choose_transfer(w, f, d, e))
        menu = file_menu.addMenu("Results")
        self.import_results_action = menu.addAction("Import CSV…", lambda: self.choose_transfer(self.load_results, "CSV files (*.csv)"))
        self.export_button = menu.addAction("Export staging only…", lambda: self.choose_export(False))
        self.export_detailed_action = menu.addAction("Export detailed results…", lambda: self.choose_export(True))
        self.export_button.setEnabled(False)
        self.export_detailed_action.setEnabled(False)
        file_menu.addSeparator()
        analysis_menu = file_menu.addMenu("Analysis folder")
        analysis_menu.addAction("Import folder…", self.choose_analysis_import)
        self.export_analysis_action = analysis_menu.addAction("Export folder…", self.choose_analysis_export)
        self.export_analysis_action.setEnabled(False)
        self.import_button.setMenu(file_menu)
        self.file_label = FileLabel("No CSV loaded")
        self.file_label.setObjectName("muted")
        self.file_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.stage_button = QPushButton("Auto-stage")
        self.stage_button.setObjectName("primary")
        self.stage_button.setEnabled(False)
        self.stage_button.clicked.connect(self.start_staging)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_staging)
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(110)
        self.progress_bar.setValue(0)
        for widget in (self.import_button, self.file_label):
            actions.addWidget(widget)
        for widget in (self.progress_bar, self.cancel_button, self.stage_button):
            actions.addWidget(widget)
        self.left = self._data_panel()
        self.right = self._mapping_panel()
        self.output = self._output_panel()
        self.panes = []
        panes_menu = QMenu(self)
        for title, name, panel, area in (
            ("1 · CSV data", "data", self.left, Qt.DockWidgetArea.TopDockWidgetArea),
            ("2 · Patient mappings", "mapping", self.right, Qt.DockWidgetArea.TopDockWidgetArea),
            ("3 · Output and errors", "output", self.output, Qt.DockWidgetArea.BottomDockWidgetArea),
        ):
            dock = QDockWidget(title, self)
            dock.setObjectName(name + "_pane")
            dock.setWidget(panel)
            self.addDockWidget(area, dock)
            self.panes.append(dock)
            panes_menu.addAction(dock.toggleViewAction())
        self.splitDockWidget(self.panes[0], self.panes[1], Qt.Orientation.Horizontal)
        self.resizeDocks(self.panes[:2], [800, 650], Qt.Orientation.Horizontal)
        self.resizeDocks([self.panes[0], self.panes[2]], [550, 380], Qt.Orientation.Vertical)
        self.default_layout = self.saveState()
        panes_menu.addSeparator()
        panes_menu.addAction("Reset layout", self.reset_layout)
        panes_button = QToolButton()
        panes_button.setText("Panes")
        panes_button.setToolTip("Show or hide panes; drag pane borders to resize, or titles to rearrange")
        panes_button.setMenu(panes_menu)
        panes_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        actions.addWidget(panes_button)
        self.statusBar().showMessage("Ready · no data leaves this application")

        # Define all palette roles as well as widget backgrounds. Otherwise a
        # system dark palette can leak black into tabs, viewports and scroll areas.
        palette = QPalette()
        for role, color in (
            (QPalette.ColorRole.Window, "#eef3f7"),
            (QPalette.ColorRole.WindowText, "#182838"),
            (QPalette.ColorRole.Base, "#ffffff"),
            (QPalette.ColorRole.AlternateBase, "#f1f5f9"),
            (QPalette.ColorRole.Text, "#182838"),
            (QPalette.ColorRole.Button, "#e8eef4"),
            (QPalette.ColorRole.ButtonText, "#182838"),
            (QPalette.ColorRole.Highlight, "#0f766e"),
            (QPalette.ColorRole.HighlightedText, "#ffffff"),
            (QPalette.ColorRole.ToolTipBase, "#ffffff"),
            (QPalette.ColorRole.ToolTipText, "#182838"),
            (QPalette.ColorRole.PlaceholderText, "#526579"),
        ):
            palette.setColor(role, QColor(color))
        self.setPalette(palette)
        self.setStyleSheet("""
            QMainWindow { background: #f4f7fa; }
            QWidget { background: #eef3f7; color: #182838; font-size: 12px; }
            QLabel#muted { color: #526579; }
            QDockWidget::title { background: #dfe8f0; padding: 4px 6px; font-weight: 600; }
            QToolBar { spacing: 6px; padding: 4px; border: 0; }
            QTabWidget::pane { background: white; border: 1px solid #c4d1dd; }
            QTabBar::tab { background: #dfe8f0; padding: 5px 10px; }
            QTabBar::tab:selected { background: white; color: #115e59; }
            QLineEdit, QComboBox, QPlainTextEdit, QTextBrowser,
            QTableView { background: white; alternate-background-color: #f1f5f9;
                         selection-background-color: #0f766e; selection-color: white;
                         border: 1px solid #d4dee8; border-radius: 2px; padding: 2px; }
            QAbstractScrollArea > QWidget { background: white; }
            QComboBox QAbstractItemView { background: white; color: #182838;
                                       selection-background-color: #0f766e; selection-color: white; }
            QLineEdit[invalid="true"] { border: 1px solid #e11d48; background: #fff1f2; }
            QPushButton, QToolButton { padding: 3px 7px; border: 1px solid #b9c8d6;
                                      border-radius: 3px; background: #fff; }
            QPushButton:hover, QToolButton:hover { background: #dceeea; }
            QPushButton#primary { background: #0f766e; color: white; font-weight: 700; }
            QPushButton:disabled { color: #64748b; background: #e8eef4; }
            QHeaderView::section { background: #eaf0f5; padding: 4px; border: 0; }
            QMenu { background: white; color: #182838; }
            QMenu::item:selected { background: #dceeea; }
            QMainWindow::separator { background: #c4d1dd; width: 6px; height: 6px; }
            QMainWindow::separator:hover { background: #0f766e; }
            QSplitter::handle { background: #dbe4ec; }
        """)
        for control in self.findChildren(QWidget):
            if isinstance(control, (QAbstractButton, QComboBox, QTabBar)):
                control.setCursor(Qt.CursorShape.PointingHandCursor)

    def reset_layout(self):
        self.restoreState(self.default_layout)
        for pane in self.panes:
            pane.show()

    @staticmethod
    def _panel():
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        return panel, layout

    def _data_panel(self):
        panel, layout = self._panel()
        row_actions = QHBoxLayout()
        self.hide_button = QPushButton("Hide rows")
        self.hide_button.setToolTip("Hide selected rows")
        self.hide_button.clicked.connect(self.hide_selected)
        self.show_button = QPushButton("Show all")
        self.show_button.clicked.connect(lambda: self.set_hidden(set()))
        self.skip_hidden = QCheckBox("Skip hidden")
        self.skip_hidden.setToolTip("Exclude hidden rows when staging")
        self.skip_hidden.setChecked(True)
        self.skip_hidden.toggled.connect(self.invalidate_results)
        self.skip_hidden.toggled.connect(self.log_row_filter)
        for widget in (self.hide_button, self.show_button, self.skip_hidden):
            row_actions.addWidget(widget)
        row_actions.addStretch()
        find_button = QPushButton("Find")
        find_button.setToolTip("Find a column by name (Ctrl+F)")
        find_button.clicked.connect(lambda: self.column_search.open_search())
        row_actions.addWidget(find_button)
        layout.addLayout(row_actions)
        self.row_count = QLabel("0 rows")
        self.row_count.setObjectName("muted")
        layout.addWidget(self.row_count)
        self.model = CsvModel(self)
        self.proxy = RowFilter(self)
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.datatype_header = DatatypeHeader(self.table)
        self.table.setHorizontalHeader(self.datatype_header)
        self.table.setModel(self.proxy)
        self.datatype_header.datatype_changed.connect(self.change_type)
        self.table.horizontalScrollBar().valueChanged.connect(self.datatype_header.position_selectors)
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
        self.table.verticalHeader().setDefaultSectionSize(24)
        layout.addWidget(self.table, 1)
        self.column_search = ColumnSearch(self.table, panel)
        layout.insertWidget(1, self.column_search)
        return panel

    def _mapping_panel(self):
        panel, layout = self._panel()
        self.mapping_hint = QLabel("Drop a column onto a field. Edit the same expression for advanced rules.")
        self.mapping_hint.setWordWrap(True)
        layout.addWidget(self.mapping_hint)
        shortcuts = QHBoxLayout()
        match_button = QPushButton("Match columns")
        match_button.setToolTip("Match Patient fields to identical column names")
        match_button.clicked.connect(self.match_names)
        clear_button = QPushButton("Clear mappings")
        clear_button.clicked.connect(self.clear_mappings)
        shortcuts.addWidget(match_button)
        shortcuts.addWidget(clear_button)
        self.script_button = QPushButton("View script")
        self.script_button.clicked.connect(self.view_script)
        self.script_button.hide()
        shortcuts.addWidget(self.script_button)
        shortcuts.addStretch()
        layout.addLayout(shortcuts)

        mapping_toggle = QToolButton()
        mapping_toggle.setText("Boolean / missing-value mapping")
        mapping_toggle.setCheckable(True)
        mapping_toggle.setArrowType(Qt.ArrowType.RightArrow)
        mapping_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        shortcuts.insertWidget(2, mapping_toggle)
        self.status_options = QWidget()
        option_layout = QFormLayout(self.status_options)
        self.status_combos = {}
        for kind, default in (("true", "YES"), ("false", "NO"), ("missing", "UNKNOWN")):
            combo = QComboBox()
            for name, code in STATUS_CODES.items():
                combo.addItem(f"{name} ({code})", code)
            combo.setCurrentIndex(list(STATUS_CODES).index(default))
            combo.currentIndexChanged.connect(self.mapping_changed)
            combo.currentIndexChanged.connect(self.log_mappings)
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
        form.setContentsMargins(4, 4, 4, 4)
        form.setVerticalSpacing(4)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for name in MAPPING_FIELDS:
            edit = MappingEdit()
            if name == "id":
                edit.setPlaceholderText("Default row number · drop an index column")
                edit.setToolTip("id: select a column by dropping its header here. Original text is preserved.")
            edit.setFont(QFont("Monospace", 10))
            edit.textChanged.connect(self.mapping_changed)
            edit.editingFinished.connect(self.log_mappings)
            value = QLabel("—" if name == "id" else "UNKNOWN")
            value.setMinimumWidth(52)
            value.setObjectName("muted")
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            row.addWidget(value)
            label = QLabel(FIELD_LABELS.get(name, name))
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
            remain status codes or positive measurements/counts. Blank mappings use UNKNOWN.<br>
            Empty cells, including operations that need their values, use the missing-value mapping.<br>
            Cast checks: <code>is_int, is_number, is_text, is_bool</code> return true if a
            nonempty value can use that column datatype; false otherwise.<br>
            <code>float(size) if is_number(size) else status.UNKNOWN</code><br>
            <code>is_int('2.0')</code> is true; <code>is_int('2.34')</code> is false.
            Boolean accepts true/false, yes/no and 1/0. Empty values return false for all checks.<br>
            Helpers: <code>is_missing, int, float, str, bool, abs, min, max, round</code>.<br>
            Supports arithmetic, comparisons, <code>and/or/not</code>, membership and
            <code>x if condition else y</code>. Use <code>is_missing</code> to explicitly
            override missing values. Use <code>col['...']</code> for spaces, keywords or
            names reserved by helpers. Imports, arbitrary calls and statements are unavailable.
        """)
        reference.hide()
        help_toggle.toggled.connect(reference.setVisible)
        layout.addWidget(reference)
        return panel

    def _output_panel(self):
        panel, layout = self._panel()
        self.output_tabs = QTabWidget()
        selected, selected_layout = self._panel()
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
        self.log.setFont(QFont("Consolas", 10))
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setPlaceholderText("Import, mapping, validation and staging messages appear here.")
        run_panel, run_layout = self._panel()
        log_controls = QHBoxLayout()
        log_hint = QLabel("Python snippets include paths and settings; paste into Python to replay.")
        log_hint.setWordWrap(True)
        log_controls.addWidget(log_hint, 1)
        self.copy_command = QPushButton("Copy command")
        self.copy_command.setEnabled(False)
        self.copy_command.setToolTip("Copy the latest complete Python snippet")
        self.copy_command.clicked.connect(lambda: QApplication.clipboard().setText(self.last_command))
        log_controls.addWidget(self.copy_command)
        run_layout.addLayout(log_controls)
        run_layout.addWidget(self.log, 1)
        self.output_tabs.addTab(run_panel, "Run output")
        self.result_table = QTableWidget(0, 4)
        self.result_table.setHorizontalHeaderLabels(["id", "Outcome", "Stage", "Error"])
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.horizontalHeader().setStretchLastSection(True)
        self.result_table.cellClicked.connect(self.result_selected)
        self.output_tabs.addTab(self.result_table, "All results")
        layout.addWidget(self.output_tabs)
        exports = QHBoxLayout()
        self.summary = QLabel("No staging run yet")
        self.summary.setWordWrap(True)
        exports.addWidget(self.summary, 1)
        layout.addLayout(exports)
        return panel

    def choose_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import CSV", "", "CSV files (*.csv);;All files (*)")
        if path:
            self.load_csv(path)

    def choose_transfer(self, callback, file_filter, default=None, extension=""):
        if default is None:
            path, _ = QFileDialog.getOpenFileName(self, "Import", "", file_filter)
        else:
            path, _ = QFileDialog.getSaveFileName(self, "Export", default, file_filter)
            if path and not path.lower().endswith(extension):
                path += extension
        if path:
            callback(path)

    def choose_analysis_import(self):
        path = QFileDialog.getExistingDirectory(self, "Import analysis folder")
        if path:
            self.load_analysis(path)

    def choose_analysis_export(self):
        parent = QFileDialog.getExistingDirectory(self, "Choose parent folder for analysis export")
        if not parent:
            return
        name = Path(self.source_path).stem + "_analysis"
        destination = Path(parent) / name
        suffix = 2
        while destination.exists():
            destination = Path(parent) / f"{name}_{suffix}"
            suffix += 1
        self.save_analysis(destination)

    def update_analysis_export(self):
        self.export_analysis_action.setEnabled(bool(self.source_path and self.results) and not self.worker)

    def analysis_command(self, path):
        prefix, call = self.file_command("read_analysis", path).rsplit("\n", 1)
        return prefix + "\nanalysis = " + call + "\nresults = analysis.results"

    def save_analysis(self, path):
        try:
            if self.worker:
                raise ValueError("Wait for staging to finish before exporting an analysis.")
            if not self.source_path:
                raise ValueError("Load a source CSV before exporting an analysis.")
            save_analysis(
                path, self.raw, self.types, self.mappings(), self.results, self.status_mapping(),
                self.script_source, hidden_rows=self.proxy.hidden, skip_hidden=self.skip_hidden.isChecked(),
                results_attached=self.results_attached, selected_position=self.current_position,
            )
        except Exception as exc:
            return self.file_failed("Export analysis folder", exc)
        self.log_command("Open exported analysis folder", self.analysis_command(path))
        self.file_report("Exported analysis folder", path)
        return True

    def load_analysis(self, path):
        try:
            if self.worker:
                raise ValueError("Wait for staging to finish before importing an analysis.")
            # Parse every file before replacing any of the current session.
            analysis = read_analysis(path)
        except Exception as exc:
            return self.file_failed("Import analysis folder", exc)
        self.preview_timer.stop()
        self.pending_types = None
        self.pending_rules = None
        self.current_position = None
        self.raw = analysis.raw
        self.source_path = str(analysis.source_path)
        self.types = analysis.datatypes
        with QSignalBlocker(self.skip_hidden):
            self.skip_hidden.setChecked(analysis.skip_hidden)
        with QSignalBlocker(self.table.selectionModel()):
            self.proxy.set_hidden(set())
            self.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
            self.model.set_frame(analysis.frame)
        self.datatype_header.set_columns(self.types)
        self.script_path = str(Path(path).resolve() / "mapping_rules.py") if analysis.rules.source else None
        self.apply_rules(analysis.rules)
        self.proxy.set_hidden(analysis.hidden_rows)
        self.update_counts()
        self.file_label.setText(analysis.source_path.name)
        self.file_label.setToolTip(str(analysis.source_path))
        self.stage_button.setEnabled(bool(len(self.raw)))
        self.results_attached = analysis.results_attached
        self.run_command = self.analysis_command(path)
        self.log_command("Import analysis folder", self.run_command)
        self.display_results(analysis.results)
        self.export_button.setEnabled(bool(self.results))
        self.export_detailed_action.setEnabled(bool(self.results))
        self.progress_bar.setValue(100 if self.results else 0)
        position = analysis.selected_position
        if position is None and self.results_attached and self.results:
            position = self.results[0].position
        if position is not None:
            self.current_position = position
            index = self.proxy.mapFromSource(self.model.index(position, 0))
            if index.isValid():
                self.table.selectRow(index.row())
            self.preview()
        if self.results:
            self.show_row_result(position if self.results_attached and position is not None
                                 else self.results[0].position)
        self.panes[2].show()
        self.output_tabs.setCurrentIndex(0)
        self.file_report("Imported analysis folder", path, analysis.warnings)
        return True

    def file_command(self, name, path, arguments=""):
        return ("import sys\n"
                f"sys.path.insert(0, {str(Path(__file__).resolve().parent.parent)!r})\n"
                f"from mcc_ui.fileio import {name}\n"
                f"{name}({str(Path(path).resolve())!r}{arguments})")

    def file_report(self, operation, path, warnings=()):
        self.log.appendPlainText(f"{operation}: {Path(path).name}.")
        for warning in warnings:
            self.log.appendPlainText("  " + warning)
        self.statusBar().showMessage(f"{operation}: {Path(path).name}" +
                                     (" · see Run output for details" if warnings else ""))

    def file_failed(self, operation, exc):
        self.log.appendPlainText(f"{operation} failed: {type(exc).__name__}: {exc}")
        self.output_tabs.setCurrentIndex(1)
        self.statusBar().showMessage(f"{operation} failed · see Run output")
        return False

    def load_datatypes(self, path):
        self.log_command("Import datatypes", self.file_command("read_datatypes", path))
        try:
            imported = read_datatypes(path)
        except Exception as exc:
            return self.file_failed("Import datatypes", exc)
        warnings = []
        if self.source_path:
            self.types, warnings = resolve_datatypes(imported, self.raw.columns)
            self.rebuild_frame()
            self.log_command("Apply imported datatypes", self.python_command())
        else:
            self.pending_types = imported
            warnings.append("Selections will be matched by name when a source CSV is loaded.")
        self.file_report("Imported datatypes", path, warnings)
        return True

    def save_datatypes(self, path):
        datatypes = self.types if self.source_path else self.pending_types or {}
        self.log_command("Export datatypes", self.file_command("save_datatypes", path, f", {datatypes!r}"))
        try:
            save_datatypes(path, datatypes)
        except Exception as exc:
            return self.file_failed("Export datatypes", exc)
        self.file_report("Exported datatypes", path)
        return True

    def apply_rules(self, profile):
        mappings, warnings = (resolve_rules(profile, self.raw.columns) if self.source_path
                              else (profile.mappings, list(profile.warnings)))
        self.script_source = profile.source
        self.script_button.setVisible(bool(self.script_source))
        self.mapping_hint.setText("Python script active: " + (Path(self.script_path).name if self.script_path else "mapping rules") +
                                 ". Clear mappings to return to field expressions."
                                 if self.script_source else "Drop a column onto a field. Edit the same expression for advanced rules.")
        for name, editor in self.editors.items():
            with QSignalBlocker(editor):
                editor.setText(mappings.get(name, ""))
            scripted = bool(self.script_source) and name != "id"
            editor.setReadOnly(scripted)
            editor.setVisible(not scripted)
            editor.setAcceptDrops(not scripted)
            editor.setPlaceholderText("Default row number · drop an index column" if name == "id" else
                                      "Defined by Python script" if self.script_source else
                                      "Default UNKNOWN · drop a column or enter Python")
        for name, combo in self.status_combos.items():
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(getattr(profile.status_mapping, name)))
        self.mapping_changed()
        return warnings

    def load_rules(self, path):
        self.log_command("Import mapping rules", self.file_command("read_rules", path))
        try:
            profile = read_rules(path)
        except Exception as exc:
            return self.file_failed("Import rules", exc)
        self.script_path = str(Path(path).resolve()) if profile.source else None
        warnings = self.apply_rules(profile)
        self.pending_rules = profile if not self.source_path else None
        if self.source_path:
            self.log_command("Apply imported rules", self.python_command())
        else:
            warnings.append("Source-column references will be checked when a CSV is loaded.")
        self.file_report("Imported mapping rules", path, warnings)
        return True

    def save_rules(self, path):
        arguments = f", {pformat(self.mappings(), sort_dicts=False)}, status_mapping, source={self.script_source!r}"
        # Keep expression strings literal while declaring status_mapping before
        # the call, including multi-line dictionaries produced by pformat.
        prefix = self.file_command("save_rules", path).rsplit("\n", 1)[0]
        self.log_command("Export mapping rules", prefix +
                         f"\nfrom mcc_ui.engine import StatusMapping\nstatus_mapping = {self.status_mapping()!r}\n"
                         f"save_rules({str(Path(path).resolve())!r}{arguments})")
        try:
            save_rules(path, self.mappings(), self.status_mapping(), self.script_source)
        except Exception as exc:
            return self.file_failed("Export rules", exc)
        self.file_report("Exported mapping rules", path)
        return True

    def view_script(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Active Python mapping rules")
        dialog.resize(800, 600)
        layout = QVBoxLayout(dialog)
        source = QPlainTextEdit()
        source.setReadOnly(True)
        source.setFont(QFont("Consolas", 10))
        source.setPlainText(self.script_source or "")
        layout.addWidget(source)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        for button in close.buttons():
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        dialog.exec()

    def load_results(self, path):
        command = self.file_command("read_results", path)
        self.log_command("Import results", command)
        try:
            imported = read_results(path)
        except Exception as exc:
            return self.file_failed("Import results", exc)
        in_range = all(0 <= result.position < len(self.raw) for result in imported.results)
        sequential = [r.position for r in imported.results] == list(range(len(imported.results)))
        self.results_attached = bool(self.source_path and in_range and
                                     (imported.has_source_rows or sequential and len(imported.results) == len(self.raw)))
        if self.source_path and imported.has_ids:
            self.results_attached = False
            try:
                expression = self.id_expression()
                source_ids = [row_identifier(self.raw.iloc[i], expression, i) for i in range(len(self.raw))]
                positions = {value: i for i, value in enumerate(source_ids)}
                result_ids = [result.row_id for result in imported.results]
                if (len(positions) == len(source_ids) and len(set(result_ids)) == len(result_ids)
                        and all(value in positions for value in result_ids)):
                    for result in imported.results:
                        result.position = positions[result.row_id]
                    self.results_attached = True
            except Exception as exc:
                imported.warnings.append(f"Could not match IDs using the current id mapping: {exc}")
        if self.source_path and not self.results_attached:
            imported.warnings.append("Results are shown separately: source row identities/count do not match the current CSV.")
        prefix, call = command.rsplit("\n", 1)
        self.run_command = prefix + "\nresults = " + call + ".results"
        if self.results_attached and imported.has_ids:
            self.run_command += (f"\nsource_positions = {[result.position for result in imported.results]!r}\n"
                                 "for result, position in zip(results, source_positions):\n"
                                 "    result.position = position")
        self.display_results(imported.results)
        if self.results:
            position = (self.current_position if self.results_attached and self.current_position in self.result_lookup
                        else self.results[0].position)
            self.show_row_result(position)
        else:
            self.selection_title.setText("No imported results")
            self.row_error.setPlainText("The imported CSV contains no result rows.")
            self.detail_stack.setCurrentIndex(1)
            self.details.clear()
        self.export_button.setEnabled(bool(self.results))
        self.export_detailed_action.setEnabled(bool(self.results))
        self.panes[2].show()
        self.output_tabs.setCurrentIndex(2)
        self.file_report("Imported results", path, imported.warnings)
        return True

    @staticmethod
    def import_command(path):
        return (
            "import sys\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parent.parent)!r})\n"
            "import pandas as pd\n"
            "from mcc_ui.engine import read_csv, convert_column, StatusMapping, stage_rows, export_frame\n"
            f"raw = read_csv({str(Path(path).resolve())!r})"
        )

    def python_command(self, stage=False):
        """Capture settings, never source cell values, in a standalone recipe."""
        command = self.import_command(self.source_path)
        command += (
            f"\ntypes = {pformat(self.types, sort_dicts=False)}\n"
            "frame = pd.DataFrame({c: convert_column(raw[c], types[c]) for c in raw.columns})\n"
            f"mappings = {pformat(self.mappings(), sort_dicts=False)}\n"
            f"status_mapping = {self.status_mapping()!r}\n"
            f"hidden_rows = {repr(sorted(self.proxy.hidden))}\n"
            f"excluded = set(hidden_rows) if {self.skip_hidden.isChecked()!r} else set()"
        )
        if self.script_source is not None:
            command += f"\nscript_source = {self.script_source!r}"
        if stage:
            command += "\nresults = stage_rows(frame, mappings, status_mapping, excluded, id_source=raw" + (
                ", script=script_source)" if self.script_source is not None else ")")
        return command

    def log_command(self, operation, command):
        self.last_command = command
        self.copy_command.setEnabled(True)
        self.log.appendPlainText(f"\n# {operation} — copyable Python\n{command}\n")

    def log_mappings(self, *_):
        if self.source_path:
            self.log_command("Update Patient mappings", self.python_command())

    def log_row_filter(self, *_):
        if self.source_path:
            self.log_command("Update hidden rows / staging exclusions", self.python_command())

    def load_csv(self, path):
        self.log_command("Import CSV", self.import_command(path))
        try:
            frame = read_csv(path)
        except Exception as exc:
            self.log.appendPlainText(f"Import failed: {type(exc).__name__}: {exc}")
            self.output_tabs.setCurrentIndex(1)
            return False
        self.raw = frame
        self.source_path = str(Path(path).resolve())
        self.types, warnings = resolve_datatypes(self.pending_types or {}, frame.columns)
        self.pending_types = None
        self.current_position = None
        self.proxy.set_hidden(set())
        self.rebuild_frame()
        if self.pending_rules is not None:
            warnings.extend(self.apply_rules(self.pending_rules))
            self.pending_rules = None
        self.file_label.setText(Path(path).name)
        self.file_label.setToolTip(str(path))
        self.stage_button.setEnabled(len(frame) > 0)
        self.log.appendPlainText(f"Imported {Path(path).name}: {len(frame)} rows, {len(frame.columns)} columns.")
        self.log.appendPlainText("Source row numbers count data rows, starting at 1. Drag a column to map a field.")
        for warning in warnings:
            self.log.appendPlainText("  " + warning)
        self.log_command("Prepare CSV datatypes and mappings", self.python_command())
        if len(frame):
            self.table.selectRow(0)
        return True

    def rebuild_frame(self):
        position = self.current_position
        frame = pd.DataFrame({c: convert_column(self.raw[c], self.types[c]) for c in self.raw.columns})
        self.model.set_frame(frame)
        self.datatype_header.set_columns(self.types)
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
        self.log_command("Convert column datatype", self.python_command())

    def mappings(self):
        return {name: edit.text() for name, edit in self.editors.items()}

    def match_names(self):
        if self.script_source:
            self.clear_mappings()
        for name, editor in self.editors.items():
            if name in self.raw.columns:
                editor.setText(column_expression(name))
        self.log_mappings()

    def clear_mappings(self):
        self.pending_rules = None
        self.script_source = None
        self.script_path = None
        self.script_button.hide()
        self.mapping_hint.setText("Drop a column onto a field. Edit the same expression for advanced rules.")
        for name, editor in self.editors.items():
            editor.show()
            editor.setReadOnly(False)
            editor.setAcceptDrops(True)
            editor.setPlaceholderText("Default row number · drop an index column" if name == "id" else
                                      "Default UNKNOWN · drop a column or enter Python")
            editor.clear()
        self.mapping_changed()
        self.log_mappings()

    def status_mapping(self):
        return StatusMapping(**{name: combo.currentData() for name, combo in self.status_combos.items()})

    def mapping_changed(self, *_):
        if self.pending_rules is not None and not self.source_path:
            self.pending_rules.mappings = self.mappings()
            self.pending_rules.status_mapping = self.status_mapping()
        self.invalidate_results()
        self.preview_timer.start()

    def invalidate_results(self, *_):
        had_results = bool(self.results)
        self.results = []
        self.result_lookup = {}
        self.results_attached = True
        if hasattr(self, "export_button"):
            self.export_button.setEnabled(False)
            self.export_detailed_action.setEnabled(False)
            self.result_table.setRowCount(0)
            self.model.set_results([])
            self.summary.setText("Mappings/data changed · run Auto-stage" if had_results else "No staging run yet")
            self.selection_title.setText("Run Auto-stage to inspect the selected row")
            self.row_error.setPlainText("Run Auto-stage to generate a result for this row.")
            self.detail_stack.setCurrentIndex(1)
            self.details.clear()
            self.update_analysis_export()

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
        self.log_row_filter()

    def update_counts(self):
        total = len(self.raw)
        self.row_count.setText(f"{total - len(self.proxy.hidden)} visible / {total} source rows · {len(self.proxy.hidden)} hidden")

    def row_selected(self, current, previous=QModelIndex()):
        if not current.isValid():
            return
        self.current_position = self.proxy.mapToSource(current).row()
        self.preview()
        if self.results_attached:
            self.show_row_result(self.current_position)

    def preview(self):
        columns = self.model.frame.columns
        compiled, errors = compile_mappings(self.mappings(), columns) if self.source_path else ({}, {})
        id_expression = None
        try:
            id_expression = self.id_expression()
        except (ValueError, SyntaxError) as exc:
            errors["id"] = str(exc)
        program = None
        if self.script_source and self.current_position is not None:
            try:
                program = MappingProgram(self.script_source)
            except Exception as exc:
                errors["script"] = f"{type(exc).__name__}: {exc}"
        for name, editor in self.editors.items():
            editor.setProperty("invalid", name in errors)
            editor.style().unpolish(editor)
            editor.style().polish(editor)
            if name in errors:
                editor.setToolTip(f"{name}: {errors[name]}")
            else:
                editor.setToolTip(f"{name}: " + (editor.text() or
                    ("No mapping: defaults to row number" if name == "id" else "No mapping: defaults to status.UNKNOWN")))
        if self.current_position is None or self.current_position >= len(self.model.frame):
            for name, badge in self.previews.items():
                badge.setText("ERROR" if name in errors else "—")
            self.preview_note.setText("Select a CSV row to preview mapped values.")
            return
        patient, row_errors = (program.patient(self.model.frame.iloc[self.current_position], self.status_mapping())
                               if program else patient_from_row(
                                   self.model.frame.iloc[self.current_position], compiled, self.status_mapping()))
        for name, badge in self.previews.items():
            if name == "id":
                try:
                    value = row_identifier(self.raw.iloc[self.current_position], id_expression, self.current_position)
                    badge.setText("ERROR" if "id" in errors else value)
                    badge.setToolTip(errors.get("id", value))
                except Exception as exc:
                    badge.setText("ERROR")
                    badge.setToolTip(str(exc))
                    row_errors.append(f"id: {exc}")
                continue
            error = errors.get("script") or errors.get(name) or next(
                (e for e in row_errors if e.startswith((name + ":", "map_patient:", "Unknown Patient field"))), "")
            badge.setText("ERROR" if error else str(getattr(patient, name)))
            badge.setToolTip(error or str(getattr(patient, name)()))
        count = len(errors) + len(row_errors)
        self.preview_note.setText(f"Preview · source row {self.current_position + 1}" +
                                 (f" · {count} mapping error(s)" if count else ""))

    def id_expression(self):
        source = self.editors["id"].text().strip()
        return Expression(source, tuple(self.raw.columns)) if source else None

    def show_row_result(self, position):
        result = self.result_lookup.get(position)
        if result is None:
            self.selection_title.setText(f"Source row {position + 1} · not staged")
            self.row_error.setPlainText("Run Auto-stage to generate a result for this row.")
            self.detail_stack.setCurrentIndex(1)
            return
        has_chart = (result.outcome == "OK" and result.nodes and
                     all(value is not None for value in result.nodes) and result.terminal)
        self.selection_title.setText(
            f"{self.result_identity(result)} · {result.stage_type or 'Unknown type'} Stage {result.stage_number or 'unknown'}" +
            (" · pink = actual path" if has_chart else "")
            if result.outcome == "OK" else f"{self.result_identity(result)} · {result.outcome}")
        if has_chart:
            self.chart.show_result(result)
            self.detail_stack.setCurrentIndex(0)
        else:
            self.row_error.setPlainText(result.error or
                ("Imported result. A decision chart requires all 14 node values; available values are shown beside this panel."
                 if result.outcome == "OK" else "No additional diagnostic information was included in this file."))
            self.detail_stack.setCurrentIndex(1)
        lines = []
        if result.nodes:
            lines += ["DECISION PATH", " → ".join(f"n{i}={'UNKNOWN' if result.nodes[i - 1] is None else 'YES' if result.nodes[i - 1] else 'NO'}"
                                                 for i in result.visited), ""]
        if result.patient:
            lines += ["PATIENT FIELDS"]
            lines += [f"{FIELD_LABELS[name]}: {getattr(result.patient, name)} ({getattr(result.patient, name)()})"
                      for name in PATIENT_FIELDS]
        if result.nodes:
            lines += ["", "ALL NODE VALUES (* visited)"]
            lines += [f"{'*' if i in result.visited else ' '} n{i}: {int(value) if value is not None else 'UNKNOWN'} · {NODE_LABELS[i - 1]}"
                      for i, value in enumerate(result.nodes, 1)]
        self.details.setPlainText("\n".join(lines))

    @staticmethod
    def result_identity(result):
        return f"id {result.row_id} · Source row {result.position + 1}" if result.id is not None else f"Source row {result.position + 1}"

    def result_selected(self, row, column):
        if not 0 <= row < len(self.results):
            return
        position = self.results[row].position
        if self.results_attached:
            index = self.proxy.mapFromSource(self.model.index(position, 0))
            if index.isValid():
                self.table.selectRow(index.row())
            self.current_position = position
            self.preview()
        self.show_row_result(position)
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
        self.run_command = self.python_command(stage=True)
        self.log_command("Auto-stage", self.run_command)
        self.output_tabs.setCurrentIndex(1)
        self.worker = StagingWorker(self.model.frame.copy(deep=True), self.mappings(),
                                    self.status_mapping(), excluded, self, script=self.script_source,
                                    id_source=self.raw.copy(deep=True))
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
        self.export_detailed_action.setEnabled(not running and bool(self.results))
        self.update_analysis_export()

    def update_progress(self, done, total):
        self.progress_bar.setValue(int(100 * done / max(total, 1)))
        self.statusBar().showMessage(f"Staging {done} / {total} source rows")

    def cancel_staging(self):
        if self.worker:
            self.worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self.log.appendPlainText("Cancellation requested. Remaining rows will be marked CANCELLED.")

    def staging_complete(self, results):
        if any(result.outcome == "CANCELLED" for result in results):
            # stage_rows checks exclusions before cancellation. Replay the same
            # interruption boundary, independent of thread timing or machine speed.
            cutoff = next(result.position for result in results if result.outcome == "CANCELLED")
            setup = self.run_command.rsplit("\nresults =", 1)[0]
            self.run_command = setup + (
                f"\ncancellation = (i >= {cutoff} for i in range(len(frame)) if i not in excluded)\n"
                "results = stage_rows(frame, mappings, status_mapping, excluded, id_source=raw, cancelled=lambda: next(cancellation)" +
                (", script=script_source)" if self.script_source is not None else ")")
            )
            self.log_command("Replay cancelled run", self.run_command)
        self.results_attached = True
        self.display_results(results)
        self.progress_bar.setValue(100)
        if self.current_position is not None:
            self.show_row_result(self.current_position)
            self.output_tabs.setCurrentIndex(0)

    def display_results(self, results):
        self.results = results
        self.update_analysis_export()
        self.result_lookup = {result.position: result for result in results}
        self.model.set_results(results if self.results_attached else [])
        counts = {outcome: sum(r.outcome == outcome for r in results)
                  for outcome in ("OK", "ERROR", "SKIPPED", "CANCELLED")}
        if any(result.outcome == "UNKNOWN" for result in results):
            counts["UNKNOWN"] = sum(result.outcome == "UNKNOWN" for result in results)
        summary = " · ".join(f"{count} {outcome.lower()}" for outcome, count in counts.items())
        self.summary.setText(summary)
        self.log.appendPlainText("Finished · " + summary)
        self.result_table.setRowCount(len(results))
        for i, result in enumerate(results):
            stage = f"{result.stage_type} {result.stage_number}".strip()
            for j, text in enumerate((result.row_id, result.outcome, stage, result.error)):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.result_table.setItem(i, j, item)
            if result.outcome == "ERROR":
                self.log.appendPlainText(f"\nSource row {result.position + 1}: {result.error}")
        self.result_table.resizeColumnToContents(0)
        self.result_table.resizeColumnToContents(1)
        self.result_table.resizeColumnToContents(2)
        self.statusBar().showMessage(summary)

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

    def choose_export(self, detailed=False):
        path, _ = QFileDialog.getSaveFileName(self, "Export staging CSV", "staging_results.csv", "CSV files (*.csv)")
        if path:
            if not path.lower().endswith(".csv"):
                path += ".csv"
            self.save_export(path, detailed)

    def save_export(self, path, detailed=False):
        self.log_command("Export CSV", self.run_command +
                         "\nfrom mcc_ui.fileio import save_results\n" +
                         f"save_results({str(Path(path).resolve())!r}, results, detailed={detailed!r})")
        try:
            save_results(path, self.results, detailed)
        except Exception as exc:
            self.log.appendPlainText(f"Export failed: {type(exc).__name__}: {exc}")
            self.output_tabs.setCurrentIndex(1)
            return False
        self.log.appendPlainText(f"Exported {len(self.results)} rows to {path}. Source order preserved, including unsuccessful rows.")
        self.statusBar().showMessage(f"Exported {Path(path).name}")
        return True

    def closeEvent(self, event):
        if not self.close_pending:
            answer = QMessageBox.question(
                self, "Exit MCC Staging Workbench?", "Are you sure you want to exit the app?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if self.worker and self.worker.isRunning():
            self.close_pending = True
            self.cancel_staging()
            self.statusBar().showMessage("Finishing the current row before closing…")
            event.ignore()
        else:
            event.accept()
