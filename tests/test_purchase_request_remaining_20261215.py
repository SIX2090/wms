"""Only offer purchase request conversion while an eligible line remains."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from bs4 import BeautifulSoup
from jinja2 import Template

ROOT = Path(__file__).resolve().parents[1] / 'app'


class TestRequestRemaining(unittest.TestCase):
    def test_approved_push_controls_follow_line_balances(self):
        source = (ROOT / 'templates/purchase_request_detail.html').read_text(encoding='utf8')
        start = source.index('{% if (current_user.role', source.index('valid_items|length'))
        template = Template(source[start:source.index('<div class="table-responsive">', start)])
        for role, status, remaining, count in [
            ('purchase', 'approved', [0, 0], 0),
            ('admin', 'approved', [], 0),
            ('admin', 'approved', [0, 6], 2),
            ('purchase', 'approved', [0.0001, 0], 2),
            ('purchase', 'completed', [6], 0),
            ('warehouse', 'approved', [6], 0),
        ]:
            with self.subTest(role=role, status=status, remaining=remaining):
                html = template.render(current_user={'role': role}, order={'status': status, 'id': 3},
                                       valid_items=[SimpleNamespace(id=i, quantity=10) for i in range(len(remaining))],
                                       item_execution={i: {'remaining_to_order': q} for i, q in enumerate(remaining)})
                soup = BeautifulSoup(html, 'html.parser')
                self.assertEqual(len(soup.select('[data-purchase-request-action="createPurchaseOrder"]')), count)
                self.assertEqual(bool(soup.select('[aria-label="更多下推方式"]')), bool(count))
                if status == 'approved' and role == 'purchase' and not count:
                    self.assertIn('无可下推数量', soup.get_text())
