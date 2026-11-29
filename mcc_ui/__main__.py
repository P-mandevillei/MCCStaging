import argparse
import sys

from PySide6.QtWidgets import QApplication

from .window import MainWindow


def main():
    parser = argparse.ArgumentParser(description="MCC CSV mapping and staging workbench")
    parser.add_argument("csv", nargs="?", help="Optional CSV to open on startup")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("MCC Staging Workbench")
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    if args.csv:
        window.load_csv(args.csv)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
