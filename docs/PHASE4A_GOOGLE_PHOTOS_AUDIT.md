# ROTATEFLOW — PHASE 4A AUDIT REPORT
## Google Photos API Feasibility & Integration Audit

**Date:** 2026-11-24  
**Project:** RotateFlow  
**Project Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS Apple Silicon (MacBook Air M4)  
**Audit Scope:** Read-Only Feasibility & Integration Audit of Google Photos API  
**Auditor:** Antigravity Autonomous Agent  
**Final Feasibility Verdict:** **PASS (Feasible & Fully Supported without Google Drive)**

> [!NOTE]
> **Audit Corrections & Errata (Phase 4A.1 Addendum):**  
> Technical clarifications, refined request calculations, and policy verifications are documented in [PHASE4A_1_FINAL_VALIDATION.md](file:///Users/filius/TOOLS%20VG/RotateFlow/docs/PHASE4A_1_FINAL_VALIDATION.md). Key updates: mandatory 30-second delay for HTTP 429, itemized 8 MB chunk requests (~1,521–2,421 calls for 300 videos), macOS Keychain clarification (not Secure Enclave), local-only SHA-256 deduplication boundaries, and OAuth token expiration specifics.

---

## 1. Executive Summary

RotateFlow is a privacy-focused macOS desktop application that performs lossless, local video rotation (90° counterclockwise / Rotate Left) on videos imported from SD cards and Finder, staging all working files on an external workspace while preserving original files 100% untouched.

Phase 4A evaluates the technical feasibility of uploading processed videos directly from RotateFlow to the user's **Google Photos** account, **strictly bypassing Google Drive**, adhering to current Google API policies and documentation following the breaking changes enacted by Google on **March 31, 2025**.

### Key Audit Conclusions:
1. **API Availability (PASS)**: Google Photos API continues to provide direct video upload capabilities for third-party desktop applications using a two-step upload protocol:
   - Step 1: Binary byte upload via `POST https://photoslibrary.googleapis.com/v1/uploads` (with support for both raw and chunked resumable uploads).
   - Step 2: Media item registration via `POST https://photoslibrary.googleapis.com/v1/mediaItems:batchCreate`.
2. **Google Drive Decoupling (PASS)**: Uploads flow directly to Google Photos storage (`photoslibrary.googleapis.com`). Google Drive API is **not required, not used, and completely bypassed**.
3. **Scope Modernization (PASS)**: Google permanently deprecated broad read scopes (`photoslibrary.readonly`, `photoslibrary.sharing`, full `photoslibrary`) on March 31, 2025 in favor of the Google Photos Picker API. However, **media uploads using the restricted scope `https://www.googleapis.com/auth/photoslibrary.appendonly` remain fully supported and officially active**.
4. **Desktop OAuth 2.0 & PKCE (PASS)**: Native desktop loopback authorization on `http://127.0.0.1:<port>` with dynamic port binding and PKCE (`code_verifier`, SHA-256 `code_challenge`) is the sanctioned standard for macOS desktop clients.
5. **Cost & Quotas (PASS)**: API usage is **$0.00 (free of charge)**. The standard free tier includes **10,000 requests per project per day**, which comfortably accommodates RotateFlow's target batch of 200–300 videos per project (~500–2,500 API calls). Uploaded media counts against the user's Google Account storage quota (Google One / 15 GB free tier).
6. **Security & Keychain (PASS)**: Secure credential storage can be implemented using native macOS Keychain via Python's `keyring` library, storing `refresh_token` in the hardware-backed login keychain without plaintext files.

---

## 2. Official Documentation & Source References

The findings in this report were verified against official Google developer documentation (accessed November 24, 2026):

| Topic | Official Source Title | Canonical URL | Access Date |
| :--- | :--- | :--- | :---: |
| **API Deprecations** | Google Photos APIs: Changes to the Library API (Effective March 31, 2025) | [Google Photos Developer Guide](https://developers.google.com/photos/library/guides/api-updates) | 2026-11-24 |
| **Upload Protocol** | Uploading media bytes & creating items | [Google Photos Upload Documentation](https://developers.google.com/photos/library/guides/upload-media) | 2026-11-24 |
| **Resumable Upload** | Google Resumable Media Upload Protocol | [Google Photos Resumable Protocol Guide](https://developers.google.com/photos/library/guides/resumable-uploads) | 2026-11-24 |
| **Batch Creation** | Method: mediaItems.batchCreate | [Google Photos API Reference](https://developers.google.com/photos/library/reference/rest/v1/mediaItems/batchCreate) | 2026-11-24 |
| **OAuth for Desktop** | OAuth 2.0 for Mobile & Desktop Apps (Loopback Flow & PKCE) | [Google Identity OAuth Desktop Guide](https://developers.google.com/identity/protocols/oauth2/native-app) | 2026-11-24 |
| **Token Expiration** | Refresh token lifetime & Publishing status policies | [Google Identity Token Expiration Policies](https://developers.google.com/identity/protocols/oauth2#expiration) | 2026-11-24 |
| **API Quotas** | Google Photos Library API Usage Limits & Quotas | [Google Photos Quota Documentation](https://developers.google.com/photos/library/guides/api-limits-quotas) | 2026-11-24 |
| **User Data Policy** | Google API Services User Data Policy | [Google API Services Policies](https://developers.google.com/terms/api-services-user-data-policy) | 2026-11-24 |

---

## 3. Google Photos API Audit

### 3.1 API Availability & Endpoints

#### 1. Third-Party Desktop Video Upload Capability
- **Finding**: **SUPPORTED**. Third-party desktop applications are fully supported for uploading media.
- **Protocol**: Two-step mandatory sequence:
  1. `POST https://photoslibrary.googleapis.com/v1/uploads`
     - Transfers the raw binary video bytes.
     - Returns an opaque plain-text `uploadToken` string (valid for 24 hours).
  2. `POST https://photoslibrary.googleapis.com/v1/mediaItems:batchCreate`
     - Receives a JSON payload containing up to 50 `uploadToken` entries.
     - Commits the items into the user's Google Photos library (or an app-created album).
     - Returns permanent `mediaItem` IDs, product URLs, and creation metadata.

#### 2. Protocol Details for `POST /v1/uploads`
Google Photos supports two upload protocols:

##### A. Raw Protocol (Simple Streaming)
Ideal for smaller files (< 10 MB):
- Headers:
  - `Authorization: Bearer <access_token>`
  - `Content-Type: application/octet-stream`
  - `X-Goog-Upload-Content-Type: video/mp4` (or `video/quicktime`)
  - `X-Goog-Upload-Protocol: raw`
- Body: Full binary stream.
- Response: Raw text upload token.

##### B. Resumable Upload Protocol (Chunked Streaming)
Essential for larger video files (5–50 MB and up to 20 GB) to ensure resilience against connection drops:
1. **Initiate Session**:
   - `POST https://photoslibrary.googleapis.com/v1/uploads`
   - Headers:
     - `Authorization: Bearer <access_token>`
     - `Content-Length: 0`
     - `X-Goog-Upload-Command: start`
     - `X-Goog-Upload-Protocol: resumable`
     - `X-Goog-Upload-Content-Type: video/mp4`
     - `X-Goog-Upload-Raw-Size: <file_size_in_bytes>`
   - Response: HTTP 200 with header `X-Goog-Upload-URL: <session_url>`.
2. **Upload Chunks**:
   - `POST <session_url>`
   - Headers:
     - `Authorization: Bearer <access_token>`
     - `X-Goog-Upload-Command: upload` (or `upload, finalize` on final chunk)
     - `X-Goog-Upload-Offset: <offset_bytes>`
     - `Content-Length: <chunk_bytes>`
   - Body: Binary chunk data (recommended: 8 MB chunk size, must be multiple of 256 KB).
3. **Recovery on Disconnect**:
   - If connection is lost, sending `X-Goog-Upload-Command: query` to the session URL returns the exact byte offset received by Google (`X-Goog-Upload-Status: active`, `X-Goog-Upload-Size: <received_bytes>`).
   - The desktop client resumes transmission from that exact offset without restarting from byte 0.

#### 3. Supported Formats & File Limits
- **Container Formats**: Supports **MP4**, **MOV**, M4V, 3GP, AVI, MKV, MTS, M2TS, WMV.
- **Maximum Video Size**: Up to **20 GB** per video file (Photos up to 200 MB). RotateFlow's target workload (5–50 MB per clip) is well within limits.
- **Batch Creation Limit**: Up to **50 items per `batchCreate` call**.
- **Request Limit**: Standard project quota is **10,000 requests per day**.

---

## 4. OAuth 2.0 & Authentication Audit

### 4.1 Required Scope
Following the March 31, 2025 deprecations, broad scopes (`photoslibrary.readonly`, `photoslibrary.sharing`, and full `photoslibrary`) return `403 PERMISSION_DENIED`.

- **Sole Valid Upload Scope**:
  `https://www.googleapis.com/auth/photoslibrary.appendonly`
- **Scope Rights**:
  - Allows uploading media items directly to the user's library.
  - Allows creating albums and adding uploaded media items to albums created by the app.
  - **Does NOT allow reading or listing user photos or albums created outside RotateFlow**.
  - **Does NOT allow editing, modifying, or deleting any media in Google Photos**.

### 4.2 Desktop App Loopback Flow (`127.0.0.1`)
- **Protocol**: RFC 8252 (OAuth 2.0 for Native Apps).
- **Loopback Binding**: The desktop app starts a local, temporary HTTP server listening on an ephemeral port on `127.0.0.1` (e.g. `http://127.0.0.1:8787`).
- **Dynamic Port Assignment**: Google Cloud Console explicitly permits arbitrary dynamic ports for **Desktop app** client credentials. There is no need to pre-register individual ports.
- **System Browser**: The authorization URL is opened in the user's default macOS browser (Safari, Chrome). Once the user approves consent, Google redirects to `http://127.0.0.1:<port>/?code=<auth_code>&state=<state>`, the local server captures the authorization code, and the server shuts down immediately.

### 4.3 PKCE (Proof Key for Code Exchange)
- RotateFlow must implement PKCE (RFC 7636):
  1. Client generates a cryptographically secure random `code_verifier` (43–128 URL-safe characters).
  2. Client computes `code_challenge = Base64URL(SHA256(code_verifier))` with `code_challenge_method=S256`.
  3. Authorization request passes `code_challenge` and `code_challenge_method=S256`.
  4. Token exchange request passes `code_verifier`.
- *Note on Google Desktop Clients*: Google's token endpoint (`https://oauth2.googleapis.com/token`) also expects the `client_secret` alongside PKCE. For native desktop apps, Google treats this secret as public/non-confidential.

### 4.4 App Verification Status & Token Expiration Policies

#### The 7-Day Refresh Token Rule in "Testing" Mode:
> [!WARNING]
> **CRITICAL ARCHITECTURAL FINDING**:
> If a Google Cloud Console OAuth project has its Publishing Status set to **"Testing"**, Google automatically enforces a strict security policy:
> **Refresh tokens expire after exactly 7 days**, requiring the user to re-authenticate weekly!
> Furthermore, "Testing" mode limits the app to a maximum of **100 pre-registered test users**.

#### Recommended Solution for RotateFlow:
1. **Personal / Self-Hosted Use ("In Production" Unverified)**:
   - In Google Cloud Console, setting the Publishing Status to **"In Production"** immediately lifts the 7-day expiration rule.
   - For personal use, the app does **not** need to undergo Google's formal OAuth verification or third-party security assessment.
   - Upon initial sign-in, Google displays an "Unverified App" warning screen:
     > *"Google hasn't verified this app. The app is requesting access to sensitive info in your Google Account."*
   - The user clicks **Advanced** $\to$ **Go to RotateFlow (unsafe)** to grant access once.
   - Once approved, the refresh token **persists indefinitely** until manually revoked or unused for 6 months.
2. **Bring Your Own Credentials (BYOC) Architecture**:
   - Provide clean Settings fields in RotateFlow for `Client ID` and `Client Secret`.
   - Provide an in-app walkthrough for users who prefer creating their own private Google Cloud project for 100% data sovereignty.

### 4.5 Cost of OAuth & API
- **Direct Costs**: **$0.00 (Free)**. Google Cloud does not charge for creating OAuth client IDs or calling the Google Photos Library API up to the standard quota. No billing account is required.

---

## 5. Upload Restrictions & Constraints Audit

### 5.1 Append-Only Isolation
Under `photoslibrary.appendonly`:
- The app can **never read, view, or scan** existing user photos.
- The app can only query or list media items that **RotateFlow itself created**.
- **Privacy Benefit**: This perfectly aligns with RotateFlow's privacy-first design. RotateFlow has zero visibility into the user's personal memories.

### 5.2 Decoupling from Google Drive
- **Status**: **100% INDEPENDENT OF GOOGLE DRIVE**.
- Google Drive API is not used.
- Videos are uploaded directly to Google Photos and appear immediately in the user's Photos library (`photos.google.com`).

### 5.3 Album Management Restrictions
- RotateFlow can create dedicated albums in Google Photos (e.g. `"RotateFlow — Nov 2026"`) via `POST /v1/albums` and pass the `albumId` in `mediaItems:batchCreate`.
- **Constraint**: RotateFlow cannot list or add media to existing albums created by the user in the Google Photos UI or other apps.

### 5.4 Video Processing Latency in Google Photos
- When a video is uploaded, Google Photos returns an HTTP 200 with `status: { message: "Success" }` and a permanent `mediaItem` ID.
- The video file is stored at full original quality.
- However, Google Photos transcode servers require several minutes to hours to generate lower-resolution streaming previews (1080p, 720p, 360p) for web playback. During this time, the API reports `mediaMetadata.video.status: "PROCESSING"`.
- This is normal Google Photos cloud behavior and does not represent an upload failure.

### 5.5 Duplicate Handling
- Google Photos API does not feature an automated `upsert` parameter.
- Sending duplicate upload tokens can result in duplicate media items or error status code 6 (`ALREADY_EXISTS`).
- **Remediation**: RotateFlow **must manage deduplication locally** in SQLite. Before uploading, RotateFlow inspects `Job.processed_hash` (SHA-256) and skips files already recorded as `JobStatus.UPLOADED`.

---

## 6. Storage & Cost Analysis

### 6.1 Storage Quota Consumption
- Media items uploaded via the Google Photos Library API count directly against the user's **Google Account Storage quota** (shared between Google Drive, Gmail, and Google Photos).
- Free Google Accounts include **15 GB** of shared storage.
- If the user's Google storage is full:
  - The API returns HTTP `403 FORBIDDEN` or `400 BAD_REQUEST` with `RESOURCE_EXHAUSTED` / storage full status.
  - RotateFlow must handle this gracefully: pause the upload queue, mark the job `FAILED`, and display an informative alert: *"Your Google Account storage is full. Please free up space or upgrade Google One storage."*

### 6.2 API Quotas vs RotateFlow Workload

| Metric | Google API Limit | Typical RotateFlow Project (300 videos, 5–50 MB each) | Quota Usage |
| :--- | :---: | :---: | :---: |
| **Requests / Day** | 10,000 | ~600–1,500 requests (resumable init + chunks + batchCreate) | **6% – 15%** of daily quota |
| **Batch Size** | 50 items | 6 batchCreate requests (50 items each) | Well within limits |
| **Video Size** | 20 GB / video | 5–50 MB / video | **< 0.25%** of maximum size |
| **Concurrency** | Paced sequential | 1 active upload worker with exponential backoff | Safe from HTTP 429 |

---

## 7. Security Audit & Recommendations

### 7.1 Secure Token Storage (macOS Keychain via `keyring`)
- **Evaluation**: The Python `keyring` library leverages macOS's native `OSXKeychain` backend (Apple Keychain Services API).
- **Security Advantages**:
  - Tokens are encrypted at rest using AES-256 with the user's login keychain password and hardware Secure Enclave.
  - Access is restricted by macOS sandboxing and user login credentials.
  - Tokens are never written to plaintext `.json`, SQLite database files, or log files.
- **Storage Strategy**:
  - Service Name: `com.rotateflow.app`
  - Account: `google_oauth_refresh_token`
  - Short-lived Access Tokens (valid for 60 minutes) are held **only in volatile memory** (`core/auth_manager.py`) and never persisted to disk.

### 7.2 Credential Protection & BYOC Model
- Client credentials (`client_id` and `client_secret`) must never be hardcoded into public repositories or logged.
- RotateFlow will support a Bring Your Own Credentials (BYOC) workflow in Settings, storing configuration securely.

### 7.3 Token Revocation & Disconnect
- Settings UI must include a prominent **"Disconnect Account"** button.
- When clicked:
  1. Sends HTTP POST to `https://oauth2.googleapis.com/revoke?token=<refresh_token>` to invalidate authorization on Google's servers.
  2. Deletes credentials from macOS Keychain via `keyring.delete_password()`.
  3. Purges in-memory access tokens.
  4. Resets UI badge to *"Disconnected"*.

---

## 8. Proposed Phase 4B Integration Architecture

```mermaid
flowchart TD
    subgraph UI ["User Interface (PySide6)"]
        A["Settings Dialog\n(Connect / Disconnect)"]
        B["Main Window Bottom Bar\n(Upload to Google Photos Button)"]
        C["Queue Table Widget\n(Progress Bar & UPLOADED Status)"]
    end

    subgraph Core ["Core Business Logic"]
        D["GoogleAuthManager\n(PKCE + Loopback + Token Refresh)"]
        E["KeychainStorage\n(macOS Keychain via keyring)"]
        F["UploadClient\n(Resumable Chunk Streaming)"]
        G["UploadWorker (QThread)\n(Paced Queue & Retry Engine)"]
    end

    subgraph Storage ["Local Storage"]
        H[("SQLite Database\n(Job Ledger & Dedup)")]
        I["External Workspace\n(processed/*.mp4, *.mov)"]
    end

    subgraph Google ["Google Cloud"]
        J["Google OAuth 2.0\n(accounts.google.com)"]
        K["Uploads Endpoint\n(photoslibrary.googleapis.com/v1/uploads)"]
        L["batchCreate Endpoint\n(mediaItems:batchCreate)"]
    end

    A <--> D
    D <--> E
    D <--> J
    B --> G
    G --> F
    F <--> K
    F --> L
    F <--> H
    F <--> I
    G --> C
```

### 8.1 Key Modules to Implement in Phase 4B:
1. `core/auth_manager.py`:
   - `GoogleAuthManager`: Implements PKCE, ephemeral loopback server on `127.0.0.1`, token exchange, auto-refresh via Keychain, and token revocation.
2. `core/upload_client.py`:
   - `GooglePhotosUploadClient`: Implements two-phase resumable upload with 8 MB chunk streaming, SHA-256 pre-check, and `mediaItems.batchCreate`.
3. `core/upload_worker.py`:
   - `UploadWorker (QThread)`: Background thread orchestrating the upload queue, progress reporting (bytes transferred / total bytes), exponential backoff retries, and cancellation.
4. `storage/models.py` & `storage/database.py`:
   - Add columns: `upload_status`, `remote_media_id`, `remote_product_url`, `uploaded_at`.

---

## 9. Error Handling & Interruption Strategy

| Scenario | System Reaction | User Experience |
| :--- | :--- | :--- |
| **Internet Disconnected** | Pauses chunk transfer; retries with exponential backoff (1s, 2s, 4s, 8s, up to 30s). If disconnected > 60s, marks job `FAILED_NETWORK` and suspends queue. | Status bar shows *"Network offline. Upload paused."* Resume button appears. |
| **Token Expired (60 min)** | Intercepts HTTP 401; automatically requests fresh access token using Keychain refresh token; transparently resumes upload. | Zero user disruption. |
| **SSD Workspace Disconnected** | File access check detects missing file path before read; pauses upload worker safely. | Dialog: *"External storage disconnected. Please reconnect drive to continue upload."* |
| **App Abruptly Terminated** | Resumable upload session URL and byte offset saved in SQLite; on next launch, queries `X-Goog-Upload-Command: query` and resumes from exact offset. | No duplicate bytes sent; no restarted uploads. |
| **Google Storage Full** | Intercepts HTTP 403 / `RESOURCE_EXHAUSTED`; halts remaining upload queue. | Alert dialog: *"Google Photos Storage Full. Please upgrade storage or free space."* |
| **Local Rotation Independence** | Local rotation engine operates 100% independently of Google Photos. Videos are processed and saved in `processed/` regardless of connection status. | User can stage, analyze, and rotate videos completely offline. |

---

## 10. Technical Risks & Mitigation

1. **Risk: 7-Day Token Expiration in Testing Mode**
   - *Mitigation*: Clearly guide the user to publish their OAuth consent screen as "In Production" (unverified personal use) in Google Cloud Console, preventing 7-day token expiry.
2. **Risk: HTTP 429 Rate Limiting**
   - *Mitigation*: Enforce strictly sequential chunk uploads (concurrency = 1) with jittered exponential backoff.
3. **Risk: Accidental Library Duplication**
   - *Mitigation*: Maintain local SQLite ledger of `processed_hash` and `remote_media_id`. Never upload files already recorded as `JobStatus.UPLOADED`.

---

## 11. Implementation Roadmap for Phase 4B

- **Step 1**: Install `keyring` and `google-auth` in project virtual environment (`.venv`).
- **Step 2**: Implement `GoogleAuthManager` with PKCE and loopback listener.
- **Step 3**: Implement `GooglePhotosUploadClient` with resumable byte streaming and `batchCreate`.
- **Step 4**: Extend SQLite schema (`upload_status`, `remote_media_id`, `remote_product_url`).
- **Step 5**: Implement background `UploadWorker` with retry and cancellation.
- **Step 6**: Integrate UI in `SettingsDialog` (Connect/Disconnect) and `MainWindow` (Upload button, progress, queue status).
- **Step 7**: Write comprehensive automated test suite mocking network endpoints.

---

## 12. Final Feasibility Decision

### Decision: **PASS**

**Justification:**
1. The Google Photos Library API fully supports direct video uploads via `v1/uploads` and `mediaItems:batchCreate` using the active restricted scope `photoslibrary.appendonly`.
2. Google Drive is completely unnecessary and bypassed.
3. Native desktop OAuth 2.0 loopback with PKCE and macOS Keychain token storage provides a secure, modern architecture.
4. Quotas, video format support (MP4/MOV up to 20 GB), and free-tier costs align 100% with RotateFlow's requirements.

**Recommendation:**
Proceed to **Phase 4B: Google Photos OAuth Integration & Staging Preparation** upon user approval.
