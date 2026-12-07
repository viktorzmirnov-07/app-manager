"""Portable launcher profiles and per-user runtime files."""
import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
DATA = Path(os.environ.get("APP_MANAGER_DATA_DIR") or LOCAL / "AppManager").resolve()
OVERRIDES = Path(os.environ.get("APP_MANAGER_APPS") or ROOT / "apps.local.json")
KEY_FILE = Path(os.environ.get("APP_MANAGER_KEY_FILE") or DATA / "internal.key")
PORT = int(os.environ.get("APP_MANAGER_PORT", "8092"))
PROXIED = frozenset({"bridge"})


def internal_key():
    """Install a fully written random key once, including across concurrent startups."""
    if not KEY_FILE.exists():
        if os.environ.get("APP_MANAGER_KEY_FILE"):
            raise FileNotFoundError("The configured existing hub key file is missing.")
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=KEY_FILE.parent, delete=False) as tmp:
            tmp.write(secrets.token_hex(32).encode("ascii"))
        try:
            os.link(tmp.name, KEY_FILE)
        except FileExistsError:
            pass
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    key = KEY_FILE.read_text(encoding="ascii").strip()
    if len(key) < 32:
        raise ValueError("The hub key file is empty or too short.")
    return key


def local_service_url(url):
    parsed = urlsplit(url)
    return (parsed.scheme in {"http", "https"} and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            and parsed.username is None and parsed.password is None)


def load_apps(*, catalog=ROOT / "apps.json", overrides=OVERRIDES, apps_root=None):
    profiles = {}
    for file in (catalog, overrides):
        if file == overrides and not file.exists():
            continue
        entries = json.loads(file.read_text(encoding="utf-8-sig"))
        if not isinstance(entries, list):
            raise ValueError(f"{file.name} must contain an array of app profiles.")
        seen = set()
        for entry in entries:
            app_id = entry["id"]
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", app_id) or app_id in seen:
                raise ValueError(f"Invalid or duplicate app ID in {file.name}.")
            seen.add(app_id)
            profiles.setdefault(app_id, {}).update(entry)
    base = Path(apps_root or os.environ.get("APP_MANAGER_APPS_ROOT") or ROOT.parent).resolve()
    result = {}
    for app_id, profile in profiles.items():
        if not profile.get("enabled", True):
            continue
        paths = {"{appsRoot}": str(base), "{root}": str(ROOT), "{localAppData}": str(LOCAL)}

        def expand(value):
            for placeholder, path in paths.items():
                value = value.replace(placeholder, path)
            return os.path.expanduser(value)

        cwd = Path(expand(profile.get("cwd", "{appsRoot}")))
        cwd = (base / cwd).resolve()
        paths["{cwd}"] = str(cwd)
        profile["cwd"] = str(cwd)
        for option in ("command", "openCommand", "helpers"):
            if option in profile:
                profile[option] = [expand(arg) for arg in profile[option]]
        for option in ("match", "matchDirectory", "requires"):
            if option in profile:
                profile[option] = expand(profile[option])
        if "env" in profile:
            profile["env"] = {k: expand(v) for k, v in profile["env"].items()}
        if profile.get("kind", "process") not in {"link", "process"}:
            raise ValueError(f"Unknown profile kind for {app_id}.")
        if profile.get("kind") == "link":
            if app_id in {"bridge", "gallery", "screening"} or not profile.get("url"):
                raise ValueError(f"{app_id} requires a URL and a dedicated ID for a website link.")
        elif not profile.get("command") or not (profile.get("match") or profile.get("matchNames")):
            raise ValueError(f"{app_id} requires a launch command and a process matcher.")
        if app_id in PROXIED:
            if not local_service_url(profile["health"]) or not local_service_url(profile["proxyUrl"]):
                raise ValueError(f"{app_id} requires a loopback health URL and proxy URL.")
        if app_id in {"gallery", "screening"}:
            if not all(local_service_url(profile[field]) for field in ("url", "health")):
                raise ValueError(f"{app_id} requires loopback app and health URLs.")
            for field in ("url", "tailnetUrl"):
                if profile.get(field):
                    parsed = urlsplit(profile[field])
                    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                            or parsed.password or parsed.query or parsed.fragment):
                        raise ValueError(f"{app_id}.{field} must be an absolute application base URL.")
        for option in ("url", "openUrl"):
            value = profile.get(option)
            if value and urlsplit(value).scheme not in ("https", "http"):
                raise ValueError(f"{app_id}.{option} must be an HTTP or HTTPS URL.")
        result[app_id] = profile
    return result
