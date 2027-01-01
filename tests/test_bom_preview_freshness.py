"""Exercise the actual BOM controllers with deliberately reordered GET responses."""
from pathlib import Path
import shutil
import subprocess

import pytest
from bs4 import BeautifulSoup


def test_requisition_lookup_includes_picker_in_swapped_body(bom_case):
    client, _ = bom_case
    response = client.get('/requisition?embedded=1', headers={'X-WMS-Sheet': 'ab' * 16})
    assert response.status_code == 200
    page = BeautifulSoup(response.get_data(as_text=True), 'html.parser')
    body = page.select_one('#wmsLookupBody')
    button = body.select_one('#openBomRequisition')
    assert button is not None
    # document-sheet.js only swaps the lookup body and loads controller scripts.
    modal = body.select_one(button['data-bs-target'])
    assert modal is not None, 'the lookup toolbar points at a modal outside the swapped body'
    assert modal.select_one('#bomRequisitionKittingResult') is not None
    assert len(page.select('#bomRequisitionModal')) == 1


@pytest.mark.parametrize('scenario', [
    'picker', 'pickerRace', 'pickerModal', 'pickerSheet', 'kitting', 'kittingRace', 'whereUsed', 'issue', 'stock',
])
def test_bom_preview_freshness(scenario):
    node = shutil.which('node')
    assert node, 'Node.js is required for the BOM interaction tests'
    result = subprocess.run(
        [node, str(Path(__file__).with_name('bom_preview_freshness.cjs')), scenario],
        capture_output=True, text=True, encoding='utf-8', timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
