"""Settings and external workspace configuration dialog for RotateFlow."""
import os
from typing import Optional
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFileDialog,
    QGroupBox, QLineEdit, QMessageBox, QWidget
)
from core.settings import SettingsManager, WorkspaceStatus
from core.token_storage import TokenStorage
from core.auth_manager import GoogleAuthManager
from core.auth_worker import OAuthWorker


class SettingsDialog(QDialog):
    """Dialog allowing user to designate workspace and configure Google Photos OAuth."""

    settings_updated = Signal()

    def __init__(
        self,
        settings_manager: SettingsManager,
        auth_manager: Optional[GoogleAuthManager] = None,
        parent: QWidget = None
    ):
        super().__init__(parent)
        self.settings_manager = settings_manager
        self.token_storage = TokenStorage()

        client_id = self.settings_manager.settings.google_photos_client_id
        client_secret = self.token_storage.get_client_secret()

        self.auth_manager = auth_manager or GoogleAuthManager(
            token_storage=self.token_storage,
            client_id=client_id,
            client_secret=client_secret
        )

        self._auth_worker: Optional[OAuthWorker] = None

        self.setWindowTitle("RotateFlow — Workspace & Settings")
        self.setMinimumWidth(580)
        self.setModal(True)
        self._init_ui()
        self._refresh_status()
        self._refresh_gphotos_status()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)

        # 1. External Storage Group
        storage_group = QGroupBox("External Storage Workspace", self)
        storage_layout = QVBoxLayout(storage_group)
        storage_layout.setSpacing(10)

        desc = QLabel(
            "Designate an external storage volume (e.g. external SSD or drive) to stage and process "
            "videos. Source files on SD cards or Finder are strictly preserved.",
            storage_group
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #5f6368; font-size: 12px;")
        storage_layout.addWidget(desc)

        # Path input & Browse button
        path_layout = QHBoxLayout()
        self.path_input = QLineEdit(storage_group)
        self.path_input.setReadOnly(True)
        self.path_input.setPlaceholderText("No external workspace folder selected...")
        current_dir = self.settings_manager.settings.workspace_directory or ""
        self.path_input.setText(current_dir)
        path_layout.addWidget(self.path_input)

        self.browse_btn = QPushButton("Select Folder...", storage_group)
        self.browse_btn.clicked.connect(self._on_browse_clicked)
        path_layout.addWidget(self.browse_btn)
        storage_layout.addLayout(path_layout)

        # Status & Capacity Indicators
        self.status_label = QLabel(storage_group)
        self.status_label.setWordWrap(True)
        storage_layout.addWidget(self.status_label)

        self.capacity_label = QLabel(storage_group)
        self.capacity_label.setStyleSheet("font-size: 11px; color: #5f6368;")
        storage_layout.addWidget(self.capacity_label)

        layout.addWidget(storage_group)

        # 2. Google Photos Integration Group (Phase 4B.1)
        gphotos_group = QGroupBox("Google Photos Integration (Direct Upload)", self)
        gphotos_layout = QVBoxLayout(gphotos_group)
        gphotos_layout.setSpacing(10)

        gphotos_desc = QLabel(
            "Connect RotateFlow directly to Google Photos using OAuth 2.0. "
            "Only the restricted append-only scope is requested (no library reading). "
            "Tokens are secured in macOS Keychain.",
            gphotos_group
        )
        gphotos_desc.setWordWrap(True)
        gphotos_desc.setStyleSheet("color: #5f6368; font-size: 12px;")
        gphotos_layout.addWidget(gphotos_desc)

        # Client ID Input
        cid_layout = QVBoxLayout()
        cid_layout.setSpacing(4)
        cid_lbl = QLabel("Google OAuth Desktop Client ID:", gphotos_group)
        cid_lbl.setStyleSheet("font-size: 12px; font-weight: 500;")
        cid_layout.addWidget(cid_lbl)

        self.client_id_input = QLineEdit(gphotos_group)
        self.client_id_input.setPlaceholderText("Enter your OAuth 2.0 Client ID (from Google Cloud Console)...")
        if self.settings_manager.settings.google_photos_client_id:
            self.client_id_input.setText(self.settings_manager.settings.google_photos_client_id)
        cid_layout.addWidget(self.client_id_input)
        gphotos_layout.addLayout(cid_layout)

        # Client Secret Input (Stored in Keychain, never in settings.json)
        secret_layout = QVBoxLayout()
        secret_layout.setSpacing(4)
        secret_lbl = QLabel("Client Secret (Optional for Desktop PKCE):", gphotos_group)
        secret_lbl.setStyleSheet("font-size: 12px; font-weight: 500;")
        secret_layout.addWidget(secret_lbl)

        self.client_secret_input = QLineEdit(gphotos_group)
        self.client_secret_input.setEchoMode(QLineEdit.Password)
        self.client_secret_input.setPlaceholderText("Enter Client Secret if configured (saved to Keychain)...")
        stored_secret = self.token_storage.get_client_secret()
        if stored_secret:
            self.client_secret_input.setText(stored_secret)
        secret_layout.addWidget(self.client_secret_input)
        gphotos_layout.addLayout(secret_layout)

        # Connection Status & Action Buttons
        conn_action_layout = QHBoxLayout()
        self.gphotos_status_label = QLabel(gphotos_group)
        self.gphotos_status_label.setWordWrap(True)
        conn_action_layout.addWidget(self.gphotos_status_label, 1)

        self.connect_btn = QPushButton("Connect Google Photos", gphotos_group)
        self.connect_btn.setObjectName("btnPrimary")
        self.connect_btn.clicked.connect(self._on_connect_clicked)
        conn_action_layout.addWidget(self.connect_btn)

        self.disconnect_btn = QPushButton("Disconnect", gphotos_group)
        self.disconnect_btn.setObjectName("btnDanger")
        self.disconnect_btn.clicked.connect(self._on_disconnect_clicked)
        conn_action_layout.addWidget(self.disconnect_btn)

        gphotos_layout.addLayout(conn_action_layout)
        layout.addWidget(gphotos_group)

        # 3. Safety & Rotation Policies Group
        policy_group = QGroupBox("Processing Policies (Fixed)", self)
        policy_layout = QVBoxLayout(policy_group)
        policy_layout.setSpacing(6)

        rot_label = QLabel("• Rotation Strategy: <b>Lossless Metadata-Only Rotation (90° CCW)</b>", policy_group)
        del_label = QLabel("• Auto-Delete Original/Processed Files: <b>Disabled (Permanently locked)</b>", policy_group)
        iso_label = QLabel("• Source Protection: <b>Original videos are never modified or overwritten</b>", policy_group)

        for lbl in [rot_label, del_label, iso_label]:
            lbl.setStyleSheet("font-size: 12px; color: #202124;")
            policy_layout.addWidget(lbl)

        layout.addWidget(policy_group)

        # 4. Action Buttons
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.close_btn = QPushButton("Done", self)
        self.close_btn.setObjectName("btnPrimary")
        self.close_btn.clicked.connect(self._on_done_clicked)
        btn_layout.addWidget(self.close_btn)

        layout.addLayout(btn_layout)

    def _on_done_clicked(self) -> None:
        """Saves any pending Client ID and closes dialog."""
        self._save_credentials_to_settings()
        self.accept()

    def _save_credentials_to_settings(self) -> None:
        """Saves Client ID to settings and Client Secret to Keychain."""
        cid = self.client_id_input.text().strip() or None
        self.settings_manager.settings.google_photos_client_id = cid
        self.settings_manager.save_settings()
        self.auth_manager.client_id = cid

        secret = self.client_secret_input.text().strip()
        if secret:
            self.token_storage.save_client_secret(secret)
            self.auth_manager.client_secret = secret
        elif secret == "":
            self.token_storage.delete_client_secret()
            self.auth_manager.client_secret = None

    def _refresh_gphotos_status(self) -> None:
        """Refreshes the Google Photos connection status indicators."""
        is_connected = self.auth_manager.is_connected()
        if is_connected:
            self.gphotos_status_label.setText("Status: Connected (Append-Only Authorized)")
            self.gphotos_status_label.setStyleSheet("color: #1a73e8; font-weight: 600;")
            self.connect_btn.setVisible(False)
            self.disconnect_btn.setVisible(True)
            self.client_id_input.setEnabled(False)
            self.client_secret_input.setEnabled(False)
        else:
            self.gphotos_status_label.setText("Status: Not Connected")
            self.gphotos_status_label.setStyleSheet("color: #5f6368; font-weight: 500;")
            self.connect_btn.setVisible(True)
            self.connect_btn.setText("Connect Google Photos")
            self.connect_btn.setEnabled(True)
            self.disconnect_btn.setVisible(False)
            self.client_id_input.setEnabled(True)
            self.client_secret_input.setEnabled(True)

    def _on_connect_clicked(self) -> None:
        """Initiates or cancels the asynchronous OAuth authorization flow."""
        # Check if already running (user clicked Cancel)
        if self._auth_worker and self._auth_worker.isRunning():
            self._auth_worker.cancel()
            self.connect_btn.setEnabled(False)
            self.connect_btn.setText("Cancelling...")
            return

        cid = self.client_id_input.text().strip()
        if not cid:
            QMessageBox.warning(
                self,
                "Client ID Required",
                "Please enter a valid Google OAuth Client ID before connecting.\n\n"
                "You can generate one for free in Google Cloud Console under APIs & Services > Credentials."
            )
            return

        self._save_credentials_to_settings()

        # Update UI state for connecting
        self.client_id_input.setEnabled(False)
        self.client_secret_input.setEnabled(False)
        self.connect_btn.setText("Cancel")
        self.gphotos_status_label.setText("Opening browser for Google sign-in...")
        self.gphotos_status_label.setStyleSheet("color: #1a73e8; font-weight: 500;")

        # Start QThread worker
        self._auth_worker = OAuthWorker(self.auth_manager, timeout_seconds=120, parent=self)
        self._auth_worker.auth_status.connect(self._on_worker_status)
        self._auth_worker.auth_finished.connect(self._on_worker_finished)
        self._auth_worker.start()

    def _on_worker_status(self, status_msg: str) -> None:
        self.gphotos_status_label.setText(status_msg)

    def _on_worker_finished(self, success: bool, message: str) -> None:
        self._auth_worker = None
        self._refresh_gphotos_status()
        self.settings_updated.emit()

        if success:
            QMessageBox.information(
                self,
                "Google Photos Connected",
                "RotateFlow has successfully connected to your Google Photos account!\n\n"
                "Your authorization token is securely stored in macOS Keychain. "
                "Rotated videos can now be staged for direct upload."
            )
        else:
            if "cancelled" in message.lower():
                self.gphotos_status_label.setText("Authentication cancelled.")
                self.gphotos_status_label.setStyleSheet("color: #5f6368;")
            else:
                QMessageBox.warning(
                    self,
                    "Connection Failed",
                    f"Could not connect to Google Photos:\n\n{message}"
                )

    def _on_disconnect_clicked(self) -> None:
        """Disconnects account and deletes tokens from macOS Keychain."""
        reply = QMessageBox.question(
            self,
            "Disconnect Google Photos",
            "Are you sure you want to disconnect RotateFlow from Google Photos?\n\n"
            "This will revoke the current session and remove the refresh token from macOS Keychain.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
        if reply == QMessageBox.Yes:
            self.auth_manager.disconnect()
            self._refresh_gphotos_status()
            self.settings_updated.emit()
            QMessageBox.information(
                self,
                "Disconnected",
                "RotateFlow has been disconnected from Google Photos. Keychain tokens were cleared."
            )

    def _on_browse_clicked(self) -> None:
        selected_dir = QFileDialog.getExistingDirectory(
            self,
            "Select External Storage Folder for Workspace",
            self.settings_manager.settings.workspace_directory or os.path.expanduser("~")
        )
        if selected_dir:
            status = self.settings_manager.validate_workspace(selected_dir)
            if not status.is_available or not status.is_writable:
                QMessageBox.warning(
                    self,
                    "Invalid Workspace Location",
                    f"The selected location is not suitable:\n\n{status.error_message}"
                )
                return

            self.settings_manager.settings.workspace_directory = selected_dir
            self.settings_manager.save_settings()
            self.path_input.setText(selected_dir)
            self._refresh_status()
            self.settings_updated.emit()

    def _refresh_status(self) -> None:
        ws_dir = self.settings_manager.settings.workspace_directory
        status: WorkspaceStatus = self.settings_manager.validate_workspace(ws_dir)

        if not ws_dir:
            self.status_label.setText("No external workspace selected. Please select a drive or folder.")
            self.status_label.setStyleSheet("color: #5f6368; font-weight: 500;")
            self.capacity_label.setText("")
        elif not status.is_available:
            self.status_label.setText(f"External Storage Disconnected: {status.error_message}")
            self.status_label.setStyleSheet("color: #d93025; font-weight: 600;")
            self.capacity_label.setText("")
        elif not status.is_writable:
            self.status_label.setText(f"Read-Only Storage: {status.error_message}")
            self.status_label.setStyleSheet("color: #d93025; font-weight: 600;")
            self.capacity_label.setText(f"Total: {status.formatted_total} — Free: {status.formatted_free}")
        else:
            self.status_label.setText("External Storage Connected and Writable")
            self.status_label.setStyleSheet("color: #1a73e8; font-weight: 600;")
            self.capacity_label.setText(f"Available Capacity: {status.formatted_free} free of {status.formatted_total}")
