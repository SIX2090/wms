"""Package the browser connector with the same reviewed page reader as WebView2."""
from pathlib import Path
import zipfile


def build(destination):
    root = Path(__file__).resolve().parent
    reader = (root.parent / 'shipment_browser' / 'hll-export.js').read_text(encoding='utf-8')
    with zipfile.ZipFile(destination, 'x', compression=zipfile.ZIP_DEFLATED) as package:
        for name in ('manifest.json', 'wms.js', 'worker.js', 'portal.js', 'open-excel.js', 'start-relay.ps1', 'README.md'):
            package.write(root / name, name)
        package.writestr('orders.js', 'const startBrowserExport = ' + reader.rstrip() + ';\n')


if __name__ == '__main__':
    import sys
    build(sys.argv[1])
