"""Read a template and the actual local scripts referenced by its script tags."""
import json
import re
from html import unescape
from pathlib import Path


def page_source(path):
    path = Path(path)
    return page_html_source(path.read_text(encoding="utf-8"))


def page_html_source(source):
    static = Path(__file__).resolve().parents[1] / "app" / "static"
    def load(match):
        tag = match.group(0)
        filename = re.search(r"filename\s*=\s*['\"]([^'\"]+\.js)['\"]", tag)
        if not filename:
            filename = re.search(r"/static/(js/pages/(?:opening-stock|print-template-editor|in-order-add|in-order-draft|in-order-product|out-order-add|out-order-recipient|after-sale-out-add)\.js)", tag)
        if not filename or not filename.group(1).startswith("js/pages/"):
            return tag
        target = (static / filename.group(1)).resolve()
        assert target.is_relative_to(static.resolve()), target
        return tag + "\n" + target.read_text(encoding="utf-8")
    return re.sub(r"<script\b[^>]*\bsrc=[^>]*>\s*</script>", load, source)


def in_order_add_data(html):
    match = re.search(r'<script type="application/json" id="in-order-add-data">(.*?)</script>', html, re.S)
    assert match, "in-order add page data is missing"
    return json.loads(match[1])


def receipt_unit_binding_source(source):
    return source[source.index('function getMaterialUnitId('):source.index('function escapeAttr(')]


def document_detail_back_href(template, list_url, embedded):
    from jinja2 import Environment

    source = Path(template).read_text(encoding="utf-8")
    link = re.search(r"{% set back_base = .*?%}\s*<a data-wms-back\b.*?</a>", source, re.S)
    assert link, "detail back control is missing"
    html = Environment(autoescape=True).from_string(link[0]).render(
        return_list_url=list_url, request={"args": {"embedded": "1"} if embedded else {}},
    )
    return unescape(re.search(r'href="([^"]+)"', html)[1])


def page_style_source(path):
    """Keep style behavior assertions bound to the sheets the template loads."""
    source = Path(path).read_text(encoding="utf-8")
    static = (Path(__file__).resolve().parents[1] / "app/static").resolve()

    def load(match):
        tag = match.group(0)
        filename = re.search(r"filename\s*=\s*['\"](css/[^'\"]+\.css)['\"]", tag)
        if not filename:
            return tag
        target = (static / filename.group(1)).resolve()
        assert target.is_relative_to(static), target
        return tag + "\n" + target.read_text(encoding="utf-8")

    return re.sub(r"<link\b[^>]*>", load, source)
