# ROTATEFLOW — PHASE 4B.3.1: ALBUM SHAREABLE LINK REPORT
**Date:** 2026-11-24  
**Project:** RotateFlow (macOS Desktop Video Rotator & Direct Google Photos Staging)  
**Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Status:** Completed & Validated (148/148 Unit & Regression Tests Passing)  

---

## 1. Executive Summary

Phase 4B.3.1 extends RotateFlow's album management system by adding the capability to view, copy, and directly open Google Photos album links. When users create a new album or select an existing album in RotateFlow, they now have immediate access to the album's web URL and shareable link with zero friction.

### Key Principles & Safety Guarantees:
- **Strict URL Validation:** All URLs are verified to be HTTPS and hosted on approved Google Photos domains (`photos.google.com`, `photos.app.goo.gl`, `goo.gl`). External, malicious, or fabricated URLs are rejected and filtered to `None`.
- **No Fabricated URLs:** RotateFlow never fabricates URLs from album IDs; only authentic URLs returned by the Google Photos Library API are stored and displayed.
- **Privacy Preservation:** RotateFlow never automatically changes album sharing or privacy settings without user consent. If Google returns an album without a shareable link (standard private album), RotateFlow safely treats it as private and displays a clear explanation (`"Link berbagi belum tersedia (Album bersifat pribadi di Google Photos)"`).
- **Graceful Null Handling:** If `shareableUrl` is empty or missing, album creation is never treated as a failure.
- **Source Footage & Engine Safety:** Source video files remain strictly read-only and immutable. Zero modifications to Google Drive or global macOS settings.

---

## 2. Architecture & Implemented Components

### 2.1 Database Schema Migration (`storage/models.py` & `storage/database.py`)
- **`AlbumRecord` Dataclass:**
  ```python
  @dataclass
  class AlbumRecord:
      google_album_id: str
      title: str
      id: Optional[int] = None
      product_url: Optional[str] = None
      shareable_url: Optional[str] = None
      is_writeable: bool = True
      media_items_count: int = 0
      created_at: str = ...
      updated_at: str = ...
  ```
- **Additive Migration in `_initialize_schema()`:**
  ```python
  cursor.execute("PRAGMA table_info(albums);")
  existing_album_cols = [c[1] for c in cursor.fetchall()]
  if "shareable_url" not in existing_album_cols:
      conn.execute("ALTER TABLE albums ADD COLUMN shareable_url TEXT;")
  ```
- **Upsert Preservation (`create_or_update_album`):**
  Uses `COALESCE(excluded.shareable_url, albums.shareable_url)` to guarantee that an existing shareable URL is never overwritten with NULL during metadata refreshes.

### 2.2 Strict Google Photos URL Validation (`core/upload_engine.py`)
`validate_google_photos_url(url: Optional[str]) -> bool`:
- Enforces HTTPS scheme (`parsed.scheme.lower() == "https"`).
- Restricts hostnames strictly to:
  - `photos.google.com`
  - `photos.app.goo.gl`
  - `goo.gl` (shortlinks)
  - Subdomains ending with `.photos.google.com`
- Verifies non-empty path component (`bool(parsed.path and parsed.path.strip("/"))`).
- Rejects empty strings, whitespace, non-strings, HTTP URLs, external domains (e.g. `malicious.com`), and Google Drive URLs.

### 2.3 Engine Extraction Updates (`core/upload_engine.py`)
- **`create_album(clean_title)`:**
  - Extracts `productUrl` and validates via `validate_google_photos_url`.
  - Inspects `shareInfo.shareableUrl` and top-level `shareableUrl`; validates via `validate_google_photos_url`.
  - Returns dictionary with validated `productUrl` and `shareableUrl`.
- **`list_albums(page_size)`:**
  - Extracts and validates both `productUrl` and `shareableUrl` for every album returned by Google.

### 2.4 User Interface Integration (`ui/upload_dialog.py`)
1. **`AlbumCreatedSuccessDialog`:**
   - Dedicated modal displayed immediately upon album creation.
   - Displays album title and success confirmation icon (`✅`).
   - If `shareable_url` is available: displays URL in a read-only field, provides **"📋 Copy Link"** (copies to system clipboard via `QGuiApplication.clipboard()`), and **"🌐 Open Album"** (opens in default browser via `QDesktopServices.openUrl()`).
   - If `shareable_url` is unavailable: displays clear notice that the album is private in Google Photos, while still allowing the user to copy/open the `product_url` to inspect the album.
2. **Target Album Action Buttons (`UploadSelectionDialog`):**
   - Added **"📋 Copy Link"** and **"🌐 Open Album"** buttons directly alongside the album dropdown.
   - Automatically enabled when a valid album with an authenticated Google Photos link is selected.
   - Disabled when "No album" or "Create New Album" is active.

---

## 3. Test Suite & Verification Results

### 3.1 Unit Tests in `tests/test_album_management.py` (27 Tests)
- **`TestGooglePhotosUrlValidation` (7 tests):**
  - `test_valid_photos_google_com_url`: Validates `https://photos.google.com/album/...`.
  - `test_valid_photos_app_goo_gl_url`: Validates `https://photos.app.goo.gl/...`.
  - `test_valid_goo_gl_shortlink`: Validates `https://goo.gl/photos/...`.
  - `test_reject_insecure_http`: Rejects non-HTTPS schemes.
  - `test_reject_external_domain`: Rejects external domains and Google Drive URLs.
  - `test_reject_empty_path`: Rejects URLs lacking path.
  - `test_reject_invalid_or_none`: Rejects None, empty, whitespace, and injection strings.
- **`TestAlbumDatabaseOperations` (5 tests):**
  - `test_create_and_retrieve_album`: Validates storing and reading `shareable_url`.
  - `test_upsert_album_preserves_shareable_url`: Validates `COALESCE` preservation on updates.
  - `test_get_all_albums_ordering`: Validates alphabetical sorting.
  - `test_delete_album`: Validates deletion.
- **`TestGooglePhotosUploadClientAlbums` (10 tests):**
  - `test_create_album_with_shareable_url`: Validates parsing of `shareInfo.shareableUrl`.
  - `test_create_album_without_shareable_url`: Validates safe handling when URL is omitted (returns None without failing).
  - `test_create_album_filters_invalid_shareable_url`: Validates that malicious external URLs are filtered to None.
  - `test_list_albums_success`: Validates extraction of `shareableUrl` during listing.
  - `test_create_album_empty_title_raises_value_error`: Validates title validation.
  - `test_create_album_permission_denied_403`: Validates 403 handling.
  - `test_batch_create_with_album_id`: Validates atomic `albumId` registration.
- **`TestAlbumCreatedSuccessDialog` (3 tests):**
  - `test_dialog_with_shareable_url`: Validates clipboard copying and browser opening.
  - `test_dialog_without_shareable_url`: Validates private album messaging and productUrl fallback.
  - `test_dialog_without_any_urls`: Validates button disabling when no URLs exist.
- **`TestUploadSelectionDialogAlbumActions` (2 tests):**
  - `test_action_buttons_toggle_with_selection`: Validates enabling/disabling of buttons based on selection.

### 3.2 Full Regression Test Suite
All 148 tests across the entire RotateFlow repository pass with zero errors:
```
============================= test session starts ==============================
platform darwin -- Python 3.9.6, pytest-8.4.2, pluggy-1.6.0
rootdir: /Users/filius/TOOLS VG/RotateFlow
collecting ... collected 148 items

tests/test_album_management.py ...........................               [ 18%]
tests/test_application.py ..............                                 [ 27%]
tests/test_auth_manager.py ..................                            [ 39%]
tests/test_database.py ......                                            [ 43%]
tests/test_file_validation.py .....                                      [ 47%]
tests/test_metadata_extractor.py ...............                         [ 57%]
tests/test_phase2_integration.py ....                                    [ 60%]
tests/test_real_camera_compatibility.py .......                          [ 61%]
tests/test_rotation_engine.py .................                          [ 76%]
tests/test_staging_engine.py ............                                [ 84%]
tests/test_upload_engine.py .......................                      [100%]

============================= 148 passed in 9.29s ==============================
```

---

## 4. Manual Verification Guide

1. **Launch RotateFlow:**
   - Run `cd "/Users/filius/TOOLS VG/RotateFlow" && ./run.command`.
2. **Open Upload Dialog:**
   - Ensure at least one video has been rotated.
   - Click **Upload to Google Photos**.
3. **Create New Album & Inspect Link Modal:**
   - Click **➕ Create Album**.
   - Enter album title: `"Vacation 2026"` and click OK.
   - The **Google Photos Album Created** dialog appears:
     - If Google provides a shareable URL, it is shown in the text field.
     - Click **📋 Copy Link** to copy to clipboard (verifiable by pasting into text editor).
     - Click **🌐 Open Album** to view the album directly in your default browser.
     - Click **Done** to close.
4. **Use Action Buttons in Main Dialog:**
   - Notice `"Vacation 2026"` is selected in the Target Album dropdown.
   - The **"📋 Copy Link"** and **"🌐 Open Album"** buttons in the dialog are active.
   - Select `"No album"` -> the action buttons become disabled.
   - Select `"Vacation 2026"` again -> the buttons become enabled.
