"""Integration tests for Mini Soccer Docs (.env, API client, UI dialogs, and auto-ingest)."""
import os
import tempfile
from unittest.mock import MagicMock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from PySide6.QtCore import QDate, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QMessageBox

from core.minisoccer_docs import (
    load_minisoccer_config,
    MiniSoccerDocsClient,
    MiniSoccerDocsConfig,
    MiniSoccerDocsError,
    TeamOption,
)
from core.rotation_engine import RotationEngine
from core.settings import SettingsManager
from storage.database import DatabaseManager
from storage.models import AlbumRecord, EventProject, Job, JobStatus
from ui.main_window import MainWindow
from ui.website_sync_dialog import WebsiteSyncDialog, WebsiteSyncSuccessDialog


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def test_env_file_loads_minisoccer_docs_config():
    cfg = load_minisoccer_config()
    assert cfg.base_url == "https://videographer-mov.vercel.app"
    assert cfg.secret == "05e347b51c1a63a3808d27cf262c4b73801eb1f317830382"

    with tempfile.TemporaryDirectory() as td:
        custom_env = os.path.join(td, ".env")
        with open(custom_env, "w", encoding="utf-8") as f:
            f.write("MINISOCCER_DOCS_URL=http://127.0.0.1:4000/\nMINISOCCER_DOCS_SECRET=<abc123>\n")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MINISOCCER_DOCS_URL", None)
            os.environ.pop("MINISOCCER_DOCS_SECRET", None)
            cfg2 = load_minisoccer_config(custom_env)
            assert cfg2.base_url == "http://127.0.0.1:4000"
            assert cfg2.secret == "abc123"


def test_minisoccer_client_fetch_teams_and_ingest():
    mock_session = MagicMock()
    teams_resp = MagicMock()
    teams_resp.status_code = 200
    teams_resp.json.return_value = {
        "teams": [
            {"slug": "persebaya-fc", "name": "Persebaya FC"},
            {"slug": "amega-united", "name": "AMEGA United"},
        ]
    }
    mock_session.get.return_value = teams_resp

    ingest_resp = MagicMock()
    ingest_resp.status_code = 200
    ingest_resp.json.return_value = {
        "ok": True,
        "teamUrl": "http://localhost:3000/teams/persebaya-fc",
    }
    mock_session.post.return_value = ingest_resp

    client = MiniSoccerDocsClient(
        config=MiniSoccerDocsConfig(base_url="http://localhost:3000", secret="secret_xyz"),
        session=mock_session,
    )

    teams = client.fetch_teams()
    assert len(teams) == 2
    assert teams[0] == TeamOption(slug="persebaya-fc", name="Persebaya FC")
    mock_session.get.assert_called_once_with(
        "http://localhost:3000/api/rotateflow/teams",
        headers={"X-RotateFlow-Secret": "secret_xyz"},
        timeout=10.0,
    )

    res = client.ingest_match(
        team_slug="persebaya-fc",
        venue_name="Eternal Arena",
        date="2026-11-25",
        slow_motion_url="https://photos.google.com/lr/album/SLOWMO",
        goal_moment_url="https://photos.google.com/lr/album/GOAL",
        external_match_id="rf-1-abc",
        image_url="https://example.com/cover.jpg",
    )
    assert res["ok"] is True
    assert res["teamUrl"] == "http://localhost:3000/teams/persebaya-fc"
    mock_session.post.assert_called_once_with(
        "http://localhost:3000/api/rotateflow/ingest",
        headers={
            "X-RotateFlow-Secret": "secret_xyz",
            "Content-Type": "application/json",
        },
        json={
            "teamSlug": "persebaya-fc",
            "venueName": "Eternal Arena",
            "date": "2026-11-25",
            "slowMotionUrl": "https://photos.google.com/lr/album/SLOWMO",
            "goalMomentUrl": "https://photos.google.com/lr/album/GOAL",
            "externalMatchId": "rf-1-abc",
            "imageUrl": "https://example.com/cover.jpg",
        },
        timeout=15.0,
    )


def test_website_sync_dialog_and_success_modal_open_url(qapp):
    mock_client = MagicMock()
    mock_client.fetch_teams.return_value = [
        TeamOption(slug="amega", name="AMEGA"),
        TeamOption(slug="persebaya", name="Persebaya"),
    ]
    proj = EventProject(
        id=1,
        venue_name="Eternal Arena",
        team_name="Persebaya",
        slowmo_album_id=10,
        goal_album_id=11,
    )

    dlg = WebsiteSyncDialog(project=proj, website_client=mock_client, ready_to_send_now=True)
    if dlg._fetch_worker:
        dlg._fetch_worker.wait(5000)
    qapp.processEvents()

    assert dlg.venue_input.text() == "Eternal Arena"
    assert dlg.team_combo.count() == 2
    assert dlg.team_combo.currentText() == "Persebaya"
    assert dlg.team_combo.currentData() == "persebaya"

    dlg.date_edit.setDate(QDate(2026, 11, 25))
    dlg._on_submit()
    vals = dlg.values()
    assert vals is not None
    assert vals["venueName"] == "Eternal Arena"
    assert vals["date"] == "2026-11-25"
    assert vals["teamSlug"] == "persebaya"
    dlg.close()

    success_dlg = WebsiteSyncSuccessDialog(
        team_name="Persebaya",
        venue_name="Eternal Arena",
        date_str="2026-11-25",
        team_url="http://localhost:3000/teams/persebaya",
    )
    with patch.object(QDesktopServices, "openUrl", return_value=True) as mock_open:
        success_dlg.open_btn.click()
        mock_open.assert_called_once_with(QUrl("http://localhost:3000/teams/persebaya"))
    success_dlg.close()


def test_auto_ingest_triggers_right_after_google_photos_upload_and_reuses_external_id(qapp):
    with tempfile.TemporaryDirectory() as td:
        db = DatabaseManager(os.path.join(td, "web.db"))
        cfg = SettingsManager(os.path.join(td, "web_settings.json"))
        ws_dir = os.path.join(td, "ws")
        proc_dir = RotationEngine.get_processed_directory(ws_dir)
        os.makedirs(proc_dir, exist_ok=True)
        cfg.settings.workspace_directory = ws_dir
        cfg.save_settings()

        p_slowmo = os.path.join(proc_dir, "slowmo_rot90.mp4")
        p_goal = os.path.join(proc_dir, "goal_rot90.mp4")
        with open(p_slowmo, "wb") as f:
            f.write(b"SLOWMO_BYTES")
        with open(p_goal, "wb") as f:
            f.write(b"GOAL_BYTES")

        a_slow = db.create_or_update_album(AlbumRecord(
            google_album_id="GP_SLOW_WEB",
            title="Video Slowmo Eternal Arena - AMEGA",
            product_url="https://photos.google.com/lr/album/GP_SLOW_WEB",
        ))
        a_goal = db.create_or_update_album(AlbumRecord(
            google_album_id="GP_GOAL_WEB",
            title="Goal Moment Eternal Arena - AMEGA",
            product_url="https://photos.google.com/lr/album/GP_GOAL_WEB",
        ))
        proj = db.create_event_project(EventProject(
            venue_name="Eternal Arena",
            team_name="AMEGA",
            slowmo_album_id=a_slow.id,
            goal_album_id=a_goal.id,
        ))
        db.insert_job(Job(
            original_filename="slowmo.mp4",
            source_path=os.path.join(td, "slowmo.mp4"),
            processed_path=p_slowmo,
            file_size=12,
            file_extension=".mp4",
            status=JobStatus.COMPLETED,
            album_id=a_slow.id,
            project_id=proj.id,
            clip_category="SLOWMO",
        ))
        db.insert_job(Job(
            original_filename="goal.mp4",
            source_path=os.path.join(td, "goal.mp4"),
            processed_path=p_goal,
            file_size=10,
            file_extension=".mp4",
            status=JobStatus.COMPLETED,
            album_id=a_goal.id,
            project_id=proj.id,
            clip_category="GOAL_MOMENT",
        ))

        mock_auth = MagicMock()
        mock_auth.is_connected.return_value = True
        mock_gp = MagicMock()
        mock_gp.start_resumable_session.return_value = ("https://upload.example/w", None)
        mock_gp.upload_chunks.return_value = "TOK_WEB"
        mock_gp.batch_create_media_items.return_value = [
            {"success": True, "media_item_id": "M_WEB", "product_url": "https://photos.google.com/mw"}
        ]

        mock_web = MagicMock()
        mock_web.fetch_teams.return_value = [TeamOption(slug="amega", name="AMEGA")]
        mock_web.ingest_match.return_value = {
            "ok": True,
            "teamUrl": "http://localhost:3000/teams/amega",
        }

        window = MainWindow(
            db,
            cfg,
            upload_client=mock_gp,
            sd_volumes_root=os.path.join(td, "no_vol"),
            website_client=mock_web,
        )
        window.auth_manager = mock_auth
        window.open_event_workspace(proj.id)
        assert window.website_sync_btn.text() == "Upload / Kirim ke Website"

        # Save website form details first (armed before upload)
        saved = db.update_event_website_config(
            project_id=proj.id,
            team_slug="amega",
            team_name="AMEGA",
            venue_name="Eternal Arena",
            match_date="2026-11-25",
            pending_sync=True,
        )
        ext_id = saved.external_match_id
        assert ext_id

        # Upload completes -> auto-triggers POST /api/rotateflow/ingest & shows WebsiteSyncSuccessDialog
        with patch("ui.main_window.UploadCompleteLinksDialog.exec", return_value=True), \
             patch("ui.main_window.WebsiteSyncSuccessDialog.exec", return_value=True) as mock_web_dlg:
            window._start_auto_upload()
            if window.upload_worker:
                window.upload_worker.wait(10000)
            qapp.processEvents()
            if window.website_ingest_worker:
                window.website_ingest_worker.wait(10000)
            qapp.processEvents()
            mock_web_dlg.assert_called_once()

        mock_web.ingest_match.assert_called_once_with(
            team_slug="amega",
            venue_name="Eternal Arena",
            date="2026-11-25",
            slow_motion_url="https://photos.google.com/lr/album/GP_SLOW_WEB",
            goal_moment_url="https://photos.google.com/lr/album/GP_GOAL_WEB",
            external_match_id=ext_id,
            image_url=None,
        )

        # Retrying website config keeps the exact same externalMatchId (idempotent!)
        saved_again = db.update_event_website_config(
            project_id=proj.id,
            team_slug="amega",
            team_name="AMEGA",
            venue_name="Eternal Arena",
            match_date="2026-11-25",
            pending_sync=True,
        )
        assert saved_again.external_match_id == ext_id
        assert saved_again.website_team_url == "http://localhost:3000/teams/amega"

        window.close()
