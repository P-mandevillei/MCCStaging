"""Offscreen integration tests; require the PySide6 project dependency."""

import ast
import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    import pandas as pd
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QColor, QDropEvent, QPalette, QStandardItemModel
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QAbstractItemView, QDockWidget, QLabel, QMessageBox, QPushButton, QTableView, QToolButton, QVBoxLayout, QWidget
    from mcc_ui.chart import ChartView, EDGES, NODE_RECTS, TERMINALS
    from mcc_ui.engine import decision_trace, export_frame, stage_rows
    from mcc_ui.window import ColumnSearch, DatatypeHeader, MainWindow, MappingEdit, column_mime


@unittest.skipUnless(HAS_QT, "PySide6 is not installed")
class DatatypeHeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.table = QTableView()
        self.header = DatatypeHeader(self.table)
        self.table.setHorizontalHeader(self.header)
        self.model = QStandardItemModel(2, 8)
        self.names = ["tumor's size", "nodes", "distant", "primary", "SLNB", "site", "extra"]
        self.model.setHorizontalHeaderLabels(["Staging result", *self.names])
        self.table.setModel(self.model)
        self.header.setDefaultSectionSize(150)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
        self.table.horizontalScrollBar().valueChanged.connect(self.header.position_selectors)
        self.header.set_columns(dict.fromkeys(self.names, "Auto"))
        self.table.resize(550, 250)
        self.table.show()
        self.app.processEvents()

    def tearDown(self):
        self.table.close()
        self.table.deleteLater()
        self.app.processEvents()

    def assert_selectors_aligned(self):
        for section, name in enumerate(self.names, 1):
            combo = self.header.selectors[name]
            if combo.isVisible():
                self.assertEqual(combo.x(), self.header.sectionViewportPosition(section) + 4)
                self.assertEqual(combo.width(), self.header.sectionSize(section) - 8)
                self.assertLessEqual(combo.geometry().bottom(), self.header.viewport().height())

    def test_selectors_follow_resizing_scrolling_and_moving_columns(self):
        self.assertEqual(len(self.header.selectors), 7)
        self.assert_selectors_aligned()
        self.header.resizeSection(1, 220)
        self.app.processEvents()
        self.assert_selectors_aligned()
        self.table.horizontalScrollBar().setValue(self.table.horizontalScrollBar().maximum())
        self.app.processEvents()
        self.assertTrue(self.header.selectors[self.names[0]].visibleRegion().isEmpty())
        self.assertFalse(self.header.selectors[self.names[-1]].visibleRegion().isEmpty())
        self.assert_selectors_aligned()
        self.header.moveSection(1, 4)
        self.app.processEvents()
        self.assert_selectors_aligned()

    def test_dropdown_updates_once_without_sorting_and_survives_model_reset(self):
        changes, sorts = [], []
        self.header.datatype_changed.connect(lambda *args: changes.append(args))
        self.header.sortIndicatorChanged.connect(lambda *args: sorts.append(args))
        combo = self.header.selectors[self.names[0]]
        combo.setFocus()
        QTest.keyClick(combo, Qt.Key.Key_End)
        self.assertEqual(changes, [(self.names[0], "Boolean")])
        self.assertEqual(sorts, [])
        self.model.clear()
        self.model.setColumnCount(8)
        self.model.setHorizontalHeaderLabels(["Staging result", *self.names])
        datatypes = dict.fromkeys(self.names, "Auto")
        datatypes[self.names[0]] = "Integer"
        self.header.set_columns(datatypes)
        self.app.processEvents()
        self.assertIs(self.header.selectors[self.names[0]], combo)
        self.assertEqual(combo.currentText(), "Integer")
        self.assertEqual(len(changes), 1)
        self.assert_selectors_aligned()
        # Replacing the imported CSV removes editors belonging to old columns.
        self.header.set_columns({"replacement": "Text"})
        self.assertEqual(list(self.header.selectors), ["replacement"])

    def test_column_name_click_still_sorts(self):
        self.model.setData(self.model.index(0, 1), 2)
        self.model.setData(self.model.index(1, 1), 1)
        QTest.mouseClick(self.header.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(self.header.sectionViewportPosition(1) + 30, 10))
        self.assertEqual(self.header.sortIndicatorSection(), 1)
        self.assertEqual(self.model.data(self.model.index(0, 1)), 1)

    def test_column_name_can_be_dragged_to_mapping_editor(self):
        start = QPoint(self.header.sectionViewportPosition(1) + 30, 10)
        with patch("mcc_ui.window.QDrag") as drag_class:
            QTest.mousePress(self.header.viewport(), Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(self.header.viewport(), start + QPoint(30, 0))
            QTest.mouseRelease(self.header.viewport(), Qt.MouseButton.LeftButton,
                               pos=start + QPoint(30, 0))
            drag_class.assert_called_once_with(self.header)
            mime = drag_class.return_value.setMimeData.call_args.args[0]
            self.assertEqual(mime.text(), 'col["tumor\'s size"]')
            drag_class.return_value.exec.assert_called_once_with(Qt.DropAction.CopyAction)


@unittest.skipUnless(HAS_QT, "PySide6 is not installed")
class ColumnSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.host = QWidget()
        layout = QVBoxLayout(self.host)
        self.table = QTableView()
        self.header = DatatypeHeader(self.table)
        self.table.setHorizontalHeader(self.header)
        self.model = QStandardItemModel(3, 8)
        self.names = ["Patient ID", "Tumor Size", "positive_nodes", "node count",
                      "metastasis", "Another Size", "patient's notes"]
        self.model.setHorizontalHeaderLabels(["Staging result", *self.names])
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
        self.header.setDefaultSectionSize(150)
        self.header.set_columns(dict.fromkeys(self.names, "Auto"))
        self.table.horizontalScrollBar().valueChanged.connect(self.header.position_selectors)
        self.search = ColumnSearch(self.table, self.host)
        layout.addWidget(self.search)
        layout.addWidget(self.table)
        self.host.resize(550, 280)
        self.host.show()
        self.host.activateWindow()
        self.table.setFocus()
        self.app.processEvents()

    def tearDown(self):
        self.host.close()
        self.host.deleteLater()
        self.app.processEvents()

    def test_ctrl_f_partial_names_navigation_and_escape(self):
        self.assertFalse(self.search.isVisible())
        QTest.keyClick(self.table, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertTrue(self.search.isVisible())
        self.assertTrue(self.search.query.hasFocus())
        QTest.keyClicks(self.search.query, "sIzE")
        self.app.processEvents()
        self.assertEqual(self.search.count.text(), "1/2")
        self.assertEqual(self.header.search_section, 2)
        QTest.keyClick(self.search.query, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertEqual(self.search.count.text(), "2/2")
        self.assertEqual(self.header.search_section, 6)
        self.assertFalse(self.header.selectors["Another Size"].visibleRegion().isEmpty())
        QTest.keyClick(self.search.query, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.search.count.text(), "1/2")
        self.search.previous.click()
        self.assertEqual(self.search.count.text(), "2/2")
        QTest.keyClick(self.search.query, Qt.Key.Key_Escape)
        self.assertFalse(self.search.isVisible())
        self.assertEqual(self.header.search_section, -1)
        self.assertTrue(self.table.hasFocus())

    def test_no_matches_clear_and_search_preserve_table_state(self):
        self.table.selectRow(1)
        selected = [(i.row(), i.column()) for i in self.table.selectionModel().selectedIndexes()]
        self.header.selectors["Tumor Size"].setCurrentText("Number")
        self.search.open_search()
        self.search.query.setText("size")
        self.search.next.click()
        self.search.query.setText("Staging result")
        self.assertEqual(self.search.count.text(), "No matches")
        self.assertFalse(self.search.next.isEnabled())
        self.assertFalse(self.search.previous.isEnabled())
        self.assertEqual(self.header.search_section, -1)
        self.search.query.clear()
        self.assertEqual(self.search.count.text(), "")
        self.search.query.setText("patient's")
        self.assertEqual(self.search.count.text(), "1/1")
        self.assertEqual(self.header.search_section, 7)
        self.assertEqual([(i.row(), i.column()) for i in self.table.selectionModel().selectedIndexes()], selected)
        self.assertEqual(self.header.sortIndicatorSection(), -1)
        self.assertEqual(self.header.selectors["Tumor Size"].currentText(), "Number")

    def test_search_handles_empty_tables_new_columns_and_pixel_scrolling(self):
        self.search.open_search()
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.model.setRowCount(0)
        self.search.query.setText("notes")
        self.app.processEvents()
        self.assertEqual(self.header.search_section, 7)
        self.assertFalse(self.header.selectors["patient's notes"].visibleRegion().isEmpty())
        self.model.clear()
        self.model.setColumnCount(2)
        self.model.setHorizontalHeaderLabels(["Staging result", "NEW NOTES"])
        self.header.set_columns({"NEW NOTES": "Text"})
        self.app.processEvents()
        self.assertEqual(self.search.count.text(), "1/1")
        self.assertEqual(self.header.search_section, 1)
        self.assertFalse(self.header.selectors["NEW NOTES"].visibleRegion().isEmpty())
        self.model.clear()
        self.assertEqual(self.search.count.text(), "No matches")


@unittest.skipUnless(HAS_QT, "PySide6 is not installed")
class WorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        confirmation = patch("mcc_ui.window.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes)
        self.exit_confirmation = confirmation.start()
        self.addCleanup(confirmation.stop)
        self.window = MainWindow()
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        if self.window.worker:
            self.window.cancel_staging()
            self.wait_for_worker()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def wait_for_worker(self):
        deadline = time.monotonic() + 8
        while self.window.worker and time.monotonic() < deadline:
            self.app.processEvents()
            QTest.qWait(10)
        self.assertIsNone(self.window.worker, "Staging worker did not finish")

    def load_sample(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "sample_patients.csv"
        self.assertTrue(self.window.load_csv(str(path)))
        self.window.match_names()
        self.app.processEvents()

    def test_exit_confirmation_can_keep_the_app_open(self):
        self.exit_confirmation.return_value = QMessageBox.StandardButton.No
        self.assertFalse(self.window.close())
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window.close_pending)
        self.assertEqual(self.exit_confirmation.call_args.args[-1], QMessageBox.StandardButton.No)
        self.exit_confirmation.return_value = QMessageBox.StandardButton.Yes
        self.assertTrue(self.window.close())
        self.assertFalse(self.window.isVisible())

    def test_confirmed_exit_waits_for_worker_without_prompting_twice(self):
        worker = Mock()
        worker.isRunning.return_value = True
        self.window.worker = worker
        with patch.object(self.window, "cancel_staging") as cancel:
            self.exit_confirmation.return_value = QMessageBox.StandardButton.No
            self.assertFalse(self.window.close())
            cancel.assert_not_called()
            self.assertFalse(self.window.close_pending)
            self.exit_confirmation.reset_mock()
            self.exit_confirmation.return_value = QMessageBox.StandardButton.Yes
            self.assertFalse(self.window.close())
            cancel.assert_called_once_with()
            self.assertTrue(self.window.close_pending)
            self.window.worker_finished()
        self.assertFalse(self.window.isVisible())
        self.exit_confirmation.assert_called_once()

    def test_column_drop_uses_advanced_expression(self):
        editor = MappingEdit()
        mime = column_mime("tumor's size")
        event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction,
                           mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
        editor.dropEvent(event)
        self.assertEqual(editor.text(), 'col["tumor\'s size"]')
        self.assertTrue(event.isAccepted())

    def test_readable_labels_keep_internal_names_in_hover_and_controls_share_row(self):
        from mcc_ui.engine import FIELD_LABELS, PATIENT_FIELDS
        labels = {label.toolTip(): label.text() for label in self.window.right.findChildren(QLabel)
                  if label.toolTip() in PATIENT_FIELDS}
        self.assertEqual(labels, FIELD_LABELS)
        buttons = {button.text(): button for kind in (QPushButton, QToolButton)
                   for button in self.window.right.findChildren(kind)}
        y = [buttons[name].geometry().center().y()
             for name in ("Match columns", "Clear mappings", "Boolean / missing-value mapping")]
        self.assertLessEqual(max(y) - min(y), 1)

    def test_index_mapping_staging_and_reordered_import_match_selected_source_row(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.csv"
            source.write_text("record,primary_size,has_known_primary\n001,1,true\n002,3,true\n003,1,true\n", encoding="utf-8")
            self.assertTrue(self.window.load_csv(source))
            self.window.match_names()
            self.window.editors["id"].setText("col['record']")
            self.window.preview()
            self.assertEqual(self.window.previews["id"].text(), "001")
            self.window.table.sortByColumn(1, Qt.SortOrder.DescendingOrder)
            self.window.table.selectRow(0)
            self.window.start_staging()
            self.wait_for_worker()
            self.assertIn("id 003", self.window.selection_title.text())
            replay = {}
            exec(self.window.run_command, replay)
            self.assertEqual([r.row_id for r in replay["results"]], ["001", "002", "003"])
            imported = root / "import.csv"
            imported.write_text("id,stage_type,stage_number\n003,Clinical,IV\n001,Clinical,I\n", encoding="utf-8")
            self.assertTrue(self.window.load_results(imported))
            self.assertTrue(self.window.results_attached)
            self.assertEqual([r.position for r in self.window.results], [2, 0])
            self.window.result_selected(0, 0)
            self.assertEqual(self.window.current_position, 2)
            self.assertIn("id 003", self.window.selection_title.text())
            self.window.result_selected(1, 0)
            self.assertEqual(self.window.current_position, 0)
            self.assertIn("id 001", self.window.selection_title.text())
            self.assertEqual(self.window.result_table.item(0, 0).text(), "003")
            exported = root / "export.csv"
            self.assertTrue(self.window.save_export(exported, True))
            before = exported.read_bytes()
            exec(self.window.last_command, {})
            self.assertEqual(exported.read_bytes(), before)
            imported.write_text("stage_type,stage_number\nClinical,I\nClinical,IIA\nClinical,I\n", encoding="utf-8")
            self.assertTrue(self.window.load_results(imported))
            self.assertEqual([r.row_id for r in self.window.results], ["1", "2", "3"])
            self.window.result_selected(1, 0)
            self.assertEqual(self.window.current_position, 1)

    def test_duplicate_imported_ids_do_not_attach_to_source_rows(self):
        self.load_sample()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.csv"
            path.write_text("id,stage_type\n1,Clinical\n1,Clinical\n", encoding="utf-8")
            self.assertTrue(self.window.load_results(path))
            self.assertFalse(self.window.results_attached)

    def test_analysis_folder_restores_settings_results_and_can_rerun_after_moving(self):
        self.assertFalse(self.window.export_analysis_action.isEnabled())
        menus = [action.menu() for action in self.window.import_button.menu().actions() if action.menu()]
        self.assertIn("Analysis folder", [menu.title() for menu in menus])
        self.load_sample()
        self.window.change_type("primary_size", "Number")
        self.window.editors["id"].setText("col['primary_size']")  # Duplicate IDs retain explicit source rows.
        self.window.set_hidden({1, 3})
        self.window.skip_hidden.setChecked(False)
        self.window.status_combos["missing"].setCurrentIndex(3)
        self.window.table.selectRow(1)  # Visible source row 3.
        self.window.start_staging()
        self.wait_for_worker()
        self.assertTrue(self.window.export_analysis_action.isEnabled())
        expected_raw = self.window.raw.copy()
        expected_types = dict(self.window.types)
        expected_mappings = self.window.mappings()
        expected_results = export_frame(self.window.results, True)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "analysis"
            self.assertTrue(self.window.save_analysis(folder))
            moved = Path(directory) / "moved analysis"
            folder.rename(moved)
            replacement = Path(directory) / "other.csv"
            replacement.write_text("unrelated\n1\n", encoding="utf-8")
            self.window.clear_mappings()
            self.window.skip_hidden.setChecked(True)
            self.assertTrue(self.window.load_csv(replacement))
            self.assertTrue(self.window.load_analysis(moved))
            pd.testing.assert_frame_equal(self.window.raw, expected_raw)
            self.assertEqual(self.window.types, expected_types)
            self.assertEqual(self.window.mappings(), expected_mappings)
            self.assertEqual(self.window.proxy.hidden, {1, 3})
            self.assertFalse(self.window.skip_hidden.isChecked())
            self.assertEqual(self.window.status_mapping().missing, -2)
            self.assertEqual(self.window.current_position, 2)
            self.assertTrue(self.window.results_attached)
            self.assertEqual(self.window.source_path, str(moved.resolve() / "source.csv"))
            pd.testing.assert_frame_equal(export_frame(self.window.results, True), expected_results)
            replay = {}
            exec(self.window.run_command, replay)
            pd.testing.assert_frame_equal(export_frame(replay["results"], True), expected_results)
            self.window.start_staging()
            self.wait_for_worker()
            pd.testing.assert_frame_equal(export_frame(self.window.results, True), expected_results)
            self.window.editors["primary_size"].setText("2")
            self.assertFalse(self.window.export_analysis_action.isEnabled())

    def test_invalid_analysis_folder_preserves_current_session(self):
        self.load_sample()
        self.window.start_staging()
        self.wait_for_worker()
        original_raw = self.window.raw
        original_results = self.window.results
        original_types = dict(self.window.types)
        original_mappings = self.window.mappings()
        original_source = self.window.source_path
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "analysis"
            self.assertTrue(self.window.save_analysis(folder))
            (folder / "mapping_rules.py").write_text("invalid python !", encoding="utf-8")
            self.assertFalse(self.window.load_analysis(folder))
        self.assertIs(self.window.raw, original_raw)
        self.assertIs(self.window.results, original_results)
        self.assertEqual(self.window.types, original_types)
        self.assertEqual(self.window.mappings(), original_mappings)
        self.assertEqual(self.window.source_path, original_source)
        self.assertTrue(self.window.export_analysis_action.isEnabled())

    def test_analysis_keeps_selection_on_a_source_row_without_an_imported_result(self):
        self.load_sample()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sparse = root / "sparse.csv"
            sparse.write_text("source_row,stage_type,stage_number\n2,Clinical,I\n", encoding="utf-8")
            self.assertTrue(self.window.load_results(sparse))
            self.window.table.selectRow(0)
            folder = root / "analysis"
            self.assertTrue(self.window.save_analysis(folder))
            self.assertTrue(self.window.load_analysis(folder))
            self.assertEqual(self.window.current_position, 0)
            self.assertIn("Source row 1", self.window.selection_title.text())
            self.assertIn("not staged", self.window.selection_title.text())

    def test_profiles_before_source_csv_and_advanced_script_round_trip(self):
        from mcc_ui.fileio import read_datatypes, read_rules
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            types = root / "types.json"
            types.write_text('{"size": "Number", "missing column": "Text"}', encoding="utf-8")
            self.assertTrue(self.window.load_datatypes(types))
            self.assertEqual(self.window.pending_types["size"], "Number")
            self.assertTrue(self.window.save_datatypes(root / "saved.json"))
            self.assertEqual(read_datatypes(root / "saved.json"), self.window.pending_types)
            source = "import math\ndef primary_size(row):\n    return math.sqrt(float(row['size']))\n"
            script = root / "rules.py"
            script.write_text(source, encoding="utf-8")
            self.assertTrue(self.window.load_rules(script))
            self.assertEqual(self.window.script_source, source)
            self.assertTrue(self.window.script_button.isVisible())
            self.assertTrue(self.window.editors["primary_size"].isReadOnly())
            exported = root / "saved.py"
            self.assertTrue(self.window.save_rules(exported))
            self.assertIn(source.strip(), read_rules(exported).source)
            # The operation log must be runnable Python, including multi-line rules.
            ast.parse(self.window.last_command)
            exec(self.window.last_command, {})
            self.window.clear_mappings()
            self.assertIsNone(self.window.script_source)
            self.assertIsNone(self.window.pending_rules)
            self.assertFalse(self.window.editors["primary_size"].isReadOnly())

    def test_results_import_without_source_partial_diagnostics_and_reexport(self):
        from mcc_ui.fileio import read_results
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "saved.csv"
            path.write_text("source_row,stage_type,stage_number,n1\n7,Clinical,IV,1\n12,Pathological,I,0\n", encoding="utf-8")
            self.assertTrue(self.window.load_results(path))
            self.assertFalse(self.window.results_attached)
            self.assertEqual(self.window.result_table.rowCount(), 2)
            self.window.result_selected(1, 0)
            self.assertIn("Source row 12", self.window.selection_title.text())
            self.assertIn("Pathological Stage I", self.window.selection_title.text())
            self.assertEqual(self.window.detail_stack.currentIndex(), 1)
            self.assertIn("UNKNOWN", self.window.details.toPlainText())
            self.assertTrue(self.window.export_button.isEnabled())
            exported = root / "copy.csv"
            self.assertTrue(self.window.save_export(exported, True))
            self.assertEqual([r.position for r in read_results(exported).results], [6, 11])
            before = exported.read_bytes()
            exec(self.window.last_command, {})
            self.assertEqual(exported.read_bytes(), before)
            bad = root / "bad.csv"
            bad.write_text("unrelated\nvalue\n", encoding="utf-8")
            old = self.window.results
            self.assertFalse(self.window.load_results(bad))
            self.assertIs(self.window.results, old)

    def test_profile_import_applies_matching_columns_and_defaults_missing_rules(self):
        self.load_sample()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "types.json"
            path.write_text('{"primary_size": "Number", "absent": "Integer"}', encoding="utf-8")
            self.assertTrue(self.window.load_datatypes(path))
            self.assertEqual(self.window.types["primary_size"], "Number")
            self.assertEqual(self.window.types["has_known_primary"], "Auto")
            rules = root / "rules.py"
            rules.write_text('MAPPINGS = {"primary_size": "absent", "has_known_primary": "True"}', encoding="utf-8")
            self.assertTrue(self.window.load_rules(rules))
            self.assertEqual(self.window.editors["primary_size"].text(), "status.UNKNOWN")
            self.assertIn("absent", self.window.log.toPlainText())
            self.window.preview()
            self.assertEqual(self.window.previews["primary_size"].text(), "UNKNOWN")

    def test_imported_sparse_results_match_source_row_not_table_index(self):
        self.load_sample()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sparse.csv"
            path.write_text("source_row,stage_type,stage_number\n4,Clinical,I\n2,Pathological,IV\n", encoding="utf-8")
            self.assertTrue(self.window.load_results(path))
            self.assertTrue(self.window.results_attached)
            self.window.result_selected(0, 0)
            self.assertEqual(self.window.current_position, 3)
            self.assertIn("Clinical Stage I", self.window.selection_title.text())
            self.window.result_selected(1, 0)
            self.assertEqual(self.window.current_position, 1)
            self.assertIn("Pathological Stage IV", self.window.selection_title.text())

    def test_advanced_script_preview_worker_and_logged_replay(self):
        self.load_sample()
        script = Path(__file__).resolve().parents[1] / "examples" / "mapping_rules.py"
        self.assertTrue(self.window.load_rules(script))
        self.window.preview()
        self.assertEqual(self.window.previews["primary_size"].text(), "Number(1.5)")
        self.window.start_staging()
        self.wait_for_worker()
        self.assertEqual([r.stage_number for r in self.window.results], ["I", "IIA", "IV", "", "IIIA"])
        replay = {}
        exec(self.window.run_command, replay)
        self.assertEqual([r.outcome for r in replay["results"]], [r.outcome for r in self.window.results])
        self.assertEqual(replay["script_source"], script.read_text(encoding="utf-8"))

    def test_empty_cell_logic_previews_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty-values.csv"
            path.write_text("size,known\n,true\n3,true\n", encoding="utf-8")
            self.assertTrue(self.window.load_csv(str(path)))
            self.window.editors["has_known_primary"].setText("known")
            self.window.editors["primary_size"].setText("size")
            self.window.editors["has_dist_met"].setText("status.YES if int(size) > 5 else status.NO")
            self.window.table.selectRow(0)
            self.window.preview()
            self.assertEqual(self.window.previews["has_dist_met"].text(), "UNKNOWN")
            self.assertEqual(self.window.previews["primary_size"].text(), "UNKNOWN")
            self.assertNotIn("error", self.window.preview_note.text())
            self.window.start_staging()
            self.wait_for_worker()
            self.assertEqual([r.outcome for r in self.window.results], ["OK", "OK"])

    def test_three_panes_resize_hide_and_restore(self):
        self.assertEqual(len(self.window.findChildren(QDockWidget)), 3)
        self.assertTrue(self.window.table.isVisible())
        self.assertIs(self.window.table.horizontalHeader(), self.window.datatype_header)

        data, mapping, output = self.window.panes
        old_width = data.width()
        self.window.resizeDocks([data, mapping], [450, 1000], Qt.Orientation.Horizontal)
        self.app.processEvents()
        self.assertLess(data.width(), old_width)
        old_height = output.height()
        self.window.resizeDocks([data, output], [350, 600], Qt.Orientation.Vertical)
        self.app.processEvents()
        self.assertGreater(output.height(), old_height)

        for pane in self.window.panes:
            pane.close()
            self.assertFalse(pane.isVisible())
            self.assertFalse(pane.toggleViewAction().isChecked())
        data.toggleViewAction().trigger()
        self.assertTrue(data.isVisible())
        self.window.reset_layout()
        self.assertTrue(all(pane.isVisible() for pane in self.window.panes))
        self.assertTrue(all(not pane.isFloating() for pane in self.window.panes))

    def test_light_theme_overrides_system_dark_palette(self):
        old_palette = self.app.palette()
        dark = QPalette(old_palette)
        for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base,
                     QPalette.ColorRole.Button):
            dark.setColor(role, QColor("#000000"))
        dark.setColor(QPalette.ColorRole.Text, QColor("#ffffff"))
        try:
            self.app.setPalette(dark)
            window = MainWindow()
            window.show()
            self.app.processEvents()
            for widget in (window.table, window.log, window.details):
                self.assertGreater(widget.palette().color(QPalette.ColorRole.Base).lightness(), 220)
                self.assertLess(widget.palette().color(QPalette.ColorRole.Text).lightness(), 90)
            window.close()
            window.deleteLater()
        finally:
            self.app.setPalette(old_palette)

    def test_logged_commands_replay_settings_results_and_exports(self):
        self.load_sample()
        self.window.change_type("primary_size", "Number")
        self.window.set_hidden({1, 3})
        self.window.status_combos["missing"].setCurrentIndex(4)
        self.window.start_staging()
        self.wait_for_worker()
        command = self.window.run_command
        replay = {}
        exec(command, replay)
        pd.testing.assert_frame_equal(replay["frame"], self.window.model.frame)
        pd.testing.assert_frame_equal(export_frame(replay["results"], True),
                                      export_frame(self.window.results, True))
        self.assertEqual(replay["excluded"], {1, 3})
        self.assertEqual(replay["status_mapping"].missing, -3)
        self.assertIn(command, self.window.log.toPlainText())
        self.window.copy_command.click()
        self.assertEqual(self.app.clipboard().text(), command)

        # Quotes, spaces and backslashes in paths must survive copy/paste.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "patient's staging results.csv"
            self.assertTrue(self.window.save_export(str(path), True))
            expected = path.read_bytes()
            path.unlink()
            exec(self.window.last_command, {})
            self.assertEqual(path.read_bytes(), expected)

    def test_command_syntax_preserves_paths_names_and_expressions(self):
        path = str(Path(tempfile.gettempdir()) / "patient's input data.csv")
        self.window.source_path = path
        self.window.types = {"tumor's size": "Number"}
        expression = 'status.YES if col["tumor\'s size"] > 2 else status.NO'
        self.window.editors["has_dist_met"].setText(expression)
        self.window.proxy.hidden = {1, 3}
        command = self.window.python_command(stage=True)
        tree = ast.parse(command)
        values = {node.targets[0].id: node.value for node in tree.body
                  if isinstance(node, ast.Assign)}
        self.assertEqual(ast.literal_eval(values["raw"].args[0]), path)
        self.assertEqual(ast.literal_eval(values["types"]), {"tumor's size": "Number"})
        self.assertEqual(ast.literal_eval(values["mappings"])["has_dist_met"], expression)
        self.assertEqual(ast.literal_eval(values["hidden_rows"]), [1, 3])
        self.window.log_command("Auto-stage", command)
        self.window.copy_command.click()
        self.assertEqual(self.app.clipboard().text(), command)

    def test_logged_cancelled_run_replays_interruption_and_exclusions(self):
        self.load_sample()
        self.window.set_hidden({1, 3})
        self.window.run_command = self.window.python_command(stage=True)
        cancellation = iter([False, True, True])
        results = stage_rows(self.window.model.frame, self.window.mappings(),
                             self.window.status_mapping(), {1, 3},
                             cancelled=lambda: next(cancellation))
        self.window.staging_complete(results)
        replay = {}
        exec(self.window.run_command, replay)
        self.assertEqual([r.outcome for r in replay["results"]],
                         ["OK", "SKIPPED", "CANCELLED", "SKIPPED", "CANCELLED"])
        pd.testing.assert_frame_equal(export_frame(replay["results"], True),
                                      export_frame(results, True))

    def test_import_failure_keeps_existing_dataset(self):
        self.load_sample()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty.csv"
            path.write_text("")
            self.assertFalse(self.window.load_csv(str(path)))
        self.assertEqual(len(self.window.raw), 5)
        self.assertIn("Import failed", self.window.log.toPlainText())
        self.assertEqual(self.window.output_tabs.currentIndex(), 1)

    def test_import_stage_select_error_export_and_invalidation(self):
        self.load_sample()
        self.window.start_staging()
        self.wait_for_worker()
        results = self.window.results
        self.assertEqual([r.outcome for r in results], ["OK", "OK", "OK", "ERROR", "OK"])
        self.assertEqual([r.stage_number for r in results], ["I", "IIA", "IV", "", "IIIA"])
        self.assertTrue(self.window.export_button.isEnabled())
        self.assertEqual(self.window.previews["has_known_primary"].text(), "YES")
        self.assertEqual(self.window.previews["has_dist_met"].text(), "NO")
        self.window.show_row_result(0)
        self.assertEqual(self.window.detail_stack.currentIndex(), 0)
        self.assertIs(self.window.chart.result, results[0])
        self.assertIn("Clinical Stage I", self.window.selection_title.text())
        self.window.show_row_result(3)
        self.assertEqual(self.window.detail_stack.currentIndex(), 1)
        self.assertIn("validation failed", self.window.row_error.toPlainText())
        with tempfile.TemporaryDirectory() as directory:
            simple = Path(directory) / "simple.csv"
            full = Path(directory) / "full.csv"
            self.assertTrue(self.window.save_export(str(simple)))
            self.assertTrue(self.window.save_export(str(full), True))
            self.assertEqual(pd.read_csv(simple).shape, (5, 3))
            self.assertEqual(pd.read_csv(full).outcome.iloc[3], "ERROR")
        self.window.editors["primary_size"].setText("2")
        self.assertFalse(self.window.export_button.isEnabled())
        self.assertEqual(self.window.results, [])

    def test_hidden_rows_sorting_datatypes_and_staging(self):
        self.load_sample()
        combo = self.window.datatype_header.selectors["primary_size"]
        combo.setCurrentText("Integer")
        self.assertEqual(self.window.types["primary_size"], "Integer")
        self.assertIn("Type error", self.window.model.data(self.window.model.index(0, 2)))
        self.assertIs(self.window.datatype_header.selectors["primary_size"], combo)
        combo.setCurrentText("Number")
        self.window.set_hidden({1, 3})
        self.assertEqual(self.window.proxy.rowCount(), 3)
        self.window.table.sortByColumn(2, Qt.SortOrder.DescendingOrder)
        self.window.table.selectRow(0)
        source_position = self.window.proxy.mapToSource(self.window.proxy.index(0, 0)).row()
        self.assertEqual(self.window.current_position, source_position)
        self.window.start_staging()
        self.wait_for_worker()
        self.assertEqual(self.window.results[1].outcome, "SKIPPED")
        self.assertEqual(self.window.results[3].outcome, "SKIPPED")
        self.window.skip_hidden.setChecked(False)
        self.window.start_staging()
        self.wait_for_worker()
        self.assertEqual(self.window.results[1].outcome, "OK")
        self.assertEqual(self.window.results[3].outcome, "ERROR")
        self.window.set_hidden(set())
        self.assertEqual(self.window.proxy.rowCount(), 5)

    def test_overlays_cover_every_trace_and_resize(self):
        # Exercise every terminal with synthetic node values; chart rendering
        # never substitutes these values for real staging results in the UI.
        import itertools
        from mcc_ui.engine import RowResult
        seen = set()
        for nodes in itertools.product((False, True), repeat=14):
            visited, terminal = decision_trace(list(nodes))
            if terminal in seen:
                continue
            seen.add(terminal)
            self.assertIn(terminal, TERMINALS)
            for number in visited:
                self.assertIn(number, NODE_RECTS)
                self.assertIn((number, nodes[number - 1]), EDGES)
            result = RowResult(0, outcome="OK", nodes=list(nodes), visited=visited, terminal=terminal)
            self.window.chart.show_result(result)
            self.assertGreater(len(self.window.chart.scene().items()), 1)
        self.assertEqual(len(seen), 15)
        self.window.resize(1200, 800)
        self.window.chart.fit_chart()
        self.app.processEvents()
        self.assertFalse(self.window.grab().isNull())


if __name__ == "__main__":
    unittest.main()
