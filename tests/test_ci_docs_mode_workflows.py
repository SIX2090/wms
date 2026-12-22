"""BUG-2026-10-22-016: execute the actual workflow aggregation programs.

The full-job snapshots preserve the existing validation payload during routing changes.
An intentional future full-job change must review and update its snapshot.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
FULL = {
    'ci': ['lint-and-static', 'changed-tests',
           'unit-tests-shard-0', 'unit-tests-shard-1', 'unit-tests-shard-2', 'unit-tests-shard-3',
           'unit-tests-shard-4', 'unit-tests-shard-5', 'unit-tests-shard-6', 'unit-tests-shard-7',
           'verify-shard-0', 'verify-shard-1', 'verify-shard-2', 'verify-shard-3', 'smoke', 'browser-material-entry'],
    'verify': ['static-checks', 'ai-core'],
    'perf': ['perf'],
}
DOCS = {'ci': 'docs-checks', 'verify': 'docs-checks', 'perf': 'docs-skip'}
FULL_IF = "${{ github.event_name != 'push' || github.ref != 'refs/heads/main' || needs.changes.outputs.docs_only != 'true' }}"
DOCS_IF = "${{ github.event_name == 'push' && github.ref == 'refs/heads/main' && needs.changes.outputs.docs_only == 'true' }}"


def workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text(encoding='utf-8'))


@pytest.mark.parametrize('name', FULL)
def test_trigger_classifier_and_parallel_routing(name):
    data = workflow(name)
    triggers = data.get('on', data.get(True))
    expected_events = {'push', 'schedule', 'workflow_dispatch'}
    if name != 'perf':
        expected_events.add('pull_request')
    assert expected_events <= triggers.keys()
    for event in expected_events & {'push', 'pull_request'}:
        assert triggers[event]['branches'] == ['main']
        assert not {'paths', 'paths-ignore'} & triggers[event].keys()
    assert triggers['schedule']
    jobs = data['jobs']
    assert set(jobs) == {'changes', DOCS[name], 'gate', *FULL[name]}
    changes = jobs['changes']
    assert changes.get('needs') is None
    assert changes['permissions'] == {'contents': 'read', 'actions': 'read'}
    assert changes['steps'][0]['with']['fetch-depth'] == 0
    assert changes['steps'][1]['with']['python-version'] == '3.11'
    assert all('pip install' not in s.get('run', '') for s in changes['steps'])
    step = changes['steps'][2]
    assert step['id'] == 'scope'
    assert step['env']['GITHUB_TOKEN'] == '${{ github.token }}'
    assert step['run'] == 'python scripts/ci_change_scope.py --event-file "$GITHUB_EVENT_PATH" --github-output "$GITHUB_OUTPUT"'
    for output in ('docs_only', 'mode', 'reason'):
        assert changes['outputs'][output] == '${{ steps.scope.outputs.' + output + ' }}'
    for job in FULL[name]:
        assert jobs[job]['needs'] == 'changes'
        assert jobs[job]['if'] == FULL_IF
    assert jobs[DOCS[name]]['needs'] == 'changes'
    assert jobs[DOCS[name]]['if'] == DOCS_IF
    assert jobs['gate']['if'] == '${{ always() }}'
    assert set(jobs['gate']['needs']) == {'changes', DOCS[name], *FULL[name]}


def test_document_checks_keep_contracts_secrets_rules_and_strict_ledger():
    jobs = workflow('ci')['jobs']
    docs = jobs['docs-checks']
    assert docs['steps'][0]['with']['fetch-depth'] == 0
    commands = '\n'.join(step.get('run', '') for step in docs['steps'])
    for module in ('test_f4_4_ledger_split.py', 'test_inventory_truth_line_refs.py',
                   'test_audit_readme_inventory_identity.py'):
        assert 'tests/' + module in commands
    assert '--noconftest' in commands
    assert 'scripts/lint_wms_rules.py --full --full-gate' in commands
    secrets = [step for step in jobs['lint-and-static']['steps'] if 'gitleaks' in step.get('name', '')]
    assert len(secrets) == 1
    assert secrets[0] in docs['steps']
    assert '--config .gitleaks.toml --redact --verbose' in secrets[0]['run']
    assert all(not step.get('continue-on-error', False) for step in docs['steps'])
    ai = workflow('verify')['jobs']['docs-checks']['steps']
    ledger = [s for s in ai if 'verify_ai_ledger_consistency.py' in s.get('run', '')]
    assert len(ledger) == 1
    assert ledger[0]['env']['AI_LEDGER_ENFORCE'] == 'strict'
    assert any('verify_source_encoding.py' in s.get('run', '') for s in ai)
    perf = workflow('perf')['jobs']
    assert perf['perf']['continue-on-error'] is True
    assert 'performance' in perf['docs-skip']['steps'][0]['run'].lower()


def run_gate(name, needs, event='push', ref='refs/heads/main'):
    step = workflow(name)['jobs']['gate']['steps'][0]
    assert step['env'] == {'NEEDS_JSON': '${{ toJSON(needs) }}',
                           'EVENT_NAME': '${{ github.event_name }}', 'REF_NAME': '${{ github.ref }}'}
    match = re.fullmatch("python - <<'PY'\n(.*?)\nPY\\s*", step['run'], flags=re.S)
    assert match, 'Run the actual Python heredoc, not a test reimplementation'
    env = dict(os.environ, NEEDS_JSON=json.dumps(needs), EVENT_NAME=event, REF_NAME=ref)
    return subprocess.run([sys.executable, '-c', match.group(1)], env=env,
                          capture_output=True, text=True, timeout=10)


def results(name, docs):
    return {'changes': {'result': 'success', 'outputs': {'docs_only': 'true' if docs else 'false'}},
            DOCS[name]: {'result': 'success' if docs else 'skipped'},
            **{key: {'result': 'skipped' if docs else 'success'} for key in FULL[name]}}


@pytest.mark.parametrize('name', FULL)
@pytest.mark.parametrize('docs', [True, False])
def test_actual_gate_accepts_only_selected_successes(name, docs):
    result = run_gate(name, results(name, docs))
    assert result.returncode == 0, result.stderr
    assert ('docs' if docs else 'full') + ': all required checks succeeded' in result.stdout


@pytest.mark.parametrize('name', FULL)
@pytest.mark.parametrize('docs', [True, False])
@pytest.mark.parametrize('bad', ['failure', 'skipped', 'cancelled', 'missing'])
def test_actual_gate_rejects_each_missing_or_unsuccessful_required_job(name, docs, bad):
    for key in ['changes', *([DOCS[name]] if docs else FULL[name])]:
        needs = results(name, docs)
        if bad == 'missing':
            del needs[key]
        else:
            needs[key]['result'] = bad
        result = run_gate(name, needs)
        if name == 'perf' and not docs and key == 'perf' and bad == 'failure':
            assert result.returncode == 0
            assert '::warning::' in result.stdout
        else:
            assert result.returncode != 0, (name, docs, key, bad, result.stdout)


@pytest.mark.parametrize('name', FULL)
@pytest.mark.parametrize('output', ['', None, 'garbage', 'TRUE'])
def test_actual_gate_unknown_output_requires_full_validation(name, output):
    needs = results(name, False)
    needs['changes']['outputs']['docs_only'] = output
    assert run_gate(name, needs).returncode == 0
    needs[FULL[name][0]]['result'] = 'skipped'
    assert run_gate(name, needs).returncode != 0


@pytest.mark.parametrize('name', FULL)
@pytest.mark.parametrize('event,ref', [('schedule', 'refs/heads/main'),
    ('pull_request', 'refs/pull/1/merge'), ('workflow_dispatch', 'refs/heads/main'),
    ('push', 'refs/heads/other')])
def test_actual_gate_forces_full_for_non_main_push_even_if_output_says_docs(name, event, ref):
    needs = results(name, False)
    needs['changes']['outputs']['docs_only'] = 'true'
    assert run_gate(name, needs, event, ref).returncode == 0
    needs[FULL[name][0]]['result'] = 'skipped'
    assert run_gate(name, needs, event, ref).returncode != 0


FULL_JOB_SNAPSHOTS = {
    'ci': {
        'lint-and-static': 'e29a066ab39791082a86d43dd35166f36b9884be44f9832f46c6f41dc3601cfa',
        'changed-tests': '9df0e0f0ff130e119e9aaf241ca6098b1042296c85a1e871b30e38ce03c89915',
        'unit-tests-shard-0': '998f5fd4f6ab67fa882f4e9db57b8ba2fe141d1036980ae637451133f8748581',
        'unit-tests-shard-1': '7472f52d14be6713e59d52dbfc21d6524c1e0f8ca1bbf752d7da7fb0e9a398a2',
        'unit-tests-shard-2': '291440ed671c801f099f71dc34c5db695038af5b623e981a707d934d391aa5bd',
        'unit-tests-shard-3': '835381fd86204c1b96997a6db45f27c3eabb25b4381a357184dc867c79fa7fdb',
        'unit-tests-shard-4': 'cf585e7a4b96a35feee6613d88bdb5d2b9f548156b183f42e1630ba8c5d8e4d8',
        'unit-tests-shard-5': '035d14f345ebafc9e615528ea7cfc85f692a94c5811b1e811e5b0efc3e39836e',
        'unit-tests-shard-6': 'b8d9b347fa9dead4d7286e64684e230ed8ef290dddeaf5d2256b715b3484717d',
        'unit-tests-shard-7': 'ae5afa939c4a2c19f4cacd98aa96155f80bb34e6432f53dc3bae1ad79d02f1a4',
        'verify-shard-0': '3436a64ba7cbb34ae77263cf552698cea81bb57435d748abe735db69a0fbdf73',
        'verify-shard-1': '2b381832c3a4864af66ee4f284ce61826a82c49ba4ad0c843bb93954ffca2ea9',
        'verify-shard-2': '413f4f371452690783158e6d81b0b3ebc4a6c437b5302c11b02ef878a0e2e36a',
        'verify-shard-3': 'ed4d2f4725b7d878bf651a93e19bd07edf4c42420c3930d0413c87b6a5215d5c',
        'smoke': '9cf4d6f97527d4ce35a7d961d354a5f84263a2123d4236b4a2c5e18809359447',
    },
    'verify': {
        'static-checks': 'aeb6c1ab08dae83ce1519272efe117fe27845b9004ab995a33ec9acda8986685',
        'ai-core': 'dc9740e367698278609cbaf79f79c64fc0aeb71a7afc22c781a0d5dd1e5471cc',
    },
    'perf': {
        'perf': 'c68500bafe6b1f7d3bf444fe69a9c4d0df27eca54c229520c079831394ad2997',
    },
}


@pytest.mark.parametrize('name', FULL)
def test_original_full_validation_payloads_are_preserved(name):
    jobs = workflow(name)['jobs']
    for key, expected in FULL_JOB_SNAPSHOTS[name].items():
        job = copy.deepcopy(jobs[key])
        job.pop('needs', None)
        job.pop('if', None)
        if name == 'ci' and key == 'lint-and-static':
            # BUG-2026-12-22-002: single reviewed no-fix upstream Pillow advisory
            # (GHSA-rr9w-vmjp-9cg9 / CVE-2026-137940, ImageMath unused across app/).
            # Verify the exact command, then normalize to keep the original snapshot hash.
            audit_steps = [s for s in job['steps']
                           if s.get('name') == 'Security scan - pip-audit (BUG-2026-08-16-018 阻塞门禁)']
            assert len(audit_steps) == 1
            assert audit_steps[0]['run'] == (
                'python -m pip install --upgrade pip-audit\n'
                'pip-audit -r app/requirements.txt --ignore-vuln GHSA-rr9w-vmjp-9cg9\n'
            )
            assert not audit_steps[0].get('continue-on-error')
            audit_steps[0]['run'] = (
                'python -m pip install --upgrade pip-audit\n'
                'pip-audit -r app/requirements.txt\n'
            )
            # BUG-2026-12-22-023：新增长期维护架构门禁与规则加载预算门禁（阻塞门禁，无 continue-on-error）。
            # 精确核验两条新增步骤内容与位置，再归一化保留原有全量快照哈希。
            expected_added = [
                {
                    'name': 'Lint - 架构质量自动化门禁',
                    'run': 'python3 scripts/lint_architecture.py --full-gate',
                },
                {
                    'name': 'Lint - 规则与技能指引一致性检查',
                    'run': 'python3 .agents/skills/wms-regression-test/scripts/check_guidance.py',
                },
            ]
            for added_step in expected_added:
                matched = [s for s in job['steps'] if s.get('name') == added_step['name']]
                assert matched == [added_step], matched
                job['steps'].remove(added_step)
        if name == 'ci' and key.startswith('unit-tests-shard-'):
            shard = key.rsplit('-', 1)[1]
            # The sole added step publishes diagnostics; compare it exactly,
            # then keep the original execution payload's hash unchanged.
            assert job['steps'].pop() == {
                'name': 'Upload unit failure details', 'if': 'always()',
                'uses': 'actions/upload-artifact@v7',
                'with': {'name': f'unit-shard-{shard}-results',
                         'path': f'output/unit-shard-{shard}.*',
                         'if-no-files-found': 'warn'},
            }
        if name == 'perf':
            # The reviewed isolation change moves host setup into the immutable
            # image. Check every permitted difference, retaining the old hash.
            assert len(job['steps']) == 4
            assert job['steps'][2] == {
                'name': 'Perf baseline compare (alarm-only, P2-1)',
                'run': 'python scripts/run_ci_isolated.py -- python scripts/perf_baseline.py '
                       '--seconds 2 --compare scripts/perf_baseline.json --output output/perf_current.json\n',
            }
            assert job['steps'][3]['with']['path'] == 'output/perf_current.json'
            image = (ROOT / 'scripts/ci-test.Dockerfile').read_text(encoding='utf-8')
            assert 'RUN pip install --no-cache-dir -r /opt/requirements/requirements-test.txt' in image
            assert 'USER 10001:10001' in image
            job['steps'][2]['run'] = ('python scripts/perf_baseline.py --seconds 2 '
                '--compare scripts/perf_baseline.json --output /tmp/perf_current.json\n')
            job['steps'][3]['with']['path'] = '/tmp/perf_current.json'
            job['steps'][2:2] = [
                {'name': 'Install dependencies', 'run': 'python -m pip install --upgrade pip\n'
                    'pip install -r app/requirements-test.txt\n'},
                {'name': 'Create required directories', 'run': 'mkdir -p app/logs app/instance app/uploads logs\n'},
            ]
        # The original payload still runs verbatim inside the new boundary.
        # Normalize only this exact launcher; do not replace/update old hashes.
        for step in job['steps']:
            command = step.get('run', '')
            prefix = 'python3 scripts/run_ci_isolated.py -- python scripts/'
            if command.startswith(prefix):
                step['run'] = 'python3 scripts/' + command[len(prefix):]
            if step.get('with', {}).get('path') == 'output/verify_failures_summary.md':
                step['with']['path'] = 'verify_failures_summary.md'
        actual = hashlib.sha256(json.dumps(job, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        assert actual == expected, key


@pytest.mark.parametrize('name', ['ci', 'verify'])
def test_dynamic_validation_commands_require_the_kernel_launcher(name):
    targets = {'verify_wms_bugs.py', 'ci_check_inventory_identity.py', 'run_changed_tests.py',
               'run_tests_sharded.py', 'run_verify_parallel.py', 'run_smoke_in_ci.py',
               'verify_ai_all.py', 'verify_production_readiness.py', 'material_browser_check.cjs'}
    checked = 0
    for job in workflow(name)['jobs'].values():
        for step in job['steps']:
            command = step.get('run', '')
            if any('/' + target in command for target in targets):
                assert command.startswith('python3 scripts/run_ci_isolated.py -- '), command
                assert not step.get('continue-on-error')
                checked += 1
    assert checked == (17 if name == 'ci' else 3)


def test_performance_advisory_never_hides_classifier_or_docs_failure():
    needs = results('perf', False)
    needs['perf']['result'] = 'failure'
    result = run_gate('perf', needs)
    assert result.returncode == 0
    assert '::warning::Performance baseline failed' in result.stdout
    needs['changes']['result'] = 'failure'
    assert run_gate('perf', needs).returncode != 0
    needs = results('perf', True)
    needs['docs-skip']['result'] = 'failure'
    assert run_gate('perf', needs).returncode != 0
