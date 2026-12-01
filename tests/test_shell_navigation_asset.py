"""Execute the shell navigation script and verify its real cacheable loading."""
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace

import app as app_module
from jinja2 import Environment, FileSystemLoader
import pytest

ROOT = Path(__file__).resolve().parents[1]
ASSET = 'js/pages/shell-navigation.js'


def render_shell(role='viewer', *, request_args=None, **assets):
    return Environment(autoescape=True, loader=FileSystemLoader(ROOT / 'app/templates')).from_string(
        (ROOT / 'app/templates/base.html').read_text(encoding='utf-8')
    ).render(current_user=SimpleNamespace(is_authenticated=True, role=role, username='fixture', id=1),
             csrf_token=lambda: 'fixture-token', config={'STATIC_VERSION': 'nav-test-v1'},
             request=SimpleNamespace(args=request_args or {}),
             url_for=lambda endpoint, **values: '/static/' + values['filename'] if endpoint == 'static' else '/' + endpoint,
             **assets)


@pytest.mark.parametrize('role', ['viewer', 'warehouse', 'admin'])
def test_navigation_loads_once_with_defer(role):
    class Scripts(HTMLParser):
        def __init__(self):
            super().__init__()
            self.sources = []

        def handle_starttag(self, tag, attrs):
            if tag == 'script':
                self.sources.append(dict(attrs))

    html = render_shell(role)
    parser = Scripts()
    parser.feed(html)
    matches = [attrs for attrs in parser.sources if attrs.get('src') == '/static/' + ASSET + '?v=nav-test-v1']
    assert len(matches) == 1
    assert 'defer' in matches[0] and not {'async', 'type'} & matches[0].keys()
    assert html.index('css/shell.css') < html.index(ASSET) < html.index('function refreshCsrfToken')
    assert 'function closeModuleMenus' not in html
    assert 'function toggleModuleMenu' not in html


@pytest.mark.parametrize('request_args, expected', [
    ({}, 'width=device-width, initial-scale=1.0'),
    ({'mobile': '1'}, 'width=device-width, initial-scale=1.0, viewport-fit=cover'),
])
def test_shell_viewport_keeps_browser_zoom_available(request_args, expected):
    viewports = re.findall(r'<meta name="viewport" content="([^"]+)">', render_shell(request_args=request_args))
    assert viewports == [expected]


def test_navigation_external_asset_keeps_the_verified_script_bytes():
    source = (ROOT / 'app/static' / ASSET).read_text(encoding='utf-8').encode('utf-8')
    # Includes the intentional zoom, business-type breadcrumbs and viewport positioning.
    assert hashlib.sha256(source).hexdigest() == '708ddbf07ee101c659545e87b519e4f08e43b75bab768c0b92957daf4cdc0f00'
    assert b'{{' not in source and b'{%' not in source


def test_navigation_response_supports_browser_cache_and_etag():
    client = app_module.app.test_client()
    response = client.get('/static/' + ASSET + '?v=nav-test-v1')
    assert response.status_code == 200
    assert response.mimetype in {'text/javascript', 'application/javascript'}
    assert response.data == (ROOT / 'app/static' / ASSET).read_bytes()
    assert response.cache_control.public and response.cache_control.max_age == 31536000
    assert response.headers['ETag']
    assert client.get('/static/' + ASSET, headers={'If-None-Match': response.headers['ETag']}).status_code == 304


@pytest.mark.parametrize('path,query,menu_href,expected', [
    ('/in_order', '?type=purchase_in', None, '采购管理'),
    ('/in_order', '?type=product_in', None, '产品管理'),
    ('/in_order', '?type=product_in&embedded=1', None, '产品管理'),
    ('/in_order/7/edit', '', None, '采购管理'),
    ('/in_order/8', '?type=purchase_in', '/in_order?type=product_in', '产品管理'),
    ('/in_order/8', '?type=product_in', '/in_order/add', '采购管理'),
    ('/', '', None, None), ('/unlisted', '', None, None),
])
def test_actual_script_preserves_menu_breadcrumb_date_and_touch_behavior(path, query, menu_href, expected):
    # Resolve the script from the actual template; old inline source is also runnable
    # during the rollback check so behavior controls do not fail on a missing file.
    template = (ROOT / 'app/templates/base.html').read_text(encoding='utf-8')
    if "filename='" + ASSET + "'" in template:
        source = (ROOT / 'app/static' / ASSET).read_text(encoding='utf-8')
    else:
        source = next(body for body in re.findall(r'<script>(.*?)</script>', template, re.S) if 'function closeModuleMenus' in body)
    node = shutil.which('node')
    assert node, 'Node.js required for shell navigation behavior'
    program = r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
const p=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const listeners={},timers=[];let hover=null;
function element(){const classes=new Set();return {attrs:{},dataset:{},children:[],style:{},textContent:'',hidden:true,
 classList:{contains:k=>classes.has(k),add:k=>classes.add(k),remove:k=>classes.delete(k),toggle(k,on){if(on)classes.add(k);else classes.delete(k);}},
 setAttribute(k,v){this.attrs[k]=v;},getAttribute(k){return this.attrs[k]??null;},appendChild(child){this.children.push(child);},
 addEventListener(name,fn){this[name]=fn;}};}
const menus=[element(),element()],buttons=[element(),element()];
menus.forEach((menu,i)=>{menu.querySelector=selector=>selector==='.module-toggle'?buttons[i]:null;buttons[i].closest=()=>menu;});
const sidebar=element(),date=element(),nav=element(),list=element();date.value='2026-10-24';
function link(href,module){const node=element();node.attrs.href=href;node.textContent='menu';
 node.closest=()=>({querySelector:()=>({textContent:module})});return node;}
const links=[link('/in_order?type=purchase_in','采购管理'),link('/in_order?type=product_in','产品管理'),
 link('/in_order/add','采购管理')];
const document={title:'明细 <原样显示>',
 addEventListener(name,fn,options){(listeners[name]??=[]).push({fn,options});},
 querySelectorAll(s){if(s==='.module-menu.open')return menus.filter(m=>m.classList.contains('open'));
 if(s==='input[type="date"]')return [date];if(s==='.sidebar .flyout-link[href]')return links;throw Error(s);},
 querySelector(s){if(s==='.sidebar')return sidebar;if(s==='.module-menu:hover')return hover;
 if(s==='.module-menu.open')return menus.find(m=>m.classList.contains('open'))||null;throw Error(s);},
 getElementById:id=>id==='wmsBreadcrumb'?nav:id==='wmsBreadcrumbList'?list:
  id==='wmsDocumentMenu'&&p.menu_href?{content:p.menu_href}:null,
 createElement(tag){const node=element();if(tag==='a')Object.defineProperty(node,'href',{set(value){const u=new URL(value,'https://wms.test');node.pathname=u.pathname;node.search=u.search;}});return node;}};
const ctx={document,Date,URLSearchParams,window:{location:{pathname:p.path,search:p.query},
 addEventListener(){},setTimeout:(fn,delay)=>timers.push({fn,delay})}};
vm.createContext(ctx);vm.runInContext(p.source,ctx);
assert.equal(date.attrs.lang,undefined,'initializers must wait for DOM readiness');
for(const item of listeners.DOMContentLoaded)item.fn();
assert.equal(date.attrs.placeholder,'YYYY-MM-DD');assert.equal(date.attrs.lang,'zh-CN');assert.equal(date.style.fontVariantNumeric,'tabular-nums');
if(p.expected){assert.equal(nav.hidden,false);assert.equal(list.children.length,3);
 assert.equal(list.children[0].children[0].textContent,'首页');assert.equal(list.children[1].textContent,p.expected);
 assert.equal(list.children[2].textContent,document.title);assert.equal(list.children[2].attrs['aria-current'],'page');}
else {assert.equal(nav.hidden,true);assert.equal(list.children.length,0);}
ctx.toggleModuleMenu(buttons[0]);assert(menus[0].classList.contains('open'));assert.equal(buttons[0].attrs['aria-expanded'],'true');
listeners.mouseover[0].fn({target:{closest:()=>menus[1]}});
assert(!menus[0].classList.contains('open'));assert.equal(buttons[0].attrs['aria-expanded'],'false');assert(menus[1].classList.contains('open'));
assert.equal(menus[1].dataset.openedByHover,'true');ctx.toggleModuleMenu(buttons[1]);assert(menus[1].classList.contains('open'));
ctx.toggleModuleMenu(buttons[1]);assert(!menus[1].classList.contains('open'));assert.equal(buttons[1].attrs['aria-expanded'],'false');
ctx.toggleModuleMenu(buttons[0]);listeners.click[0].fn({target:{closest:s=>s==='.module-menu'?menus[0]:null}});assert(menus[0].classList.contains('open'));
listeners.click[0].fn({target:{closest:()=>null}});assert(!menus[0].classList.contains('open'));
ctx.toggleModuleMenu(buttons[0]);listeners.click[0].fn({target:{closest:s=>s.includes('flyout-link')?links[0]:menus[0]}});assert(!menus[0].classList.contains('open'));
ctx.toggleModuleMenu(buttons[0]);sidebar.mouseleave();assert.equal(timers[0].delay,120);hover=menus[0];timers.shift().fn();assert(menus[0].classList.contains('open'));
sidebar.mouseleave();hover=null;timers.shift().fn();assert(!menus[0].classList.contains('open'));
for(const event of ['touchstart','touchend','gesturestart','gesturechange','gestureend','wheel','dblclick']){
 assert.equal(listeners[event],undefined,'the page shell must leave '+event+' to browser defaults');
}
'''
    result = subprocess.run([node, '-e', program], input=json.dumps(dict(source=source, path=path, query=query, menu_href=menu_href, expected=expected)),
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_desktop_flyout_stays_in_view_on_click_hover_and_resize():
    source = (ROOT / 'app/static' / ASSET).read_text(encoding='utf-8')
    css = (ROOT / 'app/static/css/shell.css').read_text(encoding='utf-8')
    rules = re.search(r'\.sidebar \.module-flyout\s*\{([^}]+)\}', css).group(1)
    assert re.search(r'^\s*top: var\(--module-flyout-top, 0px\);', rules, re.M)
    assert 'overflow-y: auto;' in rules

    program = r'''
const {readFileSync} = require('node:fs');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const documentEvents = {}, windowEvents = {};
function createMenu(top, height, position = 'absolute') {
    const offset = {};
    const flyout = {position, getBoundingClientRect: () => ({height}), style: {
        setProperty(name, value) { offset[name] = value; },
    }};
    const button = {closest: () => menu, setAttribute() {}};
    const classes = new Set();
    const menu = {
        dataset: {},
        classList: {
            contains: name => classes.has(name), add: name => classes.add(name),
            remove: name => classes.delete(name),
            toggle: (name, open) => open ? classes.add(name) : classes.delete(name),
        },
        querySelector: selector => selector === '.module-flyout' ? flyout : button,
        getBoundingClientRect: () => ({top}),
    };
    return {menu, button, offset};
}
const inventory = createMenu(278, 680);
const masterData = createMenu(360, 460);
const mobile = createMenu(278, 680, 'static');
const opened = () => [inventory.menu, masterData.menu, mobile.menu].filter(menu => menu.classList.contains('open'));
const document = {
    querySelector: () => opened()[0], querySelectorAll: opened,
    addEventListener: (event, callback) => { documentEvents[event] = callback; },
};
const window = {
    innerHeight: 768, getComputedStyle: ({position}) => ({position}),
    addEventListener: (event, callback) => { windowEvents[event] = callback; },
};
const context = {document, window};
vm.runInNewContext(readFileSync(0, 'utf8'), context);

context.toggleModuleMenu(inventory.button);
assert.equal(inventory.offset['--module-flyout-top'], '-204px');
documentEvents.mouseover({target: {closest: () => masterData.menu}});
assert.equal(masterData.offset['--module-flyout-top'], '-66px');
window.innerHeight = 1080;
windowEvents.resize();
assert.equal(masterData.offset['--module-flyout-top'], '0px');
context.toggleModuleMenu(mobile.button);
assert.deepEqual(mobile.offset, {});
'''
    node = shutil.which('node')
    assert node, 'Node.js required for shell navigation behavior'
    result = subprocess.run([node, '-e', program], input=source, capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
