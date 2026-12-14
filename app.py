"""CiteLens desktop application entry point (Python + PyQt6)."""
from __future__ import annotations

import sys

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication

from citelens import APP_NAME, APP_VERSION
from citelens.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setFont(QFont("Segoe UI", 10))

    win = MainWindow()
    win.show()
    if len(sys.argv) > 1:
        win.open_project_folder(sys.argv[1])
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
