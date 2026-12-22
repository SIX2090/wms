"""Exercise the WMS gateway with a disposable Nginx prefix and loopback-only backends.

Run explicitly with python tests/test_wms_maintenance_gateway.py /path/to/nginx.
The ordinary source check requires no installed web server.
"""
import concurrent.futures
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time


TEMPLATE = Path(__file__).resolve().parents[1] / 'app/nginx_wms_server_block.conf'


def test_maintenance_contract():
    text = TEMPLATE.read_text('utf-8')
    health, business = text.split('location /healthz {', 1)[1].split('location / {', 1)
    assert 'proxy_pass http://127.0.0.1:8080;' in health
    assert 'wms-maintenance.flag' not in health
    assert 'if (-f conf/wms-maintenance.flag)' in business
    assert 'proxy_next_upstream off;' in business
    assert 'proxy_intercept_errors off;' in business
    assert 'X-WMS-Maintenance "1" always' in business
    assert 'Retry-After 2 always' in business
    assert 'error_page 502' not in text
    assert 'return 503' in business


def _exercise(binary, root):
    seen = []
    started, finish = Event(), Event()

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append((self.command, self.path))
            if self.path == '/api/inbound':
                self.rfile.read(int(self.headers.get('Content-Length', '0')))
                started.set()
                finish.wait(15)
            code = 503 if self.path == '/ordinary' else 200
            self.send_response(code)
            self.end_headers()
            self.wfile.write(b'backend')

        do_POST = do_GET

    def request(path, method='GET'):
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=12)
        try:
            conn.request(method, path, b'{}' if method == 'POST' else None)
            reply = conn.getresponse()
            return reply.status, reply.headers, reply.read()
        finally:
            conn.close()

    def assert_paused(path, method='GET'):
        status, headers, body = request(path, method)
        assert status == 503, (method, path, status)
        assert headers['X-WMS-Maintenance'] == '1'
        assert headers['Retry-After'] == '2'
        assert headers['Cache-Control'] == 'no-store'
        assert headers['Strict-Transport-Security']
        assert json.loads(body)['status'] == 'error'

    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1', 0))
        port = reserve.getsockname()[1]
    with ThreadingHTTPServer(('127.0.0.1', 0), Backend) as backend:
        upstream = backend.server_port
        assert not {port, upstream}.intersection({80, 443, 8080, 8081, 5000})
        assert port != upstream
        (root / 'conf').mkdir()
        (root / 'logs').mkdir()
        (root / 'temp').mkdir()
        flag = root / 'conf/wms-maintenance.flag'
        # Keep the template's actual locations. No TLS keys, site files or live config.
        text = TEMPLATE.read_text('utf-8')
        locations = text[text.index('location /healthz {'):].replace('127.0.0.1:8080', f'127.0.0.1:{upstream}')
        conf = ('worker_processes 1;\npid logs/test.pid;\nevents { worker_connections 64; }\n'
                'http { server { listen 127.0.0.1:%d;\n' % port + locations + '\n}\n')
        assert '127.0.0.1:8080' not in conf
        (root / 'conf/nginx.conf').write_text(conf, encoding='utf-8')
        exe = shutil.copy2(binary, root / Path(binary).name)
        cmd = [str(exe), '-p', root.as_posix() + '/', '-c', 'conf/nginx.conf']
        options = dict(cwd=root, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        validation = subprocess.run(cmd + ['-t'], **options, capture_output=True, timeout=10)
        if validation.returncode:
            raise RuntimeError(validation.stderr.decode(errors='replace') + (root / 'logs/error.log').read_text(errors='replace'))
        Thread(target=backend.serve_forever, daemon=True).start()
        proc = subprocess.Popen(cmd + ['-g', 'daemon off;'], **options)
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError('isolated Nginx exited')
                try:
                    if request('/healthz')[0] == 200:
                        break
                except OSError:
                    pass
                time.sleep(.05)
            else:
                raise RuntimeError('isolated Nginx not ready')
            status, headers, body = request('/ordinary')
            assert (status, body) == (503, b'backend')
            assert headers['X-WMS-Maintenance'] is None
            with concurrent.futures.ThreadPoolExecutor(1) as pool:
                current = pool.submit(request, '/api/inbound', 'POST')
                try:
                    assert started.wait(5)
                    flag.touch(exist_ok=False)
                    assert_paused('/api/warehouses')
                    assert_paused('/api/inbound', 'POST')
                    assert request('/healthz')[0] == 200
                    assert not current.done()
                finally:
                    finish.set()
                assert current.result()[0] == 200
            assert seen.count(('POST', '/api/inbound')) == 1
            assert ('GET', '/api/warehouses') not in seen
            backend.shutdown()
            backend.server_close()
            assert_paused('/api/warehouses')
            assert_paused('/api/inbound', 'POST')
            assert request('/healthz')[0] == 502
            # Without planned maintenance the original gateway outage must remain visible.
            flag.unlink()
            try:
                status, headers, _ = request('/api/warehouses')
                assert status == 502 and headers['X-WMS-Maintenance'] is None
            finally:
                flag.touch(exist_ok=False)
            with ThreadingHTTPServer(('127.0.0.1', upstream), Backend) as restored:
                Thread(target=restored.serve_forever, daemon=True).start()
                try:
                    assert request('/healthz')[0] == 200
                    assert_paused('/api/warehouses')
                    flag.unlink()
                    assert request('/api/warehouses')[0] == 200
                    assert seen.count(('POST', '/api/inbound')) == 1
                finally:
                    restored.shutdown()
        finally:
            finish.set()
            backend.shutdown()
            if proc.poll() is None:
                assert int((root / 'logs/test.pid').read_text().strip()) == proc.pid
                subprocess.run(cmd + ['-s', 'quit'], **options, check=True, timeout=10)
                proc.wait(timeout=15)


if __name__ == '__main__':
    with TemporaryDirectory(prefix='wms-gateway-') as workspace:
        _exercise(Path(sys.argv[1]).resolve(strict=True), Path(workspace).resolve())
    test_maintenance_contract()
    print('PASS: inflight write, maintenance, outage, recovery, no replay')
