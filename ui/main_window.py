"""Main application window for RotateFlow with Google Photos Dark UI, SD Autopilot, and unified Rotate & Upload."""
import os
import uuid
from typing import List, Set, Optional, Dict, Tuple
from PySide6.QtCore import Qt, QUrl, QTimer
from PySide6.QtGui import QGuiApplication, QDesktopServices
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QMessageBox, QFrame, QStackedWidget, QMenu, QProgressBar
)
from storage.database import DatabaseManager
from storage.models import Job, JobStatus, AlbumRecord, EventProject, UploadRecord, UploadStatus
from core.settings import SettingsManager, WorkspaceStatus
from core.file_validator import FileValidator
from core.staging_engine import StagingEngine, PreflightResult
from core.rotation_engine import RotationEngine
from core.pipeline_worker import PipelineWorker
from core.upload_worker import UploadWorker
from core.marker_detector import natural_sort_key
from core.marker_worker import MarkerScannerWorker
from core.sd_card_detector import SDCardDetector, DetectedSDCard
from core.token_storage import TokenStorage
from core.auth_manager import GoogleAuthManager
from core.upload_engine import (
    GooglePhotosUploadClient,
    AlbumPermissionError,
    validate_google_photos_url,
)
from core.minisoccer_docs import MiniSoccerDocsClient
from .icons import svg_icon, svg_pixmap
from .album_hub import AlbumHubWidget
from .drop_zone import DropZoneWidget
from .queue_widget import QueueTableWidget
from .settings_dialog import SettingsDialog
from .upload_dialog import UploadSelectionDialog, UploadCompleteLinksDialog, format_bytes
from .website_sync_dialog import WebsiteSyncDialog, WebsiteSyncSuccessDialog, WebsiteIngestWorker
from .arena_dialog import VenuesSyncWorker


class MainWindow(QMainWindow):
    """Primary macOS desktop window for RotateFlow."""

    def __init__(
        self,
        db: DatabaseManager,
        settings_mgr: SettingsManager,
        upload_client: Optional[GooglePhotosUploadClient] = None,
        sd_volumes_root: str = "/Volumes",
        website_client: Optional[MiniSoccerDocsClient] = None,
        parent: QWidget = None,
    ):
        super().__init__(parent)
        self.db = db
        self.settings_mgr = settings_mgr
        self.upload_client = upload_client
        self.sd_volumes_root = sd_volumes_root
        self.website_client = website_client

        self.worker: Optional[PipelineWorker] = None
        self.scanner_worker: Optional[MarkerScannerWorker] = None
        self.upload_worker: Optional[UploadWorker] = None
        self.website_ingest_worker: Optional[WebsiteIngestWorker] = None

        self.active_album_id: Optional[int] = None
        self.active_project_id: Optional[int] = None
        self._active_slowmo_album_id: Optional[int] = None
        self._active_goal_album_id: Optional[int] = None
        self.category_filter: Optional[str] = None

        self._auto_chain_upload: bool = False
        self._auto_rotate_after_scan: bool = False
        self._pending_upload_retry_ids: List[int] = []
        self._is_pipeline_paused: bool = False
        self._paused_mode: Optional[str] = None
        self._paused_job_ids: Optional[List[int]] = None
        self._upload_batch_idx: int = 0
        self._upload_batch_total: int = 0
        self._upload_current_name: str = ""
        self._rotate_batch_total: int = 0
        self._detected_sd_card: Optional[DetectedSDCard] = None
        self._last_upload_album_entries: List[Tuple[str, Optional[str], Optional[str]]] = []

        # Google Photos OAuth Manager
        client_id = self.settings_mgr.settings.google_photos_client_id
        client_secret = TokenStorage().get_client_secret()
        self.auth_manager = GoogleAuthManager(
            client_id=client_id,
            client_secret=client_secret
        )

        self.setWindowTitle("RotateFlow — Local Video Rotator")
        self.resize(1080, 760)
        self.setMinimumSize(900, 620)

        # Recover any interrupted jobs and uploads from previous sessions
        self.db.recover_interrupted_jobs()
        self.db.recover_interrupted_uploads()

        ws_dir = self.settings_mgr.settings.workspace_directory
        if ws_dir and os.path.exists(ws_dir):
            try:
                StagingEngine.cleanup_orphaned_staging_files(ws_dir, self.db)
                RotationEngine.cleanup_orphaned_processing_files(ws_dir, self.db)
            except Exception:
                pass

        self._init_ui()
        self._refresh_album_hub()
        self._load_persisted_jobs()
        self._check_workspace_health()
        self._refresh_sd_card_banner()

        # Lightweight timer to detect newly plugged SD cards when in workspace
        self._sd_timer = QTimer(self)
        self._sd_timer.setInterval(4000)
        self._sd_timer.timeout.connect(self._refresh_sd_card_banner)
        self._sd_timer.start()

    def closeEvent(self, event) -> None:
        if hasattr(self, "_sd_timer") and self._sd_timer.isActive():
            self._sd_timer.stop()
        super().closeEvent(event)

    def _init_ui(self) -> None:
        central_widget = QWidget(self)
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. Header Bar
        header = self._create_header()
        main_layout.addWidget(header)

        # 2. Workspace Status Banner
        self.ws_banner = self._create_workspace_banner()
        main_layout.addWidget(self.ws_banner)

        # 3. Stacked Workflow Pages: Page 0 = Album/Event Hub, Page 1 = Drag & Drop Workspace
        self.stack = QStackedWidget(self)
        main_layout.addWidget(self.stack, 1)

        # Page 0: Album / Event Hub
        self.album_hub = AlbumHubWidget(
            db=self.db,
            website_client=self.website_client or MiniSoccerDocsClient(),
            parent=self,
        )
        self.album_hub.create_event_requested.connect(self._on_create_event_requested)
        self.album_hub.open_event_requested.connect(self.open_event_workspace)
        self.album_hub.delete_event_requested.connect(self._on_delete_event_requested)
        self.album_hub.create_album_requested.connect(self._on_create_album_requested)
        self.album_hub.open_album_requested.connect(self.open_album_workspace)
        self.album_hub.refresh_albums_requested.connect(self._on_refresh_albums_requested)
        self.album_hub.copy_link_requested.connect(self._on_copy_album_link)
        self.album_hub.open_link_requested.connect(self._on_open_album_link)
        self.album_hub.delete_album_requested.connect(self._on_delete_album_requested)
        self.stack.addWidget(self.album_hub)

        # Page 1: Drag & Drop + Autopilot Workspace
        self.workspace_page = QWidget(self)
        ws_layout = QVBoxLayout(self.workspace_page)
        ws_layout.setContentsMargins(0, 0, 0, 0)
        ws_layout.setSpacing(0)

        self.album_context_bar = self._create_album_context_bar()
        ws_layout.addWidget(self.album_context_bar)

        self.sd_card_banner = self._create_sd_card_banner()
        ws_layout.addWidget(self.sd_card_banner)

        self.drop_zone = DropZoneWidget(self.workspace_page)
        self.drop_zone.files_dropped.connect(self._on_files_dropped)
        body_widget = QWidget(self.workspace_page)
        body_layout = QVBoxLayout(body_widget)
        body_layout.setContentsMargins(20, 10, 20, 8)
        body_layout.setSpacing(10)
        body_layout.addWidget(self.drop_zone)

        self.queue_table = QueueTableWidget(body_widget)
        self.queue_table.itemSelectionChanged.connect(self._update_action_buttons)
        self.queue_table.delete_jobs_requested.connect(self._on_delete_jobs_from_queue)
        self.queue_table.retry_jobs_requested.connect(lambda ids: self._on_retry_selected_clicked(targeted_ids=ids))
        body_layout.addWidget(self.queue_table, 1)

        ws_layout.addWidget(body_widget, 1)

        self.progress_widget = self._create_progress_strip()
        ws_layout.addWidget(self.progress_widget)

        bottom_bar = self._create_bottom_bar()
        ws_layout.addWidget(bottom_bar)

        self.stack.addWidget(self.workspace_page)
        self.stack.setCurrentIndex(0)

    def _create_header(self) -> QWidget:
        header = QWidget(self)
        header.setObjectName("headerContainer")
        layout = QHBoxLayout(header)
        layout.setContentsMargins(20, 12, 20, 12)

        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        app_title = QLabel("RotateFlow", header)
        app_title.setObjectName("appTitle")
        app_subtitle = QLabel("Lossless Rotator & Google Photos Pipeline", header)
        app_subtitle.setObjectName("appSubtitle")
        title_box.addWidget(app_title)
        title_box.addWidget(app_subtitle)
        layout.addLayout(title_box)

        layout.addStretch()

        self.settings_btn = QPushButton("Settings", header)
        self.settings_btn.setIcon(svg_icon("settings", color="#3c4043", size=14))
        self.settings_btn.clicked.connect(self._open_settings)
        layout.addWidget(self.settings_btn)

        return header

    def _create_workspace_banner(self) -> QWidget:
        banner = QWidget(self)
        banner.setObjectName("workspaceBanner")
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(20, 10, 20, 10)
        layout.setSpacing(10)

        self.banner_icon = QLabel(banner)
        self.banner_icon.setPixmap(svg_pixmap("drive", color="#5f6368", size=16))
        layout.addWidget(self.banner_icon)

        self.banner_text = QLabel("External storage workspace not configured.", banner)
        self.banner_text.setObjectName("workspaceBannerText")
        self.banner_text.setMinimumHeight(22)
        layout.addWidget(self.banner_text, 1)

        self.banner_btn = QPushButton("Configure...", banner)
        self.banner_btn.clicked.connect(self._open_settings)
        layout.addWidget(self.banner_btn)

        return banner

    def _create_sd_card_banner(self) -> QWidget:
        banner = QFrame(self.workspace_page)
        banner.setObjectName("sdCardBanner")
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(20, 10, 20, 10)
        layout.setSpacing(10)

        sd_icon = QLabel(banner)
        sd_icon.setPixmap(svg_pixmap("sd_card", color="#1a73e8", size=18))
        layout.addWidget(sd_icon)

        self.sd_banner_text = QLabel("No camera SD card detected", banner)
        self.sd_banner_text.setObjectName("sdCardBannerText")
        layout.addWidget(self.sd_banner_text, 1)

        self.sd_refresh_btn = QPushButton("Check SD", banner)
        self.sd_refresh_btn.setIcon(svg_icon("refresh", color="#3c4043", size=13))
        self.sd_refresh_btn.clicked.connect(self._refresh_sd_card_banner)
        layout.addWidget(self.sd_refresh_btn)

        self.autopilot_btn = QPushButton("One-Click Autopilot", banner)
        self.autopilot_btn.setIcon(svg_icon("autopilot", color="#ffffff", size=14))
        self.autopilot_btn.setObjectName("btnPrimary")
        self.autopilot_btn.clicked.connect(self._on_autopilot_clicked)
        layout.addWidget(self.autopilot_btn)

        banner.setVisible(False)
        return banner

    def _create_album_context_bar(self) -> QWidget:
        bar = QFrame(self.workspace_page)
        bar.setObjectName("albumContextBar")
        outer_layout = QVBoxLayout(bar)
        outer_layout.setContentsMargins(20, 10, 20, 10)
        outer_layout.setSpacing(8)

        # Row 1: Navigation, active project/album title, status badge, and links menu
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(10)

        self.back_to_albums_btn = QPushButton("Albums", bar)
        self.back_to_albums_btn.setIcon(svg_icon("arrow_back", color="#3c4043", size=14))
        self.back_to_albums_btn.clicked.connect(self._on_back_to_albums_clicked)
        top_row.addWidget(self.back_to_albums_btn)

        self.active_album_label = QLabel("Active Album", bar)
        self.active_album_label.setObjectName("activeAlbumLabel")
        top_row.addWidget(self.active_album_label)

        self.active_album_status_badge = QLabel("", bar)
        self.active_album_status_badge.setStyleSheet(
            "font-size: 11px; color: #5f6368; padding: 4px 10px; background: #f1f3f4; border-radius: 10px;"
        )
        top_row.addWidget(self.active_album_status_badge)

        self.scan_status_label = QLabel("", bar)
        self.scan_status_label.setStyleSheet("font-size: 11px; color: #1a73e8; font-weight: 600;")
        self.scan_status_label.setVisible(False)
        top_row.addWidget(self.scan_status_label)

        top_row.addStretch()

        self.event_links_btn = QPushButton("Album Links", bar)
        self.event_links_btn.setIcon(svg_icon("link", color="#3c4043", size=13))
        self.event_links_btn.clicked.connect(self._show_event_links_menu)
        self.event_links_btn.setVisible(False)
        top_row.addWidget(self.event_links_btn)

        self.album_copy_link_btn = QPushButton("Copy Link", bar)
        self.album_copy_link_btn.setIcon(svg_icon("copy", color="#3c4043", size=13))
        self.album_copy_link_btn.clicked.connect(lambda: self._on_copy_album_link(self.active_album_id))
        self.album_copy_link_btn.setVisible(False)
        top_row.addWidget(self.album_copy_link_btn)

        self.album_open_link_btn = QPushButton("Open Album", bar)
        self.album_open_link_btn.setIcon(svg_icon("open_external", color="#3c4043", size=13))
        self.album_open_link_btn.clicked.connect(lambda: self._on_open_album_link(self.active_album_id))
        self.album_open_link_btn.setVisible(False)
        top_row.addWidget(self.album_open_link_btn)

        outer_layout.addLayout(top_row)

        # Row 2 (Event Smart-Sort controls on its own spacious line so buttons never overlap/clip)
        self.event_controls_widget = QWidget(bar)
        ev_layout = QHBoxLayout(self.event_controls_widget)
        ev_layout.setContentsMargins(0, 2, 0, 0)
        ev_layout.setSpacing(8)

        self.filter_all_btn = QPushButton("All", self.event_controls_widget)
        self.filter_all_btn.setObjectName("btnPillActive")
        self.filter_all_btn.clicked.connect(lambda: self._set_category_filter(None))
        ev_layout.addWidget(self.filter_all_btn)

        self.filter_goal_btn = QPushButton("Goal", self.event_controls_widget)
        self.filter_goal_btn.setIcon(svg_icon("goal", color="#1a73e8", size=13))
        self.filter_goal_btn.clicked.connect(lambda: self._set_category_filter("GOAL_MOMENT"))
        ev_layout.addWidget(self.filter_goal_btn)

        self.filter_slowmo_btn = QPushButton("Slowmo", self.event_controls_widget)
        self.filter_slowmo_btn.setIcon(svg_icon("video", color="#3c4043", size=13))
        self.filter_slowmo_btn.clicked.connect(lambda: self._set_category_filter("SLOWMO"))
        ev_layout.addWidget(self.filter_slowmo_btn)

        self.filter_marker_btn = QPushButton("Marker", self.event_controls_widget)
        self.filter_marker_btn.setIcon(svg_icon("marker", color="#5f6368", size=13))
        self.filter_marker_btn.clicked.connect(lambda: self._set_category_filter("MARKER"))
        ev_layout.addWidget(self.filter_marker_btn)

        ev_layout.addStretch()

        self.toggle_cat_btn = QPushButton("Swap Category", self.event_controls_widget)
        self.toggle_cat_btn.setIcon(svg_icon("swap", color="#3c4043", size=13))
        self.toggle_cat_btn.clicked.connect(self._on_toggle_selected_category)
        ev_layout.addWidget(self.toggle_cat_btn)

        self.rescan_markers_btn = QPushButton("Re-Sort", self.event_controls_widget)
        self.rescan_markers_btn.setIcon(svg_icon("search", color="#3c4043", size=13))
        self.rescan_markers_btn.clicked.connect(self._start_marker_scan)
        ev_layout.addWidget(self.rescan_markers_btn)

        self.event_controls_widget.setVisible(False)
        outer_layout.addWidget(self.event_controls_widget)

        return bar

    def _create_progress_strip(self) -> QWidget:
        strip = QWidget(self.workspace_page)
        strip.setObjectName("progressStrip")
        outer = QVBoxLayout(strip)
        outer.setContentsMargins(20, 10, 20, 10)
        outer.setSpacing(6)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)

        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(5)

        self.progress_label = QLabel("Ready", strip)
        self.progress_label.setObjectName("progressLabel")
        left_col.addWidget(self.progress_label)

        self.progress_bar = QProgressBar(strip)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%p%")
        left_col.addWidget(self.progress_bar)

        row.addLayout(left_col, 1)

        self.pause_resume_btn = QPushButton("Pause", strip)
        self.pause_resume_btn.clicked.connect(self._on_pause_resume_clicked)
        row.addWidget(self.pause_resume_btn)

        outer.addLayout(row)
        strip.setVisible(False)
        return strip

    def _create_bottom_bar(self) -> QWidget:
        bar = QWidget(self)
        bar.setObjectName("summaryBar")
        outer = QVBoxLayout(bar)
        outer.setContentsMargins(20, 10, 20, 14)
        outer.setSpacing(10)

        self.summary_label = QLabel(bar)
        self.summary_label.setObjectName("summaryText")
        self._update_summary_counts(0, 0, 0, 0, 0, 0, 0, 0)
        outer.addWidget(self.summary_label)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(10)

        # Clear Queue (Utility - Left)
        self.clear_btn = QPushButton("Clear Queue", bar)
        self.clear_btn.setIcon(svg_icon("trash", color="#d93025", size=14))
        self.clear_btn.setObjectName("btnDanger")
        self.clear_btn.clicked.connect(self._on_clear_queue)
        btn_row.addWidget(self.clear_btn)

        # Clean Local Uploaded Output (Utility - Left)
        self.clean_output_btn = QPushButton("Clean Local Output", bar)
        self.clean_output_btn.setIcon(svg_icon("clean", color="#3c4043", size=14))
        self.clean_output_btn.setToolTip("Delete local rotated files already uploaded to Google Photos (saves SSD space)")
        self.clean_output_btn.clicked.connect(self._on_clean_local_output_clicked)
        btn_row.addWidget(self.clean_output_btn)

        # Spacer pushing execution buttons cleanly to the right
        btn_row.addStretch()

        # Retry Failed (Action - Right, visible ONLY when failed items exist)
        self.retry_selected_btn = QPushButton("Retry Selected", bar)
        self.retry_selected_btn.setIcon(svg_icon("refresh", color="#d93025", size=14))
        self.retry_selected_btn.setObjectName("btnDanger")
        self.retry_selected_btn.setToolTip("Upload ulang file yang gagal diproses atau gagal di-upload")
        self.retry_selected_btn.clicked.connect(self._on_retry_selected_clicked)
        self.retry_selected_btn.setVisible(False)
        self.retry_selected_btn.setEnabled(False)
        btn_row.addWidget(self.retry_selected_btn)

        # Delete Failed (Action - Right, visible ONLY when failed items exist)
        self.delete_failed_btn = QPushButton("Hapus yang Gagal", bar)
        self.delete_failed_btn.setIcon(svg_icon("trash", color="#d93025", size=14))
        self.delete_failed_btn.setObjectName("btnDanger")
        self.delete_failed_btn.setToolTip("Hapus footage yang gagal dari antrean agar tidak menghambat pengiriman ke website")
        self.delete_failed_btn.clicked.connect(self._on_delete_failed_clicked)
        self.delete_failed_btn.setVisible(False)
        self.delete_failed_btn.setEnabled(False)
        btn_row.addWidget(self.delete_failed_btn)

        # Mini Soccer Docs Website Sync (Primary Action in Match / Dual Album mode)
        self.website_sync_btn = QPushButton("Upload / Kirim ke Website", bar)
        self.website_sync_btn.setIcon(svg_icon("cloud", color="#ffffff", size=14))
        self.website_sync_btn.setObjectName("btnPrimary")
        self.website_sync_btn.setToolTip("Kirim link album Video Slow Motion & Goal Moment ke website Mini Soccer Docs")
        self.website_sync_btn.clicked.connect(self._on_website_sync_clicked)
        self.website_sync_btn.setVisible(False)
        btn_row.addWidget(self.website_sync_btn)

        # Unified Primary Action Button: Rotate & Upload (Primary Action in Standalone mode)
        self.rotate_upload_btn = QPushButton("Rotate & Upload", bar)
        self.rotate_upload_btn.setIcon(svg_icon("autopilot", color="#ffffff", size=14))
        self.rotate_upload_btn.setObjectName("btnPrimary")
        self.rotate_upload_btn.clicked.connect(self._on_rotate_and_upload_clicked)
        btn_row.addWidget(self.rotate_upload_btn)

        outer.addLayout(btn_row)
        return bar

    def _check_workspace_health(self) -> None:
        ws_dir = self.settings_mgr.settings.workspace_directory
        status = self.settings_mgr.validate_workspace(ws_dir)

        if not ws_dir:
            self.ws_banner.setProperty("warning", "true")
            self.banner_icon.setPixmap(svg_pixmap("warning", color="#d93025", size=16))
            self.banner_text.setText("External workspace not configured. Please select a drive or folder in Settings.")
            self.banner_btn.setVisible(True)
        elif not status.is_available:
            self.ws_banner.setProperty("warning", "true")
            self.banner_icon.setPixmap(svg_pixmap("warning", color="#d93025", size=16))
            self.banner_text.setText(f"External workspace unavailable: {status.error_message}")
            self.banner_btn.setVisible(True)
        elif not status.is_writable:
            self.ws_banner.setProperty("warning", "true")
            self.banner_icon.setPixmap(svg_pixmap("warning", color="#d93025", size=16))
            self.banner_text.setText(f"External workspace read-only: {status.error_message}")
            self.banner_btn.setVisible(True)
        else:
            self.ws_banner.setProperty("warning", "false")
            self.banner_icon.setPixmap(svg_pixmap("drive", color="#1a73e8", size=16))
            self.banner_text.setText(f"Workspace: {ws_dir}  |  Free: {status.formatted_free} of {status.formatted_total}")
            self.banner_btn.setVisible(False)

        self.ws_banner.style().unpolish(self.ws_banner)
        self.ws_banner.style().polish(self.ws_banner)

    # =========================================================================
    # SD Card Auto-Detection & One-Click Autopilot
    # =========================================================================

    def _refresh_sd_card_banner(self) -> None:
        cards = SDCardDetector.scan_mounted_sd_cards(self.sd_volumes_root)
        if cards:
            card = cards[0]
            self._detected_sd_card = card
            self.sd_banner_text.setText(
                f"SD Card Ready: {card.volume_name}  ({len(card.video_files)} videos, {card.formatted_size})"
            )
            self.sd_card_banner.setVisible(True)
        else:
            self._detected_sd_card = None
            self.sd_card_banner.setVisible(False)

    def _on_autopilot_clicked(self) -> None:
        """One-Click Autopilot: Import from SD Card -> Auto-Sort -> Direct Rotate -> Auto Upload."""
        self._refresh_sd_card_banner()
        if not self._detected_sd_card or not self._detected_sd_card.video_files:
            QMessageBox.information(
                self,
                "No SD Card Detected",
                "No camera SD card with video clips was found. Plug in your SD card and click Check SD."
            )
            return

        if not self.auth_manager.is_connected():
            reply = QMessageBox.warning(
                self,
                "Google Photos Not Connected",
                "Connect your Google Photos account in Settings before running One-Click Autopilot.\n\nOpen Settings now?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if reply == QMessageBox.Yes:
                self._open_settings()
            return

        ws_dir = self.settings_mgr.settings.workspace_directory
        ws_status = self.settings_mgr.validate_workspace(ws_dir)
        if not ws_status.is_available or not ws_status.is_writable:
            QMessageBox.warning(
                self,
                "Workspace Required",
                f"Configure a valid workspace folder in Settings first:\n\n{ws_status.error_message}"
            )
            self._open_settings()
            return

        files = list(self._detected_sd_card.video_files)
        self._auto_chain_upload = True
        self._auto_rotate_after_scan = (self.active_project_id is not None)
        self._on_files_dropped(files)

        # If all files were already in queue (no new valid files triggered scan), kick off rotate & upload
        if not (self.scanner_worker and self.scanner_worker.isRunning()):
            self._auto_rotate_after_scan = False
            self._run_rotate_phase(auto_upload=True)

    # =========================================================================
    # Page 0: Album / Event Hub Handlers
    # =========================================================================

    def _refresh_album_hub(self) -> None:
        if not hasattr(self, "album_hub"):
            return
        events = self.db.get_all_event_projects()
        event_album_ids = set()
        for ev in events:
            event_album_ids.add(ev.slowmo_album_id)
            event_album_ids.add(ev.goal_album_id)

        all_albums = self.db.get_all_albums()
        albums_by_id = {a.id: a for a in all_albums if a.id is not None}
        standalone_albums = [a for a in all_albums if a.id not in event_album_ids]

        event_stats = self.db.get_event_project_job_stats()
        album_stats = self.db.get_album_job_stats()

        self.album_hub.set_google_connected(self.auth_manager.is_connected())
        self.album_hub.set_entries(events, event_stats, standalone_albums, album_stats, albums_by_id)

    def _provision_album(self, title: str) -> Optional[AlbumRecord]:
        existing = self.db.get_album_by_title(title)
        if existing and existing.id is not None:
            return existing

        if self.auth_manager.is_connected():
            client = self.upload_client or GooglePhotosUploadClient(self.auth_manager)
            try:
                res = client.create_album(title)
                rec = AlbumRecord(
                    google_album_id=res["id"],
                    title=res["title"],
                    product_url=res.get("productUrl"),
                    shareable_url=res.get("shareableUrl"),
                    is_writeable=res.get("isWriteable", True),
                    media_items_count=0,
                )
                return self.db.create_or_update_album(rec)
            except AlbumPermissionError as e:
                QMessageBox.critical(
                    self,
                    "Permission Denied",
                    f"Google Photos rejected album creation:\n\n{e}\n\n"
                    "Ensure your Google Account is authorized in Settings."
                )
                return None
            except Exception as e:
                reply = QMessageBox.question(
                    self,
                    "Google Photos Unavailable",
                    f"Could not reach Google Photos ({e}).\n\nCreate '{title}' as a Local Project instead?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.Yes,
                )
                if reply != QMessageBox.Yes:
                    return None

        rec = AlbumRecord(
            google_album_id=f"local:{uuid.uuid4().hex}",
            title=title,
            is_writeable=True,
        )
        return self.db.create_or_update_album(rec)

    def _on_create_event_requested(self, venue_name: str, team_name: str) -> None:
        venue = (venue_name or "").strip()
        team = (team_name or "").strip()
        if not venue:
            QMessageBox.warning(self, "Venue Required", "Please enter a Venue name first.")
            return

        # Auto-save arena preset if new and sync in background
        existing_arena = self.db.get_arena_by_name(venue)
        if not existing_arena:
            try:
                self.db.save_arena(name=venue)
                client = self.website_client or MiniSoccerDocsClient()
                w = VenuesSyncWorker(client=client, db=self.db, mode="replace")
                w.start()
            except Exception:
                pass

        slowmo_title, goal_title = EventProject.format_album_titles(venue, team)
        slowmo_alb = self._provision_album(slowmo_title)
        if not slowmo_alb or slowmo_alb.id is None:
            return
        goal_alb = self._provision_album(goal_title)
        if not goal_alb or goal_alb.id is None:
            return

        proj = EventProject(
            venue_name=venue,
            team_name=team,
            slowmo_album_id=slowmo_alb.id,
            goal_album_id=goal_alb.id,
        )
        saved_proj = self.db.create_event_project(proj)
        self.album_hub.clear_input()
        self._refresh_album_hub()
        if saved_proj.id is not None:
            self.open_event_workspace(saved_proj.id)
            self.statusBar().showMessage(
                f"Created '{slowmo_alb.title}' & '{goal_alb.title}'. Drop videos or use One-Click Autopilot.",
                6000,
            )

    def _on_create_album_requested(self, title: str) -> None:
        clean_title = (title or "").strip()
        if not clean_title:
            QMessageBox.warning(self, "Album Title Required", "Please enter an album title first.")
            return

        existing = self.db.get_album_by_title(clean_title)
        if existing and existing.id is not None:
            reply = QMessageBox.question(
                self,
                "Album Already Exists",
                f"Album '{clean_title}' already exists.\n\nOpen it now?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if reply == QMessageBox.Yes:
                self.album_hub.clear_input()
                self.open_album_workspace(existing.id)
            return

        saved = self._provision_album(clean_title)
        if not saved:
            return
        self.album_hub.clear_input()
        self._refresh_album_hub()
        if saved.id is not None:
            self.open_album_workspace(saved.id)
            self.statusBar().showMessage(f"Album '{saved.title}' ready.", 5000)

    def open_event_workspace(self, project_id: int) -> None:
        proj = self.db.get_event_project_by_id(project_id)
        if not proj:
            QMessageBox.warning(self, "Event Not Found", "Event project not found in database.")
            self._refresh_album_hub()
            return

        self.active_project_id = proj.id
        self.active_album_id = None
        self._active_slowmo_album_id = proj.slowmo_album_id
        self._active_goal_album_id = proj.goal_album_id
        self.category_filter = None
        self._update_filter_pills()

        slowmo_alb = self.db.get_album_by_id(proj.slowmo_album_id)
        goal_alb = self.db.get_album_by_id(proj.goal_album_id)

        self.active_album_label.setText(proj.display_title)
        is_synced = (slowmo_alb and not slowmo_alb.is_local_only) and (goal_alb and not goal_alb.is_local_only)
        if is_synced:
            self.active_album_status_badge.setText("Google Photos (2 Albums)")
            self.active_album_status_badge.setStyleSheet(
                "font-size: 11px; color: #1967d2; font-weight: 600; padding: 4px 10px; background: #e8f0fe; border-radius: 10px;"
            )
        else:
            self.active_album_status_badge.setText("Local Event (2 Albums)")
            self.active_album_status_badge.setStyleSheet(
                "font-size: 11px; color: #5f6368; padding: 4px 10px; background: #f1f3f4; border-radius: 10px;"
            )

        self.event_controls_widget.setVisible(True)
        self.album_copy_link_btn.setVisible(False)
        self.album_open_link_btn.setVisible(False)

        s_url = (slowmo_alb.shareable_url or slowmo_alb.product_url) if slowmo_alb else None
        g_url = (goal_alb.shareable_url or goal_alb.product_url) if goal_alb else None
        has_s = bool(s_url and validate_google_photos_url(s_url))
        has_g = bool(g_url and validate_google_photos_url(g_url))

        self._has_slowmo_link = has_s
        self._has_goal_link = has_g
        self.event_links_btn.setVisible(has_s or has_g)

        self.drop_zone.title_label.setText(f"Drop Event Videos for '{proj.display_title}'")
        self.drop_zone.subtitle_label.setText(
            "Automatically sorts Goal Moments (before 2 lens-cover clips) & Slowmo — Original SD files stay read-only"
        )
        self._refresh_sd_card_banner()
        self._load_persisted_jobs()
        self.stack.setCurrentIndex(1)

    def _show_event_links_menu(self) -> None:
        menu = QMenu(self)
        act_cp_s = menu.addAction(svg_icon("copy", color="#3c4043", size=14), "Copy Slowmo Link")
        act_cp_s.setEnabled(getattr(self, "_has_slowmo_link", False))
        act_cp_s.triggered.connect(lambda: self._on_copy_album_link(self._active_slowmo_album_id))

        act_op_s = menu.addAction(svg_icon("open_external", color="#3c4043", size=14), "Open Slowmo Album")
        act_op_s.setEnabled(getattr(self, "_has_slowmo_link", False))
        act_op_s.triggered.connect(lambda: self._on_open_album_link(self._active_slowmo_album_id))

        menu.addSeparator()

        act_cp_g = menu.addAction(svg_icon("copy", color="#3c4043", size=14), "Copy Goal Link")
        act_cp_g.setEnabled(getattr(self, "_has_goal_link", False))
        act_cp_g.triggered.connect(lambda: self._on_copy_album_link(self._active_goal_album_id))

        act_op_g = menu.addAction(svg_icon("open_external", color="#3c4043", size=14), "Open Goal Album")
        act_op_g.setEnabled(getattr(self, "_has_goal_link", False))
        act_op_g.triggered.connect(lambda: self._on_open_album_link(self._active_goal_album_id))

        menu.exec(self.event_links_btn.mapToGlobal(self.event_links_btn.rect().bottomLeft()))

    def open_album_workspace(self, album_db_id: int) -> None:
        album = self.db.get_album_by_id(album_db_id)
        if not album:
            QMessageBox.warning(self, "Album Not Found", "Album not found in database.")
            self._refresh_album_hub()
            return

        self.active_project_id = None
        self.active_album_id = album.id
        self.category_filter = None
        self.event_controls_widget.setVisible(False)
        self.event_links_btn.setVisible(False)
        self.active_album_label.setText(album.title)

        if album.is_local_only:
            self.active_album_status_badge.setText("Local Project")
            self.active_album_status_badge.setStyleSheet(
                "font-size: 11px; color: #5f6368; padding: 4px 10px; background: #f1f3f4; border-radius: 10px;"
            )
        else:
            self.active_album_status_badge.setText("Google Photos Album")
            self.active_album_status_badge.setStyleSheet(
                "font-size: 11px; color: #1967d2; font-weight: 600; padding: 4px 10px; background: #e8f0fe; border-radius: 10px;"
            )

        url = album.shareable_url or album.product_url
        has_url = bool(url and validate_google_photos_url(url))
        self.album_copy_link_btn.setVisible(has_url)
        self.album_open_link_btn.setVisible(has_url)

        self.drop_zone.title_label.setText(f"Drop Videos Into '{album.title}'")
        self.drop_zone.subtitle_label.setText(
            "Supports MP4 and MOV files from Finder or SD Cards — Original files are never modified"
        )
        self._refresh_sd_card_banner()
        self._load_persisted_jobs()
        self.stack.setCurrentIndex(1)

    def _on_back_to_albums_clicked(self) -> None:
        if (
            (self.worker and self.worker.isRunning())
            or (self.scanner_worker and self.scanner_worker.isRunning())
            or (self.upload_worker and self.upload_worker.isRunning())
        ):
            QMessageBox.warning(
                self,
                "Process Running",
                "Wait for active sorting, rotation, or upload to finish or cancel first."
            )
            return

        self.active_album_id = None
        self.active_project_id = None
        self.category_filter = None
        self._is_pipeline_paused = False
        self._paused_mode = None
        self._paused_job_ids = None
        self.progress_widget.setVisible(False)
        self.progress_bar.setValue(0)
        self.event_controls_widget.setVisible(False)
        self.event_links_btn.setVisible(False)
        self.scan_status_label.setVisible(False)
        self.drop_zone.title_label.setText("Drag & Drop Videos Here")
        self._refresh_album_hub()
        self.stack.setCurrentIndex(0)

    def _on_delete_event_requested(self, project_id: int) -> None:
        proj = self.db.get_event_project_by_id(project_id)
        if not proj:
            return
        reply = QMessageBox.question(
            self,
            "Remove Event from List?",
            f"Remove '{proj.display_title}' (and its 2 albums) from RotateFlow?\n\n"
            "(Original SD card files and Google Photos albums are NOT deleted).",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.db.delete_event_project(project_id)
            self._refresh_album_hub()

    def _on_refresh_albums_requested(self) -> None:
        if not self.auth_manager.is_connected():
            QMessageBox.warning(self, "Not Connected", "Google Photos account is not connected.")
            return

        self.album_hub.refresh_btn.setEnabled(False)
        self.album_hub.refresh_btn.setText("Syncing...")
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
            self._refresh_album_hub()
            self.statusBar().showMessage(f"Synced {len(api_albums)} album(s) from Google Photos.", 4000)
        except Exception as e:
            self._refresh_album_hub()
            QMessageBox.warning(
                self,
                "Sync Notice",
                f"Could not sync albums from Google Photos ({e}). Showing cached albums."
            )
        finally:
            self.album_hub.refresh_btn.setText("Refresh")
            self.album_hub.refresh_btn.setEnabled(self.auth_manager.is_connected())

    def _on_copy_album_link(self, album_db_id: Optional[int]) -> None:
        if album_db_id is None:
            return
        alb = self.db.get_album_by_id(album_db_id)
        url = (alb.shareable_url or alb.product_url) if alb else None
        if url and validate_google_photos_url(url):
            QGuiApplication.clipboard().setText(url)
            self.statusBar().showMessage(f"Copied link for '{alb.title}'.", 4000)
        else:
            QMessageBox.warning(self, "Link Unavailable", "Google Photos link is not available for this album yet.")

    def _on_open_album_link(self, album_db_id: Optional[int]) -> None:
        if album_db_id is None:
            return
        alb = self.db.get_album_by_id(album_db_id)
        url = (alb.shareable_url or alb.product_url) if alb else None
        if url and validate_google_photos_url(url):
            QDesktopServices.openUrl(QUrl(url))
        else:
            QMessageBox.warning(self, "Cannot Open Album", "No valid Google Photos URL recorded for this album.")

    def _on_delete_album_requested(self, album_db_id: int) -> None:
        alb = self.db.get_album_by_id(album_db_id)
        if not alb:
            return
        reply = QMessageBox.question(
            self,
            "Remove Album from List?",
            f"Remove '{alb.title}' from RotateFlow?\n\n"
            "(Original SD card files and Google Photos albums are NOT deleted).",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.db.delete_album_by_id(album_db_id)
            self._refresh_album_hub()

    # =========================================================================
    # Page 1: Workspace Queue, Sorting, Unified Rotate & Upload, Clean Output
    # =========================================================================

    def _get_workspace_jobs(self) -> List[Job]:
        if self.active_project_id is not None:
            return self.db.get_jobs_by_project(self.active_project_id)
        return self.db.get_jobs_by_album(self.active_album_id)

    def _get_upload_records_map(self) -> Dict[int, UploadRecord]:
        return {u.job_id: u for u in self.db.get_all_uploads()}

    def _load_persisted_jobs(self) -> None:
        jobs = self._get_workspace_jobs()
        upload_map = self._get_upload_records_map()
        if self.category_filter:
            display_jobs = [j for j in jobs if j.clip_category == self.category_filter]
        else:
            display_jobs = jobs
        self.queue_table.set_jobs(display_jobs, upload_records=upload_map)
        self._refresh_summary(all_jobs=jobs, upload_map=upload_map)
        self._update_action_buttons(all_jobs=jobs, upload_map=upload_map)

    def _update_filter_pills(self) -> None:
        mapping = {
            None: self.filter_all_btn,
            "GOAL_MOMENT": self.filter_goal_btn,
            "SLOWMO": self.filter_slowmo_btn,
            "MARKER": self.filter_marker_btn,
        }
        for cat, btn in mapping.items():
            btn.setObjectName("btnPillActive" if self.category_filter == cat else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _set_category_filter(self, category: Optional[str]) -> None:
        self.category_filter = category
        self._update_filter_pills()
        self._load_persisted_jobs()

    def _on_toggle_selected_category(self) -> None:
        if self.active_project_id is None:
            return
        proj = self.db.get_event_project_by_id(self.active_project_id)
        if not proj:
            return
        job_id = self.queue_table.get_selected_job_id()
        if not job_id:
            QMessageBox.information(self, "Select Video", "Select a video row in the table first.")
            return
        job = self.db.get_job_by_id(job_id)
        if not job:
            return
        cycle = {"SLOWMO": "GOAL_MOMENT", "GOAL_MOMENT": "MARKER", "MARKER": "SLOWMO"}
        next_cat = cycle.get(job.clip_category or "SLOWMO", "GOAL_MOMENT")
        if next_cat == "GOAL_MOMENT":
            next_alb = proj.goal_album_id
        elif next_cat == "SLOWMO":
            next_alb = proj.slowmo_album_id
        else:
            next_alb = None
        self.db.update_job_classification(job.id, next_cat, next_alb)
        self._load_persisted_jobs()
        self._refresh_album_hub()

    def _on_files_dropped(self, paths: List[str]) -> None:
        sorted_paths = sorted(paths, key=lambda p: natural_sort_key(os.path.basename(p)))
        existing_jobs = self._get_workspace_jobs()
        existing_paths: Set[str] = {os.path.normpath(j.source_path) for j in existing_jobs}

        valid_results, invalid_results, duplicates = FileValidator.validate_batch(sorted_paths, existing_paths)

        default_album_id = self.active_album_id
        default_category = None
        if self.active_project_id is not None:
            proj = self.db.get_event_project_by_id(self.active_project_id)
            if proj:
                default_album_id = proj.slowmo_album_id
                default_category = "SLOWMO"

        for v in valid_results:
            job = Job(
                original_filename=v.filename,
                source_path=v.path,
                file_size=v.file_size,
                file_extension=v.file_extension,
                status=JobStatus.READY,
                album_id=default_album_id,
                project_id=self.active_project_id,
                clip_category=default_category,
            )
            self.db.insert_job(job)

        for inv in invalid_results:
            job = Job(
                original_filename=inv.filename,
                source_path=inv.path,
                file_size=inv.file_size,
                file_extension=inv.file_extension,
                status=JobStatus.INVALID,
                album_id=default_album_id,
                project_id=self.active_project_id,
                error_message=inv.error_message,
            )
            try:
                self.db.insert_job(job)
            except Exception:
                pass

        self._load_persisted_jobs()
        self._refresh_album_hub()

        if duplicates:
            count = len(duplicates)
            msg = f"{count} duplicate file{'s were' if count > 1 else ' was'} skipped."
            self.statusBar().showMessage(msg, 5000)

        if self.active_project_id is not None and valid_results:
            self._start_marker_scan()

    def _start_marker_scan(self) -> None:
        if self.active_project_id is None:
            return
        if self.scanner_worker and self.scanner_worker.isRunning():
            return
        proj = self.db.get_event_project_by_id(self.active_project_id)
        if not proj:
            return

        self.scan_status_label.setText("Scanning marker clips...")
        self.scan_status_label.setVisible(True)
        self.rescan_markers_btn.setEnabled(False)
        self.rotate_upload_btn.setEnabled(False)

        self.scanner_worker = MarkerScannerWorker(
            db=self.db,
            project_id=proj.id,
            slowmo_album_id=proj.slowmo_album_id,
            goal_album_id=proj.goal_album_id,
            parent=self,
        )
        self.scanner_worker.scan_progress.connect(self._on_scan_progress)
        self.scanner_worker.scan_finished.connect(self._on_scan_finished)
        self.scanner_worker.start()

    def _on_scan_progress(self, current: int, total: int, filename: str) -> None:
        self.scan_status_label.setText(f"Sorting {current}/{total}: {filename}")

    def _on_scan_finished(self, slowmo_count: int, goal_count: int, marker_count: int) -> None:
        self.scan_status_label.setText(
            f"Sorted: {goal_count} Goal  |  {slowmo_count} Slowmo  |  {marker_count} Marker"
        )
        self.rescan_markers_btn.setEnabled(True)
        self._load_persisted_jobs()
        self._refresh_album_hub()
        self.statusBar().showMessage(
            f"Auto-sort complete: {goal_count} Goal Moment, {slowmo_count} Slowmo, {marker_count} Marker.",
            6000,
        )
        if self._auto_rotate_after_scan:
            self._auto_rotate_after_scan = False
            self._run_rotate_phase(auto_upload=self._auto_chain_upload)

    def _is_job_failed(self, job: Job, upload_map: Dict[int, UploadRecord]) -> bool:
        if job.clip_category == "MARKER":
            return False
        if job.status == JobStatus.FAILED:
            return True
        if job.status == JobStatus.COMPLETED and job.id is not None:
            urec = upload_map.get(job.id)
            if urec and urec.status == UploadStatus.FAILED:
                return True
        return False

    def _update_action_buttons(
        self,
        all_jobs: Optional[List[Job]] = None,
        upload_map: Optional[Dict[int, UploadRecord]] = None,
    ) -> None:
        is_rotating = bool(self.worker and self.worker.isRunning())
        is_uploading = bool(self.upload_worker and self.upload_worker.isRunning())
        busy = is_rotating or is_uploading
        is_event_mode = (self.active_project_id is not None)

        if busy:
            self.rotate_upload_btn.setEnabled(True)
            self.website_sync_btn.setEnabled(True)
            self.autopilot_btn.setEnabled(False)
            self.clean_output_btn.setEnabled(False)
            self.clear_btn.setEnabled(False)
            self.retry_selected_btn.setEnabled(False)
            self.rotate_upload_btn.setVisible(not is_event_mode)
            self.website_sync_btn.setVisible(is_event_mode)
            return

        jobs = all_jobs if all_jobs is not None else self._get_workspace_jobs()
        upload_map = upload_map if upload_map is not None else self._get_upload_records_map()

        non_marker = [j for j in jobs if j.clip_category != "MARKER"]
        has_rotatable = any(
            j.status in (JobStatus.READY, JobStatus.PENDING, JobStatus.STAGED, JobStatus.ANALYZED, JobStatus.FAILED)
            for j in non_marker
        )
        has_uploadable = any(
            j.status == JobStatus.COMPLETED
            and j.processed_path
            and os.path.isfile(j.processed_path)
            for j in non_marker
        )
        has_uploaded = any(j.status == JobStatus.UPLOADED for j in non_marker)
        can_rotate_upload = has_rotatable or has_uploadable

        # 1. Update Rotate & Upload Button (Standalone Mode)
        if self._is_pipeline_paused:
            self.rotate_upload_btn.setText("Resume")
            self.rotate_upload_btn.setObjectName("btnPrimary")
            self.rotate_upload_btn.setIcon(svg_icon("autopilot", color="#ffffff", size=14))
            self.rotate_upload_btn.setEnabled(True)

            self.website_sync_btn.setText("Resume")
            self.website_sync_btn.setObjectName("btnPrimary")
            self.website_sync_btn.setIcon(svg_icon("cloud", color="#ffffff", size=14))
            self.website_sync_btn.setEnabled(True)

            self.autopilot_btn.setEnabled(False)
            self.clean_output_btn.setEnabled(True)
            self.clear_btn.setEnabled(len(jobs) > 0)
            self.retry_selected_btn.setVisible(False)
        else:
            self.rotate_upload_btn.setText("Rotate & Upload")
            self.rotate_upload_btn.setObjectName("btnPrimary")
            self.rotate_upload_btn.setIcon(
                svg_icon("autopilot", color="#ffffff" if can_rotate_upload else "#9aa0a6", size=14)
            )
            self.rotate_upload_btn.setEnabled(can_rotate_upload)

            self.website_sync_btn.setText("Upload / Kirim ke Website")
            self.website_sync_btn.setObjectName("btnPrimary")
            self.website_sync_btn.setIcon(
                svg_icon("cloud", color="#ffffff" if (can_rotate_upload or has_uploaded) else "#9aa0a6", size=14)
            )
            self.website_sync_btn.setEnabled(can_rotate_upload or has_uploaded)

            self.autopilot_btn.setEnabled(True)
            self.clean_output_btn.setEnabled(True)
            self.clear_btn.setEnabled(len(jobs) > 0)

            # Retry Failed button: only visible if failed jobs exist
            jobs_by_id = {j.id: j for j in jobs if j.id is not None}
            all_failed = [j for j in jobs if self._is_job_failed(j, upload_map)]
            selected_ids = self.queue_table.get_selected_job_ids() if hasattr(self, "queue_table") else []
            selected_failed_count = sum(
                1 for jid in selected_ids
                if jid in jobs_by_id and self._is_job_failed(jobs_by_id[jid], upload_map)
            )
            if len(all_failed) > 0:
                self.retry_selected_btn.setVisible(True)
                self.retry_selected_btn.setEnabled(True)
                if selected_failed_count > 0:
                    self.retry_selected_btn.setText(f"Retry Selected ({selected_failed_count})")
                else:
                    self.retry_selected_btn.setText(f"Upload Ulang yang Gagal ({len(all_failed)})")

                if hasattr(self, "delete_failed_btn"):
                    self.delete_failed_btn.setVisible(True)
                    self.delete_failed_btn.setEnabled(True)
                    if selected_failed_count > 0:
                        self.delete_failed_btn.setText(f"Hapus Terpilih ({selected_failed_count})")
                    else:
                        self.delete_failed_btn.setText(f"Hapus yang Gagal ({len(all_failed)})")
            else:
                self.retry_selected_btn.setVisible(False)
                self.retry_selected_btn.setEnabled(False)
                self.retry_selected_btn.setText("Retry Selected")
                if hasattr(self, "delete_failed_btn"):
                    self.delete_failed_btn.setVisible(False)
                    self.delete_failed_btn.setEnabled(False)
                    self.delete_failed_btn.setText("Hapus yang Gagal")

        self.rotate_upload_btn.style().unpolish(self.rotate_upload_btn)
        self.rotate_upload_btn.style().polish(self.rotate_upload_btn)
        self.website_sync_btn.style().unpolish(self.website_sync_btn)
        self.website_sync_btn.style().polish(self.website_sync_btn)

        # Mode separation: In event mode show website_sync_btn, in standalone mode show rotate_upload_btn
        self.rotate_upload_btn.setVisible(not is_event_mode)
        self.website_sync_btn.setVisible(is_event_mode)

    def _set_pipeline_busy(self, busy: bool, label: str = "Rotate & Upload") -> None:
        if busy:
            self._is_pipeline_paused = False
            self.rotate_upload_btn.setText(label)
            self.rotate_upload_btn.setObjectName("btnDanger")
            self.rotate_upload_btn.setIcon(svg_icon("warning", color="#d93025", size=14))
            self.rotate_upload_btn.setEnabled(True)
            self.rotate_upload_btn.style().unpolish(self.rotate_upload_btn)
            self.rotate_upload_btn.style().polish(self.rotate_upload_btn)

            self.website_sync_btn.setText(f"{label} (Batal)")
            self.website_sync_btn.setObjectName("btnDanger")
            self.website_sync_btn.setIcon(svg_icon("warning", color="#d93025", size=14))
            self.website_sync_btn.setEnabled(True)
            self.website_sync_btn.style().unpolish(self.website_sync_btn)
            self.website_sync_btn.style().polish(self.website_sync_btn)

            self.pause_resume_btn.setText("Pause")
            self.pause_resume_btn.setObjectName("")
            self.pause_resume_btn.style().unpolish(self.pause_resume_btn)
            self.pause_resume_btn.style().polish(self.pause_resume_btn)
            self.pause_resume_btn.setEnabled(True)
            self.progress_widget.setVisible(True)

            self.autopilot_btn.setEnabled(False)
            self.clean_output_btn.setEnabled(False)
            self.clear_btn.setEnabled(False)
            self.retry_selected_btn.setEnabled(False)
        else:
            if not self._is_pipeline_paused:
                self.progress_widget.setVisible(False)
                self.progress_bar.setValue(0)
                self.progress_label.setText("Ready")
            self._update_action_buttons()

    def _on_pause_resume_clicked(self) -> None:
        """Pause active processing/upload cleanly, or resume from the exact saved point."""
        if self.worker and self.worker.isRunning():
            self._paused_mode = "rotate_and_upload" if self._auto_chain_upload else "rotate"
            self._paused_job_ids = list(self.worker.job_ids) if self.worker.job_ids is not None else None
            self.worker.pause()
            self.pause_resume_btn.setEnabled(False)
            self.pause_resume_btn.setText("Pausing...")
            self.progress_label.setText("Pausing after current video completes...")
            return

        if self.upload_worker and self.upload_worker.isRunning():
            self._paused_mode = "upload"
            self._paused_job_ids = list(self.upload_worker.job_ids) if self.upload_worker.job_ids is not None else None
            self.upload_worker.pause()
            self.pause_resume_btn.setEnabled(False)
            self.pause_resume_btn.setText("Pausing...")
            self.progress_label.setText("Pausing upload cleanly after current chunk...")
            return

        if self._is_pipeline_paused:
            mode = self._paused_mode or "rotate_and_upload"
            paused_ids = self._paused_job_ids
            self._is_pipeline_paused = False
            self._paused_mode = None
            self._paused_job_ids = None
            if mode == "upload":
                self._start_auto_upload(job_ids=paused_ids)
            elif mode == "rotate":
                self._run_rotate_phase(auto_upload=False, job_ids=paused_ids)
            else:
                self._run_rotate_phase(auto_upload=True, job_ids=paused_ids)

    def _on_rotate_and_upload_clicked(self) -> None:
        """Unified 1-click Rotate & Upload button (or Resume when paused, Cancel when busy)."""
        # Cancel active worker if running
        if self.worker and self.worker.isRunning():
            self._auto_chain_upload = False
            self._is_pipeline_paused = False
            self._paused_mode = None
            self._paused_job_ids = None
            self.worker.cancel()
            self.rotate_upload_btn.setEnabled(False)
            self.rotate_upload_btn.setText("Cancelling...")
            self.pause_resume_btn.setEnabled(False)
            return
        if self.upload_worker and self.upload_worker.isRunning():
            self._is_pipeline_paused = False
            self._paused_mode = None
            self._paused_job_ids = None
            self.upload_worker.cancel()
            self.rotate_upload_btn.setEnabled(False)
            self.rotate_upload_btn.setText("Cancelling...")
            self.pause_resume_btn.setEnabled(False)
            return

        if self._is_pipeline_paused:
            self._on_pause_resume_clicked()
            return

        if not self.auth_manager.is_connected():
            reply = QMessageBox.warning(
                self,
                "Google Photos Not Connected",
                "Connect your Google Photos account in Settings to Rotate & Upload automatically.\n\nOpen Settings now?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if reply == QMessageBox.Yes:
                self._open_settings()
            return

        self._run_rotate_phase(auto_upload=True)

    def _on_stage_and_analyze_clicked(self) -> None:
        """Programmatic/legacy staging & analysis entry point."""
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            return

        ws_dir = self.settings_mgr.settings.workspace_directory
        ws_status = self.settings_mgr.validate_workspace(ws_dir)
        if not ws_status.is_available or not ws_status.is_writable:
            return

        all_jobs = self._get_workspace_jobs()
        jobs_to_stage = [
            j for j in all_jobs
            if j.status in (JobStatus.READY, JobStatus.PENDING, JobStatus.FAILED)
            and j.clip_category != "MARKER"
        ]
        if not jobs_to_stage:
            return

        self._auto_chain_upload = False
        self.worker = PipelineWorker(
            self.db,
            ws_dir,
            enable_rotation=False,
            album_id=self.active_album_id,
            project_id=self.active_project_id,
            parent=self,
        )
        self.worker.job_updated.connect(self._on_job_updated)
        self.worker.batch_finished.connect(self._on_batch_finished)
        self.worker.start()

    def _on_delete_failed_clicked(self) -> None:
        """Delete failed videos from the queue so they no longer block progress or website sync."""
        if (self.worker and self.worker.isRunning()) or (self.upload_worker and self.upload_worker.isRunning()):
            return

        upload_map = self._get_upload_records_map()
        selected_ids = self.queue_table.get_selected_job_ids() if hasattr(self, "queue_table") else []
        jobs_by_id = {j.id: j for j in self._get_workspace_jobs() if j.id is not None}

        selected_failed = [
            jid for jid in selected_ids
            if jid in jobs_by_id and self._is_job_failed(jobs_by_id[jid], upload_map)
        ]
        target_ids = selected_failed if selected_failed else [j.id for j in self._get_workspace_jobs() if self._is_job_failed(j, upload_map) and j.id is not None]

        if not target_ids:
            QMessageBox.information(self, "Tidak Ada yang Gagal", "Tidak ada video yang gagal di antrean saat ini.")
            return

        count = len(target_ids)
        confirm = QMessageBox.question(
            self,
            "Konfirmasi Hapus Footage Gagal",
            f"Hapus {count} footage yang gagal/error dari antrean?\n\n"
            "File footage asli di kartu memori/storage Anda tetap aman dan tidak akan dihapus.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if confirm != QMessageBox.Yes:
            return

        self._delete_jobs_from_storage(target_ids)

    def _on_delete_jobs_from_queue(self, job_ids: List[int]) -> None:
        """Handle user deleting one or more jobs via keyboard (Delete/Backspace) or context menu."""
        if not job_ids:
            return
        if (self.worker and self.worker.isRunning()) or (self.upload_worker and self.upload_worker.isRunning()):
            QMessageBox.warning(self, "Proses Sedang Berjalan", "Tunggu hingga proses selesai atau batalkan proses terlebih dahulu sebelum menghapus item dari antrean.")
            return

        count = len(job_ids)
        title = "Hapus Video dari Antrean"
        msg = f"Hapus {count} video dari antrean?\n\nFile asli Anda tetap aman dan tidak akan dihapus." if count > 1 else "Hapus video ini dari antrean?\n\nFile asli Anda tetap aman dan tidak akan dihapus."
        confirm = QMessageBox.question(
            self,
            title,
            msg,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if confirm != QMessageBox.Yes:
            return

        self._delete_jobs_from_storage(job_ids)

    def _delete_jobs_from_storage(self, job_ids: List[int]) -> None:
        deleted = self.db.delete_jobs(job_ids)
        self._load_persisted_jobs()
        self._refresh_album_hub()
        self.statusBar().showMessage(f"Berhasil menghapus {deleted} video dari antrean.", 5000)

    def _on_retry_selected_clicked(self, targeted_ids: Optional[List[int]] = None) -> None:
        """Retry failed videos (selected in table, or all failed jobs if none selected)."""
        if (self.worker and self.worker.isRunning()) or (self.upload_worker and self.upload_worker.isRunning()):
            return

        selected_ids = targeted_ids if targeted_ids is not None else self.queue_table.get_selected_job_ids()
        jobs_by_id = {j.id: j for j in self._get_workspace_jobs() if j.id is not None}
        upload_map = self._get_upload_records_map()

        selected_failed = [
            jobs_by_id[jid]
            for jid in selected_ids
            if jid in jobs_by_id and self._is_job_failed(jobs_by_id[jid], upload_map)
        ]
        if not selected_failed:
            all_failed = [j for j in self._get_workspace_jobs() if self._is_job_failed(j, upload_map)]
            if all_failed:
                selected_failed = all_failed
            else:
                QMessageBox.information(
                    self,
                    "Select Failed Video",
                    "Select one or more failed video rows in the table first to retry them."
                )
                return

        rotate_retry_ids: List[int] = []
        upload_retry_ids: List[int] = []

        from core.metadata_extractor import MetadataExtractor
        for j in selected_failed:
            if j.id is None:
                continue
            has_processed_file = bool(
                j.status == JobStatus.COMPLETED
                and j.processed_path
                and os.path.isfile(j.processed_path)
                and os.path.getsize(j.processed_path) > 0
            )
            if has_processed_file:
                try:
                    meta = MetadataExtractor.extract_metadata(j.processed_path)
                    if meta.is_valid_video and meta.duration and meta.duration > 0:
                        actual_hash = RotationEngine._compute_file_sha256(j.processed_path)
                        if actual_hash != j.processed_hash:
                            self.db.update_job_processed_hash(j.id, actual_hash)
                            j.processed_hash = actual_hash
                except Exception:
                    pass
                upload_retry_ids.append(j.id)
            else:
                self.db.reset_job_for_retry(j.id)
                rotate_retry_ids.append(j.id)

        if rotate_retry_ids:
            if not self.auth_manager.is_connected() and upload_retry_ids:
                QMessageBox.warning(
                    self,
                    "Google Photos Not Connected",
                    "Connect your Google Photos account in Settings before retrying failed uploads."
                )
                return
            self._pending_upload_retry_ids = upload_retry_ids
            self._run_rotate_phase(
                auto_upload=self.auth_manager.is_connected(),
                job_ids=rotate_retry_ids,
            )
        elif upload_retry_ids:
            if not self.auth_manager.is_connected():
                reply = QMessageBox.warning(
                    self,
                    "Google Photos Not Connected",
                    "Connect your Google Photos account in Settings before retrying upload.\n\nOpen Settings now?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.Yes,
                )
                if reply == QMessageBox.Yes:
                    self._open_settings()
                return
            self._start_auto_upload(job_ids=upload_retry_ids)

    def _on_rotate_clicked(self) -> None:
        """Programmatic/legacy rotation-only entry point."""
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            return
        self._run_rotate_phase(auto_upload=False)

    def _run_rotate_phase(self, auto_upload: bool, job_ids: Optional[List[int]] = None) -> None:
        ws_dir = self.settings_mgr.settings.workspace_directory
        ws_status = self.settings_mgr.validate_workspace(ws_dir)
        if not ws_status.is_available or not ws_status.is_writable:
            self._auto_chain_upload = False
            self._pending_upload_retry_ids = []
            QMessageBox.warning(
                self,
                "External Storage Required",
                f"Cannot process videos because workspace is unavailable or not writable:\n\n"
                f"{ws_status.error_message or 'Please configure a valid workspace location in Settings.'}"
            )
            self._open_settings()
            return

        all_jobs = self._get_workspace_jobs()
        target_id_set = set(job_ids) if job_ids is not None else None
        jobs_to_process = [
            j for j in all_jobs
            if j.status in (JobStatus.READY, JobStatus.PENDING, JobStatus.STAGED, JobStatus.ANALYZED, JobStatus.FAILED)
            and j.clip_category != "MARKER"
            and (target_id_set is None or j.id in target_id_set)
        ]

        if not jobs_to_process:
            if auto_upload:
                # Skip straight to auto-upload if all non-marker videos are already rotated
                self._start_auto_upload(job_ids=job_ids)
                return
            QMessageBox.information(
                self,
                "No Pending Videos",
                "All valid videos in the queue have already been processed."
            )
            return

        preflight: PreflightResult = StagingEngine.check_preflight(jobs_to_process, ws_dir)
        if not preflight.is_sufficient:
            self._auto_chain_upload = False
            self._pending_upload_retry_ids = []
            QMessageBox.critical(
                self,
                "Insufficient Storage Space",
                f"Cannot begin processing:\n\n{preflight.error_message}\n\n"
                f"Required: {preflight.formatted_required}\n"
                f"Available: {preflight.formatted_available}"
            )
            return

        self._auto_chain_upload = auto_upload
        self._rotate_batch_total = len(jobs_to_process)
        self.progress_bar.setValue(0)
        self.progress_label.setText(f"Preparing rotation for {len(jobs_to_process)} video(s)...")
        self._set_pipeline_busy(True, "Cancel Processing")

        self.worker = PipelineWorker(
            self.db,
            ws_dir,
            job_ids=job_ids,
            enable_rotation=True,
            album_id=self.active_album_id,
            project_id=self.active_project_id,
            parent=self,
        )
        self.worker.batch_progress.connect(self._on_rotate_batch_progress)
        self.worker.job_updated.connect(self._on_job_updated)
        self.worker.batch_finished.connect(self._on_batch_finished)
        self.worker.start()

    def _on_rotate_batch_progress(self, current: int, total: int, filename: str) -> None:
        pct = int(((current - 1) / total) * 100) if total > 0 else 0
        self.progress_bar.setValue(pct)
        self.progress_label.setText(f"Rotating {current}/{total}: {filename} ({pct}%)")

    def _on_job_updated(self, job: Job) -> None:
        self._load_persisted_jobs()

    def _on_batch_finished(self, success_count: int, fail_count: int) -> None:
        was_paused = bool(self.worker and self.worker.was_paused)
        was_cancelled = bool(self.worker and self.worker.was_cancelled)
        targeted_ids = list(self.worker.job_ids) if (self.worker and self.worker.job_ids) else None
        self._check_workspace_health()
        self._load_persisted_jobs()
        self._refresh_album_hub()

        if was_paused:
            self._is_pipeline_paused = True
            total = max(1, self._rotate_batch_total)
            done = success_count + fail_count
            pct = min(99, int((done / total) * 100))
            self.progress_bar.setValue(pct)
            self.progress_label.setText(
                f"Paused rotation ({done}/{total} processed, {pct}%) — Click Resume to continue."
            )
            self.pause_resume_btn.setText("Resume")
            self.pause_resume_btn.setObjectName("btnPrimary")
            self.pause_resume_btn.style().unpolish(self.pause_resume_btn)
            self.pause_resume_btn.style().polish(self.pause_resume_btn)
            self.pause_resume_btn.setEnabled(True)
            self.statusBar().clearMessage()
            self._set_pipeline_busy(False)
            return

        should_upload = self._auto_chain_upload and not was_cancelled
        self._auto_chain_upload = False
        pending_upload_ids = list(self._pending_upload_retry_ids)
        self._pending_upload_retry_ids = []

        if should_upload and self.auth_manager.is_connected():
            self.progress_bar.setValue(100)
            self.progress_label.setText("Rotation complete. Starting Google Photos upload...")
            combined_ids: Optional[List[int]] = None
            if targeted_ids is not None:
                combined_ids = list(dict.fromkeys(targeted_ids + pending_upload_ids))
            self._start_auto_upload(job_ids=combined_ids)
            return

        self.statusBar().clearMessage()
        self.scan_status_label.setText("")
        self.scan_status_label.setVisible(False)
        self._set_pipeline_busy(False)
        if fail_count > 0 and not was_cancelled:
            QMessageBox.warning(
                self,
                "Rotation Finished with Failures",
                f"Rotated: {success_count}, Failed: {fail_count}.\n\n"
                "Select any failed row(s) in the table and click 'Retry Selected' to retry them."
            )

    def _promote_album_if_local(self, album_db_id: int) -> Optional[AlbumRecord]:
        alb = self.db.get_album_by_id(album_db_id)
        if not alb or not alb.is_local_only:
            return alb
        client = self.upload_client or GooglePhotosUploadClient(self.auth_manager)
        try:
            res = client.create_album(alb.title)
            return self.db.promote_local_album(
                album_db_id=alb.id,
                google_album_id=res["id"],
                product_url=res.get("productUrl"),
                shareable_url=res.get("shareableUrl"),
                is_writeable=res.get("isWriteable", True),
            )
        except Exception:
            return alb

    def _start_auto_upload(self, job_ids: Optional[List[int]] = None) -> None:
        """Automatically upload rotated non-marker videos without confirmation popups."""
        if not self.auth_manager.is_connected():
            self.statusBar().clearMessage()
            self.scan_status_label.setText("")
            self.scan_status_label.setVisible(False)
            self._set_pipeline_busy(False)
            return

        all_jobs = self._get_workspace_jobs()
        target_id_set = set(job_ids) if job_ids is not None else None
        ready_to_upload = [
            j for j in all_jobs
            if j.status == JobStatus.COMPLETED
            and j.clip_category != "MARKER"
            and j.processed_path
            and os.path.isfile(j.processed_path)
            and (target_id_set is None or j.id in target_id_set)
        ]

        if not ready_to_upload:
            self.statusBar().clearMessage()
            self.scan_status_label.setText("")
            self.scan_status_label.setVisible(False)
            self._set_pipeline_busy(False)
            return

        ws_dir = self.settings_mgr.settings.workspace_directory
        target_album_id: Optional[str] = None
        job_album_map: Optional[Dict[int, Optional[str]]] = None
        album_entries: List[Tuple[str, Optional[str], Optional[str]]] = []

        if self.active_project_id is not None:
            proj = self.db.get_event_project_by_id(self.active_project_id)
            if proj:
                slowmo_alb = self._promote_album_if_local(proj.slowmo_album_id)
                goal_alb = self._promote_album_if_local(proj.goal_album_id)
                self.open_event_workspace(proj.id)

                s_gid = slowmo_alb.google_album_id if (slowmo_alb and not slowmo_alb.is_local_only) else None
                g_gid = goal_alb.google_album_id if (goal_alb and not goal_alb.is_local_only) else None

                job_album_map = {}
                for j in ready_to_upload:
                    job_album_map[j.id] = g_gid if j.clip_category == "GOAL_MOMENT" else s_gid

                for alb in (slowmo_alb, goal_alb):
                    if alb and not alb.is_local_only:
                        album_entries.append((alb.title, alb.shareable_url, alb.product_url))
        elif self.active_album_id is not None:
            alb = self._promote_album_if_local(self.active_album_id)
            if alb and not alb.is_local_only:
                target_album_id = alb.google_album_id
                album_entries.append((alb.title, alb.shareable_url, alb.product_url))
                self.open_album_workspace(alb.id)

        self._last_upload_album_entries = album_entries
        self._upload_batch_idx = 1
        self._upload_batch_total = len(ready_to_upload)
        self._upload_current_name = ready_to_upload[0].original_filename
        self.progress_bar.setValue(0)
        self.progress_label.setText(f"Uploading 1/{len(ready_to_upload)}: {self._upload_current_name} — 0%")
        self._set_pipeline_busy(True, "Cancel Upload")

        self.upload_worker = UploadWorker(
            db=self.db,
            auth_manager=self.auth_manager,
            workspace_root=ws_dir,
            job_ids=[j.id for j in ready_to_upload if j.id is not None],
            album_id=target_album_id,
            upload_client=self.upload_client,
            job_album_map=job_album_map,
            parent=self,
        )
        self.upload_worker.upload_started.connect(self._on_auto_upload_item_started)
        self.upload_worker.upload_progress.connect(self._on_auto_upload_item_progress)
        self.upload_worker.batch_progress.connect(self._on_auto_upload_batch_progress)
        self.upload_worker.upload_finished.connect(lambda _jid, _ok, _msg: self._load_persisted_jobs())
        self.upload_worker.batch_finished.connect(self._on_auto_upload_finished)
        self.scan_status_label.setVisible(True)
        self.scan_status_label.setText(f"Uploading 1/{len(ready_to_upload)}...")
        self.upload_worker.start()

    def _on_auto_upload_item_started(self, _job_id: int, filename: str) -> None:
        self._upload_current_name = filename

    def _on_auto_upload_batch_progress(self, current: int, total: int) -> None:
        self._upload_batch_idx = current
        self._upload_batch_total = total
        self.scan_status_label.setText(f"Uploading {current}/{total}...")

    def _on_auto_upload_item_progress(self, _job_id: int, sent: int, tot: int) -> None:
        file_pct = int((sent / tot) * 100) if tot > 0 else 0
        total_items = max(1, self._upload_batch_total)
        cur_idx = max(1, self._upload_batch_idx)
        overall_pct = int((((cur_idx - 1) + (sent / tot if tot > 0 else 0.0)) / total_items) * 100)
        self.progress_bar.setValue(min(100, max(0, overall_pct)))
        msg = (
            f"Uploading {cur_idx}/{total_items}: {self._upload_current_name} — "
            f"{file_pct}% ({format_bytes(sent)} / {format_bytes(tot)})"
        )
        self.progress_label.setText(msg)
        self.statusBar().showMessage(msg)

    def _on_auto_upload_finished(self, success_count: int, fail_count: int) -> None:
        was_paused = bool(self.upload_worker and self.upload_worker.was_paused)
        was_cancelled = bool(self.upload_worker and self.upload_worker.was_cancelled)
        rate_limited = bool(self.upload_worker and self.upload_worker.rate_limited_stopped)

        # Immediately clear transient status bar text so UI never gets stuck at 100%
        self.statusBar().clearMessage()
        self.scan_status_label.setText("")
        self.scan_status_label.setVisible(False)

        if was_paused:
            self._is_pipeline_paused = True
            self._load_persisted_jobs()
            self._refresh_album_hub()
            cur_pct = self.progress_bar.value()
            self.progress_label.setText(
                f"Paused upload ({cur_pct}% — {success_count} file(s) completed) — Click Resume to continue."
            )
            self.pause_resume_btn.setText("Resume")
            self.pause_resume_btn.setObjectName("btnPrimary")
            self.pause_resume_btn.style().unpolish(self.pause_resume_btn)
            self.pause_resume_btn.style().polish(self.pause_resume_btn)
            self.pause_resume_btn.setEnabled(True)
            self._set_pipeline_busy(False)
            return

        self._is_pipeline_paused = False
        self._set_pipeline_busy(False)
        self._load_persisted_jobs()
        self._refresh_album_hub()

        if was_cancelled:
            return

        # Post-batch verification audit across the whole workspace
        all_jobs = self._get_workspace_jobs()
        incomplete_rotate = sum(
            1 for j in all_jobs
            if j.clip_category != "MARKER"
            and j.status in (JobStatus.READY, JobStatus.PENDING, JobStatus.STAGED, JobStatus.ANALYZED, JobStatus.FAILED)
        )
        incomplete_upload = sum(
            1 for j in all_jobs
            if j.clip_category != "MARKER"
            and j.status == JobStatus.COMPLETED
        )

        has_links = any(
            validate_google_photos_url(su or pu) for _, su, pu in self._last_upload_album_entries
        )
        if rate_limited or fail_count > 0 or (incomplete_rotate + incomplete_upload) > 0:
            if success_count > 0 and has_links:
                dlg = UploadCompleteLinksDialog(
                    success_count=success_count,
                    fail_count=fail_count + incomplete_rotate + incomplete_upload,
                    album_entries=self._last_upload_album_entries,
                    parent=self,
                )
                dlg.exec()
            if rate_limited or fail_count > 0 or (incomplete_rotate + incomplete_upload) > 0:
                QMessageBox.warning(
                    self,
                    "Incomplete / Failed Items Remaining",
                    f"Uploaded this run: {success_count}\n"
                    f"Failed this run: {fail_count}\n"
                    f"Remaining un-rotated/failed: {incomplete_rotate}\n"
                    f"Remaining not yet uploaded: {incomplete_upload}\n\n"
                    "Click 'Rotate & Upload' to finish all remaining items, or select specific failed rows and click 'Retry Selected'."
                )
        elif success_count > 0 and has_links:
            dlg = UploadCompleteLinksDialog(
                success_count=success_count,
                fail_count=fail_count,
                album_entries=self._last_upload_album_entries,
                parent=self,
            )
            dlg.exec()
        elif success_count > 0:
            QMessageBox.information(
                self,
                "Upload Complete",
                f"Successfully uploaded {success_count} video{'s' if success_count != 1 else ''} to Google Photos."
            )

        # Trigger automatic Mini Soccer Docs website ingest if armed for this event project
        if success_count > 0 and self.active_project_id is not None:
            self._maybe_auto_ingest_to_website(self.active_project_id)

    def _get_event_google_urls(self, proj: EventProject) -> Tuple[Optional[str], Optional[str]]:
        slowmo_alb = self.db.get_album_by_id(proj.slowmo_album_id)
        goal_alb = self.db.get_album_by_id(proj.goal_album_id)
        s_raw = (slowmo_alb.shareable_url or slowmo_alb.product_url) if slowmo_alb else None
        g_raw = (goal_alb.shareable_url or goal_alb.product_url) if goal_alb else None
        s_url = s_raw if validate_google_photos_url(s_raw) else None
        g_url = g_raw if validate_google_photos_url(g_raw) else None
        return s_url, g_url

    def _on_website_sync_clicked(self) -> None:
        """Open Mini Soccer Docs form (Nama Tempat, Tanggal, Tim) and send/arm auto-ingest."""
        # Cancel active worker if running (unified cancel behavior when busy)
        if self.worker and self.worker.isRunning():
            self._auto_chain_upload = False
            self._is_pipeline_paused = False
            self._paused_mode = None
            self._paused_job_ids = None
            self.worker.cancel()
            self.website_sync_btn.setEnabled(False)
            self.website_sync_btn.setText("Membatalkan...")
            self.rotate_upload_btn.setEnabled(False)
            self.rotate_upload_btn.setText("Cancelling...")
            self.pause_resume_btn.setEnabled(False)
            return
        if self.upload_worker and self.upload_worker.isRunning():
            self._is_pipeline_paused = False
            self._paused_mode = None
            self._paused_job_ids = None
            self.upload_worker.cancel()
            self.website_sync_btn.setEnabled(False)
            self.website_sync_btn.setText("Membatalkan...")
            self.rotate_upload_btn.setEnabled(False)
            self.rotate_upload_btn.setText("Cancelling...")
            self.pause_resume_btn.setEnabled(False)
            return

        if self._is_pipeline_paused:
            self._on_pause_resume_clicked()
            return

        if self.active_project_id is None:
            QMessageBox.information(
                self,
                "Dual-Album Event Diperlukan",
                "Fitur Kirim ke Website membutuhkan Event dengan 2 album (Video Slow Motion & Goal Moment).\n\n"
                "Buka atau buat Dual Album Event terlebih dahulu."
            )
            return

        proj = self.db.get_event_project_by_id(self.active_project_id)
        if not proj:
            return

        jobs = self._get_workspace_jobs()
        non_marker = [j for j in jobs if j.clip_category != "MARKER"]
        upload_map = self._get_upload_records_map()
        has_uploaded = any(j.status == JobStatus.UPLOADED for j in non_marker)
        has_failed = any(self._is_job_failed(j, upload_map) for j in non_marker)
        has_pending_to_upload = any(
            j.status in (JobStatus.READY, JobStatus.PENDING, JobStatus.STAGED, JobStatus.ANALYZED, JobStatus.COMPLETED)
            and not self._is_job_failed(j, upload_map)
            for j in non_marker
        )
        s_url, g_url = self._get_event_google_urls(proj)
        ready_to_send_now = bool(s_url and g_url and has_uploaded)

        client = self.website_client or MiniSoccerDocsClient()
        dlg = WebsiteSyncDialog(
            project=proj,
            website_client=client,
            db=self.db,
            ready_to_send_now=ready_to_send_now,
            parent=self,
        )
        if dlg.exec() != WebsiteSyncDialog.Accepted:
            return

        vals = dlg.values()
        if not vals:
            return

        # Auto-save arena if new or update image if missing
        v_name = (vals.get("venueName") or "").strip()
        if v_name:
            v_img = vals.get("imageUrl")
            existing_arena = self.db.get_arena_by_name(v_name)
            if not existing_arena:
                try:
                    self.db.save_arena(name=v_name, image_url=v_img)
                    client = self.website_client or MiniSoccerDocsClient()
                    w = VenuesSyncWorker(client=client, db=self.db, mode="replace")
                    w.start()
                except Exception:
                    pass
            elif v_img and not existing_arena.image_url:
                try:
                    self.db.save_arena(name=v_name, image_url=v_img, arena_id=existing_arena.id)
                except Exception:
                    pass

        # If user entered or clipboard-captured public shareable URLs, save them to the albums
        if vals.get("slowMotionUrl") and proj.slowmo_album_id:
            self.db.update_album_shareable_url(proj.slowmo_album_id, vals["slowMotionUrl"])
        if vals.get("goalMomentUrl") and proj.goal_album_id:
            self.db.update_album_shareable_url(proj.goal_album_id, vals["goalMomentUrl"])

        updated_proj = self.db.update_event_website_config(
            project_id=proj.id,
            team_slug=vals["teamSlug"] or "",
            team_name=vals["teamName"] or "",
            venue_name=vals["venueName"] or "",
            match_date=vals["date"] or "",
            image_url=vals.get("imageUrl"),
            pending_sync=True,
        )
        if not updated_proj:
            return

        if ready_to_send_now:
            self._start_website_ingest(updated_proj.id)
            if has_failed:
                self.statusBar().showMessage(
                    "Data pertandingan dikirim ke website. Catatan: Terdapat video gagal/belum terupload di antrean.",
                    7000,
                )
        elif has_pending_to_upload:
            if not self.auth_manager.is_connected():
                QMessageBox.information(
                    self,
                    "Detail Website Disimpan",
                    "Detail website berhasil disimpan. Hubungkan Google Photos di Settings lalu klik Rotate & Upload untuk otomatis mengirim ke website."
                )
                return
            self._run_rotate_phase(auto_upload=True)
        else:
            self.statusBar().showMessage(
                f"Target website disimpan ({updated_proj.website_team_name}). Data akan otomatis dikirim setelah upload album selesai.",
                6000,
            )

    def _maybe_auto_ingest_to_website(self, project_id: int) -> None:
        proj = self.db.get_event_project_by_id(project_id)
        if not proj or not proj.website_pending_sync:
            return
        s_url, g_url = self._get_event_google_urls(proj)
        if not s_url or not g_url:
            return
        self._start_website_ingest(project_id)

    def _start_website_ingest(self, project_id: int) -> None:
        if self.website_ingest_worker and self.website_ingest_worker.isRunning():
            return
        proj = self.db.get_event_project_by_id(project_id)
        if not proj or not proj.website_team_slug or not proj.website_venue_name or not proj.website_match_date:
            return

        s_url, g_url = self._get_event_google_urls(proj)
        if not s_url or not g_url:
            QMessageBox.warning(
                self,
                "Link Google Photos Belum Siap",
                "Pastikan album Video Slow Motion dan Goal Moment sudah ter-upload ke Google Photos dan memiliki link."
            )
            return

        ext_id = proj.external_match_id or f"rf-{proj.id}"
        client = self.website_client or MiniSoccerDocsClient()
        self.website_sync_btn.setEnabled(False)
        self.website_sync_btn.setText("Mengirim ke Website...")
        self.statusBar().showMessage("Mengirim link album ke Mini Soccer Docs...")

        self.website_ingest_worker = WebsiteIngestWorker(
            client=client,
            team_slug=proj.website_team_slug,
            venue_name=proj.website_venue_name,
            date_str=proj.website_match_date,
            slow_motion_url=s_url,
            goal_moment_url=g_url,
            external_match_id=ext_id,
            image_url=proj.website_image_url,
            parent=self,
        )
        self.website_ingest_worker.ingest_succeeded.connect(
            lambda res, pid=proj.id: self._on_website_ingest_succeeded(pid, res)
        )
        self.website_ingest_worker.ingest_failed.connect(self._on_website_ingest_failed)
        self.website_ingest_worker.start()

    def _on_website_ingest_succeeded(self, project_id: int, res: dict) -> None:
        self.statusBar().clearMessage()
        team_url = res.get("teamUrl")
        proj = self.db.mark_event_website_synced(project_id, team_url)
        self._update_action_buttons()
        dlg = WebsiteSyncSuccessDialog(
            team_name=(proj.website_team_name if proj else "") or (proj.website_team_slug if proj else ""),
            venue_name=(proj.website_venue_name if proj else "") or "",
            date_str=(proj.website_match_date if proj else "") or "",
            team_url=team_url,
            parent=self,
        )
        dlg.exec()

    def _on_website_ingest_failed(self, err_msg: str) -> None:
        self.statusBar().clearMessage()
        self._update_action_buttons()
        QMessageBox.warning(
            self,
            "Gagal Mengirim ke Website",
            f"Terjadi kesalahan saat mengirim ke Mini Soccer Docs:\n\n{err_msg}\n\n"
            "Anda dapat mencoba lagi lewat tombol 'Upload / Kirim ke Website' (externalMatchId tetap sama agar tidak duplikat)."
        )

    def _on_upload_clicked(self) -> None:
        """Programmatic/legacy manual upload dialog entry point."""
        if not self.auth_manager.is_connected():
            reply = QMessageBox.warning(
                self,
                "Google Photos Not Connected",
                "You must connect your Google Photos account in Settings before uploading videos.\n\n"
                "Would you like to open Settings now?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if reply == QMessageBox.Yes:
                self._open_settings()
            return

        all_jobs = self._get_workspace_jobs()
        ready_jobs = [
            j for j in all_jobs
            if j.status in (JobStatus.COMPLETED, JobStatus.UPLOADED)
            and j.clip_category != "MARKER"
            and j.processed_path
            and os.path.isfile(j.processed_path)
        ]
        if not ready_jobs:
            QMessageBox.information(
                self,
                "No Rotated Videos Ready",
                "There are no completed rotated videos ready to upload."
            )
            return

        active_project: Optional[EventProject] = None
        default_google_album_id: Optional[str] = None

        if self.active_project_id is not None:
            active_project = self.db.get_event_project_by_id(self.active_project_id)
            if active_project:
                self._promote_album_if_local(active_project.slowmo_album_id)
                self._promote_album_if_local(active_project.goal_album_id)
                self.open_event_workspace(active_project.id)
        elif self.active_album_id is not None:
            promoted = self._promote_album_if_local(self.active_album_id)
            if promoted and not promoted.is_local_only:
                default_google_album_id = promoted.google_album_id
                self.open_album_workspace(promoted.id)

        ws_dir = self.settings_mgr.settings.workspace_directory
        dialog = UploadSelectionDialog(
            db=self.db,
            auth_manager=self.auth_manager,
            workspace_root=ws_dir,
            upload_client=self.upload_client,
            default_album_id=default_google_album_id,
            album_db_id=self.active_album_id,
            event_project=active_project,
            parent=self,
        )
        dialog.exec()
        self._load_persisted_jobs()
        self._refresh_album_hub()
        if self.active_project_id is not None:
            self._maybe_auto_ingest_to_website(self.active_project_id)

    def _on_clean_local_output_clicked(self) -> None:
        """Delete local processed files ONLY for jobs already uploaded to Google Photos."""
        ws_dir = self.settings_mgr.settings.workspace_directory
        jobs = self._get_workspace_jobs()
        uploaded_with_files = [
            j for j in jobs
            if j.status == JobStatus.UPLOADED
            and j.processed_path
            and os.path.isfile(j.processed_path)
        ]
        if not uploaded_with_files:
            QMessageBox.information(
                self,
                "Nothing to Clean",
                "There are no local rotated output files marked UPLOADED to clean in this workspace."
            )
            return

        removed, freed = RotationEngine.cleanup_uploaded_outputs(self.db, ws_dir, jobs=uploaded_with_files)
        self._load_persisted_jobs()
        self._check_workspace_health()
        QMessageBox.information(
            self,
            "Local Output Cleaned",
            f"Removed {removed} uploaded file{'s' if removed != 1 else ''} from local workspace ({format_bytes(freed)} freed).\n\n"
            "Original SD card files and Google Photos uploads remain untouched."
        )

    def _refresh_summary(
        self,
        all_jobs: Optional[List[Job]] = None,
        upload_map: Optional[Dict[int, UploadRecord]] = None,
    ) -> None:
        jobs = all_jobs if all_jobs is not None else self._get_workspace_jobs()
        upload_map = upload_map if upload_map is not None else self._get_upload_records_map()
        total = len(jobs)
        valid = sum(1 for j in jobs if j.status in (JobStatus.READY, JobStatus.PENDING, JobStatus.STAGED, JobStatus.ANALYZED, JobStatus.PROCESSING, JobStatus.COMPLETED, JobStatus.UPLOADED))
        staged = sum(1 for j in jobs if j.staged_path and os.path.exists(j.staged_path))
        analyzed = sum(1 for j in jobs if j.status in (JobStatus.ANALYZED, JobStatus.PROCESSING, JobStatus.COMPLETED, JobStatus.UPLOADED))
        completed = sum(1 for j in jobs if j.status == JobStatus.COMPLETED)
        uploaded = sum(1 for j in jobs if j.status == JobStatus.UPLOADED)
        review = sum(1 for j in jobs if j.status == JobStatus.NEEDS_REVIEW)
        failed = sum(1 for j in jobs if j.status == JobStatus.INVALID or self._is_job_failed(j, upload_map))
        self._update_summary_counts(total, valid, staged, analyzed, completed, uploaded, review, failed)

    def _update_summary_counts(self, total: int, valid: int, staged: int, analyzed: int, completed: int, uploaded: int, review: int, failed: int) -> None:
        self.summary_label.setText(
            f"Total: {total}   |   Valid: {valid}   |   Staged: {staged}   |   Analyzed: {analyzed}   |   Completed: {completed}   |   Uploaded: {uploaded}   |   Review: {review}   |   Failed: {failed}"
        )

    def _on_clear_queue(self) -> None:
        jobs = self._get_workspace_jobs()
        if not jobs:
            return

        reply = QMessageBox.question(
            self,
            "Clear Queue",
            f"Remove all {len(jobs)} items from this queue?\n\n(Original source files will NOT be deleted).",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
        if reply == QMessageBox.Yes:
            self._is_pipeline_paused = False
            self._paused_mode = None
            self._paused_job_ids = None
            self.progress_widget.setVisible(False)
            self.progress_bar.setValue(0)
            if self.active_project_id is not None:
                self.db.clear_jobs_by_project(self.active_project_id)
            elif self.active_album_id is not None:
                self.db.clear_jobs_by_album(self.active_album_id)
            else:
                self.db.clear_all_jobs()
            self._load_persisted_jobs()
            self._refresh_album_hub()

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.settings_mgr, auth_manager=self.auth_manager, parent=self)
        dialog.settings_updated.connect(self._on_settings_updated)
        dialog.exec()
        self._on_settings_updated()

    def _on_settings_updated(self) -> None:
        self._check_workspace_health()
        self._refresh_album_hub()
