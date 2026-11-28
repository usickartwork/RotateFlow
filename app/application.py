"""Application lifecycle and bootstrap for RotateFlow."""
import sys
import signal
from typing import Optional, List
from PySide6.QtCore import Qt, QCoreApplication
from PySide6.QtWidgets import QApplication
from storage.database import DatabaseManager
from core.settings import SettingsManager
from ui.main_window import MainWindow
from ui.styles import MACOS_STYLE


class RotateFlowApplication:
    """Manages application lifecycle, dependency injection, and window presentation."""

    def __init__(self, argv: Optional[List[str]] = None, db_path: Optional[str] = None, config_path: Optional[str] = None):
        self.argv = argv or sys.argv
        self.app = QApplication.instance()
        if self.app is None:
            self.app = QApplication(self.argv)

        self._configure_metadata()
        self.app.setStyle("Fusion")
        self.app.setStyleSheet(MACOS_STYLE)

        # Initialize storage and settings
        self.db = DatabaseManager(db_path)
        self.settings_mgr = SettingsManager(config_path)

        # Initialize main window
        self.main_window = MainWindow(self.db, self.settings_mgr)

        # Allow graceful exit on Ctrl+C / SIGINT
        signal.signal(signal.SIGINT, signal.SIG_DFL)

    def _configure_metadata(self) -> None:
        self.app.setApplicationName("RotateFlow")
        self.app.setApplicationDisplayName("RotateFlow")
        self.app.setOrganizationName("RotateFlow")
        self.app.setOrganizationDomain("rotateflow.local")

    def run(self) -> int:
        """Show main window and enter Qt event loop."""
        self.main_window.show()
        return self.app.exec()
