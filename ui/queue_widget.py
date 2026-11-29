"""Queue table widget displaying imported video jobs, staging, and metadata."""
import os
from typing import List, Dict, Optional
from PySide6.QtCore import Qt, Signal, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QTableWidget, QTableWidgetItem, QHeaderView, QWidget, QMenu
)
from storage.models import Job, JobStatus, UploadRecord, UploadStatus
from .icons import svg_icon


class QueueTableWidget(QTableWidget):
    """Table showing imported videos, formats, sizes, metadata, and staging statuses."""

    COLUMNS = ["Filename", "Size", "Resolution", "Duration", "Codec", "Rotation", "Status", "Category"]

    delete_jobs_requested = Signal(list)
    retry_jobs_requested = Signal(list)

    def __init__(self, parent: QWidget = None):
        super().__init__(0, len(self.COLUMNS), parent)
        self.setHorizontalHeaderLabels(self.COLUMNS)
        self.setAlternatingRowColors(False)
        self.setSelectionBehavior(QTableWidget.SelectRows)
        self.setSelectionMode(QTableWidget.ExtendedSelection)
        self.setShowGrid(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(36)

        # Header sizing
        header = self.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)          # Filename
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents) # Size
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents) # Resolution
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents) # Duration
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents) # Codec
        header.setSectionResizeMode(5, QHeaderView.ResizeToContents) # Rotation
        header.setSectionResizeMode(6, QHeaderView.ResizeToContents) # Status
        header.setSectionResizeMode(7, QHeaderView.ResizeToContents) # Category

    def get_selected_job_id(self):
        row = self.currentRow()
        if row < 0:
            return None
        item = self.item(row, 0)
        return item.data(Qt.UserRole) if item else None

    def get_selected_job_ids(self) -> List[int]:
        """Return unique job IDs for all currently selected rows in table order."""
        selected_rows = sorted({idx.row() for idx in self.selectionModel().selectedRows()})
        if not selected_rows:
            cur = self.currentRow()
            if cur >= 0:
                selected_rows = [cur]
        job_ids: List[int] = []
        for row in selected_rows:
            item = self.item(row, 0)
            if item is not None:
                jid = item.data(Qt.UserRole)
                if jid is not None:
                    job_ids.append(int(jid))
        return job_ids

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            selected_ids = self.get_selected_job_ids()
            if selected_ids:
                self.delete_jobs_requested.emit(selected_ids)
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        selected_ids = self.get_selected_job_ids()
        if not selected_ids:
            super().contextMenuEvent(event)
            return

        menu = QMenu(self)
        count = len(selected_ids)
        title_suffix = f"{count} Video Terpilih" if count > 1 else "Video Ini"

        # 1. Hapus dari Antrean
        del_act = menu.addAction(svg_icon("trash", color="#d93025", size=14), f"Hapus {title_suffix} dari Antrean")
        del_act.triggered.connect(lambda: self.delete_jobs_requested.emit(selected_ids))

        # 2. Retry / Upload Ulang
        retry_act = menu.addAction(svg_icon("refresh", color="#1a73e8", size=14), f"Retry / Upload Ulang {title_suffix}")
        retry_act.triggered.connect(lambda: self.retry_jobs_requested.emit(selected_ids))

        menu.addSeparator()

        # 3. Buka File di Finder (jika 1 item)
        if count == 1:
            row = self.currentRow()
            if row >= 0:
                item = self.item(row, 0)
                if item:
                    tip = item.toolTip() or ""
                    src_line = [ln for ln in tip.splitlines() if ln.startswith("Source: ")]
                    if src_line:
                        src_path = src_line[0].replace("Source: ", "").strip()
                        if os.path.exists(src_path):
                            open_act = menu.addAction(svg_icon("folder", color="#5f6368", size=14), "Tampilkan File Asli di Finder")
                            open_act.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(src_path))))

        menu.exec(event.globalPos())

    def set_jobs(
        self,
        jobs: List[Job],
        upload_records: Optional[Dict[int, UploadRecord]] = None,
    ) -> None:
        """Populate table with Job objects and optional UploadRecord status overrides."""
        upload_records = upload_records or {}
        self.setRowCount(0)
        for row_idx, job in enumerate(jobs):
            self.insertRow(row_idx)
            upload_rec = upload_records.get(job.id) if job.id is not None else None
            is_upload_failed = (
                job.status == JobStatus.COMPLETED
                and upload_rec is not None
                and upload_rec.status == UploadStatus.FAILED
            )
            is_upload_paused = (
                job.status == JobStatus.COMPLETED
                and upload_rec is not None
                and upload_rec.status == UploadStatus.PAUSED
            )

            # Col 0: Filename
            item_name = QTableWidgetItem(job.original_filename)
            tooltip = f"Source: {job.source_path}"
            if job.staged_path:
                tooltip += f"\nStaged: {job.staged_path}"
            if job.processed_path:
                tooltip += f"\nProcessed: {job.processed_path}"
            if job.rotation_applied is not None:
                tooltip += f"\nApplied Rotation: {job.rotation_applied}°"
            if is_upload_failed and upload_rec and upload_rec.error_message:
                tooltip += f"\nUpload Error: {upload_rec.error_message}"
            elif job.error_message:
                tooltip += f"\nInfo/Error: {job.error_message}"
            item_name.setToolTip(tooltip)
            item_name.setData(Qt.UserRole, job.id)
            item_name.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            self.setItem(row_idx, 0, item_name)

            # Col 1: Size
            item_size = QTableWidgetItem(job.formatted_size)
            item_size.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.setItem(row_idx, 1, item_size)

            # Col 2: Resolution
            res_text = job.resolution or "-"
            item_res = QTableWidgetItem(res_text)
            item_res.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            self.setItem(row_idx, 2, item_res)

            # Col 3: Duration
            item_dur = QTableWidgetItem(job.formatted_duration)
            item_dur.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            self.setItem(row_idx, 3, item_dur)

            # Col 4: Codec
            codec_parts = []
            if job.video_codec:
                codec_parts.append(job.video_codec.upper())
            if job.audio_codec:
                codec_parts.append(job.audio_codec.upper())
            codec_str = " / ".join(codec_parts) if codec_parts else (job.file_extension.upper().lstrip("."))
            item_codec = QTableWidgetItem(codec_str)
            item_codec.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            self.setItem(row_idx, 4, item_codec)

            # Col 5: Rotation
            item_rot = QTableWidgetItem(job.formatted_rotation)
            item_rot.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            if job.status == JobStatus.NEEDS_REVIEW:
                item_rot.setForeground(QColor("#1a73e8"))
            self.setItem(row_idx, 5, item_rot)

            # Col 6: Status (clean light theme: blue primary, neutral gray, red only on failure)
            if is_upload_failed:
                status_text = "UPLOAD_FAILED"
            elif is_upload_paused and upload_rec is not None:
                pct = int(round(upload_rec.progress_percentage))
                status_text = f"PAUSED ({pct}%)"
            else:
                status_text = job.status.value
            item_status = QTableWidgetItem(status_text)
            item_status.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            font = item_status.font()
            font.setBold(True)
            item_status.setFont(font)

            if is_upload_failed or job.status in (JobStatus.INVALID, JobStatus.FAILED):
                item_status.setForeground(QColor("#d93025"))
            elif is_upload_paused or job.status in (JobStatus.COMPLETED, JobStatus.UPLOADED, JobStatus.READY, JobStatus.ANALYZED):
                item_status.setForeground(QColor("#1a73e8"))
            else:
                item_status.setForeground(QColor("#5f6368"))

            if is_upload_failed and upload_rec and upload_rec.error_message:
                item_status.setToolTip(upload_rec.error_message)
            elif job.error_message:
                item_status.setToolTip(job.error_message)

            self.setItem(row_idx, 6, item_status)

            # Col 7: Category (Smart Sort, single blue accent + neutral gray)
            cat = job.clip_category
            if cat == "GOAL_MOMENT":
                cat_text = "GOAL MOMENT"
                cat_color = QColor("#1a73e8")
                cat_icon = svg_icon("goal", color="#1a73e8", size=14)
            elif cat == "SLOWMO":
                cat_text = "SLOWMO"
                cat_color = QColor("#3c4043")
                cat_icon = svg_icon("video", color="#3c4043", size=14)
            elif cat == "MARKER":
                cat_text = "MARKER (Skip)"
                cat_color = QColor("#5f6368")
                cat_icon = svg_icon("marker", color="#5f6368", size=14)
            else:
                cat_text = "-"
                cat_color = QColor("#5f6368")
                cat_icon = None

            item_cat = QTableWidgetItem(cat_text)
            if cat_icon is not None:
                item_cat.setIcon(cat_icon)
            item_cat.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
            cat_font = item_cat.font()
            cat_font.setBold(cat == "GOAL_MOMENT")
            item_cat.setFont(cat_font)
            item_cat.setForeground(cat_color)
            if job.edge_energy is not None:
                item_cat.setToolTip(f"Detected edge energy: {job.edge_energy:.2f}")
            self.setItem(row_idx, 7, item_cat)
