# ROTATEFLOW — PHASE 4B.3: GOOGLE PHOTOS ALBUM MANAGEMENT REPORT
**Date:** 2026-11-24  
**Project:** RotateFlow (macOS Desktop Video Rotator & Direct Google Photos Staging)  
**Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Status:** Completed & Validated (135/135 Unit & Regression Tests Passing)  

---

## 1. Executive Summary

Phase 4B.3 adds Google Photos **Album Management** to RotateFlow, seamlessly building upon the Phase 4B.2 chunked resumable upload engine. RotateFlow now provides users with complete control over where their rotated videos land in Google Photos:
- **No Album (Library Only):** Direct ingestion into the user's primary Google Photos photostream.
- **Dedicated App-Created Album:** Automatic aggregation into a chosen or newly created album (e.g., *"RotateFlow — Nov 2026"*).
- **In-App Album Creation:** Instant creation of new Google Photos albums directly from the upload modal with duplicate title detection and confirmation.
- **Local Persistence & Sync:** High-speed SQLite caching of app-created albums with explicit refresh capabilities.

### Absolute Safety & Architectural Guarantees Preserved:
- **Zero Google Drive Usage:** All interactions strictly target the Google Photos REST API (`photoslibrary.googleapis.com`).
- **Source Footage Immutability:** Camera files on SD cards or local volumes remain 100% untouched and read-only.
- **Non-Destructive Extension:** Phase 4B.2 upload engine and Phase 3 rotation engine remain intact with zero breaking modifications.
- **Explicit User Confirmation:** Destination album name and video selection are explicitly displayed and confirmed prior to upload initiation.

---

## 2. Google Photos API Constraints & Policy Compliance (Post-March 31, 2025)

The Google Photos Library API underwent major policy and scoping shifts effective March 31, 2025. RotateFlow strictly adheres to these official guidelines:

1. **`photoslibrary.appendonly` Scope:**
   - Authorizes creating albums (`POST /v1/albums`) and uploading media items (`POST /v1/uploads` & `POST /v1/mediaItems:batchCreate`).
   - Ensures RotateFlow cannot modify, delete, or overwrite existing items in the user's library.
2. **App-Created Data Boundary:**
   - Per Google Photos policy, third-party applications **can only access, list, and add media to albums created by the application itself**.
   - RotateFlow **never** claims or attempts to list the user's private personal albums created outside RotateFlow (e.g. family albums created in the Google Photos iOS/Android app).
   - Only albums created via RotateFlow are presented in the destination dropdown.
3. **Atomic Album Insertion:**
   - When an album is selected, its `google_album_id` is passed directly in the root of the `mediaItems.batchCreate` payload (`"albumId": "<id>"`).
   - This ensures media items are registered in the user's library and attached to the target album in a single, atomic server-side operation without redundant network roundtrips.
4. **Dual-Layer Fallback & Cache:**
   - If `GET /v1/albums` encounters permission restrictions (HTTP 403), RotateFlow seamlessly falls back to its local SQLite album database, guaranteeing uninterrupted album selection for the user.

---

## 3. Architecture & Implemented Components

### 3.1 Database & Status Tracking (`storage/models.py` & `storage/database.py`)
- **`AlbumRecord` Dataclass:**
  ```python
  @dataclass
  class AlbumRecord:
      google_album_id: str
      title: str
      id: Optional[int] = None
      product_url: Optional[str] = None
      is_writeable: bool = True
      media_items_count: int = 0
      created_at: str = ...
      updated_at: str = ...
  ```
- **`UploadRecord` Update:** Added `album_id: Optional[str] = None` attribute and SQLite column migration.
- **`albums` SQLite Table:**
  ```sql
  CREATE TABLE IF NOT EXISTS albums (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      google_album_id TEXT UNIQUE NOT NULL,
      title TEXT NOT NULL,
      product_url TEXT,
      is_writeable INTEGER NOT NULL DEFAULT 1,
      media_items_count INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
  );
  CREATE INDEX IF NOT EXISTS idx_albums_google_id ON albums(google_album_id);
  CREATE INDEX IF NOT EXISTS idx_albums_title ON albums(title);
  ```
- **DatabaseManager Methods:**
  - `create_or_update_album(album: AlbumRecord) -> AlbumRecord` (atomic upsert on conflict)
  - `get_album_by_google_id(google_album_id: str) -> Optional[AlbumRecord]`
  - `get_album_by_title(title: str) -> Optional[AlbumRecord]`
  - `get_all_albums() -> List[AlbumRecord]` (sorted alphabetically)
  - `delete_album(google_album_id: str) -> bool`

### 3.2 Album Engine (`core/upload_engine.py`)
- **New Exception Hierarchy:**
  - `AlbumError(UploadError)`: Base exception.
  - `AlbumCreationError(AlbumError)`: Server or API error creating album.
  - `AlbumListError(AlbumError)`: Server or network error listing albums.
  - `AlbumPermissionError(AlbumError)`: 403 Forbidden / insufficient scope.
- **API Client Methods:**
  - `create_album(title: str) -> Dict[str, Any]`:
    - Endpoint: `POST https://photoslibrary.googleapis.com/v1/albums`
    - Validates non-empty title; sends `{"album": {"title": clean_title}}`.
    - Handles HTTP 403 and server errors; returns album metadata.
  - `list_albums(page_size: int = 50) -> List[Dict[str, Any]]`:
    - Endpoint: `GET https://photoslibrary.googleapis.com/v1/albums`
    - Handles pagination via `nextPageToken`.
    - Extracts `id`, `title`, `productUrl`, `mediaItemsCount`.
  - `batch_create_media_items(items, album_id=None)`:
    - Accepts optional `album_id`; if present, injects `"albumId": album_id` into payload.
    - Records `album_id` in returned status dictionary.

### 3.3 Asynchronous Worker Integration (`core/upload_worker.py`)
- `UploadWorker.__init__` accepts `album_id: Optional[str] = None`.
- Initial `UploadRecord` created in SQLite records the target `album_id`.
- Forwards `album_id` to `upload_client.batch_create_media_items`.
- On completion, `db.update_upload_completed` commits `album_id` into SQLite.

### 3.4 User Interface Integration (`ui/upload_dialog.py`)
- **Destination Album Group:**
  - Added dedicated target album control panel above video queue.
  - `QComboBox` offering:
    1. `"No album (Google Photos Library only)"` (Default)
    2. Cached RotateFlow albums (e.g., `📁 Vacation 2026 (5 items)`)
    3. `"➕ Create New Album..."`
  - `➕ Create Album` button triggering modal title input.
  - `🔄 Refresh` button syncing accessible albums from Google Photos API.
- **Duplicate Title Detection:**
  - Before creating an album, checks SQLite for existing albums with matching title.
  - If found, prompts user whether to use existing album or create a new duplicate.
- **Confirmation Display:**
  - The manual confirmation prompt explicitly states the target destination (e.g., `Destination: Album 'Tokyo Trip 2026'`).
- **UI State Locking:**
  - Disables album controls during active upload, preventing concurrent destination mutations.

---

## 4. Test Suite & Verification Results

### 4.1 Dedicated Album Tests (`tests/test_album_management.py`)
14 comprehensive unit tests verifying album operations with 100% mocked HTTP:
1. `test_create_and_retrieve_album`: Validates SQLite album storage and retrieval by ID and title.
2. `test_upsert_album_updates_existing`: Validates conflict handling and update of media count and title.
3. `test_get_all_albums_ordering`: Validates alphabetical sorting of albums.
4. `test_delete_album`: Validates removal of local album record.
5. `test_create_album_success`: Validates `POST /v1/albums` request payload and response parsing.
6. `test_create_album_empty_title_raises_value_error`: Validates empty/whitespace title rejection.
7. `test_create_album_permission_denied_403`: Validates `AlbumPermissionError` on 403 response.
8. `test_create_album_api_error_raises_album_creation_error`: Validates retry exhaustion and error wrapping.
9. `test_list_albums_success`: Validates `GET /v1/albums` parsing and item count extraction.
10. `test_list_albums_pagination`: Validates multi-page token traversal across consecutive pages.
11. `test_list_albums_permission_denied_403`: Validates permission error handling during listing.
12. `test_batch_create_with_album_id`: Validates inclusion of `"albumId"` in `mediaItems:batchCreate` payload.
13. `test_batch_create_without_album_id`: Validates omission of `"albumId"` when uploading without album.
14. `test_worker_uploads_directly_to_album`: End-to-end `UploadWorker` flow uploading directly to album and updating SQLite.

### 4.2 Application UI Tests (`tests/test_application.py`)
14 tests covering GUI lifecycle, dropdown options, and user interaction:
- `test_upload_selection_dialog_lifecycle`: Validates dropdown presence, default "No album" selection, and action button bindings.
- `test_upload_dialog_create_and_select_album`: Mocks user title input and verifies album creation and automatic combo selection.
- `test_upload_dialog_duplicate_album_uses_existing`: Mocks duplicate title prompt and verifies selection of existing album without duplicate creation.

### 4.3 Full Project Regression Test Suite
All 135 tests across the entire RotateFlow repository pass with zero failures and zero regressions:
```
============================= test session starts ==============================
platform darwin -- Python 3.9.6, pytest-8.4.2, pluggy-1.6.0
rootdir: /Users/filius/TOOLS VG/RotateFlow
collecting ... collected 135 items

tests/test_album_management.py ..............                            [ 10%]
tests/test_application.py ..............                                 [ 20%]
tests/test_auth_manager.py ..................                            [ 34%]
tests/test_database.py ......                                            [ 38%]
tests/test_file_validation.py .....                                      [ 42%]
tests/test_metadata_extractor.py ...............                         [ 53%]
tests/test_phase2_integration.py ....                                    [ 56%]
tests/test_real_camera_compatibility.py .......                          [ 61%]
tests/test_rotation_engine.py .................                          [ 74%]
tests/test_staging_engine.py ............                                [ 82%]
tests/test_upload_engine.py .......................                      [100%]

============================= 135 passed in 9.68s ==============================
```

---

## 5. Manual Verification Guide

To test album creation and uploads with your own Google Photos account:

1. **Launch RotateFlow:**
   - Double-click `RotateFlow.app` in Finder, or execute:
     ```bash
     cd "/Users/filius/TOOLS VG/RotateFlow" && ./run.command
     ```
2. **Verify Google Photos Connection:**
   - Ensure the header displays `☁️ Google Photos: Connected`.
3. **Stage and Rotate Videos:**
   - Drag and drop camera video files into the drop zone.
   - Click **Rotate 90° CCW** to generate verified rotated outputs.
4. **Select Target Album:**
   - Click **Upload to Google Photos** to open the upload selection dialog.
   - Under **Destination Album**:
     - To upload directly to the photostream: Leave as *"No album (Google Photos Library only)"*.
     - To create a new album: Click **➕ Create Album**, enter a title (e.g. *"Test Album 1"*), and click OK.
     - To sync previously created albums: Click **🔄 Refresh**.
5. **Confirm and Upload:**
   - Check the videos you want to upload.
   - Click **Upload to Google Photos**.
   - Note the destination album clearly indicated in the confirmation message.
   - Click **Yes**; observe live byte streaming and batch progress.
   - Upon completion, open [Google Photos](https://photos.google.com/albums) in your browser to verify that the video appears inside the created album.
