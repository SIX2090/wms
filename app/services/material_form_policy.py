"""Script policy for the migrated material and master-data pages.

Hashes are reviewed constants, not computed from response HTML. Another CSP
header intersects with the existing policy, so stricter local policies remain.
"""
from flask import request


SHARED_SCRIPT_HASHES = (
    'Gg9JoX6M18tWr18PlDUCqAjGp5JCMgAv6mejRyhhpqc=',
    'quHh3qf2gZoeL2+r7K5FpAzJ0tfnJjE71ledX/cYLkw=',
)

MATERIAL_SCRIPT_ENDPOINTS = frozenset({
    'material_list', 'add_material', 'category_list', 'unit.unit_list',
    'mobile_material_detail', 'print_material_archive',
    'in_order_list', 'out_order_list', 'after_sale_out_list',
    'in_order_add_page', 'out_order_add_page',
    'after_sale_out_add_page', 'after_sale_out_edit_page',
})


def material_page_uses_strict_scripts():
    """Apply the same reviewed policy to normal and embedded page entry."""
    return request.method == 'GET' and request.endpoint in MATERIAL_SCRIPT_ENDPOINTS


def apply_material_script_policy(response):
    """Allow reviewed shell startup scripts; page code is a same-origin asset."""
    if (material_page_uses_strict_scripts()
            and response.status_code == 200 and response.mimetype == 'text/html'):
        hashes = ' '.join("'sha256-" + value + "'" for value in SHARED_SCRIPT_HASHES)
        response.headers.add('Content-Security-Policy',
                             "script-src 'self' " + hashes + "; script-src-attr 'none'")
    return response
