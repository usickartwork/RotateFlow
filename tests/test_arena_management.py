"""Unit and UI tests for saved Mini Soccer Arena presets catalog."""
import os
import tempfile
from unittest.mock import MagicMock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from storage.database import DatabaseManager
from storage.models import ArenaRecord, EventProject
from ui.arena_dialog import AddArenaDialog, ManageArenasDialog
from ui.album_hub import CreateDualAlbumDialog, AlbumHubWidget
from ui.website_sync_dialog import WebsiteSyncDialog
from core.minisoccer_docs import MiniSoccerDocsClient, MiniSoccerDocsConfig, TeamOption, resolve_venue_image_url


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


@pytest.fixture
def temp_db():
    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "test_arenas.db")
        db = DatabaseManager(db_path)
        yield db


def test_arena_database_crud(temp_db):
    # 1. Initially empty
    assert len(temp_db.get_all_arenas()) == 0

    # 2. Create Arena with city
    arena1 = temp_db.save_arena("Eternal Arena", "https://example.com/cover.jpg", city="Surabaya")
    assert arena1.id is not None
    assert arena1.name == "Eternal Arena"
    assert arena1.city == "Surabaya"
    assert arena1.slug == "eternal-arena"
    assert arena1.image_url == "https://example.com/cover.jpg"

    # 3. Create second Arena without city
    arena2 = temp_db.save_arena("Grand Mini Soccer", "/path/to/local_cover.png")
    assert arena2.id is not None
    assert arena2.name == "Grand Mini Soccer"
    assert arena2.city is None
    assert arena2.slug == "grand-mini-soccer"

    # 4. List sorted alphabetically
    arenas = temp_db.get_all_arenas()
    assert len(arenas) == 2
    assert arenas[0].name == "Eternal Arena"
    assert arenas[1].name == "Grand Mini Soccer"

    # 5. Fetch by ID and Name
    fetched = temp_db.get_arena_by_id(arena1.id)
    assert fetched is not None
    assert fetched.name == "Eternal Arena"
    assert fetched.city == "Surabaya"

    fetched_by_name = temp_db.get_arena_by_name("eternal arena")
    assert fetched_by_name is not None
    assert fetched_by_name.id == arena1.id

    # 6. Update existing arena
    updated = temp_db.save_arena("Eternal Arena New Name", "https://new.com/img.png", city="Jakarta", arena_id=arena1.id)
    assert updated.name == "Eternal Arena New Name"
    assert updated.city == "Jakarta"
    assert updated.image_url == "https://new.com/img.png"

    # 7. Delete arena
    assert temp_db.delete_arena(arena1.id) is True
    assert len(temp_db.get_all_arenas()) == 1
    assert temp_db.get_all_arenas()[0].name == "Grand Mini Soccer"


def test_add_arena_dialog(qapp, temp_db):
    dlg = AddArenaDialog(db=temp_db)
    dlg.name_input.setText("Galaxy Arena")
    dlg.city_input.setText("Bandung")
    dlg.photo_input.setText("https://galaxy.com/photo.jpg")
    dlg._on_save()

    assert dlg.result() == QDialog.Accepted
    saved = temp_db.get_arena_by_name("Galaxy Arena")
    assert saved is not None
    assert saved.city == "Bandung"
    assert saved.image_url == "https://galaxy.com/photo.jpg"


def test_manage_arenas_dialog_sync(qapp, temp_db):
    temp_db.save_arena("Arena A", "https://img.com/a.jpg", city="Jakarta")
    temp_db.save_arena("Arena B", None, city="Surabaya")

    mock_client = MagicMock(spec=MiniSoccerDocsClient)
    mock_client.sync_venues.return_value = {"ok": True, "count": 2}

    dlg = ManageArenasDialog(db=temp_db, website_client=mock_client)
    assert dlg.table.rowCount() == 2
    assert dlg.table.item(0, 0).text() == "Arena A"
    assert dlg.table.item(0, 1).text() == "Jakarta"
    assert dlg.table.item(1, 0).text() == "Arena B"
    assert dlg.table.item(1, 1).text() == "Surabaya"

    # Trigger sync manually (mocking QMessageBox so popup doesn't block offscreen test)
    with patch.object(QMessageBox, "information") as mock_info:
        dlg._on_sync_to_website()
        if dlg._sync_worker:
            dlg._sync_worker.wait(2000)
        qapp.processEvents()
        mock_info.assert_called_once()
    dlg.close()

    mock_client.sync_venues.assert_called_once()
    called_venues = mock_client.sync_venues.call_args[1]["venues"]
    assert len(called_venues) == 2
    assert called_venues[0]["id"] == "arena-a"
    assert called_venues[0]["name"] == "Arena A"
    assert called_venues[0]["city"] == "Jakarta"
    assert called_venues[0]["imageUrl"] == "https://img.com/a.jpg"


def test_create_dual_album_dialog_arena_dropdown(qapp, temp_db):
    temp_db.save_arena("Viva Mini Soccer", "https://img.com/viva.jpg")
    temp_db.save_arena("Champions Court", None)

    dlg = CreateDualAlbumDialog(db=temp_db)
    # Combo should have placeholder + 2 arenas
    assert dlg.arena_combo.count() == 3
    assert dlg.arena_combo.itemText(1) == "Champions Court"
    assert dlg.arena_combo.itemText(2) == "Viva Mini Soccer"

    # Select "Viva Mini Soccer" -> should immediately set venue_input
    dlg.arena_combo.setCurrentIndex(2)
    assert dlg.venue_input.text() == "Viva Mini Soccer"

    dlg.team_input.setText("Garuda FC")
    venue, team = dlg.values()
    assert venue == "Viva Mini Soccer"
    assert team == "Garuda FC"
    dlg.close()


def test_website_sync_dialog_arena_dropdown(qapp, temp_db):
    temp_db.save_arena("Viva Mini Soccer", "https://img.com/viva.jpg")

    mock_client = MagicMock(spec=MiniSoccerDocsClient)
    mock_client.fetch_teams.return_value = [
        TeamOption(slug="garuda-fc", name="Garuda FC"),
    ]
    mock_client.sync_venues.return_value = {"ok": True}

    proj = EventProject(
        venue_name="Temporary Venue",
        team_name="Garuda FC",
        slowmo_album_id=1,
        goal_album_id=2,
    )

    dlg = WebsiteSyncDialog(project=proj, website_client=mock_client, db=temp_db)
    if dlg._fetch_worker:
        dlg._fetch_worker.wait(3000)
    if dlg._venues_worker:
        dlg._venues_worker.wait(3000)
    qapp.processEvents()

    # Sync venues should have been triggered automatically on open
    mock_client.sync_venues.assert_called_once()
    assert mock_client.sync_venues.call_args[1]["mode"] == "replace"
    assert mock_client.sync_venues.call_args[1]["venues"][0]["name"] == "Viva Mini Soccer"

    # Combo should have placeholder + 1 arena
    assert dlg.arena_combo.count() == 2
    assert dlg.arena_combo.itemText(1) == "Viva Mini Soccer"

    # Select "Viva Mini Soccer" -> should immediately set venue_input and auto-populate image_url_input
    dlg.arena_combo.setCurrentIndex(1)
    assert dlg.venue_input.text() == "Viva Mini Soccer"
    assert dlg.image_url_input.text() == "https://img.com/viva.jpg"
    dlg.close()


def test_sync_venues_client_and_local_image_data_url():
    with tempfile.TemporaryDirectory() as td:
        img_path = os.path.join(td, "arena.jpg")
        with open(img_path, "wb") as f:
            f.write(b"\xff\xd8\xff\xe0testjpeg")

        data_url = resolve_venue_image_url(img_path)
        assert data_url is not None
        assert data_url.startswith("data:image/jpeg;base64,")

    mock_session = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"ok": True, "synced": 1}
    mock_session.post.return_value = mock_resp

    cfg = MiniSoccerDocsConfig(base_url="http://localhost:3000", secret="secret_xyz")
    client = MiniSoccerDocsClient(config=cfg, session=mock_session)

    venues_payload = [
        {
            "id": "eternal-arena",
            "name": "Eternal Arena",
            "city": "Surabaya",
            "imageUrl": "https://example.com/arena.jpg",
        }
    ]
    res = client.sync_venues(venues=venues_payload, mode="replace")
    assert res["ok"] is True
    mock_session.post.assert_called_once_with(
        "http://localhost:3000/api/rotateflow/venues",
        headers={
            "X-RotateFlow-Secret": "secret_xyz",
            "Content-Type": "application/json",
        },
        json={
            "mode": "replace",
            "venues": venues_payload,
        },
        timeout=15.0,
    )
