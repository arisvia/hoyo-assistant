#!/usr/bin/env python3
"""Write the runner's config.yaml back to the gist that ``secrets.CONFIG`` points at.

``hoyo-cli`` refreshes expired ``cookie_token_v2`` values and saves them to the local
``config.yaml``. The runner is ephemeral, so without this step every refreshed cookie is
discarded and the next run has to refresh again from the long-lived ``stoken``.

This step is **opt-in**: it does nothing unless ``GIST_TOKEN`` is set. The safer default is
to run ``hoyo-cli`` locally, where refreshed cookies land in your own ``config.yaml``, and
upload that file yourself.

Configuration (all via environment):
    GIST_TOKEN  PAT with the ``gist`` scope (GITHUB_TOKEN cannot write gists)
    GIST_ID     gist id, e.g. ``57910565688d2428e250bd8821eb3e29``
    GIST_FILE   file name inside the gist, e.g. ``hutao``

Every skip path exits 0 so the workflow is never failed by this optional step.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

import yaml

CONFIG_PATH = Path("config.yaml")
API_ROOT = "https://api.github.com/gists"
API_VERSION = "2022-11-28"


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": API_VERSION,
        "Content-Type": "application/json",
    }


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _remote_content(url: str, headers: dict[str, str], filename: str) -> str | None:
    """Return the gist file's current content, or None when it cannot be read."""
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
        content = payload["files"][filename]["content"]
    except (urllib.error.HTTPError, urllib.error.URLError, KeyError, TypeError) as e:
        print(f"::warning::could not read current gist content ({e})")
        return None
    return content if isinstance(content, str) else None


def _cookie_fields(text: str) -> list[set[str]]:
    """Return the cookie key set of every account, or [] when the YAML is unusable."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    accounts = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(accounts, list):
        return []
    fields: list[set[str]] = []
    for account in accounts:
        if not isinstance(account, dict):
            continue
        raw = str(account.get("cookie") or "")
        fields.append(
            {part.split("=", 1)[0].strip() for part in raw.split(";") if "=" in part}
        )
    return fields


def _loses_credentials(local: str, remote: str) -> bool:
    """True when the local config drops cookie fields the gist copy still has.

    ``setting.clear_stoken()`` / ``clear_cookie()`` delete credentials and save
    immediately on some auth failures, so a transient API error can strip a long-lived
    ``stoken``. Overwriting the gist in that state would destroy the only backup.
    """
    local_fields, remote_fields = _cookie_fields(local), _cookie_fields(remote)
    if not local_fields or len(local_fields) != len(remote_fields):
        return False
    return any(
        not (before <= after)
        for before, after in zip(remote_fields, local_fields, strict=True)
    )


def main() -> int:
    token = os.environ.get("GIST_TOKEN", "").strip()
    gist_id = os.environ.get("GIST_ID", "").strip()
    filename = os.environ.get("GIST_FILE", "").strip()

    if not token:
        print("::notice::GIST_TOKEN not configured; skipping write-back")
        return 0

    missing = [
        name
        for name, value in (("GIST_ID", gist_id), ("GIST_FILE", filename))
        if not value
    ]
    if missing:
        print(f"::notice::{', '.join(missing)} not configured; skipping write-back")
        return 0

    if not CONFIG_PATH.is_file():
        print(f"::notice::{CONFIG_PATH} not found; skipping write-back")
        return 0

    content = CONFIG_PATH.read_text(encoding="utf-8")
    headers = _headers(token)
    url = f"{API_ROOT}/{gist_id}"

    remote_content = _remote_content(url, headers, filename)
    if remote_content is None:
        print("::warning::cannot verify current gist content; skipping write-back")
        return 0

    if _sha256(remote_content) == _sha256(content):
        print("gist already holds this exact config; nothing to write")
        return 0

    if _loses_credentials(content, remote_content):
        print(
            "::warning::local config drops cookie fields present in the gist "
            "(likely clear_stoken/clear_cookie after an auth error); "
            "skipping write-back to avoid destroying the backup"
        )
        return 0

    body = json.dumps({"files": {filename: {"content": content}}}).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=headers, method="PATCH")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            print(f"gist updated: HTTP {response.status}, {len(body)} bytes sent")
    except urllib.error.HTTPError as e:
        print(f"::error::gist write failed: HTTP {e.code} {e.reason}")
        return 1
    except urllib.error.URLError as e:
        print(f"::error::gist write failed: {e.reason}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
