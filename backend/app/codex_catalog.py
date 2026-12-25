"""Resolve the model catalog schema. Never download code or send app credentials here."""
import json
import re
import time
from pathlib import Path

import httpx


BASELINE = "0.179.0"  # Known compatible with this app, independent of the app version.
DIST_TAGS = "https://registry.npmjs.org/-/package/@openai/codex/dist-tags"
CHECK_SECONDS = 6 * 3600
RETRY_SECONDS = 10 * 60


def version_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}", value):
        return ()
    return tuple(map(int, value.split(".")))


def stable_version():
    # Deliberately separate client: no bearer token, account header, cookies or redirects.
    try:
        with httpx.Client(timeout=11, follow_redirects=False, trust_env=False) as client:
            with client.stream("GET", DIST_TAGS) as response:
                if response.status_code != 200:
                    return None
                body = bytearray()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > 256_000:
                        return None
                    body.extend(chunk)
        tags = json.loads(body)
        version = tags.get("latest") if isinstance(tags, dict) else None
        return version if version_key(version) else None
    except (httpx.HTTPError, ValueError, OSError):
        return None


class CatalogVersions:
    """Caller serializes probes. Only an accepted version number can persist."""

    def __init__(self, directory: Path):
        self.file = directory / "catalog-version.txt"
        self.accepted = BASELINE
        self.latest = None
        self.next_check = 0
        self.rejected = False

    def candidates(self, force=False):
        if force or time.monotonic() >= self.next_check:
            try:
                saved = self.file.read_text(encoding="ascii").strip()
                if version_key(saved) > version_key(self.accepted):
                    self.accepted = saved
            except (OSError, UnicodeError):
                pass
            self.latest = stable_version()
            self.next_check = time.monotonic() + (CHECK_SECONDS if self.latest else RETRY_SECONDS)
            self.rejected = False
        if version_key(self.latest) > version_key(self.accepted):
            return [self.latest, self.accepted]
        return [self.accepted, BASELINE] if self.accepted != BASELINE else [BASELINE]

    def confirm(self, version, fallback):
        if fallback:
            self.latest = None
            self.rejected = True
            self.next_check = time.monotonic() + RETRY_SECONDS
        if version != self.accepted:
            self.accepted = version
            try:
                self.file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.file.with_suffix(".tmp")
                tmp.write_text(version, encoding="ascii")
                tmp.replace(self.file)
            except OSError:
                pass  # An unwritable cache must not discard a valid account response.

    @property
    def status(self):
        if self.rejected:
            return "fallback"
        return "checked" if self.latest else "unavailable"
