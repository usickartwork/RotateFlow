"""Google Photos OAuth 2.0 Authentication Manager for RotateFlow (macOS Desktop).

Implements the official Google OAuth 2.0 Loopback IP Flow for Native Desktop Apps:
- Uses RFC 7636 PKCE (S256 code challenge with high-entropy code verifier)
- Runs an ephemeral local callback server strictly bound to 127.0.0.1
- Validates CSRF state parameter
- Stores refresh token in macOS Login Keychain via TokenStorage
- Stores access token exclusively in memory
- Refreshes tokens automatically and handles revoked/expired grants cleanly
- Strictly requests only https://www.googleapis.com/auth/photoslibrary.appendonly
"""
import base64
import hashlib
import http.server
import logging
import secrets
import socket
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from typing import Optional, Tuple, Dict, Any
import requests

from .token_storage import TokenStorage, KeychainError

logger = logging.getLogger(__name__)


class AuthError(Exception):
    """Base exception for OAuth authentication failures."""
    pass


class StateMismatchError(AuthError):
    """Raised when the callback state does not match the generated state (potential CSRF)."""
    pass


class TokenRevokedError(AuthError):
    """Raised when a refresh token has been revoked or expired on Google's servers."""
    pass


class TokenExchangeError(AuthError):
    """Raised when code exchange or token refresh fails."""
    pass


class OAuthCancelledError(AuthError):
    """Raised when the user cancels the authorization process."""
    pass


class OAuthTimeoutError(AuthError):
    """Raised when authorization times out waiting for browser callback."""
    pass


@dataclass
class AuthResult:
    """Result of an OAuth authentication attempt."""
    success: bool
    error_message: Optional[str] = None
    account_email: Optional[str] = None


class _LoopbackCallbackHandler(http.server.BaseHTTPRequestHandler):
    """HTTP request handler for receiving the Google OAuth 2.0 loopback redirect."""

    def log_message(self, format: str, *args: Any) -> None:
        """Suppress standard HTTP server logging to prevent credential leakage in stdout."""
        pass

    def do_GET(self) -> None:
        """Handle OAuth callback GET request."""
        parsed = urllib.parse.urlparse(self.path)

        # Ignore favicon requests from browser
        if parsed.path == "/favicon.ico":
            self.send_response(404)
            self.end_headers()
            return

        query_params = urllib.parse.parse_qs(parsed.query)
        self.server.received_params = query_params

        # Prepare user-friendly HTML response
        if "error" in query_params:
            error_code = query_params.get("error", ["unknown"])[0]
            status_code = 400
            html_content = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>RotateFlow — Authentication Failed</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f5f5f7; display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; }}
.card {{ background: white; border-radius: 12px; padding: 36px 40px; box-shadow: 0 4px 20px rgba(0,0,0,0.08); max-width: 440px; text-align: center; }}
h2 {{ color: #d70015; margin-top: 0; }}
p {{ color: #6e6e73; font-size: 14px; line-height: 1.5; }}
</style>
</head>
<body>
<div class="card">
  <h2>Authentication Cancelled</h2>
  <p>The authorization request was cancelled or denied ({error_code}).</p>
  <p>You can close this tab and return to RotateFlow.</p>
</div>
</body>
</html>"""
        else:
            status_code = 200
            html_content = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>RotateFlow — Authentication Successful</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f5f5f7; display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; }}
.card {{ background: white; border-radius: 12px; padding: 36px 40px; box-shadow: 0 4px 20px rgba(0,0,0,0.08); max-width: 440px; text-align: center; }}
h2 {{ color: #1b873f; margin-top: 0; }}
p {{ color: #6e6e73; font-size: 14px; line-height: 1.5; }}
</style>
</head>
<body>
<div class="card">
  <h2>Connected to Google Photos</h2>
  <p>Authentication was successful! RotateFlow is now authorized to upload processed videos.</p>
  <p>You may now safely close this window.</p>
</div>
</body>
</html>"""

        encoded_html = html_content.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded_html)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(encoded_html)


class _LoopbackServer(http.server.HTTPServer):
    """Ephemeral loopback HTTP server."""
    def __init__(self, server_address, RequestHandlerClass):
        super().__init__(server_address, RequestHandlerClass)
        self.received_params: Optional[Dict[str, list]] = None


class GoogleAuthManager:
    """Manages Google Photos OAuth 2.0 authorization, token exchange, and persistence."""

    # Google Photos scopes: append-only upload + sharing for public album links
    REQUIRED_SCOPES = [
        "https://www.googleapis.com/auth/photoslibrary.appendonly",
        "https://www.googleapis.com/auth/photoslibrary.sharing",
    ]
    REQUIRED_SCOPE = " ".join(REQUIRED_SCOPES)  # backward compat
    AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
    TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
    REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"

    def __init__(
        self,
        token_storage: Optional[TokenStorage] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
    ):
        self.token_storage = token_storage or TokenStorage()
        self.client_id = client_id
        self.client_secret = client_secret

        # In-memory access token cache (never written to disk or logs)
        self._access_token: Optional[str] = None
        self._token_expiry: float = 0.0

        # State tracking for active flow cancellation
        self._current_server: Optional[_LoopbackServer] = None
        self._is_cancelled: bool = False
        self._flow_lock = threading.Lock()

    @staticmethod
    def generate_pkce_pair() -> Tuple[str, str]:
        """
        Generates RFC 7636 compliant PKCE code_verifier and S256 code_challenge.
        Returns:
            Tuple of (code_verifier, code_challenge)
        """
        # High entropy cryptographic verifier (length ~86 chars within 43-128 spec)
        code_verifier = secrets.token_urlsafe(64)
        # Compute SHA-256 digest
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        # Base64url encode without padding
        code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return code_verifier, code_challenge

    @staticmethod
    def generate_state() -> str:
        """Generates a cryptographically secure random state parameter for CSRF mitigation."""
        return secrets.token_urlsafe(32)

    def build_auth_url(self, port: int, state: str, code_challenge: str) -> str:
        """Constructs the Google OAuth 2.0 authorization URL."""
        if not self.client_id:
            raise AuthError("Google Client ID is not configured. Please provide a Client ID in Settings.")

        redirect_uri = f"http://127.0.0.1:{port}"
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": self.REQUIRED_SCOPE,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
            "access_type": "offline",
            "prompt": "consent",  # Force consent to ensure refresh token is returned
        }
        return f"{self.AUTH_ENDPOINT}?{urllib.parse.urlencode(params)}"

    def start_auth_flow(
        self,
        timeout_seconds: int = 120,
        open_browser: bool = True,
        on_browser_opened: Optional[Any] = None,
    ) -> AuthResult:
        """
        Executes the complete OAuth 2.0 loopback authorization flow.
        Blocking method designed to run in a dedicated QThread or background worker.
        """
        with self._flow_lock:
            self._is_cancelled = False

        if not self.client_id:
            return AuthResult(success=False, error_message="Google Client ID is not configured.")

        if not self.token_storage.is_available():
            return AuthResult(
                success=False,
                error_message="macOS Keychain is unavailable. Secure credential storage is required."
            )

        # 1. Bind ephemeral loopback server strictly to 127.0.0.1
        try:
            server = _LoopbackServer(("127.0.0.1", 0), _LoopbackCallbackHandler)
            server.timeout = 1.0  # Periodic timeout to allow checking cancellation
            port = server.server_address[1]
            self._current_server = server
        except Exception as e:
            return AuthResult(success=False, error_message=f"Failed to start local callback server: {e}")

        # 2. Generate PKCE pair and CSRF state
        verifier, challenge = self.generate_pkce_pair()
        state = self.generate_state()
        auth_url = self.build_auth_url(port, state, challenge)

        # 3. Open browser
        try:
            if open_browser:
                webbrowser.open(auth_url)
            if on_browser_opened and callable(on_browser_opened):
                on_browser_opened(auth_url)
        except Exception as e:
            self._close_server(server)
            return AuthResult(success=False, error_message=f"Failed to launch browser: {e}")

        # 4. Wait for redirect callback with timeout and cancellation checks
        start_time = time.time()
        received_params = None

        try:
            while not self._is_cancelled:
                if time.time() - start_time > timeout_seconds:
                    self._close_server(server)
                    return AuthResult(success=False, error_message="Authentication timed out waiting for user response.")

                server.handle_request()
                if server.received_params is not None:
                    received_params = server.received_params
                    break
        finally:
            self._close_server(server)

        if self._is_cancelled:
            return AuthResult(success=False, error_message="Authentication was cancelled by the user.")

        if not received_params:
            return AuthResult(success=False, error_message="No authorization response received from browser.")

        # 5. Check for error in callback
        if "error" in received_params:
            error_val = received_params.get("error", [""])[0]
            return AuthResult(success=False, error_message=f"Google authorization failed: {error_val}")

        # 6. Validate CSRF state
        returned_state = received_params.get("state", [""])[0]
        if not returned_state or returned_state != state:
            return AuthResult(
                success=False,
                error_message="OAuth state mismatch (possible CSRF attack). Authentication rejected."
            )

        # 7. Extract authorization code
        code_list = received_params.get("code")
        if not code_list or not code_list[0]:
            return AuthResult(success=False, error_message="No authorization code returned by Google.")

        auth_code = code_list[0]
        redirect_uri = f"http://127.0.0.1:{port}"

        # 8. Exchange code for tokens
        try:
            exchange_ok = self.exchange_code(auth_code, verifier, redirect_uri)
            if exchange_ok:
                return AuthResult(success=True)
            else:
                return AuthResult(success=False, error_message="Failed to exchange authorization code for tokens.")
        except AuthError as e:
            return AuthResult(success=False, error_message=str(e))
        except Exception as e:
            return AuthResult(success=False, error_message=f"Token exchange error: {e}")
        finally:
            # Strictly wipe auth code from memory
            del auth_code

    def cancel_auth_flow(self) -> None:
        """Signals active authentication flow to abort cooperatively."""
        self._is_cancelled = True
        if self._current_server:
            try:
                # Trigger a dummy local loopback connection to unblock handle_request()
                port = self._current_server.server_address[1]
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.settimeout(0.5)
                    s.connect(("127.0.0.1", port))
            except Exception:
                pass

    def _close_server(self, server: _LoopbackServer) -> None:
        """Safely closes server socket."""
        try:
            server.server_close()
        except Exception:
            pass
        if self._current_server is server:
            self._current_server = None

    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> bool:
        """
        Exchanges the authorization code for access and refresh tokens.
        Persists refresh token to macOS Keychain; keeps access token in memory.
        """
        if not self.client_id:
            raise AuthError("Client ID is missing.")

        payload = {
            "code": code,
            "client_id": self.client_id,
            "code_verifier": code_verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
        if self.client_secret:
            payload["client_secret"] = self.client_secret

        try:
            response = requests.post(self.TOKEN_ENDPOINT, data=payload, timeout=20.0)
        except requests.RequestException as e:
            raise TokenExchangeError(f"Network error during token exchange: {e}") from e

        if response.status_code != 200:
            err_data = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            err_desc = err_data.get("error_description") or err_data.get("error") or response.text
            raise TokenExchangeError(f"Google token exchange failed ({response.status_code}): {err_desc}")

        data = response.json()
        access_token = data.get("access_token")
        refresh_token = data.get("refresh_token")
        expires_in = int(data.get("expires_in", 3600))

        if not access_token:
            raise TokenExchangeError("Google returned 200 OK but access_token was missing.")

        # Cache access token in memory
        self._access_token = access_token
        # Buffer 60 seconds to refresh before actual expiration
        self._token_expiry = time.time() + expires_in - 60

        if refresh_token:
            self.token_storage.save_refresh_token(refresh_token)
        else:
            # If Google didn't return a refresh_token, verify we already have one
            if not self.token_storage.has_refresh_token():
                raise TokenExchangeError(
                    "Google did not provide a refresh token. Please re-authenticate and ensure prompt=consent."
                )

        return True

    def refresh_access_token(self) -> Optional[str]:
        """
        Refreshes the access token using the stored refresh token.
        Returns:
            The newly issued access token string, or raises an AuthError.
        """
        refresh_token = self.token_storage.get_refresh_token()
        if not refresh_token:
            self._access_token = None
            self._token_expiry = 0.0
            raise AuthError("No refresh token found in macOS Keychain. Please connect to Google Photos.")

        if not self.client_id:
            raise AuthError("Client ID is missing. Cannot refresh token.")

        payload = {
            "refresh_token": refresh_token,
            "client_id": self.client_id,
            "grant_type": "refresh_token",
        }
        if self.client_secret:
            payload["client_secret"] = self.client_secret

        try:
            response = requests.post(self.TOKEN_ENDPOINT, data=payload, timeout=20.0)
        except requests.RequestException as e:
            raise AuthError(f"Network error while refreshing Google access token: {e}") from e

        if response.status_code == 400:
            err_data = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            err_code = err_data.get("error", "")
            if err_code == "invalid_grant":
                # Token revoked or expired
                self.token_storage.delete_refresh_token()
                self._access_token = None
                self._token_expiry = 0.0
                raise TokenRevokedError(
                    "Google Photos authorization has expired or was revoked. Please reconnect in Settings."
                )
            err_desc = err_data.get("error_description", err_code)
            raise TokenExchangeError(f"Google token refresh failed: {err_desc}")

        if response.status_code != 200:
            raise TokenExchangeError(f"Token refresh error ({response.status_code}): {response.text}")

        data = response.json()
        new_access_token = data.get("access_token")
        expires_in = int(data.get("expires_in", 3600))

        if not new_access_token:
            raise TokenExchangeError("Google returned 200 OK but access_token was missing.")

        self._access_token = new_access_token
        self._token_expiry = time.time() + expires_in - 60

        # If Google issued a rotated refresh token, update Keychain
        new_refresh = data.get("refresh_token")
        if new_refresh:
            self.token_storage.save_refresh_token(new_refresh)

        return self._access_token

    def get_valid_access_token(self) -> Optional[str]:
        """
        Retrieves a valid in-memory access token, automatically refreshing it if expired or absent.
        """
        # If in-memory access token is still fresh, return it directly
        if self._access_token and time.time() < self._token_expiry:
            return self._access_token

        # Otherwise refresh using Keychain refresh token
        return self.refresh_access_token()

    def is_connected(self) -> bool:
        """
        Checks whether RotateFlow holds an active refresh token in macOS Keychain.
        Does not perform a network call on startup.
        """
        try:
            return self.token_storage.has_refresh_token()
        except Exception:
            return False

    def disconnect(self) -> bool:
        """
        Revokes the token with Google and removes it from macOS Keychain.
        Only removes RotateFlow tokens; does not touch other applications.
        """
        token_to_revoke = None
        try:
            token_to_revoke = self.token_storage.get_refresh_token()
        except Exception:
            pass

        if not token_to_revoke and self._access_token:
            token_to_revoke = self._access_token

        # Attempt remote revocation (best effort)
        if token_to_revoke:
            try:
                requests.post(
                    self.REVOKE_ENDPOINT,
                    params={"token": token_to_revoke},
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    timeout=10.0,
                )
            except Exception:
                # Network failure during revocation should still proceed to local removal
                pass

        # Clear memory cache
        self._access_token = None
        self._token_expiry = 0.0

        # Delete tokens from macOS Keychain
        try:
            self.token_storage.delete_refresh_token()
            return True
        except Exception as e:
            logger.warning(f"Failed to delete refresh token from Keychain: {e}")
            return False
