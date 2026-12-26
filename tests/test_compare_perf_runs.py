"""Advisory comparisons use verified, complete, like-for-like observations."""
from copy import deepcopy
import unittest

from scripts.compare_perf_runs import compare_perf_runs, perf


class TestArchivedPerformance(unittest.TestCase):
    def setUp(self):
        self.base = dict(git_sha='a' * 40, measurement_profile=perf.MEASUREMENT_PROFILE,
                         platform='Linux', python='3.11', config=dict(
                             seconds=2, concurrency=2, seed_materials=300,
                             database='synthetic sqlite memory', transport='owned waitress HTTP'),
                         endpoints={e['key']: dict(path=e['path'], count=10, errors=0, p95_ms=100)
                                    for e in perf.ENDPOINTS})
        self.target = deepcopy(self.base)
        self.target['git_sha'] = 'b' * 40

    def compare(self):
        return compare_perf_runs(self.base, self.target, 'a' * 40, 'b' * 40)

    def test_compare_perf_runs(self):
        row = self.target['endpoints']['dashboard']
        row['p95_ms'] = 150
        self.assertEqual(self.compare()['status'], 'no_regression')
        row['p95_ms'] = 151
        self.assertEqual(self.compare()['alerts'][0]['key'], 'dashboard')

    def test_version_and_profile(self):
        for key, value in [('git_sha', 'a' * 40), ('measurement_profile', 'sqlite-file-waitress-v1'),
                           ('platform', 'Windows'), ('python', '3.12')]:
            self.target[key] = value
            with self.assertRaises(ValueError, msg=key):
                self.compare()
            self.target[key] = 'b' * 40 if key == 'git_sha' else self.base[key]
        self.target['config']['seconds'] = 1
        with self.assertRaises(ValueError):
            self.compare()

    def test_partial_or_bad_samples(self):
        for field, value in [('count', 0), ('errors', 1), ('p95_ms', float('nan')), ('path', '/other')]:
            row = self.target['endpoints']['dashboard']
            row[field] = value
            with self.assertRaises(ValueError, msg=field):
                self.compare()
            row[field] = self.base['endpoints']['dashboard'][field]
        del self.target['endpoints']['dashboard']
        with self.assertRaises(ValueError):
            self.compare()

    def test_compare_measurement_profiles(self):
        for field, value in [('concurrency', 1), ('database', 'file'), ('seconds', 10),
                             ('seed_materials', 301), ('transport', 'test client')]:
            target = deepcopy(self.target)
            target['config'][field] = value
            with self.subTest(field=field):
                result = perf.compare_measurement_profiles(self.base, target)
                self.assertEqual(result['status'], 'incomparable')
                self.assertFalse(result['alerts'])
        for field, value in [('errors', 1), ('count', 0), ('count', True),
                             ('p95_ms', float('nan')), ('path', '/wrong')]:
            target = deepcopy(self.target)
            target['endpoints']['dashboard'][field] = value
            with self.subTest(field=field):
                self.assertEqual(perf.compare_measurement_profiles(self.base, target)['status'],
                                 'incomparable')
        del self.target['endpoints']['dashboard']
        self.assertEqual(perf.compare_measurement_profiles(self.base, self.target)['status'],
                         'incomparable')

    def test_invalid_matching_configs_are_not_a_baseline(self):
        for field, value in [('database', 'file'), ('concurrency', True), ('seconds', -2)]:
            original = self.base['config'][field]
            for report in (self.base, self.target):
                report['config'][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.compare()
            for report in (self.base, self.target):
                report['config'][field] = original
