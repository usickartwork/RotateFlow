"""Drag-and-drop landing area widget for RotateFlow."""
import os
from typing import List
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QPushButton, QFileDialog, QHBoxLayout
)
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent


from .icons import svg_pixmap, svg_icon


class DropZoneWidget(QWidget):
    """Interactive drag and drop zone accepting multiple video files from Finder or SD cards."""

    files_dropped = Signal(list)  # Emits List[str] of file paths

    def __init__(self, parent: QWidget = None):
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setProperty("dragOver", False)
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(6)

        # Crisp vector upload icon
        self.icon_label = QLabel(self)
        self.icon_label.setAlignment(Qt.AlignCenter)
        self.icon_label.setPixmap(svg_pixmap("upload", color="#1a73e8", size=28))
        layout.addWidget(self.icon_label)

        # Title
        self.title_label = QLabel("Drag & Drop Videos Here", self)
        self.title_label.setObjectName("dropZoneTitle")
        self.title_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.title_label)

        # Subtitle
        self.subtitle_label = QLabel(
            "Supports MP4 and MOV files from Finder or SD Cards — Original files are never modified",
            self
        )
        self.subtitle_label.setObjectName("dropZoneSubtitle")
        self.subtitle_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.subtitle_label)

        # Optional Choose Files button
        btn_layout = QHBoxLayout()
        btn_layout.setAlignment(Qt.AlignCenter)
        self.browse_btn = QPushButton("Browse Files...", self)
        self.browse_btn.setIcon(svg_icon("album", color="#3c4043", size=14))
        self.browse_btn.clicked.connect(self._on_browse_clicked)
        btn_layout.addWidget(self.browse_btn)
        layout.addLayout(btn_layout)

    def _on_browse_clicked(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Videos to Import",
            "",
            "Video Files (*.mp4 *.MP4 *.mov *.MOV);;All Files (*)"
        )
        if files:
            self.files_dropped.emit(files)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            self.setProperty("dragOver", True)
            self.style().unpolish(self)
            self.style().polish(self)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self.setProperty("dragOver", False)
        self.style().unpolish(self)
        self.style().polish(self)
        event.accept()

    def dropEvent(self, event: QDropEvent) -> None:
        self.setProperty("dragOver", False)
        self.style().unpolish(self)
        self.style().polish(self)

        paths: List[str] = []
        for url in event.mimeData().urls():
            local_path = url.toLocalFile()
            if not local_path:
                continue
            if os.path.isdir(local_path):
                for root, dirs, files in os.walk(local_path):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    for fname in sorted(files):
                        if fname.startswith("."):
                            continue
                        if os.path.splitext(fname)[1].lower() in (".mp4", ".mov"):
                            paths.append(os.path.join(root, fname))
            else:
                paths.append(local_path)

        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            event.ignore()
