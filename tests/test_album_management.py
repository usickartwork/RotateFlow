"""Automated Unit Tests for Google Photos Album Management and Shareable Links (RotateFlow Phase 4B.3 & 4B.3.1).

Ensures 100% mock-based testing with ZERO external network calls and ZERO modification
to source camera video files.
"""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests
import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QGuiApplication, QDesktopServices

from storage.database import DatabaseManager
from storage.models import Job, JobStatus, UploadRecord, UploadStatus, AlbumRecord
from core.rotation_engine import RotationEngine
from core.auth_manager import GoogleAuthManager
from core.upload_engine import (
    GooglePhotosUploadClient,
    UploadError,
    UploadCancelledError,
    MediaItemCreationError,
    AlbumError,
    AlbumCreationError,
    AlbumListError,
    AlbumPermissionError,
    AlbumShareError,
    validate_google_photos_url,
)
from core.upload_worker import UploadWorker
from ui.upload_dialog import AlbumCreatedSuccessDialog, UploadSelectionDialog


def get_qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestGooglePhotosUrlValidation(unittest.TestCase):
    """Validate strict security and domain checks for Google Photos URLs."""

    def test_valid_photos_google_com_url(self):
        self.assertTrue(validate_google_photos_url("https://photos.google.com/album/AF1QipNxyz123"))

    def test_valid_photos_app_goo_gl_url(self):
        self.assertTrue(validate_google_photos_url("https://photos.app.goo.gl/9zXQAbcDeFg"))

    def test_valid_goo_gl_shortlink(self):
        self.assertTrue(validate_google_photos_url("https://goo.gl/photos/1234567"))

    def test_reject_insecure_http(self):
        self.assertFalse(validate_google_photos_url("http://photos.google.com/album/123"))

    def test_reject_external_domain(self):
        self.assertFalse(validate_google_photos_url("https://malicious-site.com/photos.google.com/123"))
        self.assertFalse(validate_google_photos_url("https://drive.google.com/drive/folders/123"))

    def test_reject_empty_path(self):
        self.assertFalse(validate_google_photos_url("https://photos.google.com"))
        self.assertFalse(validate_google_photos_url("https://photos.google.com/"))

    def test_reject_invalid_or_none(self):
        self.assertFalse(validate_google_photos_url(None))
        self.assertFalse(validate_google_photos_url(""))
        self.assertFalse(validate_google_photos_url("   "))
        self.assertFalse(validate_google_photos_url("ALBUM_ID_ONLY"))
        self.assertFalse(validate_google_photos_url("javascript:alert(1)"))


class TestAlbumDatabaseOperations(unittest.TestCase):
    """Test SQLite persistence for albums created via RotateFlow."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test_albums.db")
        self.db = DatabaseManager(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_create_and_retrieve_album(self):
        album = AlbumRecord(
            google_album_id="ALBUM_ABC_123",
            title="Tokyo Trip 2026",
            product_url="https://photos.google.com/album/123",
            shareable_url="https://photos.app.goo.gl/share123",
            is_writeable=True,
            media_items_count=5,
        )
        saved = self.db.create_or_update_album(album)
        self.assertIsNotNone(saved.id)

        # Retrieve by Google ID
        by_id = self.db.get_album_by_google_id("ALBUM_ABC_123")
        self.assertIsNotNone(by_id)
        self.assertEqual(by_id.title, "Tokyo Trip 2026")
        self.assertEqual(by_id.shareable_url, "https://photos.app.goo.gl/share123")
        self.assertEqual(by_id.media_items_count, 5)

        # Retrieve by Title
        by_title = self.db.get_album_by_title("Tokyo Trip 2026")
        self.assertIsNotNone(by_title)
        self.assertEqual(by_title.google_album_id, "ALBUM_ABC_123")

    def test_upsert_album_preserves_shareable_url(self):
        album = AlbumRecord(
            google_album_id="ALBUM_ABC_123",
            title="Old Title",
            shareable_url="https://photos.app.goo.gl/initial",
            media_items_count=0,
        )
        self.db.create_or_update_album(album)

        # Update without shareable_url (should not overwrite existing with None)
        updated_album = AlbumRecord(
            google_album_id="ALBUM_ABC_123",
            title="New Title",
            shareable_url=None,
            media_items_count=10,
        )
        self.db.create_or_update_album(updated_album)

        saved = self.db.get_album_by_google_id("ALBUM_ABC_123")
        self.assertEqual(saved.title, "New Title")
        self.assertEqual(saved.shareable_url, "https://photos.app.goo.gl/initial")
        self.assertEqual(saved.media_items_count, 10)

    def test_get_all_albums_ordering(self):
        self.db.create_or_update_album(AlbumRecord("ID_Z", "Zebra Album"))
        self.db.create_or_update_album(AlbumRecord("ID_A", "Apple Album"))
        self.db.create_or_update_album(AlbumRecord("ID_M", "Mango Album"))

        albums = self.db.get_all_albums()
        self.assertEqual(len(albums), 3)
        self.assertEqual([a.title for a in albums], ["Apple Album", "Mango Album", "Zebra Album"])

    def test_delete_album(self):
        self.db.create_or_update_album(AlbumRecord("ID_DEL", "To Delete"))
        self.assertIsNotNone(self.db.get_album_by_google_id("ID_DEL"))

        deleted = self.db.delete_album("ID_DEL")
        self.assertTrue(deleted)
        self.assertIsNone(self.db.get_album_by_google_id("ID_DEL"))


class TestGooglePhotosUploadClientAlbums(unittest.TestCase):
    """Test album API client methods with mocked requests."""

    def setUp(self):
        self.auth_manager = MagicMock(spec=GoogleAuthManager)
        self.auth_manager.get_valid_access_token.return_value = "mock_token"
        self.session = MagicMock(spec=requests.Session)
        self.client = GooglePhotosUploadClient(
            auth_manager=self.auth_manager,
            session=self.session,
        )

    def test_create_album_with_shareable_url(self):
        # First call: create album response
        create_resp = MagicMock(spec=requests.Response)
        create_resp.status_code = 200
        create_resp.json.return_value = {
            "id": "ALBUM_ID_999",
            "title": "RotateFlow Showcase",
            "productUrl": "https://photos.google.com/album/999",
            "isWriteable": True,
            "shareInfo": {
                "shareableUrl": "https://photos.app.goo.gl/share999",
            },
        }
        # Second call: share album response
        share_resp = MagicMock(spec=requests.Response)
        share_resp.status_code = 200
        share_resp.json.return_value = {
            "shareInfo": {
                "shareableUrl": "https://photos.app.goo.gl/share999",
                "shareToken": "token123",
            }
        }
        self.session.request.side_effect = [create_resp, share_resp]

        result = self.client.create_album("RotateFlow Showcase")
        self.assertEqual(result["id"], "ALBUM_ID_999")
        self.assertEqual(result["title"], "RotateFlow Showcase")
        self.assertEqual(result["productUrl"], "https://photos.google.com/album/999")
        self.assertEqual(result["shareableUrl"], "https://photos.app.goo.gl/share999")

    def test_create_album_without_shareable_url(self):
        # First call: create album (no shareInfo)
        create_resp = MagicMock(spec=requests.Response)
        create_resp.status_code = 200
        create_resp.json.return_value = {
            "id": "ALBUM_PRIVATE_111",
            "title": "Private Vacation",
            "productUrl": "https://photos.google.com/album/111",
            "isWriteable": True,
        }
        # Second call: share album returns a valid shareable URL
        share_resp = MagicMock(spec=requests.Response)
        share_resp.status_code = 200
        share_resp.json.return_value = {
            "shareInfo": {
                "shareableUrl": "https://photos.app.goo.gl/shared111",
                "shareToken": "token111",
            }
        }
        self.session.request.side_effect = [create_resp, share_resp]

        result = self.client.create_album("Private Vacation")
        self.assertEqual(result["id"], "ALBUM_PRIVATE_111")
        self.assertEqual(result["title"], "Private Vacation")
        self.assertEqual(result["productUrl"], "https://photos.google.com/album/111")
        # Now shareableUrl is populated from the share_album call
        self.assertEqual(result["shareableUrl"], "https://photos.app.goo.gl/shared111")

    def test_create_album_filters_invalid_shareable_url(self):
        # First call: create album with malicious shareInfo
        create_resp = MagicMock(spec=requests.Response)
        create_resp.status_code = 200
        create_resp.json.return_value = {
            "id": "ALBUM_ID_MALICIOUS",
            "title": "Malicious Album",
            "productUrl": "https://photos.google.com/album/safe",
            "shareInfo": {
                "shareableUrl": "https://evil.attacker.com/steal-token",
            },
        }
        # Second call: share album also returns malicious URL
        share_resp = MagicMock(spec=requests.Response)
        share_resp.status_code = 200
        share_resp.json.return_value = {
            "shareInfo": {
                "shareableUrl": "https://evil.attacker.com/steal-token",
                "shareToken": "evil",
            }
        }
        self.session.request.side_effect = [create_resp, share_resp]

        result = self.client.create_album("Malicious Album")
        self.assertEqual(result["id"], "ALBUM_ID_MALICIOUS")
        self.assertEqual(result["productUrl"], "https://photos.google.com/album/safe")
        # Insecure or external domain must be rejected and filtered to None
        self.assertIsNone(result["shareableUrl"])

    def test_create_album_empty_title_raises_value_error(self):
        with self.assertRaises(ValueError):
            self.client.create_album("   ")

    def test_create_album_permission_denied_403(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 403
        mock_resp.text = "Permission denied: Insufficient OAuth scope"
        self.session.request.return_value = mock_resp

        with self.assertRaises(AlbumPermissionError):
            self.client.create_album("New Album")

    def test_create_album_api_error_raises_album_creation_error(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 500
        mock_resp.text = "Internal server error"
        self.session.request.return_value = mock_resp

        with patch("time.sleep", return_value=None):
            with self.assertRaises(AlbumCreationError):
                self.client.create_album("New Album")

    def test_share_album_success(self):
        """Test share_album returns shareableUrl."""
        share_resp = MagicMock(spec=requests.Response)
        share_resp.status_code = 200
        share_resp.json.return_value = {
            "shareInfo": {
                "shareableUrl": "https://photos.app.goo.gl/shared123",
                "shareToken": "tok_abc",
            }
        }
        self.session.request.return_value = share_resp

        result = self.client.share_album("ALBUM_ID_123")
        self.assertEqual(result["shareableUrl"], "https://photos.app.goo.gl/shared123")
        self.assertEqual(result["shareToken"], "tok_abc")

    def test_share_album_403_raises_permission_error(self):
        """Test share_album raises AlbumPermissionError on 403."""
        share_resp = MagicMock(spec=requests.Response)
        share_resp.status_code = 403
        share_resp.text = "Insufficient scope"
        self.session.request.return_value = share_resp

        with self.assertRaises(AlbumPermissionError):
            self.client.share_album("ALBUM_ID_123")

    def test_create_album_share_fails_gracefully(self):
        """When share_album fails, create_album still returns productUrl (no crash)."""
        create_resp = MagicMock(spec=requests.Response)
        create_resp.status_code = 200
        create_resp.json.return_value = {
            "id": "ALBUM_FALLBACK",
            "title": "Fallback Album",
            "productUrl": "https://photos.google.com/album/fallback",
            "isWriteable": True,
        }
        # Second call: share fails with 500
        share_resp = MagicMock(spec=requests.Response)
        share_resp.status_code = 500
        share_resp.text = "Internal error"
        self.session.request.side_effect = [create_resp, share_resp]

        with patch("time.sleep", return_value=None):
            result = self.client.create_album("Fallback Album")
        self.assertEqual(result["id"], "ALBUM_FALLBACK")
        self.assertEqual(result["productUrl"], "https://photos.google.com/album/fallback")
        # shareableUrl should be None since share failed gracefully
        self.assertIsNone(result["shareableUrl"])

    def test_list_albums_success(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "albums": [
                {
                    "id": "ALBUM_1",
                    "title": "Vacation 2026",
                    "productUrl": "https://photos.google.com/album/1",
                    "shareInfo": {"shareableUrl": "https://photos.app.goo.gl/vac2026"},
                    "isWriteable": True,
                    "mediaItemsCount": "12",
                },
                {
                    "id": "ALBUM_2",
                    "title": "RotateFlow Nov",
                    "productUrl": "https://photos.google.com/album/2",
                    "isWriteable": True,
                    "mediaItemsCount": "3",
                },
            ]
        }
        self.session.request.return_value = mock_resp

        albums = self.client.list_albums(page_size=50)
        self.assertEqual(len(albums), 2)
        self.assertEqual(albums[0]["title"], "Vacation 2026")
        self.assertEqual(albums[0]["shareableUrl"], "https://photos.app.goo.gl/vac2026")
        self.assertEqual(albums[1]["title"], "RotateFlow Nov")
        self.assertIsNone(albums[1]["shareableUrl"])

    def test_list_albums_pagination(self):
        resp_page1 = MagicMock(spec=requests.Response)
        resp_page1.status_code = 200
        resp_page1.json.return_value = {
            "albums": [{"id": "A1", "title": "Page 1 Album"}],
            "nextPageToken": "TOKEN_PAGE_2",
        }

        resp_page2 = MagicMock(spec=requests.Response)
        resp_page2.status_code = 200
        resp_page2.json.return_value = {
            "albums": [{"id": "A2", "title": "Page 2 Album"}],
        }

        self.session.request.side_effect = [resp_page1, resp_page2]

        albums = self.client.list_albums()
        self.assertEqual(len(albums), 2)
        self.assertEqual(albums[0]["id"], "A1")
        self.assertEqual(albums[1]["id"], "A2")
        self.assertEqual(self.session.request.call_count, 2)

    def test_list_albums_permission_denied_403(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 403
        mock_resp.text = "Permission denied: restricted endpoint"
        self.session.request.return_value = mock_resp

        with self.assertRaises(AlbumPermissionError):
            self.client.list_albums()

    def test_batch_create_with_album_id(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "newMediaItemResults": [
                {
                    "uploadToken": "token_abc",
                    "status": {"message": "Success"},
                    "mediaItem": {
                        "id": "MEDIA_ITEM_777",
                        "productUrl": "https://photos.google.com/media/777",
                    },
                }
            ]
        }
        self.session.request.return_value = mock_resp

        results = self.client.batch_create_media_items(
            items=[{"fileName": "vid.mp4", "uploadToken": "token_abc"}],
            album_id="TARGET_ALBUM_456",
        )

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["success"])
        self.assertEqual(results[0]["media_item_id"], "MEDIA_ITEM_777")
        self.assertEqual(results[0]["album_id"], "TARGET_ALBUM_456")

        call_kwargs = self.session.request.call_args[1]
        payload = json.loads(call_kwargs["data"])
        self.assertEqual(payload["albumId"], "TARGET_ALBUM_456")

    def test_batch_create_without_album_id(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "newMediaItemResults": [
                {
                    "uploadToken": "token_abc",
                    "status": {"message": "Success"},
                    "mediaItem": {
                        "id": "MEDIA_ITEM_888",
                        "productUrl": "https://photos.google.com/media/888",
                    },
                }
            ]
        }
        self.session.request.return_value = mock_resp

        results = self.client.batch_create_media_items(
            items=[{"fileName": "vid.mp4", "uploadToken": "token_abc"}],
            album_id=None,
        )

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["success"])
        self.assertIsNone(results[0]["album_id"])

        call_kwargs = self.session.request.call_args[1]
        payload = json.loads(call_kwargs["data"])
        self.assertNotIn("albumId", payload)


class TestUploadWorkerWithAlbum(unittest.TestCase):
    """Test UploadWorker passing album_id to batchCreate and recording in SQLite."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test.db")
        self.db = DatabaseManager(self.db_path)
        self.workspace_dir = os.path.join(self.temp_dir, "workspace")
        self.processed_dir = RotationEngine.get_processed_directory(self.workspace_dir)
        os.makedirs(self.processed_dir, exist_ok=True)

        self.processed_video = os.path.join(self.processed_dir, "rotated.mp4")
        self.processed_content = b"ROTATED_VIDEO_DATA_FOR_ALBUM"
        with open(self.processed_video, "wb") as f:
            f.write(self.processed_content)
        self.processed_hash = hashlib.sha256(self.processed_content).hexdigest()

        self.job = Job(
            original_filename="rotated.mp4",
            source_path="/tmp/source.mp4",
            file_size=len(self.processed_content),
            file_extension=".mp4",
            status=JobStatus.COMPLETED,
            processed_path=self.processed_video,
            processed_hash=self.processed_hash,
        )
        self.job_id = self.db.insert_job(self.job).id

        self.auth_manager = MagicMock(spec=GoogleAuthManager)
        self.mock_client = MagicMock(spec=GooglePhotosUploadClient)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_worker_uploads_directly_to_album(self):
        self.mock_client.start_resumable_session.return_value = ("https://session-url", 262144)
        self.mock_client.upload_chunks.return_value = "token_album_xyz"
        self.mock_client.batch_create_media_items.return_value = [
            {
                "success": True,
                "media_item_id": "ITEM_ALBUM_123",
                "product_url": "https://photos.google.com/item/123",
                "album_id": "TARGET_ALBUM_999",
            }
        ]

        worker = UploadWorker(
            db=self.db,
            auth_manager=self.auth_manager,
            workspace_root=self.workspace_dir,
            job_ids=[self.job_id],
            album_id="TARGET_ALBUM_999",
            upload_client=self.mock_client,
        )

        finished_signals = []
        worker.upload_finished.connect(lambda jid, succ, msg: finished_signals.append((succ, msg)))

        worker.run()

        self.assertEqual(len(finished_signals), 1)
        self.assertTrue(finished_signals[0][0])

        self.mock_client.batch_create_media_items.assert_called_once()
        call_kwargs = self.mock_client.batch_create_media_items.call_args[1]
        self.assertEqual(call_kwargs["album_id"], "TARGET_ALBUM_999")

        upload_rec = self.db.get_upload_by_job_id(self.job_id)
        self.assertIsNotNone(upload_rec)
        self.assertEqual(upload_rec.status, UploadStatus.COMPLETED)
        self.assertEqual(upload_rec.media_item_id, "ITEM_ALBUM_123")
        self.assertEqual(upload_rec.album_id, "TARGET_ALBUM_999")


class TestAlbumCreatedSuccessDialog(unittest.TestCase):
    """Test AlbumCreatedSuccessDialog copy and open actions."""

    def setUp(self):
        self.app = get_qapp()

    def test_dialog_with_shareable_url(self):
        dialog = AlbumCreatedSuccessDialog(
            album_title="Kyoto 2026",
            shareable_url="https://photos.app.goo.gl/kyoto123",
            product_url="https://photos.google.com/album/kyoto123",
        )
        self.assertEqual(dialog.url_edit.text(), "https://photos.app.goo.gl/kyoto123")
        self.assertTrue(dialog.btn_copy.isEnabled())
        self.assertTrue(dialog.btn_open.isEnabled())

        # Test copy action
        dialog._copy_link()
        clipboard_text = QGuiApplication.clipboard().text()
        self.assertEqual(clipboard_text, "https://photos.app.goo.gl/kyoto123")
        self.assertEqual(dialog.btn_copy.text(), "Copied!")

        # Test open action
        with patch.object(QDesktopServices, "openUrl", return_value=True) as mock_open:
            dialog._open_url()
            mock_open.assert_called_once()

        dialog.close()

    def test_dialog_without_shareable_url(self):
        dialog = AlbumCreatedSuccessDialog(
            album_title="Private Album",
            shareable_url=None,
            product_url="https://photos.google.com/album/priv123",
        )
        # Should display productUrl when shareable_url is unavailable
        self.assertEqual(dialog.url_edit.text(), "https://photos.google.com/album/priv123")
        self.assertTrue(dialog.btn_copy.isEnabled())
        self.assertTrue(dialog.btn_open.isEnabled())

        # Copy copies productUrl
        dialog._copy_link()
        self.assertEqual(QGuiApplication.clipboard().text(), "https://photos.google.com/album/priv123")

        dialog.close()

    def test_dialog_without_any_urls(self):
        dialog = AlbumCreatedSuccessDialog(
            album_title="No URL Album",
            shareable_url=None,
            product_url=None,
        )
        self.assertFalse(hasattr(dialog, "url_edit"))
        self.assertFalse(dialog.btn_copy.isEnabled())
        self.assertFalse(dialog.btn_open.isEnabled())
        dialog.close()


class TestUploadSelectionDialogAlbumActions(unittest.TestCase):
    """Test copy and open album actions directly from destination dropdown in UploadSelectionDialog."""

    def setUp(self):
        self.app = get_qapp()
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test.db")
        self.db = DatabaseManager(self.db_path)
        self.workspace_dir = os.path.join(self.temp_dir, "workspace")

        self.mock_auth = MagicMock(spec=GoogleAuthManager)
        self.mock_auth.is_connected.return_value = True

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_action_buttons_toggle_with_selection(self):
        # Insert album with valid URL
        self.db.create_or_update_album(AlbumRecord(
            google_album_id="ALB_TEST",
            title="Autumn Park",
            shareable_url="https://photos.app.goo.gl/autumn",
        ))

        dialog = UploadSelectionDialog(
            db=self.db,
            auth_manager=self.mock_auth,
            workspace_root=self.workspace_dir,
        )

        # Default is "No album" -> buttons disabled
        self.assertFalse(dialog.btn_copy_album_link.isEnabled())
        self.assertFalse(dialog.btn_open_album.isEnabled())

        # Select Autumn Park
        dialog._select_album_by_id("ALB_TEST")
        self.assertTrue(dialog.btn_copy_album_link.isEnabled())
        self.assertTrue(dialog.btn_open_album.isEnabled())

        # Test Copy Link action
        with patch("PySide6.QtWidgets.QMessageBox.information") as mock_info:
            dialog._on_copy_selected_album_link()
            self.assertEqual(QGuiApplication.clipboard().text(), "https://photos.app.goo.gl/autumn")
            mock_info.assert_called_once()

        # Test Open Album action
        with patch.object(QDesktopServices, "openUrl", return_value=True) as mock_open:
            dialog._on_open_selected_album()
            mock_open.assert_called_once()

        # Select "No album" again -> buttons disabled
        dialog.album_combo.setCurrentIndex(0)
        self.assertFalse(dialog.btn_copy_album_link.isEnabled())
        self.assertFalse(dialog.btn_open_album.isEnabled())

        dialog.close()


if __name__ == "__main__":
    unittest.main()
