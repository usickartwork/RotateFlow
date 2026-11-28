"""Dialogs and background worker for syncing Dual-Album Events to Mini Soccer Docs website."""
from typing import Optional, List, Dict, Any
from PySide6.QtCore import Qt, QThread, Signal, QDate, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QComboBox,
    QDateEdit,
    QPushButton,
    QMessageBox,
    QWidget,
    QGroupBox,
)
from storage.models import EventProject, ArenaRecord, AlbumRecord
from storage.database import DatabaseManager
from core.minisoccer_docs import MiniSoccerDocsClient, TeamOption, resolve_venue_image_url
from core.upload_engine import validate_google_photos_url
from .icons import svg_icon, svg_pixmap
from .arena_dialog import ManageArenasDialog, VenuesSyncWorker, prepare_venues_payload


class TeamsFetchWorker(QThread):
    """Background worker fetching team dropdown options from GET /api/rotateflow/teams."""

    teams_loaded = Signal(list)   # List[TeamOption]
    fetch_failed = Signal(str)

    def __init__(self, client: MiniSoccerDocsClient, parent=None):
        super().__init__(parent)
        self.client = client

    def run(self) -> None:
        try:
            teams = self.client.fetch_teams()
            self.teams_loaded.emit(teams)
        except Exception as e:
            self.fetch_failed.emit(str(e))


class WebsiteIngestWorker(QThread):
    """Background worker posting match albums to POST /api/rotateflow/ingest."""

    ingest_succeeded = Signal(dict)  # response payload { ok: True, teamUrl: ... }
    ingest_failed = Signal(str)

    def __init__(
        self,
        client: MiniSoccerDocsClient,
        team_slug: str,
        venue_name: str,
        date_str: str,
        slow_motion_url: str,
        goal_moment_url: str,
        external_match_id: str,
        image_url: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.client = client
        self.team_slug = team_slug
        self.venue_name = venue_name
        self.date_str = date_str
        self.slow_motion_url = slow_motion_url
        self.goal_moment_url = goal_moment_url
        self.external_match_id = external_match_id
        self.image_url = image_url

    def run(self) -> None:
        try:
            res = self.client.ingest_match(
                team_slug=self.team_slug,
                venue_name=self.venue_name,
                date=self.date_str,
                slow_motion_url=self.slow_motion_url,
                goal_moment_url=self.goal_moment_url,
                external_match_id=self.external_match_id,
                image_url=self.image_url,
            )
            self.ingest_succeeded.emit(res)
        except Exception as e:
            self.ingest_failed.emit(str(e))


class WebsiteSyncSuccessDialog(QDialog):
    """Success modal shown after Mini Soccer Docs returns { ok: true, teamUrl }."""

    def __init__(
        self,
        team_name: str,
        venue_name: str,
        date_str: str,
        team_url: Optional[str],
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.team_name = team_name
        self.venue_name = venue_name
        self.date_str = date_str
        self.team_url = (team_url or "").strip()
        self.setWindowTitle("Berhasil Dikirim ke Website")
        self.setMinimumWidth(500)
        self.setModal(True)
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(12)
        icon_lbl = QLabel(self)
        icon_lbl.setPixmap(svg_pixmap("check", color="#1a73e8", size=28))
        hdr_row.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("Album berhasil dikirim ke Mini Soccer Docs", self)
        title_lbl.setObjectName("cardTitle")
        sub_lbl = QLabel(f"{self.team_name}  •  {self.venue_name}  •  {self.date_str}", self)
        sub_lbl.setObjectName("cardSubtitle")
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        hdr_row.addLayout(title_col, 1)
        layout.addLayout(hdr_row)

        if self.team_url:
            url_group = QGroupBox("Link Halaman Tim", self)
            url_layout = QHBoxLayout(url_group)
            url_layout.setSpacing(8)
            self.url_edit = QLineEdit(self.team_url, url_group)
            self.url_edit.setReadOnly(True)
            url_layout.addWidget(self.url_edit, 1)

            self.copy_btn = QPushButton("Copy", url_group)
            self.copy_btn.setIcon(svg_icon("copy", color="#3c4043", size=14))
            self.copy_btn.clicked.connect(self._copy_url)
            url_layout.addWidget(self.copy_btn)
            layout.addWidget(url_group)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        self.done_btn = QPushButton("Selesai", self)
        self.done_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.done_btn)

        if self.team_url:
            self.open_btn = QPushButton("Buka Halaman Tim", self)
            self.open_btn.setObjectName("btnPrimary")
            self.open_btn.setIcon(svg_icon("open_external", color="#ffffff", size=14))
            self.open_btn.clicked.connect(self._open_team_url)
            btn_row.addWidget(self.open_btn)

        layout.addLayout(btn_row)

    def _copy_url(self) -> None:
        if self.team_url:
            QGuiApplication.clipboard().setText(self.team_url)
            self.copy_btn.setText("Disalin!")

    def _open_team_url(self) -> None:
        if self.team_url:
            QDesktopServices.openUrl(QUrl(self.team_url))


class WebsiteSyncDialog(QDialog):
    """
    Form dialog shown when clicking 'Upload / Kirim ke Website'.
    Requires: Nama Tempat, Tanggal (YYYY-MM-DD), and Tim (fetched from GET /api/rotateflow/teams).
    """

    def __init__(
        self,
        project: EventProject,
        website_client: Optional[MiniSoccerDocsClient] = None,
        db: Optional[DatabaseManager] = None,
        ready_to_send_now: bool = False,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.project = project
        self.website_client = website_client or MiniSoccerDocsClient()
        self.db = db
        self.ready_to_send_now = ready_to_send_now
        self.slowmo_album: Optional[AlbumRecord] = (
            self.db.get_album_by_id(self.project.slowmo_album_id)
            if self.db and self.project.slowmo_album_id
            else None
        )
        self.goal_album: Optional[AlbumRecord] = (
            self.db.get_album_by_id(self.project.goal_album_id)
            if self.db and self.project.goal_album_id
            else None
        )
        self._active_clipboard_target: Optional[str] = None
        self._fetch_worker: Optional[TeamsFetchWorker] = None
        self._venues_worker: Optional[VenuesSyncWorker] = None
        self._selected_values: Optional[Dict[str, Optional[str]]] = None

        self.setWindowTitle("Upload / Kirim ke Website")
        self.setMinimumWidth(540)
        self.setModal(True)
        self._init_ui()
        self._load_saved_arenas()
        self._sync_arenas_to_website_on_open()
        self._load_teams()

        # Connect clipboard listener for automatic shareable link capture
        try:
            QGuiApplication.clipboard().dataChanged.connect(self._on_clipboard_data_changed)
        except Exception:
            pass

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)

        title = QLabel("Kirim ke Mini Soccer Docs", self)
        title.setObjectName("cardTitle")
        layout.addWidget(title)

        if self.ready_to_send_now:
            sub_text = "Album Slow Motion & Goal Moment sudah siap. Lengkapi detail di bawah untuk langsung mengirim ke website."
        else:
            sub_text = "Isi detail pertandingan. Begitu upload ke Google Photos selesai dan link terbentuk, data akan otomatis dikirim ke website."
        sub = QLabel(sub_text, self)
        sub.setObjectName("cardSubtitle")
        sub.setWordWrap(True)
        layout.addWidget(sub)

        # 1. Preset Arena & Nama Tempat
        arena_section = QVBoxLayout()
        arena_section.setSpacing(4)

        lbl_arena_preset = QLabel("Pilih Tempat / Arena Tersimpan", self)
        lbl_arena_preset.setStyleSheet("font-weight: 600; font-size: 11px; color: #5f6368;")
        arena_section.addWidget(lbl_arena_preset)

        arena_row = QHBoxLayout()
        arena_row.setSpacing(8)

        self.arena_combo = QComboBox(self)
        self.arena_combo.setMinimumWidth(260)
        self.arena_combo.currentIndexChanged.connect(self._on_arena_combo_changed)
        arena_row.addWidget(self.arena_combo, 1)

        self.manage_arena_btn = QPushButton("Kelola / Tambah Arena...", self)
        self.manage_arena_btn.setIcon(svg_icon("plus", color="#3c4043", size=13))
        self.manage_arena_btn.clicked.connect(self._on_manage_arenas)
        arena_row.addWidget(self.manage_arena_btn)

        arena_section.addLayout(arena_row)
        layout.addLayout(arena_section)

        lbl_venue = QLabel("Nama Tempat *", self)
        lbl_venue.setStyleSheet("font-weight: 600; font-size: 12px;")
        layout.addWidget(lbl_venue)

        self.venue_input = QLineEdit(self)
        self.venue_input.setPlaceholderText("Contoh: Eternal Arena")
        initial_venue = (self.project.website_venue_name or self.project.venue_name or "").strip()
        self.venue_input.setText(initial_venue)
        layout.addWidget(self.venue_input)

        # 2. Tanggal (YYYY-MM-DD)
        lbl_date = QLabel("Tanggal Pertandingan (YYYY-MM-DD) *", self)
        lbl_date.setStyleSheet("font-weight: 600; font-size: 12px;")
        layout.addWidget(lbl_date)

        self.date_edit = QDateEdit(self)
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        if self.project.website_match_date:
            parsed_d = QDate.fromString(self.project.website_match_date, "yyyy-MM-dd")
            self.date_edit.setDate(parsed_d if parsed_d.isValid() else QDate.currentDate())
        else:
            self.date_edit.setDate(QDate.currentDate())
        layout.addWidget(self.date_edit)

        # 3. Tim (Dropdown from API)
        lbl_team = QLabel("Tim *", self)
        lbl_team.setStyleSheet("font-weight: 600; font-size: 12px;")
        layout.addWidget(lbl_team)

        team_row = QHBoxLayout()
        team_row.setSpacing(8)
        self.team_combo = QComboBox(self)
        self.team_combo.setMinimumWidth(260)
        team_row.addWidget(self.team_combo, 1)

        self.refresh_teams_btn = QPushButton("Refresh", self)
        self.refresh_teams_btn.setIcon(svg_icon("refresh", color="#3c4043", size=14))
        self.refresh_teams_btn.clicked.connect(self._load_teams)
        team_row.addWidget(self.refresh_teams_btn)
        layout.addLayout(team_row)

        self.teams_status_label = QLabel("Mengambil daftar tim dari website...", self)
        self.teams_status_label.setStyleSheet("font-size: 11px; color: #5f6368;")
        layout.addWidget(self.teams_status_label)

        # 4. Link Google Photos (Smart Assistant & Clipboard Auto-Capture)
        gphotos_group = QGroupBox("Link Album Google Photos (Publik untuk Website)", self)
        gphotos_layout = QVBoxLayout(gphotos_group)
        gphotos_layout.setSpacing(8)

        hint_lbl = QLabel(
            "Klik <b>'Buka di Google Photos'</b> lalu klik <b>Bagikan (Share) ➜ Buat link</b>.<br>"
            "RotateFlow akan <b>otomatis menangkap link</b> dari clipboard tanpa perlu paste manual.",
            gphotos_group
        )
        hint_lbl.setStyleSheet("font-size: 11px; color: #5f6368; line-height: 1.4;")
        hint_lbl.setWordWrap(True)
        gphotos_layout.addWidget(hint_lbl)

        self.clipboard_toast = QLabel("", gphotos_group)
        self.clipboard_toast.setStyleSheet("font-size: 11px; font-weight: 600; color: #1e8e3e; background: #e6f4ea; padding: 4px 8px; border-radius: 4px;")
        self.clipboard_toast.setVisible(False)
        gphotos_layout.addWidget(self.clipboard_toast)

        # Slow Motion Row
        slowmo_hdr = QHBoxLayout()
        lbl_sm = QLabel("Video Slow Motion", gphotos_group)
        lbl_sm.setStyleSheet("font-weight: 600; font-size: 11px; color: #202124;")
        self.slowmo_status_lbl = QLabel("", gphotos_group)
        self.slowmo_status_lbl.setStyleSheet("font-size: 11px;")
        slowmo_hdr.addWidget(lbl_sm)
        slowmo_hdr.addStretch()
        slowmo_hdr.addWidget(self.slowmo_status_lbl)
        gphotos_layout.addLayout(slowmo_hdr)

        slowmo_row = QHBoxLayout()
        slowmo_row.setSpacing(6)
        init_slowmo = (self.slowmo_album.shareable_url if self.slowmo_album and self.slowmo_album.shareable_url else (self.slowmo_album.product_url if self.slowmo_album else "")) or ""
        self.slowmo_url_input = QLineEdit(init_slowmo, gphotos_group)
        self.slowmo_url_input.setPlaceholderText("https://photos.app.goo.gl/... (atau salin dari Google Photos)")
        self.slowmo_url_input.textChanged.connect(lambda t: self._update_link_status("slowmo", t))
        slowmo_row.addWidget(self.slowmo_url_input, 1)

        self.slowmo_open_btn = QPushButton("Buka di Google Photos", gphotos_group)
        self.slowmo_open_btn.setIcon(svg_icon("open_external", color="#1a73e8", size=13))
        self.slowmo_open_btn.setStyleSheet("color: #1a73e8; font-weight: 600;")
        self.slowmo_open_btn.clicked.connect(self._open_slowmo_in_gphotos)
        slowmo_row.addWidget(self.slowmo_open_btn)
        gphotos_layout.addLayout(slowmo_row)
        self._update_link_status("slowmo", init_slowmo)

        # Goal Moment Row
        goal_hdr = QHBoxLayout()
        lbl_gm = QLabel("Goal Moment", gphotos_group)
        lbl_gm.setStyleSheet("font-weight: 600; font-size: 11px; color: #202124;")
        self.goal_status_lbl = QLabel("", gphotos_group)
        self.goal_status_lbl.setStyleSheet("font-size: 11px;")
        goal_hdr.addWidget(lbl_gm)
        goal_hdr.addStretch()
        goal_hdr.addWidget(self.goal_status_lbl)
        gphotos_layout.addLayout(goal_hdr)

        goal_row = QHBoxLayout()
        goal_row.setSpacing(6)
        init_goal = (self.goal_album.shareable_url if self.goal_album and self.goal_album.shareable_url else (self.goal_album.product_url if self.goal_album else "")) or ""
        self.goal_url_input = QLineEdit(init_goal, gphotos_group)
        self.goal_url_input.setPlaceholderText("https://photos.app.goo.gl/... (atau salin dari Google Photos)")
        self.goal_url_input.textChanged.connect(lambda t: self._update_link_status("goal", t))
        goal_row.addWidget(self.goal_url_input, 1)

        self.goal_open_btn = QPushButton("Buka di Google Photos", gphotos_group)
        self.goal_open_btn.setIcon(svg_icon("open_external", color="#1a73e8", size=13))
        self.goal_open_btn.setStyleSheet("color: #1a73e8; font-weight: 600;")
        self.goal_open_btn.clicked.connect(self._open_goal_in_gphotos)
        goal_row.addWidget(self.goal_open_btn)
        gphotos_layout.addLayout(goal_row)
        self._update_link_status("goal", init_goal)

        layout.addWidget(gphotos_group)

        # 5. Cover Image URL (Opsional)
        lbl_img = QLabel("URL Foto Cover (Opsional)", self)
        lbl_img.setStyleSheet("font-weight: 600; font-size: 12px;")
        layout.addWidget(lbl_img)

        self.image_url_input = QLineEdit(self)
        self.image_url_input.setPlaceholderText("https://... (kosongkan jika tidak ada)")
        if self.project.website_image_url:
            self.image_url_input.setText(self.project.website_image_url)
        layout.addWidget(self.image_url_input)

        # Action Buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        self.cancel_btn = QPushButton("Batal", self)
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.cancel_btn)

        submit_label = "Kirim ke Website" if self.ready_to_send_now else "Simpan & Lanjutkan"
        self.submit_btn = QPushButton(submit_label, self)
        self.submit_btn.setObjectName("btnPrimary")
        self.submit_btn.setIcon(svg_icon("cloud", color="#ffffff", size=14))
        self.submit_btn.clicked.connect(self._on_submit)
        btn_row.addWidget(self.submit_btn)

        layout.addLayout(btn_row)

    def _load_saved_arenas(self) -> None:
        self.arena_combo.blockSignals(True)
        self.arena_combo.clear()
        self.arena_combo.addItem("-- Pilih Tempat Mini Soccer --", userData=None)

        if self.db:
            arenas = self.db.get_all_arenas()
            for arena in arenas:
                self.arena_combo.addItem(arena.name, userData=arena)

        self.arena_combo.blockSignals(False)

    def _on_arena_combo_changed(self, idx: int) -> None:
        if idx <= 0:
            return
        arena = self.arena_combo.currentData()
        if isinstance(arena, ArenaRecord):
            self.venue_input.setText(arena.name)
            if arena.image_url and not self.image_url_input.text().strip():
                self.image_url_input.setText(arena.image_url)

    def _on_manage_arenas(self) -> None:
        if not self.db:
            return
        dlg = ManageArenasDialog(db=self.db, website_client=self.website_client, parent=self)
        if dlg.exec() == QDialog.Accepted and dlg.selected_arena:
            self._load_saved_arenas()
            for i in range(self.arena_combo.count()):
                data = self.arena_combo.itemData(i)
                if isinstance(data, ArenaRecord) and data.id == dlg.selected_arena.id:
                    self.arena_combo.setCurrentIndex(i)
                    break
            self.venue_input.setText(dlg.selected_arena.name)
            if dlg.selected_arena.image_url and not self.image_url_input.text().strip():
                self.image_url_input.setText(dlg.selected_arena.image_url)
        else:
            self._load_saved_arenas()

    def _sync_arenas_to_website_on_open(self) -> None:
        """Silently sync saved arenas to website when opening publish/sync form."""
        if not self.db:
            return
        arenas = self.db.get_all_arenas()
        if not arenas:
            return
        payload = prepare_venues_payload(arenas)
        worker = VenuesSyncWorker(
            client=self.website_client,
            venues_payload=payload,
            mode="replace",
            parent=self,
        )
        # Background worker runs silently without blocking form open
        worker.start()
        self._venues_worker = worker

    def _load_teams(self) -> None:
        if self._fetch_worker and self._fetch_worker.isRunning():
            return
        self.refresh_teams_btn.setEnabled(False)
        self.teams_status_label.setText("Mengambil daftar tim dari Mini Soccer Docs...")
        self.teams_status_label.setStyleSheet("font-size: 11px; color: #5f6368;")

        self._fetch_worker = TeamsFetchWorker(self.website_client, parent=self)
        self._fetch_worker.teams_loaded.connect(self._on_teams_loaded)
        self._fetch_worker.fetch_failed.connect(self._on_teams_failed)
        self._fetch_worker.start()

    def _on_teams_loaded(self, teams: List[TeamOption]) -> None:
        self.refresh_teams_btn.setEnabled(True)
        self.team_combo.clear()
        if not teams:
            self.teams_status_label.setText("Belum ada daftar tim yang diterima dari server.")
            self.teams_status_label.setStyleSheet("font-size: 11px; color: #d93025;")
            return

        selected_idx = 0
        saved_slug = (self.project.website_team_slug or "").strip().lower()
        proj_team = (self.project.team_name or "").strip().lower()

        for idx, team in enumerate(teams):
            self.team_combo.addItem(team.name, userData=team.slug)
            t_slug = team.slug.lower()
            t_name = team.name.lower()
            if saved_slug and t_slug == saved_slug:
                selected_idx = idx
            elif not saved_slug and proj_team and (proj_team in t_name or proj_team in t_slug):
                selected_idx = idx

        self.team_combo.setCurrentIndex(selected_idx)
        self.teams_status_label.setText(f"{len(teams)} tim tersedia dari Mini Soccer Docs.")
        self.teams_status_label.setStyleSheet("font-size: 11px; color: #1a73e8;")

    def _on_teams_failed(self, err_msg: str) -> None:
        self.refresh_teams_btn.setEnabled(True)
        self.teams_status_label.setText(f"Gagal memuat tim: {err_msg}")
        self.teams_status_label.setStyleSheet("font-size: 11px; color: #d93025;")

    def _open_slowmo_in_gphotos(self) -> None:
        self._active_clipboard_target = "slowmo"
        url = self._get_album_web_url(self.slowmo_album)
        title = self.slowmo_album.title if self.slowmo_album else "Video Slow Motion"
        QDesktopServices.openUrl(QUrl(url))
        self.clipboard_toast.setText(f"Membuka Google Photos... Buka album '{title}', lalu klik Bagikan ➜ Buat link.")
        self.clipboard_toast.setVisible(True)

    def _open_goal_in_gphotos(self) -> None:
        self._active_clipboard_target = "goal"
        url = self._get_album_web_url(self.goal_album)
        title = self.goal_album.title if self.goal_album else "Goal Moment"
        QDesktopServices.openUrl(QUrl(url))
        self.clipboard_toast.setText(f"Membuka Google Photos... Buka album '{title}', lalu klik Bagikan ➜ Buat link.")
        self.clipboard_toast.setVisible(True)

    def _get_album_web_url(self, alb: Optional[AlbumRecord]) -> str:
        if not alb:
            return "https://photos.google.com/albums"
        if alb.shareable_url and validate_google_photos_url(alb.shareable_url):
            return alb.shareable_url
        # For unshared albums, direct to Google Photos Albums page where they sit right at the top
        return "https://photos.google.com/albums"

    def _update_link_status(self, kind: str, url: str) -> None:
        url_clean = (url or "").strip()
        lbl = self.slowmo_status_lbl if kind == "slowmo" else self.goal_status_lbl
        if not url_clean:
            lbl.setText("Belum ada link")
            lbl.setStyleSheet("font-size: 11px; color: #5f6368;")
        elif "goo.gl" in url_clean or "/share/" in url_clean:
            lbl.setText("✅ Link Publik Aktif")
            lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #1e8e3e;")
        elif "/lr/album/" in url_clean:
            lbl.setText("⚠️ Link Privat (Buka & Buat Link)")
            lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #d93025;")
        else:
            lbl.setText("Link Tersimpan")
            lbl.setStyleSheet("font-size: 11px; color: #1a73e8;")

    def _on_clipboard_data_changed(self) -> None:
        try:
            clipboard = QGuiApplication.clipboard()
            text = (clipboard.text() or "").strip()
        except Exception:
            return

        if not text or not validate_google_photos_url(text):
            return

        # Check if it looks like a public shareable URL
        is_share_url = "goo.gl" in text or "/share/" in text
        if not is_share_url:
            return

        target = self._active_clipboard_target
        if target == "slowmo" or (not target and "goo.gl" not in self.slowmo_url_input.text()):
            self.slowmo_url_input.setText(text)
            self._update_link_status("slowmo", text)
            if self.db and self.slowmo_album:
                self.db.update_album_shareable_url(self.slowmo_album.id, text)
            self.clipboard_toast.setText("✅ Link Slow Motion berhasil ditangkap dari clipboard!")
            self.clipboard_toast.setVisible(True)
            self._active_clipboard_target = None
        elif target == "goal" or (not target and "goo.gl" not in self.goal_url_input.text()):
            self.goal_url_input.setText(text)
            self._update_link_status("goal", text)
            if self.db and self.goal_album:
                self.db.update_album_shareable_url(self.goal_album.id, text)
            self.clipboard_toast.setText("✅ Link Goal Moment berhasil ditangkap dari clipboard!")
            self.clipboard_toast.setVisible(True)
            self._active_clipboard_target = None

    def _on_submit(self) -> None:
        venue = self.venue_input.text().strip()
        if not venue:
            QMessageBox.warning(self, "Nama Tempat Wajib", "Masukkan Nama Tempat terlebih dahulu (contoh: Eternal Arena).")
            return

        date_str = self.date_edit.date().toString("yyyy-MM-dd")
        team_slug = self.team_combo.currentData()
        team_name = self.team_combo.currentText().strip()
        if not team_slug:
            QMessageBox.warning(
                self,
                "Tim Wajib Dipilih",
                "Daftar tim belum tersedia atau belum dipilih. Pastikan Mini Soccer Docs berjalan lalu klik Refresh."
            )
            return

        image_url = self.image_url_input.text().strip() or None
        if image_url:
            image_url = resolve_venue_image_url(image_url)

        slowmo_url = self.slowmo_url_input.text().strip() or None
        goal_url = self.goal_url_input.text().strip() or None

        self._selected_values = {
            "venueName": venue,
            "date": date_str,
            "teamSlug": str(team_slug),
            "teamName": team_name,
            "imageUrl": image_url,
            "slowMotionUrl": slowmo_url,
            "goalMomentUrl": goal_url,
        }
        self.accept()

    def done(self, result: int) -> None:
        try:
            QGuiApplication.clipboard().dataChanged.disconnect(self._on_clipboard_data_changed)
        except Exception:
            pass
        for w in (self._fetch_worker, self._venues_worker):
            if w and w.isRunning():
                w.wait(3000)
        super().done(result)

    def values(self) -> Optional[Dict[str, Optional[str]]]:
        return self._selected_values
