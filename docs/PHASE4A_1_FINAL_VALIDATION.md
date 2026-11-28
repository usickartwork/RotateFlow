# ROTATEFLOW — PHASE 4A.1 REPORT
## Audit Correction & Final Technical Validation

**Date:** 2026-11-24  
**Project:** RotateFlow  
**Project Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS Apple Silicon (MacBook Air M4)  
**Audit Scope:** Read-Only Technical Verification & Errata Correction of Phase 4A  
**Auditor:** Antigravity Autonomous Agent  
**Final Feasibility Verdict:** **PASS (Confirmed Feasible with Technical Precision)**

---

## 1. Executive Summary & Purpose of Phase 4A.1

Following the completion of the Phase 4A feasibility audit, this follow-up validation was conducted to rigorously re-examine all claims, remove inaccurate or unprovable assertions, provide transparent mathematical calculations of API request volume, and ensure complete fidelity to official Google Developer and Apple Security documentation.

### Scope Adherence:
- **Application Code**: 100% read-only; zero code lines modified.
- **Environment**: Zero dependencies installed; zero global settings altered.
- **OAuth & Network**: Zero credentials created; zero network upload calls executed.

---

## 2. Itemized Corrections & Technical Verifications

### 2.1 Correction 1: HTTP 429 Retry Policy & Mandatory 30-Second Minimum Delay

#### Initial Phase 4A Finding:
The Phase 4A report suggested a generic exponential backoff starting at 1s, 2s, 4s for all retry scenarios.

#### Corrected Finding & Official Policy:
According to Google Photos Library API official documentation (*Google Photos Developer Guide — Best Practices & Error Handling*):
- **For `5xx` Server Errors**: Clients should retry with exponential backoff starting with a minimum delay of at least **1 second**.
- **For `429` (Rate-Limit / `RESOURCE_EXHAUSTED`) Errors**: Clients must **NOT** retry with sub-second or 1–5 second intervals. Google explicitly mandates a **minimum delay floor of 30 seconds** before attempting the request again.

#### Corrected Phase 4B Retry Architecture:
When an HTTP `429` response is received:
$$\text{Delay}_n = \max\left(30, 30 \times 2^{n-1}\right) + \text{jitter}$$
- **Retry 1**: Wait **30 seconds** + random jitter (0–5s).
- **Retry 2**: Wait **60 seconds** + random jitter (0–5s).
- **Retry 3**: Wait **120 seconds** + random jitter (0–5s).
- **Retry Limit**: Max 3 retries. If still receiving `429`, the worker pauses the entire upload queue and informs the user that the project's daily quota (10,000 requests/day) may be exhausted until midnight Pacific Time.

---

### 2.2 Correction 2: Transparent API Request Calculations (200–300 Videos, 8 MB Chunks)

#### Parameters:
- **Batch Size**: 200 to 300 video files.
- **File Sizes**: 5 MB to 50 MB per file (Average: 25 MB).
- **Chunk Size**: 8 MB ($8 \times 1024 \times 1024 = 8,388,608$ bytes, which is an exact multiple of the required 256 KB Google chunk boundary).

#### Request Breakdown by Type:

1. **Session Initiation (`POST https://photoslibrary.googleapis.com/v1/uploads` with `X-Goog-Upload-Command: start`)**:
   - Exactly **1 request per file**.
   - 200 videos = **200 requests**.
   - 300 videos = **300 requests**.

2. **Binary Chunk Uploads (`POST <session_url>` with `X-Goog-Upload-Command: upload`)**:
   - For a **5 MB file**: $5 \text{ MB} \le 8 \text{ MB} \implies$ **1 chunk request** (`upload, finalize`).
   - For a **25 MB file (Average)**: $\lceil 25 / 8 \rceil = \mathbf{4 \text{ chunk requests}}$ (3 chunks of 8 MB + 1 chunk of 1 MB with `finalize`).
   - For a **50 MB file (Maximum)**: $\lceil 50 / 8 \rceil = \mathbf{7 \text{ chunk requests}}$ (6 chunks of 8 MB + 1 chunk of 2 MB with `finalize`).

3. **Status Query / Resumption Requests (`X-Goog-Upload-Command: query`)**:
   - In healthy network conditions: **0 requests**.
   - On connection interruption: 1 query per interrupted file to fetch received byte offset. Under an assumed 5% packet drop rate: **~10–15 requests**.

4. **Media Item Registration (`POST /v1/mediaItems:batchCreate`)**:
   - Google Photos allows up to **50 upload tokens per request**.
   - Executed **serially** for one user account:
     - For 200 videos: $\lceil 200 / 50 \rceil = \mathbf{4 \text{ requests}}$.
     - For 300 videos: $\lceil 300 / 50 \rceil = \mathbf{6 \text{ requests}}$.

#### Consolidated Workload Table:

| Workload Scenario | Session Init | Chunk Uploads | Query/Resume | batchCreate | Total API Requests | % of Daily Quota (10,000) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **200 videos (5 MB each)** | 200 | 200 | 0 | 4 | **404 requests** | **4.04%** |
| **200 videos (25 MB avg)** | 200 | 800 | 10 | 4 | **1,014 requests** | **10.14%** |
| **200 videos (50 MB max)** | 200 | 1,400 | 10 | 4 | **1,614 requests** | **16.14%** |
| **300 videos (5 MB each)** | 300 | 300 | 0 | 6 | **606 requests** | **6.06%** |
| **300 videos (25 MB avg)** | 300 | 1,200 | 15 | 6 | **1,521 requests** | **15.21%** |
| **300 videos (50 MB max)** | 300 | 2,100 | 15 | 6 | **2,421 requests** | **24.21%** |

#### Conclusion:
Even under the most demanding scenario (300 videos of maximum 50 MB size with intermittent network drops), total requests reach **2,421 requests**, consuming less than **one-quarter (24.21%)** of the standard free daily quota of 10,000 requests.

---

### 2.3 Correction 3: Fact-Checking macOS Keychain vs. Secure Enclave Claims

#### Initial Phase 4A Claim:
Phase 4A stated that Python `keyring` stores tokens protected by the "hardware Secure Enclave".

#### Corrected Technical Reality:
- **How Python `keyring` Operates on macOS**:
  - Uses the backend `keyring.backends.macOS.Keyring`.
  - Interfaces directly with Apple's `Security.framework` via `SecKeychainAddGenericPassword` / `SecKeychainFindGenericPassword` (or `SecItemAdd` / `SecItemCopyMatching`).
- **Where Tokens Are Stored**:
  - Stored inside the user's **macOS Login Keychain database** (`~/Library/Keychains/login.keychain-db`).
  - Encrypted at rest using AES-128 / AES-256 with keys derived from the user's login password.
- **Secure Enclave Truth**:
  - The **Secure Enclave** is an isolated hardware coprocessor used for Touch ID, Face ID, Apple Pay, and hardware-bound private keys (`kSecAttrTokenIDSecureEnclave`).
  - Standard generic passwords stored by third-party Python CLI/desktop apps via `keyring` do **NOT** reside in or use the Secure Enclave for symmetric password encryption.
- **Correction Applied**:
  - All claims attributing generic password encryption to the Secure Enclave are retracted.
  - The security architecture accurately relies on **macOS Login Keychain encryption**, user session access control, and OS-level sandboxing. Tokens are never written to plaintext `.json`, SQLite database files, or logs.

---

### 2.4 Correction 4: Clarifying Deduplication Boundaries (Local Ledger vs. Cloud Library)

#### Initial Phase 4A Implication:
Phase 4A implied that SHA-256 deduplication prevents duplicates in Google Photos.

#### Corrected Limitation:
1. **Scope Limitation**: Because RotateFlow uses `photoslibrary.appendonly`, it has **zero read or search access** to the user's general Google Photos library.
2. **Google Photos API Limitation**: Google's `mediaItems:batchCreate` endpoint does not accept an `upsert` flag or content hash for cloud deduplication.
3. **True Deduplication Scope**:
   - RotateFlow's SHA-256 deduplication is **strictly local** to RotateFlow's SQLite database (`Job.processed_hash`).
   - RotateFlow successfully prevents **itself** from uploading the same processed video twice.
   - RotateFlow **CANNOT** detect if the user previously uploaded the identical file via the Google Photos website, the Google Photos iOS/Android app, Google Drive sync, or another application.
   - If a user previously uploaded the clip through another medium and queues it in RotateFlow, Google Photos may create a duplicate entry in the user's cloud account.

---

### 2.5 Correction 5: Refresh Token Lifetimes (Testing vs. Production Realities)

#### Initial Phase 4A Claim:
Phase 4A claimed that Production refresh tokens "persist indefinitely" or are "permanent".

#### Corrected Policy:
According to Google Identity official documentation (*OAuth 2.0 Token Expiration Policies*):
1. **Publishing Status = "Testing"**:
   - Refresh tokens **expire forcefully after 7 days**.
   - Maximum 100 test user accounts allowed.
2. **Publishing Status = "In Production" (Unverified Personal App)**:
   - Tokens do **NOT** expire automatically every 7 days.
   - However, tokens are **NOT permanent**. A Production refresh token expires or becomes invalid (`invalid_grant`) under any of the following 6 official conditions:
     1. **Inactivity**: The token has not been used for **6 continuous months (180 days)**.
     2. **Token Overwrite Limit**: The user has granted more than **100 refresh tokens** for the same Google Account and client ID (the oldest token is silently revoked).
     3. **Manual Revocation**: The user explicitly removes access in Google Account Settings (`myaccount.google.com/permissions`).
     4. **Password Change**: The user changes their Google Account password (for consumer Gmail accounts).
     5. **Security Hold / Reset**: Google flags suspicious activity on the account.
     6. **Scope Re-authorization**: If the app subsequently requests an altered scope list.

#### Architectural Requirement:
RotateFlow must **never assume a refresh token will work forever**. When calling `token_refresh()`, any `invalid_grant` or `400` error must cleanly reset the UI status to *"Disconnected / Re-authentication Required"* and prompt the user to sign in again.

---

### 2.6 Correction 6: Serial Execution & 50-Item Limit for `mediaItems:batchCreate`

#### Official Specification:
- **Batch Size Limit**: Maximum **50 media items per request**.
- **Concurrency Rule**: Google documentation explicitly states:
  > *"Calls to `mediaItems.batchCreate` should be made sequentially for a user. Do not make concurrent `batchCreate` calls for the same user account."*

#### Implementation Design:
- As chunks are completed and upload tokens collected, RotateFlow buffers up to 50 tokens.
- `batchCreate` is invoked **strictly serially** on a single thread. Concurrent worker threads must never fire simultaneous `batchCreate` requests, preventing concurrency lock collisions and HTTP 429 errors.

---

### 2.7 Correction 7: Lifetimes and Secure Recovery of Upload Tokens & Resumable Sessions

| Artifact | Lifetime | Safe Storage & Recovery Strategy |
| :--- | :---: | :--- |
| **`uploadToken`** | **~24 hours** | Returned upon completion of chunk uploads. Kept in memory buffer or transient SQLite table with timestamp. If not committed to `batchCreate` within 24 hours, it expires and the file must be re-uploaded. |
| **`X-Goog-Upload-URL` (Resumable Session URL)** | **1 to 7 days** | Persisted in SQLite `Job.resumable_session_url` with file permissions `0600`. Upon app restart, RotateFlow sends `X-Goog-Upload-Command: query` to the URL. If active, resumes transmission; if 404 or expired, creates a fresh session. |

---

### 2.8 Confirmation 8: Complete Decoupling from Library Read Permissions

- Confirmed: RotateFlow requires **zero read access** to the user's existing Google Photos library.
- The single requested scope remains:
  `https://www.googleapis.com/auth/photoslibrary.appendonly`
- RotateFlow will not call `mediaItems.list` or attempt to browse photos outside items created by its own session.

---

### 2.9 Confirmation 9: Verification of Costs, Quotas, File Sizes, and Video Formats

| Parameter | Official Google Photos API Specification | RotateFlow Compliance |
| :--- | :--- | :---: |
| **API Cost** | **$0.00** (Free tier; no billing account required) | **Verified** |
| **Project Daily Quota** | **10,000 requests / day** | **Verified** (Peak usage ~2,421 requests) |
| **Maximum Video Size** | **20 GB per video** | **Verified** (RotateFlow clips: 5–50 MB) |
| **Maximum Photo Size** | 200 MB per photo | N/A (Video processing tool) |
| **Supported Video Containers** | MP4, MOV, M4V, 3GP, AVI, MKV, MTS, M2TS, WMV | **Verified** (MP4 and MOV supported) |
| **Supported Video Codecs** | H.264, HEVC (H.265), VP9, AV1, MPEG-4 | **Verified** |

---

## 3. Errata Log for `docs/PHASE4A_GOOGLE_PHOTOS_AUDIT.md`

The following errata entries are formally documented for the Phase 4A report:
1. **Section 3.1 & 6.2 (Retry Delay)**: Updated to reflect mandatory **30-second minimum delay** for HTTP 429 rate-limit errors, distinct from 1-second delay for HTTP 5xx errors.
2. **Section 6.2 (Request Volume)**: Corrected request volume table to explicitly itemize session initiation, 8 MB chunk uploads, query/resume calls, and serial `batchCreate` requests.
3. **Section 7.1 (macOS Keychain)**: Removed claim regarding hardware Secure Enclave encryption for generic password items; accurately specified macOS Login Keychain AES encryption.
4. **Section 4.4 & 10 (Token Expiry)**: Retracted "permanent" claim for Production refresh tokens; itemized the 6 official Google expiration triggers (including 6-month inactivity).
5. **Section 5.5 (Deduplication)**: Clarified that SHA-256 deduplication is strictly local to RotateFlow and cannot detect duplicates in the user's broader Google Photos cloud library.

---

## 4. Final Feasibility Decision

### Decision: **PASS (Confirmed Feasible & Architecturally Sound)**

All 9 technical requirements have been verified against official Google documentation and corrected for technical accuracy.

**Recommendation:** Proceed to **Phase 4B: Google Photos OAuth Integration & Staging Preparation** upon explicit user authorization.
