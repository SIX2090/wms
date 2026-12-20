"""The six December integration scenarios must run inside each verified memory job."""
from importlib import import_module

import pytest


@pytest.mark.parametrize(('module', 'scenario'), [
    ('ai_draft_idempotency', 'aud006_cas_failed_retry_and_stale_lease_old_vs_new_request'),
    ('ai_draft_idempotency', 'aud006_wechat_same_notice_next_day_retry_vs_two_independent_arrivals'),
    ('batch_ops', 'aud008a_select_all_multi_warehouse_date_type_isolation'),
    ('batch_ops', 'aud008b_batch_delete_and_revert_three_states'),
    ('purchase_pending_receipt', 'aud009a_purchase_pending_receipt_lifecycle_and_short_delivery_basis'),
    ('tail_cleanup', 'aud005b_005c_009b_copy_guards_and_selection_rollback'),
])
def test_audit_integration_enabled_in_verified_runtime(module, scenario):
    # conftest already verified the OS capability. A stale opt-in flag must not
    # silently disable these scenarios on the supported CI / LPAC runners.
    subject = import_module('tests.test_audit_20261203_' + module)
    marks = getattr(getattr(subject, 'test_' + scenario), 'pytestmark', ())
    conditions = [mark.args[0] for mark in marks if mark.name == 'skipif']
    assert conditions == [False], (scenario, conditions)
