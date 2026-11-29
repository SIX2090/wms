"""Exercise click capture before the existing header sorter runs."""

from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_resize_click_is_consumed_without_blocking_the_next_sort():
    node = shutil.which('node')
    assert node, 'Node.js is required for the frontend regression'
    program = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const captures = {};
const header = {
    dataset: {sortable: 'order_no'},
    querySelector() { return null; },
    addEventListener(type, handler) { this[type] = handler; },
    closest() { return null; }
};
const location = {href: 'http://fixture/in_order?warehouse_id=2&status=pending&page=3'};
const initial = location.href;
const document = {
    addEventListener(type, handler, capture) {
        assert.equal(capture, true);
        captures[type] = handler;
    },
    querySelectorAll() { return [header]; }
};
const scope = vm.createContext({document, window: {location}, URL});
const sorter = source.indexOf('function setupSortableHeaders()');
vm.runInContext(source.slice(sorter, source.indexOf('\n// 单个删除', sorter)), scope);
scope.setupSortableHeaders();
const guard = source.indexOf('function setupColumnResizeClickGuard()');
if (guard !== -1) {
    assert.match(source, /\n    setupColumnResizeClickGuard\(\);/);
    vm.runInContext(source.slice(guard, sorter), scope);
    scope.setupColumnResizeClickGuard();
}
function handle(name, inHeader = true) {
    return {closest(selector) {
        return inHeader && selector.includes('thead th .' + name) ? this : null;
    }};
}
function press(target, button = 0) {
    captures.mousedown?.({target, button});
}
function click(target, detail = 1) {
    const event = {
        target, detail,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() { this.stopped = true; }
    };
    captures.click?.(event);
    if (!event.stopped) header.click.call(header, event);
    return event;
}

for (const name of ['cb-col-resizer', 'col-resize', 'resize-handle']) {
    const grip = handle(name);
    press(grip);
    const trailing = click(header);
    assert.equal(location.href, initial, 'resize click retargeted to the header sorted the page');
    assert.equal(trailing.defaultPrevented, true);
    press(grip);
    click(grip);
    assert.equal(location.href, initial);
}

// When releasing outside the table generates no click, the next real press starts fresh.
press(handle('cb-col-resizer'));
press(header);
click(header);
assert.equal(location.href, initial.replace('page=3', 'page=1') + '&sort=order_no&order=asc');
press(handle('cb-col-resizer'));
click(header, 0);
assert.equal(new URL(location.href).searchParams.get('order'), 'desc');
assert.equal(click(header).defaultPrevented, true);

// A similarly named control elsewhere must not interfere with header clicks.
location.href = initial;
press(handle('col-resize', false));
click(header);
assert.equal(new URL(location.href).searchParams.get('sort'), 'order_no');
'''
    result = subprocess.run(
        [node, '-e', program, str(ROOT / 'app/static/js/app.js')],
        capture_output=True, text=True, encoding='utf-8', timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
