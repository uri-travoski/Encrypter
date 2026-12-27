"""Check the private Encrypter repository for stable releases."""
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from vault_backend import VaultError, _atomic_write, _private_directory, _read


APP_VERSION = "1.0.0"
REPOSITORY = "uri-travoski/Encrypter"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
RELEASE_API = f"/repos/{REPOSITORY}/releases/latest"
CHECK_INTERVAL = 24 * 60 * 60
MAX_RESPONSE = 1024 * 1024
_VERSION_TAG = re.compile(r"v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
_FINE_GRAINED_TOKEN = re.compile(r"github_pat_[a-zA-Z0-9_]{1,256}")


class UpdateUnavailable(Exception):
    pass


def release_version(tag):
    match = _VERSION_TAG.fullmatch(tag) if isinstance(tag, str) else None
    return tuple(map(int, match.groups())) if match else None


def newer_release(body):
    if len(body) > MAX_RESPONSE:
        raise UpdateUnavailable
    try:
        release = json.loads(body)
    except (ValueError, UnicodeError):
        raise UpdateUnavailable from None
    if not isinstance(release, dict) or not all(
        type(release.get(key)) is bool for key in ("draft", "prerelease")
    ):
        raise UpdateUnavailable
    if release["draft"] or release["prerelease"]:
        return None
    tag = release.get("tag_name")
    version = release_version(tag)
    if version and version > release_version(f"v{APP_VERSION}"):
        return tag
    return None


def release_url(tag):
    if not release_version(tag):
        raise ValueError("Invalid release tag.")
    return f"{RELEASES_URL}/tag/{tag}"


def _gh_release():
    gh = shutil.which("gh")
    if not gh:
        raise UpdateUnavailable
    env = {**os.environ, "GH_PROMPT_DISABLED": "1"}
    env.pop("GH_DEBUG", None)
    try:
        result = subprocess.run(
            [gh, "api", "--hostname", "github.com", "--method", "GET", RELEASE_API],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=8, env=env, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise UpdateUnavailable from None
    return newer_release(result.stdout)


def _secret_schema():
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret

    schema = Secret.Schema.new("local.Encrypter.Updates", Secret.SchemaFlags.NONE,
                               {"repository": Secret.SchemaAttributeType.STRING})
    return Secret, schema, {"repository": REPOSITORY}


def valid_token(token):
    return isinstance(token, str) and bool(_FINE_GRAINED_TOKEN.fullmatch(token))


def store_token(token):
    if not valid_token(token):
        raise ValueError("Enter a fine-grained GitHub token beginning with github_pat_.")
    Secret, schema, attributes = _secret_schema()
    if not Secret.password_store_sync(schema, attributes, Secret.COLLECTION_DEFAULT,
                                      "Encrypter release checks", token, None):
        raise UpdateUnavailable


def clear_token():
    Secret, schema, attributes = _secret_schema()
    Secret.password_clear_sync(schema, attributes, None)


def _stored_token():
    Secret, schema, attributes = _secret_schema()
    service = Secret.Service.get_sync(Secret.ServiceFlags.NONE, None)
    items = service.search_sync(schema, attributes, Secret.SearchFlags.LOAD_SECRETS, None)
    for item in items:
        secret = item.get_secret()
        if secret is not None:
            return secret.get_text()
    return None


def _token_release(token):
    if not valid_token(token):
        raise UpdateUnavailable
    # HTTPSConnection makes one request to the configured host without following redirects.
    connection = http.client.HTTPSConnection("api.github.com", timeout=8)
    try:
        connection.request("GET", RELEASE_API, headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": f"Encrypter/{APP_VERSION}",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise UpdateUnavailable
        return newer_release(response.read(MAX_RESPONSE + 1))
    except (OSError, http.client.HTTPException):
        raise UpdateUnavailable from None
    finally:
        connection.close()


def check_release():
    try:
        return _gh_release()
    except UpdateUnavailable:
        pass
    try:
        token = _stored_token()
    except Exception:
        raise UpdateUnavailable from None
    return _token_release(token)


def check_due(path: Path, now: float):
    try:
        checked = float(_read(path, maximum=64))
    except (OSError, ValueError, VaultError):
        return True
    return not math.isfinite(checked) or not 0 <= now - checked < CHECK_INTERVAL


def check_for_update(path: Path, manual=False):
    if not manual and not check_due(path, time.time()):
        return None
    tag = check_release()
    try:
        _private_directory(path.parent, create=True)
        _atomic_write(path, str(time.time()).encode())
    except (OSError, ValueError, VaultError):
        pass
    return tag
