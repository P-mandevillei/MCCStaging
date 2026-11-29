"""Offscreen integration tests; require the PySide6 project dependency."""

import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    import pandas as pd
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QDropEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from mcc_ui.chart import ChartView, EDGES, NODE_RECTS, TERMINALS
    from mcc_ui.engine import decision_trace, stage_rows
    from mcc_ui.window import MainWindow, MappingEdit, column_mime


@unittest.skipUnless(HAS_QT, "PySide6 is not installed")
class WorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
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

    def test_column_drop_uses_advanced_expression(self):
        editor = MappingEdit()
        mime = column_mime("tumor's size")
        event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction,
                           mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
        editor.dropEvent(event)
        self.assertEqual(editor.text(), 'col["tumor\'s size"]')
        self.assertTrue(event.isAccepted())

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
            self.assertEqual(pd.read_csv(simple).shape, (5, 2))
            self.assertEqual(pd.read_csv(full).outcome.iloc[3], "ERROR")
        self.window.editors["primary_size"].setText("2")
        self.assertFalse(self.window.export_button.isEnabled())
        self.assertEqual(self.window.results, [])

    def test_hidden_rows_sorting_datatypes_and_staging(self):
        self.load_sample()
        self.window.change_type("primary_size", "Integer")
        self.assertIn("Type error", self.window.model.data(self.window.model.index(0, 2)))
        self.window.change_type("primary_size", "Number")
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
