"""Google Photos Upload Selection and Progress Dialog for RotateFlow with Album Management."""
import logging
import os
from typing import List, Optional, Dict, Any, Tuple

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QGuiApplication, QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QProgressBar,
    QMessageBox,
    QGroupBox,
    QWidget,
    QComboBox,
    QInputDialog,
    QApplication,
    QLineEdit,
)

from storage.models import Job, JobStatus, UploadRecord, UploadStatus, AlbumRecord, EventProject
from storage.database import DatabaseManager
from core.auth_manager import GoogleAuthManager
from core.upload_engine import (
    GooglePhotosUploadClient,
    AlbumError,
    AlbumCreationError,
    AlbumListError,
    AlbumPermissionError,
    validate_google_photos_url,
)
from core.upload_worker import UploadWorker
from .icons import svg_icon, svg_pixmap

logger = logging.getLogger(__name__)


def format_bytes(size_bytes: int) -> str:
    """Format bytes into human readable format."""
    size = float(size_bytes)
    for unit in ["B", "KB", "MB", "GB"]:
        if size < 1024.0:
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


class AlbumCreatedSuccessDialog(QDialog):
    """
    Modal dialog displayed immediately after an album is successfully created on Google Photos.
    Shows album name, creation status, shareable link (if available), and direct copy/open actions.
    """

    def __init__(
        self,
        album_title: str,
        shareable_url: Optional[str] = None,
        product_url: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.album_title = album_title
        self.shareable_url = shareable_url if validate_google_photos_url(shareable_url) else None
        self.product_url = product_url if validate_google_photos_url(product_url) else None

        self.setWindowTitle("Google Photos Album Created")
        self.resize(520, 260)
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        # 1. Header icon + title
        header_layout = QHBoxLayout()
        icon_lbl = QLabel(self)
        icon_lbl.setPixmap(svg_pixmap("check", color="#1a73e8", size=28))
        header_layout.addWidget(icon_lbl)

        title_box = QVBoxLayout()
        title_lbl = QLabel(f"<b>Album Created: {self.album_title}</b>", self)
        title_lbl.setStyleSheet("font-size: 14px; color: #202124;")
        status_lbl = QLabel("Album was created successfully in your Google Photos library.", self)
        status_lbl.setStyleSheet("color: #5f6368; font-size: 12px;")
        title_box.addWidget(title_lbl)
        title_box.addWidget(status_lbl)
        header_layout.addLayout(title_box)
        header_layout.addStretch()
        layout.addLayout(header_layout)

        # 2. URL Group
        url_group = QGroupBox("Google Photos Link", self)
        url_layout = QVBoxLayout(url_group)
        url_layout.setSpacing(8)

        effective_url = self.shareable_url or self.product_url

        if self.shareable_url:
            note_lbl = QLabel("<b>Shareable Link:</b> Google Photos sharing link for this album.", url_group)
            note_lbl.setStyleSheet("color: #1a73e8; font-size: 12px;")
            url_layout.addWidget(note_lbl)
        elif self.product_url:
            note_lbl = QLabel(
                "<b>Shareable link unavailable</b> (Private album on Google Photos). "
                "You can still open this album directly in Google Photos via browser.",
                url_group,
            )
            note_lbl.setWordWrap(True)
            note_lbl.setStyleSheet("color: #5f6368; font-size: 11px;")
            url_layout.addWidget(note_lbl)
        else:
            note_lbl = QLabel("<b>Shareable link unavailable</b> (Private album on Google Photos).", url_group)
            note_lbl.setStyleSheet("color: #5f6368; font-size: 11px;")
            url_layout.addWidget(note_lbl)

        if effective_url:
            self.url_edit = QLineEdit(effective_url, url_group)
            self.url_edit.setReadOnly(True)
            url_layout.addWidget(self.url_edit)

        layout.addWidget(url_group)

        # 3. Actions
        actions_layout = QHBoxLayout()

        self.btn_copy = QPushButton("Copy Link", self)
        self.btn_copy.setIcon(svg_icon("copy", color="#3c4043", size=14))
        if effective_url:
            self.btn_copy.clicked.connect(self._copy_link)
        else:
            self.btn_copy.setEnabled(False)
        actions_layout.addWidget(self.btn_copy)

        self.btn_open = QPushButton("Open Album", self)
        self.btn_open.setIcon(svg_icon("open_external", color="#3c4043", size=14))
        if effective_url:
            self.btn_open.clicked.connect(self._open_url)
        else:
            self.btn_open.setEnabled(False)
        actions_layout.addWidget(self.btn_open)

        actions_layout.addStretch()

        self.btn_done = QPushButton("Done", self)
        self.btn_done.setObjectName("btnPrimary")
        self.btn_done.clicked.connect(self.accept)
        actions_layout.addWidget(self.btn_done)

        layout.addLayout(actions_layout)

    def _copy_link(self) -> None:
        url = self.shareable_url or self.product_url
        if url:
            clipboard = QGuiApplication.clipboard()
            clipboard.setText(url)
            self.btn_copy.setIcon(svg_icon("check", color="#1a73e8", size=14))
            self.btn_copy.setText("Copied!")

    def _open_url(self) -> None:
        url = self.shareable_url or self.product_url
        if url and validate_google_photos_url(url):
            QDesktopServices.openUrl(QUrl(url))


class UploadCompleteLinksDialog(QDialog):
    """
    Summary modal shown right after Google Photos upload finishes, displaying
    direct Copy & Open actions for all target album links (including dual-album events).
    """

    def __init__(
        self,
        success_count: int,
        fail_count: int,
        album_entries: List[Tuple[str, Optional[str], Optional[str]]],
        parent=None,
    ):
        super().__init__(parent)
        self.success_count = success_count
        self.fail_count = fail_count
        self.album_entries = album_entries  # (title, shareable_url, product_url)
        self.setWindowTitle("Upload Complete — Google Photos Links")
        self.resize(580, 320 if len(album_entries) > 1 else 250)
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        hdr = QLabel(self)
        if self.fail_count == 0:
            hdr.setText(
                f"<b>Upload Complete:</b> {self.success_count} videos uploaded to Google Photos."
            )
            hdr.setStyleSheet("font-size: 14px; color: #1a73e8;")
        else:
            hdr.setText(
                f"<b>Upload Complete with Warnings:</b> {self.success_count} succeeded, {self.fail_count} failed."
            )
            hdr.setStyleSheet("font-size: 14px; color: #d93025;")
        layout.addWidget(hdr)

        links_group = QGroupBox("Google Photos Album Links", self)
        links_layout = QVBoxLayout(links_group)
        links_layout.setSpacing(10)

        valid_pairs: List[Tuple[str, str]] = []
        for title, share_url, prod_url in self.album_entries:
            eff_url = (
                share_url if validate_google_photos_url(share_url)
                else (prod_url if validate_google_photos_url(prod_url) else None)
            )
            row_lbl = QLabel(f"<b>{title}</b>", links_group)
            links_layout.addWidget(row_lbl)

            row_box = QHBoxLayout()
            row_box.setSpacing(8)
            url_edit = QLineEdit(eff_url or "Link unavailable", links_group)
            url_edit.setReadOnly(True)
            row_box.addWidget(url_edit, 1)

            btn_cp = QPushButton("Copy Link", links_group)
            btn_cp.setIcon(svg_icon("copy", color="#3c4043", size=14))
            btn_op = QPushButton("Open", links_group)
            btn_op.setIcon(svg_icon("open_external", color="#3c4043", size=14))
            if eff_url:
                valid_pairs.append((title, eff_url))
                btn_cp.clicked.connect(
                    lambda _c=False, u=eff_url, b=btn_cp: self._copy_one(u, b)
                )
                open_target = (
                    eff_url if ("goo.gl" in eff_url or "/share/" in eff_url)
                    else "https://photos.google.com/albums"
                )
                btn_op.clicked.connect(
                    lambda _c=False, u=open_target: QDesktopServices.openUrl(QUrl(u))
                )
            else:
                btn_cp.setEnabled(False)
                btn_op.setEnabled(False)
            row_box.addWidget(btn_cp)
            row_box.addWidget(btn_op)
            links_layout.addLayout(row_box)

        layout.addWidget(links_group)

        btn_row = QHBoxLayout()
        if len(valid_pairs) > 1:
            self.btn_copy_all = QPushButton("Copy Both Links", self)
            self.btn_copy_all.setIcon(svg_icon("copy", color="#3c4043", size=14))
            self.btn_copy_all.clicked.connect(lambda: self._copy_all(valid_pairs))
            btn_row.addWidget(self.btn_copy_all)
        btn_row.addStretch()
        btn_done = QPushButton("Done", self)
        btn_done.setObjectName("btnPrimary")
        btn_done.clicked.connect(self.accept)
        btn_row.addWidget(btn_done)
        layout.addLayout(btn_row)

    def _copy_one(self, url: str, btn: QPushButton) -> None:
        QGuiApplication.clipboard().setText(url)
        btn.setIcon(svg_icon("check", color="#1a73e8", size=14))
        btn.setText("Copied!")

    def _copy_all(self, pairs: List[Tuple[str, str]]) -> None:
        formatted = "\n".join(f"{t}: {u}" for t, u in pairs)
        QGuiApplication.clipboard().setText(formatted)
        self.btn_copy_all.setIcon(svg_icon("check", color="#1a73e8", size=14))
        self.btn_copy_all.setText("Both Links Copied!")


class UploadSelectionDialog(QDialog):
    """
    Dialog allowing users to review, select, and initiate verified uploads
    of rotated videos to Google Photos, manage destination albums and links,
    monitor progress, and cancel uploads cooperatively.
    """

    def __init__(
        self,
        db: DatabaseManager,
        auth_manager: GoogleAuthManager,
        workspace_root: str,
        upload_client: Optional[GooglePhotosUploadClient] = None,
        default_album_id: Optional[str] = None,
        album_db_id: Optional[int] = None,
        event_project: Optional[EventProject] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.auth_manager = auth_manager
        self.workspace_root = workspace_root
        self.upload_client = upload_client
        self.default_album_id = default_album_id
        self.album_db_id = album_db_id
        self.event_project = event_project
        self.worker: Optional[UploadWorker] = None
        self._last_target_album_id: Optional[str] = None
        self._last_is_event_split: bool = False
        self._row_to_job_id: Dict[int, int] = {}
        self._job_id_to_row: Dict[int, int] = {}

        self.setWindowTitle("Upload to Google Photos — RotateFlow")
        self.resize(840, 640)
        self._init_ui()
        init_sel = "__EVENT_SPLIT__" if self.event_project is not None else self.default_album_id
        self._populate_album_combo(selected_id=init_sel)
        self._populate_table()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        # 1. Header & Account Info
        header_group = QGroupBox("Google Account & Safety Policy", self)
        header_layout = QVBoxLayout(header_group)
        header_layout.setSpacing(6)

        acct_label = QLabel(header_group)
        if self.auth_manager.is_connected():
            acct_label.setText("<b>Status:</b> Connected (Append-Only Authorization)")
            acct_label.setStyleSheet("color: #1a73e8;")
        else:
            acct_label.setText("<b>Status:</b> Not Connected")
            acct_label.setStyleSheet("color: #d93025;")
        header_layout.addWidget(acct_label)

        safety_note = QLabel(
            "RotateFlow uploads only verified rotated outputs from your external workspace. "
            "Original SD card camera footage is strictly untouched and read-only. "
            "Per Google Photos API policy, RotateFlow can only manage albums created by this application.",
            header_group,
        )
        safety_note.setWordWrap(True)
        safety_note.setStyleSheet("color: #5f6368; font-size: 11px;")
        header_layout.addWidget(safety_note)

        layout.addWidget(header_group)

        # 2. Destination Album Selection Group
        album_group = QGroupBox("Destination Album", self)
        album_group_layout = QVBoxLayout(album_group)
        album_group_layout.setContentsMargins(12, 10, 12, 10)
        album_group_layout.setSpacing(8)

        album_layout = QHBoxLayout()
        album_layout.setSpacing(8)

        lbl_target = QLabel("Target Album:", album_group)
        lbl_target.setStyleSheet("font-weight: 500;")
        album_layout.addWidget(lbl_target)

        self.album_combo = QComboBox(album_group)
        self.album_combo.setMinimumWidth(260)
        self.album_combo.currentIndexChanged.connect(self._on_album_combo_changed)
        album_layout.addWidget(self.album_combo, 1)

        self.btn_new_album = QPushButton("Create Album", album_group)
        self.btn_new_album.setIcon(svg_icon("plus", color="#3c4043", size=14))
        self.btn_new_album.clicked.connect(self._on_create_new_album)
        album_layout.addWidget(self.btn_new_album)

        self.btn_refresh_albums = QPushButton("Refresh", album_group)
        self.btn_refresh_albums.setIcon(svg_icon("refresh", color="#3c4043", size=14))
        self.btn_refresh_albums.clicked.connect(self._on_refresh_albums)
        album_layout.addWidget(self.btn_refresh_albums)

        self.btn_copy_album_link = QPushButton("Copy Link", album_group)
        self.btn_copy_album_link.setIcon(svg_icon("copy", color="#3c4043", size=14))
        self.btn_copy_album_link.clicked.connect(self._on_copy_selected_album_link)
        self.btn_copy_album_link.setEnabled(False)
        album_layout.addWidget(self.btn_copy_album_link)

        self.btn_open_album = QPushButton("Open Album", album_group)
        self.btn_open_album.setIcon(svg_icon("open_external", color="#3c4043", size=14))
        self.btn_open_album.clicked.connect(self._on_open_selected_album)
        self.btn_open_album.setEnabled(False)
        album_layout.addWidget(self.btn_open_album)

        album_group_layout.addLayout(album_layout)

        # Quick dual-link row for Event Projects
        self.event_links_widget = QWidget(album_group)
        ev_links_layout = QHBoxLayout(self.event_links_widget)
        ev_links_layout.setContentsMargins(0, 2, 0, 0)
        ev_links_layout.setSpacing(8)

        self.btn_copy_slowmo_link = QPushButton("Copy Slowmo Link", self.event_links_widget)
        self.btn_copy_slowmo_link.setIcon(svg_icon("copy", color="#3c4043", size=13))
        self.btn_copy_slowmo_link.clicked.connect(lambda: self._copy_event_album_link("slowmo"))
        ev_links_layout.addWidget(self.btn_copy_slowmo_link)

        self.btn_open_slowmo_link = QPushButton("Open Slowmo", self.event_links_widget)
        self.btn_open_slowmo_link.setIcon(svg_icon("open_external", color="#3c4043", size=13))
        self.btn_open_slowmo_link.clicked.connect(lambda: self._open_event_album_link("slowmo"))
        ev_links_layout.addWidget(self.btn_open_slowmo_link)

        self.btn_copy_goal_link = QPushButton("Copy Goal Link", self.event_links_widget)
        self.btn_copy_goal_link.setIcon(svg_icon("copy", color="#3c4043", size=13))
        self.btn_copy_goal_link.clicked.connect(lambda: self._copy_event_album_link("goal"))
        ev_links_layout.addWidget(self.btn_copy_goal_link)

        self.btn_open_goal_link = QPushButton("Open Goal", self.event_links_widget)
        self.btn_open_goal_link.setIcon(svg_icon("open_external", color="#3c4043", size=13))
        self.btn_open_goal_link.clicked.connect(lambda: self._open_event_album_link("goal"))
        ev_links_layout.addWidget(self.btn_open_goal_link)

        ev_links_layout.addStretch()
        self.event_links_widget.setVisible(self.event_project is not None)
        album_group_layout.addWidget(self.event_links_widget)

        layout.addWidget(album_group)

        # 3. Table of rotated videos
        self.table = QTableWidget(self)
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            "Select",
            "Rotated Video",
            "Resolution",
            "Duration",
            "Size",
            "Upload Status",
        ])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.table)

        # 4. Table action bar (Select all / Deselect all / Summary)
        action_bar = QHBoxLayout()
        self.btn_select_all = QPushButton("Select All", self)
        self.btn_select_all.clicked.connect(self._select_all)
        action_bar.addWidget(self.btn_select_all)

        self.btn_deselect_all = QPushButton("Deselect All", self)
        self.btn_deselect_all.clicked.connect(self._deselect_all)
        action_bar.addWidget(self.btn_deselect_all)

        action_bar.addSpacing(16)
        self.summary_label = QLabel("Selected: 0 videos (0 B)", self)
        self.summary_label.setStyleSheet("font-weight: 600; color: #202124;")
        action_bar.addWidget(self.summary_label)

        action_bar.addStretch()
        layout.addLayout(action_bar)

        # 5. Progress Section
        self.progress_group = QGroupBox("Upload Progress", self)
        prog_layout = QVBoxLayout(self.progress_group)
        prog_layout.setSpacing(6)

        self.lbl_batch_prog = QLabel("Batch Progress: Waiting to start...", self.progress_group)
        prog_layout.addWidget(self.lbl_batch_prog)

        self.batch_bar = QProgressBar(self.progress_group)
        self.batch_bar.setRange(0, 100)
        self.batch_bar.setValue(0)
        prog_layout.addWidget(self.batch_bar)

        self.lbl_file_prog = QLabel("Active File: Ready", self.progress_group)
        prog_layout.addWidget(self.lbl_file_prog)

        self.file_bar = QProgressBar(self.progress_group)
        self.file_bar.setRange(0, 100)
        self.file_bar.setValue(0)
        prog_layout.addWidget(self.file_bar)

        layout.addWidget(self.progress_group)

        # 6. Dialog Buttons
        btn_box = QHBoxLayout()
        btn_box.addStretch()

        self.btn_close = QPushButton("Cancel", self)
        self.btn_close.clicked.connect(self._on_close_clicked)
        btn_box.addWidget(self.btn_close)

        btn_box.addSpacing(10)

        self.btn_upload = QPushButton("Upload to Google Photos", self)
        self.btn_upload.setObjectName("btnPrimary")
        self.btn_upload.clicked.connect(self._on_upload_clicked)
        btn_box.addWidget(self.btn_upload)

        layout.addLayout(btn_box)

    def _populate_album_combo(self, selected_id: Optional[str] = None) -> None:
        """Populate destination album dropdown with cached SQLite albums and options."""
        self.album_combo.blockSignals(True)
        self.album_combo.clear()

        # Option 0 (Event mode): Auto-split into the 2 event albums
        target_index = 0
        offset = 1
        if self.event_project is not None:
            self.album_combo.addItem(
                f"Auto-Split 2 Albums ({self.event_project.display_title})",
                userData="__EVENT_SPLIT__",
            )
            offset = 2

        # Option 1: No album (Library only)
        self.album_combo.addItem("No album (Google Photos Library only)", userData=None)

        # Option 2+: Existing Google Photos albums created by RotateFlow
        albums = [a for a in self.db.get_all_albums() if not a.is_local_only]
        for idx, album in enumerate(albums, offset):
            count_str = f" ({album.media_items_count} items)" if album.media_items_count > 0 else ""
            display_title = f"{album.title}{count_str}"
            self.album_combo.addItem(display_title, userData=album.google_album_id)
            if selected_id and album.google_album_id == selected_id:
                target_index = idx

        # Final option: Create New Album action
        self.album_combo.addItem("+ Create New Album...", userData="__CREATE_NEW__")

        self.album_combo.setCurrentIndex(target_index)
        self.album_combo.blockSignals(False)
        self._update_album_action_buttons()

    def _select_album_by_id(self, google_album_id: str) -> None:
        """Select an album in the dropdown by its Google Photos album ID."""
        for i in range(self.album_combo.count()):
            if self.album_combo.itemData(i) == google_album_id:
                self.album_combo.setCurrentIndex(i)
                break
        self._update_album_action_buttons()

    def _get_event_album_urls(self) -> List[Tuple[str, Optional[str], Optional[str]]]:
        """Return [(title, shareable_url, product_url)] for the 2 albums of an EventProject."""
        if self.event_project is None:
            return []
        entries: List[Tuple[str, Optional[str], Optional[str]]] = []
        for aid in (self.event_project.slowmo_album_id, self.event_project.goal_album_id):
            alb = self.db.get_album_by_id(aid)
            if alb and not alb.is_local_only:
                entries.append((alb.title, alb.shareable_url, alb.product_url))
        return entries

    def _copy_event_album_link(self, which: str) -> None:
        if self.event_project is None:
            return
        aid = self.event_project.slowmo_album_id if which == "slowmo" else self.event_project.goal_album_id
        alb = self.db.get_album_by_id(aid)
        url = (alb.shareable_url or alb.product_url) if alb else None
        if url and validate_google_photos_url(url):
            QGuiApplication.clipboard().setText(url)
            QMessageBox.information(self, "Link Copied", f"Link '{alb.title}' disalin:\n\n{url}")
        else:
            QMessageBox.warning(self, "Link Unavailable", "Link Google Photos belum tersedia untuk album ini.")

    def _open_event_album_link(self, which: str) -> None:
        if self.event_project is None:
            return
        aid = self.event_project.slowmo_album_id if which == "slowmo" else self.event_project.goal_album_id
        alb = self.db.get_album_by_id(aid)
        url = (alb.shareable_url or alb.product_url) if alb else None
        if url and validate_google_photos_url(url):
            QDesktopServices.openUrl(QUrl(url))
        else:
            QMessageBox.warning(self, "Cannot Open Album", "Link Google Photos belum tersedia untuk album ini.")

    def _update_album_action_buttons(self) -> None:
        """Enable or disable Open Album and Copy Link buttons based on album selection."""
        if self.event_project is not None:
            slowmo_alb = self.db.get_album_by_id(self.event_project.slowmo_album_id)
            goal_alb = self.db.get_album_by_id(self.event_project.goal_album_id)
            s_url = (slowmo_alb.shareable_url or slowmo_alb.product_url) if slowmo_alb else None
            g_url = (goal_alb.shareable_url or goal_alb.product_url) if goal_alb else None
            has_s = bool(s_url and validate_google_photos_url(s_url))
            has_g = bool(g_url and validate_google_photos_url(g_url))
            self.btn_copy_slowmo_link.setEnabled(has_s)
            self.btn_open_slowmo_link.setEnabled(has_s)
            self.btn_copy_goal_link.setEnabled(has_g)
            self.btn_open_goal_link.setEnabled(has_g)

        data = self.album_combo.currentData()
        if data == "__EVENT_SPLIT__":
            entries = self._get_event_album_urls()
            has_any = any(
                validate_google_photos_url(su or pu) for _, su, pu in entries
            )
            self.btn_copy_album_link.setEnabled(has_any)
            self.btn_open_album.setEnabled(has_any)
        elif data and data != "__CREATE_NEW__":
            alb = self.db.get_album_by_google_id(data)
            url = (alb.shareable_url or alb.product_url) if alb else None
            has_url = bool(url and validate_google_photos_url(url))
            self.btn_copy_album_link.setEnabled(has_url)
            self.btn_open_album.setEnabled(has_url)
        else:
            self.btn_copy_album_link.setEnabled(False)
            self.btn_open_album.setEnabled(False)

    def _on_album_combo_changed(self, index: int) -> None:
        """Handle selection change, prompting album creation if selected."""
        data = self.album_combo.itemData(index)
        if data == "__CREATE_NEW__":
            self._on_create_new_album()
        else:
            self._update_album_action_buttons()

    def _on_create_new_album(self) -> None:
        """Prompts for album title, verifies duplicates, creates album, and displays link modal."""
        if not self.auth_manager.is_connected():
            QMessageBox.critical(
                self,
                "Authentication Required",
                "Your Google Photos account is not connected. Please connect in Settings before creating albums."
            )
            self._populate_album_combo()
            return

        title, ok = QInputDialog.getText(
            self,
            "Create New Album",
            "Enter album title for Google Photos:",
        )
        if not ok or not title.strip():
            self._populate_album_combo()
            return

        clean_title = title.strip()

        # Duplicate title check in local database
        existing = self.db.get_album_by_title(clean_title)
        if existing:
            reply = QMessageBox.question(
                self,
                "Duplicate Album Title",
                f"An album titled '{clean_title}' was already created via RotateFlow.\n\n"
                "Would you like to use the existing album instead of creating another one with the same name?",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
                QMessageBox.Yes,
            )
            if reply == QMessageBox.Cancel:
                self._populate_album_combo()
                return
            if reply == QMessageBox.Yes:
                self._populate_album_combo(selected_id=existing.google_album_id)
                return

        client = self.upload_client or GooglePhotosUploadClient(self.auth_manager)
        try:
            res = client.create_album(clean_title)
            album_rec = AlbumRecord(
                google_album_id=res["id"],
                title=res["title"],
                product_url=res.get("productUrl"),
                shareable_url=res.get("shareableUrl"),
                is_writeable=res.get("isWriteable", True),
                media_items_count=0,
            )
            self.db.create_or_update_album(album_rec)
            self._populate_album_combo(selected_id=album_rec.google_album_id)

            # Display modal success dialog with shareable / product link actions
            success_dialog = AlbumCreatedSuccessDialog(
                album_title=album_rec.title,
                shareable_url=album_rec.shareable_url,
                product_url=album_rec.product_url,
                parent=self,
            )
            success_dialog.exec()
        except AlbumPermissionError as e:
            QMessageBox.critical(
                self,
                "Permission Denied",
                f"Google Photos rejected album creation:\n\n{e}\n\n"
                "Ensure your Google Account is authorized with append-only permissions."
            )
            self._populate_album_combo()
        except Exception as e:
            QMessageBox.critical(
                self,
                "Album Creation Failed",
                f"Failed to create album in Google Photos:\n\n{e}"
            )
            self._populate_album_combo()

    def _on_copy_selected_album_link(self) -> None:
        """Copies the Google Photos link(s) of the selected album(s) to the system clipboard."""
        data = self.album_combo.currentData()
        if data == "__EVENT_SPLIT__":
            entries = self._get_event_album_urls()
            lines = []
            for title, su, pu in entries:
                u = su if validate_google_photos_url(su) else (pu if validate_google_photos_url(pu) else None)
                if u:
                    lines.append(f"{title}: {u}")
            if lines:
                text = "\n".join(lines)
                QGuiApplication.clipboard().setText(text)
                QMessageBox.information(self, "Links Copied", f"Link kedua album disalin:\n\n{text}")
            else:
                QMessageBox.warning(self, "Link Unavailable", "Link belum tersedia untuk album event ini.")
            return

        if data and data != "__CREATE_NEW__":
            alb = self.db.get_album_by_google_id(data)
            url = (alb.shareable_url or alb.product_url) if alb else None
            if url and validate_google_photos_url(url):
                clipboard = QGuiApplication.clipboard()
                clipboard.setText(url)
                QMessageBox.information(
                    self,
                    "Link Copied",
                    f"Google Photos album link copied to clipboard:\n\n{url}"
                )
            else:
                QMessageBox.warning(
                    self,
                    "Link Unavailable",
                    "Link berbagi belum tersedia untuk album ini."
                )

    def _on_open_selected_album(self) -> None:
        """Opens the selected album(s) in the default web browser."""
        data = self.album_combo.currentData()
        if data == "__EVENT_SPLIT__":
            opened = 0
            for _, su, pu in self._get_event_album_urls():
                u = su if validate_google_photos_url(su) else (pu if validate_google_photos_url(pu) else None)
                if u:
                    QDesktopServices.openUrl(QUrl(u))
                    opened += 1
            if opened == 0:
                QMessageBox.warning(self, "Cannot Open Album", "Link belum tersedia untuk album event ini.")
            return

        if data and data != "__CREATE_NEW__":
            alb = self.db.get_album_by_google_id(data)
            url = (alb.shareable_url or alb.product_url) if alb else None
            if url and validate_google_photos_url(url):
                QDesktopServices.openUrl(QUrl(url))
            else:
                QMessageBox.warning(
                    self,
                    "Cannot Open Album",
                    "No valid Google Photos URL is recorded for this album."
                )

    def _on_refresh_albums(self) -> None:
        """Fetches accessible albums from Google Photos API and syncs with SQLite."""
        if not self.auth_manager.is_connected():
            QMessageBox.warning(self, "Not Connected", "Google Photos account is not connected.")
            return

        self.btn_refresh_albums.setEnabled(False)
        self.btn_refresh_albums.setText("Syncing...")
        QApplication.processEvents()

        client = self.upload_client or GooglePhotosUploadClient(self.auth_manager)
        try:
            api_albums = client.list_albums()
            for a in api_albums:
                rec = AlbumRecord(
                    google_album_id=a["id"],
                    title=a["title"],
                    product_url=a.get("productUrl"),
                    shareable_url=a.get("shareableUrl"),
                    is_writeable=a.get("isWriteable", True),
                    media_items_count=a.get("mediaItemsCount", 0),
                )
                self.db.create_or_update_album(rec)

            current_id = self.album_combo.currentData()
            self._populate_album_combo(selected_id=current_id if current_id != "__CREATE_NEW__" else None)
            QMessageBox.information(
                self,
                "Albums Refreshed",
                f"Successfully synced {len(api_albums)} accessible album{'s' if len(api_albums) != 1 else ''} from Google Photos."
            )
        except AlbumPermissionError:
            current_id = self.album_combo.currentData()
            self._populate_album_combo(selected_id=current_id if current_id != "__CREATE_NEW__" else None)
            QMessageBox.warning(
                self,
                "Album Listing Restricted",
                "Google Photos API restricted album listing (GET /v1/albums). "
                "Using albums created and recorded locally by RotateFlow."
            )
        except Exception as e:
            current_id = self.album_combo.currentData()
            self._populate_album_combo(selected_id=current_id if current_id != "__CREATE_NEW__" else None)
            QMessageBox.warning(
                self,
                "Sync Notice",
                f"Could not refresh albums from Google Photos ({e}). Using local cached albums."
            )
        finally:
            self.btn_refresh_albums.setEnabled(True)
            self.btn_refresh_albums.setText("Refresh")

    def _populate_table(self) -> None:
        """Loads completed rotated video jobs into the table."""
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self._row_to_job_id.clear()
        self._job_id_to_row.clear()

        if self.event_project is not None:
            all_jobs = [
                j for j in self.db.get_jobs_by_project(self.event_project.id)
                if j.clip_category != "MARKER"
            ]
        else:
            all_jobs = self.db.get_jobs_by_album(self.album_db_id)
        # Filter completed rotated jobs with verified output files
        candidate_jobs: List[Job] = [
            j for j in all_jobs
            if j.status in (JobStatus.COMPLETED, JobStatus.UPLOADED)
            and j.processed_path
            and os.path.isfile(j.processed_path)
        ]

        self.table.setRowCount(len(candidate_jobs))

        for row_idx, job in enumerate(candidate_jobs):
            self._row_to_job_id[row_idx] = job.id
            self._job_id_to_row[job.id] = row_idx

            # Col 0: Checkbox
            chk_item = QTableWidgetItem()
            chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            if job.status == JobStatus.COMPLETED:
                chk_item.setCheckState(Qt.Checked)
            else:
                chk_item.setCheckState(Qt.Unchecked)
            self.table.setItem(row_idx, 0, chk_item)

            # Col 1: Filename
            fname = os.path.basename(job.processed_path)
            item_fname = QTableWidgetItem(fname)
            item_fname.setFlags(Qt.ItemIsEnabled)
            item_fname.setToolTip(job.processed_path)
            self.table.setItem(row_idx, 1, item_fname)

            # Col 2: Resolution
            res_str = job.resolution or "—"
            item_res = QTableWidgetItem(res_str)
            item_res.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(row_idx, 2, item_res)

            # Col 3: Duration
            dur_str = job.formatted_duration
            item_dur = QTableWidgetItem(dur_str)
            item_dur.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(row_idx, 3, item_dur)

            # Col 4: Size
            try:
                actual_size = os.path.getsize(job.processed_path)
                size_str = format_bytes(actual_size)
            except OSError:
                size_str = "—"
            item_size = QTableWidgetItem(size_str)
            item_size.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(row_idx, 4, item_size)

            # Col 5: Status
            if job.status == JobStatus.UPLOADED:
                status_text = "Already uploaded"
            elif job.clip_category == "GOAL_MOMENT":
                status_text = "Goal Album (Ready)"
            elif job.clip_category == "SLOWMO":
                status_text = "Slowmo Album (Ready)"
            else:
                status_text = "Ready to upload"
            item_status = QTableWidgetItem(status_text)
            item_status.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(row_idx, 5, item_status)

        self.table.blockSignals(False)
        self._update_selection_summary()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == 0:
            self._update_selection_summary()

    def _select_all(self) -> None:
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item:
                item.setCheckState(Qt.Checked)
        self.table.blockSignals(False)
        self._update_selection_summary()

    def _deselect_all(self) -> None:
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item:
                item.setCheckState(Qt.Unchecked)
        self.table.blockSignals(False)
        self._update_selection_summary()

    def _get_selected_job_ids(self) -> List[int]:
        selected: List[int] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.Checked:
                job_id = self._row_to_job_id.get(row)
                if job_id:
                    selected.append(job_id)
        return selected

    def _update_selection_summary(self) -> None:
        selected_ids = self._get_selected_job_ids()
        total_bytes = 0
        for jid in selected_ids:
            job = self.db.get_job_by_id(jid)
            if job and job.processed_path and os.path.isfile(job.processed_path):
                total_bytes += os.path.getsize(job.processed_path)

        count = len(selected_ids)
        self.summary_label.setText(
            f"Selected: {count} video{'s' if count != 1 else ''} ({format_bytes(total_bytes)})"
        )
        self.btn_upload.setEnabled(count > 0 and (not self.worker or not self.worker.isRunning()))

    def _on_upload_clicked(self) -> None:
        """Prompts for manual confirmation and initiates background upload with destination album."""
        selected_ids = self._get_selected_job_ids()
        if not selected_ids:
            QMessageBox.warning(self, "No Videos Selected", "Please select at least one rotated video to upload.")
            return

        if not self.auth_manager.is_connected():
            QMessageBox.critical(
                self,
                "Authentication Required",
                "Your Google Photos account is not connected. Please connect in Settings before uploading."
            )
            return

        # Determine target album(s)
        combo_data = self.album_combo.currentData()
        target_album_id = None if (combo_data is None or combo_data in ("__CREATE_NEW__", "__EVENT_SPLIT__")) else str(combo_data)
        job_album_map: Optional[Dict[int, Optional[str]]] = None

        if combo_data == "__EVENT_SPLIT__" and self.event_project is not None:
            slowmo_alb = self.db.get_album_by_id(self.event_project.slowmo_album_id)
            goal_alb = self.db.get_album_by_id(self.event_project.goal_album_id)
            slowmo_gid = slowmo_alb.google_album_id if (slowmo_alb and not slowmo_alb.is_local_only) else None
            goal_gid = goal_alb.google_album_id if (goal_alb and not goal_alb.is_local_only) else None

            job_album_map = {}
            slowmo_cnt = 0
            goal_cnt = 0
            for jid in selected_ids:
                j = self.db.get_job_by_id(jid)
                if j and j.clip_category == "GOAL_MOMENT":
                    job_album_map[jid] = goal_gid
                    goal_cnt += 1
                else:
                    job_album_map[jid] = slowmo_gid
                    slowmo_cnt += 1
            album_desc = (
                f"Split 2 Album:\n"
                f"  • {slowmo_cnt} video → '{slowmo_alb.title if slowmo_alb else 'Slowmo'}'\n"
                f"  • {goal_cnt} video → '{goal_alb.title if goal_alb else 'Goal Moment'}'"
            )
        else:
            album_desc = "None (Google Photos Library only)"
            if target_album_id:
                alb = self.db.get_album_by_google_id(target_album_id)
                album_title = alb.title if alb else target_album_id
                album_desc = f"Album '{album_title}'"

        total_bytes = 0
        for jid in selected_ids:
            job = self.db.get_job_by_id(jid)
            if job and job.processed_path and os.path.isfile(job.processed_path):
                total_bytes += os.path.getsize(job.processed_path)

        count = len(selected_ids)
        # Explicit manual confirmation dialog displaying target album(s)
        reply = QMessageBox.question(
            self,
            "Confirm Google Photos Upload",
            f"Upload {count} rotated video{'s' if count != 1 else ''} ({format_bytes(total_bytes)}) to Google Photos?\n\n"
            f"• Destination: {album_desc}\n"
            f"• Scope: Append-only\n"
            f"• Original camera files: Completely untouched\n\n"
            f"Do you want to proceed with the upload?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )

        if reply != QMessageBox.Yes:
            return

        # Lock UI during active upload
        self._last_is_event_split = (combo_data == "__EVENT_SPLIT__")
        self._last_target_album_id = target_album_id
        self._set_ui_uploading(True)

        # Start worker with destination album(s)
        self.worker = UploadWorker(
            db=self.db,
            auth_manager=self.auth_manager,
            workspace_root=self.workspace_root,
            job_ids=selected_ids,
            album_id=target_album_id,
            upload_client=self.upload_client,
            job_album_map=job_album_map,
            parent=self,
        )
        self.worker.upload_started.connect(self._on_worker_upload_started)
        self.worker.upload_progress.connect(self._on_worker_upload_progress)
        self.worker.upload_status.connect(self._on_worker_upload_status)
        self.worker.upload_finished.connect(self._on_worker_upload_finished)
        self.worker.batch_progress.connect(self._on_worker_batch_progress)
        self.worker.batch_finished.connect(self._on_worker_batch_finished)
        self.worker.start()

    def _set_ui_uploading(self, uploading: bool) -> None:
        self.table.setEnabled(not uploading)
        self.album_combo.setEnabled(not uploading)
        self.btn_new_album.setEnabled(not uploading)
        self.btn_refresh_albums.setEnabled(not uploading)
        self.btn_copy_album_link.setEnabled(not uploading and bool(self.album_combo.currentData()))
        self.btn_open_album.setEnabled(not uploading and bool(self.album_combo.currentData()))
        self.btn_select_all.setEnabled(not uploading)
        self.btn_deselect_all.setEnabled(not uploading)
        self.btn_upload.setEnabled(not uploading)
        if uploading:
            self.btn_close.setText("Cancel Upload")
            self.btn_close.setObjectName("btnDanger")
        else:
            self.btn_close.setText("Close")
            self.btn_close.setObjectName("")
        self.btn_close.style().unpolish(self.btn_close)
        self.btn_close.style().polish(self.btn_close)

    def _on_worker_upload_started(self, job_id: int, filename: str) -> None:
        row = self._job_id_to_row.get(job_id)
        if row is not None:
            item = self.table.item(row, 5)
            if item:
                item.setText("Initiating upload...")
        self.lbl_file_prog.setText(f"Active File: {filename}")
        self.file_bar.setValue(0)

    def _on_worker_upload_progress(self, job_id: int, sent: int, total: int) -> None:
        pct = int((sent / total) * 100) if total > 0 else 0
        row = self._job_id_to_row.get(job_id)
        if row is not None:
            item = self.table.item(row, 5)
            if item:
                item.setText(f"Uploading {pct}% ({format_bytes(sent)} / {format_bytes(total)})")
        self.file_bar.setValue(pct)

    def _on_worker_upload_status(self, job_id: int, status_text: str) -> None:
        row = self._job_id_to_row.get(job_id)
        if row is not None:
            item = self.table.item(row, 5)
            if item:
                item.setText(status_text)

    def _on_worker_upload_finished(self, job_id: int, success: bool, message: str) -> None:
        row = self._job_id_to_row.get(job_id)
        if row is not None:
            item = self.table.item(row, 5)
            if item:
                if success:
                    item.setText("Uploaded")
                    item.setToolTip(message)
                else:
                    item.setText(f"Failed: {message[:30]}")
                    item.setToolTip(message)

    def _on_worker_batch_progress(self, current: int, total: int) -> None:
        pct = int(((current - 1) / total) * 100) if total > 0 else 0
        self.batch_bar.setValue(pct)
        self.lbl_batch_prog.setText(f"Batch Progress: Uploading video {current} of {total}...")

    def _on_worker_batch_finished(self, success_count: int, fail_count: int) -> None:
        self.batch_bar.setValue(100)
        self.lbl_batch_prog.setText(f"Batch Complete: {success_count} succeeded, {fail_count} failed.")
        self.lbl_file_prog.setText("Active File: Finished")
        self._set_ui_uploading(False)
        self._update_album_action_buttons()
        self._update_selection_summary()

        album_entries: List[Tuple[str, Optional[str], Optional[str]]] = []
        if self._last_is_event_split and self.event_project is not None:
            album_entries = self._get_event_album_urls()
        elif self._last_target_album_id:
            alb = self.db.get_album_by_google_id(self._last_target_album_id)
            if alb:
                album_entries = [(alb.title, alb.shareable_url, alb.product_url)]

        has_any_valid_url = any(
            validate_google_photos_url(su or pu) for _, su, pu in album_entries
        )

        if success_count > 0 and has_any_valid_url:
            links_dlg = UploadCompleteLinksDialog(
                success_count=success_count,
                fail_count=fail_count,
                album_entries=album_entries,
                parent=self,
            )
            links_dlg.exec()
        elif fail_count == 0:
            QMessageBox.information(
                self,
                "Upload Complete",
                f"Successfully uploaded {success_count} rotated video{'s' if success_count != 1 else ''} to Google Photos!"
            )
        else:
            QMessageBox.warning(
                self,
                "Upload Finished with Warnings",
                f"Upload complete:\n• Succeeded: {success_count}\n• Failed: {fail_count}\n\nCheck table rows for failure details."
            )

    def _on_close_clicked(self) -> None:
        if self.worker and self.worker.isRunning():
            reply = QMessageBox.question(
                self,
                "Cancel Active Upload?",
                "An upload is currently in progress. Are you sure you want to cancel remaining uploads?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply == QMessageBox.Yes:
                self.btn_close.setEnabled(False)
                self.btn_close.setText("Cancelling...")
                self.worker.cancel()
                self.worker.wait(5000)
                self.reject()
        else:
            self.accept()

    def closeEvent(self, event) -> None:
        if self.worker and self.worker.isRunning():
            reply = QMessageBox.question(
                self,
                "Cancel Active Upload?",
                "An upload is currently in progress. Are you sure you want to cancel and exit?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply == QMessageBox.Yes:
                self.worker.cancel()
                self.worker.wait(3000)
                event.accept()
            else:
                event.ignore()
        else:
            event.accept()
