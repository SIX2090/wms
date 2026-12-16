"""Read the actual rendered JSON configuration, never executable script text."""
import json
import re


def read_config(html, config_id):
    blocks = re.findall(r'<script type="application/json" id="' + re.escape(config_id)
                        + r'">(.*?)</script>', html, re.S)
    assert len(blocks) == 1, config_id
    return json.loads(blocks[0])
