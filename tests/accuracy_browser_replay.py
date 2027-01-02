"""Export only synthetic responses in pytest. Replay in Edge with network requests blocked."""
import json
import os
from pathlib import Path
import sys


def save_replay(tmp_path, name, data):
    root = Path(__file__).resolve().parents[2]
    directory = tmp_path
    if (os.environ.get('WMS_TEST_RUNTIME_HANDLE', '').isdigit() and
            (root / 'pytest-manifest.json').is_file() and (root / 'logs').is_dir()):
        directory = root / 'logs'
    target = directory / f'{name}-ui.json'
    target.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return target


def replay(name, exercise):
    from playwright.sync_api import sync_playwright

    source = Path(sys.argv[1])
    if source.name != f'{name}-ui.json':
        raise ValueError('请使用对应的隔离页面记录')
    data = json.loads(source.read_text(encoding='utf-8'))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='msedge', headless=True)
        try:
            context = browser.new_context(service_workers='block', viewport={'width': 1440, 'height': 900})
            context.route('**/*', lambda route: route.abort())
            page = context.new_page()
            page.set_default_timeout(8000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            result = exercise(page, data)
            assert not errors, errors
            print(json.dumps({'offline': name, 'browser': browser.version, 'results': result}, ensure_ascii=False))
        finally:
            browser.close()
