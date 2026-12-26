"""Compare two archived perf_current.json reports without replacing the legacy CI baseline.

python scripts/compare_perf_runs.py BASE.json NEW.json --base-sha SHA --target-sha SHA
"""
import argparse
import json
from pathlib import Path
import re

if __package__:
    from . import perf_baseline as perf
else:
    import perf_baseline as perf


def compare_perf_runs(base, target, base_sha, target_sha):
    """Reject incomplete or unlike observations before applying the existing P95 advisory."""
    for report, sha in ((base, base_sha), (target, target_sha)):
        if not re.fullmatch(r'[0-9a-f]{40}', sha) or report.get('git_sha') != sha:
            raise ValueError('压测报告与指定提交不一致')
    result = perf.compare_measurement_profiles(base, target)
    if result['status'] == 'incomparable':
        raise ValueError(result['reason'])
    before, after = base['endpoints'], target['endpoints']
    result.update(base_sha=base_sha, target_sha=target_sha,
                  p95_ms={k: [before[k]['p95_ms'], after[k]['p95_ms']] for k in before})
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('--base-sha', required=True)
    parser.add_argument('--target-sha', required=True)
    args = parser.parse_args()
    try:
        comparison = compare_perf_runs(json.loads(args.base.read_bytes()), json.loads(args.target.read_bytes()),
                                       args.base_sha, args.target_sha)
    except (ValueError, OSError, AttributeError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(comparison, ensure_ascii=False, indent=2))
