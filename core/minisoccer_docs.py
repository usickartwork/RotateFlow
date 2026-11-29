"""Mini Soccer Docs website integration client and .env configuration loader."""
import base64
import mimetypes
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Dict, Any
import requests


class MiniSoccerDocsError(Exception):
    """Raised when Mini Soccer Docs configuration or API request fails."""
    pass


@dataclass
class MiniSoccerDocsConfig:
    """Connection configuration loaded from environment or .env."""
    base_url: str
    secret: str


@dataclass
class TeamOption:
    """Team option returned by GET /api/rotateflow/teams."""
    slug: str
    name: str


def file_to_image_data_url(file_path: str) -> Optional[str]:
    """
    Convert a local image file path into a data:image/...;base64,... URL.
    Returns None if file does not exist or cannot be read.
    """
    if not file_path or not os.path.isfile(file_path):
        return None
    try:
        mime_type, _ = mimetypes.guess_type(file_path)
        if not mime_type or not mime_type.startswith("image/"):
            mime_type = "image/jpeg"
        with open(file_path, "rb") as f:
            encoded = base64.b64encode(f.read()).decode("utf-8")
        return f"data:{mime_type};base64,{encoded}"
    except Exception:
        return None


def resolve_venue_image_url(image_val: Optional[str]) -> Optional[str]:
    """
    If image_val is an HTTP/HTTPS URL, returns it as-is.
    If image_val is a local file path, converts it to a data URL.
    """
    if not image_val or not image_val.strip():
        return None
    val = image_val.strip()
    if val.startswith("http://") or val.startswith("https://") or val.startswith("data:"):
        return val
    if os.path.isfile(val):
        data_url = file_to_image_data_url(val)
        return data_url or val
    return val


def _parse_env_file(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            values[key] = val
    except OSError:
        pass
    return values


def load_minisoccer_config(env_path: Optional[str] = None) -> MiniSoccerDocsConfig:
    """
    Loads MINISOCCER_DOCS_URL and MINISOCCER_DOCS_SECRET from os.environ or project .env.
    Environment variables override .env values if present.
    """
    default_env = Path(__file__).resolve().parent.parent / ".env"
    target_env = Path(env_path) if env_path else default_env
    file_vars = _parse_env_file(target_env)

    base_url = (os.environ.get("MINISOCCER_DOCS_URL") or file_vars.get("MINISOCCER_DOCS_URL") or "").strip().rstrip("/")
    secret = (os.environ.get("MINISOCCER_DOCS_SECRET") or file_vars.get("MINISOCCER_DOCS_SECRET") or "").strip()

    # Safely unwrap accidental <...> wrapper if pasted verbatim from docs
    if secret.startswith("<") and secret.endswith(">") and len(secret) > 2:
        secret = secret[1:-1].strip()

    return MiniSoccerDocsConfig(base_url=base_url, secret=secret)


class MiniSoccerDocsClient:
    """HTTP client communicating with Mini Soccer Docs /api/rotateflow endpoints."""

    def __init__(
        self,
        config: Optional[MiniSoccerDocsConfig] = None,
        session: Optional[requests.Session] = None,
    ):
        self.config = config or load_minisoccer_config()
        self.session = session or requests.Session()

    def _validate_config(self) -> None:
        if not self.config.base_url:
            raise MiniSoccerDocsError("MINISOCCER_DOCS_URL is not configured in .env.")
        if not self.config.secret:
            raise MiniSoccerDocsError("MINISOCCER_DOCS_SECRET is not configured in .env.")

    def _headers(self, include_json: bool = False) -> Dict[str, str]:
        headers = {"X-RotateFlow-Secret": self.config.secret}
        if include_json:
            headers["Content-Type"] = "application/json"
        return headers

    def fetch_teams(self, timeout: float = 10.0) -> List[TeamOption]:
        """Fetches team options from GET {MINISOCCER_DOCS_URL}/api/rotateflow/teams."""
        self._validate_config()
        url = f"{self.config.base_url}/api/rotateflow/teams"
        try:
            resp = self.session.get(url, headers=self._headers(), timeout=timeout)
        except requests.RequestException as e:
            raise MiniSoccerDocsError(f"Tidak dapat terhubung ke Mini Soccer Docs ({url}): {e}") from e

        if not (200 <= resp.status_code < 300):
            raise MiniSoccerDocsError(
                f"Gagal mengambil daftar tim ({resp.status_code}): {resp.text[:200]}"
            )

        try:
            data = resp.json()
        except ValueError as e:
            raise MiniSoccerDocsError("Response dari /api/rotateflow/teams bukan JSON yang valid.") from e

        raw_teams = data.get("teams")
        if not isinstance(raw_teams, list):
            raise MiniSoccerDocsError("Field 'teams' tidak ditemukan pada response server.")

        teams: List[TeamOption] = []
        for item in raw_teams:
            if isinstance(item, dict) and item.get("slug") and item.get("name"):
                teams.append(TeamOption(slug=str(item["slug"]), name=str(item["name"])))
        return teams

    def ingest_match(
        self,
        team_slug: str,
        venue_name: str,
        date: str,
        slow_motion_url: str,
        goal_moment_url: str,
        external_match_id: str,
        image_url: Optional[str] = None,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        """Posts match album URLs to POST {MINISOCCER_DOCS_URL}/api/rotateflow/ingest."""
        self._validate_config()
        url = f"{self.config.base_url}/api/rotateflow/ingest"

        payload: Dict[str, Any] = {
            "teamSlug": team_slug,
            "venueName": venue_name,
            "date": date,
            "slowMotionUrl": slow_motion_url,
            "goalMomentUrl": goal_moment_url,
            "externalMatchId": external_match_id,
        }
        if image_url and image_url.strip():
            payload["imageUrl"] = image_url.strip()

        try:
            resp = self.session.post(
                url,
                headers=self._headers(include_json=True),
                json=payload,
                timeout=timeout,
            )
        except requests.RequestException as e:
            raise MiniSoccerDocsError(f"Gagal mengirim data ke website ({url}): {e}") from e

        try:
            data = resp.json()
        except ValueError:
            data = {}

        if not (200 <= resp.status_code < 300) or not data.get("ok"):
            detail = data.get("error") or data.get("message") or resp.text[:200]
            raise MiniSoccerDocsError(
                f"Website menolak data ({resp.status_code}): {detail}"
            )

        return data

    def fetch_venues(self, timeout: float = 10.0) -> List[Dict[str, Any]]:
        """
        Fetches saved venues/arenas from GET {MINISOCCER_DOCS_URL}/api/rotateflow/venues.
        Returns list of venue dicts: [{"id": "...", "name": "...", "city": "...", "imageUrl": "..."}, ...]
        """
        self._validate_config()
        url = f"{self.config.base_url}/api/rotateflow/venues"
        try:
            resp = self.session.get(
                url,
                headers=self._headers(),
                timeout=timeout,
            )
        except requests.RequestException as e:
            raise MiniSoccerDocsError(f"Gagal menghubungkan ke endpoint venues ({url}): {e}") from e

        try:
            data = resp.json()
        except ValueError:
            data = {}

        if not (200 <= resp.status_code < 300) or not data.get("ok", True):
            detail = data.get("error") or data.get("message") or resp.text[:200]
            raise MiniSoccerDocsError(
                f"Gagal memuat daftar arena dari website ({resp.status_code}): {detail}"
            )

        return data.get("venues", [])

    def sync_venues(
        self,
        venues: List[Dict[str, Any]],
        mode: str = "replace",
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        """
        Synchronizes saved venues/arenas to POST {MINISOCCER_DOCS_URL}/api/rotateflow/venues.
        Payload:
        {
          "mode": "replace",
          "venues": [
            {
              "id": "<slug>",
              "name": "<name>",
              "city": "<city>",
              "imageUrl": "<url or data:image/...;base64,...>"
            }
          ]
        }
        """
        self._validate_config()
        url = f"{self.config.base_url}/api/rotateflow/venues"

        payload = {
            "mode": mode,
            "venues": venues,
        }

        try:
            resp = self.session.post(
                url,
                headers=self._headers(include_json=True),
                json=payload,
                timeout=timeout,
            )
        except requests.RequestException as e:
            raise MiniSoccerDocsError(f"Gagal menghubungkan ke endpoint sinkronisasi venue ({url}): {e}") from e

        try:
            data = resp.json()
        except ValueError:
            data = {}

        if not (200 <= resp.status_code < 300) or not data.get("ok", True):
            detail = data.get("error") or data.get("message") or resp.text[:200]
            raise MiniSoccerDocsError(
                f"Gagal sinkronisasi daftar arena ke website ({resp.status_code}): {detail}"
            )

        return data

