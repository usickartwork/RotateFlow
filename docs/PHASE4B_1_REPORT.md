# ROTATEFLOW — PHASE 4B.1 REPORT
## Google Photos OAuth 2.0 & macOS Keychain Integration

**Date:** 2026-11-24  
**Project:** RotateFlow  
**Project Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS Apple Silicon (MacBook Air M4)  
**Python Runtime:** 3.9.6 (Virtual Environment: `.venv`)  
**Phase Status:** **COMPLETED & VERIFIED (93/93 Automated Tests Passing)**

---

## 1. Executive Summary

Phase 4B.1 delivers the native macOS desktop OAuth 2.0 authorization engine and macOS Keychain integration for RotateFlow. This enables users to connect their Google Account to grant direct, secure upload permissions to Google Photos without using Google Drive.

### Key Architectural Achievements:
1. **RFC 7636 PKCE (Proof Key for Code Exchange)**:
   - High-entropy `code_verifier` (length ~86 characters).
   - SHA-256 hash transformed via URL-safe Base64 without padding (`S256` challenge).
   - Verified against RFC 7636 Appendix B test vector.
2. **Ephemeral Loopback Callback Server (`127.0.0.1:<port>`)**:
   - Strictly binds to `127.0.0.1` (loopback interface only).
   - Dynamically selects an available ephemeral OS port.
   - Suppresses server access logs to prevent authorization code exposure.
   - Serves friendly, styled HTML callback pages for success and cancellation.
   - Built-in cancellation support and configurable timeout (default 120s).
3. **Hardware-Backed macOS Keychain Integration (`core/token_storage.py`)**:
   - Stores the OAuth `refresh_token` in the user's macOS Login Keychain (`login.keychain-db`) via Python `keyring`.
   - Dedicated service identifier: `com.rotateflow.app`.
   - Access tokens are cached **strictly in volatile memory** (`_access_token`) with a 60-second expiration buffer.
   - Zero credentials or tokens written to plaintext `.json`, SQLite database, or logs.
   - Fallback to plaintext is strictly prohibited; raises `KeychainError` if Keychain is unavailable.
4. **Scope Isolation**:
   - Strictly requests only `https://www.googleapis.com/auth/photoslibrary.appendonly`.
   - Zero access requested for library reading, albums, Google Drive, or personal profile data.
5. **Non-Blocking UI & Background Threading (`core/auth_worker.py`)**:
   - Authorization flow executes in a background `QThread` (`OAuthWorker`).
   - UI remains fully responsive; user can cancel the flow at any time.
   - Automatically cleans up the server socket and resources upon completion or cancellation.

---

## 2. File Inventory: Created & Modified

### New Files Created:
| File Path | Purpose |
| :--- | :--- |
| `core/token_storage.py` | Native macOS Keychain wrapper via Python `keyring`; manages `refresh_token` and optional `client_secret` persistence without plaintext files. |
| `core/auth_manager.py` | Google OAuth 2.0 native desktop engine (PKCE pair generation, CSRF state, loopback callback server, code exchange, token refresh, and token revocation). |
| `core/auth_worker.py` | Asynchronous `QThread` worker executing the loopback auth flow off the main thread with live status signals and cooperative cancellation. |
| `tests/test_auth_manager.py` | Comprehensive test suite containing 18 unit and integration tests covering all mandated OAuth, PKCE, Keychain, UI, and security scenarios. |
| `docs/PHASE4B_1_REPORT.md` | This technical implementation and audit report. |

### Existing Files Modified:
| File Path | Modifications Made |
| :--- | :--- |
| `requirements.txt` | Added `keyring==25.7.0`, `requests==2.32.5`, `google-auth==2.50.0`, `urllib3==1.26.20` (pinned for macOS LibreSSL compatibility). |
| `core/settings.py` | Added non-sensitive `google_photos_client_id: Optional[str] = None` to `AppSettings` dataclass, loading, and atomic persistence. |
| `core/__init__.py` | Exported `TokenStorage`, `KeychainError`, `GoogleAuthManager`, `AuthResult`, and `AuthError`. |
| `ui/settings_dialog.py` | Added the "Google Photos Integration" UI group with Client ID/Secret fields, dynamic connection indicators, Connect/Cancel button, and Disconnect button. |
| `ui/main_window.py` | Instantiated `GoogleAuthManager`, added `_update_gphotos_badge()` in header bar, and connected settings updates to live status indicators. |

---

## 3. Dependency Evaluation & Versions

All dependencies were installed strictly within `.venv` on macOS ARM64 (Apple Silicon M4) running Python 3.9.6:

| Package | Version | Justification & Role |
| :--- | :---: | :--- |
| **`keyring`** | `25.7.0` | Provides native access to macOS Login Keychain (`keyring.backends.macOS.Keyring`). |
| **`requests`** | `2.32.5` | Performs clean, SSL-validated HTTP POST requests to Google OAuth endpoints (`/token`, `/revoke`). |
| **`google-auth`** | `2.50.0` | Standard Google authentication primitives and data structures. |
| **`urllib3`** | `1.26.20` | Pinned for native macOS Python 3.9 LibreSSL compatibility, eliminating urllib3 v2 OpenSSL warnings. |
| **`PySide6`** | `6.9.3` | **Untouched** (preserved exactly as pinned in Phase 1). |
| **`pytest`** | `8.4.2` | **Untouched** (test framework). |

---

## 4. OAuth 2.0 & PKCE Architecture

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant RF as RotateFlow (macOS)
    participant Worker as OAuthWorker (QThread)
    participant Loopback as Ephemeral Server (127.0.0.1:port)
    participant Browser as Default Browser (Safari/Chrome)
    participant GoogleAuth as Google Identity Server
    participant Keychain as macOS Login Keychain

    User->>RF: Clicks "Connect Google Photos" in Settings
    RF->>Worker: Starts OAuthWorker.start()
    Worker->>Worker: Generate PKCE (code_verifier, S256 code_challenge)
    Worker->>Worker: Generate cryptographic CSRF state
    Worker->>Loopback: Start server on 127.0.0.1 (port chosen by OS)
    Worker->>Browser: Open https://accounts.google.com/o/oauth2/v2/auth?...
    User->>Browser: Signs in and consents to appendonly scope
    Browser->>Loopback: GET /?code=4/0A...&state=...
    Loopback-->>Browser: 200 OK ("Connected to Google Photos")
    Loopback->>Worker: Delivers auth code & state
    Worker->>Worker: Validate state == sent_state
    Worker->>GoogleAuth: POST https://oauth2.googleapis.com/token (code + code_verifier)
    GoogleAuth-->>Worker: 200 OK (access_token + refresh_token)
    Worker->>Keychain: Save refresh_token (service: com.rotateflow.app)
    Worker->>Worker: Cache access_token in memory only
    Worker-->>RF: Signal auth_finished(True)
    RF->>User: UI displays "Connected" (Header badge updated)
```

### PKCE Verification Matrix:
- **Verifier Format**: 64 bytes of cryptographically secure random bytes URL-safe base64 encoded (`secrets.token_urlsafe(64)`), resulting in 86 characters within the RFC 7636 43–128 character window.
- **Challenge Algorithm**: `base64url(SHA256(verifier)).rstrip('=')`.
- **RFC 7636 Appendix B Test Vector**:
  - Verifier: `dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk`
  - Expected: `E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM`
  - Output: `E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM` (**Exact Match**).

---

## 5. Security & Isolation Safeguards

1. **Zero Plaintext Tokens**:
   - `settings.json` only stores `workspace_directory`, `theme_preference`, `default_rotation_strategy`, `automatic_file_deletion`, and `google_photos_client_id`.
   - Client Secret (if entered) is saved directly into macOS Keychain via `TokenStorage.save_client_secret()`.
   - Refresh token is stored in macOS Keychain (`login.keychain-db`).
   - Access token is held in Python memory and never written to disk.
   - SQLite database schema has no token columns.
2. **Loopback Server Hardening**:
   - Bound exclusively to `127.0.0.1` (never `0.0.0.0`).
   - Ephemeral port allocated dynamically by the OS kernel.
   - Request logger suppressed (`log_message` overridden) to avoid logging codes or query parameters to stdout/stderr.
   - Cooperative unblocking via dummy loopback trigger when cancelled by user.
3. **No Startup Network Requests**:
   - On application launch, `GoogleAuthManager.is_connected()` checks local Keychain existence without making network calls.
4. **Token Revocation on Disconnect**:
   - Clicking "Disconnect" calls `POST https://oauth2.googleapis.com/revoke?token=...` to invalidate the grant on Google's servers, then deletes the credentials from macOS Keychain.
5. **Handling Revoked/Expired Grants**:
   - If Google returns HTTP 400 with `invalid_grant` during token refresh, RotateFlow deletes the stale token from Keychain and updates UI to "Not Connected", prompting re-authentication.

---

## 6. Test Suite & Verification Results

### 18 Mandated Phase 4B.1 Unit Tests (`tests/test_auth_manager.py`):

| Test Case | Scenario Verified | Result |
| :--- | :--- | :---: |
| `test_oauth_state_generation_and_validation` | Cryptographic uniqueness and >= 32 chars length | **PASS** |
| `test_pkce_verifier_and_challenge_calculation` | RFC 7636 S256 challenge calculation & official test vector | **PASS** |
| `test_callback_success` | Full loopback callback handling & token exchange | **PASS** |
| `test_callback_with_mismatched_state` | CSRF attack detection with mismatched state rejection | **PASS** |
| `test_callback_timeout` | Ephemeral server timeout without hanging | **PASS** |
| `test_user_cancels_login` | Browser `access_denied` and cooperative user cancellation | **PASS** |
| `test_token_exchange_success` | Code exchange, access token caching, Keychain storage | **PASS** |
| `test_token_exchange_failure` | Proper error handling for invalid/rejected code | **PASS** |
| `test_access_token_expired` | Expired in-memory token triggers automatic refresh | **PASS** |
| `test_refresh_token_success` | Refresh token exchange returns new access token | **PASS** |
| `test_refresh_token_revoked` | `invalid_grant` error purges Keychain and resets UI | **PASS** |
| `test_keychain_save_read_delete` | Real macOS Keychain operations via `TokenStorage` | **PASS** |
| `test_keychain_unavailable` | Keychain failure halts flow without plaintext fallback | **PASS** |
| `test_disconnect_removes_rotateflow_token` | Revocation call + Keychain credential purge | **PASS** |
| `test_no_plaintext_tokens_in_project_files` | Verifies `settings.json` and SQLite have 0 tokens | **PASS** |
| `test_ui_status_not_connected` | UI displays Not Connected state and Connect button | **PASS** |
| `test_ui_status_connected` | UI displays Connected state and Disconnect button | **PASS** |
| `test_no_oauth_request_on_startup_without_user_action` | Zero network requests occur on startup/launch | **PASS** |

### Full Regression Suite:
```
tests/test_application.py ..........                                     [ 10%]
tests/test_auth_manager.py ..................                            [ 30%]
tests/test_database.py ......                                            [ 36%]
tests/test_file_validation.py .....                                      [ 41%]
tests/test_metadata_extractor.py ...............                         [ 58%]
tests/test_phase2_integration.py ....                                    [ 62%]
tests/test_real_camera_compatibility.py .......                          [ 69%]
tests/test_rotation_engine.py ................                           [ 87%]
tests/test_staging_engine.py ............                                [100%]

============================== 93 passed in 7.13s ==============================
```
- **Total Test Count:** 93
- **Passed:** 93 (100%)
- **Failed:** 0
- **Regression Impact:** 0 defects. All previous features (staging, metadata extraction, lossless 90° CCW rotation, double-rotation prevention, source immutability, SQLite persistence) remain intact.

---

## 7. User Instructions: Configuring Google Cloud Console OAuth Client ID

To connect RotateFlow to your Google Photos account, configure a desktop OAuth Client ID in Google Cloud Console:

### Step 1: Open Google Cloud Console
1. Visit [https://console.cloud.google.com/](https://console.cloud.google.com/).
2. Sign in with your Google account.
3. Click the project dropdown at the top and select **New Project**. Name it `RotateFlow-Personal` and click **Create**.

### Step 2: Enable Google Photos Library API
1. In the search bar at the top, type `Photos Library API`.
2. Click **Photos Library API** and click **Enable**.

### Step 3: Configure OAuth Consent Screen
1. In the left navigation menu, go to **APIs & Services > OAuth consent screen**.
2. Select **External** user type and click **Create**.
3. Fill in the required fields:
   - **App name:** `RotateFlow`
   - **User support email:** Your email address
   - **Developer contact information:** Your email address
4. Click **Save and Continue**.
5. On the **Scopes** page, click **Add or Remove Scopes**.
   - Search or filter for `photoslibrary.appendonly`.
   - Check `https://www.googleapis.com/auth/photoslibrary.appendonly`.
   - Click **Update**, then **Save and Continue**.
6. On the **Test users** page:
   - Click **+ Add Users** and enter your personal Google email address (`you@gmail.com`).
   - Click **Save and Continue**.

### Step 4: Create Desktop OAuth Client ID
1. In the left navigation menu, go to **APIs & Services > Credentials**.
2. Click **+ Create Credentials** at the top and choose **OAuth client ID**.
3. Under **Application type**, choose **Desktop app**.
4. Name it `RotateFlow Desktop` and click **Create**.
5. A modal appears showing your **Client ID** (format: `123456789-xxxx.apps.googleusercontent.com`) and **Client Secret**.
6. Copy the **Client ID**.

### Step 5: Connect RotateFlow
1. Open RotateFlow.
2. Click **⚙️ Workspace Settings**.
3. In the **Google Photos Integration** section:
   - Paste your **Client ID** into the input field.
   - (Optional) Paste the **Client Secret** if one was generated (it will be saved to your macOS Keychain).
4. Click **Connect Google Photos**.
5. RotateFlow opens your default browser. Select your Google account and click **Continue / Allow**.
6. Once the browser shows "Authentication Successful", return to RotateFlow.
7. The status will update to **Connected (Append-Only Authorized)**.

---

## 8. Known Limitations & Phase 4B.2 Scope

1. **Append-Only Scope**:
   - RotateFlow cannot read or display existing cloud photos or albums. It can only upload new items created by RotateFlow.
2. **Testing Status 7-Day Expiry**:
   - When the Google Cloud project is in "Testing" mode, Google expires refresh tokens after 7 days. Setting the project status to "In Production" removes the 7-day restriction for personal use.
3. **No Uploads in Phase 4B.1**:
   - This phase is strictly limited to OAuth 2.0 authorization and token persistence. Upload engine and batch creation will be implemented in Phase 4B.2 upon authorization.

---

## 9. Completion Gate & Verdict

- [x] All 18 required test cases passing.
- [x] All 75 previous regression tests passing (93 total tests).
- [x] Zero plaintext tokens in SQLite, JSON, or logs.
- [x] Zero files outside project directory touched.
- [x] Source camera footage 100% immutable and untouched.
- [x] Zero video uploads executed in this phase.
- [x] Zero git commits, pushes, deploys, or publishes.

**Status:** STOPPED. Awaiting user inspection and explicit authorization before proceeding to Phase 4B.2 (Upload Engine).
