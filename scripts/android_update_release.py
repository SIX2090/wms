"""Native update metadata and promotion. Standard library only; never imports WMS.

Candidates are immutable APK releases. Only the privileged, main-only promotion
workflow creates android-mobile-stable-v<code>-<sha> releases after all required runs pass.
This module does not maintain discovery or write the repository's main branch.
Public discovery is published separately by android_update_channel.py.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.error import HTTPError
from urllib.parse import urlencode, unquote
from urllib.request import HTTPRedirectHandler, Request, build_opener

_REPO = "SIX2090/wms"
_API = f"https://api.github.com/repos/{_REPO}"
_PREFIX = "android-mobile-stable-v"
_CERTIFICATE = "2f50f0d7552be34d83316ee5d1e88b328a5914b1a08c552f5d0d0f2dd5619e4c"
_WORKFLOWS = ("android-build.yml", "ci.yml", "verify.yml")
# These versions may be built and tested; APK distribution requires separate approval.
HELD_VERSION_CODES = frozenset({82, 83, 143})


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("GitHub API redirect rejected; credentials must stay on API origin")


def _api(path, *, method="GET", data=None):
    # GitHub compare uses SHA...main; reject dot path segments, not substrings.
    if not path.startswith("/") or path.startswith("//") or "://" in path or "\\" in path or \
            any(part in (".", "..") for part in unquote(path.split("?", 1)[0]).split("/")):
        raise ValueError("invalid API path")
    token = os.environ.get("GH_TOKEN", "")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "WMS-update-promotion"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None if data is None else json.dumps(data).encode("utf-8")
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(_API + path, data=body, headers=headers, method=method)
    with build_opener(_NoRedirect()).open(request, timeout=30) as response:
        raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("API response too large")
        return json.loads(raw) if raw else None


def _candidate_tag(run_number, attempt):
    return f"android-apk-{run_number}-attempt-{attempt}"


def _validate_metadata(meta, sha, run_number, attempt=1):
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or meta.get("commitSha") != sha:
        raise ValueError("candidate SHA mismatch")
    if meta.get("packageName") != "com.factory.wms.mobile":
        raise ValueError("candidate package mismatch")
    if type(meta.get("versionCode")) is not int or not 1 <= meta["versionCode"] <= 2_100_000_000:
        raise ValueError("invalid versionCode")
    if not isinstance(meta.get("versionName"), str) or not 1 <= len(meta["versionName"]) <= 80:
        raise ValueError("invalid versionName")
    if type(meta.get("minSdk")) is not int or not 26 <= meta["minSdk"] <= 100:
        raise ValueError("invalid minimum SDK")
    if type(meta.get("size")) is not int or not 1 <= meta["size"] <= 150 * 1024 * 1024:
        raise ValueError("invalid APK size")
    for key in ("sha256", "certificateSha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", meta.get(key, "")):
            raise ValueError(f"invalid {key}")
    if meta["certificateSha256"] != _CERTIFICATE:
        raise ValueError("candidate signing identity does not match pinned mobile certificate")
    expected = f"https://github.com/{_REPO}/releases/download/{_candidate_tag(run_number, attempt)}/wms-mobile-scan.apk"
    if meta.get("url") != expected:
        raise ValueError("candidate URL mismatch")
    if not isinstance(meta.get("notes"), str) or len(meta["notes"]) > 2000:
        raise ValueError("invalid notes")


def _candidate(apk, aapt, apksigner, sha, run_number, attempt=1):
    badging = subprocess.run([aapt, "dump", "badging", str(apk)], check=True,
                             capture_output=True, text=True, encoding="utf-8").stdout
    signature = subprocess.run([apksigner, "verify", "--print-certs", str(apk)], check=True,
                               capture_output=True, text=True, encoding="utf-8").stdout
    package = re.search(r"package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']+)'", badging)
    minimum = re.search(r"sdkVersion:'([0-9]+)'", badging)
    certs = re.findall(r"Signer #[0-9]+ certificate SHA-256 digest: ([0-9a-fA-F]+)", signature)
    if not package or not minimum or len(certs) != 1:
        raise ValueError("APK package/signing evidence missing")
    with apk.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    meta = dict(packageName=package[1], versionCode=int(package[2]), versionName=package[3],
                minSdk=int(minimum[1]), url=f"https://github.com/{_REPO}/releases/download/"
                f"{_candidate_tag(run_number, attempt)}/wms-mobile-scan.apk", size=apk.stat().st_size,
                sha256=digest,
                certificateSha256=certs[0].lower(), commitSha=sha,
                notes="WMS 更新；仅在三个必需工作流全部验收成功后进入稳定通道。")
    _validate_metadata(meta, sha, run_number, attempt)
    return meta


def _green_runs(sha, api):
    result = {}
    for workflow in _WORKFLOWS:
        query = urlencode(dict(branch="main", head_sha=sha, per_page=100))
        response = api(f"/actions/workflows/{workflow}/runs?{query}")
        runs = [r for r in response["workflow_runs"] if r.get("head_sha") == sha
                and r.get("head_branch") == "main"
                and r.get("event") in ("push", "schedule", "workflow_dispatch")
                and r.get("head_repository", {}).get("full_name") == _REPO]
        if not runs:
            return None
        latest = max(runs, key=lambda r: (r["run_number"], r.get("run_attempt", 1)))
        if latest.get("status") != "completed" or latest.get("conclusion") != "success":
            return None
        if latest.get("path") != f".github/workflows/{workflow}":
            raise ValueError("unexpected workflow source")
        result[workflow] = latest
    return result


def _check_digest(code, expected, actual, source):
    if actual != expected:
        raise ValueError(f"versionCode {code}: APK SHA-256 conflict at {source} "
                         f"(recorded {actual}, candidate {expected}); increment versionCode")


def _verify_asset(release, meta):
    assets = [a for a in release["assets"] if a["name"] == "wms-mobile-scan.apk"]
    if len(assets) != 1 or assets[0].get("state") != "uploaded" or \
            assets[0].get("size") != meta["size"] or \
            assets[0].get("digest") != "sha256:" + meta["sha256"] or \
            assets[0].get("browser_download_url") != meta["url"]:
        raise ValueError("APK asset digest/identity mismatch")


def _check_published_history(meta, api):
    # The fixed-signed mobile package introduced structured attempt-specific releases.
    # Old candidate tags do not encode the version, so inspect every page of records.
    page = 1
    while True:
        releases = api(f"/releases?per_page=50&page={page}")
        if not isinstance(releases, list):
            raise ValueError("invalid release history")
        for release in releases:
            tag = release["tag_name"]
            candidate = re.fullmatch(r"android-apk-([0-9]+)-attempt-([0-9]+)", tag)
            stable = re.fullmatch(rf"{_PREFIX}{meta['versionCode']}-[0-9a-f]{{40}}", tag)
            if release.get("draft") or not (candidate or stable):
                continue
            record = json.loads(release["body"])
            if record.get("packageName") != meta["packageName"] or record["versionCode"] != meta["versionCode"]:
                continue
            if candidate:
                _validate_metadata(record, release["target_commitish"], candidate[1], candidate[2])
                _verify_asset(release, record)
            _check_digest(meta["versionCode"], meta["sha256"], record["sha256"], tag)
        if len(releases) < 50:
            return
        page += 1


def _read_reserved_digest(code, api):
    tag = f"android-apk-digest-v{code}"
    ref_path = f"/git/ref/tags/{tag}"
    try:
        ref = api(ref_path)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise
    target = ref.get('object', {}) if isinstance(ref, dict) else {}
    if target.get('type') != 'tag' or not re.fullmatch(r'[0-9a-f]{40}', str(target.get('sha', ''))):
        raise ValueError(f"invalid APK digest ref for versionCode {code}")
    record = api('/git/tags/' + target['sha'])
    if not isinstance(record, dict) or record.get('tag') != tag:
        raise ValueError(f"invalid APK digest record for versionCode {code}")
    digest = (record.get('message') or '').strip()
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError(f"invalid APK digest record for versionCode {code}")
    return tag, digest


def _reserve_version(meta, api):
    """Only the first APK may claim this code. Parallel publishers reread the winner."""
    code = meta['versionCode']
    tag = f"android-apk-digest-v{code}"
    existing = _read_reserved_digest(code, api)
    if existing is not None:
        _check_digest(code, meta['sha256'], existing[1], existing[0])
        return
    _check_published_history(meta, api)
    obj = api('/git/tags', method='POST', data=dict(tag=tag, message=meta['sha256'],
        object=meta['commitSha'], type='commit'))
    try:
        api('/git/refs', method='POST', data=dict(ref=f'refs/tags/{tag}', sha=obj['sha']))
    except HTTPError as error:
        if error.code not in (409, 422):
            raise
        reread = _read_reserved_digest(code, api)
        if reread is None:
            raise ValueError(f"invalid APK digest ref for versionCode {code}")
        _check_digest(code, meta['sha256'], reread[1], reread[0])


def _candidate_distributable(meta, api=_api, event=None):
    if meta['versionCode'] in HELD_VERSION_CODES:
        return False
    if event == 'schedule' and _read_reserved_digest(meta['versionCode'], api) is not None:
        return False
    _reserve_version(meta, api)
    return True


def _build_execution(run, attempt, api):
    """Identify the original build even when GitHub copies it under a new job ID."""
    page = api(f"/actions/runs/{run['id']}/attempts/{attempt}/jobs?per_page=100")
    jobs = page.get('jobs')
    if not isinstance(jobs, list) or page.get('total_count') != len(jobs):
        raise ValueError("incomplete Android job list")
    builds = [job for job in jobs if job.get('name') == 'build']
    if len(builds) != 1:
        raise ValueError("expected exactly one Android build")
    job = builds[0]
    runner, start, end = job.get('runner_id'), job.get('started_at'), job.get('completed_at')
    if (job.get('run_id') != run['id'] or job.get('run_attempt') != attempt
            or job.get('head_sha') != run['head_sha'] or job.get('status') != 'completed'
            or job.get('conclusion') != 'success' or type(runner) is not int or runner <= 0
            or not all(isinstance(t, str) and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', t)
                       for t in (start, end)) or start >= end):
        raise ValueError("unverified Android build execution")
    return runner, start, end


def _promote(sha, api=_api, checkout_version_code=None):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("full SHA required")
    runs = _green_runs(sha, api)
    if runs is None:
        return "not_ready"
    # Reject detached or fork-only commits even when a forged event names main.
    comparison = api(f"/compare/{sha}...main")
    if comparison.get("status") not in ("ahead", "identical"):
        raise ValueError("target is not an ancestor of main")
    android = runs["android-build.yml"]
    number = android["run_number"]
    attempt = android.get("run_attempt", 1)
    candidate_attempt = attempt
    execution = None
    while True:
        try:
            candidate = api("/releases/tags/" + _candidate_tag(number, candidate_attempt))
            break
        except HTTPError as error:
            if error.code != 404 or type(checkout_version_code) is not int or checkout_version_code < 1:
                raise
            if android.get("event") == "schedule" and _read_reserved_digest(checkout_version_code, api) is not None:
                return "already_stable_or_older"
            if candidate_attempt <= 1:
                raise
            # A tests-only retry inherits the successful build but publishes no new APK.
            if execution is None:
                execution = _build_execution(android, attempt, api)
            candidate_attempt -= 1
            if _build_execution(android, candidate_attempt, api) != execution:
                raise ValueError("Android build changed across attempts")
    if candidate.get("draft") or candidate.get("target_commitish") != sha:
        raise ValueError("APK candidate provenance mismatch")
    meta = json.loads(candidate["body"])
    _validate_metadata(meta, sha, number, candidate_attempt)
    if candidate_attempt != attempt:
        if (candidate.get("tag_name") != _candidate_tag(number, candidate_attempt)
                or candidate.get("prerelease") or checkout_version_code != meta["versionCode"]):
            raise ValueError("inherited APK candidate provenance mismatch")
        reserved = _read_reserved_digest(checkout_version_code, api)
        if reserved is None:
            raise ValueError("missing inherited APK digest record")
        _check_digest(checkout_version_code, meta["sha256"], reserved[1], reserved[0])
    if meta['versionCode'] in HELD_VERSION_CODES:
        return 'distribution_held'
    _verify_asset(candidate, meta)
    _check_published_history(meta, api)
    refs = api(f"/git/matching-refs/tags/{_PREFIX}")
    previous = []
    for ref in refs:
        match = re.fullmatch(r"refs/tags/android-mobile-stable-v([1-9][0-9]*)-([0-9a-f]{40})", ref["ref"])
        if match:
            # A tag without a published stable release is not an accepted predecessor.
            release = api("/releases/tags/" + ref["ref"].removeprefix("refs/tags/"))
            if not release.get("draft") and not release.get("prerelease"):
                if int(match[1]) == meta['versionCode']:
                    _check_digest(meta['versionCode'], meta['sha256'], json.loads(release['body'])['sha256'], ref['ref'])
                previous.append((int(match[1]), release))
    if previous:
        code, stable = max(previous, key=lambda item: item[0])
        if code >= meta["versionCode"]:
            return "already_stable_or_older"
        if json.loads(stable["body"])["certificateSha256"] != meta["certificateSha256"]:
            raise ValueError("signing identity changed; automatic promotion rejected")
    # Re-read immediately before publication; do not promote against a prior green attempt.
    latest = _green_runs(sha, api)
    if latest is None or any(latest[w]["id"] != runs[w]["id"] or
                             latest[w].get("run_attempt", 1) != runs[w].get("run_attempt", 1)
                             for w in _WORKFLOWS):
        return "not_ready"
    meta["verificationRuns"] = {w: dict(id=r["id"], attempt=r.get("run_attempt", 1))
                                for w, r in latest.items()}
    tag = f"{_PREFIX}{meta['versionCode']}-{sha}"
    api("/releases", method="POST", data=dict(tag_name=tag, target_commitish=sha,
        name=f"Android 稳定版 {meta['versionName']}", body=json.dumps(meta, ensure_ascii=False),
        draft=False, prerelease=False, make_latest="false"))
    return "promoted"


def _prepare_publish(apk, metadata_path, sha, run_number, attempt, output_apk, output_metadata):
    """校验已构建原始 APK 与候选中介元数据并绑定当前发布轮次，严禁重新构建。"""
    apk = Path(apk)
    metadata_path = Path(metadata_path)
    output_apk = Path(output_apk)
    output_metadata = Path(output_metadata)
    if not apk.is_file():
        raise ValueError(f"candidate APK missing: {apk}")
    meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    if not isinstance(meta, dict):
        raise ValueError("invalid candidate metadata")
    if meta.get("commitSha") != sha:
        raise ValueError("candidate SHA mismatch")
    if meta.get("versionCode") in HELD_VERSION_CODES:
        raise ValueError(f"Distribution held for versionCode {meta.get('versionCode')}")
    url_pattern = rf"^https://github\.com/{re.escape(_REPO)}/releases/download/android-apk-{int(run_number)}-attempt-[1-9][0-9]*/wms-mobile-scan\.apk$"
    if not re.fullmatch(url_pattern, str(meta.get("url") or "")):
        raise ValueError("candidate URL does not belong to current workflow run")
    actual_size = apk.stat().st_size
    if actual_size != meta.get("size"):
        raise ValueError("candidate APK size mismatch")
    with apk.open("rb") as stream:
        actual_digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual_digest != meta.get("sha256"):
        raise ValueError("candidate APK SHA-256 mismatch")
    bound = dict(meta)
    bound["url"] = f"https://github.com/{_REPO}/releases/download/{_candidate_tag(run_number, attempt)}/wms-mobile-scan.apk"
    _validate_metadata(bound, sha, run_number, attempt)
    if apk.resolve() != output_apk.resolve():
        shutil.copyfile(apk, output_apk)
    output_metadata.write_text(json.dumps(bound, ensure_ascii=False), encoding="utf-8")
    return bound


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    candidate = sub.add_parser("candidate")
    for option in ("apk", "aapt", "apksigner", "sha", "run-number", "output"):
        candidate.add_argument("--" + option, required=True)
    candidate.add_argument("--run-attempt", type=int, default=1)
    candidate.add_argument("--event", default="")
    candidate.add_argument("--github-output", type=Path)
    prep = sub.add_parser("prepare-publish")
    for option in ("apk", "metadata", "sha", "run-number", "output-apk", "output-metadata"):
        prep.add_argument("--" + option, required=True)
    prep.add_argument("--run-attempt", type=int, default=1)
    promote = sub.add_parser("promote")
    promote.add_argument("--sha", required=True)
    args = parser.parse_args()
    if args.command == "candidate":
        meta = _candidate(Path(args.apk), args.aapt, args.apksigner, args.sha, args.run_number, args.run_attempt)
        if args.github_output:
            publish = _candidate_distributable(meta, event=args.event)
            with args.github_output.open('a', encoding='utf-8') as output:
                print('publish=' + str(publish).lower(), file=output)
            if not publish:
                if meta['versionCode'] in HELD_VERSION_CODES:
                    print(f"Distribution held for versionCode {meta['versionCode']}")
                else:
                    print(f"Scheduled health check passed for already-published versionCode {meta['versionCode']}; skipping duplicate release")
                return
        else:
            # A metadata-only invocation reads prior release evidence without creating a tag.
            # Refuse to generate a publishable record for a held or colliding APK.
            if meta['versionCode'] in HELD_VERSION_CODES:
                raise ValueError(f"Distribution held for versionCode {meta['versionCode']}")
            _check_published_history(meta, _api)
        Path(args.output).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    elif args.command == "prepare-publish":
        _prepare_publish(
            args.apk, args.metadata, args.sha, int(args.run_number),
            int(args.run_attempt), args.output_apk, args.output_metadata,
        )
    else:
        # Held builds intentionally have no public candidate for _promote to retrieve.
        gradle = Path(__file__).resolve().parents[1] / 'app/android-native-wms/app/build.gradle.kts'
        codes = re.findall(r'^\s*versionCode\s*=\s*(\d+)\s*$', gradle.read_text('utf-8'), re.M)
        if len(codes) != 1:
            raise ValueError('cannot identify checkout Android versionCode')
        code = int(codes[0])
        if code in HELD_VERSION_CODES:
            print('distribution_held')
            return
        print(_promote(args.sha, checkout_version_code=code))


if __name__ == "__main__":
    _main()
