"""Asynchronous background worker for Google Photos OAuth 2.0 flow.

Ensures the GUI thread remains responsive while waiting for the browser redirect callback.
Allows cooperative cancellation and cleans up the ephemeral loopback server.
"""
from typing import Optional
from PySide6.QtCore import QThread, Signal
from .auth_manager import GoogleAuthManager, AuthResult


class OAuthWorker(QThread):
    """Background worker thread executing the interactive OAuth 2.0 loopback flow."""

    auth_started = Signal(str)         # Emits auth_url when browser is launched
    auth_status = Signal(str)          # Emits human-readable status updates
    auth_finished = Signal(bool, str)  # Emits (success, message_or_error)

    def __init__(
        self,
        auth_manager: GoogleAuthManager,
        timeout_seconds: int = 120,
        open_browser: bool = True,
        parent=None
    ):
        super().__init__(parent)
        self.auth_manager = auth_manager
        self.timeout_seconds = timeout_seconds
        self.open_browser = open_browser

    def cancel(self) -> None:
        """Cooperatively cancels the active authentication flow."""
        self.auth_manager.cancel_auth_flow()

    def run(self) -> None:
        """Executes the loopback server and token exchange in the background."""
        self.auth_status.emit("Opening browser for Google authorization...")

        def _on_browser(url: str):
            self.auth_started.emit(url)
            self.auth_status.emit("Waiting for Google authorization in browser...")

        result: AuthResult = self.auth_manager.start_auth_flow(
            timeout_seconds=self.timeout_seconds,
            open_browser=self.open_browser,
            on_browser_opened=_on_browser,
        )

        if result.success:
            self.auth_status.emit("Connected successfully.")
            self.auth_finished.emit(True, "Successfully connected to Google Photos.")
        else:
            err_msg = result.error_message or "Authentication failed."
            self.auth_status.emit(f"Failed: {err_msg}")
            self.auth_finished.emit(False, err_msg)
