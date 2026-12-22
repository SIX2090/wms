"""Offline release-record regressions for Android version-code collisions and holds."""
import json
from pathlib import Path
import re
import unittest
from urllib.error import HTTPError
from unittest.mock import Mock

from tests.test_android_update_channel import _ChannelApi, _MODULE as channel
from tests.test_android_update_release import _MODULE, _ReleaseApi


class _RetriedBuild(_ReleaseApi):
    """GitHub can copy a successful build into a retry with a new job ID."""
    def __init__(self, attempt=2):
        super().__init__()
        self.runs['android-build.yml'].update(id=1031, run_attempt=attempt)
        self.jobs = {}
        self.missing_status = 404
        self.reserved = self.meta['sha256']
        for n in range(1, attempt + 1):
            job = dict(name='build', id=100+n, run_id=1031, run_attempt=n, head_sha=self.sha,
                       status='completed', conclusion='success', runner_id=42,
                       started_at='2026-12-17T08:31:49Z', completed_at='2026-12-17T08:37:25Z')
            self.jobs[n] = dict(total_count=1, jobs=[job])

    def __call__(self, path, **kwargs):
        if path.startswith('/actions/runs/1031/attempts/'):
            self.calls.append(path)
            return self.jobs[int(path.split('/')[5])]
        if path.startswith('/releases/tags/android-apk-'):
            self.calls.append(path)
            if path != '/releases/tags/android-apk-900-attempt-1':
                raise HTTPError(path, self.missing_status, 'candidate unavailable', {}, None)
            self.candidate['tag_name'] = 'android-apk-900-attempt-1'
            self.candidate['body'] = json.dumps(self.meta)
            return self.candidate
        if path == '/git/ref/tags/android-apk-digest-v40':
            if not self.reserved:
                raise HTTPError(path, 404, 'missing reservation', {}, None)
            return dict(object=dict(type='tag', sha='e' * 40))
        if path == '/git/tags/' + 'e' * 40:
            return dict(tag='android-apk-digest-v40', message=self.reserved)
        return super().__call__(path, **kwargs)


class AndroidVersionCodeDistributionTest(unittest.TestCase):
    def test_build_execution(self):
        for attempt in (2, 3):
            with self.subTest(attempt=attempt):
                api = _RetriedBuild(attempt)
                self.assertEqual('promoted', _MODULE._promote(api.sha, api, checkout_version_code=40))
                published, = api.posts
                record = json.loads(published['body'])
                self.assertEqual(api.meta['url'], record['url'])
                self.assertEqual(dict(id=1031, attempt=attempt),
                                 record['verificationRuns']['android-build.yml'])
                discovery = _ChannelApi()
                discovery.tag = published['tag_name']
                discovery.meta = record
                discovery.runs = api.runs
                self.assertEqual('published', channel._publish_channel(discovery, discovery.upload))

    def test_retry_never_reuses_an_unproven_or_rebuilt_job(self):
        for key, value in [('runner_id', 43), ('runner_id', None), ('started_at', None),
                           ('completed_at', '2026-12-17T08:39:00Z'), ('head_sha', 'f' * 40),
                           ('run_attempt', 3), ('run_id', 999), ('conclusion', 'failure'),
                           ('status', 'in_progress'), ('name', 'unit-test')]:
            with self.subTest(key=key, value=value):
                api = _RetriedBuild()
                api.jobs[1]['jobs'][0][key] = value
                with self.assertRaises(ValueError):
                    _MODULE._promote(api.sha, api, checkout_version_code=40)
                self.assertFalse(api.posts)
                self.assertNotIn('/releases/tags/android-apk-900-attempt-1', api.calls)

    def test_retry_requires_complete_unique_build_and_bound_apk(self):
        for case in ('duplicate', 'truncated', 'digest', 'absent', 'asset', 'signer', 'version', 'draft'):
            with self.subTest(case=case):
                api = _RetriedBuild()
                if case in ('duplicate', 'truncated'):
                    api.jobs[2]['total_count'] = 2
                    if case == 'duplicate':
                        api.jobs[2]['jobs'] *= 2
                elif case == 'digest':
                    api.reserved = 'c' * 64
                elif case == 'absent':
                    api.reserved = None
                elif case == 'asset':
                    api.candidate['assets'][0]['digest'] = 'sha256:' + 'c' * 64
                elif case == 'signer':
                    api.meta['certificateSha256'] = 'f' * 64
                elif case == 'draft':
                    api.candidate['draft'] = True
                with self.assertRaises(ValueError):
                    _MODULE._promote(api.sha, api, checkout_version_code=41 if case == 'version' else 40)
                self.assertFalse(api.posts)

    def test_retry_propagates_api_errors_and_rechecks_latest_gate(self):
        api = _RetriedBuild()
        api.missing_status = 403
        with self.assertRaises(HTTPError) as caught:
            _MODULE._promote(api.sha, api, checkout_version_code=40)
        self.assertEqual(403, caught.exception.code)
        self.assertFalse(api.posts)
        self.assertNotIn('/releases/tags/android-apk-900-attempt-1', api.calls)

        api = _RetriedBuild()
        api.before_second_gate = lambda: api.runs['android-build.yml'].update(run_attempt=3)
        self.assertEqual('not_ready', _MODULE._promote(api.sha, api, checkout_version_code=40))
        self.assertFalse(api.posts)

    def test_promote_rejects_equal_version_code_with_different_published_apk(self):
        # Digests from the published candidate assets of Android runs #957 and #960.
        earlier = '8533fcff842932e3604c6750d4c6b9f54cda7a2f2d348d08450b029c16bd4994'
        later = '19c17c3af417d2f476168cdcedbee625e86a115c810006085097bccb0a1c30c3'
        api = _ReleaseApi()
        api.meta.update(versionCode=80, sha256=later)
        api.stable(80)
        api.meta['sha256'] = earlier
        api.candidate['assets'][0]['digest'] = 'sha256:' + earlier

        with self.assertRaisesRegex(ValueError, r'versionCode 80.*SHA-256'):
            _MODULE._promote(api.sha, api)
        self.assertFalse(api.posts)

    def test_held_code_never_creates_stable_record(self):
        for code in (82, 83, 143):
            with self.subTest(code=code):
                api = _ReleaseApi()
                api.meta['versionCode'] = code
                self.assertEqual('distribution_held', _MODULE._promote(api.sha, api))
                self.assertFalse(api.posts)

    def test_approved_144_promotes_from_142_and_enters_public_channel(self):
        api = _ReleaseApi()
        api.stable(142)
        api.meta.update(versionCode=144, versionName='3.10.18')
        self.assertEqual('promoted', _MODULE._promote(api.sha, api, checkout_version_code=144))
        published, = api.posts
        self.assertEqual('android-mobile-stable-v144-' + api.sha, published['tag_name'])
        channel_api = _ChannelApi()
        channel_api.tag = published['tag_name']
        channel_api.meta = json.loads(published['body'])
        channel_api.runs = api.runs
        self.assertEqual('published', channel._publish_channel(channel_api, channel_api.upload))
        self.assertEqual(frozenset({82, 83, 143}), _MODULE.HELD_VERSION_CODES)

    def test_approved_84_promotes_from_81_and_enters_public_channel(self):
        api = _ReleaseApi()
        api.stable(81)
        api.meta.update(versionCode=84, versionName='3.9.60')
        self.assertEqual('promoted', _MODULE._promote(api.sha, api))
        published, = api.posts
        self.assertEqual('android-mobile-stable-v84-' + api.sha, published['tag_name'])

        channel_api = _ChannelApi()
        channel_api.tag = published['tag_name']
        channel_api.meta = json.loads(published['body'])
        channel_api.runs = api.runs
        self.assertEqual('published', channel._publish_channel(channel_api, channel_api.upload))

    def test_held_apk_is_not_reserved_uploaded_or_published(self):
        for code in (82, 83, 143):
            with self.subTest(code=code):
                meta = dict(_ReleaseApi().meta, versionCode=code)
                api = Mock(side_effect=AssertionError('held version reached distribution API'))
                self.assertFalse(_MODULE._candidate_distributable(meta, api))
                api.assert_not_called()
                channel_api = _ChannelApi()
                channel_api.tag = f'android-mobile-stable-v{code}-' + channel_api.sha
                self.assertEqual('no_stable_record', channel._publish_channel(channel_api, channel_api.upload))
                self.assertFalse(channel_api.uploads)
                self.assertEqual([('/git/matching-refs/tags/android-mobile-stable-v', 'GET')], channel_api.calls)

    def test_unpromoted_apk_on_an_older_page_blocks_candidate_and_promotion(self):
        previous = _ReleaseApi()
        prior_meta = dict(previous.meta, versionCode=80)
        old = dict(previous.candidate, tag_name='android-apk-900-attempt-1', body=json.dumps(prior_meta))
        current = _ReleaseApi()
        current.meta.update(versionCode=80, sha256='c' * 64)
        current.candidate['assets'][0]['digest'] = 'sha256:' + current.meta['sha256']

        def api(path, **kwargs):
            if path.startswith('/git/ref/tags/'):
                raise HTTPError(path, 404, 'new version', {}, None)
            if path == '/releases?per_page=50&page=1':
                return [dict(tag_name='other-release')] * 50
            if path == '/releases?per_page=50&page=2':
                return [old]
            return current(path, **kwargs)

        for action in (lambda: _MODULE._candidate_distributable(current.meta, api),
                       lambda: _MODULE._promote(current.sha, api)):
            with self.assertRaisesRegex(ValueError, r'versionCode 80.*SHA-256.*android-apk-900-attempt-1'):
                action()
        self.assertFalse(current.posts)
        old['assets'][0]['digest'] = 'sha256:' + 'e' * 64
        with self.assertRaisesRegex(ValueError, 'asset digest/identity mismatch'):
            _MODULE._candidate_distributable(current.meta, api)

    def test_concurrent_candidates_compete_for_one_version_without_overwriting_a_record(self):
        first = dict(_ReleaseApi().meta, versionCode=85)
        tag = 'android-apk-digest-v85'
        tag_sha = 'e' * 40
        ref = dict(object=dict(type='tag', sha=tag_sha))
        for winner, allowed in ((first['sha256'], True), ('c' * 64, False)):
            calls = []

            def api(path, *, method='GET', data=None):
                calls.append((path, method))
                if path == '/git/ref/tags/' + tag:
                    if len(calls) == 1:
                        raise HTTPError(path, 404, 'new version', {}, None)
                    return ref
                if path.startswith('/releases?'):
                    return []
                if (path, method) == ('/git/tags', 'POST'):
                    self.assertEqual(first['sha256'], data['message'])
                    return dict(sha=tag_sha)
                if (path, method) == ('/git/refs', 'POST'):
                    self.assertEqual('refs/tags/' + tag, data['ref'])
                    raise HTTPError(path, 422, 'already claimed by another run', {}, None)
                if path == '/git/tags/' + tag_sha:
                    return dict(tag=tag, message=winner)
                self.fail(path)

            with self.subTest(winner=winner):
                if allowed:
                    self.assertTrue(_MODULE._candidate_distributable(first, api))
                else:
                    with self.assertRaisesRegex(ValueError, r'versionCode 85.*SHA-256'):
                        _MODULE._candidate_distributable(first, api)
                self.assertNotIn('PATCH', [method for _, method in calls])

    def test_every_apk_exit_in_workflow_is_guarded_after_signed_binary_check(self):
        import yaml
        root = Path(__file__).resolve().parents[1]
        workflow = (root / '.github/workflows/android-build.yml').read_text('utf-8')
        data = yaml.safe_load(workflow)
        build_job = data['jobs']['build']
        pub_job = data['jobs']['publish']
        # 1) build 内的产物上传必须在 signed candidate check 之后且受 publish=='true' 守卫
        upload_steps = [s for s in build_job['steps'] if 'upload-artifact' in s.get('uses', '') and (s.get('with') or {}).get('name') == 'app-release']
        self.assertEqual(1, len(upload_steps))
        self.assertEqual("steps.candidate.outputs.publish == 'true'", upload_steps[0].get('if'))
        self.assertFalse(any('action-gh-release' in s.get('uses', '') for s in build_job['steps']))
        self.assertLess(workflow.index('run: ./gradlew assembleRelease'), workflow.index('--github-output'))
        self.assertLess(workflow.index('--github-output'), workflow.index('name: Upload APK'))
        # 2) Release 发布在独立下游 publish job 中，必须等待 build/lint/unit-test 全绿且输出 publish=='true'
        self.assertEqual({'build', 'lint', 'unit-test'}, set(pub_job.get('needs') or []))
        pub_if = ' '.join((pub_job.get('if') or '').split())
        for cond in ("needs.build.result == 'success'", "needs.lint.result == 'success'",
                     "needs.unit-test.result == 'success'", "needs.build.outputs.publish == 'true'"):
            self.assertIn(cond, pub_if)
        release_steps = [s for s in pub_job['steps'] if 'action-gh-release' in s.get('uses', '')]
        self.assertEqual(1, len(release_steps))
        self.assertEqual('wms-mobile-scan.apk', (release_steps[0].get('with') or {}).get('files'))
        self.assertLess(workflow.index('prepare-publish'), workflow.index('Publish APK to Release'))

    def test_manual_rebuild_cannot_replace_the_reserved_v128_apk(self):
        meta = dict(_ReleaseApi().meta, versionCode=128, versionName='3.10.2')
        tag = 'android-apk-digest-v128'
        tag_sha = 'd' * 40

        def api(path, *, method='GET', data=None):
            self.assertEqual('GET', method)
            if path == '/git/ref/tags/' + tag:
                return dict(object=dict(type='tag', sha=tag_sha))
            if path == '/git/tags/' + tag_sha:
                return dict(tag=tag, message='a' * 64)
            self.fail(path)

        with self.assertRaisesRegex(ValueError, r'versionCode 128.*SHA-256.*increment versionCode'):
            _MODULE._candidate_distributable(meta, api, event='workflow_dispatch')

        gradle = Path(__file__).resolve().parents[1] / 'app/android-native-wms/app/build.gradle.kts'
        codes = re.findall(r'^\s*versionCode\s*=\s*(\d+)\s*$', gradle.read_text('utf-8'), re.M)
        self.assertEqual(1, len(codes))
        self.assertGreater(int(codes[0]), meta['versionCode'], '已占用的版本号不能用于新包')

    def test_scheduled_build_skips_duplicate_release_when_version_already_reserved(self):
        meta = dict(_ReleaseApi().meta, versionCode=110, sha256='c' * 64)
        tag = 'android-apk-digest-v110'
        tag_sha = 'd' * 40
        calls = []

        def api(path, *, method='GET', data=None):
            calls.append((path, method))
            if path == '/git/ref/tags/' + tag and method == 'GET':
                return dict(object=dict(type='tag', sha=tag_sha))
            if path == '/git/tags/' + tag_sha and method == 'GET':
                return dict(tag=tag, message='a' * 64)
            self.fail(f'unexpected write or extra API call: {method} {path}')

        self.assertFalse(_MODULE._candidate_distributable(meta, api, event='schedule'))
        self.assertEqual([('/git/ref/tags/' + tag, 'GET'), ('/git/tags/' + tag_sha, 'GET')], calls)

        with self.assertRaisesRegex(ValueError, r'versionCode 110.*SHA-256'):
            _MODULE._candidate_distributable(meta, api, event='push')

    def test_scheduled_build_publishes_unreserved_version_and_rejects_corrupt_tag(self):
        meta = dict(_ReleaseApi().meta, versionCode=111)
        tag = 'android-apk-digest-v111'
        calls = []

        def api_unreserved(path, *, method='GET', data=None):
            calls.append((path, method))
            if path == '/git/ref/tags/' + tag and method == 'GET':
                raise HTTPError(path, 404, 'not reserved yet', {}, None)
            if path.startswith('/releases?') and method == 'GET':
                return []
            if (path, method) == ('/git/tags', 'POST'):
                return dict(sha='e' * 40)
            if (path, method) == ('/git/refs', 'POST'):
                return dict(ref='refs/tags/' + tag)
            self.fail(f'unexpected API call: {method} {path}')

        self.assertTrue(_MODULE._candidate_distributable(meta, api_unreserved, event='schedule'))
        self.assertIn(('/git/refs', 'POST'), calls)

        def api_corrupt(path, *, method='GET', data=None):
            if path == '/git/ref/tags/' + tag:
                return dict(object=dict(type='tag', sha='e' * 40))
            if path == '/git/tags/' + ('e' * 40):
                return dict(tag=tag, message='not-a-sha256')
            self.fail(path)

        with self.assertRaisesRegex(ValueError, r'invalid APK digest record for versionCode 111'):
            _MODULE._candidate_distributable(meta, api_corrupt, event='schedule')

    def test_promote_skips_scheduled_health_check_without_candidate_release(self):
        api = _ReleaseApi()
        api.runs['android-build.yml']['event'] = 'schedule'
        tag = 'android-apk-digest-v110'
        tag_sha = 'd' * 40
        base_call = api.__call__

        def scheduled_api(path, *, method='GET', data=None):
            if path == '/releases/tags/' + _MODULE._candidate_tag(900, 1):
                raise HTTPError(path, 404, 'scheduled build skipped duplicate candidate', {}, None)
            if path == '/git/ref/tags/' + tag:
                return dict(object=dict(type='tag', sha=tag_sha))
            if path == '/git/tags/' + tag_sha:
                return dict(tag=tag, message='b' * 64)
            return base_call(path, method=method, data=data)

        self.assertEqual('already_stable_or_older',
                         _MODULE._promote(api.sha, scheduled_api, checkout_version_code=110))
        self.assertFalse(api.posts)

        with self.assertRaises(HTTPError):
            _MODULE._promote(api.sha, scheduled_api, checkout_version_code=None)

        api.runs['android-build.yml']['event'] = 'push'
        with self.assertRaises(HTTPError):
            _MODULE._promote(api.sha, scheduled_api, checkout_version_code=110)

    def test_workflow_passes_event_name_to_candidate_verifier(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / '.github/workflows/android-build.yml').read_text('utf-8')
        self.assertIn('EVENT_NAME: ${{ github.event_name }}', workflow)
        self.assertIn('--event "$EVENT_NAME"', workflow)
