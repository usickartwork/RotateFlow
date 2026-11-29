"""Dialog for managing saved mini soccer arenas (Add, Browse photo, List, Delete, Sync to Website)."""
import base64
import os
from typing import Optional, List, Dict, Any
from PySide6.QtCore import Qt, Signal, QThread, QBuffer, QIODevice, QByteArray
from PySide6.QtGui import QPixmap, QImage
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QFileDialog,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QWidget,
    QFrame,
)
from storage.database import DatabaseManager
from storage.models import ArenaRecord
from core.minisoccer_docs import (
    MiniSoccerDocsClient,
    MiniSoccerDocsError,
    resolve_venue_image_url,
    file_to_image_data_url,
)
from .icons import svg_icon, svg_pixmap


def compress_local_image_data_url(file_path: str, max_size: int = 800) -> Optional[str]:
    """Compress a local image file to a lightweight data URL to avoid hitting serverless payload limits."""
    if not file_path or not os.path.isfile(file_path):
        return None
    try:
        img = QImage(file_path)
        if img.isNull():
            return file_to_image_data_url(file_path)
        if img.width() > max_size or img.height() > max_size:
            img = img.scaled(max_size, max_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.WriteOnly)
        img.save(buf, "JPEG", 82)
        buf.close()
        b64 = base64.b64encode(ba.data().data()).decode("utf-8")
        return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return file_to_image_data_url(file_path)


_ACTIVE_SYNC_WORKERS = set()


class VenuesSyncWorker(QThread):
    """Background worker synchronizing arenas between RotateFlow database and website."""

    sync_succeeded = Signal(dict)
    sync_failed = Signal(str)

    def __init__(
        self,
        client: MiniSoccerDocsClient,
        venues_payload: Optional[List[Dict[str, Any]]] = None,
        db: Optional[DatabaseManager] = None,
        mode: str = "replace",
        parent=None,
    ):
        super().__init__(None)
        self.client = client
        self.venues_payload = venues_payload
        self.db = db
        self.mode = mode
        _ACTIVE_SYNC_WORKERS.add(self)
        self.finished.connect(lambda: _ACTIVE_SYNC_WORKERS.discard(self))

    def run(self) -> None:
        try:
            # 1. Pull remote venues from website if db provided
            if self.db is not None and hasattr(self.client, "fetch_venues"):
                try:
                    remote_venues = self.client.fetch_venues()
                    for rv in remote_venues:
                        r_name = (rv.get("name") or "").strip()
                        r_img = rv.get("imageUrl") or None
                        r_city = rv.get("city") or None
                        if r_name:
                            existing = self.db.get_arena_by_name(r_name)
                            if not existing:
                                self.db.save_arena(name=r_name, image_url=r_img, city=r_city)
                            else:
                                new_img = r_img if (r_img and not existing.image_url) else existing.image_url
                                new_city = r_city if (r_city and not existing.city) else existing.city
                                if new_img != existing.image_url or new_city != existing.city:
                                    self.db.save_arena(name=r_name, image_url=new_img, city=new_city, arena_id=existing.id)
                except Exception:
                    pass

            # 2. Push local venues to website with mode (replace / upsert)
            payload = self.venues_payload
            if payload is None and self.db is not None:
                payload = prepare_venues_payload(self.db.get_all_arenas())

            res = {}
            if payload:
                res = self.client.sync_venues(venues=payload, mode=self.mode)
            elif self.client and hasattr(self.client, "fetch_venues"):
                res = {"ok": True, "count": len(self.db.get_all_arenas()) if self.db else 0}

            self.sync_succeeded.emit(res)
        except Exception as e:
            self.sync_failed.emit(str(e))


def prepare_venues_payload(arenas: List[ArenaRecord]) -> List[Dict[str, Any]]:
    """Build the venues list required by POST /api/rotateflow/venues."""
    payload: List[Dict[str, Any]] = []
    for arena in arenas:
        img_val = arena.image_url
        if img_val and not (img_val.startswith("http://") or img_val.startswith("https://") or img_val.startswith("data:")):
            if os.path.isfile(img_val):
                img_val = compress_local_image_data_url(img_val)
        else:
            img_val = resolve_venue_image_url(img_val)

        item = {
            "id": arena.slug,
            "name": arena.name,
            "city": arena.city or "",
            "imageUrl": img_val or "",
        }
        payload.append(item)
    return payload


class AddArenaDialog(QDialog):
    """Compact dialog to add or edit a saved Mini Soccer Arena preset."""

    def __init__(self, db: DatabaseManager, arena_to_edit: Optional[ArenaRecord] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.db = db
        self.arena = arena_to_edit
        self.setWindowTitle("Tambah Arena Mini Soccer" if not arena_to_edit else "Edit Arena Mini Soccer")
        self.setMinimumWidth(440)
        self.setModal(True)
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)

        title = QLabel("Tambah Arena Mini Soccer" if not self.arena else "Edit Arena", self)
        title.setObjectName("cardTitle")
        layout.addWidget(title)

        desc = QLabel("Simpan preset nama arena dan foto cover agar langsung terpilih saat membuat event atau mengirim ke website.", self)
        desc.setObjectName("cardSubtitle")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        # 1. Nama Arena
        lbl_name = QLabel("Nama Arena / Tempat *", self)
        lbl_name.setStyleSheet("font-weight: 600; font-size: 12px;")
        layout.addWidget(lbl_name)

        self.name_input = QLineEdit(self)
        self.name_input.setPlaceholderText("Contoh: Eternal Arena, Grand Mini Soccer, dsb.")
        if self.arena:
            self.name_input.setText(self.arena.name)
        layout.addWidget(self.name_input)

        # 2. Kota (Opsional)
        lbl_city = QLabel("Kota (Opsional)", self)
        lbl_city.setStyleSheet("font-weight: 600; font-size: 12px;")
        layout.addWidget(lbl_city)

        self.city_input = QLineEdit(self)
        self.city_input.setPlaceholderText("Contoh: Surabaya, Jakarta Selatan, dsb.")
        if self.arena and self.arena.city:
            self.city_input.setText(self.arena.city)
        layout.addWidget(self.city_input)

        # 3. Foto Arena (File lokal atau URL)
        lbl_photo = QLabel("Foto Arena (File Gambar atau URL)", self)
        lbl_photo.setStyleSheet("font-weight: 600; font-size: 12px;")
        layout.addWidget(lbl_photo)

        photo_row = QHBoxLayout()
        photo_row.setSpacing(8)

        self.photo_input = QLineEdit(self)
        self.photo_input.setPlaceholderText("Pilih file foto cover atau ketik URL (opsional)...")
        if self.arena and self.arena.image_url:
            self.photo_input.setText(self.arena.image_url)
        self.photo_input.textChanged.connect(self._update_preview)
        photo_row.addWidget(self.photo_input, 1)

        self.browse_btn = QPushButton("Pilih File...", self)
        self.browse_btn.clicked.connect(self._on_browse_file)
        photo_row.addWidget(self.browse_btn)

        layout.addLayout(photo_row)

        # Preview Container
        self.preview_box = QFrame(self)
        self.preview_box.setStyleSheet(
            "background: #f8f9fa; border: 1px solid #dadce0; border-radius: 8px; padding: 8px;"
        )
        prev_layout = QHBoxLayout(self.preview_box)
        prev_layout.setContentsMargins(8, 8, 8, 8)
        prev_layout.setSpacing(12)

        self.thumb_label = QLabel(self.preview_box)
        self.thumb_label.setFixedSize(64, 48)
        self.thumb_label.setAlignment(Qt.AlignCenter)
        self.thumb_label.setStyleSheet("background: #e8eaed; border-radius: 4px; color: #5f6368; font-size: 10px;")
        self.thumb_label.setText("No Photo")
        prev_layout.addWidget(self.thumb_label)

        self.preview_text = QLabel("Belum ada foto arena yang dipilih", self.preview_box)
        self.preview_text.setStyleSheet("font-size: 11px; color: #5f6368;")
        self.preview_text.setWordWrap(True)
        prev_layout.addWidget(self.preview_text, 1)

        layout.addWidget(self.preview_box)
        self._update_preview()

        # Action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        cancel_btn = QPushButton("Batal", self)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        save_btn = QPushButton("Simpan Arena", self)
        save_btn.setObjectName("btnPrimary")
        save_btn.setIcon(svg_icon("check", color="#ffffff", size=14))
        save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(save_btn)

        layout.addLayout(btn_row)

    def _on_browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Pilih Foto Arena",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.heic);;All Files (*)",
        )
        if path:
            self.photo_input.setText(path)

    def _update_preview(self) -> None:
        target = self.photo_input.text().strip()
        if not target:
            self.thumb_label.setPixmap(QPixmap())
            self.thumb_label.setText("No Photo")
            self.preview_text.setText("Belum ada foto arena yang dipilih (opsional).")
            return

        if os.path.exists(target):
            pix = QPixmap(target)
            if not pix.isNull():
                self.thumb_label.setPixmap(
                    pix.scaled(64, 48, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                )
                self.thumb_label.setText("")
                self.preview_text.setText(f"File lokal: {os.path.basename(target)}")
                return

        if target.startswith("http://") or target.startswith("https://"):
            self.thumb_label.setPixmap(QPixmap())
            self.thumb_label.setText("URL")
            self.preview_text.setText(f"Link Online: {target}")
            return

        self.thumb_label.setPixmap(QPixmap())
        self.thumb_label.setText("File")
        self.preview_text.setText(target)

    def _on_save(self) -> None:
        name = self.name_input.text().strip()
        if not name:
            QMessageBox.warning(self, "Nama Arena Wajib", "Harap masukkan nama arena / tempat terlebih dahulu.")
            return

        city = self.city_input.text().strip() or None
        image_url = self.photo_input.text().strip() or None
        arena_id = self.arena.id if self.arena else None

        try:
            self.saved_record = self.db.save_arena(name=name, image_url=image_url, city=city, arena_id=arena_id)
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, "Gagal Menyimpan Arena", f"Terjadi kesalahan saat menyimpan: {e}")


class ManageArenasDialog(QDialog):
    """Dialog to list, add, edit, delete, and sync saved Mini Soccer Arenas to website."""

    arena_selected = Signal(ArenaRecord)

    def __init__(self, db: DatabaseManager, website_client: Optional[MiniSoccerDocsClient] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.db = db
        self.website_client = website_client or MiniSoccerDocsClient()
        self.selected_arena: Optional[ArenaRecord] = None
        self._sync_worker: Optional[VenuesSyncWorker] = None
        self.setWindowTitle("Kelola Arena Mini Soccer")
        self.setMinimumSize(620, 440)
        self.setModal(True)
        self._init_ui()
        self.reload_arenas()
        if self.db and len(self.db.get_all_arenas()) == 0:
            self._trigger_background_sync(show_success_popup=False)

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)

        header_row = QHBoxLayout()
        header_row.setSpacing(10)

        title = QLabel("Daftar Arena Mini Soccer", self)
        title.setObjectName("cardTitle")
        header_row.addWidget(title)

        header_row.addStretch()

        self.sync_btn = QPushButton("Sync ke Website", self)
        self.sync_btn.setIcon(svg_icon("cloud", color="#3c4043", size=14))
        self.sync_btn.setToolTip("Kirim seluruh daftar arena tersimpan ke Mini Soccer Docs (/api/rotateflow/venues)")
        self.sync_btn.clicked.connect(self._on_sync_to_website)
        header_row.addWidget(self.sync_btn)

        add_btn = QPushButton("Tambah Arena Baru", self)
        add_btn.setObjectName("btnPrimary")
        add_btn.setIcon(svg_icon("plus", color="#ffffff", size=14))
        add_btn.clicked.connect(self._on_add_arena)
        header_row.addWidget(add_btn)

        layout.addLayout(header_row)

        desc = QLabel("Pilih arena dari daftar di bawah untuk langsung digunakan, atau tambahkan arena baru. Sinkronisasi ke website berjalan otomatis saat ada perubahan.", self)
        desc.setObjectName("cardSubtitle")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        # Table
        self.table = QTableWidget(0, 4, self)
        self.table.setObjectName("albumListTable")
        self.table.setHorizontalHeaderLabels(["Nama Arena", "Kota", "Foto / URL Cover", "Aksi"])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(48)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Fixed)
        self.table.setColumnWidth(3, 160)

        self.table.cellDoubleClicked.connect(self._on_double_clicked)
        layout.addWidget(self.table, 1)

        # Status row
        self.sync_status_label = QLabel("", self)
        self.sync_status_label.setStyleSheet("font-size: 11px; color: #5f6368;")
        layout.addWidget(self.sync_status_label)

        # Bottom buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.empty_label = QLabel("Belum ada arena yang disimpan.", self)
        self.empty_label.setStyleSheet("color: #5f6368; font-size: 11px;")
        btn_row.addWidget(self.empty_label)

        btn_row.addStretch()

        close_btn = QPushButton("Tutup", self)
        close_btn.clicked.connect(self.reject)
        btn_row.addWidget(close_btn)

        self.use_btn = QPushButton("Gunakan Arena Terpilih", self)
        self.use_btn.setObjectName("btnPrimary")
        self.use_btn.setIcon(svg_icon("check", color="#ffffff", size=14))
        self.use_btn.clicked.connect(self._on_use_selected)
        btn_row.addWidget(self.use_btn)

        layout.addLayout(btn_row)

    def reload_arenas(self) -> None:
        arenas = self.db.get_all_arenas()
        self.table.setRowCount(0)
        self.empty_label.setVisible(len(arenas) == 0)
        self.use_btn.setEnabled(len(arenas) > 0)

        for row_idx, arena in enumerate(arenas):
            self.table.insertRow(row_idx)

            # Col 0: Nama Arena
            name_item = QTableWidgetItem(arena.name)
            name_item.setData(Qt.UserRole, arena)
            self.table.setItem(row_idx, 0, name_item)

            # Col 1: Kota
            city_item = QTableWidgetItem(arena.city or "-")
            self.table.setItem(row_idx, 1, city_item)

            # Col 2: Foto / URL
            img_text = arena.image_url or "-"
            if img_text != "-" and os.path.exists(img_text):
                img_text = os.path.basename(img_text)
            img_item = QTableWidgetItem(img_text)
            img_item.setToolTip(arena.image_url or "")
            self.table.setItem(row_idx, 2, img_item)

            # Col 3: Actions widget
            action_widget = QWidget(self.table)
            act_layout = QHBoxLayout(action_widget)
            act_layout.setContentsMargins(4, 4, 4, 4)
            act_layout.setSpacing(6)

            edit_btn = QPushButton("Edit", action_widget)
            edit_btn.setFixedHeight(28)
            edit_btn.clicked.connect(lambda _, a=arena: self._on_edit_arena(a))
            act_layout.addWidget(edit_btn)

            del_btn = QPushButton("Hapus", action_widget)
            del_btn.setFixedHeight(28)
            del_btn.setIcon(svg_icon("trash", color="#d93025", size=12))
            del_btn.clicked.connect(lambda _, a=arena: self._on_delete_arena(a))
            act_layout.addWidget(del_btn)

            self.table.setCellWidget(row_idx, 3, action_widget)

    def _trigger_background_sync(self, show_success_popup: bool = False) -> None:
        """Trigger non-blocking bidirectional sync of all venues with Mini Soccer Docs website."""
        if self._sync_worker and self._sync_worker.isRunning():
            if show_success_popup:
                self._sync_worker.wait(5000)
            else:
                return

        self.sync_btn.setEnabled(False)
        self.sync_btn.setText("Menyinkronkan...")
        self.sync_status_label.setText("Menyinkronkan daftar arena dengan website...")
        self.sync_status_label.setStyleSheet("font-size: 11px; color: #1a73e8;")

        self._sync_worker = VenuesSyncWorker(
            client=self.website_client,
            db=self.db,
            mode="replace",
        )

        def _on_success(res):
            self.reload_arenas()
            self.sync_btn.setEnabled(True)
            self.sync_btn.setText("Sync ke Website")
            count = len(self.db.get_all_arenas()) if self.db else 0
            self.sync_status_label.setText(f"Sinkronisasi berhasil ({count} arena tersedia).")
            self.sync_status_label.setStyleSheet("font-size: 11px; color: #1e8e3e;")
            if show_success_popup:
                QMessageBox.information(
                    self,
                    "Sinkronisasi Berhasil",
                    f"Sebanyak {count} arena berhasil disinkronkan dengan website Mini Soccer Docs."
                )

        def _on_failure(err):
            self.reload_arenas()
            self.sync_btn.setEnabled(True)
            self.sync_btn.setText("Sync ke Website")
            self.sync_status_label.setText(f"Gagal sinkronisasi website: {err}")
            self.sync_status_label.setStyleSheet("font-size: 11px; color: #d93025;")
            if show_success_popup:
                QMessageBox.warning(
                    self,
                    "Gagal Sinkronisasi Website",
                    f"Terjadi kesalahan saat menyinkronkan ke website:\n\n{err}"
                )

        self._sync_worker.sync_succeeded.connect(_on_success)
        self._sync_worker.sync_failed.connect(_on_failure)
        self._sync_worker.start()

    def _on_sync_to_website(self) -> None:
        self._trigger_background_sync(show_success_popup=True)

    def _on_add_arena(self) -> None:
        dlg = AddArenaDialog(db=self.db, parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.reload_arenas()
            self._trigger_background_sync(show_success_popup=False)
            if hasattr(dlg, "saved_record") and dlg.saved_record:
                self.selected_arena = dlg.saved_record
                self.arena_selected.emit(dlg.saved_record)

    def _on_edit_arena(self, arena: ArenaRecord) -> None:
        dlg = AddArenaDialog(db=self.db, arena_to_edit=arena, parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.reload_arenas()
            self._trigger_background_sync(show_success_popup=False)

    def _on_delete_arena(self, arena: ArenaRecord) -> None:
        confirm = QMessageBox.question(
            self,
            "Konfirmasi Hapus Arena",
            f"Apakah Anda yakin ingin menghapus arena '{arena.name}' dari daftar?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if confirm == QMessageBox.Yes and arena.id is not None:
            self.db.delete_arena(arena.id)
            self.reload_arenas()
            self._trigger_background_sync(show_success_popup=False)

    def done(self, result: int) -> None:
        if self._sync_worker and self._sync_worker.isRunning():
            self._sync_worker.wait(3000)
        super().done(result)

    def _on_double_clicked(self, row: int, _col: int) -> None:
        item = self.table.item(row, 0)
        if item:
            arena = item.data(Qt.UserRole)
            if arena:
                self.selected_arena = arena
                self.arena_selected.emit(arena)
                self.accept()

    def _on_use_selected(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            item = self.table.item(row, 0)
            if item:
                arena = item.data(Qt.UserRole)
                if arena:
                    self.selected_arena = arena
                    self.arena_selected.emit(arena)
                    self.accept()
                    return
        QMessageBox.information(self, "Pilih Arena", "Silakan klik salah satu arena pada tabel terlebih dahulu.")
