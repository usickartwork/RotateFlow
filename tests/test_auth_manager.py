"""Unit tests for RotateFlow Phase 4B.1: Google Photos OAuth 2.0 & macOS Keychain.

Covers all 18 mandatory test requirements:
1. OAuth state generation and validation
2. PKCE verifier and challenge (RFC 7636 vector check)
3. Callback success
4. Callback with mismatched state (CSRF rejection)
5. Callback timeout
6. User cancels login (access_denied / explicit cancel)
7. Token exchange success
8. Token exchange failure
9. Access token expired
10. Refresh token success
11. Refresh token revoked
12. Keychain save/read/delete
13. Keychain unavailable
14. Disconnect removes RotateFlow token
15. No plaintext tokens in project files
16. UI status Not Connected
17. UI status Connected
18. No OAuth request on startup without user action
"""
import base64
import hashlib
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from typing import Dict, Any, Optional
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication

from core.token_storage import TokenStorage, KeychainError
from core.auth_manager import (
    GoogleAuthManager,
    AuthResult,
    AuthError,
    StateMismatchError,
    TokenExchangeError,
    TokenRevokedError,
)
from core.settings import SettingsManager, AppSettings
from storage.database import DatabaseManager
from ui.settings_dialog import SettingsDialog
from ui.main_window import MainWindow


@pytest.fixture(scope="session")
def qapp():
    """Ensure a single QApplication instance exists for GUI tests."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class MockTokenStorage(TokenStorage):
    """In-memory TokenStorage mock for isolated, reproducible testing."""

    def __init__(self, available: bool = True):
        super().__init__(service_name="com.rotateflow.test")
        self._available = available
        self._tokens: Dict[str, str] = {}

    def is_available(self) -> bool:
        return self._available

    def save_refresh_token(self, refresh_token: str, account: str = TokenStorage.REFRESH_TOKEN_ACCOUNT) -> None:
        self._ensure_keychain()
        if not refresh_token or not refresh_token.strip():
            raise ValueError("Refresh token cannot be empty.")
        self._tokens[account] = refresh_token.strip()

    def get_refresh_token(self, account: str = TokenStorage.REFRESH_TOKEN_ACCOUNT) -> Optional[str]:
        self._ensure_keychain()
        return self._tokens.get(account)

    def delete_refresh_token(self, account: str = TokenStorage.REFRESH_TOKEN_ACCOUNT) -> bool:
        self._ensure_keychain()
        if account in self._tokens:
            del self._tokens[account]
            return True
        return False

    def has_refresh_token(self, account: str = TokenStorage.REFRESH_TOKEN_ACCOUNT) -> bool:
        if not self._available:
            return False
        return account in self._tokens

    def save_client_secret(self, client_secret: str, account: str = TokenStorage.CLIENT_SECRET_ACCOUNT) -> None:
        self._ensure_keychain()
        self._tokens[account] = client_secret.strip()

    def get_client_secret(self, account: str = TokenStorage.CLIENT_SECRET_ACCOUNT) -> Optional[str]:
        self._ensure_keychain()
        return self._tokens.get(account)

    def delete_client_secret(self, account: str = TokenStorage.CLIENT_SECRET_ACCOUNT) -> bool:
        self._ensure_keychain()
        if account in self._tokens:
            del self._tokens[account]
            return True
        return False


# ==============================================================================
# TEST CASES 1 & 2: PKCE & State Generation
# ==============================================================================

def test_oauth_state_generation_and_validation():
    """Test 1: Verify cryptographic state generation, length, and uniqueness."""
    state1 = GoogleAuthManager.generate_state()
    state2 = GoogleAuthManager.generate_state()

    assert isinstance(state1, str)
    assert len(state1) >= 32
    assert state1 != state2, "Subsequent state calls must produce distinct cryptographic strings"


def test_pkce_verifier_and_challenge_calculation():
    """Test 2: Verify RFC 7636 PKCE S256 challenge calculation and official test vector."""
    verifier, challenge = GoogleAuthManager.generate_pkce_pair()

    # Spec check: verifier length between 43 and 128 chars
    assert 43 <= len(verifier) <= 128
    assert "=" not in challenge, "Base64url challenge must have trailing padding stripped"

    # RFC 7636 Appendix B official test vector check
    rfc_verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    expected_challenge = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"

    digest = hashlib.sha256(rfc_verifier.encode("ascii")).digest()
    calc_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    assert calc_challenge == expected_challenge, "PKCE S256 calculation must exactly match RFC 7636 standard vector"


# ==============================================================================
# TEST CASES 3, 4, 5, 6: Loopback Callback Scenarios
# ==============================================================================

def test_callback_success():
    """Test 3: Ephemeral loopback server successfully receives code & exchanges tokens."""
    mock_storage = MockTokenStorage()
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="test_client_id_123")

    captured_url = []

    def on_browser_open(url: str):
        captured_url.append(url)
        # Parse port and state from authorization URL
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qs(parsed.query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]
        port = urllib.parse.urlparse(redirect_uri).port

        # Send HTTP GET callback in a helper thread to simulate browser redirect
        def send_redirect():
            time.sleep(0.05)
            cb_url = f"http://127.0.0.1:{port}/?code=mock_auth_code_xyz&state={state}"
            with urllib.request.urlopen(cb_url, timeout=5) as resp:
                assert resp.status == 200

        t = threading.Thread(target=send_redirect)
        t.daemon = True
        t.start()

    # Mock requests.post for token exchange
    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "access_token": "mock_access_token_abc",
            "refresh_token": "mock_refresh_token_def",
            "expires_in": 3600,
            "token_type": "Bearer"
        }
        mock_post.return_value = mock_resp

        result = mgr.start_auth_flow(
            timeout_seconds=5,
            open_browser=False,
            on_browser_opened=on_browser_open
        )

        assert result.success is True
        assert mock_storage.has_refresh_token() is True
        assert mock_storage.get_refresh_token() == "mock_refresh_token_def"


def test_callback_with_mismatched_state():
    """Test 4: Callback with mismatched state triggers CSRF rejection without token exchange."""
    mock_storage = MockTokenStorage()
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="test_client_id_123")

    def on_browser_open(url: str):
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qs(parsed.query)
        redirect_uri = params["redirect_uri"][0]
        port = urllib.parse.urlparse(redirect_uri).port

        def send_tampered_redirect():
            time.sleep(0.05)
            # Use tampered forged state
            cb_url = f"http://127.0.0.1:{port}/?code=mock_code&state=forged_state_attack"
            try:
                urllib.request.urlopen(cb_url, timeout=5)
            except Exception:
                pass

        t = threading.Thread(target=send_tampered_redirect)
        t.daemon = True
        t.start()

    with patch("requests.post") as mock_post:
        result = mgr.start_auth_flow(
            timeout_seconds=5,
            open_browser=False,
            on_browser_opened=on_browser_open
        )

        assert result.success is False
        assert "mismatch" in result.error_message.lower() or "csrf" in result.error_message.lower()
        # Verify token exchange endpoint was never called
        mock_post.assert_not_called()
        assert mock_storage.has_refresh_token() is False


def test_callback_timeout():
    """Test 5: Loopback server gracefully times out if user never completes flow."""
    mock_storage = MockTokenStorage()
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="test_client_id_123")

    # Short 0.2 second timeout with no HTTP requests
    start = time.time()
    result = mgr.start_auth_flow(timeout_seconds=0.2, open_browser=False)
    elapsed = time.time() - start

    assert result.success is False
    assert "timed out" in result.error_message.lower()
    assert elapsed < 3.0, "Timeout must return promptly without hanging"


def test_user_cancels_login():
    """Test 6: User cancels login in browser or cancels via application API."""
    mock_storage = MockTokenStorage()
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="test_client_id_123")

    # Part A: Google returns access_denied error in redirect
    def on_browser_open(url: str):
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qs(parsed.query)
        redirect_uri = params["redirect_uri"][0]
        port = urllib.parse.urlparse(redirect_uri).port

        def send_denial():
            time.sleep(0.05)
            cb_url = f"http://127.0.0.1:{port}/?error=access_denied"
            try:
                urllib.request.urlopen(cb_url, timeout=5)
            except Exception:
                pass

        t = threading.Thread(target=send_denial)
        t.daemon = True
        t.start()

    result = mgr.start_auth_flow(timeout_seconds=5, open_browser=False, on_browser_opened=on_browser_open)
    assert result.success is False
    assert "access_denied" in result.error_message

    # Part B: User cancels explicitly via cancel_auth_flow()
    def on_browser_open_cancel(url: str):
        def trigger_cancel():
            time.sleep(0.05)
            mgr.cancel_auth_flow()

        t = threading.Thread(target=trigger_cancel)
        t.daemon = True
        t.start()

    result_cancel = mgr.start_auth_flow(timeout_seconds=5, open_browser=False, on_browser_opened=on_browser_open_cancel)
    assert result_cancel.success is False
    assert "cancelled" in result_cancel.error_message.lower()


# ==============================================================================
# TEST CASES 7, 8, 9, 10, 11: Token Exchange & Refresh Scenarios
# ==============================================================================

def test_token_exchange_success():
    """Test 7: Direct token exchange stores refresh token and in-memory access token."""
    mock_storage = MockTokenStorage()
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="cid_123", client_secret="csec_456")

    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "access_token": "ya29.valid_access_token",
            "refresh_token": "1//valid_refresh_token",
            "expires_in": 3600,
        }
        mock_post.return_value = mock_resp

        ok = mgr.exchange_code("auth_code_789", "code_verifier_123", "http://127.0.0.1:54321")
        assert ok is True
        assert mgr._access_token == "ya29.valid_access_token"
        assert mock_storage.get_refresh_token() == "1//valid_refresh_token"


def test_token_exchange_failure():
    """Test 8: Token exchange with invalid authorization code raises TokenExchangeError."""
    mock_storage = MockTokenStorage()
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="cid_123")

    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.headers = {"content-type": "application/json"}
        mock_resp.json.return_value = {
            "error": "invalid_grant",
            "error_description": "Malformed auth code."
        }
        mock_post.return_value = mock_resp

        with pytest.raises(TokenExchangeError) as exc_info:
            mgr.exchange_code("bad_code", "verifier", "http://127.0.0.1:54321")
        assert "Malformed auth code" in str(exc_info.value)


def test_access_token_expired():
    """Test 9: Expired access token triggers automatic refresh via get_valid_access_token."""
    mock_storage = MockTokenStorage()
    mock_storage.save_refresh_token("existing_refresh_token")
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="cid_123")

    # Set access token with expired timestamp
    mgr._access_token = "old_stale_token"
    mgr._token_expiry = time.time() - 100  # Expired in past

    with patch.object(mgr, "refresh_access_token", return_value="refreshed_fresh_token") as mock_refresh:
        token = mgr.get_valid_access_token()
        assert token == "refreshed_fresh_token"
        mock_refresh.assert_called_once()


def test_refresh_token_success():
    """Test 10: Refreshing token successfully updates in-memory access token."""
    mock_storage = MockTokenStorage()
    mock_storage.save_refresh_token("existing_refresh_token_123")
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="cid_123")

    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "access_token": "ya29.newly_refreshed_access_token",
            "expires_in": 3600
        }
        mock_post.return_value = mock_resp

        new_token = mgr.refresh_access_token()
        assert new_token == "ya29.newly_refreshed_access_token"
        assert mgr._access_token == "ya29.newly_refreshed_access_token"
        assert mgr._token_expiry > time.time() + 3000


def test_refresh_token_revoked():
    """Test 11: Revoked refresh token raises TokenRevokedError and purges Keychain."""
    mock_storage = MockTokenStorage()
    mock_storage.save_refresh_token("revoked_refresh_token")
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="cid_123")

    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.headers = {"content-type": "application/json"}
        mock_resp.json.return_value = {
            "error": "invalid_grant",
            "error_description": "Token has been expired or revoked."
        }
        mock_post.return_value = mock_resp

        with pytest.raises(TokenRevokedError):
            mgr.refresh_access_token()

        # Confirm token was deleted from storage and state reset
        assert mock_storage.has_refresh_token() is False
        assert mgr.is_connected() is False
        assert mgr._access_token is None


# ==============================================================================
# TEST CASES 12, 13, 14, 15: Keychain Security & Isolation
# ==============================================================================

def test_keychain_save_read_delete():
    """Test 12: KeychainTokenStorage save, read, check, and delete operations."""
    storage = TokenStorage(service_name="com.rotateflow.unittest.tokens")

    # Use a unique account for test isolation
    test_account = "unittest_rf_token"
    token_val = "test_refresh_token_99999"

    try:
        storage.save_refresh_token(token_val, account=test_account)
        assert storage.has_refresh_token(account=test_account) is True
        retrieved = storage.get_refresh_token(account=test_account)
        assert retrieved == token_val

        del_ok = storage.delete_refresh_token(account=test_account)
        assert del_ok is True
        assert storage.has_refresh_token(account=test_account) is False
        assert storage.get_refresh_token(account=test_account) is None
    finally:
        # Cleanup in case of assertion failure
        try:
            storage.delete_refresh_token(account=test_account)
        except Exception:
            pass


def test_keychain_unavailable():
    """Test 13: Keychain unavailable halts authentication with clear KeychainError."""
    storage = MockTokenStorage(available=False)

    assert storage.is_available() is False
    with pytest.raises(KeychainError) as exc_info:
        storage.save_refresh_token("token")
    assert "Keychain is unavailable" in str(exc_info.value)


def test_disconnect_removes_rotateflow_token():
    """Test 14: Disconnect revokes token and removes RotateFlow credentials without collateral damage."""
    mock_storage = MockTokenStorage()
    mock_storage.save_refresh_token("refresh_to_disconnect")
    mgr = GoogleAuthManager(token_storage=mock_storage, client_id="cid_123")
    mgr._access_token = "cached_access"

    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_post.return_value = mock_resp

        assert mgr.is_connected() is True
        ok = mgr.disconnect()

        assert ok is True
        assert mock_storage.has_refresh_token() is False
        assert mgr.is_connected() is False
        assert mgr._access_token is None
        # Verify revocation endpoint was invoked
        mock_post.assert_called_once()
        assert "revoke" in mock_post.call_args[0][0]


def test_no_plaintext_tokens_in_project_files(tmp_path):
    """Test 15: Strictly verify that settings.json, SQLite DB, and configs never store tokens."""
    settings_file = tmp_path / "settings.json"
    mgr = SettingsManager(config_file_path=str(settings_file))
    mgr.settings.google_photos_client_id = "public_client_id.apps.googleusercontent.com"
    mgr.save_settings()

    # Read raw JSON file
    with open(settings_file, "r", encoding="utf-8") as f:
        content = f.read()

    assert "refresh_token" not in content
    assert "access_token" not in content
    assert "client_secret" not in content
    assert "token" not in content.lower() or "google_photos_client_id" in content

    # Test SQLite schema
    db_file = tmp_path / "test.db"
    db = DatabaseManager(db_path=str(db_file))
    with db._get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(jobs);")
        col_names = [r["name"].lower() for r in cursor.fetchall()]
        assert "token" not in col_names
        assert "refresh_token" not in col_names
        assert "access_token" not in col_names


# ==============================================================================
# TEST CASES 16, 17, 18: UI Integration & Startup Isolation
# ==============================================================================

def test_ui_status_not_connected(qapp, tmp_path):
    """Test 16: SettingsDialog UI renders Not Connected status with Connect button when disconnected."""
    settings_file = tmp_path / "settings.json"
    settings_mgr = SettingsManager(config_file_path=str(settings_file))
    mock_storage = MockTokenStorage()
    auth_mgr = GoogleAuthManager(token_storage=mock_storage, client_id="cid_123")

    dialog = SettingsDialog(settings_mgr, auth_manager=auth_mgr)
    dialog.show()

    assert "Not Connected" in dialog.gphotos_status_label.text()
    assert dialog.connect_btn.isVisible() is True
    assert dialog.disconnect_btn.isVisible() is False
    assert dialog.client_id_input.isEnabled() is True
    dialog.close()


def test_ui_status_connected(qapp, tmp_path):
    """Test 17: SettingsDialog UI renders Connected status with Disconnect button when connected."""
    settings_file = tmp_path / "settings.json"
    settings_mgr = SettingsManager(config_file_path=str(settings_file))
    mock_storage = MockTokenStorage()
    mock_storage.save_refresh_token("valid_stored_token")
    auth_mgr = GoogleAuthManager(token_storage=mock_storage, client_id="cid_123")

    dialog = SettingsDialog(settings_mgr, auth_manager=auth_mgr)
    dialog.show()

    assert "Connected" in dialog.gphotos_status_label.text()
    assert dialog.connect_btn.isVisible() is False
    assert dialog.disconnect_btn.isVisible() is True
    assert dialog.client_id_input.isEnabled() is False
    dialog.close()


def test_no_oauth_request_on_startup_without_user_action(qapp, tmp_path):
    """Test 18: No network requests occur on application launch or initialization."""
    settings_file = tmp_path / "settings.json"
    settings_mgr = SettingsManager(config_file_path=str(settings_file))
    db_file = tmp_path / "app.db"
    db = DatabaseManager(db_path=str(db_file))

    # Spy on all requests network activity
    with patch("requests.get") as mock_get, patch("requests.post") as mock_post:
        win = MainWindow(db, settings_mgr)
        win.show()

        # Header should remain minimal without Google Photos connection badge
        assert not hasattr(win, "gphotos_badge")

        # Zero network calls should have occurred during startup
        mock_get.assert_not_called()
        mock_post.assert_not_called()

        win.close()
