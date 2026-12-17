"""One process-local lock per print-template target, shared by both route families."""
from __future__ import annotations

import threading as _threading
_TPL_LOCKS_GUARD = _threading.Lock()
_TPL_EDIT_LOCKS: dict[tuple[str, int], _threading.Lock] = {}


def _get_template_edit_lock(prefix: str, template_id: int) -> _threading.Lock:
    key = (str(prefix), int(template_id))
    with _TPL_LOCKS_GUARD:
        lock = _TPL_EDIT_LOCKS.get(key)
        if lock is None:
            lock = _threading.Lock()
            _TPL_EDIT_LOCKS[key] = lock
        return lock
