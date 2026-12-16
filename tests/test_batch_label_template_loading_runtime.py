"""Real batch-label Excel rendering under asynchronous template switches; no printing or HTTP."""
from html.parser import HTMLParser
from tests.template_config import read_config
import json
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace as NS

import pytest
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[1]


class Nodes(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.nodes = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.nodes.append((tag, dict(attrs)))


PROGRAM = r'''
const assert=require('node:assert/strict'),vm=require('node:vm'),p=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const calls=[],pending=[],opened=[],logs=[],timers=[];let printed=0,closed=0;
class El{constructor(tag,attrs={}){this.tagName=tag.toLowerCase();this.attrs=attrs;this.children=[];this.events={};this.value=attrs.value||'';this.style={setProperty:(k,v)=>this.style[k]=v};this._text='';this._html='';this.disabled=false;}set innerHTML(v){this._html=String(v);this._text='';this.children=[];if(/<[a-z][\s\S]*>/i.test(this._html)){const child=new El('html-fragment');child._html=this._html;child.parentNode=this;this.children.push(child);this._html='';}}get innerHTML(){return this._html+this.children.map(c=>c.innerHTML||c.textContent).join('');}set textContent(v){this._text=String(v);this._html='';this.children=[];}get textContent(){return this._text+this._html.replace(/<[^>]*>/g,'')+this.children.map(c=>c.textContent).join('');}appendChild(child){this.children.push(child);child.parentNode=this;return child;}addEventListener(type,fn){(this.events[type]??=[]).push(fn);}fire(type){for(const fn of this.events[type]||[])fn.call(this,{target:this});}removeAttribute(k){delete this.attrs[k];}setAttribute(k,v){this.attrs[k]=v;}getAttribute(k){return this.attrs[k]??null;}}
const nodes=p.nodes.map(([tag,attrs])=>new El(tag,attrs)),ids=Object.fromEntries(nodes.filter(n=>n.attrs.id).map(n=>[n.attrs.id,n]));const root=new El('html'),body=new El('body');root.appendChild(body);
Object.defineProperty(El.prototype,'dataset',{get(){return {copies:this.attrs['data-copies']};}});
El.prototype.replaceChildren=function(...items){this.children=[];this._html='';this._text='';for(const item of items)this.appendChild(item);};
ids.labelConfigData.textContent=JSON.stringify(p.labelConfig);
const events={};const document={querySelectorAll(selector){
 if(selector==='.label-copies')return nodes.filter(n=>(n.attrs.class||'').split(/\s+/).includes('label-copies'));
 if(selector==='#labelCopies [data-copies]')return ids.labelCopies ? nodes.filter(n=>n.attrs['data-copies']!==undefined):[];
 throw Error('unsupported selector '+selector);
},readyState:'loading',body,getElementById:id=>ids[id]||body.children.find(n=>n.id===id)||null,createElement:tag=>new El(tag),documentElement:root,addEventListener:(type,fn)=>(events[type]??=[]).push(fn),querySelector:()=>({content:'fixture-token'})};
const ctx={document,Headers,FormData,URLSearchParams,location:{search:p.search||'',href:'/original'},console:{error:(...args)=>logs.push(args)},confirm:()=>false,setTimeout:(fn,delay)=>timers.push({fn,delay,done:false}),close:()=>closed++,print:()=>printed++,open:(url,target)=>opened.push({url,target}),addEventListener:(type,fn)=>(events[type]??=[]).push(fn),fetch:(url,options)=>{calls.push({url,options});return new Promise((resolve,reject)=>pending.push({url,resolve,reject}));}};ctx.window=ctx;vm.createContext(ctx);vm.runInContext(p.api,ctx);for(const script of p.scripts)vm.runInContext(script,ctx);
for(const fn of events.DOMContentLoaded||[])fn();
const settle=async()=>{for(let i=0;i<4;i++)await new Promise(r=>setImmediate(r));};
const excel='/doc_print_templates/material_label.json';
const previewUrl=(tid,extra='')=>'/label/excel_preview?ids=7%2C8'+(tid?'&template_id='+tid:'')+extra;
function excelLabels(name,width=90,height=50){return {status:'success',template_name:name,labels:[{width,height,scale:1,content_width:200,content_height:100,cells:[{text:name,css:'font-weight:bold',left:0,top:0,width:120,height:40},{text:'<img src=x onerror=fixture()>fixture material',css:'',left:0,top:40,width:120,height:40},{text:'',css:'',left:120,top:0,width:80,height:80,image:'data:image/png;base64,fixture-qr'}],images:[]},{width,height,scale:1,content_width:200,content_height:100,cells:[{text:'fixture second',css:'',left:0,top:0,width:120,height:40}],images:[]}]};}
function response(body,kind='success'){const status=kind==='http_success'?500:kind==='http'?400:kind==='html'?502:200;return {ok:status===200,status,json:()=>['html','html200'].includes(kind)?Promise.reject(Error('fixture invalid JSON')):Promise.resolve(kind==='null'?null:kind==='business'?{status:'error',msg:'fixture refusal'}:body)};}
async function finish(url,body,kind='success'){const request=pending.find(r=>r.url===url&&!r.done);assert(request,'pending '+url+' in '+JSON.stringify(pending.filter(r=>!r.done).map(r=>r.url)));request.done=true;if(kind==='network')request.reject(Error('fixture offline'));else request.resolve(response(body,kind));await settle();}
const select=id=>{ids.templateSelect.value=id;ids.templateSelect.fire('change');};
function fire(type){for(const fn of events[type]||[])fn();}function tick(delay){const timer=timers.find(t=>!t.done&&(delay===undefined||t.delay===delay));assert(timer,'pending timer '+delay);timer.done=true;timer.fn();}function drainUntilPrint(){for(let i=0;i<8&&printed===0;i++)tick();assert.equal(printed,1);}
const all=(node,tag)=>node.children.flatMap(child=>[...(child.tagName===tag?[child]:[]),...all(child,tag)]);
function rendered(name,width=90){const cards=ids.labelsContainer.children;assert.equal(cards.length,2);assert.equal(cards[0].style.width,width+'mm','visible label must match current Excel template');assert(cards[0].textContent.includes(name));assert(cards[0].textContent.includes('<img src=x onerror=fixture()>fixture material'));assert.equal(root.style['--label-width'],width+'mm');assert(ids.sizeInfo.textContent.includes(String(width)));}
function feedback(id){assert(ids[id]&&ids[id].textContent.trim(),'visible feedback '+id);assert(!ids[id].textContent.includes('Cannot read'));}
(async()=>{
 await settle();assert.equal(printed,0);assert.equal(opened.length,0);
 assert(!calls.some(c=>c.url.startsWith('/label_template/')),'retired label designer API must never be called');
 if(p.action==='token'){
  assert(!calls.some(c=>c.url===excel),'anonymous signed print page must skip login-only template list API');
  const anonPreview=previewUrl('','&ptoken=fixture-not-a-real-token');
  await finish(anonPreview,excelLabels('系统默认物料标签模板',90,50));
  rendered('系统默认物料标签模板',90);
  assert.equal(ids.labelsContainer.getAttribute('data-wms-print-state'),'ready');
  fire('load');tick(400);assert.equal(printed,1);tick(800);assert.equal(printed,2);tick(800);tick(800);assert.equal(closed,1);
  ctx.downloadExcelLabels();assert.equal(opened.length,0,'anonymous Excel download must require login');
  return;
 }
 if(p.action==='auto'){
  await finish(excel,{status:'success',templates:[{id:11,name:'Excel-A',is_default:true,has_file:true},{id:22,name:'Excel-B',has_file:true}]});
  if(p.scenario==='loading'){fire('load');for(let i=0;i<3;i++)tick();assert.equal(printed,0,'loading state must not print');await finish(previewUrl(11),excelLabels('Excel-A',60,40));drainUntilPrint();}
  else if(p.scenario==='timeout'){fire('load');for(let i=0;i<55;i++){const timer=timers.find(t=>!t.done);if(!timer)break;tick();}assert.equal(printed,0,'loading timeout must not print');assert(document.getElementById('wmsAutoprintStatus').textContent.includes('超时'),'timeout is visible');}
  else if(p.scenario==='error'){await finish(previewUrl(11),{status:'error',msg:'bad'},'business');fire('load');for(let i=0;i<55;i++){const timer=timers.find(t=>!t.done);if(!timer)break;tick();}assert.equal(printed,0,'errors must never auto-print');}
  else if(p.scenario==='switch_delay'){await finish(previewUrl(11),excelLabels('Excel-A',60,40));fire('load');select('excel:22');tick(400);assert.equal(printed,0,'400ms delayed print must recheck current template');await finish(previewUrl(22),excelLabels('Excel-B',100,50));drainUntilPrint();rendered('Excel-B',100);}
  else if(p.scenario==='legacy'){await finish(previewUrl(11),excelLabels('Excel-A',90,50));ids.labelsContainer.removeAttribute('data-wms-print-state');fire('load');tick(400);assert.equal(printed,1);tick(800);assert.equal(printed,2);tick(800);assert.equal(closed,0);tick(800);assert.equal(closed,1);}
  assert.equal(opened.length,0);return;
 }
 if(p.action==='excel_failure'){await finish(excel,{status:'success',templates:[{id:19,name:'bad'}]},p.scenario);assert(!ids.excelTemplateSelect.children.some(c=>c.value==='19'),'HTTP failure must not populate Excel templates');assert.equal(ids.labelsContainer.getAttribute('data-wms-print-state'),'error');feedback('excelTemplateStatus');feedback('templateStatus');return;}
 if(p.action==='empty'){await finish(excel,{status:'success',templates:[]});assert.equal(ids.templateSelect.value,'');await finish(previewUrl(''),excelLabels('系统默认物料标签模板',90,50));rendered('系统默认物料标签模板',90);return;}
 if(p.action==='preference'){
  const templates=p.scenario==='default'?[{id:11,name:'first',has_file:true},{id:22,name:'default',is_default:true,has_file:true}]:[{id:11,name:'first',has_file:true},{id:22,name:'second',has_file:true}];
  await finish(excel,{status:'success',templates});
  const chosen=p.scenario==='default'?22:11;
  assert.equal(ids.templateSelect.value,'excel:'+chosen);
  await finish(previewUrl(chosen),excelLabels('T'+chosen,chosen===22?60:90,40));
  rendered('T'+chosen,chosen===22?60:90);
  return;
 }
 await finish(excel,{status:'success',templates:[{id:11,name:'Excel-A',is_default:true,has_file:true,edit_url:'/global_print_template/11/edit'},{id:22,name:'Excel-B',has_file:true,edit_url:'/global_print_template/22/edit'}]});
 if(p.action==='download'){
  await finish(previewUrl(11),excelLabels('Excel-A',90,50));
  ids.excelTemplateSelect.value='22';
  ctx.downloadExcelLabels();
  assert.equal(opened.length,1);
  const url=new URL(opened[0].url,'http://fixture');
  assert.equal(url.pathname,'/label/batch_print_excel');
  assert.equal(url.searchParams.get('ids'),'7,8','material IDs are authoritative even if query contains inbound-item IDs');
  assert(opened[0].url.includes('ids=7%2C8'));
  assert.equal(url.searchParams.get('template_id'),'22');
  assert.equal(opened[0].target,'_blank');
  return;
 }
 if(p.action==='manual'){
  const button=nodes.find(n=>n.attrs.onclick&&n.attrs.onclick.includes('printLabels('));
  assert(button,'manual print uses guarded production entry');
  vm.runInContext(button.attrs.onclick,ctx);assert.equal(printed,0);
  await finish(previewUrl(11),excelLabels('Excel-A',90,50));
  vm.runInContext(button.attrs.onclick,ctx);assert.equal(printed,1);
  return;
 }
 if(p.action==='detail_failure'){
  await finish(previewUrl(11),excelLabels('Excel-A',90,50),p.scenario);
  assert(!ids.labelsContainer.textContent.includes('Excel-A'),'HTTP failure must not render a success-envelope template');
  assert.equal(ids.labelsContainer.getAttribute('data-wms-print-state'),'error');
  feedback('templateStatus');
  return;
 }
 // Race conditions: late responses from previous template must not replace current selection.
 select('excel:22');
 if(p.scenario==='new_error'){
  await finish(previewUrl(22),{status:'error',msg:'fixture refusal'},'business');
  feedback('templateStatus');
  const visible=ids.labelsContainer.textContent,status=ids.templateStatus.textContent;
  await finish(previewUrl(11),excelLabels('Excel-A',90,50));
  assert.equal(ids.labelsContainer.textContent,visible);
  assert.equal(ids.templateStatus.textContent,status);
 }else{
  await finish(previewUrl(22),excelLabels('Excel-B',100,50));
  rendered('Excel-B',100);
  await finish(previewUrl(11),excelLabels('Excel-A',90,50),p.scenario==='old_error'?'network':'success');
  rendered('Excel-B',100);
 }
 assert.equal(printed,0);assert.equal(opened.length,0);
 for(const call of calls){assert.equal(call.options.method,'GET');assert.equal(call.options.headers['X-Requested-With'],'XMLHttpRequest');assert.equal(call.options.credentials,'same-origin');}
})().catch(error=>{process.stderr.write(error.stack);process.exitCode=1;});
'''


def run(action, scenario='success', search='', script_override=None, page_override=None, auto_override=None):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    materials = [
        dict(id=7, name='<img src=x onerror=fixture()>fixture material', code='C/&', barcode='BAR/& ', spec='<b>spec</b>', unit_name='件', stock=3),
        dict(id=8, name='fixture second', code='C8', unit_name='件'),
    ]
    context = dict(
        materials=materials,
        materials_data=materials,
        show_qr_base_controls=True,
        qr_public_base='',
        request=NS(args=(
            {'autoprint': '1', 'copies': 2, 'ptoken': 'fixture-not-a-real-token'} if action == 'token'
            else {'autoprint': '1', 'copies': 2 if scenario == 'legacy' else 1} if action == 'auto'
            else {}
        )),
        current_user=NS(is_authenticated=action != 'token'),
        config={},
        url_for=lambda *args, **kwargs: '/fixture',
    )
    html = (env.from_string(page_override) if page_override is not None else env.get_template('print_batch_labels.html')).render(**context)
    scripts = [text for attrs, text in re.findall(r'<script([^>]*)>(.*?)</script>', html, re.S) if 'src=' not in attrs and 'application/json' not in attrs]
    if script_override is not None:
        scripts = [script_override]
    if auto_override is not None:
        rendered_auto = env.from_string(auto_override).render(**context)
        scripts[-1] = re.search(r'<script>(.*?)</script>', rendered_auto, re.S).group(1)
    payload = dict(
        action=action, scenario=scenario, search=search,
        nodes=Nodes(html).nodes, labelConfig=read_config(html, "labelConfigData"), scripts=scripts,
        api=(ROOT / 'app/static/js/api.js').read_text(encoding='utf-8'),
    )
    node = shutil.which('node')
    assert node, 'Node required for real label rendering'
    result = subprocess.run([node, '--max-old-space-size=64', '-e', PROGRAM], input=json.dumps(payload), capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('scenario', ['default', 'first'])
def test_actual_render_preserves_excel_preference_and_dimensions(scenario):
    run('preference', scenario)


@pytest.mark.parametrize('scenario', ['old_success', 'old_error', 'new_error'])
def test_late_template_response_never_replaces_current_selection(scenario):
    run('race', scenario)


@pytest.mark.parametrize('scenario', ['http_success', 'null', 'html', 'business', 'network'])
def test_preview_failure_never_leaves_old_labels_or_false_success(scenario):
    run('detail_failure', scenario)


@pytest.mark.parametrize('scenario', ['http_success', 'null', 'network'])
def test_excel_template_failure_is_visible_and_does_not_accept_invalid_list(scenario):
    run('excel_failure', scenario)


@pytest.mark.parametrize('search', ['', '?ids=1001%2C1002'])
def test_explicit_excel_download_preserves_encoded_ids_and_template_id(search):
    run('download', search=search)


def test_empty_template_list_renders_builtin_90_by_50_excel_labels():
    run('empty')


@pytest.mark.parametrize('scenario', ['loading', 'error', 'timeout', 'switch_delay', 'legacy'])
def test_autoprint_waits_for_actual_ready_labels_and_preserves_unmarked_legacy_flow(scenario):
    run('auto', scenario)


def test_manual_print_waits_for_current_template_ready():
    run('manual')


def test_anonymous_signed_print_page_renders_default_excel_labels_with_ptoken():
    run('token')


def test_selected_warehouse_is_sent_to_preview_and_export(monkeypatch):
    js = PROGRAM.replace("await finish(previewUrl(11),excelLabels('Excel-A',90,50));",
                         """const preview = calls.find(c=>c.url.startsWith('/label/excel_preview?')).url;
  assert.equal(new URL(preview,'http://fixture').searchParams.get('warehouse_id'),'2');
  await finish(preview,excelLabels('Excel-A',90,50));""").replace(
        "assert.equal(url.pathname,'/label/batch_print_excel');",
        "assert.equal(url.pathname,'/label/batch_print_excel');assert.equal(url.searchParams.get('warehouse_id'),'2');")
    assert js.count("searchParams.get('warehouse_id')") >= 2
    monkeypatch.setitem(run.__globals__, 'PROGRAM', js)
    run('download', search='?warehouse_id=2', page_override=(
        '{% set label_scope = {"warehouse_id": 2} %}' +
        (ROOT / 'app/templates/print_batch_labels.html').read_text(encoding='utf8')))
