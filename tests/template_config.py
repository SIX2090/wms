"""Read the actual rendered JSON configuration, never executable script text."""
import json
import re


def read_config(html, config_id):
    blocks = re.findall(r'<script type="application/json" id="' + re.escape(config_id)
                        + r'">(.*?)</script>', html, re.S)
    assert len(blocks) == 1, config_id
    return json.loads(blocks[0])


def detail_globals(direction, order=None, **context):
    """Render the page's own initialization data for fragment-level Node fixtures."""
    from pathlib import Path
    from jinja2 import Environment

    template = Path(__file__).resolve().parents[1] / f'app/templates/{direction}_order_detail.html'
    text = template.read_text(encoding='utf-8')
    preamble = text.partition('{% block ')[0]
    assignments = re.findall(r'^\s*({% set [^\n]+?%})\s*$', preamble, re.MULTILINE)
    values = dict(order=order if order is not None else dict(id=7, status='pending', business_type='采购入库'
                  if direction == 'in' else '领料单'), push_source=None, url_for=lambda *a, **kw: '/labels')
    values.update(context)
    env = Environment(autoescape=True)
    configs = {}
    for key in (direction + 'DetailConfig', direction + 'GridConfig'):
        block = text.split('id="' + key + 'Data">', 1)[1].split('</script>', 1)[0]
        rendered = env.from_string('\n'.join([*assignments, block])).render(**values)
        configs[key] = json.loads(rendered)
    return configs


def detail_script(direction, **params):
    return '\n'.join(f'const {name} = {json.dumps(data)};' for name, data in
                     detail_globals(direction, **params).items()) + '\n'
