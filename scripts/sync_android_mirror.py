"""Pull the verified Android stable version from GitHub into the local nginx mirror.

Runs on the Windows host that serves https://gd2026.top/mobile/updates/, never in CI
and never on phones. No WMS import, no database, no HTTP call to the running service.

The mirror is a *pull* target because GitHub-hosted runners cannot reach this host's
disk. The script is idempotent: when the mirror already points at the newest stable
tag it changes nothing and exits 0.

Safety rules, in order of authority:
  1. The channel pointer only ever moves FORWARD (never to a lower versionCode).
  2. update.json must satisfy the same contract the app enforces (package name,
     tag/versionCode/commitSha agreement, sha256 and size format).
  3. The APK is re-hashed after download and must equal update.json's sha256.
  4. Files are written to temp names and atomically replaced; the previous
     channel.json / current.apk are backed up before the pointer moves.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

_REPO = "SIX2090/wms"
_PREFIX = "android-mobile-stable-v"
_CHANNEL_TAG = "android-mobile-stable-channel"
_TAG_RE = re.compile(r"android-mobile-stable-v([1-9][0-9]*)-([0-9a-f]{40})\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_PACKAGE = "com.factory.wms.mobile"
_MIN_SDK = 26
_MAX_APK_BYTES = 150 * 1024 * 1024

_DEFAULT_MIRROR = Path(r"C:\nginx\wms-mobile-stable\updates")
_DEFAULT_BACKUP = Path(r"C:\wms_backups\android_mirror_sync")
_DOWNLOAD_BASE = f"https://github.com/{_REPO}/releases/download"
_USER_AGENT = "WMS-android-mirror-sync"
_DOWNLOAD_ATTEMPTS = 12
_DOWNLOAD_TIMEOUT = 45
_FETCH_ATTEMPTS = 5


class SyncError(RuntimeError):
    """Any condition that must stop the sync before the pointer moves."""


def _fetch(url: str, *, limit: int, timeout: int = 45) -> bytes:
    """GET with no untrusted redirect, a hard byte cap and bounded retries.

    Small metadata reads are just as exposed to this host's flaky GitHub path as
    the APK, so they retry too; a transient reset must not fail the whole run.
    """
    if not url.startswith("https://github.com/"):
        raise SyncError(f"refusing non-github download url: {url}")
    opener = urllib.request.build_opener(_NoRedirect())
    last_error: Exception | None = None
    for _attempt in range(_FETCH_ATTEMPTS):
        request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        try:
            with opener.open(request, timeout=timeout) as response:
                if response.status != 200:
                    raise SyncError(f"HTTP {response.status} for {url}")
                data = response.read(limit + 1)
        except urllib.error.HTTPError as error:
            raise SyncError(f"HTTP {error.code} for {url}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = error
            continue
        if len(data) > limit:
            raise SyncError(f"response too large for {url}")
        return data
    raise SyncError(f"network failure for {url}: {last_error}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # GitHub release downloads redirect to a CDN; follow only that host.
        if newurl.startswith(("https://objects.githubusercontent.com/",
                              "https://release-assets.githubusercontent.com/")):
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        raise SyncError(f"refusing redirect to {newurl}")


def _channel_tag() -> str:
    raw = _fetch(f"{_DOWNLOAD_BASE}/{_CHANNEL_TAG}/update.json", limit=64 * 1024)
    try:
        tag = json.loads(raw.decode("utf-8"))["tag"]
    except (ValueError, KeyError, UnicodeDecodeError) as error:
        raise SyncError(f"unreadable channel pointer: {error}") from error
    if not isinstance(tag, str) or not _TAG_RE.match(tag):
        raise SyncError(f"channel pointer is not a stable tag: {tag!r}")
    return tag


def _metadata(tag: str) -> dict:
    match = _TAG_RE.match(tag)
    if not match:
        raise SyncError(f"not a stable tag: {tag!r}")
    code, sha = int(match.group(1)), match.group(2)
    raw = _fetch(f"{_DOWNLOAD_BASE}/{tag}/update.json", limit=1024 * 1024)
    try:
        meta = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise SyncError(f"unreadable update.json for {tag}: {error}") from error
    if not isinstance(meta, dict):
        raise SyncError("update.json is not an object")

    # Same contract the app enforces in UpdateRelease.validate(), plus the
    # cross-field agreement the app checks in staticRelease().
    if meta.get("packageName") != _PACKAGE:
        raise SyncError(f"package mismatch: {meta.get('packageName')!r}")
    if meta.get("versionCode") != code:
        raise SyncError(f"versionCode {meta.get('versionCode')!r} != tag {code}")
    if meta.get("commitSha") != sha:
        raise SyncError("commitSha does not match tag")
    if not isinstance(meta.get("versionName"), str) or not meta["versionName"].strip():
        raise SyncError("versionName missing")
    if meta.get("minSdk") != _MIN_SDK:
        raise SyncError(f"unexpected minSdk: {meta.get('minSdk')!r}")
    size = meta.get("size")
    if not isinstance(size, int) or not 1 <= size <= _MAX_APK_BYTES:
        raise SyncError(f"implausible apk size: {size!r}")
    digest = meta.get("sha256")
    if not isinstance(digest, str) or not _SHA256_RE.match(digest):
        raise SyncError(f"malformed sha256: {digest!r}")
    cert = meta.get("certificateSha256")
    if not isinstance(cert, str) or not _SHA256_RE.match(cert):
        raise SyncError("malformed certificateSha256")
    url = meta.get("url")
    if not isinstance(url, str) or not re.fullmatch(
            rf"https://github\.com/{_REPO}/releases/download/android-apk-[^/]+/wms-mobile-scan\.apk", url):
        raise SyncError(f"apk url not bound to a release asset: {url!r}")
    return meta


def _current_pointer(mirror: Path) -> str | None:
    pointer = mirror / "channel.json"
    if not pointer.is_file():
        return None
    try:
        tag = json.loads(pointer.read_text(encoding="utf-8"))["tag"]
    except (ValueError, KeyError, UnicodeDecodeError, OSError):
        return None
    return tag if isinstance(tag, str) and _TAG_RE.match(tag) else None


def _apk_ok(path: Path, meta: dict) -> bool:
    if not path.is_file() or path.stat().st_size != meta["size"]:
        return False
    return _sha256_file(path) == meta["sha256"]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _atomic_write(target: Path, data: bytes) -> None:
    handle, temp_name = tempfile.mkstemp(dir=str(target.parent), prefix=target.name + ".", suffix=".tmp")
    temp = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _download_apk(meta: dict, destination: Path) -> None:
    """Stream to a .part file with Range resume and bounded retries.

    This host reaches GitHub through a slow, lossy path, so a single read() of a
    25 MB asset routinely dies mid-transfer. Resuming keeps the scheduled run
    reliable without ever accepting a partial file: the digest is checked on the
    complete bytes only, and .part is discarded on any failure.
    """
    expected, digest = meta["size"], meta["sha256"]
    part = destination.with_name(destination.name + ".part")
    opener = urllib.request.build_opener(_NoRedirect())
    last_error: Exception | None = None

    for _attempt in range(_DOWNLOAD_ATTEMPTS):
        have = part.stat().st_size if part.is_file() else 0
        if have > expected:
            part.unlink(missing_ok=True)
            have = 0
        if have == expected:
            break
        headers = {"User-Agent": _USER_AGENT}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with opener.open(urllib.request.Request(meta["url"], headers=headers),
                             timeout=_DOWNLOAD_TIMEOUT) as response:
                if have and response.status != 206:
                    # Server ignored Range; restart cleanly rather than append garbage.
                    part.unlink(missing_ok=True)
                    raise SyncError(f"resume not honoured (HTTP {response.status})")
                if response.status != 200 and response.status != 206:
                    raise SyncError(f"HTTP {response.status} for apk")
                with part.open("ab" if have else "wb") as out:
                    while True:
                        block = response.read(256 * 1024)
                        if not block:
                            break
                        out.write(block)
                        if out.tell() > expected:
                            raise SyncError("apk exceeded declared size")
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
                OSError, SyncError) as error:
            last_error = error
            if part.is_file() and part.stat().st_size >= expected:
                break
            continue

    if not part.is_file() or part.stat().st_size != expected:
        part.unlink(missing_ok=True)
        raise SyncError(f"apk download incomplete after {_DOWNLOAD_ATTEMPTS} attempts: {last_error}")
    if _sha256_file(part) != digest:
        part.unlink(missing_ok=True)
        raise SyncError("apk sha256 mismatch after download")
    os.replace(part, destination)


def sync(mirror: Path, backup: Path, *, dry_run: bool, allow_downgrade: bool = False) -> dict:
    if not mirror.is_dir():
        raise SyncError(f"mirror directory not found: {mirror}")

    tag = _channel_tag()
    meta = _metadata(tag)
    current = _current_pointer(mirror)
    result = {"tag": tag, "versionCode": meta["versionCode"],
              "versionName": meta["versionName"], "previous": current, "action": "none"}

    if current == tag:
        # Pointer already correct; still repair missing/mismatched payload files.
        result["action"] = "verify"
    else:
        current_code = int(_TAG_RE.match(current).group(1)) if current else 0
        if meta["versionCode"] < current_code and not allow_downgrade:
            raise SyncError(
                f"channel points at v{meta['versionCode']} but mirror already serves "
                f"v{current_code}; refusing to move the pointer backwards")
        result["action"] = "update"

    release_dir = mirror / tag
    meta_path = release_dir / "update.json"
    apk_path = mirror / f"{meta['sha256']}.apk"

    needs_meta = not meta_path.is_file() or meta_path.read_bytes() != _canonical(meta)
    needs_apk = not _apk_ok(apk_path, meta)

    if dry_run:
        result["would_write"] = {"update.json": needs_meta, "apk": needs_apk,
                                 "channel.json": result["action"] == "update",
                                 "current.apk": result["action"] == "update"}
        return result

    if needs_meta:
        release_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write(meta_path, _canonical(meta))
    if needs_apk:
        _download_apk(meta, apk_path)
    if not _apk_ok(apk_path, meta):
        raise SyncError("apk failed verification after write")

    if result["action"] == "update":
        backup.mkdir(parents=True, exist_ok=True)
        for name in ("channel.json", "current.apk"):
            existing = mirror / name
            if existing.is_file():
                shutil.copy2(existing, backup / f"{name}.{meta['versionCode']}.bak")
        # current.apk first: a crash between the two leaves a stale pointer, which
        # is safe (app re-reads channel.json), never a pointer to a missing APK.
        shutil.copy2(apk_path, mirror / "current.apk")
        _atomic_write(mirror / "channel.json",
                      json.dumps({"tag": tag}, ensure_ascii=False).encode("utf-8"))

    result["apk_sha256"] = meta["sha256"]
    result["apk_size"] = meta["size"]
    return result


def _canonical(meta: dict) -> bytes:
    return json.dumps(meta, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mirror", type=Path, default=_DEFAULT_MIRROR)
    parser.add_argument("--backup", type=Path, default=_DEFAULT_BACKUP)
    parser.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    parser.add_argument("--allow-downgrade", action="store_true",
                        help="permit moving the pointer to a lower versionCode (never automatic)")
    args = parser.parse_args()

    try:
        result = sync(args.mirror, args.backup, dry_run=args.dry_run,
                      allow_downgrade=args.allow_downgrade)
    except SyncError as error:
        print(f"MIRROR-SYNC-FAILED: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(_main())
