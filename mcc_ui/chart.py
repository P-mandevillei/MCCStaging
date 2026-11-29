"""Original staging chart with a vector overlay of the visited route."""

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView

from .engine import NODE_LABELS, RowResult


CHART_PATH = Path(__file__).resolve().parent.parent / "staging_flowchart.png"
NODE_RECTS = {
    1: (1095, 263, 313, 89), 2: (1830, 257, 353, 122),
    3: (1089, 502, 313, 89), 4: (664, 475, 224, 155),
    5: (55, 378, 297, 203), 6: (942, 712, 640, 131),
    7: (1372, 960, 428, 132), 8: (2050, 956, 331, 131),
    9: (2572, 962, 281, 95), 10: (1468, 1223, 332, 95),
    11: (1468, 1409, 332, 95), 12: (686, 983, 400, 95),
    13: (703, 1219, 331, 96), 14: (701, 1406, 332, 95),
}
TERMINALS = {
    "path_iv": (2336, 162, 256, 107), "clinical_iv": (2336, 364, 258, 108),
    "path_iiib_transit": (643, 273, 251, 107),
    "path_iiib_nodes": (306, 757, 238, 111),
    "clinical_iii_transit": (124, 854, 161, 110),
    "clinical_iii": (70, 1599, 254, 109),
    "clinical_iib": (345, 1601, 251, 108),
    "clinical_iia": (617, 1601, 251, 108),
    "clinical_i": (904, 1601, 250, 108),
    "path_i": (1334, 1607, 252, 107),
    "path_iia": (1632, 1607, 251, 107),
    "path_iib": (1929, 1607, 251, 107),
    "path_iiia_negative": (2257, 1605, 251, 107),
    "path_iiia_unknown": (2572, 1605, 251, 107),
    "path_iiib_known": (2882, 1605, 250, 107),
}
# Coordinates follow the printed arrows, rather than connecting node centers.
EDGES = {
    (1, True): [(1408, 307), (1830, 307)],
    (1, False): [(1250, 352), (1250, 502)],
    (2, True): [(2183, 316), (2336, 241)],
    (2, False): [(2183, 326), (2336, 421)],
    (3, True): [(1089, 547), (888, 547)],
    (3, False): [(1250, 591), (1250, 712)],
    (4, True): [(778, 475), (778, 380)],
    (4, False): [(664, 547), (352, 547)],
    (5, True): [(206, 581), (360, 746), (425, 757)],
    (5, False): [(206, 581), (206, 854)],
    (6, True): [(1357, 843), (1538, 960)],
    (6, False): [(1160, 843), (1004, 983)],
    (7, True): [(1800, 1025), (2050, 1025)],
    (7, False): [(1632, 1092), (1632, 1223)],
    (8, True): [(2381, 1025), (2572, 1025)],
    (8, False): [(2354, 1087), (2354, 1605)],
    (9, True): [(2732, 1057), (2732, 1605)],
    (9, False): [(2853, 1015), (3043, 1015), (3043, 1605)],
    (10, True): [(1800, 1271), (2057, 1271), (2057, 1607)],
    (10, False): [(1634, 1318), (1634, 1409)],
    (11, True): [(1634, 1504), (1758, 1607)],
    (11, False): [(1634, 1504), (1515, 1607)],
    (12, True): [(686, 1054), (240, 1054), (240, 1599)],
    (12, False): [(886, 1078), (886, 1219)],
    (13, True): [(703, 1262), (497, 1262), (497, 1601)],
    (13, False): [(887, 1315), (887, 1406)],
    (14, True): [(883, 1501), (743, 1601)],
    (14, False): [(883, 1501), (1028, 1601)],
}


class ChartView(QGraphicsView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.auto_fit = True
        self.result = None
        self.show_result(None)

    def show_result(self, result: RowResult | None):
        self.result = result
        scene = self.scene()
        scene.clear()
        pixmap = QPixmap(str(CHART_PATH))
        if not pixmap.isNull():
            scene.addPixmap(pixmap)
        else:
            # Retain a readable route if the external image is moved or absent.
            for i, rect in NODE_RECTS.items():
                scene.addRect(*rect, QPen(QColor("#718096")))
                label = scene.addText(f"n{i}: {NODE_LABELS[i - 1]}", QFont("Sans", 16))
                label.setTextWidth(rect[2] - 12)
                label.setPos(rect[0] + 6, rect[1] + 6)
            for name, rect in TERMINALS.items():
                scene.addRect(*rect, QPen(QColor("#718096")))
                label = scene.addText(name.replace("_", " "), QFont("Sans", 15))
                label.setPos(rect[0], rect[1])
        scene.setSceneRect(0, 0, 3147, 1764)
        if result and result.nodes and result.outcome == "OK":
            color = QColor("#db2777")
            pen = QPen(color, 10, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            path = QPainterPath()
            path.moveTo(1252, 138)
            path.lineTo(1252, 263)
            scene.addPath(path, pen)
            for i in result.visited:
                answer = result.nodes[i - 1]
                rect = QRectF(*NODE_RECTS[i])
                scene.addRect(rect, QPen(color, 6), QColor(219, 39, 119, 20))
                points = EDGES[(i, answer)]
                path = QPainterPath()
                path.moveTo(*points[0])
                for point in points[1:]:
                    path.lineTo(*point)
                scene.addPath(path, pen)
                badge = scene.addText(f"n{i} · {'YES' if answer else 'NO'}", QFont("Sans", 16, QFont.Weight.Bold))
                badge.setDefaultTextColor(color)
                badge.setPos(rect.x(), rect.y() - 37)
                badge.setToolTip(NODE_LABELS[i - 1])
            scene.addRect(QRectF(*TERMINALS[result.terminal]), QPen(color, 9), QColor(219, 39, 119, 35))
        self.auto_fit = True
        self.fit_chart()

    def fit_chart(self):
        self.auto_fit = True
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def zoom(self, factor):
        self.auto_fit = False
        self.scale(factor, factor)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.2 if event.angleDelta().y() > 0 else 1 / 1.2)
            event.accept()
        else:
            super().wheelEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.auto_fit:
            self.fit_chart()
