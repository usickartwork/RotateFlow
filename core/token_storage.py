"""Secure token storage using native macOS Keychain via Python keyring.

Stores OAuth refresh tokens securely in the user's macOS Login Keychain.
Access tokens are kept strictly in memory.
Never stores credentials in plaintext files, SQLite, or logs.
"""
import logging
from typing import Optional
import keyring
import keyring.errors

logger = logging.getLogger(__name__)


class KeychainError(Exception):
    """Raised when macOS Keychain operations fail or Keychain is unavailable."""
    pass


class TokenStorage:
    """Manages credentials in macOS Keychain with complete isolation."""

    SERVICE_NAME = "com.rotateflow.app"
    REFRESH_TOKEN_ACCOUNT = "google_photos_refresh_token"
    CLIENT_SECRET_ACCOUNT = "google_photos_client_secret"

    def __init__(self, service_name: str = SERVICE_NAME):
        self.service_name = service_name

    def is_available(self) -> bool:
        """Checks if a viable OS keychain backend is available and active."""
        try:
            backend = keyring.get_keyring()
            if backend is None:
                return False
            backend_name = type(backend).__name__
            if "fail" in backend_name.lower():
                return False
            return True
        except Exception:
            return False

    def _ensure_keychain(self) -> None:
        """Validates keychain backend availability before performing an operation."""
        if not self.is_available():
            raise KeychainError(
                "macOS Keychain is unavailable. Secure credential storage cannot proceed. "
                "RotateFlow strictly prohibits fallback to plaintext storage."
            )

    def save_refresh_token(self, refresh_token: str, account: str = REFRESH_TOKEN_ACCOUNT) -> None:
        """Saves OAuth refresh token to macOS Keychain."""
        self._ensure_keychain()
        if not refresh_token or not refresh_token.strip():
            raise ValueError("Refresh token cannot be empty.")
        try:
            keyring.set_password(self.service_name, account, refresh_token.strip())
        except Exception as e:
            raise KeychainError(f"Failed to save refresh token to macOS Keychain: {e}") from e

    def get_refresh_token(self, account: str = REFRESH_TOKEN_ACCOUNT) -> Optional[str]:
        """Retrieves OAuth refresh token from macOS Keychain."""
        self._ensure_keychain()
        try:
            token = keyring.get_password(self.service_name, account)
            return token if token else None
        except Exception as e:
            raise KeychainError(f"Failed to read refresh token from macOS Keychain: {e}") from e

    def delete_refresh_token(self, account: str = REFRESH_TOKEN_ACCOUNT) -> bool:
        """Deletes OAuth refresh token from macOS Keychain. Returns True if deleted or already absent."""
        self._ensure_keychain()
        try:
            keyring.delete_password(self.service_name, account)
            return True
        except keyring.errors.PasswordDeleteError:
            # Token does not exist in keychain
            return False
        except Exception as e:
            # Check if underlying error was "not found"
            err_msg = str(e).lower()
            if "not found" in err_msg or "item not found" in err_msg or "code: -25300" in err_msg:
                return False
            raise KeychainError(f"Failed to delete refresh token from macOS Keychain: {e}") from e

    def has_refresh_token(self, account: str = REFRESH_TOKEN_ACCOUNT) -> bool:
        """Checks whether a refresh token exists in macOS Keychain."""
        try:
            return self.get_refresh_token(account) is not None
        except Exception:
            return False

    def save_client_secret(self, client_secret: str, account: str = CLIENT_SECRET_ACCOUNT) -> None:
        """Optionally stores client secret in macOS Keychain instead of plaintext."""
        self._ensure_keychain()
        if not client_secret or not client_secret.strip():
            raise ValueError("Client secret cannot be empty.")
        try:
            keyring.set_password(self.service_name, account, client_secret.strip())
        except Exception as e:
            raise KeychainError(f"Failed to save client secret to macOS Keychain: {e}") from e

    def get_client_secret(self, account: str = CLIENT_SECRET_ACCOUNT) -> Optional[str]:
        """Retrieves stored client secret from macOS Keychain."""
        self._ensure_keychain()
        try:
            secret = keyring.get_password(self.service_name, account)
            return secret if secret else None
        except Exception as e:
            raise KeychainError(f"Failed to read client secret from macOS Keychain: {e}") from e

    def delete_client_secret(self, account: str = CLIENT_SECRET_ACCOUNT) -> bool:
        """Deletes stored client secret from macOS Keychain."""
        self._ensure_keychain()
        try:
            keyring.delete_password(self.service_name, account)
            return True
        except keyring.errors.PasswordDeleteError:
            return False
        except Exception as e:
            err_msg = str(e).lower()
            if "not found" in err_msg or "code: -25300" in err_msg:
                return False
            raise KeychainError(f"Failed to delete client secret from macOS Keychain: {e}") from e

    def clear_all_tokens(self) -> None:
        """Deletes all RotateFlow tokens from macOS Keychain."""
        self.delete_refresh_token(self.REFRESH_TOKEN_ACCOUNT)
        self.delete_client_secret(self.CLIENT_SECRET_ACCOUNT)
