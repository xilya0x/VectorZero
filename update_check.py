"""Update notice: ask GitHub whether a newer VectorZero release exists.

One small anonymous GET to the public releases API, at most once a day, and it can be
switched off in Settings (or with VECTORZERO_NO_UPDATE_CHECK=1). Nothing is downloaded or
installed automatically: the user is only told, and opens the release page themselves.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

REPO = "xilya0x/VectorZero"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"  # excludes drafts and pre-releases
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
CHECK_INTERVAL_S = 24 * 3600

_VER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.\-]+))?")


@dataclass(frozen=True)
class UpdateInfo:
    version: str   # "1.2.0"
    tag: str       # "v1.2.0"
    url: str       # release page
    name: str      # release title


def parse_version(text: str) -> Optional[tuple]:
    """'v1.2.3' -> (1, 2, 3, 1, ()); a pre-release such as '1.2.3-rc1' sorts before '1.2.3'."""
    m = _VER.match((text or "").strip())
    if not m:
        return None
    major, minor, patch, pre = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
    if pre is None:
        return (major, minor, patch, 1, ())
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.\-]", pre))
    return (major, minor, patch, 0, parts)


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    return a is not None and b is not None and a > b


def fetch_latest(current_version: str, timeout: float = 8.0) -> dict:
    """Return the GitHub JSON for the latest release. Raises on network or HTTP errors."""
    url = os.environ.get("VECTORZERO_UPDATE_URL") or LATEST_URL  # override is for testing
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"VectorZero/{current_version} (update check)",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_for_update(
    current_version: str,
    fetch: Callable[[str], dict] = fetch_latest,
) -> Optional[UpdateInfo]:
    """Return UpdateInfo when a newer release exists, else None. Raises when the check itself fails."""
    data = fetch(current_version)
    tag = str(data.get("tag_name") or "")
    if data.get("draft") or data.get("prerelease") or not is_newer(tag, current_version):
        return None
    return UpdateInfo(
        version=tag.lstrip("v"),
        tag=tag,
        url=str(data.get("html_url") or f"{RELEASES_PAGE}/tag/{tag}"),
        name=str(data.get("name") or f"VectorZero {tag}"),
    )
