"""Run the actual inbound transaction tail with synthetic boundaries and no WMS import."""
import ast
from contextlib import nullcontext
import json
from pathlib import Path
import sys
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

from flask import Flask, g, jsonify

ROOT = Path(__file__).resolve().parents[1]


def _compile_tail(ns, batch):
    # The extracted nodes are sliced below. Never share a mutated tree across scenarios.
    routes = ast.parse((ROOT / 'app/routes/in_order.py').read_text(encoding='utf8'))
    web_tree = ast.parse((ROOT / 'app/services/web_document_idempotency.py').read_text(encoding='utf8'))
    name = 'batch_complete_in_order' if batch else '_finish_in_order'
    fn = next(n for n in ast.walk(routes) if isinstance(n, ast.FunctionDef) and n.name == name)
    marker = 'stage_stock_document_snapshot' if batch else 'audit_reason'
    # Keep the original exception and commit boundaries including the success return.
    block = next(n for n in ast.walk(fn) if isinstance(n, ast.Try)
                 and any(ast.unparse(s).startswith(marker) for s in n.body))
    start = next(i for i, s in enumerate(block.body) if ast.unparse(s).startswith(marker))
    block.body = block.body[start:]
    if batch:
        base = ast.parse('def finish():\n completed = 0\n pass\n return completed, completed_orders, skipped').body[0]
        base.body[1] = block
    else:
        outer = next(n for n in ast.walk(fn) if isinstance(n, ast.Try) and block in n.body)
        outer.body = outer.body[outer.body.index(block):]
        base = ast.parse('def finish():\n pass').body[0]
        base.body = [outer]
    helpers = [n for n in routes.body if isinstance(n, ast.FunctionDef)
               and n.name == '_notify_completed_in_order']
    web = [n for n in web_tree.body if isinstance(n, ast.FunctionDef)
           and n.name in ('stage_document_response', 'merge_staged_document_response', 'prepare_saved_stock', 'stage_saved_inbound_response')]
    exec(compile(ast.Module(helpers + web + [base], []), name, 'exec'), ns)


class CompletionBoundary(unittest.TestCase):
    def exercise(self, batch, failure=None, save=False, auto=True):
        events = []
        def hit(label):
            events.append(label)
            if failure == label or (failure == 'warning' and label == 'config'):
                raise RuntimeError('synthetic')
        app = Flask(__name__)
        logger = (patch.object(app.logger, 'warning', side_effect=lambda *a: hit('warning'))
                  if failure == 'warning' else nullcontext())
        session = Mock()
        session.commit.side_effect = lambda: hit('commit')
        session.rollback.side_effect = lambda: hit('rollback')
        query = Mock()
        query.filter_by.side_effect = lambda **kw: (hit('config'), Obj(first=lambda: Obj(id=4)))[1]
        def dispatch(app_ref, config_id, order_id, order_no):
            # Exercise the registered Flask extension, not app's former module namespace.
            self.assertIs(app_ref, app)
            self.assertEqual((config_id, order_id, order_no), (4, 11, 'IN11'))
            hit('thread')
        app.extensions['wms_share_completed_receipt'] = dispatch
        order = Obj(id=11, order_no='IN11')
        ns = dict(app=app, saved_payload=None, db=Obj(session=session), order=order, id=11, force_submit=False,
                  auto_requisition=Obj(id=12, order_no='OUT12') if auto else None,
                  WechatShareConfig=Obj(query=query), completed_orders=[], skipped=[],
                  log_operation=lambda *a, **kw: hit('log'), audit_checkpoint=None,
                  stage_stock_document_snapshot=lambda *a, **kw: hit('audit'),
                  g=g, json=json, jsonify=jsonify, api_error=lambda msg: (jsonify(msg=msg), 400))
        _compile_tail(ns, batch)
        stderr = patch.object(sys, 'stderr', None) if failure == 'warning' else nullcontext()
        with app.test_request_context(), logger, stderr:
            if save:
                receipt = Obj(response_json='')
                g.web_document_receipt = (receipt, 'key')
                original = ns['stage_document_response']
                def stage(payload):
                    hit('receipt')
                    original(payload)
                ns['stage_document_response'] = stage
                self.assertIsNone(ns['prepare_saved_stock'](order))
                ns['saved_payload'] = dict(id=11, order_no='IN11', status='success')
                result = ns['finish']()
                return app.make_response(result).get_json(), json.loads(receipt.response_json or '{}'), events
            result = ns['finish']()
            return (result if batch else app.make_response(result).status_code), events

    def test_notify_completed_in_order(self):
        for batch in (True, False):
            for failure in ('config', 'thread', 'warning', None):
                with self.subTest(batch=batch, failure=failure):
                    result, events = self.exercise(batch, failure)
                    self.assertIn(failure or 'thread', events)
                    self.assertEqual(result, (1, ['IN11'], []) if batch else 200)
                    self.assertEqual(events.count('commit'), 1)
                    self.assertLess(events.index('commit'), events.index('config'))
                    if failure in ('thread', None):
                        self.assertLess(events.index('config'), events.index('thread'))
                        self.assertEqual(events.count('thread'), 1)
                    else:
                        self.assertNotIn('thread', events)
                    self.assertNotIn('rollback', events)

    def test_first_result_and_receipt(self):
        for auto in (True, False):
            body, receipt, events = self.exercise(False, 'thread', save=True, auto=auto)
            self.assertEqual(body['id'], 11)
            self.assertEqual(body['order_no'], 'IN11')
            self.assertIs(body['completed'], True)
            self.assertEqual(body.get('auto_requisition_id'), 12 if auto else None)
            self.assertEqual(body.get('auto_requisition_no'), 'OUT12' if auto else None)
            self.assertEqual('OUT12' in body['msg'], auto)
            self.assertEqual(receipt, dict(fingerprint='key', response=body))
            self.assertEqual(events.count('receipt'), 1)
            self.assertLess(events.index('audit'), events.index('receipt'))
            self.assertLess(events.index('receipt'), events.index('commit'))
            self.assertEqual(events.count('commit'), 1)

    def test_receipt_failure_rolls_back(self):
        body, receipt, events = self.exercise(False, 'receipt', save=True)
        self.assertEqual(body['status'], 'error')
        self.assertFalse(receipt)
        self.assertIn('rollback', events)
        self.assertNotIn('commit', events)

    def test_precommit_failure(self):
        for batch in (True, False):
            for failure in ('audit', 'log', 'commit'):
                result, events = self.exercise(batch, failure)
                self.assertIn(failure, events)
                self.assertIn('rollback', events)
                self.assertNotIn('config', events)
                self.assertEqual(result, (0, [], ['IN11(错误)']) if batch else 500)


if __name__ == '__main__':
    unittest.main()
