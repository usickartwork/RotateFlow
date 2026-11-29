"""Album & Event Project Hub landing view for RotateFlow (Page 0) — Clean White List + Pop-up Create."""
from typing import List, Dict, Optional
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QWidget,
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QComboBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QFrame,
    QMenu,
    QMessageBox,
)
from storage.models import AlbumRecord, EventProject, ArenaRecord
from storage.database import DatabaseManager
from core.minisoccer_docs import MiniSoccerDocsClient
from core.upload_engine import validate_google_photos_url
from .icons import svg_icon
from .arena_dialog import ManageArenasDialog, VenuesSyncWorker


class CreateDualAlbumDialog(QDialog):
    """Modal dialog prompted when user clicks 'Create Dual Album'."""

    def __init__(
        self,
        db: Optional[DatabaseManager] = None,
        website_client: Optional[MiniSoccerDocsClient] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.db = db
        self.website_client = website_client or MiniSoccerDocsClient()
        self.selected_arena: Optional[ArenaRecord] = None
        self._venues_worker: Optional[VenuesSyncWorker] = None
        self.setWindowTitle("Create Dual Album Event")
        self.setMinimumWidth(500)
        self.setModal(True)
        self._init_ui()
        self._load_saved_arenas()
        self._sync_arenas_to_website_on_open()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)

        title = QLabel("Create Event (Slowmo & Goal Moment)", self)
        title.setObjectName("cardTitle")
        layout.addWidget(title)

        desc = QLabel(
            "Enter the Venue and Team Name. RotateFlow creates both albums at once and "
            "separates Goal Moments marked by 2 lens-cover clips.",
            self,
        )
        desc.setObjectName("cardSubtitle")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        # Arena Preset Selection Row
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

        self.venue_input = QLineEdit(self)
        self.venue_input.setObjectName("albumTitleInput")
        self.venue_input.setPlaceholderText("Venue name (e.g. Lapangan Mini Soccer Eternal)")
        self.venue_input.textChanged.connect(self._update_preview)
        layout.addWidget(self.venue_input)

        self.team_input = QLineEdit(self)
        self.team_input.setObjectName("albumTitleInput")
        self.team_input.setPlaceholderText("Team / Club name (e.g. Persebaya)")
        self.team_input.textChanged.connect(self._update_preview)
        self.team_input.returnPressed.connect(self._on_submit)
        layout.addWidget(self.team_input)

        self.preview_label = QLabel("", self)
        self.preview_label.setWordWrap(True)
        self.preview_label.setStyleSheet(
            "background: #f1f3f4; border-radius: 10px; padding: 10px 12px; font-size: 11px; color: #3c4043;"
        )
        self._update_preview()
        layout.addWidget(self.preview_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        cancel_btn = QPushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        create_btn = QPushButton("Create 2 Albums", self)
        create_btn.setObjectName("btnPrimary")
        create_btn.setIcon(svg_icon("plus", color="#ffffff", size=14))
        create_btn.clicked.connect(self._on_submit)
        btn_row.addWidget(create_btn)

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

    def _sync_arenas_to_website_on_open(self) -> None:
        """Silently sync saved arenas from/to website on open to ensure fresh list."""
        if not self.db or not self.website_client:
            return
        worker = VenuesSyncWorker(
            client=self.website_client,
            db=self.db,
            mode="upsert",
            parent=self,
        )
        worker.sync_succeeded.connect(lambda _: self._load_saved_arenas())
        worker.start()
        self._venues_worker = worker

    def _on_arena_combo_changed(self, idx: int) -> None:
        if idx <= 0:
            return
        arena = self.arena_combo.currentData()
        if isinstance(arena, ArenaRecord):
            self.selected_arena = arena
            self.venue_input.setText(arena.name)

    def _on_manage_arenas(self) -> None:
        if not self.db:
            return
        dlg = ManageArenasDialog(db=self.db, website_client=self.website_client, parent=self)
        if dlg.exec() == QDialog.Accepted and dlg.selected_arena:
            self._load_saved_arenas()
            # Find and select the chosen arena in combo
            for i in range(self.arena_combo.count()):
                data = self.arena_combo.itemData(i)
                if isinstance(data, ArenaRecord) and data.id == dlg.selected_arena.id:
                    self.arena_combo.setCurrentIndex(i)
                    break
            self.selected_arena = dlg.selected_arena
            self.venue_input.setText(dlg.selected_arena.name)
        else:
            self._load_saved_arenas()

    def _update_preview(self) -> None:
        venue = self.venue_input.text().strip() or "<Venue>"
        team = self.team_input.text().strip()
        slowmo_t, goal_t = EventProject.format_album_titles(venue, team)
        self.preview_label.setText(
            f"Album 1: <b>{slowmo_t}</b><br>Album 2: <b>{goal_t}</b>"
        )

    def _on_submit(self) -> None:
        if not self.venue_input.text().strip():
            QMessageBox.warning(self, "Venue Required", "Please enter a Venue name first.")
            return
        self.accept()

    def done(self, result: int) -> None:
        if self._venues_worker and self._venues_worker.isRunning():
            self._venues_worker.wait(3000)
        super().done(result)

    def closeEvent(self, event) -> None:
        if self._venues_worker and self._venues_worker.isRunning():
            self._venues_worker.wait(3000)
        super().closeEvent(event)

    def values(self) -> tuple:
        return self.venue_input.text().strip(), self.team_input.text().strip()


class CreateSingleAlbumDialog(QDialog):
    """Modal dialog prompted when user clicks 'Create Single Album'."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle("Create Single Album")
        self.setMinimumWidth(420)
        self.setModal(True)
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)

        title = QLabel("Create Single Album", self)
        title.setObjectName("cardTitle")
        layout.addWidget(title)

        self.title_input = QLineEdit(self)
        self.title_input.setObjectName("albumTitleInput")
        self.title_input.setPlaceholderText("Enter album title (e.g. Fun Match 2026)...")
        self.title_input.returnPressed.connect(self._on_submit)
        layout.addWidget(self.title_input)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        cancel_btn = QPushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        create_btn = QPushButton("Create Album", self)
        create_btn.setObjectName("btnPrimary")
        create_btn.setIcon(svg_icon("plus", color="#ffffff", size=14))
        create_btn.clicked.connect(self._on_submit)
        btn_row.addWidget(create_btn)

        layout.addLayout(btn_row)

    def _on_submit(self) -> None:
        if not self.title_input.text().strip():
            QMessageBox.warning(self, "Album Title Required", "Please enter an album title first.")
            return
        self.accept()

    def album_title(self) -> str:
        return self.title_input.text().strip()


class AlbumHubWidget(QWidget):
    """
    Clean Home list view displaying Albums & Events with toolbar action buttons
    that prompt pop-up forms for creating Dual or Single albums.
    """

    create_event_requested = Signal(str, str)   # venue_name, team_name
    open_event_requested = Signal(int)          # event_projects.id
    delete_event_requested = Signal(int)        # event_projects.id

    create_album_requested = Signal(str)        # standalone album title
    open_album_requested = Signal(int)          # standalone albums.id
    refresh_albums_requested = Signal()         # Sync with Google Photos
    copy_link_requested = Signal(int)           # albums.id
    open_link_requested = Signal(int)           # albums.id
    delete_album_requested = Signal(int)        # standalone albums.id

    def __init__(
        self,
        db: Optional[DatabaseManager] = None,
        website_client: Optional[MiniSoccerDocsClient] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.db = db
        self.website_client = website_client or MiniSoccerDocsClient()
        self._row_entry: Dict[int, tuple] = {}
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(12)

        list_card = QFrame(self)
        list_card.setObjectName("albumCard")
        list_layout = QVBoxLayout(list_card)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(12)

        header_row = QHBoxLayout()
        header_row.setSpacing(10)

        lbl_list_title = QLabel("Albums & Events", list_card)
        lbl_list_title.setObjectName("cardTitle")
        header_row.addWidget(lbl_list_title)

        header_row.addStretch()

        self.refresh_btn = QPushButton("Refresh", list_card)
        self.refresh_btn.setIcon(svg_icon("refresh", color="#3c4043", size=14))
        self.refresh_btn.setToolTip("Sync albums with Google Photos")
        self.refresh_btn.clicked.connect(self.refresh_albums_requested.emit)
        header_row.addWidget(self.refresh_btn)

        self.manage_arenas_btn = QPushButton("Kelola Arena", list_card)
        self.manage_arenas_btn.setIcon(svg_icon("cloud", color="#3c4043", size=14))
        self.manage_arenas_btn.setToolTip("Kelola preset arena dan sinkronkan dengan website Mini Soccer Docs")
        self.manage_arenas_btn.clicked.connect(self._on_manage_arenas_direct)
        header_row.addWidget(self.manage_arenas_btn)

        self.create_single_btn = QPushButton("Create Single Album", list_card)
        self.create_single_btn.setIcon(svg_icon("album", color="#3c4043", size=14))
        self.create_single_btn.clicked.connect(self.open_create_single_dialog)
        header_row.addWidget(self.create_single_btn)

        self.create_dual_btn = QPushButton("Create Dual Album", list_card)
        self.create_dual_btn.setIcon(svg_icon("plus", color="#ffffff", size=14))
        self.create_dual_btn.setObjectName("btnPrimary")
        self.create_dual_btn.clicked.connect(self.open_create_dual_dialog)
        header_row.addWidget(self.create_dual_btn)

        list_layout.addLayout(header_row)

        self.empty_label = QLabel(
            "No albums or events yet.\nClick 'Create Dual Album' or 'Create Single Album' above to start.",
            list_card,
        )
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setStyleSheet("color: #5f6368; padding: 36px; font-size: 13px;")
        list_layout.addWidget(self.empty_label, 1)

        self.album_table = QTableWidget(0, 4, list_card)
        self.album_table.setObjectName("albumListTable")
        self.album_table.setHorizontalHeaderLabels(["Event / Album", "Videos & Sort", "Status", "Actions"])
        self.album_table.setAlternatingRowColors(False)
        self.album_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.album_table.setSelectionMode(QTableWidget.SingleSelection)
        self.album_table.setShowGrid(False)
        self.album_table.verticalHeader().setVisible(False)
        self.album_table.verticalHeader().setDefaultSectionSize(56)
        self.album_table.setEditTriggers(QTableWidget.NoEditTriggers)

        header = self.album_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Fixed)
        self.album_table.setColumnWidth(3, 270)

        self.album_table.cellDoubleClicked.connect(self._on_row_double_clicked)
        list_layout.addWidget(self.album_table, 1)

        layout.addWidget(list_card, 1)

    def open_create_dual_dialog(self) -> None:
        dlg = CreateDualAlbumDialog(db=self.db, website_client=self.website_client, parent=self)
        if dlg.exec() == QDialog.Accepted:
            venue, team = dlg.values()
            self.submit_event(venue, team)

    def _on_manage_arenas_direct(self) -> None:
        if not self.db:
            return
        dlg = ManageArenasDialog(db=self.db, website_client=self.website_client, parent=self)
        dlg.exec()

    def open_create_single_dialog(self) -> None:
        dlg = CreateSingleAlbumDialog(parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.submit_single_album(dlg.album_title())

    def submit_event(self, venue: str, team: str = "") -> None:
        self.create_event_requested.emit(venue.strip(), team.strip())

    def submit_single_album(self, title: str) -> None:
        self.create_album_requested.emit(title.strip())

    def set_google_connected(self, connected: bool) -> None:
        self.refresh_btn.setEnabled(connected)

    def set_albums(self, albums: List[AlbumRecord], stats: Dict[int, Dict[str, int]]) -> None:
        self.set_entries([], {}, albums, stats)

    def set_entries(
        self,
        events: List[EventProject],
        event_stats: Dict[int, Dict[str, int]],
        standalone_albums: List[AlbumRecord],
        album_stats: Dict[int, Dict[str, int]],
        albums_by_id: Optional[Dict[int, AlbumRecord]] = None,
    ) -> None:
        """Populate list with EventProjects (2-album) followed by standalone albums."""
        self._row_entry.clear()
        self.album_table.setRowCount(0)
        albums_by_id = albums_by_id or {}

        total_rows = len(events) + len(standalone_albums)
        self.empty_label.setVisible(total_rows == 0)
        self.album_table.setVisible(total_rows > 0)

        row_idx = 0
        for ev in events:
            self.album_table.insertRow(row_idx)
            self.album_table.setRowHeight(row_idx, 56)
            if ev.id is not None:
                self._row_entry[row_idx] = ("event", ev.id)

            item_title = QTableWidgetItem(f"{ev.display_title} (2 Albums)")
            item_title.setIcon(svg_icon("goal", color="#1a73e8", size=15))
            item_title.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            font = item_title.font()
            font.setBold(True)
            item_title.setFont(font)
            slowmo_a = albums_by_id.get(ev.slowmo_album_id)
            goal_a = albums_by_id.get(ev.goal_album_id)
            tip_parts = []
            if slowmo_a:
                tip_parts.append(f"Album 1: {slowmo_a.title}")
            if goal_a:
                tip_parts.append(f"Album 2: {goal_a.title}")
            if tip_parts:
                item_title.setToolTip("\n".join(tip_parts))
            self.album_table.setItem(row_idx, 0, item_title)

            st = event_stats.get(ev.id or -1, {"total": 0, "slowmo": 0, "goal": 0, "marker": 0})
            if st["total"] > 0:
                vid_text = f"{st['slowmo']} Slowmo  |  {st['goal']} Goal  |  {st['marker']} Marker"
            else:
                vid_text = "0 videos"
            item_videos = QTableWidgetItem(vid_text)
            item_videos.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            self.album_table.setItem(row_idx, 1, item_videos)

            is_synced = (slowmo_a and not slowmo_a.is_local_only) and (goal_a and not goal_a.is_local_only)
            status_text = "Google Photos (2)" if is_synced else "Local Event"
            item_status = QTableWidgetItem(status_text)
            item_status.setIcon(svg_icon("cloud" if is_synced else "drive", color="#1a73e8" if is_synced else "#5f6368", size=14))
            item_status.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            self.album_table.setItem(row_idx, 2, item_status)

            s_url = (slowmo_a.shareable_url or slowmo_a.product_url) if slowmo_a else None
            g_url = (goal_a.shareable_url or goal_a.product_url) if goal_a else None
            has_s = bool(s_url and validate_google_photos_url(s_url))
            has_g = bool(g_url and validate_google_photos_url(g_url))

            actions_widget = self._build_row_actions_widget(
                on_open=lambda eid=ev.id: self._emit_open_event(eid),
                on_links=lambda sid=ev.slowmo_album_id, gid=ev.goal_album_id, hs=has_s, hg=has_g: self._show_event_links_menu(sid, gid, hs, hg),
                links_enabled=(has_s or has_g),
                on_delete=lambda eid=ev.id: self._emit_delete_event(eid),
                delete_tooltip="Remove event from RotateFlow list",
            )
            self.album_table.setCellWidget(row_idx, 3, actions_widget)
            row_idx += 1

        for album in standalone_albums:
            self.album_table.insertRow(row_idx)
            self.album_table.setRowHeight(row_idx, 56)
            if album.id is not None:
                self._row_entry[row_idx] = ("album", album.id)

            item_title = QTableWidgetItem(album.title)
            item_title.setIcon(svg_icon("album", color="#1a73e8", size=15))
            item_title.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            font = item_title.font()
            font.setBold(True)
            item_title.setFont(font)
            self.album_table.setItem(row_idx, 0, item_title)

            st = album_stats.get(album.id or -1, {"total": 0, "rotated": 0, "uploaded": 0})
            total = st["total"]
            if total > 0:
                vid_text = f"{total} video{'s' if total != 1 else ''} ({st['rotated']} rotated, {st['uploaded']} uploaded)"
            elif album.media_items_count > 0:
                vid_text = f"{album.media_items_count} items on Google Photos"
            else:
                vid_text = "0 videos"
            item_videos = QTableWidgetItem(vid_text)
            item_videos.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            self.album_table.setItem(row_idx, 1, item_videos)

            is_gp = not album.is_local_only
            status_text = "Google Photos" if is_gp else "Local Project"
            item_status = QTableWidgetItem(status_text)
            item_status.setIcon(svg_icon("cloud" if is_gp else "drive", color="#1a73e8" if is_gp else "#5f6368", size=14))
            item_status.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            self.album_table.setItem(row_idx, 2, item_status)

            url = album.shareable_url or album.product_url
            has_valid_url = bool(url and validate_google_photos_url(url))

            actions_widget = self._build_row_actions_widget(
                on_open=lambda aid=album.id: self._emit_open(aid),
                on_links=lambda aid=album.id: self._show_single_links_menu(aid),
                links_enabled=has_valid_url,
                on_delete=lambda aid=album.id: self._emit_delete(aid),
                delete_tooltip="Remove album from list",
            )
            self.album_table.setCellWidget(row_idx, 3, actions_widget)
            row_idx += 1

    def _build_row_actions_widget(
        self,
        on_open,
        on_links,
        links_enabled: bool,
        on_delete,
        delete_tooltip: str,
    ) -> QWidget:
        """Build a clean, uniform 3-button action cell with generous vertical/horizontal room."""
        container = QWidget(self.album_table)
        act_layout = QHBoxLayout(container)
        act_layout.setContentsMargins(8, 8, 8, 8)
        act_layout.setSpacing(8)
        act_layout.setAlignment(Qt.AlignCenter)

        btn_open = QPushButton("Open", container)
        btn_open.setIcon(svg_icon("arrow_right", color="#ffffff", size=13))
        btn_open.setObjectName("btnPrimary")
        btn_open.setMinimumWidth(82)
        btn_open.clicked.connect(lambda _chk=False: on_open())
        act_layout.addWidget(btn_open)

        btn_links = QPushButton("Links", container)
        btn_links.setIcon(svg_icon("link", color="#3c4043", size=13))
        btn_links.setEnabled(links_enabled)
        btn_links.setMinimumWidth(84)
        btn_links.clicked.connect(lambda _chk=False, btn=btn_links: self._invoke_links_menu(btn, on_links))
        act_layout.addWidget(btn_links)

        btn_del = QPushButton(container)
        btn_del.setIcon(svg_icon("trash", color="#d93025", size=14))
        btn_del.setObjectName("btnDanger")
        btn_del.setToolTip(delete_tooltip)
        btn_del.setMinimumWidth(44)
        btn_del.clicked.connect(lambda _chk=False: on_delete())
        act_layout.addWidget(btn_del)

        return container

    def _invoke_links_menu(self, anchor_btn: QPushButton, builder_cb) -> None:
        menu = builder_cb()
        if menu is not None:
            menu.exec(anchor_btn.mapToGlobal(anchor_btn.rect().bottomLeft()))

    def _show_event_links_menu(self, slowmo_aid: Optional[int], goal_aid: Optional[int], has_s: bool, has_g: bool) -> QMenu:
        menu = QMenu(self)
        act_cp_s = menu.addAction(svg_icon("copy", color="#3c4043", size=14), "Copy Slowmo Link")
        act_cp_s.setEnabled(has_s)
        act_cp_s.triggered.connect(lambda: self._emit_copy(slowmo_aid))

        act_op_s = menu.addAction(svg_icon("open_external", color="#3c4043", size=14), "Open Slowmo Album")
        act_op_s.setEnabled(has_s)
        act_op_s.triggered.connect(lambda: self._emit_open_link(slowmo_aid))

        menu.addSeparator()

        act_cp_g = menu.addAction(svg_icon("copy", color="#3c4043", size=14), "Copy Goal Link")
        act_cp_g.setEnabled(has_g)
        act_cp_g.triggered.connect(lambda: self._emit_copy(goal_aid))

        act_op_g = menu.addAction(svg_icon("open_external", color="#3c4043", size=14), "Open Goal Album")
        act_op_g.setEnabled(has_g)
        act_op_g.triggered.connect(lambda: self._emit_open_link(goal_aid))
        return menu

    def _show_single_links_menu(self, album_id: Optional[int]) -> QMenu:
        menu = QMenu(self)
        act_cp = menu.addAction(svg_icon("copy", color="#3c4043", size=14), "Copy Album Link")
        act_cp.triggered.connect(lambda: self._emit_copy(album_id))
        act_op = menu.addAction(svg_icon("open_external", color="#3c4043", size=14), "Open in Google Photos")
        act_op.triggered.connect(lambda: self._emit_open_link(album_id))
        return menu

    def clear_input(self) -> None:
        pass

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        entry = self._row_entry.get(row)
        if not entry:
            return
        kind, obj_id = entry
        if kind == "event":
            self.open_event_requested.emit(obj_id)
        else:
            self.open_album_requested.emit(obj_id)

    def _emit_open_event(self, event_id: Optional[int]) -> None:
        if event_id is not None:
            self.open_event_requested.emit(event_id)

    def _emit_delete_event(self, event_id: Optional[int]) -> None:
        if event_id is not None:
            self.delete_event_requested.emit(event_id)

    def _emit_open(self, album_id: Optional[int]) -> None:
        if album_id is not None:
            self.open_album_requested.emit(album_id)

    def _emit_copy(self, album_id: Optional[int]) -> None:
        if album_id is not None:
            self.copy_link_requested.emit(album_id)

    def _emit_open_link(self, album_id: Optional[int]) -> None:
        if album_id is not None:
            self.open_link_requested.emit(album_id)

    def _emit_delete(self, album_id: Optional[int]) -> None:
        if album_id is not None:
            self.delete_album_requested.emit(album_id)
