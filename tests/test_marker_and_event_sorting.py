"""Tests for black/lens-cover marker detection, Goal Moment sorting, and Dual-Album Event workflow."""
import os
import subprocess
import tempfile
from unittest.mock import MagicMock, patch
import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication, QMessageBox
from storage.database import DatabaseManager
from storage.models import Job, JobStatus, AlbumRecord, EventProject
from core.settings import SettingsManager
from core.marker_detector import MarkerDetector, MarkerScanResult, natural_sort_key
from core.upload_worker import UploadWorker
from ui.main_window import MainWindow
from ui.upload_dialog import UploadSelectionDialog


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def _make_clip(path: str, vf_src: str, duration: float) -> None:
    subprocess.run([
        "ffmpeg", "-y", "-hide_banner", "-v", "error",
        "-f", "lavfi", "-i", f"{vf_src}:duration={duration}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        path,
    ], check=True)


def test_natural_sort_key_orders_camera_clips():
    names = ["C0010.MP4", "C0002.MP4", "C0100.MP4", "C0001.MP4", "C0019.MP4"]
    ordered = sorted(names, key=natural_sort_key)
    assert ordered == ["C0001.MP4", "C0002.MP4", "C0010.MP4", "C0019.MP4", "C0100.MP4"]


def test_marker_detector_distinguishes_black_hand_blur_and_normal_action():
    with tempfile.TemporaryDirectory() as td:
        pure_black = os.path.join(td, "black.mp4")
        hand_blur = os.path.join(td, "hand_blur.mp4")
        action = os.path.join(td, "action.mp4")

        _make_clip(pure_black, "color=c=black:s=320x180:r=24", 1.5)
        _make_clip(hand_blur, "color=c=#583a34:s=320x180:r=24", 2.0)
        _make_clip(action, "testsrc=size=320x180:rate=24", 2.0)

        res_black = MarkerDetector.scan_clip(pure_black)
        res_blur = MarkerDetector.scan_clip(hand_blur)
        res_action = MarkerDetector.scan_clip(action)

        assert res_black.is_marker is True
        assert res_black.edge_energy is not None and res_black.edge_energy < 2.5

        assert res_blur.is_marker is True
        assert res_blur.edge_energy is not None and res_blur.edge_energy < 2.5

        assert res_action.is_marker is False
        assert res_action.edge_energy is not None and res_action.edge_energy >= 2.5


def test_classify_sequence_detects_goal_before_two_markers():
    # Deliberately out of order to verify natural filename sorting
    specs = [
        ("C0004.MP4", True),   # Marker 2 for Goal 1
        ("C0002.MP4", False),  # Goal 1 (followed by C0003 & C0004)
        ("C0001.MP4", False),  # Normal Slowmo
        ("C0005.MP4", False),  # Normal Slowmo
        ("C0003.MP4", True),   # Marker 1 for Goal 1
        ("C0008.MP4", True),   # Marker 2 for Goal 2
        ("C0006.MP4", False),  # Goal 2 (followed by C0007 & C0008)
        ("C0007.MP4", True),   # Marker 1 for Goal 2
        ("C0009.MP4", False),  # Normal Slowmo
    ]
    pairs = []
    for idx, (fname, is_m) in enumerate(specs, 1):
        j = Job(id=idx, original_filename=fname, source_path=f"/tmp/{fname}", file_size=1000, file_extension=".mp4")
        s = MarkerScanResult(filepath=j.source_path, filename=fname, duration_seconds=2.0, edge_energy=0.9 if is_m else 10.0, is_marker=is_m)
        pairs.append((j, s))

    classified = MarkerDetector.classify_sequence(pairs, slowmo_album_id=10, goal_album_id=20)
    by_name = {j.original_filename: classified[j.id] for j, _ in pairs}

    assert by_name["C0001.MP4"][:2] == ("SLOWMO", 10)
    assert by_name["C0002.MP4"][:2] == ("GOAL_MOMENT", 20)
    assert by_name["C0003.MP4"][:2] == ("MARKER", None)
    assert by_name["C0004.MP4"][:2] == ("MARKER", None)
    assert by_name["C0005.MP4"][:2] == ("SLOWMO", 10)
    assert by_name["C0006.MP4"][:2] == ("GOAL_MOMENT", 20)
    assert by_name["C0007.MP4"][:2] == ("MARKER", None)
    assert by_name["C0008.MP4"][:2] == ("MARKER", None)
    assert by_name["C0009.MP4"][:2] == ("SLOWMO", 10)


def test_real_sd_card_marker_pair_detection():
    c18 = "/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0018.MP4"
    c19 = "/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0019.MP4"
    c20 = "/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0020.MP4"
    if not (os.path.isfile(c18) and os.path.isfile(c19) and os.path.isfile(c20)):
        pytest.skip("Real SD card samples not mounted at /Volumes/Untitled")

    r18 = MarkerDetector.scan_clip(c18)
    r19 = MarkerDetector.scan_clip(c19)
    r20 = MarkerDetector.scan_clip(c20)

    assert r18.is_marker is False
    assert r19.is_marker is True
    assert r20.is_marker is True


def test_event_project_end_to_end_sorting_rotation_and_split_upload(qapp):
    with tempfile.TemporaryDirectory() as td:
        db = DatabaseManager(os.path.join(td, "ev.db"))
        cfg = SettingsManager(os.path.join(td, "ev_settings.json"))
        ws_dir = os.path.join(td, "ws")
        os.makedirs(ws_dir, exist_ok=True)
        cfg.settings.workspace_directory = ws_dir
        cfg.save_settings()

        # Prepare 4 clips: C0001 (Slowmo), C0002 (Goal), C0003 (Marker 1), C0004 (Marker 2)
        src_dir = os.path.join(td, "sd_clips")
        os.makedirs(src_dir, exist_ok=True)
        c1 = os.path.join(src_dir, "C0001.MP4")
        c2 = os.path.join(src_dir, "C0002.MP4")
        c3 = os.path.join(src_dir, "C0003.MP4")
        c4 = os.path.join(src_dir, "C0004.MP4")
        _make_clip(c1, "testsrc=size=320x180:rate=24", 1.5)
        _make_clip(c2, "testsrc=size=320x180:rate=24", 1.5)
        _make_clip(c3, "color=c=black:s=320x180:r=24", 1.0)
        _make_clip(c4, "color=c=#4a302b:s=320x180:r=24", 1.0)

        mock_auth = MagicMock()
        mock_auth.is_connected.return_value = True
        mock_client = MagicMock()
        mock_client.create_album.side_effect = [
            {
                "id": "GP_SLOWMO_ID",
                "title": "Video Slowmo Lapangan Mini Soccer Eternal - Persebaya",
                "productUrl": "https://photos.google.com/lr/album/GP_SLOWMO_ID",
                "isWriteable": True,
            },
            {
                "id": "GP_GOAL_ID",
                "title": "Goal Moment Lapangan Mini Soccer Eternal - Persebaya",
                "productUrl": "https://photos.google.com/lr/album/GP_GOAL_ID",
                "isWriteable": True,
            },
        ]

        window = MainWindow(db, cfg, upload_client=mock_client)
        window.auth_manager = mock_auth
        window._refresh_album_hub()

        # 1. Create dual-album Event from AlbumHub
        window.album_hub.submit_event("Lapangan Mini Soccer Eternal", "Persebaya")

        assert window.stack.currentIndex() == 1
        assert window.active_project_id is not None
        assert not window.event_links_btn.isHidden()
        proj = db.get_event_project_by_id(window.active_project_id)
        assert proj is not None
        slowmo_alb = db.get_album_by_id(proj.slowmo_album_id)
        goal_alb = db.get_album_by_id(proj.goal_album_id)
        assert slowmo_alb.title == "Video Slowmo Lapangan Mini Soccer Eternal - Persebaya"
        assert goal_alb.title == "Goal Moment Lapangan Mini Soccer Eternal - Persebaya"

        # 2. Drop all 4 files (out of order) -> auto-scans & classifies
        window._on_files_dropped([c4, c2, c1, c3])
        if window.scanner_worker:
            window.scanner_worker.wait(15000)
        qapp.processEvents()

        jobs = {j.original_filename: j for j in db.get_jobs_by_project(proj.id)}
        assert jobs["C0001.MP4"].clip_category == "SLOWMO"
        assert jobs["C0001.MP4"].album_id == slowmo_alb.id
        assert jobs["C0002.MP4"].clip_category == "GOAL_MOMENT"
        assert jobs["C0002.MP4"].album_id == goal_alb.id
        assert jobs["C0003.MP4"].clip_category == "MARKER"
        assert jobs["C0004.MP4"].clip_category == "MARKER"

        # 3. Rotate -> only C0001 and C0002 are rotated; C0003 and C0004 markers are skipped
        window._on_rotate_clicked()
        if window.worker:
            window.worker.wait(15000)
        qapp.processEvents()

        jobs_after = {j.original_filename: j for j in db.get_jobs_by_project(proj.id)}
        assert jobs_after["C0001.MP4"].status == JobStatus.COMPLETED
        assert jobs_after["C0002.MP4"].status == JobStatus.COMPLETED
        assert jobs_after["C0003.MP4"].status == JobStatus.READY
        assert jobs_after["C0003.MP4"].processed_path is None
        assert jobs_after["C0004.MP4"].status == JobStatus.READY

        # 4. Split Upload Dialog routes Slowmo -> GP_SLOWMO_ID and Goal -> GP_GOAL_ID
        mock_client.start_resumable_session.return_value = ("https://upload.example/sess", None)
        mock_client.upload_chunks.return_value = "TOK_123"
        mock_client.batch_create_media_items.return_value = [{"success": True, "media_item_id": "M1", "product_url": "https://photos.google.com/m1"}]

        dlg = UploadSelectionDialog(
            db=db,
            auth_manager=mock_auth,
            workspace_root=ws_dir,
            upload_client=mock_client,
            event_project=proj,
        )
        assert dlg.album_combo.currentData() == "__EVENT_SPLIT__"
        assert dlg.table.rowCount() == 2  # Markers excluded automatically

        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            with patch.object(QMessageBox, "information"):
                with patch("ui.upload_dialog.UploadCompleteLinksDialog.exec", return_value=True) as mock_links_exec:
                    dlg._on_upload_clicked()
                    if dlg.worker:
                        dlg.worker.wait(10000)
                    qapp.processEvents()
                    mock_links_exec.assert_called_once()

        batch_calls = mock_client.batch_create_media_items.call_args_list
        assert len(batch_calls) == 2
        album_ids_sent = {c.kwargs["items"][0]["fileName"]: c.kwargs["album_id"] for c in batch_calls}
        assert album_ids_sent["C0001.MP4"] == "GP_SLOWMO_ID"
        assert album_ids_sent["C0002.MP4"] == "GP_GOAL_ID"

        dlg.close()
        window.close()


def test_upload_complete_links_dialog_copies_both_urls(qapp):
    from PySide6.QtGui import QGuiApplication
    from ui.upload_dialog import UploadCompleteLinksDialog

    entries = [
        ("Video Slowmo ETERNAL - AMEGA", None, "https://photos.google.com/lr/album/SLOWMO123"),
        ("Goal Moment ETERNAL - AMEGA", None, "https://photos.google.com/lr/album/GOAL456"),
    ]
    dlg = UploadCompleteLinksDialog(success_count=16, fail_count=0, album_entries=entries)
    assert hasattr(dlg, "btn_copy_all")
    dlg.btn_copy_all.click()

    clip_text = QGuiApplication.clipboard().text()
    assert "Video Slowmo ETERNAL - AMEGA: https://photos.google.com/lr/album/SLOWMO123" in clip_text
    assert "Goal Moment ETERNAL - AMEGA: https://photos.google.com/lr/album/GOAL456" in clip_text
    dlg.close()


def test_sd_card_detector_and_one_click_autopilot_plus_clean_output(qapp):
    from core.sd_card_detector import SDCardDetector
    from core.rotation_engine import RotationEngine

    with tempfile.TemporaryDirectory() as td:
        # Mock mounted SD card volume structure: /Volumes/SONY_SD/PRIVATE/M4ROOT/CLIP
        volumes_root = os.path.join(td, "Volumes")
        clip_dir = os.path.join(volumes_root, "SONY_SD", "PRIVATE", "M4ROOT", "CLIP")
        os.makedirs(clip_dir, exist_ok=True)

        c1 = os.path.join(clip_dir, "C0001.MP4")
        c2 = os.path.join(clip_dir, "C0002.MP4")
        c3 = os.path.join(clip_dir, "C0003.MP4")
        c4 = os.path.join(clip_dir, "C0004.MP4")
        _make_clip(c1, "testsrc=size=320x180:rate=24", 1.2)
        _make_clip(c2, "testsrc=size=320x180:rate=24", 1.2)
        _make_clip(c3, "color=c=black:s=320x180:r=24", 1.0)
        _make_clip(c4, "color=c=black:s=320x180:r=24", 1.0)

        cards = SDCardDetector.scan_mounted_sd_cards(volumes_root)
        assert len(cards) == 1
        assert cards[0].volume_name == "SONY_SD"
        assert len(cards[0].video_files) == 4

        db = DatabaseManager(os.path.join(td, "auto.db"))
        cfg = SettingsManager(os.path.join(td, "auto_settings.json"))
        ws_dir = os.path.join(td, "ws")
        os.makedirs(ws_dir, exist_ok=True)
        cfg.settings.workspace_directory = ws_dir
        cfg.save_settings()

        mock_auth = MagicMock()
        mock_auth.is_connected.return_value = True
        mock_client = MagicMock()
        mock_client.create_album.side_effect = [
            {
                "id": "AUTO_SLOWMO_ID",
                "title": "Video Slowmo ETERNAL - PERSEBAYA",
                "productUrl": "https://photos.google.com/lr/album/AUTO_SLOWMO_ID",
                "isWriteable": True,
            },
            {
                "id": "AUTO_GOAL_ID",
                "title": "Goal Moment ETERNAL - PERSEBAYA",
                "productUrl": "https://photos.google.com/lr/album/AUTO_GOAL_ID",
                "isWriteable": True,
            },
        ]
        mock_client.start_resumable_session.return_value = ("https://upload.example/sess", None)
        mock_client.upload_chunks.return_value = "TOK_AUTO"
        mock_client.batch_create_media_items.return_value = [
            {"success": True, "media_item_id": "M_AUTO", "product_url": "https://photos.google.com/ma"}
        ]

        window = MainWindow(db, cfg, upload_client=mock_client, sd_volumes_root=volumes_root)
        window.auth_manager = mock_auth
        window._refresh_album_hub()

        # 1. Create dual-album Event
        window.album_hub.submit_event("ETERNAL", "PERSEBAYA")

        assert not window.sd_card_banner.isHidden()
        assert "SONY_SD" in window.sd_banner_text.text()

        # 2. One-Click Autopilot: Import -> Sort -> Direct Rotate -> Split Upload (zero confirmation popups!)
        with patch("ui.main_window.UploadCompleteLinksDialog.exec", return_value=True) as mock_links_exec:
            window._on_autopilot_clicked()
            if window.scanner_worker:
                window.scanner_worker.wait(15000)
            qapp.processEvents()
            if window.worker:
                window.worker.wait(15000)
            qapp.processEvents()
            if window.upload_worker:
                window.upload_worker.wait(15000)
            qapp.processEvents()
            mock_links_exec.assert_called_once()

        jobs_map = {j.original_filename: j for j in db.get_all_jobs()}
        assert jobs_map["C0001.MP4"].status == JobStatus.UPLOADED
        assert jobs_map["C0002.MP4"].status == JobStatus.UPLOADED
        assert jobs_map["C0003.MP4"].clip_category == "MARKER"
        assert jobs_map["C0003.MP4"].processed_path is None
        assert jobs_map["C0004.MP4"].clip_category == "MARKER"

        # Verify status bar/label cleared and Rotate & Upload button is disabled once all uploaded
        assert window.statusBar().currentMessage() == ""
        assert window.scan_status_label.text() == ""
        assert not window.scan_status_label.isVisible()
        assert not window.rotate_upload_btn.isEnabled()

        proc_1 = jobs_map["C0001.MP4"].processed_path
        proc_2 = jobs_map["C0002.MP4"].processed_path
        assert os.path.isfile(proc_1) and os.path.isfile(proc_2)

        # 3. Clean Local Output deletes ONLY uploaded files in processed/, never source files, and shows popup
        with patch.object(QMessageBox, "information") as mock_info:
            window._on_clean_local_output_clicked()
            mock_info.assert_called_once()
            assert "Local Output Cleaned" in mock_info.call_args[0][1]

        assert not os.path.exists(proc_1)
        assert not os.path.exists(proc_2)
        assert os.path.isfile(c1) and os.path.isfile(c2) and os.path.isfile(c3) and os.path.isfile(c4)

        window.close()


def test_selective_retry_only_selected_failed_jobs(qapp):
    from storage.models import UploadRecord, UploadStatus
    from core.rotation_engine import RotationEngine

    with tempfile.TemporaryDirectory() as td:
        db = DatabaseManager(os.path.join(td, "retry.db"))
        cfg = SettingsManager(os.path.join(td, "retry_settings.json"))
        ws_dir = os.path.join(td, "ws")
        proc_dir = RotationEngine.get_processed_directory(ws_dir)
        os.makedirs(proc_dir, exist_ok=True)
        cfg.settings.workspace_directory = ws_dir
        cfg.save_settings()

        # Two processed videos whose initial uploads failed
        p1 = os.path.join(proc_dir, "clip_a_rot90.mp4")
        p2 = os.path.join(proc_dir, "clip_b_rot90.mp4")
        with open(p1, "wb") as f:
            f.write(b"VIDEO_A_BYTES")
        with open(p2, "wb") as f:
            f.write(b"VIDEO_B_BYTES")

        alb = db.create_or_update_album(
            AlbumRecord(
                google_album_id="GP_RETRY_ALBUM",
                title="Retry Test Album",
                product_url="https://photos.google.com/lr/album/GP_RETRY_ALBUM",
            )
        )

        j1 = db.insert_job(Job(
            original_filename="clip_a.mp4",
            source_path=os.path.join(td, "clip_a.mp4"),
            processed_path=p1,
            file_size=13,
            file_extension=".mp4",
            status=JobStatus.COMPLETED,
            album_id=alb.id,
        ))
        j2 = db.insert_job(Job(
            original_filename="clip_b.mp4",
            source_path=os.path.join(td, "clip_b.mp4"),
            processed_path=p2,
            file_size=13,
            file_extension=".mp4",
            status=JobStatus.COMPLETED,
            album_id=alb.id,
        ))
        db.create_upload_record(UploadRecord(
            job_id=j1.id,
            output_path=p1,
            original_filename="clip_a_rot90.mp4",
            file_size=13,
            file_hash="h1",
            status=UploadStatus.FAILED,
            error_message="Network timeout",
        ))
        db.create_upload_record(UploadRecord(
            job_id=j2.id,
            output_path=p2,
            original_filename="clip_b_rot90.mp4",
            file_size=13,
            file_hash="h2",
            status=UploadStatus.FAILED,
            error_message="Rate limit",
        ))

        mock_auth = MagicMock()
        mock_auth.is_connected.return_value = True
        mock_client = MagicMock()
        mock_client.start_resumable_session.return_value = ("https://upload.example/retry", None)
        mock_client.upload_chunks.return_value = "TOK_RETRY"
        mock_client.batch_create_media_items.return_value = [
            {"success": True, "media_item_id": "M_RETRY_1", "product_url": "https://photos.google.com/mr1"}
        ]

        window = MainWindow(db, cfg, upload_client=mock_client, sd_volumes_root=os.path.join(td, "no_vol"))
        window.auth_manager = mock_auth
        window.open_album_workspace(alb.id)

        assert window.queue_table.rowCount() == 2
        assert window.queue_table.item(0, 6).text() == "UPLOAD_FAILED"
        assert window.queue_table.item(1, 6).text() == "UPLOAD_FAILED"
        assert "Failed: 2" in window.summary_label.text()

        # Select ONLY row 0 (clip_a.mp4) and retry ONLY that row
        window.queue_table.clearSelection()
        window.queue_table.selectRow(0)
        qapp.processEvents()
        assert window.retry_selected_btn.isEnabled()
        assert window.retry_selected_btn.text() == "Retry Selected (1)"

        with patch("ui.main_window.UploadCompleteLinksDialog.exec", return_value=True), \
             patch.object(QMessageBox, "warning"), \
             patch.object(QMessageBox, "information"):
            window._on_retry_selected_clicked()
            if window.upload_worker:
                window.upload_worker.wait(10000)
            qapp.processEvents()

        # clip_a.mp4 should now be UPLOADED; clip_b.mp4 stays FAILED (unretried)
        j1_after = db.get_job_by_id(j1.id)
        j2_after = db.get_job_by_id(j2.id)
        u2_after = db.get_upload_by_job_id(j2.id)
        assert j1_after.status == JobStatus.UPLOADED
        assert j2_after.status == JobStatus.COMPLETED
        assert u2_after.status == UploadStatus.FAILED
        assert mock_client.batch_create_media_items.call_count == 1

        window.close()


def test_pause_and_resume_upload_preserves_byte_offset_and_finishes_all_files(qapp):
    from storage.models import UploadStatus
    from core.rotation_engine import RotationEngine
    from core.upload_engine import UploadCancelledError

    with tempfile.TemporaryDirectory() as td:
        db = DatabaseManager(os.path.join(td, "pause.db"))
        cfg = SettingsManager(os.path.join(td, "pause_settings.json"))
        ws_dir = os.path.join(td, "ws")
        proc_dir = RotationEngine.get_processed_directory(ws_dir)
        os.makedirs(proc_dir, exist_ok=True)
        cfg.settings.workspace_directory = ws_dir
        cfg.save_settings()

        p1 = os.path.join(proc_dir, "v1_rot90.mp4")
        p2 = os.path.join(proc_dir, "v2_rot90.mp4")
        with open(p1, "wb") as f:
            f.write(b"A" * 100)
        with open(p2, "wb") as f:
            f.write(b"B" * 100)

        alb = db.create_or_update_album(
            AlbumRecord(
                google_album_id="GP_PAUSE_ALB",
                title="Pause Resume Album",
                product_url="https://photos.google.com/lr/album/GP_PAUSE_ALB",
            )
        )
        j1 = db.insert_job(Job(
            original_filename="v1.mp4",
            source_path=os.path.join(td, "v1.mp4"),
            processed_path=p1,
            file_size=100,
            file_extension=".mp4",
            status=JobStatus.COMPLETED,
            album_id=alb.id,
        ))
        j2 = db.insert_job(Job(
            original_filename="v2.mp4",
            source_path=os.path.join(td, "v2.mp4"),
            processed_path=p2,
            file_size=100,
            file_extension=".mp4",
            status=JobStatus.COMPLETED,
            album_id=alb.id,
        ))

        mock_auth = MagicMock()
        mock_auth.is_connected.return_value = True
        mock_client = MagicMock()
        mock_client.start_resumable_session.return_value = ("https://upload.example/pause-sess", None)
        mock_client.query_session_offset.return_value = 50
        mock_client.batch_create_media_items.return_value = [
            {"success": True, "media_item_id": "M_P", "product_url": "https://photos.google.com/mp"}
        ]

        window = MainWindow(db, cfg, upload_client=mock_client, sd_volumes_root=os.path.join(td, "no_vol"))
        window.auth_manager = mock_auth
        window.open_album_workspace(alb.id)
        window.show()

        # Simulate pausing halfway through chunk upload of file 1
        call_num = {"count": 0}
        resume_offsets = []

        def fake_upload_chunks(session_url, file_path, file_size, start_offset=0, progress_callback=None, cancel_check=None):
            call_num["count"] += 1
            resume_offsets.append(start_offset)
            if call_num["count"] == 1:
                if progress_callback:
                    progress_callback(50, file_size)
                # Trigger Pause from user
                window.upload_worker.pause()
                raise UploadCancelledError("Paused")
            if progress_callback:
                progress_callback(file_size, file_size)
            return f"TOK_{call_num['count']}"

        mock_client.upload_chunks.side_effect = fake_upload_chunks

        # 1. Start Upload -> pauses at 50% of first file
        window._start_auto_upload()
        assert window.upload_worker is not None
        window.upload_worker.wait(10000)
        qapp.processEvents()

        urec_paused = db.get_upload_by_job_id(j1.id)
        assert urec_paused.status == UploadStatus.PAUSED
        assert urec_paused.uploaded_bytes == 50
        assert urec_paused.resumable_session_url == "https://upload.example/pause-sess"
        assert window._is_pipeline_paused is True
        assert window.progress_widget.isVisible()
        assert window.pause_resume_btn.text() == "Resume"
        assert window.rotate_upload_btn.text() == "Resume"
        assert window.queue_table.item(0, 6).text() == "PAUSED (50%)"

        # 2. Click Resume -> queries offset 50 for j1, uploads remaining bytes + uploads j2
        with patch("ui.main_window.UploadCompleteLinksDialog.exec", return_value=True):
            window._on_pause_resume_clicked()
            if window.upload_worker:
                window.upload_worker.wait(10000)
            qapp.processEvents()

        assert resume_offsets == [0, 50, 0]
        assert db.get_job_by_id(j1.id).status == JobStatus.UPLOADED
        assert db.get_job_by_id(j2.id).status == JobStatus.UPLOADED
        assert not window.progress_widget.isVisible()
        assert not window.rotate_upload_btn.isEnabled()

        window.close()

