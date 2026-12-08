"""Integration tests for RotateFlow PySide6 application and MainWindow."""
import os
import sys
import tempfile
import pytest

# Use offscreen platform for headless test execution
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication
from storage.database import DatabaseManager
from storage.models import Job, JobStatus
from core.settings import SettingsManager
from ui.main_window import MainWindow


@pytest.fixture(scope="session")
def qapp():
    """Ensure a single QApplication instance exists for tests."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


@pytest.fixture
def app_env():
    """Create isolated database, settings, and main window fixtures."""
    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "test_app.db")
        cfg_path = os.path.join(td, "test_settings.json")
        ws_dir = os.path.join(td, "mock_external_workspace")
        os.makedirs(ws_dir, exist_ok=True)

        db = DatabaseManager(db_path)
        settings_mgr = SettingsManager(cfg_path)
        settings_mgr.settings.workspace_directory = ws_dir
        settings_mgr.save_settings()

        window = MainWindow(db, settings_mgr)
        yield {
            "window": window,
            "db": db,
            "db_path": db_path,
            "settings_mgr": settings_mgr,
            "cfg_path": cfg_path,
            "ws_dir": ws_dir,
            "temp_dir": td,
        }
        window.close()


def test_main_window_renders_and_initializes(qapp, app_env):
    window: MainWindow = app_env["window"]
    assert window.windowTitle() == "RotateFlow — Local Video Rotator"
    assert window.queue_table.rowCount() == 0
    assert "Total: 0" in window.summary_label.text()
    # Workspace status banner should show connected
    assert window.ws_banner.property("warning") == "false"
    assert "Workspace:" in window.banner_text.text()


def test_drag_and_drop_multiple_mp4_and_mov(qapp, app_env):
    window: MainWindow = app_env["window"]
    td = app_env["temp_dir"]

    f1 = os.path.join(td, "clip1.mp4")
    with open(f1, "wb") as f:
        f.write(b"MOCK_MP4_1" * 1000)

    f2 = os.path.join(td, "clip2.mov")
    with open(f2, "wb") as f:
        f.write(b"MOCK_MOV_2" * 2000)

    # Emulate dropping 2 files
    window._on_files_dropped([f1, f2])

    assert window.queue_table.rowCount() == 2
    assert "Total: 2" in window.summary_label.text()
    assert "Valid: 2" in window.summary_label.text()

    # Check cell items
    item0_name = window.queue_table.item(0, 0).text()
    item0_fmt = window.queue_table.item(0, 4).text()
    assert item0_name == "clip1.mp4"
    assert item0_fmt == "MP4"

    item1_name = window.queue_table.item(1, 0).text()
    item1_fmt = window.queue_table.item(1, 4).text()
    assert item1_name == "clip2.mov"
    assert item1_fmt == "MOV"


def test_reject_unsupported_files(qapp, app_env):
    window: MainWindow = app_env["window"]
    td = app_env["temp_dir"]

    bad_file = os.path.join(td, "image.png")
    with open(bad_file, "wb") as f:
        f.write(b"PNG_DATA")

    # Emulate dropping unsupported file
    window._on_files_dropped([bad_file])

    # Should mark as INVALID
    jobs = app_env["db"].get_all_jobs()
    invalid_jobs = [j for j in jobs if j.status == JobStatus.INVALID]
    assert len(invalid_jobs) >= 1
    assert any(j.original_filename == "image.png" for j in invalid_jobs)
    assert "Failed: 1" in window.summary_label.text()


def test_duplicate_prevention_in_ui(qapp, app_env):
    window: MainWindow = app_env["window"]
    td = app_env["temp_dir"]

    dup_file = os.path.join(td, "dup.mp4")
    with open(dup_file, "wb") as f:
        f.write(b"DUP_BYTES")

    # Drop once
    window._on_files_dropped([dup_file])
    initial_count = window.queue_table.rowCount()

    # Drop again
    window._on_files_dropped([dup_file])
    new_count = window.queue_table.rowCount()

    # Row count must not increase for duplicate
    assert new_count == initial_count


def test_external_drive_disconnection_detection(qapp, app_env):
    window: MainWindow = app_env["window"]
    settings_mgr: SettingsManager = app_env["settings_mgr"]

    # Point to a disconnected drive path
    settings_mgr.settings.workspace_directory = "/Volumes/Disconnected_SD_Card_999"
    window._check_workspace_health()

    assert window.ws_banner.property("warning") == "true"
    assert "unavailable" in window.banner_text.text().lower()


def test_queue_persists_across_restart(qapp, app_env):
    db: DatabaseManager = app_env["db"]
    cfg_path = app_env["cfg_path"]
    settings_mgr = SettingsManager(cfg_path)

    # Insert a job
    job = Job("restart_test.mp4", "/Volumes/Ext/restart_test.mp4", 15000000, ".mp4", JobStatus.READY)
    db.insert_job(job)

    # Create a new MainWindow instance simulating app relaunch
    new_window = MainWindow(db, settings_mgr)
    assert new_window.queue_table.rowCount() >= 1
    found = False
    for r in range(new_window.queue_table.rowCount()):
        if new_window.queue_table.item(r, 0).text() == "restart_test.mp4":
            found = True
            break
    assert found
    new_window.close()


def test_drop_multiple_mov_files(qapp, app_env):
    window: MainWindow = app_env["window"]
    td = app_env["temp_dir"]

    mov1 = os.path.join(td, "shot_A.MOV")
    mov2 = os.path.join(td, "shot_B.mov")
    for m in [mov1, mov2]:
        with open(m, "wb") as f:
            f.write(b"SAMPLE_MOV_BYTES")

    window._on_files_dropped([mov1, mov2])
    jobs = app_env["db"].get_all_jobs()
    mov_jobs = [j for j in jobs if j.file_extension == ".mov"]
    assert len(mov_jobs) == 2


def test_clear_queue_action(qapp, app_env):
    window: MainWindow = app_env["window"]
    td = app_env["temp_dir"]

    f = os.path.join(td, "to_clear.mp4")
    with open(f, "wb") as fp:
        fp.write(b"BYTES")

    window._on_files_dropped([f])
    assert window.queue_table.rowCount() > 0

    # Simulate clear
    app_env["db"].clear_all_jobs()
    window._load_persisted_jobs()
    assert window.queue_table.rowCount() == 0
    assert "Total: 0" in window.summary_label.text()


def test_workspace_directory_selection_and_persistence(qapp, app_env):
    settings_mgr: SettingsManager = app_env["settings_mgr"]
    td = app_env["temp_dir"]
    new_ws = os.path.join(td, "new_external_volume")
    os.makedirs(new_ws, exist_ok=True)

    status = settings_mgr.validate_workspace(new_ws)
    assert status.is_available
    assert status.is_writable
    assert status.free_bytes > 0

    settings_mgr.settings.workspace_directory = new_ws
    assert settings_mgr.save_settings()

    # Re-read
    sm2 = SettingsManager(app_env["cfg_path"])
    assert sm2.settings.workspace_directory == new_ws


def test_clean_application_shutdown(qapp, app_env):
    import threading
    window: MainWindow = app_env["window"]
    window.close()
    # Check that no non-daemon threads are lingering
    active_non_daemon = [t for t in threading.enumerate() if not t.daemon and t != threading.main_thread()]
    assert len(active_non_daemon) == 0


def test_main_window_has_upload_button(qapp, app_env):
    window: MainWindow = app_env["window"]
    db = app_env["db"]

    assert hasattr(window, "rotate_upload_btn")
    assert window.rotate_upload_btn.text() == "Rotate & Upload"
    assert window.rotate_upload_btn.objectName() == "btnPrimary"
    # Disabled when queue has no pending/rotatable/uploadable items
    assert not window.rotate_upload_btn.isEnabled()

    assert hasattr(window, "autopilot_btn")
    assert window.autopilot_btn.text() == "One-Click Autopilot"
    assert hasattr(window, "clean_output_btn")
    assert window.clean_output_btn.text() == "Clean Local Output"
    assert hasattr(window, "retry_selected_btn")
    assert not hasattr(window, "gphotos_badge")
    assert not hasattr(window.album_hub, "sync_hint_label")

    # Adding a READY job enables Rotate & Upload
    db.insert_job(Job(
        original_filename="pending.mp4",
        source_path="/tmp/pending.mp4",
        file_size=1024,
        file_extension=".mp4",
        status=JobStatus.READY,
    ))
    window._load_persisted_jobs()
    assert window.rotate_upload_btn.isEnabled()

    # Marking job UPLOADED clears/disables Rotate & Upload again
    jobs = db.get_all_jobs()
    db.update_job_status(jobs[0].id, JobStatus.UPLOADED)
    window._load_persisted_jobs()
    assert not window.rotate_upload_btn.isEnabled()


def test_upload_selection_dialog_lifecycle(qapp, app_env):
    from ui.upload_dialog import UploadSelectionDialog
    from core.rotation_engine import RotationEngine
    from unittest.mock import MagicMock
    from PySide6.QtCore import Qt

    db = app_env["db"]
    ws_dir = app_env["ws_dir"]
    proc_dir = RotationEngine.get_processed_directory(ws_dir)
    os.makedirs(proc_dir, exist_ok=True)

    # Create dummy rotated video file
    proc_file = os.path.join(proc_dir, "test_rot90.mp4")
    with open(proc_file, "wb") as f:
        f.write(b"SAMPLE_ROTATED_MP4_BYTES")

    job = Job(
        original_filename="test.mp4",
        source_path="/tmp/test.mp4",
        file_size=len(b"SAMPLE_ROTATED_MP4_BYTES"),
        file_extension=".mp4",
        status=JobStatus.COMPLETED,
        processed_path=proc_file,
        processed_hash="dummy_hash",
        resolution="1080x1920",
    )
    db.insert_job(job)

    mock_auth = MagicMock()
    mock_auth.is_connected.return_value = True

    dialog = UploadSelectionDialog(
        db=db,
        auth_manager=mock_auth,
        workspace_root=ws_dir,
    )
    assert dialog.table.rowCount() == 1
    assert dialog.table.item(0, 1).text() == "test_rot90.mp4"
    assert dialog.table.item(0, 2).text() == "1080x1920"
    assert dialog.table.item(0, 0).checkState() == Qt.Checked
    assert "Selected: 1 video" in dialog.summary_label.text()
    assert dialog.btn_upload.isEnabled()

    # Deselect all
    dialog._deselect_all()
    assert dialog.table.item(0, 0).checkState() == Qt.Unchecked
    assert "Selected: 0 videos" in dialog.summary_label.text()
    assert not dialog.btn_upload.isEnabled()

    # Select all
    dialog._select_all()
    assert dialog.table.item(0, 0).checkState() == Qt.Checked
    assert "Selected: 1 video" in dialog.summary_label.text()
    assert dialog.btn_upload.isEnabled()

    # Destination Album Dropdown verification
    assert hasattr(dialog, "album_combo")
    assert dialog.album_combo.count() >= 2
    assert dialog.album_combo.itemData(0) is None
    assert "No album" in dialog.album_combo.itemText(0)
    assert dialog.album_combo.itemData(dialog.album_combo.count() - 1) == "__CREATE_NEW__"
    assert hasattr(dialog, "btn_new_album")
    assert hasattr(dialog, "btn_refresh_albums")

    dialog.close()


def test_upload_dialog_create_and_select_album(qapp, app_env):
    from ui.upload_dialog import UploadSelectionDialog
    from unittest.mock import MagicMock, patch
    from PySide6.QtWidgets import QMessageBox

    db = app_env["db"]
    ws_dir = app_env["ws_dir"]

    mock_auth = MagicMock()
    mock_auth.is_connected.return_value = True

    mock_client = MagicMock()
    mock_client.create_album.return_value = {
        "id": "ALBUM_CREATED_VIA_UI",
        "title": "Summer Highlights",
        "productUrl": "https://photos.google.com/album/summer",
        "isWriteable": True,
    }

    dialog = UploadSelectionDialog(
        db=db,
        auth_manager=mock_auth,
        workspace_root=ws_dir,
        upload_client=mock_client,
    )

    with patch("PySide6.QtWidgets.QInputDialog.getText", return_value=("Summer Highlights", True)):
        with patch("ui.upload_dialog.AlbumCreatedSuccessDialog.exec", return_value=True):
            dialog._on_create_new_album()

    # Verify album created in DB and selected in combo
    assert dialog.album_combo.currentData() == "ALBUM_CREATED_VIA_UI"
    assert "Summer Highlights" in dialog.album_combo.currentText()
    saved = db.get_album_by_google_id("ALBUM_CREATED_VIA_UI")
    assert saved is not None
    assert saved.title == "Summer Highlights"

    dialog.close()


def test_upload_dialog_duplicate_album_uses_existing(qapp, app_env):
    from ui.upload_dialog import UploadSelectionDialog
    from storage.models import AlbumRecord
    from unittest.mock import MagicMock, patch
    from PySide6.QtWidgets import QMessageBox

    db = app_env["db"]
    ws_dir = app_env["ws_dir"]

    # Pre-create album in DB
    db.create_or_update_album(AlbumRecord("EXISTING_ALBUM_ID", "Winter Holiday"))

    mock_auth = MagicMock()
    mock_auth.is_connected.return_value = True

    mock_client = MagicMock()

    dialog = UploadSelectionDialog(
        db=db,
        auth_manager=mock_auth,
        workspace_root=ws_dir,
        upload_client=mock_client,
    )

    # When user enters duplicate title, respond Yes to use existing
    with patch("PySide6.QtWidgets.QInputDialog.getText", return_value=("Winter Holiday", True)):
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dialog._on_create_new_album()

    # create_album on client should NOT have been called
    mock_client.create_album.assert_not_called()
    assert dialog.album_combo.currentData() == "EXISTING_ALBUM_ID"

    dialog.close()


def test_album_hub_is_initial_landing_page(qapp, app_env):
    window: MainWindow = app_env["window"]
    assert window.stack.currentIndex() == 0
    assert window.active_album_id is None
    assert window.album_hub.album_table.rowCount() == 0
    assert not window.album_hub.empty_label.isHidden()


def test_create_local_album_and_navigate_to_drag_drop(qapp, app_env):
    from unittest.mock import MagicMock

    window: MainWindow = app_env["window"]
    db: DatabaseManager = app_env["db"]
    td = app_env["temp_dir"]

    window.auth_manager = MagicMock()
    window.auth_manager.is_connected.return_value = False
    window._refresh_album_hub()

    # Step 1: Create album from Album Hub page
    window.album_hub.submit_single_album("Trip Bali 2026")

    alb = db.get_album_by_title("Trip Bali 2026")
    assert alb is not None
    assert alb.is_local_only is True
    assert window.stack.currentIndex() == 1
    assert window.active_album_id == alb.id
    assert "Trip Bali 2026" in window.active_album_label.text()

    # Step 2: Drag & drop video into active album workspace
    vid = os.path.join(td, "bali_01.mp4")
    with open(vid, "wb") as f:
        f.write(b"BALI_VIDEO_BYTES")
    window._on_files_dropped([vid])

    assert window.queue_table.rowCount() == 1
    jobs = db.get_jobs_by_album(alb.id)
    assert len(jobs) == 1
    assert jobs[0].album_id == alb.id

    # Step 3: Navigate back to Album Hub and verify list + video count
    window._on_back_to_albums_clicked()
    assert window.stack.currentIndex() == 0
    assert window.active_album_id is None
    assert window.album_hub.album_table.rowCount() == 1
    assert "Trip Bali 2026" in window.album_hub.album_table.item(0, 0).text()
    assert "1 video" in window.album_hub.album_table.item(0, 1).text()


def test_create_google_photos_album_and_isolate_queues(qapp, app_env):
    from unittest.mock import MagicMock

    window: MainWindow = app_env["window"]
    db: DatabaseManager = app_env["db"]
    td = app_env["temp_dir"]

    mock_auth = MagicMock()
    mock_auth.is_connected.return_value = True
    window.auth_manager = mock_auth

    mock_client = MagicMock()
    mock_client.create_album.side_effect = [
        {
            "id": "GP_ALBUM_A",
            "title": "Event A",
            "productUrl": "https://photos.google.com/album/a",
            "shareableUrl": "https://photos.app.goo.gl/eventA",
            "isWriteable": True,
        },
        {
            "id": "GP_ALBUM_B",
            "title": "Event B",
            "productUrl": "https://photos.google.com/album/b",
            "isWriteable": True,
        },
    ]
    window.upload_client = mock_client

    # Create Event A and drop clipA
    window._on_create_album_requested("Event A")
    assert window.stack.currentIndex() == 1
    assert not window.album_copy_link_btn.isHidden()
    assert not window.album_open_link_btn.isHidden()

    clip_a = os.path.join(td, "clipA.mp4")
    with open(clip_a, "wb") as f:
        f.write(b"CLIP_A")
    window._on_files_dropped([clip_a])
    assert window.queue_table.rowCount() == 1

    # Back to Hub, create Event B
    window._on_back_to_albums_clicked()
    window._on_create_album_requested("Event B")
    assert window.stack.currentIndex() == 1
    assert window.queue_table.rowCount() == 0  # Isolated from Event A

    clip_b = os.path.join(td, "clipB.mp4")
    with open(clip_b, "wb") as f:
        f.write(b"CLIP_B")
    window._on_files_dropped([clip_b])
    assert window.queue_table.rowCount() == 1
    assert window.queue_table.item(0, 0).text() == "clipB.mp4"

    # Switch back to Event A -> only clipA shown
    alb_a = db.get_album_by_title("Event A")
    window.open_album_workspace(alb_a.id)
    assert window.queue_table.rowCount() == 1
    assert window.queue_table.item(0, 0).text() == "clipA.mp4"


def test_promote_local_album_on_upload_dialog(qapp, app_env):
    from unittest.mock import MagicMock, patch
    from core.rotation_engine import RotationEngine

    window: MainWindow = app_env["window"]
    db: DatabaseManager = app_env["db"]
    ws_dir = app_env["ws_dir"]

    # Create local album while offline
    window.auth_manager = MagicMock()
    window.auth_manager.is_connected.return_value = False
    window._on_create_album_requested("Offline Project")
    alb = db.get_album_by_title("Offline Project")
    assert alb.is_local_only is True

    # Add a completed rotated job linked to this album
    proc_dir = RotationEngine.get_processed_directory(ws_dir)
    os.makedirs(proc_dir, exist_ok=True)
    proc_file = os.path.join(proc_dir, "offline_rot90.mp4")
    with open(proc_file, "wb") as f:
        f.write(b"ROTATED_BYTES")

    db.insert_job(Job(
        original_filename="offline.mp4",
        source_path="/tmp/offline_src.mp4",
        file_size=13,
        file_extension=".mp4",
        status=JobStatus.COMPLETED,
        processed_path=proc_file,
        processed_hash="abc",
        album_id=alb.id,
    ))

    # Connect Google Photos before upload
    window.auth_manager.is_connected.return_value = True
    mock_client = MagicMock()
    mock_client.create_album.return_value = {
        "id": "PROMOTED_GP_ID",
        "title": "Offline Project",
        "productUrl": "https://photos.google.com/album/promoted",
        "isWriteable": True,
    }
    window.upload_client = mock_client

    with patch("ui.main_window.UploadSelectionDialog") as mock_dlg_cls:
        mock_dlg_cls.return_value.exec.return_value = True
        window._on_upload_clicked()

    mock_client.create_album.assert_called_once_with("Offline Project")
    promoted = db.get_album_by_id(alb.id)
    assert promoted.google_album_id == "PROMOTED_GP_ID"
    assert not promoted.is_local_only
    mock_dlg_cls.assert_called_once()
    assert mock_dlg_cls.call_args.kwargs["default_album_id"] == "PROMOTED_GP_ID"
    assert mock_dlg_cls.call_args.kwargs["album_db_id"] == alb.id


def test_no_clipped_buttons_on_home_or_workspace(qapp, app_env):
    """Ensure every visible button on Page 0 (including table action cells) and Page 1 fits without clipping at min size."""
    from PySide6.QtWidgets import QPushButton
    from storage.models import AlbumRecord, EventProject
    from ui.styles import MACOS_STYLE

    window: MainWindow = app_env["window"]
    db = app_env["db"]
    qapp.setStyle("Fusion")
    qapp.setStyleSheet(MACOS_STYLE)

    a1 = db.create_or_update_album(AlbumRecord(
        google_album_id="GP_SLOWMO_CLIP",
        title="Video Slowmo Eternal - Persebaya",
        product_url="https://photos.google.com/lr/album/S1",
    ))
    a2 = db.create_or_update_album(AlbumRecord(
        google_album_id="GP_GOAL_CLIP",
        title="Goal Moment Eternal - Persebaya",
        product_url="https://photos.google.com/lr/album/G1",
    ))
    proj = db.create_event_project(EventProject(
        venue_name="Eternal",
        team_name="Persebaya",
        slowmo_album_id=a1.id,
        goal_album_id=a2.id,
    ))
    window._refresh_album_hub()
    window.resize(900, 620)
    window.show()
    qapp.processEvents()

    # Check Workspace banner text is never clipped vertically
    assert window.banner_text.height() >= window.banner_text.sizeHint().height()
    assert window.ws_banner.height() >= window.ws_banner.sizeHint().height()

    # Check Page 0 (Album Hub + Table cell buttons)
    for btn in window.album_hub.findChildren(QPushButton):
        if btn.isVisible():
            hint = btn.sizeHint()
            assert btn.height() >= hint.height(), f"Button '{btn.text()}' height clipped: {btn.height()} < {hint.height()}"
            assert btn.width() >= hint.width(), f"Button '{btn.text()}' width clipped: {btn.width()} < {hint.width()}"

    # Check Page 1 (Event Workspace including filter pills, links menu button, bottom bar)
    window.open_event_workspace(proj.id)
    qapp.processEvents()
    for btn in window.workspace_page.findChildren(QPushButton):
        if btn.isVisible():
            hint = btn.sizeHint()
            assert btn.height() >= hint.height(), f"Workspace button '{btn.text()}' height clipped: {btn.height()} < {hint.height()}"
            assert btn.width() >= hint.width(), f"Workspace button '{btn.text()}' width clipped: {btn.width()} < {hint.width()}"


def test_delete_failed_footage_and_selected_from_queue(qapp, app_env):
    from storage.models import UploadRecord, UploadStatus, AlbumRecord, EventProject
    from unittest.mock import patch
    from PySide6.QtWidgets import QMessageBox

    db = app_env["db"]
    window = app_env["window"]

    # Create event project with 2 albums
    a1 = db.create_or_update_album(AlbumRecord(google_album_id="A1", title="Slowmo", is_writeable=True))
    a2 = db.create_or_update_album(AlbumRecord(google_album_id="A2", title="Goal", is_writeable=True))
    proj = db.create_event_project(EventProject(venue_name="Sier", team_name="Futura", slowmo_album_id=a1.id, goal_album_id=a2.id))

    # Add 2 jobs: 1 uploaded, 1 failed
    j1 = db.insert_job(Job(original_filename="C0001.MP4", source_path="/tmp/C0001.MP4", file_size=1000, file_extension=".mp4", project_id=proj.id, clip_category="SLOWMO", status=JobStatus.UPLOADED))
    j2 = db.insert_job(Job(original_filename="C0002.MP4", source_path="/tmp/C0002.MP4", file_size=2000, file_extension=".mp4", project_id=proj.id, clip_category="SLOWMO", status=JobStatus.COMPLETED))
    db.create_upload_record(UploadRecord(job_id=j2.id, output_path="/tmp/out2.mp4", original_filename="C0002.MP4", file_size=2000, file_hash="hash2", status=UploadStatus.FAILED, error_message="Network error"))

    window.open_event_workspace(proj.id)
    window.show()
    qapp.processEvents()

    assert not window.delete_failed_btn.isHidden()
    assert not window.retry_selected_btn.isHidden()

    # Click delete failed with mock confirmation
    with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
        window._on_delete_failed_clicked()
        qapp.processEvents()

    # j2 should be deleted, j1 should remain
    jobs_after = db.get_jobs_by_project(proj.id)
    assert len(jobs_after) == 1
    assert jobs_after[0].id == j1.id

    # delete_failed_btn and retry_selected_btn should now be hidden
    assert window.delete_failed_btn.isHidden()
    assert window.retry_selected_btn.isHidden()


def test_website_sync_unblocked_when_failed_footage_exists(qapp, app_env):
    from storage.models import UploadRecord, UploadStatus, AlbumRecord, EventProject

    db = app_env["db"]
    window = app_env["window"]

    a1 = db.create_or_update_album(AlbumRecord(google_album_id="A1", title="Slowmo", is_writeable=True, shareable_url="https://photos.app.goo.gl/slow123"))
    a2 = db.create_or_update_album(AlbumRecord(google_album_id="A2", title="Goal", is_writeable=True, shareable_url="https://photos.app.goo.gl/goal456"))
    proj = db.create_event_project(EventProject(venue_name="Sier", team_name="Futura", slowmo_album_id=a1.id, goal_album_id=a2.id))

    # 1 uploaded, 1 failed
    j1 = db.insert_job(Job(original_filename="C0001.MP4", source_path="/tmp/C0001.MP4", file_size=1000, file_extension=".mp4", project_id=proj.id, clip_category="SLOWMO", status=JobStatus.UPLOADED))
    j2 = db.insert_job(Job(original_filename="C0002.MP4", source_path="/tmp/C0002.MP4", file_size=2000, file_extension=".mp4", project_id=proj.id, clip_category="SLOWMO", status=JobStatus.COMPLETED))
    db.create_upload_record(UploadRecord(job_id=j2.id, output_path="/tmp/out2.mp4", original_filename="C0002.MP4", file_size=2000, file_hash="hash2", status=UploadStatus.FAILED, error_message="Network error"))

    window.open_event_workspace(proj.id)
    qapp.processEvents()

    # Verify that ready_to_send_now evaluates to True because album links exist and videos are uploaded
    jobs = window._get_workspace_jobs()
    non_marker = [j for j in jobs if j.clip_category != "MARKER"]
    has_uploaded = any(j.status == JobStatus.UPLOADED for j in non_marker)
    s_url, g_url = window._get_event_google_urls(proj)
    ready_to_send_now = bool(s_url and g_url and has_uploaded)
    assert ready_to_send_now is True


def test_reused_sd_card_source_path_allowed_across_different_events(qapp, app_env):
    from storage.models import AlbumRecord, EventProject

    db = app_env["db"]
    window = app_env["window"]
    td = app_env["temp_dir"]

    sd_file = os.path.join(td, "C0001.MP4")
    with open(sd_file, "wb") as f:
        f.write(b"SD_CLIP_BYTES")

    # Event 1
    a1 = db.create_or_update_album(AlbumRecord(google_album_id="E1_S", title="Slowmo E1", is_writeable=True))
    a2 = db.create_or_update_album(AlbumRecord(google_album_id="E1_G", title="Goal E1", is_writeable=True))
    proj1 = db.create_event_project(EventProject(venue_name="Arena 1", team_name="Team A", slowmo_album_id=a1.id, goal_album_id=a2.id))

    window.open_event_workspace(proj1.id)
    window._on_files_dropped([sd_file])
    if window.scanner_worker and window.scanner_worker.isRunning():
        window.scanner_worker.wait(5000)
    qapp.processEvents()
    assert len(db.get_jobs_by_project(proj1.id)) == 1

    # Dropping same file again inside SAME Event 1 -> skipped as duplicate
    window._on_files_dropped([sd_file])
    if window.scanner_worker and window.scanner_worker.isRunning():
        window.scanner_worker.wait(5000)
    qapp.processEvents()
    assert len(db.get_jobs_by_project(proj1.id)) == 1

    # Event 2 with same SD card file path -> MUST be imported (not skipped as duplicate)
    b1 = db.create_or_update_album(AlbumRecord(google_album_id="E2_S", title="Slowmo E2", is_writeable=True))
    b2 = db.create_or_update_album(AlbumRecord(google_album_id="E2_G", title="Goal E2", is_writeable=True))
    proj2 = db.create_event_project(EventProject(venue_name="Arena 2", team_name="Team B", slowmo_album_id=b1.id, goal_album_id=b2.id))

    window.open_event_workspace(proj2.id)
    window._on_files_dropped([sd_file])
    if window.scanner_worker and window.scanner_worker.isRunning():
        window.scanner_worker.wait(5000)
    qapp.processEvents()
    assert len(db.get_jobs_by_project(proj2.id)) == 1
    assert window.queue_table.rowCount() == 1




