(() => {
  'use strict';
  const $ = (s) => document.querySelector(s),
    $$ = (s) => Array.from(document.querySelectorAll(s)),
    grid = $('#grid'),
    dlg = $('#dlg'),
    pop = $('#popover'),
    suggest = $('#suggest');
  const esc = (v) =>
    String(v ?? '').replace(
      /[&<>"']/g,
      (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
    );
  const icon = (k) => (k ? '<i class="bi bi-' + k + '"></i>' : '');
  function btn(a, t, i = '', cls = '', title = '', off = false) {
    return (
      '<button type="button"' + (a === 'settings' ? ' data-field-settings-adapter' : '') + ' data-a="' +
      esc(a) +
      '" class="' +
      cls +
      '" title="' +
      esc(title || t) +
      '" ' +
      (off ? 'disabled' : '') +
      '>' +
      icon(i) +
      esc(t) +
      '</button>'
    );
  }
  const options = (a, s) =>
    a
      .map((item) => {
        let [v, t] = Array.isArray(item) ? item : [item, item];
        return (
          '<option value="' +
          esc(v) +
          '" ' +
          (String(v) === String(s) ? 'selected' : '') +
          '>' +
          esc(t) +
          '</option>'
        );
      })
      .join('');
  const tag = (s, cls = '') => '<span class="tag ' + cls + '">' + esc(s) + '</span>',
    space = '<span class="space"></span>',
    sep = '<span class="sep"></span>';
  function toast(msg) {
    let t = $('#toast');
    t.textContent = msg;
    t.className = 'show';
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => (t.className = ''), 3200);
  }
  const copy = (o) => JSON.parse(JSON.stringify(o)),
    now = () => new Date().toLocaleTimeString('zh-CN', { hour12: false }),
    uid = () => crypto.randomUUID();
  const M = new Map(),
    modes = ['无需预留', '百分比', '固定量', '已含损耗', '待核对'];
  function material(code, name, spec, unit, cat) {
    M.set(code, { code, name, spec, unit, cat });
  }
  const init = JSON.parse($('#sheetData').textContent);
  const discrete = new Set(init.units);
  for (const args of init.materials) material(...args);
  const docNo = $('#number').textContent,
    key = 'bom-layout-' + $('#operator').textContent;
  const unused = (r) => !r.code && !r.qty && !r.note && !r.pos && !r.arg && r.mode === '待核对';
  const allM = [...M.values()],
    cabinets = [''];
  function blank(cab = cabinets[0]) {
    return { id: uid(), cab, code: '', qty: '', mode: '待核对', arg: '', note: '', pos: '', ack: false };
  }
  const G = WMS.DocumentGrid;
  let state,
    conflict = false,
    saveTimer,
    dirty = false,
    ui = {},
    cur = null,
    anchor = null,
    extent = null,
    chosen = new Set(),
    undo = [],
    redo = [],
    colFilters = {},
    sorts = [],
    search = '',
    hit = -1,
    precise = false,
    searchAll = false,
    quick = '',
    tab = 0,
    cab = '',
    lastPlace,
    full = false,
    edit = null,
    rowsVisible = [],
    columns = [],
    calc,
    baseCalc,
    hits = [],
    detailData = [],
    activeCol = '',
    colWidths = {},
    columnLabels = {},
    hidden = new Set(['pos', 'cat']),
    frozen = true,
    ready = false;
  const base = init.versions.at(-1);
  // 合同内连续编号。同一工单的版本可能是 V1、V3，数组下标只供选行。
  const currentVersion = base ? 'V' + base.number : '';
  state = {
    versions: init.versions,
    rows: copy(init.draft?.rows ?? base?.rows ?? [blank()]),
    scope: init.draft?.scope ?? base?.scope ?? '',
  };
  try {
    ui = JSON.parse(localStorage.getItem(key)) || {};
    colWidths = ui.widths || {};
    columnLabels = ui.labels || {};
    hidden = new Set(ui.hidden || ['pos', 'cat']);
    frozen = ui.frozen !== false;
  } catch {}
  function layout() {
    try {
      localStorage.setItem(key, JSON.stringify({ widths: colWidths, hidden: [...hidden], frozen, labels: columnLabels }));
    } catch {}
  }
  const latest = () => state.versions.at(-1) || { rows: [], scope: '' },
    row = (id) => state.rows.find((r) => r.id === id),
    fmt = (n) => (n == null ? '—' : String(Math.round(n * 100) / 100));
  let generation = 0,
    inFlight = null,
    publishing = false,
    submission = null;
  function payload(note, preview = false) {
    const rows = state.rows
      .filter((r) => (!note && !preview) || !unused(r))
      .map((r) => ({ ...r, unit: r.unit ?? M.get(r.code)?.unit ?? '' }));
    const focus = tab === 0 ? cur : ui.cur;
    const cursor = focus ? { id: focus.id, k: focus.k, cab: tab ? lastPlace?.cab || '' : cab } : null;
    return { revision_id: init.revision, token: init.token, rows, scope: state.scope, note, cursor };
  }
  function syncError(err) {
    if (err.status === 409) conflict = true;
    $('#sync').className = 'bad';
    $('#sync').textContent = conflict ? '有新版本，请导出后刷新' : '未保存 · ' + err.message;
  }
  async function save(silent = false) {
    clearTimeout(saveTimer);
    if (conflict || init.stale || publishing) {
      if (!silent) toast('请先核对版本状态');
      return false;
    }
    if (inFlight) {
      const ok = await inFlight;
      if (!ok || !dirty) return ok;
      return save(silent);
    }
    lastAttempt = Date.now();
    const stamp = generation;
    $('#sync').textContent = '正在保存…';
    dirty = true;
    inFlight = WMS.api
      .postRaw(init.root + '/draft' + (init.workId ? '?work_order=' + init.workId : ''), payload(''))
      .then((res) => {
        if (!res.token) throw Error('请重新登录并核对草稿');
        init.token = res.token;
        dirty = stamp !== generation;
        $('#sync').className = '';
        $('#sync').textContent = dirty ? '还有修改待保存' : '已保存草稿 ' + now();
        if (!silent && !dirty) toast('个人草稿已保存');
        return true;
      })
      .catch((error) => {
        syncError(error);
        return false;
      })
      .finally(() => {
        inFlight = null;
      });
    return inFlight;
  }
  let lastAttempt = Date.now();
  function queue() {
    dirty = true;
    generation++;
    submission = null;
    clearTimeout(saveTimer);
    if (!init.stale && !conflict) {
      $('#sync').textContent = '草稿待保存';
      saveTimer = setTimeout(() => save(true), Date.now() - lastAttempt >= 30000 ? 0 : 900);
    }
  }
  async function publish(note, impactToken) {
    if (publishing || conflict || init.stale) return;
    publishing = true;
    clearTimeout(saveTimer);
    dlg.inert = true;
    try {
      if (inFlight && !(await inFlight)) throw Error('草稿保存失败，核对后重试');
      const body = { ...payload(note), impact_token: impactToken },
        serial = JSON.stringify(body);
      if (submission?.serial !== serial) submission = { serial, key: uid() };
      const res = await WMS.api.postRaw(init.root + '/publish' + (init.workId ? '?work_order=' + init.workId : ''), body, {
        headers: { 'X-Idempotency-Key': submission.key },
      });
      if (!res.id) throw Error('未收到保存结果，刷新前请备份');
      dirty = false;
      publishing = false;
      location.reload();
    } catch (error) {
      publishing = false;
      dlg.inert = false;
      err(error.message);
      if (error.data?.impact) {
        const panel = $('#sheetImpact');
        WMS.renderProjectBomImpact(panel, error.data.impact);
        panel.dataset.token = '';
        $('#dlg [data-a=ok]').disabled = true;
        panel.scrollIntoView({ block: 'nearest' });
      }
      if (error.status === 409 && error.code !== 'IMPACT_CHANGED') syncError(error);
      else if (dirty) save(true);
    }
  }
  dlg.addEventListener('cancel', (event) => {
    if (dlg.inert) event.preventDefault();
  });
  (window.WmsSheet?.events(window) || window).addEventListener('online', () => {
    if (dirty && !conflict && !init.stale) save(true);
  });
  (window.WmsSheet?.events(window) || window).addEventListener('beforeunload', (e) => {
    if (edit || dirty || publishing || inFlight || (dlg.open && $('#dupChoice'))) {
      e.preventDefault();
      e.returnValue = '';
    }
  });
  function snapshot() {
    return { rows: copy(state.rows), scope: state.scope };
  }
  function historyStep(dir) {
    let a = dir === 'undo' ? undo : redo,
      b = a === undo ? redo : undo;
    if (!a.length) return;
    b.push(snapshot());
    Object.assign(state, a.pop());
    if (cab && !cap().includes(cab)) cab = '';
    chosen.clear();
    cur = null;
    queue();
    render();
  }
  function change(fn, refresh = true) {
    undo.push(snapshot());
    if (undo.length > 30) undo.shift();
    redo = [];
    fn();
    queue();
    if (refresh) render();
  }
  function valid(n) {
    return /^\d+(\.\d{1,2})?$/.test(String(n)) && Number(n) > 0 && Number(n) <= 999999999;
  }
  const cents = (n) => Math.round(Number(n) * 100);
  function compute(rows, scope, materials = null) {
    const archive = materials ? new Map(materials.map((x) => [x.code, x])) : null;
    const details = new Map(),
      totals = new Map(),
      groups = new Map(),
      counts = new Map(),
      errors = [];
    for (const r of rows) if (r.code) counts.set(r.code, (counts.get(r.code) || 0) + 1);
    for (const [idx, r] of rows.entries()) {
      const m = (archive || M).get(r.code),
        rep = counts.get(r.code) > 1;
      let error = !m
        ? '请选择有效物料'
        : r.unit && r.unit !== m.unit
          ? '库存单位已变化，请重新选料'
          : !valid(r.qty)
            ? '填正数，最多两位小数'
            : discrete.has(m.unit) && !Number.isInteger(+r.qty)
              ? '整件需输入整数'
              : (!modes.includes(r.mode) && r.mode !== '历史汇总') || r.mode === '待核对'
                ? '请确认损耗方式'
                : r.mode === '百分比' && (!valid(r.arg) || +r.arg >= 100)
                  ? '损耗率应大于 0 且小于 100%'
                  : r.mode === '固定量' && (!valid(r.arg) || (discrete.has(m.unit) && !Number.isInteger(+r.arg)))
                    ? '请核对固定量及单位'
                    : !scope && ['百分比', '固定量'].includes(r.mode)
                      ? '请选择损耗取整范围'
                      : rep && !r.ack
                        ? '请核对重复来源'
                        : scope === '分柜' && !r.cab
                          ? '请填写柜号'
                          : '';
      const d = {
        ...m,
        ...r,
        no: idx + 1,
        error,
        rep,
        add: null,
        plan: null,
        param: r.mode === '百分比' ? r.arg + '%' : r.mode === '固定量' ? r.arg : '—',
      };
      details.set(r.id, d);
      if (unused(r)) {
        d.error = '';
        d.unused = true;
        continue;
      }
      if (error) {
        errors.push(d);
        continue;
      }
      const gKey = JSON.stringify([
        m.code,
        scope !== '分柜' ? '全部' : r.cab,
        r.mode,
        r.mode === '百分比' ? +r.arg : 0,
      ]);
      if (!groups.has(gKey))
        groups.set(gKey, {
          members: [],
          raw: 0,
          m,
          mode: r.mode,
          arg: r.arg,
          cab: scope !== '分柜' ? '全工程' : r.cab,
        });
      let g = groups.get(gKey);
      g.members.push(d);
      g.raw += cents(r.qty);
    }
    for (const g of groups.values()) {
      const { m, mode, arg, raw, members } = g;
      const invalid = mode === '固定量' && members.some((d) => +d.arg !== +arg);
      if (invalid) {
        for (let d of members) {
          d.error = '同组固定预留不一致';
          errors.push(d);
        }
        continue;
      }
      const product = BigInt(raw) * BigInt(cents(arg || 0));
      let add =
        mode === '固定量'
          ? cents(arg)
          : mode === '百分比'
            ? Number(!discrete.has(m.unit) ? (product + 5000n) / 10000n : ((product + 999999n) / 1000000n) * 100n)
            : 0;
      g.add = add / 100;
      g.qty = raw / 100;
      g.plan = (raw + add) / 100;
      let line = totals.get(m.code) || {
        ...m,
        id: 'mat-' + totals.size,
        qty: 0,
        add: 0,
        plan: 0,
        count: 0,
        groups: [],
      };
      line.qty = (cents(line.qty) + raw) / 100;
      line.add = (cents(line.add) + add) / 100;
      line.plan = (cents(line.plan) + raw + add) / 100;
      line.count += members.length;
      line.groups.push(g);
      totals.set(m.code, line);
      for (const d of members) {
        d.group = g;
        if (members.length === 1 || !add) {
          d.add = add / 100;
          d.plan = (cents(d.qty) + add) / 100;
        }
      }
    }
    return { details, totals, groups, errors };
  }
  let documents = [],
    balances = new Map(),
    warehouse = '',
    due = init.today,
    measured = '',
    requestNo = 0;
  function flow(t) {
    const r = balances.get(t.code);
    if (!r) return t;
    return {
      ...t,
      stock: r.allocated,
      net: r.net,
      issued: r.issued,
      returned: r.returned,
      reserved: r.pending_issue,
      applied: r.unordered,
      transit: r.inbound,
      received: r.received,
      other: r.other_supply,
      short: r.requestable,
      can: r.available_to_issue,
      over: r.surplus,
    };
  }
  function supplyBar() {
    return (
      '<select id="warehouse" aria-label="领料仓">' +
      options([['', '请选择领料仓'], ...init.warehouses], warehouse) +
      '</select><input type="date" id="due" aria-label="需料日" value="' +
      esc(due) +
      '">' +
      btn('calculate', '核算缺料') +
      '<span class="small">' +
      (measured ? '核算于 ' + measured : '待核算') +
      '</span>'
    );
  }
  async function calculate() {
    if (!warehouse || !due || !init.revision) return toast('请先确认版本、选择领料仓和需料日');
    const n = ++requestNo;
    try {
      const result = await WMS.api.getRaw(init.root + '/shortage', {
        query: { warehouse_id: warehouse, expected_date: due, ...(init.workId ? {work_order: init.workId} : {}) },
      });
      if (n !== requestNo) return;
      if (result.revision_id !== init.revision) throw Error('生效版已变化，请刷新后重新核算');
      documents = result.documents;
      balances = new Map(result.rows.map((r) => [r.code, r]));
      measured = now();
      render();
    } catch (error) {
      if (n === requestNo) {
        balances.clear();
        measured = '';
        render();
        toast(error.message);
      }
    }
  }
  function showDocuments() {
    if (!measured) return toast('请选择仓库及日期核算');
    modal(
      '关联采购单据',
      documents.length
        ? documents
            .map(
              (d) =>
                '<p><a target="_blank" rel="noopener" href="' +
                esc(d.url) +
                '">' +
                esc(d.number) +
                '</a>　' +
                esc(d.status) +
                '</p>',
            )
            .join('')
        : '<p>暂无关联申请和订单。</p>',
    );
  }
  const orderKeys = new Map();
  function orderDialog() {
    const issue = tab === 4,
      field = issue ? 'can' : 'short',
      title = issue ? '工程领料' : '采购申请';
    const rows = rowsVisible.filter((x) => chosen.has(x.id) && x[field] > 0);
    if (!rows.length || !measured) return toast('请勾选有可办数量的物料');
    const wh = init.warehouses.find((x) => String(x[0]) === warehouse);
    const header =
      '<p>' +
      esc(wh[1]) +
      '　需料日 ' +
      esc(due) +
      '　生效版 ' +
      esc(currentVersion) +
      '　只生成草稿，不扣库存。已跳过 ' +
      (chosen.size - rows.length) +
      ' 行无额度物料。</p>';
    const list =
      '<div class="list"><table><thead><tr><th>物料编码</th><th>物料名称</th><th>规格</th><th>单位</th><th>可办</th><th>本次</th></tr></thead><tbody>' +
      rows
        .map(
          (d) =>
            '<tr>' +
            [d.code, d.name, d.spec, d.unit, d[field]].map((x) => '<td>' + esc(x) + '</td>').join('') +
            '<td><input data-order value="' +
            esc(d[field]) +
            '"></td></tr>',
        )
        .join('') +
      '</tbody></table></div>';
    modal(
      title + '草稿 · 核对本次数量',
      header +
        (issue && init.location ? '<label>发料库位<input id="location" required maxlength="50"></label>' : '') +
        list,
      '确认生成草稿',
      () => {
        const items = $$('[data-order]').map((el, i) => {
          const d = rows[i],
            v = el.value.trim();
          if (!valid(v) || +v > d[field] || (discrete.has(d.unit) && !Number.isInteger(+v)))
            throw Error('请核对 ' + d.code + ' 本次数量');
          return { material_id: balances.get(d.code).material_id, quantity: +v };
        });
        const location = $('#location')?.value.trim() || '';
        if (issue && init.location && !location) throw Error('请填写发料库位');
        const body = { revision_id: init.revision, warehouse_id: +warehouse, expected_date: due, items, location, work_order_id: init.workId || null };
        if (!issue) {
          const warnings = [];
          body.reviewed_orders = {};
          items.forEach((item, i) => {
            const r = balances.get(rows[i].code);
            if (r.review_key) {
              body.reviewed_orders[item.material_id] = r.review_key;
              warnings.push(r.code + ' ' + r.warning + '，可能重复 ' + Math.min(item.quantity, r.overlap));
            }
          });
          if (warnings.length && !window.confirm(warnings.join('\n') +
              '\n取消后可催料、调整原单或换供应商。确认仍要追加采购申请？')) return;
        }
        const path = init.root + (issue ? '/requisition' : '/purchase-request'),
          intent = path + JSON.stringify(body);
        if (!orderKeys.has(intent)) orderKeys.set(intent, uid());
        dlg.inert = true;
        WMS.api
          .postRaw(path, body, { headers: { 'X-Idempotency-Key': orderKeys.get(intent) } })
          .then((result) => {
            if (!result.id) throw Error(result.msg || '未收到单据回执');
            orderKeys.delete(intent);
            chosen.clear();
            balances.clear();
            measured = '';
            render();
            modal(
              title + '草稿已生成',
              '<p><a target="_blank" rel="noopener" href="' +
                esc(result.url) +
                '">' +
                esc(result.order_no) +
                ' · 查看草稿</a></p>',
            );
            calculate();
          })
          .catch((error) => err(error.message))
          .finally(() => {
            dlg.inert = false;
          });
        return false;
      },
      850,
    );
  }
  function compare(after, before) {
    let original = before.rows.filter((r) => !unused(r)),
      b = new Map(original.map((r) => [r.id, r])),
      res = [];
    for (const x of after.rows.filter((r) => !unused(r))) {
      let old = b.get(x.id);
      b.delete(x.id);
      let changes = old
        ? ['code', 'unit', 'cab', 'pos', 'qty', 'mode', 'arg', 'note']
            .filter((k) => String(old[k]) !== String(x[k]))
            .map((k) => labels[k] + ' ' + (old[k] || '空') + ' → ' + (x[k] || '空'))
            .join('，')
        : '新增 ' + x.qty;
      if (changes) res.push([x.code, M.get(x.code)?.name || '', x.cab, changes]);
    }
    for (const x of b.values()) res.push([x.code, M.get(x.code)?.name || '', x.cab, '移除 ' + x.qty]);
    if (before.scope !== after.scope)
      res.unshift(['全部', '', '', '预留范围由' + before.scope + '改为' + after.scope]);
    if (
      !b.size &&
      after.rows.filter((r) => !unused(r)).length === before.rows.filter((r) => !unused(r)).length &&
      after.rows.filter((r) => !unused(r)).some((r, i) => original[i]?.id !== r.id)
    )
      res.push(['顺序', '', '', '来源行顺序变更']);
    return res;
  }

  const tabs = ['用料明细', '物料汇总', '缺料分析', '采购进度', '领料情况', '损耗分析', '版本记录'];
  const labels = {
    check: '选择',
    no: '行号',
    cab: '柜号',
    pos: '位置',
    code: '物料编码',
    name: '物料名称',
    spec: '规格型号',
    cat: '分类',
    unit: '单位',
    qty: '原始用量',
    mode: '损耗方式',
    arg: '率 / 固定量',
    param: '率 / 固定量',
    add: '另加损耗',
    plan: '计划用量',
    note: '备注',
    count: '来源行数',
    net: '净领',
    issued: '已领',
    returned: '已退',
    reserved: '草稿占用',
    can: '可领额度',
    short: '可请购',
    applied: '申请未转',
    transit: '有效在途',
    stock: '试算分配',
    other: '其他采购承诺',
    received: '已到货',
    over: '超额',
    actual: '实耗',
    diff: '节超',
    error: '待处理',
  };
  const widths = {
    check: 38,
    no: 57,
    cab: 108,
    code: 101,
    name: 143,
    spec: 171,
    unit: 64,
    qty: 95,
    mode: 100,
    arg: 104,
    add: 94,
    plan: 95,
    note: 128,
    cat: 105,
    pos: 110,
  };
  const numeric =
    'qty add plan count net issued returned reserved can short applied transit stock ordered received over arg'.split(
      ' ',
    );
  const mainKeys = 'check no cab code name spec unit qty mode arg add plan note pos cat'.split(' ');
  // 个人别名仅作用于主表界面，不改动导出、打印和业务校验使用的标准名称。
  columnLabels = Object.fromEntries(
    mainKeys.filter((k) => !['check', 'no'].includes(k) && typeof columnLabels[k] === 'string' && columnLabels[k].trim())
      .map((k) => [k, columnLabels[k].trim().slice(0, 30)]),
  );
  const columnLabel = (k) => (!tab && columnLabels[k]) || labels[k];
  const editables = 'code qty cab pos mode arg note'.split(' ');
  const keys = [
    mainKeys,
    'check no code name spec unit count qty add plan',
    'check no code name spec unit plan net stock applied transit short',
    'no code name spec unit applied other received transit short',
    'check no code name spec unit plan issued returned net reserved can over',
    'no code name spec unit qty add plan net actual diff',
  ].map((v) => (Array.isArray(v) ? v : v.split(' ')));
  const qfilters = [
    ['', '全部状态'],
    ['err', '待处理'],
    ['repeat', '相同编码'],
    ['loss', '另加损耗'],
    ['diff', '本次修改'],
    ['short', '有缺料'],
    ['remaining', '未领完'],
  ];
  const cap = () => [...new Set(state.rows.map((r) => r.cab).filter(Boolean))];
  function matched(x) {
    let s = search.trim().toLowerCase(),
      fields = [x.no, x.cab, x.code, x.name, x.spec, x.pos, x.cat, x.note, x.unit].map((f) =>
        String(f ?? '').toLowerCase(),
      );
    if (s.startsWith('#')) return Number(s.slice(1)) === x.no;
    return precise ? fields.includes(s) : s.split(/\s+/).every((w) => fields.some((f) => f.includes(w)));
  }
  function fits(r) {
    for (let [k, f] of Object.entries(colFilters)) {
      let a = String(r[k] ?? '').toLowerCase(),
        b = f.text.toLowerCase(),
        c = +f.end;
      if (
        !{
          inc: a.includes(b),
          exc: !a.includes(b),
          eq: a === b,
          ne: a !== b,
          start: a.startsWith(b),
          end: a.endsWith(b),
          blank: a === '',
          filled: a !== '',
          gt: a !== '' && +a > +b,
          lt: a !== '' && +a < +b,
          ge: a !== '' && +a >= +b,
          le: a !== '' && +a <= +b,
          range: a !== '' && +a >= +b && +a <= c,
          one: b
            .split(/[，,]/)
            .map((x) => x.trim())
            .includes(a),
        }[f.op]
      )
        return false;
    }
    return true;
  }
  const collator = new Intl.Collator('zh-CN', { numeric: true });
  function model() {
    calc = compute(state.rows, state.scope);
    baseCalc = compute(latest().rows, latest().scope, latest().materials);
    const prev = new Map(latest().rows.map((x) => [x.id, x]));
    for (const d of calc.details.values()) {
      let a = prev.get(d.id);
      d.changes = a ? editables.filter((k) => a[k] !== d[k]) : d.unused ? [] : ['code'];
      d.short = 0;
      d.can = 0;
    }
    detailData =
      tab === 0
        ? [...calc.details.values()]
        : [...(tab === 1 ? calc : baseCalc).totals.values()].map((x, i) => ({
            ...flow(x),
            no: i + 1,
            actual: '待核对',
            diff: '待核对',
          }));
    let visible = detailData.filter((d) => {
      if (tab === 0 && cab && cab !== d.cab) return false;
      let a = tab === 0 ? baseCalc.totals.get(d.code) : d,
        exec = tab === 0 && a ? flow(a) : a;
      return (
        fits(d) &&
        (!quick ||
          {
            err: d.error,
            repeat: d.rep,
            loss: d.group?.add > 0 || d.add > 0,
            diff: d.changes?.length,
            short: exec?.short > 0,
            remaining: exec?.can > 0,
          }[quick])
      );
    });
    if (sorts.length)
      visible.sort((a, b) => {
        for (const { k, dir } of sorts) {
          let diff = numeric.includes(k) ? Number(a[k]) - Number(b[k]) : collator.compare(a[k] ?? '', b[k] ?? '');
          if (diff) return dir * diff;
        }
        return a.no - b.no;
      });
    hits = search.trim() ? (searchAll ? detailData : visible).filter(matched) : [];
    if (hit >= hits.length) hit = hits.length - 1;
    if (hit >= 0 && searchAll && hits[hit] && !visible.includes(hits[hit])) visible = [hits[hit], ...visible];
    rowsVisible = visible;
    const ids = new Set(visible.map((r) => r.id));
    chosen = new Set([...chosen].filter((id) => ids.has(id)));
    if (cur && !ids.has(cur.id)) cur = null;
    if (!cur && visible.length) cur = { id: visible[0].id, k: 'code' };
    columns = (keys[tab] || []).filter((k) => tab !== 0 || !hidden.has(k));
  }
  function resetView(clear = true) {
    cab = '';
    quick = '';
    colFilters = {};
    sorts = [];
    hit = -1;
    search = '';
    precise = false;
    searchAll = false;
    chosen.clear();
    anchor = extent = null;
    if (clear) cur = null;
  }
  function switchTab(n) {
    if (!tab) {
      ui.cur = cur;
      lastPlace = { cab, cur };
    }
    tab = n;
    resetView();
    if (n === 0 && lastPlace) {
      cab = lastPlace.cab;
      cur = lastPlace.cur;
    }
    render();
    grid.scrollTop = grid.scrollLeft = 0;
    if (!n && cur) focusCell(cur.id, cur.k);
  }
  function titlebar() {
    $('#version').innerHTML = tag(
      init.stale ? '旧草稿 · 待核对' : currentVersion ? currentVersion + ' · 工作草稿' : '首次建表 · 草稿',
      'gold',
    );
    $('#cabCount').textContent = cap().length + ' 个柜组';
    $('#tabs').innerHTML =
      tabs.map((v, i) => btn('tab:' + i, v, '', i === tab ? 'active' : '')).join('') +
      space +
      (tab < 2
        ? '<span class="small">损耗取整</span>' +
          btn(
            'scope',
            state.scope === '工程' ? '工程统一' : state.scope ? '按柜独立' : '选择范围',
            'sliders',
            'flat',
            '切换损耗计算范围',
          )
        : tag(
            tab === 6
              ? '版本记录'
              : currentVersion
                ? '生效版本 ' + currentVersion
                : '尚未确认首版',
            'green',
          ));
    $('#tools').innerHTML =
      (tab === 0
        ? btn('add', '新增行', 'plus-lg', 'primary') +
          btn('more', '编辑', 'chevron-down') +
          btn('paste', '粘贴', 'clipboard') +
          btn('import', '导入', 'upload')
        : tab === 1
          ? btn('cabreport', '分柜汇总', 'diagram-3') + btn('scope', '比较取整方式', 'sliders')
          : tab >= 2 && tab <= 4
            ? (tab === 3
                ? ''
                : btn(
                    'order',
                    tab === 2 ? '生成请购草稿' : '生成领料草稿',
                    'plus-circle',
                    'primary',
                    '',
                    !measured,
                  )) + btn('docs', '关联采购单据', 'journal-text')
            : tab === 5
              ? btn('actual', '实际损耗口径', 'info-circle')
              : btn('review', '比较本次修改', 'file-diff')) +
      space +
      (tab !== 6
        ? btn('clear', '重置视图', 'arrow-repeat', 'flat', '清除筛选和排序，恢复原序') +
          btn('export', '导出', 'download') +
          btn('print', '打印预览', 'printer')
        : '') +
      (tab === 0 ? btn('settings', '栏目设置', 'layout-three-columns') : '') +
      btn('full', '', full ? 'fullscreen-exit' : 'arrows-fullscreen', 'flat', full ? '退出全屏编辑' : '全屏编辑');
    $('#views').hidden = tab === 6;
    if (tab === 6) return;
    $('#views').innerHTML =
      (tab === 0
        ? '<select id="cab" aria-label="筛选柜号">' + options([['', '全部柜号'], ...cap()], cab) + '</select>'
        : tab === 1
          ? '<strong>工程汇总 · 当前工作草稿</strong><span class="small">点击物料编码查看来源和预留计算</span>'
          : supplyBar() + '<span class="small">生效版，不含草稿更改</span>') +
      (tab === 0 || tab === 2 || tab === 4
        ? '<select id="quick" aria-label="快捷筛选">' +
          options(
            tab === 0
              ? measured
                ? qfilters
                : qfilters.slice(0, 5)
              : [qfilters[0], tab === 2 ? qfilters[5] : qfilters[6]],
            quick,
          ) +
          '</select>'
        : '') +
      (tab === 0
        ? btn('filter', '筛选', 'funnel', 'flat', '选择字段及筛选条件') +
          btn('sort', '排序', 'sort-down', 'flat', '按多列排序')
        : '') +
      space +
      '<div class="findbox">' +
      icon('search') +
      '<input id="find" placeholder="查找物料 / #行号" aria-label="表内查找" value="' +
      esc(search) +
      '"><span id="count"></span></div>' +
      btn('prev', '', 'chevron-up', 'flat', '查找上一个') +
      btn('next', '', 'chevron-down', 'flat', '查找下一个') +
      btn('findOpts', '', 'sliders', 'flat', '查找范围和精确匹配');
    const bar = $('#filters');
    bar.innerHTML =
      Object.entries(colFilters)
        .map(([k, f]) =>
          btn(
            'cancelFilter:' + k,
            columnLabel(k) + ' ' + opText[f.op] + ' ' + f.text + (f.end ? '~' + f.end : '') + ' ×',
            '',
            'active',
          ),
        )
        .join('') +
      sorts.map((x) => btn('unsort:' + x.k, columnLabel(x.k) + (x.dir > 0 ? ' ↑' : ' ↓') + ' ×')).join('') +
      (searchAll && hit >= 0 ? tag('全单查找 · 可能临时显示隐藏行', 'gold') : '') +
      ((tab === 0 && quick === 'short') || (tab === 0 && quick === 'remaining')
        ? tag(currentVersion
            ? '按生效 ' + currentVersion + ' 物料汇总匹配 · ' + (measured || '请先在缺料分析核算')
            : '尚未确认首版')
        : '');
    bar.hidden = !bar.innerHTML;
  }
  function table(head, lines) {
    return (
      '<div class="list"><table><thead><tr>' +
      head.map((t) => '<th>' + esc(t) + '</th>').join('') +
      '</tr></thead><tbody>' +
      lines.map((l) => '<tr>' + l.map((v) => '<td>' + esc(v) + '</td>').join('') + '</tr>').join('') +
      '</tbody></table></div>'
    );
  }
  function labelCell(d, k) {
    if (k === 'check')
      return (
        '<input type="checkbox" aria-label="选择第' +
        d.no +
        '行" data-check="' +
        d.id +
        '" ' +
        (chosen.has(d.id) ? 'checked' : '') +
        '>'
      );
    if (k === 'no') return d.no;
    if (k === 'code')
      return d.code
        ? '<span class="' + (tab ? 'link' : '') + '">' + esc(d.code) + '</span>'
        : '<span class="muted">输入编码</span>';
    if (d.unused && ['mode', 'plan', 'arg', 'add'].includes(k)) return '';
    if (k === 'mode')
      return tag(d.mode, { 百分比: '', 已含损耗: 'green', 固定量: 'gold', 待核对: 'red' }[d.mode] || 'plain');
    if (k === 'arg') return esc(d.param);
    if (k === 'short' && d.short > 0) return tag(d.short, 'gold');
    if (['add', 'plan'].includes(k) && d[k] == null && d.group && !d.error)
      return '<span class="link" data-group>组计 ' + fmt(d.group[k]) + '</span>';
    return esc(d[k] ?? '—');
  }
  function paint(patchCodes = null) {
    if (tab === 6) {
      versions();
      return;
    }
    let widthsNow = columns.map((k) => colWidths[k] || widths[k] || 106),
      total = widthsNow.reduce((a, b) => a + b, 0),
      extra = Math.max(0, grid.clientWidth - total);
    for (let k of ['name', 'spec']) widthsNow[columns.indexOf(k)] += extra * (k === 'name' ? 0.4 : 0.6);
    // 冻结区后至少留得下一整列。窄屏只临时取消固定，保留个人偏好。
    const freezeEnd = columns.indexOf('code') + 1;
    const freezeWidth = widthsNow.slice(0, freezeEnd).reduce((a, b) => a + b, 0);
    const pin = frozen && freezeWidth + Math.max(0, ...widthsNow.slice(freezeEnd)) <= grid.clientWidth;
    let offset = 0;
    const positions = columns.map((k, i) => {
      let fix = pin && i < freezeEnd;
      let pos = fix ? 'left:' + offset + 'px' : '';
      offset += widthsNow[i];
      return { fix, pos };
    });
    grid.style.setProperty('--freeze', (pin ? freezeWidth : 0) + 'px');
    const header = columns
      .map((k, i) => {
        let s = sorts.findIndex((x) => x.k === k);
        return (
          '<th class="' +
          (positions[i].fix ? 'stick ' : '') +
          (colFilters[k] || s >= 0 ? 'filtered' : '') +
          '" style="' +
          positions[i].pos +
          '" data-k="' +
          k +
          '">' +
          (k === 'check'
            ? '<input type="checkbox" id="selAll" aria-label="选择可见行">'
            : '<div class="flex">' +
              btn(
                'sortKey:' + k,
                columnLabel(k) + (s >= 0 ? (sorts[s].dir === 1 ? '↑' : '↓') + (sorts.length > 1 ? s + 1 : '') : ''),
                '',
                'sorter',
                '单击排序 · Shift 多列 · Ctrl 选列',
              ) +
              (k === 'no'
                ? ''
                : btn(
                    'filter:' + k,
                    '',
                    colFilters[k] ? 'funnel-fill' : 'chevron-down',
                    'flat',
                    '筛选' + columnLabel(k),
                  )) +
              '</div><span class="sizer"></span>') +
          '</th>'
        );
      })
      .join('');
    // 本页通过 settings() 自行接入栏目设置，不让通用表格控制器再次接管。
    const template =
      '<table id="data" data-disable-field-settings="true" style="width:' +
      Math.max(total, grid.clientWidth) +
      'px"><colgroup>' +
      widthsNow.map((w) => '<col style="width:' + w + 'px">').join('') +
      '</colgroup><thead><tr>' +
      header +
      '</tr></thead><tbody>';
    const paintRow = (d) =>
      '<tr data-id="' +
      d.id +
      '" class="' +
      (chosen.has(d.id) ? 'checked ' : '') +
      (hits[hit]?.id === d.id ? 'hit' : '') +
      '">' +
      columns
        .map((k, i) => {
          let cl = [
            positions[i].fix ? 'stick' : '',
            numeric.includes(k) ? 'num' : '',
            k === 'no' || k === 'check' ? 'no center' : '',
            k === 'plan' ? 'plan' : '',
            tab === 0 && editables.includes(k) ? 'edit' : '',
            d.changes?.includes(k) ? 'changed' : '',
            d.error && k === 'code' ? 'invalid' : '',
          ].join(' ');
          return (
            '<td data-k="' +
            k +
            '" class="' +
            cl +
            '" style="' +
            positions[i].pos +
            '" title="' +
            esc((d.error ? d.error + ' · ' : '') + (d[k] ?? '')) +
            '">' +
            labelCell(d, k) +
            '</td>'
          );
        })
        .join('') +
      '</tr>';
    if (patchCodes && grid.querySelector('#data') && rowsVisible.length) {
      const trs = grid.querySelector('#data tbody').rows;
      rowsVisible.forEach((d, i) => {
        if (patchCodes.has(d.code)) trs[i].outerHTML = paintRow(d);
      });
      status();
      highlight();
      return;
    }
    grid.innerHTML =
      template +
      rowsVisible.map(paintRow).join('') +
      '</tbody></table>' +
      (!rowsVisible.length ? '<div class="empty">没有符合条件的明细　' + btn('clear', '显示全部') + '</div>' : '');
    status();
    highlight();
  }
  function status() {
    const all = $('#selAll');
    if (all) {
      all.checked = chosen.size > 0 && chosen.size === rowsVisible.length;
      all.indeterminate = chosen.size > 0 && !all.checked;
    }
    if ($('#count')) $('#count').textContent = search ? hit + 1 + ' / ' + hits.length : '';
    $('#status').innerHTML =
      (tab
        ? '全部 <b>' + detailData.length + '</b> 行'
        : '已录 <b>' + detailData.filter((d) => d.code).length + '</b> 行') +
      sep +
      '显示 <b>' +
      rowsVisible.length +
      '</b> 行' +
      sep +
      '已选 <b>' +
      chosen.size +
      '</b> 行' +
      (tab === 0
        ? sep +
          btn('errors', '待处理 ' + calc.errors.length, '', calc.errors.length ? 'danger' : 'flat') +
          sep +
          '<span id="loc"></span>'
        : '') +
      space +
      (tab === 0
        ? '<span>点格编辑 · 回车续录 · 右键操作 · Ctrl+F 查找</span>'
        : tab === 1
          ? '待处理行未计入汇总 · 不跨单位相加'
          : '仅按生效版本核算 · 横线表示未核算');
  }
  function refreshEdit(oldCode, newCode, field) {
    if (sorts.length || quick || Object.keys(colFilters).length || search || field === 'cab') {
      render();
      return;
    }
    model();
    paint(new Set([oldCode, newCode]));
  }
  function render() {
    if (edit) cancelEdit();
    pop.hidden = true;
    anchor = extent = null;
    model();
    titlebar();
    paint();
    if (tab === 6) $('#filters').hidden = true;
  }
  function locate(n) {
    let f = $('#find');
    if (!search.trim()) {
      f?.focus();
      return;
    }
    if (!hits.length) {
      toast('当前范围没有匹配项');
      return;
    }
    hit = (hit + n + hits.length) % hits.length;
    if (searchAll) {
      model();
      titlebar();
      paint();
    } else {
      $$('#grid .hit').forEach((t) => t.classList.remove('hit'));
      grid.querySelector('tr[data-id="' + hits[hit].id + '"]')?.classList.add('hit');
    }
    focusCell(hits[hit].id, 'code', false);
    status();
    highlight();
  }
  function cell(id, k) {
    return grid.querySelector('tr[data-id="' + id + '"] td[data-k="' + k + '"]');
  }
  function focusCell(id, k, focus = true) {
    if (!id) return;
    let e = cell(id, k);
    if (!e) return;
    cur = { id, k };
    anchor = extent = null;
    highlight();
    e.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    if (focus) grid.focus({ preventScroll: true });
  }
  function region() {
    if (!anchor || !extent) return null;
    let i = rowsVisible.findIndex((x) => x.id === anchor.id),
      j = rowsVisible.findIndex((x) => x.id === extent.id),
      a = columns.indexOf(anchor.k),
      b = columns.indexOf(extent.k);
    if (Math.min(i, j, a, b) < 0) return null;
    return {
      lines: rowsVisible.slice(Math.min(i, j), Math.max(i, j) + 1),
      cols: columns.slice(Math.min(a, b), Math.max(a, b) + 1),
    };
  }
  function highlight() {
    $$('#grid .range,#grid .cur').forEach((t) => t.classList.remove('range', 'cur'));
    if (cur) cell(cur.id, cur.k)?.classList.add('cur');
    let r = region();
    if (r) {
      let ids = new Set(r.lines.map((d) => d.id));
      let idsCol = r.cols.map((k) => columns.indexOf(k));
      for (let tr of grid.querySelectorAll('tr[data-id]'))
        if (ids.has(tr.dataset.id)) for (let i of idsCol) tr.cells[i].classList.add('range');
    }
    if ($('#loc'))
      $('#loc').textContent = cur
        ? '原序 ' +
          (calc.details.get(cur.id)?.no || '—') +
          ' · ' +
          (calc.details.get(cur.id)?.error || columnLabel(cur.k))
        : '';
  }
  function selectRows(ids) {
    chosen = new Set(ids);
    $$('[data-check]').forEach((e) => {
      e.checked = chosen.has(e.dataset.check);
      e.closest('tr').classList.toggle('checked', e.checked);
    });
    status();
    highlight();
  }
  function targets(allow = true) {
    let rect = region();
    return chosen.size
      ? rowsVisible.filter((x) => chosen.has(x.id))
      : rect
        ? rect.lines
        : allow && cur
          ? rowsVisible.filter((x) => x.id === cur.id)
          : [];
  }
  function activeOnly() {
    return tab === 0 && cur ? row(cur.id) : null;
  }

  function copyData() {
    let rect = region(),
      list = rect ? rect.lines : targets(),
      ks = rect ? rect.cols : chosen.size ? columns.filter((k) => !['no', 'check'].includes(k)) : [cur?.k];
    return G.toTsv(list.map((r) => ks.map((k) => r[k] ?? '')));
  }
  function applyBlock(matrix, clear = false, fill = '', cut = false) {
    if (tab !== 0 || !cur) throw Error('请先定位到用料明细格');
    let range = region(),
      lines = range?.lines || targets(),
      ks = range?.cols || [cur.k];
    let start = rowsVisible.findIndex((x) => x.id === lines[0]?.id),
      col = columns.indexOf(ks[0]);
    if (start < 0) throw Error('请先选择起始格');
    if (matrix && matrix.length > 2000) throw Error('最多 2000 行');
    let changes = [],
      errors = [];
    let h = matrix ? matrix.length : lines.length;
    if (matrix && start + h > rowsVisible.length) throw Error('目标空行不足，请先插入行或用工具栏“粘贴”追加明细');
    if (matrix && chosen.size > 1 && !range) throw Error('请取消多行勾选，再从单一目标格开始粘贴');
    for (let i = 0; i < h; i++) {
      let d = matrix ? rowsVisible[start + i] : lines[i],
        r = { ...row(d.id) },
        w = matrix ? matrix[i].length : ks.length;
      for (let j = 0; j < w; j++) {
        let k = matrix ? columns[col + j] : ks[j];
        try {
          if (!k) throw Error('超出目标列');
          let val = clear ? '' : matrix ? matrix[i][j] : fill === 'down' ? lines[0][k] : d[ks[0]];
          if (!editables.includes(k)) {
            if (matrix && String(val) !== String({ ...M.get(r.code), ...r }[k] ?? ''))
              throw Error('只读列不允许覆盖');
            continue;
          }
          if (clear && k === 'mode') continue;
          if (k === 'code' && r.code !== String(val) && val && !clear && !matrix) throw Error('请单独选择物料');
          if (k === 'arg' && ['—', '-'].includes(val)) val = '';
          updateField(r, k, val);
        } catch (e) {
          errors.push('第 ' + d.no + ' 行 ' + (labels[k] || '第 ' + (j + 1) + ' 列') + ' · ' + e.message);
        }
      }
      if (JSON.stringify(r) !== JSON.stringify(row(r.id))) changes.push(r);
    }
    if (errors.length) throw Error(errors.slice(0, 3).join('；'));
    if (!changes.length) return toast('选区没有可更新内容');
    let go = () => {
      change(() => changes.forEach((r) => Object.assign(row(r.id), r)));
      toast('已修改 ' + changes.length + ' 行，可撤销');
    };
    if (
      clear ||
      (matrix && matrix.some((a, i) => columns[col] === 'code' && a[0] !== rowsVisible[start + i].code))
    )
      modal(
        '确认修改 ' + changes.length + ' 行',
        '<p>更改或清除编码将重置对应物料的原数及损耗参数。可撤销。</p>',
        cut ? '确认剪切' : '应用',
        go,
      );
    else go();
  }
  function parseRows(text) {
    if (text.length > 3000000) throw Error('粘贴文本过大');
    if (text.split('\n').length <= 1000) return G.parseTsv(text);
    let lines = text.trimEnd().split(/\r?\n/);
    if (lines.length > 2000 || text.includes('"'))
      throw Error('大批含引号内容请用标准 Excel 模板导入，最多 2000 行');
    let m = [];
    for (let i = 0; i < lines.length; i += 800) m.push(...G.parseTsv(lines.slice(i, i + 800).join('\n')));
    return m;
  }
  function pasteDialog() {
    modal(
      '从 Excel / WPS 追加来源行',
      '<p>每行粘贴三列或五列，不带表头。数量默认标记为待核对。</p><div class="box">物料编码　物料名称　规格型号　库存单位　原始用量<br>或　物料编码　库存单位　原始用量</div><textarea rows="7" id="pasteText" placeholder="物料编码&#9;只&#9;30"></textarea><p class="small">追加至全单末尾，沿用当前行的柜号。单独粘贴数量请在表格目标格按 Ctrl+V。</p>',
      '预览追加',
      () => {
        let a = parseRows($('#pasteText').value);
        if (a.some((x) => ![3, 5].includes(x.length))) throw Error('需要三列或五列');
        importPreview(
          a.map((x) => ({
            code: x[0],
            name: x.length === 5 ? x[1] : '',
            spec: x.length === 5 ? x[2] : '',
            unit: x.at(-2),
            qty: x.at(-1),
          })),
          'append',
          1,
        );
        return false;
      },
    );
  }
  function importPreview(items, type, start = 2) {
    if (!items.length || items.length > 2000) throw Error('文件空白或超出 2000 行');
    let list =
        type === 'replace' ? [] : copy(type === 'append' ? state.rows.filter((x) => !unused(x)) : state.rows),
      errors = [],
      incoming = [],
      rounding = [],
      seen = new Set(),
      dup = 0,
      changed = 0,
      added = 0,
      oldMap = new Map(state.rows.map((x) => [x.id, x])),
      current = activeOnly();
    const counts = new Set(list.map((r) => r.code));
    items.forEach((o, i) => {
      try {
        let code = String(o.code ?? '').trim(),
          m = M.get(code);
        if (!m) throw Error('物料编码不存在 · ' + code);
        if (start === 1 && !o.unit) throw Error('请填写库存单位');
        if (o.unit && o.unit !== m.unit) throw Error('单位不符，应为 ' + m.unit);
        if ((o.name && o.name !== m.name) || (o.spec && o.spec !== m.spec)) throw Error('名称或规格与编码不一致');
        const sourceId = String(o.id || '');
        let old = oldMap.get(sourceId);
        if (type === 'update' && !old) throw Error('缺少有效的本单来源 ID，不能按编码覆盖');
        if (sourceId && seen.has(sourceId)) throw Error('文件中来源 ID 重复');
        if (sourceId) seen.add(sourceId);
        let r = blank(cab || current?.cab || cabinets[0]);
        if (o.cab === '') r.cab = '';
        if (old && type !== 'append') {
          r.id = old.id;
          changed++;
        } else added++;
        updateField(r, 'code', code);
        const changes = [];
        for (let k of ['qty', 'mode', 'arg', 'cab', 'pos', 'note'])
          if (o[k] != null && String(o[k]) !== '') updateField(r, k, o[k], changes);
        for (const message of changes) rounding.push([i + start, code, message]);
        if (!r.qty) throw Error('原始用量为空');
        if (['固定量', '百分比'].includes(r.mode) && !r.arg) throw Error('损耗参数缺失');
        if (counts.has(code)) dup++;
        counts.add(code);
        r.ack = !!(type !== 'append' && old && old.code === r.code && old.ack && old.cab === r.cab);
        if (type === 'update') list[list.findIndex((x) => x.id === r.id)] = r;
        else list.push(r);
        incoming.push([i + start, code, m.name, r.qty, r.mode, r.arg, r.cab]);
      } catch (e) {
        errors.push([i + start, String(o.code || ''), e.message]);
      }
    });
    let ids = new Set(list.map((x) => x.id)),
      del = state.rows.filter((r) => !ids.has(r.id) && !unused(r));
    if (list.length > 2000) errors.push(['全单', '', '合计超出 2000 行']);
    let scope = state.scope,
      scopes = new Set(items.map((x) => x.scope).filter(Boolean));
    if (scopes.size > 1 || [...scopes].some((s) => !['工程', '分柜'].includes(s)))
      errors.push(['全单', '', '备料方式必须统一为工程或分柜']);
    else if (scopes.size) {
      const first = [...scopes][0];
      if (type === 'replace') scope = first;
      else if (first !== scope) errors.push(['全单', '', '取整口径不同，先核对并统一口径']);
    }
    let preview = compute(list, scope),
      shift = compare({ rows: list, scope }, state);
    modal(
      '预览 · ' + { replace: '整表替换', append: '补充导入', update: '按来源 ID 更新' }[type],
      '<div class="box">新增 ' +
        added +
        '　已有来源 ' +
        changed +
        '　移除 ' +
        del.length +
        '　同码 ' +
        dup +
        '　错误 ' +
        errors.length +
        '　待核对 ' +
        preview.errors.length +
        '</div>' +
        (rounding.length ? table(['文件行', '编码', '四舍五入到两位'], rounding) : '') +
        (errors.length
          ? table(['文件行', '编码', '异常原因'], errors)
          : '<p class="small">只改个人草稿，可撤销。新来源的重复编码与未明确的损耗须再次核对。</p>' +
            table(['编码', '名称', '柜号', '变化'], shift.slice(0, 2000))) +
        (del.length
          ? '<h3 class="bad">将移除的原始行</h3>' +
            table(
              ['柜号', '编码', '原数'],
              del.map((r) => [r.cab, r.code, r.qty]),
            )
          : ''),
      errors.length ? '下载错误清单' : '确认写入草稿',
      () => {
        if (errors.length) {
          download('导入错误', [['行号', '物料编码', '错误'], ...errors]);
          return false;
        }
        resetView();
        change(() => {
          state.rows = list;
          state.scope = scope;
        });
        toast('已写入草稿，未修改生效版本');
      },
      800,
    );
  }
  const xfields = [
    'id',
    'cab',
    'pos',
    'code',
    'name',
    'spec',
    'unit',
    'qty',
    'mode',
    'arg',
    'note',
    'add',
    'plan',
    'scope',
  ];
  const xhead = xfields.map((k) => (k === 'id' ? '来源ID' : k === 'scope' ? '备料方式' : labels[k]));
  function download(title, rows, sheet = '明细') {
    let b = XLSX.utils.book_new(),
      s = XLSX.utils.aoa_to_sheet(rows);
    s['!cols'] = rows[0].map((v, i) => ({
      wch: Math.min(46, Math.max(13, ...rows.slice(0, 200).map((r) => String(r[i] ?? '').length * 1.8 + 2))),
    }));
    XLSX.utils.book_append_sheet(b, s, sheet);
    XLSX.writeFile(b, docNo + '_' + title + '.xlsx', { compression: true });
  }
  function importDialog() {
    modal(
      '导入工程 BOM',
      '<p>使用工作台导出的完整 .xlsx。兼容旧五列模板。仅原数参与重算，计划量和损耗结果不回填。</p><div>' +
        btn('template', '下载空白模板', 'download') +
        '</div><input id="file" type="file" accept=".xlsx"><label>操作方式<select id="itype">' +
        options([
          ['append', '补充至末尾'],
          ['update', '按本单来源 ID 更新'],
          ['replace', '整表替换（先核对移除项）'],
        ]) +
        '</select></label><p class="small">只读首个工作表，限 5 MB、2,000 行。请先核对物料档案与单位。</p>',
      '校验并预览',
      () => {
        let file = $('#file').files[0],
          type = $('#itype').value;
        if (!file || file.size > 5242880 || !file.name.toLowerCase().endsWith('.xlsx'))
          throw Error('请选择 5 MB 内的 .xlsx 文件');
        let token = okFn;
        file
          .arrayBuffer()
          .then((b) => {
            if (!dlg.open || token !== okFn) return;
            let book = XLSX.read(b, { type: 'array', sheetRows: 2003 }),
              name = book.SheetNames[0],
              sheet = book.Sheets[name];
            if (type === 'replace' && name !== '完整来源')
              throw Error('整表替换需使用“完整来源”工作表，局部报表不可覆盖');
            let range = XLSX.utils.decode_range(sheet['!fullref'] || sheet['!ref'] || 'A1');
            if (range.e.r > 2000 || range.e.c > 50) throw Error('工作表超出行列限制');
            if (Object.values(sheet).some((c) => c?.f)) throw Error('请将公式转换成值再导入');
            let data = XLSX.utils.sheet_to_json(sheet, { header: 1, raw: true, defval: '' });
            let head = (data.shift() || [])
              .map((v) => String(v).trim())
              .map(
                (v) => ({ 数量: '原始用量', 工程用量: '原始用量', 规格: '规格型号', 库存单位: '单位' })[v] || v,
              );
            if (!head.includes('物料编码') || !head.includes('原始用量') || new Set(head).size !== head.length)
              throw Error('缺少编码、原始用量或表头重复');
            if (head.includes('计划用量') && !head.includes('来源ID'))
              throw Error('汇总或阅读报表不能作为原始来源');
            let records = data.map((a) =>
              Object.fromEntries(xfields.map((k, j) => [k, a[head.indexOf(xhead[j])]])),
            );
            importPreview(records, type);
          })
          .catch((e) => err(e.message));
        return false;
      },
    );
  }
  let okFn, cancelFn, picker;
  function err(msg) {
    if (dlg.open && $('#feedback')) $('#feedback').textContent = msg;
    else toast(msg);
  }
  function modal(title, html, okLabel, fn, width = 600, cancel, extra = '') {
    pop.hidden = true;
    cancelFn = cancel;
    okFn = fn;
    dlg.onchange = null;
    dlg.style.width = width + 'px';
    dlg.innerHTML =
      '<div class="dh flex">' +
      esc(title) +
      space +
      btn('close', '', 'x-lg', 'flat', '关闭') +
      '</div><div class="db">' +
      html +
      '</div><div class="df flex"><span id="feedback"></span>' +
      extra +
      btn('close', okLabel ? '取消' : '关闭') +
      (okLabel ? btn('ok', okLabel, '', 'primary') : '') +
      '</div>';
    if (!dlg.open) dlg.showModal();
  }
  function closeModal(restore = true) {
    let cb = cancelFn;
    cancelFn = null;
    okFn = null;
    dlg.close();
    dlg.innerHTML = '';
    if (restore) cb?.();
  }
  function accept() {
    let f = okFn;
    if (!f) return;
    try {
      let v = f();
      if (v !== false && okFn === f) closeModal(false);
    } catch (e) {
      err(e.message);
    }
  }
  function showPop(html, el, x, y) {
    pop.innerHTML = html;
    pop.hidden = false;
    let r = el?.getBoundingClientRect();
    pop.style.left = Math.min(x ?? r.left, innerWidth - pop.offsetWidth - 10) + 'px';
    pop.style.top = Math.max(6, Math.min(y ?? r.bottom + 4, innerHeight - pop.offsetHeight - 10)) + 'px';
  }
  function cancelEdit() {
    if (!edit) return;
    picker?.destroy();
    picker = null;
    suggest.style.display = 'none';
    suggest.classList.remove('show');
    let a = edit;
    edit = null;
    a.td.innerHTML = a.old;
  }
  function begin(id, k, initial) {
    if (tab || !editables.includes(k)) return;
    const r = row(id),
      td = cell(id, k);
    if (!td || !r) return;
    if (k === 'arg' && !['百分比', '固定量'].includes(r.mode)) {
      toast('请先选择百分比或固定量');
      return;
    }
    if (edit) cancelEdit();
    focusCell(id, k);
    edit = { td, id, k, old: td.innerHTML };
    td.innerHTML =
      k === 'mode'
        ? '<select aria-label="' + esc(columnLabel(k)) + '" class="editor">' +
          options(r.mode === '历史汇总' ? ['历史汇总', ...modes] : modes, r.mode) +
          '</select>'
        : '<input autocomplete="off" class="editor" aria-label="' +
          esc(columnLabel(k)) +
          '" value="' +
          esc(initial ?? r[k]) +
          '" ' +
          (k === 'cab' ? 'list="cablist"' : '') +
          '>';
    let input = td.firstChild;
    edit.input = input;
    if (k === 'code') {
      input.placeholder = '编码、名称或规格';
      picker = WMS.MaterialPicker.create({
        input,
        dropdown: suggest,
        debounceMs: 45,
        fetchMaterials(q) {
          if (!edit || edit.input !== input || !input.isConnected || input.value.trim() !== q) throw Error();
          let rect = td.getBoundingClientRect();
          suggest.style.left = Math.min(innerWidth - 475, rect.left) + 'px';
          suggest.style.top = (rect.bottom + 260 < innerHeight ? rect.bottom : rect.top - 260) + 'px';
          return allM
            .filter((m) =>
              q
                .toLowerCase()
                .split(/\s+/)
                .every((s) => [m.code, m.name, m.spec, m.cat].join(' ').toLowerCase().includes(s)),
            )
            .sort((a, b) => +(b.code === q) - +(a.code === q))
            .slice(0, 60);
        },
        onSelect(m) {
          if (edit?.input === input) {
            input.value = m.code;
            finish('enter');
          }
        },
      });
      input.addEventListener('input', () => picker?.hide());
    }
    if (k === 'mode') input.onchange = () => finish('enter');
    input.focus({ preventScroll: true });
    if (initial == null) input.select?.();
    else input.dispatchEvent(new Event('input'));
    if (k === 'mode')
      try {
        input.showPicker();
      } catch {}
  }
  function updateField(r, k, val, rounding) {
    const v = String(val ?? '').trim();
    if (k === 'code') {
      let candidates = allM.filter((m) => (m.name + ' ' + m.spec).toLowerCase().includes(v.toLowerCase()));
      let m = M.get(v) || (candidates.length === 1 ? candidates[0] : null);
      if (v && !m)
        throw Error(candidates.length > 1 ? '请从候选物料中选一项' : '未找到启用物料，请检查编码和库存单位');
      if (r.code !== v || r.unit !== m?.unit) {
        r.unit = m?.unit || '';
        r.code = m?.code || '';
        r.qty = '';
        r.mode = '待核对';
        r.arg = '';
        r.ack = false;
      }
      return;
    }
    if (k === 'mode') {
      if (v === '历史汇总' && r.id.startsWith('legacy-')) {
        r.mode = v;
        return;
      }
      if (!modes.includes(v)) throw Error('请选择损耗方式');
      if (v !== r.mode) r.arg = '';
      r.mode = v;
      return;
    }
    if (k === 'qty' || k === 'arg') {
      let t = v.replace(/[%％]$/, '');
      if (v !== t && (k !== 'arg' || r.mode !== '百分比')) throw Error('仅百分比参数可以使用 %');
      if (t && /^\d+\.\d{3,}$/.test(t) && +t <= 999999999) {
        if ((k === 'qty' || r.mode === '固定量') && discrete.has(M.get(r.code)?.unit) && !Number.isInteger(+t))
          throw Error('整件物料请输入整数');
        const rounded = new Intl.NumberFormat('en-US', {useGrouping:false, minimumFractionDigits:2, maximumFractionDigits:2}).format(t);
        const message = (k === 'qty' ? '数量 ' : '损耗参数 ') + t + ' → ' + rounded;
        if (rounding) rounding.push(message);
        else if (+t !== +rounded) window.showToast?.('按两位小数四舍五入：' + message, 'warning', 5500);
        t = rounded;
      }
      if (t && !valid(t)) throw Error('四舍五入到两位后必须大于零');
      if (k === 'arg' && t && !['百分比', '固定量'].includes(r.mode)) throw Error('该行无需填写损耗参数');
      if (k === 'arg' && r.mode === '百分比') {
        if (+t >= 100) throw Error('百分比须小于100');
      } else if (t && discrete.has(M.get(r.code)?.unit) && !Number.isInteger(+t))
        throw Error('整件物料请输入整数');
      if (k === 'qty' && r.mode === '历史汇总' && r.qty !== t) r.mode = '待核对';
      r[k] = t;
      return;
    }
    if (v.length > (k === 'note' ? 200 : 100)) throw Error('位置和柜号最多100字，备注最多200字');
    r[k] = v;
  }
  function finish(action) {
    if (!edit) return true;
    const { id, k, input } = edit,
      old = row(id),
      r = { ...old },
      v = G.toHalfWidth(input.value).trim(),
      i = rowsVisible.findIndex((x) => x.id === id);
    try {
      if (v !== String(old[k])) updateField(r, k, v);
    } catch (e) {
      toast(e.message);
      input.focus();
      return false;
    }
    const next = rowsVisible[i + 1]?.id;
    cancelEdit();
    function after() {
      if (JSON.stringify(r) !== JSON.stringify(old)) {
        let oldCode = old.code;
        change(() => {
          Object.assign(old, r);
          if (k === 'code' && r.ack) for (const x of state.rows) if (x.code === r.code) x.ack = true;
        }, false);
        refreshEdit(oldCode, r.code, k);
      }
      if (!cell(id, k)) return;
      focusCell(id, k);
      if (action === 'enter') {
        if (k === 'code' && r.code) begin(id, 'qty');
        else if (k === 'qty' && r.qty) {
          if (next && cell(next, 'code')) begin(next, 'code');
          else if (!sorts.length && !quick && !Object.keys(colFilters).length) insertRows('below', 1, id, true);
          else toast('已到当前结果末行，请重置视图后继续新增');
        } else if (k === 'mode' && ['百分比', '固定量'].includes(r.mode)) begin(id, 'arg');
      } else if (action === 'next' || action === 'prev') move(action === 'prev' ? -1 : 1, 0, true);
    }
    if (k === 'code' && r.code && r.code !== old.code) {
      let others = state.rows.filter((x) => x.id !== r.id && x.code === r.code);
      if (others.length) {
        let body =
          '<p>同一物料可以分柜使用，请先核对来源。</p>' +
          table(
            ['原序', '柜号', '原数', '备注'],
            others.map((o) => [calc.details.get(o.id).no, o.cab, o.qty, o.note]),
          ) +
          '<label>原行<select id="dupRow">' +
          options(others.map((x) => [x.id, '第 ' + calc.details.get(x.id).no + ' 行 · ' + x.cab])) +
          '</select></label><label>处理<select id="dupChoice">' +
          options([
            ['keep', '确认上述来源，另保留本行并汇总'],
            ['locate', '定位原行'],
            ['replace', '更正原行数量'],
            ['sum', '追加数量并保留本次来源'],
          ]) +
          '</select></label><label id="dupVal" hidden>数量<input id="dupQty"></label>';
        modal('相同编码 · ' + r.code + ' ' + M.get(r.code).name, body, '确认处理', () => {
          let a = $('#dupChoice').value,
            orig = row($('#dupRow').value),
            v = $('#dupQty').value;
          if (a === 'replace' || a === 'sum') {
            if (!v) throw Error('请输入数量');
            updateField(r, 'qty', v);
          }
          closeModal(false);
          if (a === 'keep' || a === 'sum') {
            r.ack = true;
            after();
          } else {
            if (a === 'replace') change(() => updateField(orig, 'qty', r.qty), false);
            resetView();
            render();
            focusCell(orig.id, 'qty');
          }
          return false;
        });
        $('#dupChoice').onchange = (e) => ($('#dupVal').hidden = !['replace', 'sum'].includes(e.target.value));
        return false;
      }
    }
    after();
    return true;
  }
  function move(dx, dy, editing = false) {
    if (!cur) return;
    let i = rowsVisible.findIndex((d) => d.id === cur.id) + dy,
      j = columns.indexOf(cur.k);
    do {
      j += dx;
      if (j >= columns.length) {
        j = 1;
        i++;
      }
      if (j < 1) {
        j = columns.length - 1;
        i--;
      }
      if (!rowsVisible[i]) return;
    } while (
      editing &&
      (!editables.includes(columns[j]) ||
        (columns[j] === 'arg' && !['百分比', '固定量'].includes(rowsVisible[i].mode)))
    );
    let d = rowsVisible[i];
    focusCell(d.id, columns[j]);
    if (editing) begin(d.id, columns[j]);
  }
  function insertRows(where, n, id = cur?.id, start = true) {
    if (!Number.isInteger(n) || n < 1 || n > 300) throw Error('一次插入 1–300 行');
    if (state.rows.length + n > 2000) throw Error('每单最多 2000 行');
    if (sorts.length || quick || Object.keys(colFilters).length) throw Error('先重置视图，避免将新行插到隐藏位置');
    let src = row(id) || state.rows.at(-1),
      idx = src ? state.rows.indexOf(src) + (where === 'above' ? 0 : 1) : 0;
    let add = Array.from({ length: n }, () => blank(cab || src?.cab || cabinets[0]));
    chosen.clear();
    change(() => state.rows.splice(idx, 0, ...add));
    focusCell(add[0].id, 'code');
    if (start) begin(add[0].id, 'code');
  }
  function insertDialog() {
    modal(
      '插入明细',
      '<label>位置<select id="where"><option value="below">当前行下方</option><option value="above">当前行上方</option></select></label><label>行数<input id="many" type="number" min="1" max="300" value="1"></label>',
      '插入',
      () => {
        let n = +$('#many').value,
          w = $('#where').value;
        insertRows(w, n, cur?.id, false);
        closeModal(false);
        grid.focus({ preventScroll: true });
        return false;
      },
      420,
    );
  }
  function removeLines() {
    let ls = targets();
    if (!ls.length) return toast('先选择明细');
    modal(
      '从草稿移除 ' + ls.length + ' 行',
      table(
        ['原序', '编码', '名称', '数量'],
        ls.map((d) => [d.no, d.code, d.name, d.qty]),
      ) + '<p class="small">只移除上列明细，可以撤销。不会改动生效版本。</p>',
      '确认移除',
      () => {
        let ids = new Set(ls.map((x) => x.id));
        chosen.clear();
        cur = null;
        change(() => (state.rows = state.rows.filter((x) => !ids.has(x.id))));
      },
    );
  }
  function duplicateLines(previous = false) {
    let t = targets(),
      i = state.rows.indexOf(activeOnly());
    if (previous) {
      if (i < 1) throw Error('当前行上方没有可复制的明细');
      t = [state.rows[i - 1]];
    }
    if (!t.length || i < 0) throw Error('先定位一行');
    if (t.length + state.rows.length > 2000 || sorts.length || quick || Object.keys(colFilters).length)
      throw Error('请清除筛选排序并确保不超过 2000 行');
    let ls = t.map((d) => ({
      ...row(d.id),
      mode: d.mode === '历史汇总' ? '待核对' : d.mode,
      id: uid(),
      ack: false,
    }));
    let dest = previous ? i : state.rows.indexOf(row(t.at(-1).id)) + 1;
    change(() => state.rows.splice(dest, 0, ...ls));
    focusCell(ls[0].id, 'qty');
    selectRows(ls.map((r) => r.id));
    toast('已复制为新来源，确认无误后可在“编辑”中核对重复');
  }
  function moveLine(delta) {
    if (cab || quick || sorts.length || Object.keys(colFilters).length) throw Error('重置视图后才能移动原始行');
    let i = state.rows.indexOf(activeOnly());
    if (i < 0 || !state.rows[i + delta]) return;
    change(() => state.rows.splice(i + delta, 0, state.rows.splice(i, 1)[0]));
    focusCell(cur.id, cur.k);
  }
  function batch() {
    let ls = targets(false);
    if (!ls.length) return toast('请勾选或框选要修改的行');
    const list = [
      ['qty', '替换原始用量'],
      ['inc', '增加数量'],
      ['dec', '减少数量'],
      ['mul', '按原数的百分比调整'],
      ['rate', '百分比损耗'],
      ['fixed', '固定损耗量'],
      ['mode', '损耗方式'],
      ['cab', '柜号'],
      ['pos', '使用位置'],
      ['note', '备注'],
      ['blank', '清除备注'],
    ];
    modal(
      '批量修改 · 仅限选中的 ' + ls.length + ' 行',
      '<div class="flex"><select id="field">' +
        options(list) +
        '</select><input placeholder="新值" id="val"><select id="mode" hidden>' +
        options(modes) +
        '</select></div><div id="preview"></div>',
      '应用修改',
      () => {
        let rs = make();
        if (!rs || !rs.length) throw Error('请检查输入');
        change(() => rs.forEach((x) => Object.assign(row(x.id), x)));
      },
      700,
    );
    function make() {
      let f = $('#field').value,
        v = $('#val').value,
        errCount = 0,
        result = [],
        changes = [];
      $('#mode').hidden = f !== 'mode';
      $('#val').hidden = ['blank', 'mode'].includes(f);
      $('#val').placeholder = ['rate', 'mul'].includes(f) ? '百分数，如 3' : '新值';
      for (const d of ls) {
        let r = { ...row(d.id) },
          k = f,
          text;
        try {
          if (['rate', 'fixed'].includes(f)) {
            k = 'arg';
            updateField(r, 'mode', f === 'rate' ? '百分比' : '固定量');
            if (!v) throw Error('填写数值');
            updateField(r, k, v);
          } else if (f === 'mode') {
            k = 'mode';
            updateField(r, k, $('#mode').value);
          } else if (f === 'blank') {
            k = 'note';
            r.note = '';
          } else if (['inc', 'dec', 'mul'].includes(f)) {
            k = 'qty';
            if (!valid(v) || !valid(r.qty)) throw Error('核对原数及调整值');
            let n =
              f === 'mul'
                ? Number((BigInt(cents(r.qty)) * BigInt(cents(v)) + 5000n) / 10000n) / 100
                : (cents(r.qty) + (f === 'inc' ? 1 : -1) * cents(v)) / 100;
            updateField(r, k, n);
          } else {
            if (!v.trim()) throw Error('填写新值');
            updateField(r, k, v);
          }
          if (JSON.stringify(r) === JSON.stringify(row(r.id))) continue;
          text = k === 'arg' ? r.mode + ' ' + r.arg : r[k];
          result.push(r);
        } catch (e) {
          text = e.message;
          errCount++;
        }
        changes.push([d.no, d.code, d.name, k === 'arg' ? d.mode + ' ' + d.arg : d[k], text]);
      }
      $('#preview').innerHTML =
        '<p>将修改 ' +
        result.length +
        ' 行 · 异常 ' +
        errCount +
        ' 行 · 未变化 ' +
        (ls.length - changes.length) +
        ' 行</p>' +
        table(['原序', '编码', '名称', '原值', '新值或错误'], changes);
      dlg.querySelector('[data-a=ok]').disabled = !!errCount || !result.length;
      return errCount ? null : result;
    }
    for (let id of ['field', 'val', 'mode']) $('#' + id).oninput = make;
    make();
  }

  function printDialog(verIndex) {
    const ver = verIndex == null ? null : state.versions[verIndex];
    let pref = {};
    try {
      pref = JSON.parse(localStorage.getItem(key + '-print')) || {};
    } catch {}
    let choices = ver ? printKinds.slice(0, 3) : printKinds;
    let controls =
      '<div class="flex small"><label>清单<select id="pk">' +
      options(choices, ver ? 'raw' : tab ? 'current' : 'plan') +
      '</select></label><select id="pr">' +
      options([
        ['all', '全部明细'],
        ['visible', '当前筛选'],
        ['selected', '已选明细'],
      ]) +
      '</select><select id="pc">' +
      options([['', '全部柜号'], ...[...new Set((ver || state).rows.map((r) => r.cab).filter(Boolean))]]) +
      '</select><select id="por">' +
      options(
        [
          ['wide', 'A4 横向'],
          ['tall', 'A4 纵向'],
        ],
        pref.por,
      ) +
      '</select><select id="font">' +
      options(
        [
          ['11', '小字'],
          ['13', '标准'],
          ['15', '大字'],
        ],
        pref.font || 13,
      ) +
      '</select>' +
      btn('printSet', '设置', 'sliders') +
      '</div>' +
      '<div id="printOpts" hidden><div class="flex small"><label>边距<select id="margin">' +
      options([8, 12, 16], pref.margin || 12) +
      '</select> mm</label><label>行间距<select id="pad">' +
      options([3, 5, 8], pref.pad || 5) +
      '</select></label><label>规格列<select id="specwidth">' +
      options(
        [
          ['16', '普通'],
          ['23', '加宽'],
        ],
        pref.specwidth || 16,
      ) +
      '</select></label>' +
      btn('storePref', '保存版式') +
      '</div><div id="printCols" class="flex small"></div></div>' +
      '<div class="flex small"><span id="pnote"></span>' +
      space +
      '输出页码 <input id="pRange" placeholder="全部，如 1-3,5" style="width:130px"></div>';
    modal(
      '打印预览 · 可另存为 PDF',
      controls + '<div id="printView"></div>',
      '打印 / PDF',
      () => {
        let pages = [...$$('#printView .sheet')],
          nums = new Set(),
          s = $('#pRange').value.trim();
        if (!pages.length) throw Error('无可打印内容');
        if (s)
          for (const span of s.split(/[,，]/)) {
            if (!/^\d+(-\d+)?$/.test(span.trim())) throw Error('页码格式如 1-3,5');
            let [a, b] = span.split('-').map(Number);
            b ??= a;
            if (a < 1 || a > b || b > pages.length) throw Error('请核对输出页码');
            for (let i = a; i <= b; i++) nums.add(i);
          }
        $('#paper').replaceChildren(
          ...pages.filter((_, i) => !s || nums.has(i + 1)).map((x) => x.cloneNode(true)),
        );
        let style = $('#printStyle') || document.createElement('style');
        style.id = 'printStyle';
        style.textContent =
          '@page { size: A4 ' + ($('#por').value === 'wide' ? 'landscape' : 'portrait') + ';margin:0 }';
        document.head.append(style);
        window.print();
        return false;
      },
      1250,
    );
    const renderPrint = () => {
      let k = $('#pk').value,
        raw = ['plan', 'raw'].includes(k),
        r = $('#pr'),
        sel = $('#pc');
      r.disabled = !!ver || !['current', 'raw', 'plan'].includes(k);
      if (r.disabled) r.value = 'all';
      sel.disabled = !raw && k !== 'cab';
      if (sel.disabled) sel.value = '';
      let items = outputData(k, r.value, ver, sel.value),
        head = items.shift(),
        wrap = $('#printView');
      if ($('#printCols').dataset.kind !== k) {
        $('#printCols').dataset.kind = k;
        $('#printCols').innerHTML = head
          .map(
            (v, i) =>
              '<label><input type="checkbox" data-pcol="' +
              i +
              '" checked ' +
              (['物料编码', '物料名称', '规格型号', '单位'].includes(v) ? 'disabled' : '') +
              '>' +
              esc(v) +
              '</label>',
          )
          .join('');
      }
      let indices = $$('[data-pcol]:checked').map((e) => +e.dataset.pcol);
      wrap.innerHTML = '';
      $('#feedback').textContent = '';
      if (!items.length || !indices.length) {
        $('#pnote').textContent = '没有匹配明细';
        return;
      }
      let wide = $('#por').value === 'wide',
        mar = +$('#margin').value;
      const title = Object.fromEntries(printKinds)[k] + (k === 'current' ? ' · ' + tabs[tab] : '');
      let scope = [r.selectedOptions[0].text, sel.value].filter(Boolean).join(' / ');
      let badge;
      if (ver) badge = 'V' + ver.number + (ver === latest() ? ' 生效版' : ' 历史版本');
      else if (k === 'short' || (k === 'current' && tab >= 2))
        badge = currentVersion ? '生效 ' + currentVersion : '尚未确认首版';
      else if (init.stale) badge = '旧草稿 · 待核对';
      else badge = currentVersion ? '草稿 · 基于 ' + currentVersion : '首版草稿';
      let paper = document.createElement('div');
      wrap.append(paper);
      paper.style.width = 'fit-content';
      let stamp = new Date().toLocaleString('zh-CN');
      function makePage() {
        let sheet = document.createElement('article');
        sheet.className = 'sheet';
        sheet.style.cssText =
          'font-size:' +
          $('#font').value +
          'px;--pad:' +
          $('#pad').value +
          'px;padding:' +
          mar +
          'mm;width:' +
          (wide ? '296' : '209') +
          'mm;height:' +
          (wide ? '209' : '296') +
          'mm';
        sheet.innerHTML =
          '<h2>工程 BOM · ' +
          esc(title) +
          '</h2><div class="flex"><b>' +
          esc(docNo) +
          '　' +
          esc($('#projectName').textContent) +
          '</b>' +
          space +
          esc(badge) +
          '</div><p>范围　' +
          esc(scope) +
          '　｜　' +
          items.length +
          ' 条　｜　' +
          (raw ? '组级预留见工程汇总，勿逐行累加组计' : '') +
          '</p><table><thead><tr><th style="width:4.8%">序号</th>' +
          indices
            .map(
              (i) =>
                '<th style="' +
                (head[i] === '规格型号'
                  ? 'width:' + $('#specwidth').value + '%'
                  : head[i] === '物料名称'
                    ? 'width:11%'
                    : ['行号', '单位'].includes(head[i])
                      ? 'width:4.8%'
                      : '') +
                '">' +
                esc(head[i] === '行号' ? '原序' : head[i]) +
                '</th>',
            )
            .join('') +
          '</tr></thead><tbody></tbody></table><footer style="left:' +
          mar +
          'mm;right:' +
          mar +
          'mm;bottom:' +
          Math.max(6, mar - 3) +
          'mm"><span>打印人　' +
          esc($('#operator').textContent) +
          '　　　' +
          stamp +
          '</span><b></b></footer>';
        paper.append(sheet);
        return sheet;
      }
      let sheet = makePage(),
        addRow = (s, tr) => s.querySelector('tbody').append(tr),
        over = (s) =>
          s.querySelector('table').getBoundingClientRect().bottom + 9 >
          s.querySelector('footer').getBoundingClientRect().top;
      for (let i = 0; i < items.length; i++) {
        let tr = document.createElement('tr');
        tr.innerHTML =
          '<td>' + (i + 1) + '</td>' + indices.map((j) => '<td>' + esc(items[i][j]) + '</td>').join('');
        addRow(sheet, tr);
        if (over(sheet)) {
          tr.remove();
          sheet = makePage();
          addRow(sheet, tr);
          if (over(sheet)) {
            wrap.innerHTML = '';
            $('#pnote').textContent = '单行内容超出打印范围，请减小字号或减少列';
            return;
          }
        }
      }
      let sign = document.createElement('p');
      sign.textContent = '制单 ______________　　　核对 ______________　　　确认 ______________';
      sheet.append(sign);
      if (sign.getBoundingClientRect().bottom + 5 > sheet.querySelector('footer').getBoundingClientRect().top) {
        let tr = sheet.querySelector('tbody tr:last-child');
        if (sheet.querySelectorAll('tbody tr').length > 1) {
          sheet = makePage();
          addRow(sheet, tr);
          sheet.append(sign);
        } else sign.remove();
      }
      const pages = paper.children.length;
      [...paper.children].forEach(
        (s, i) => (s.querySelector('footer b').textContent = '第 ' + (i + 1) + ' / ' + pages + ' 页'),
      );
      $('#pnote').textContent = items.length + ' 条 · 共 ' + pages + ' 页 · 在浏览器打印窗口选择“另存为 PDF”';
    };
    $('#printView').style.flex = '1 1 55vh';
    dlg.onchange = (e) => {
      if ($('#printView') && e.target.id !== 'pRange') renderPrint();
    };
    renderPrint();
  }
  function help() {
    modal(
      '工程 BOM · 操作说明',
      '<div class="box">在同一张清单中逐行录入原始用量。预留损耗后生成计划量，核对变更并确认新版后，计划量才用于请购和领料。</div>' +
        table(
          ['操作', '方法'],
          [
            ['连续录入', '点物料编码，输入编码、名称或规格选料。回车录数量，再回车续行。'],
            [
              '选区编辑',
              '拖选或 Shift 点选，Ctrl 点行号多选。右键打开编辑菜单。列标题排序，Shift 多列排序，箭头筛选。',
            ],
            ['查找定位', 'Ctrl+F 输入端子或 #51。重置视图恢复全单。'],
            [
              '损耗',
              '无需预留或已含损耗不再另加。百分比按组计算，整件向上取整，其他单位四舍五入到两位。固定量同组仅加一次。',
            ],
            ['重复物料', '确认同码来源后计入汇总。选工程统一或按柜独立。点组计看来源。'],
            [
              '快捷键',
              'Ctrl+S 保存，Ctrl+Z / Y 撤销或重做，Ctrl+D / R 填充，Ctrl+P 打印。编辑时 Esc 取消、Tab 换格。',
            ],
            [
              '草稿与版本',
              '草稿按账号和工程保存。版本冲突请导出完整来源，再刷新核对。旧总表只显示历史汇总，不推断损耗，请核对后改版。',
            ],
            ['缺料与领料', '先选仓和需料日核算。到生效总表勾选物料生成单据草稿。净领不能直接当作实耗。'],
          ],
        ),
      null,
      null,
      730,
    );
  }
  function viewGroup(code, source = calc) {
    let t = source.totals.get(code),
      members = [...source.details.values()].filter((d) => d.code === code);
    modal(
      code + ' · ' + t.name + ' ' + t.spec,
      '<div class="box">有效原数 ' +
        fmt(t?.qty) +
        '　另加 ' +
        fmt(t?.add) +
        '　计划合计 <b>' +
        fmt(t?.plan) +
        ' ' +
        esc(t.unit) +
        '</b>　待核对行不计入</div>' +
        table(
          ['原序', '柜号', '原数', '损耗', '状态'],
          members.map((d) => [d.no, d.cab, d.qty, d.mode + ' ' + d.param, d.error || '有效']),
        ) +
        '<h3>预留计算</h3>' +
        table(
          ['范围', '来源行数', '合计原数', '规则', '另加', '计划'],
          (t?.groups || []).map((g) => [
            g.cab,
            g.members.length,
            g.qty,
            g.mode + ' ' + g.arg + (g.mode === '百分比' ? '%' : ''),
            g.add,
            g.plan,
          ]),
        ),
      null,
      null,
      760,
    );
  }
  function cabinetRows() {
    let groups = new Map();
    for (let d of calc.details.values())
      if (!d.error && !d.unused) {
        let k = JSON.stringify([d.cab, d.code]);
        let group = groups.get(k) || {
          ...M.get(d.code),
          cab: d.cab,
          qty: 0,
          add: 0,
          plan: 0,
          count: 0,
          g: new Set(),
        };
        group.count++;
        group.qty = +fmt(group.qty + +d.qty);
        if (!group.g.has(d.group)) {
          group.g.add(d.group);
          if (state.scope === '分柜') group.add = +fmt(group.add + d.group.add);
        }
        group.plan = +fmt(group.qty + group.add);
        groups.set(k, group);
      }
    let result = [...groups.values()];
    if (state.scope === '工程')
      for (let t of calc.totals.values())
        if (t.add) result.push({ ...t, cab: '工程公用预留', qty: 0, plan: t.add, count: '—' });
    return result.map((d, i) => ({ ...d, no: i + 1 }));
  }
  function cabReport() {
    let list = cabinetRows(),
      ks = ['cab', 'code', 'name', 'spec', 'unit', 'qty', 'add', 'plan'];
    modal(
      '分柜汇总 · ' + state.scope + '取整',
      '<p>工程统一时，另加量全部单列在末尾的“工程公用预留”。只统计已核对的来源。</p>' +
        table(
          ks.map((k) => labels[k]),
          list.map((d) => ks.map((k) => d[k])),
        ),
      '导出分柜表',
      () => download('分柜汇总', [ks.map((k) => labels[k]), ...list.map((d) => ks.map((k) => d[k]))]),
      900,
    );
  }
  function scopeDialog() {
    let a = compute(state.rows, '工程'),
      b = compute(state.rows, '分柜'),
      list = [...a.totals.values()]
        .map((d) => [d.code, d.name, d.spec, d.qty, d.plan, b.totals.get(d.code)?.plan ?? '待核对', d.unit])
        .filter((x) => x[4] !== x[5]);
    modal(
      '比较两种备料口径',
      '<p>同一物料按相同规则分组，整件预留向上取整。百分比按组计算，固定量每组只加一次。</p><div class="box">例如冷压端子，两柜各 150 个、另加 3%。统一备料为 309 个，独立备料为 310 个。</div><div class="flex">' +
        ['工程', '分柜']
          .map(
            (x) =>
              '<label><input name="sg" type="radio" value="' +
              x +
              '" ' +
              (state.scope === x ? 'checked' : '') +
              '>' +
              x +
              (x === '工程' ? '统一备料' : '独立备料') +
              '</label>',
          )
          .join('') +
        '</div><h3>切换会影响 ' +
        list.length +
        ' 种物料</h3>' +
        table(['编码', '名称', '规格', '原数', '工程统一', '分柜独立', '单位'], list),
      '应用到草稿',
      () => {
        let s = $('[name=sg]:checked')?.value;
        if (!s) throw Error('请选择备料方式');
        if (s !== state.scope) change(() => (state.scope = s));
      },
      780,
    );
  }
  function compareLines(from, to) {
    let a = compute(from.rows, from.scope, from.materials).totals,
      b = compute(to.rows, to.scope, to.materials).totals;
    return [...new Set([...a.keys(), ...b.keys()])]
      .map((k) => {
        let x = a.get(k),
          y = b.get(k),
          delta = x && y && x.unit !== y.unit ? '单位待核' : +fmt((y?.plan || 0) - (x?.plan || 0));
        let f = flow(x || { ...y, plan: 0 });
        return [
          k,
          (y || x).name,
          x?.plan || 0,
          y?.plan || 0,
          delta,
          delta === '单位待核' ? x.unit + ' → ' + y.unit : (y || x).unit,
          !measured
            ? '未核算仓库'
            : (y?.plan || 0) < f.net + f.reserved
              ? '低于已领及占用'
              : delta < 0 && (f.applied || f.transit)
                ? '核对在途及申请'
                : '—',
        ];
      })
      .filter((l) => l[4] !== 0);
  }
  async function loadImpact(panel) {
    const confirm = $('#dlg [data-a=ok]');
    const refresh = $('#dlg [data-a=refreshImpact]');
    if (refresh.disabled) return;
    refresh.disabled = true;
    confirm.disabled = true;
    panel.textContent = '正在核对变更影响…';
    panel.dataset.token = '';
    try {
      if (inFlight && !(await inFlight)) throw Error('草稿保存失败，请核对后重试');
      if (!panel.isConnected) return;
      const url = init.root + '/impact' + (init.workId ? '?work_order=' + init.workId : '');
      const result = await WMS.api.postRaw(url, payload('', true));
      if (!panel.isConnected) return;
      if (!result.impact_token) throw Error(result.msg || '未收到核对结果，请重试');
      WMS.renderProjectBomImpact(panel, result.impact);
      panel.dataset.token = result.impact_token;
      confirm.disabled = false;
      err('');
    } catch (error) {
      if (!panel.isConnected) return;
      if (error.data?.impact) WMS.renderProjectBomImpact(panel, error.data.impact);
      else panel.textContent = error.message || '核对失败';
      err(error.message);
      if (error.status === 409) syncError(error);
    } finally {
      refresh.disabled = conflict;
    }
  }
  function review(ver) {
    let current = ver || state,
      base = latest(),
      diff = compare(current, base),
      qty = compareLines(base, current),
      invalid = ver ? 0 : calc.errors.length,
      can =
        (diff.length || init.salesChanged) &&
        !init.stale &&
        !invalid &&
        current.rows.some((r) => !unused(r)) &&
        !conflict;
    let details =
      '<div class="box">' +
      (currentVersion ? '比较基准 ' + esc(currentVersion) : '首次建表') +
      '　来源变化 ' +
      diff.length +
      ' 项　计划改变 ' +
      qty.length +
      ' 种　待核对 ' +
      invalid +
      ' 行</div>' +
      (invalid
        ? '<div class="notice">先完成核对，才能确认新版本。' + btn('showErr', '定位待处理') + '</div>'
        : '') +
      (!current.rows.some((r) => !unused(r)) ? '<p>空清单不能生成新版本。</p>' : '') +
      (diff.length
        ? '<h3>原始明细与参数</h3>' +
          table(['编码', '名称', '柜号', '变化'], diff) +
          '<h3>计划用量和领料提醒</h3>' +
          table(['编码', '名称', '原计划', '新计划', '差额', '单位', '提醒'], qty)
        : '<p>内容与当前版本一致。</p>') +
      (can && !ver
        ? '<section id="sheetImpact" aria-live="polite"></section>' +
          '<label>变更说明<input id="reason" style="flex:1" maxlength="180" placeholder="填写变更原因"></label>' +
          '<p class="small">保存成功后新版立即生效，系统按合同统一编号。不会创建采购、领料或库存记录。</p>'
        : '');
    modal(
      ver ? '查看版本差异 · V' + ver.number : '核对本次变更',
      details,
      can && !ver ? '确认保存新版' : null,
      () => {
        let note = $('#reason').value.trim();
        if (!note) throw Error('请填写变更说明');
        const token = $('#sheetImpact').dataset.token;
        if (!token) throw Error('请先刷新变更影响');
        publish(note, token);
        return false;
      },
      880,
      null,
      (can && !ver ? btn('refreshImpact', '刷新影响', 'arrow-clockwise') : '') + btn('diffExport', '导出差异', 'download'),
    );
    const panel = dlg.querySelector?.('#sheetImpact');
    if (panel) {
      $('#dlg [data-a=refreshImpact]').onclick = (event) => {
        event.stopPropagation();
        if (!publishing && !conflict) loadImpact(panel);
      };
      loadImpact(panel);
    }
    $('[data-a=diffExport]').onclick = (e) => {
      e.stopPropagation();
      download('差异', [['编码', '名称', '柜号', '变化'], ...diff]);
    };
  }
  function versions() {
    grid.innerHTML =
      '<table><thead><tr>' +
      ['版本', '时间', '制单人', '原始行数', '取整', '变更说明', '操作']
        .map((x) => '<th>' + x + '</th>')
        .join('') +
      '</tr></thead><tbody>' +
      state.versions
        .map(
          (v, i) =>
            '<tr><td>' +
            tag('V' + v.number + (v === latest() ? ' · 生效版' : ''), v === latest() ? 'green' : '') +
            '</td><td>' +
            esc(v.date) +
            '</td><td>' +
            esc(v.author) +
            '</td><td>' +
            v.rows.length +
            '</td><td>' +
            v.scope +
            '</td><td>' +
            esc(v.note) +
            '</td><td>' +
            btn('diff:' + i, '比较') +
            ' ' +
            btn('restore:' + i, '生成工作稿') +
            ' ' +
            btn('printVer:' + i, '打印') +
            '</td></tr>',
        )
        .reverse()
        .join('') +
      '</tbody></table>';
    $('#status').textContent = (init.workId ? '本工单共 ' : '本工程共 ') + state.versions.length + ' 版 · 历史版本只读 · 生成工作稿可撤销';
  }
  const printKinds = [
    ['raw', '原始用料清单'],
    ['plan', '含损耗备料表'],
    ['total', '工程汇总表'],
    ['cab', '分柜用料表'],
    ['short', '工程缺料清单'],
    ['diff', '版本变更对比'],
    ['current', '当前页签'],
  ];
  function outputData(kind, range, ver = null, group = '') {
    let c = ver ? compute(ver.rows, ver.scope, ver.materials) : calc,
      ls = [...c.details.values()],
      tableKeys;
    let scope = range === 'selected' ? targets(false) : rowsVisible;
    if (range !== 'all') ls = tab ? ls.filter((d) => scope.some((x) => x.code === d.code)) : scope;
    ls = ls.filter((d) => !d.unused);
    if (group) ls = ls.filter((d) => d.cab === group);
    if (kind === 'raw') tableKeys = ['no', 'cab', 'code', 'name', 'spec', 'unit', 'qty', 'note'];
    if (kind === 'plan')
      tableKeys = ['no', 'cab', 'code', 'name', 'spec', 'unit', 'qty', 'mode', 'param', 'add', 'plan'];
    if (kind === 'cab') {
      ls = cabinetRows().filter((r) => !group || r.cab === group);
      tableKeys = ['cab', 'code', 'name', 'spec', 'unit', 'qty', 'add', 'plan'];
    }
    if (kind === 'total' || kind === 'short') {
      ls = [...(kind === 'short' ? baseCalc : c).totals.values()].map((t, i) => ({ ...flow(t), no: i + 1 }));
      tableKeys = keys[kind === 'short' ? 2 : 1].slice(1);
      if (kind === 'short') ls = ls.filter((t) => t.short > 0);
    }
    if (kind === 'current') {
      ls = (range === 'all' ? detailData : scope).filter((d) => !d.unused);
      tableKeys = columns.filter((k) => k !== 'check');
    }
    if (kind === 'diff') return [['编码', '名称', '柜号', '变化'], ...compare(state, latest())];
    return [
      tableKeys.map((k) => labels[k]),
      ...ls.map((d) => tableKeys.map((k) => d[k] ?? (d.group && ['add', 'plan'].includes(k) ? '见组汇总' : '—'))),
    ];
  }
  function exportDialog() {
    modal(
      '导出 Excel',
      '<label>内容<select id="xtype">' +
        options([['full', '标准来源明细 · 可重新导入'], ...printKinds], tab ? 'current' : 'full') +
        '</select></label><label>范围<select id="xrange">' +
        options([
          ['all', '全部'],
          ['visible', '当前筛选结果'],
          ['selected', '仅选中行'],
        ]) +
        '</select></label><p class="small">只有完整来源支持整表替换。汇总、分柜与差异按全单导出，缺料按生效版本。组级预留请查看工程汇总。</p>',
      '下载 Excel',
      () => {
        let kind = $('#xtype').value,
          range = $('#xrange').value;
        if (range === 'selected' && !chosen.size) throw Error('尚未勾选明细');
        let source = kind === 'full',
          d;
        if (source) {
          if (range !== 'all' && tab !== 0) throw Error('请从用料明细选择来源范围');
          let ls =
            range === 'all' ? [...calc.details.values()] : range === 'visible' ? rowsVisible : targets(false);
          d = [
            xhead,
            ...ls
              .filter((r) => !r.unused)
              .map((r) => xfields.map((k) => (k === 'scope' ? state.scope : (r[k] ?? '')))),
          ];
        } else d = outputData(kind, range);
        if (d.length < 2) throw Error('没有可导出的数据');
        download(
          (source ? '原始明细' : Object.fromEntries(printKinds)[kind]) +
            '_' +
            $('#xrange').selectedOptions[0].text,
          d,
          source && range === 'all' ? '完整来源' : '阅读报表',
        );
      },
    );
    $('#xtype').onchange = () => {
      let a = ['cab', 'total', 'diff', 'short'].includes($('#xtype').value);
      $('#xrange').disabled = a;
      if (a) $('#xrange').value = 'all';
    };
  }

  const opText = {
    inc: '包含',
    exc: '不包含',
    eq: '等于',
    ne: '不等于',
    start: '开头是',
    end: '结尾是',
    blank: '空白',
    filled: '非空白',
    one: '多选（逗号分隔）',
    gt: '大于',
    lt: '小于',
    ge: '大于等于',
    le: '小于等于',
    range: '数值范围',
  };
  function filterMenu(k, el) {
    let f = colFilters[k] || { op: 'inc', text: '', end: '' };
    showPop(
      '<div class="block"><b>按列筛选</b><select id="fk">' +
        options(
          (tab ? columns : mainKeys).filter((x) => !['no', 'check'].includes(x)).map((c) => [c, columnLabel(c)]),
          k,
        ) +
        '</select><select id="fo">' +
        options(Object.entries(opText), f.op) +
        '</select><input id="ft" value="' +
        esc(f.text) +
        '" placeholder="输入条件或选择已有值" list="values"><datalist id="values"></datalist><input id="fe" value="' +
        esc(f.end) +
        '" placeholder="最大值" hidden><div class="flex">' +
        btn('setFilter', '应用', '', 'primary') +
        btn('delFilter', '清除此列') +
        '</div></div>',
      el,
    );
    function vals() {
      let key = $('#fk').value;
      $('#values').innerHTML = options(
        [...new Set(detailData.map((d) => d[key]).filter((v) => v != null && v !== ''))].slice(0, 200),
      );
      $('#fe').hidden = $('#fo').value !== 'range';
    }
    $('#fk').onchange = () => {
      let f = colFilters[$('#fk').value];
      $('#ft').value = f?.text || '';
      $('#fo').value = f?.op || 'inc';
      $('#fe').value = f?.end || '';
      vals();
    };
    $('#fo').onchange = vals;
    vals();
    $('#ft').focus();
    $('#ft').onkeydown = (e) => {
      if (e.key === 'Enter') action('setFilter');
    };
  }
  function sorting(k, multi = false) {
    let prev = sorts.find((s) => s.k === k),
      rest = multi ? sorts.filter((s) => s.k !== k) : [];
    if (prev?.dir !== -1) rest.push({ k, dir: prev ? -1 : 1 });
    sorts = rest;
    render();
  }
  function editMenu(el, x, y) {
    // 撤销和重做按钮只在打开菜单时才创建，状态取自此时的操作栈。
    showPop(
      [
        ['insert', '插入多行', 'node-plus'],
        ['copyPrev', '复制上一行', 'files'],
        ['duplicate', '复制选中行', 'copy'],
        ['remove', '删除明细', 'trash'],
        ['up', '上移一行', 'arrow-up'],
        ['down', '下移一行', 'arrow-down'],
        ['batch', '批量修改', 'pencil-square'],
        ['ack', '确认选中重复来源', 'check2-square'],
        ['clip', '复制选区　Ctrl+C', 'clipboard'],
        ['clipPaste', '粘贴选区　Ctrl+V', 'clipboard-plus'],
        ['fillD', '向下填充　Ctrl+D', 'arrow-down-square'],
        ['fillR', '向右填充　Ctrl+R', 'arrow-right-square'],
        ['clearCells', '清空选区　Delete', 'eraser'],
        ['undo', '撤销　Ctrl+Z', 'arrow-counterclockwise', '', '', !undo.length],
        ['redo', '重做　Ctrl+Y', 'arrow-clockwise', '', '', !redo.length],
      ]
        .map((v) => btn(...v))
        .join(''),
      el,
      x,
      y,
    );
  }
  function settings(opener) {
    const locks = new Set(['code', 'name', 'spec', 'unit', 'qty', 'plan']);
    const columns = mainKeys.filter((k) => !['check', 'no'].includes(k))
      .map((k) => ({key:k, defaultLabel:labels[k], locked:locks.has(k)}));
    if (window.WmsFieldSettings?.openAdapter(opener, {
      columns, allowOrder:false, labels:columnLabels,
      current:{order:columns.map((c) => c.key), hidden:[...hidden], options:{frozen, resetWidths:false}},
      defaults:{hidden:['pos','cat'], options:{frozen:true, resetWidths:true}},
      toggles:[{key:'frozen',label:'冻结到物料编码列'},{key:'resetWidths',label:'恢复默认列宽'}],
      returnFocus:() => document.querySelector('[data-a=settings]'),
      apply(next, intent) {
        hidden = new Set(next.hidden);
        columnLabels = next.labels;
        frozen = intent.options.frozen;
        if (intent.options.resetWidths) colWidths = {};
        render();
        layout();
      },
    })) return;
    modal(
      '个人显示设置',
      '<div class="cols">' +
        mainKeys
          .filter((k) => !['check', 'no'].includes(k))
          .map(
            (k) =>
              '<label><input type="checkbox" value="' +
              k +
              '" data-show ' +
              (hidden.has(k) ? '' : 'checked ') +
              (['code', 'name', 'spec', 'unit', 'qty', 'plan'].includes(k) ? 'disabled' : '') +
              '>' +
              esc(columnLabel(k)) +
              '</label>',
          )
          .join('') +
        '</div><label><input type="checkbox" id="freeze" ' +
        (frozen ? 'checked' : '') +
        '>冻结到物料编码列</label><p class="small">拖动表头右边缘调整宽度，双击边缘自动适应列宽。灰色为必显字段。</p>',
      '应用',
      () => {
        hidden = new Set($$('[data-show]:not(:checked)').map((c) => c.value));
        frozen = $('#freeze').checked;
        render();
        layout();
      },
      480,
      null,
      btn('resetWidths', '还原列宽'),
    );
  }
  function action(a, el, e) {
    let [op, k] = a.split(':');
    if (!['setFilter', 'delFilter', 'doSort'].includes(op)) pop.hidden = true;
    switch (op) {
      case 'close':
        return closeModal();
      case 'ok':
        return accept();
      case 'help':
        return help();
      case 'calculate':
        return calculate();
      case 'docs':
        return showDocuments();
      case 'order':
        return orderDialog();
      case 'rebase':
        return modal(
          '核对过期草稿',
          '<p>将以最新生效版为基准，保留本页内容。请在核对变更中逐项检查新增、移除和计划差额，确认之前不会改动生效版。</p>',
          '保留本页并重新核对',
          () => {
            init.stale = false;
            $('#rebase').remove();
            titlebar();
            queue();
            review();
          },
        );
      case 'tab':
        return switchTab(+k);
      case 'save':
        return save();
      case 'scope':
        return scopeDialog();
      case 'cabreport':
        return cabReport();
      case 'actual':
        return modal(
          '为什么实耗显示待核对？',
          '<p>净领 = 已领 − 已退。现场余料和可回收材料还没有核实，因此不能直接把净领量当作实际消耗。本页不生成废料或库存调整单。</p>',
        );
      case 'add':
        return insertRows('below', 1, rowsVisible.at(-1)?.id || state.rows.at(-1)?.id);
      case 'insert':
        return insertDialog();
      case 'remove':
        return removeLines();
      case 'up':
        return moveLine(-1);
      case 'down':
        return moveLine(1);
      case 'copyPrev':
        return duplicateLines(true);
      case 'duplicate':
        return duplicateLines();
      case 'batch':
        return batch();
      case 'more':
        return editMenu(el);
      case 'ack': {
        let ls = targets().filter((r) => r.rep && !r.ack);
        if (!ls.length) throw Error('请选中待核对的重复行');
        return modal(
          '确认重复来源',
          table(
            ['原序', '柜号', '物料', '数量'],
            ls.map((d) => [d.no, d.cab, d.name, d.qty]),
          ) + '<p>确认这些行确实需要独立保留并计入工程汇总。</p>',
          '保留独立来源',
          () => change(() => ls.forEach((x) => (row(x.id).ack = true))),
        );
      }
      case 'clip':
        return navigator.clipboard
          .writeText(copyData())
          .then(() => toast('已复制选区'))
          .catch(() => toast('请在选区按 Ctrl+C'));
      case 'clipPaste':
        return navigator.clipboard
          .readText()
          .then((t) => applyBlock(parseRows(t)))
          .catch((e) => toast(e.message || '请在选区按 Ctrl+V'));
      case 'clearCells':
        return applyBlock(null, true);
      case 'fillD':
        return applyBlock(null, false, 'down');
      case 'fillR':
        return applyBlock(null, false, 'right');
      case 'paste':
        return pasteDialog();
      case 'import':
        return importDialog();
      case 'template':
        return download('来源模板', [xhead], '完整来源');
      case 'export':
        return exportDialog();
      case 'print':
        return printDialog();
      case 'printVer':
        return printDialog(+k);
      case 'printSet':
        $('#printOpts').hidden = !$('#printOpts').hidden;
        return;
      case 'storePref':
        localStorage.setItem(
          key + '-print',
          JSON.stringify(
            Object.fromEntries(['por', 'margin', 'specwidth', 'pad', 'font'].map((k) => [k, $('#' + k).value])),
          ),
        );
        $('#feedback').textContent = '已保存本机版式';
        return;
      case 'settings':
        return settings(el);
      case 'resetWidths':
        colWidths = {};
        render();
        layout();
        return closeModal(false);
      case 'review':
        return review();
      case 'diff':
        return review(state.versions[+k]);
      case 'restore':
        return modal(
          '从 V' + state.versions[+k].number + ' 生成工作稿',
          '<p>将替换当前个人草稿，可撤销。保留所有历史版本。</p>',
          '确认生成',
          () => {
            let v = state.versions[+k];
            change(() => {
              state.scope = v.scope;
              state.rows = copy(v.rows);
            }, false);
            lastPlace = null;
            switchTab(0);
          },
        );
      case 'redo':
      case 'undo':
        return historyStep(op);
      case 'showErr':
        closeModal(false);
      case 'errors':
        if (!calc.errors.length) return toast('当前没有待处理项');
        tab = 0;
        resetView();
        quick = 'err';
        render();
        return;
      case 'next':
        return locate(1);
      case 'prev':
        return locate(hit < 0 ? 0 : -1);
      case 'findOpts':
        return showPop(
          '<div class="block"><label><input id="exact" type="checkbox" ' +
            (precise ? 'checked' : '') +
            '>精确匹配</label><label><input id="allFind" type="checkbox" ' +
            (searchAll ? 'checked' : '') +
            '>在全部明细中查找</label>' +
            btn('findSet', '应用', '', 'primary') +
            '</div>',
          el,
        );
      case 'findSet':
        precise = $('#exact').checked;
        searchAll = $('#allFind').checked;
        hit = -1;
        render();
        return locate(1);
      case 'filter':
        return filterMenu(k || 'name', el);
      case 'setFilter': {
        let f = {
          op: $('#fo').value,
          text: $('#ft').value.trim(),
          end: $('#fe').hidden ? '' : $('#fe').value.trim(),
        };
        if (!f.text && !['blank', 'filled'].includes(f.op)) throw Error('请输入筛选条件');
        if (f.op === 'range' && (!f.end || +f.end < +f.text)) throw Error('请输入正确范围');
        colFilters[$('#fk').value] = f;
        hit = -1;
        grid.scrollTop = 0;
        render();
        return;
      }
      case 'delFilter':
        k = $('#fk').value;
      case 'cancelFilter':
        delete colFilters[k];
        hit = -1;
        render();
        return;
      case 'sortKey':
        if (e.ctrlKey && rowsVisible.length) {
          anchor = { id: rowsVisible[0].id, k };
          extent = { id: rowsVisible.at(-1).id, k };
          highlight();
          return;
        }
        return sorting(k, e.shiftKey);
      case 'sort':
        return showPop(
          '<div class="block"><b>依次添加排序条件</b><select id="sk">' +
            options(columns.slice(1).map((x) => [x, columnLabel(x)])) +
            '</select><select id="sd">' +
            options([
              [1, '升序'],
              [-1, '降序'],
            ]) +
            '</select>' +
            btn('doSort', '添加排序', '', 'primary') +
            btn('unsort', '恢复原序') +
            '</div>',
          el,
        );
      case 'doSort': {
        let key = $('#sk').value;
        sorts = sorts.filter((s) => s.k !== key);
        sorts.push({ k: key, dir: +$('#sd').value });
        render();
        return;
      }
      case 'unsort':
        sorts = k ? sorts.filter((s) => s.k !== k) : [];
        render();
        return;
      case 'clear':
        resetView();
        grid.scrollTop = 0;
        render();
        return;
      case 'full':
        full = !full;
        $('#app').classList.toggle('focus', full);
        render();
        return;
    }
  }
  function attempt(f) {
    try {
      return f();
    } catch (e) {
      err(e.message);
    }
  }
  let drag = null,
    resizing = null,
    mouseShift = false;
  (window.WmsSheet?.events(document) || document).addEventListener('pointerdown', (e) => {
    if (!pop.contains(e.target)) pop.hidden = true;
    if (edit && !edit.input.contains(e.target) && !suggest.contains(e.target)) {
      const btn = e.target.closest('[data-a]'),
        td = e.target.closest('#data td'),
        mark = td && [td.parentNode.dataset.id, td.dataset.k];
      let changed = edit.input.value !== String(row(edit.id)?.[edit.k]);
      if (!finish()) {
        e.preventDefault();
        return;
      }
      if (changed && btn && !btn.isConnected) {
        e.preventDefault();
        let a = btn.dataset.a;
        attempt(() => action(a, document.querySelector('[data-a="' + a + '"]') || btn, e));
        return;
      }
      if (mark && !td.isConnected) {
        let [id, k] = mark;
        if (e.button === 0 && cell(id, k)) {
          e.preventDefault();
          if (k === 'check') toggle(id);
          else if (editables.includes(k)) begin(id, k);
          else focusCell(id, k);
        }
        return;
      }
    }
    if (e.target.matches('.sizer')) {
      let th = e.target.parentNode;
      resizing = { k: th.dataset.k, start: e.clientX, w: th.offsetWidth };
      e.preventDefault();
      return;
    }
    let td = e.target.closest('#data td');
    if (!td || e.button !== 0 || e.target.closest('input,select,[data-group]')) return;
    let id = td.parentNode.dataset.id,
      k = td.dataset.k;
    if (['no', 'check'].includes(k) || e.ctrlKey) {
      toggle(id, e.shiftKey);
      e.preventDefault();
      return;
    }
    e.preventDefault();
    grid.focus({ preventScroll: true });
    let point = { id, k };
    mouseShift = e.shiftKey;
    if (e.shiftKey && cur) {
      anchor = anchor || cur;
      extent = point;
      highlight();
      return;
    }
    cur = point;
    anchor = extent = null;
    drag = { point, x: e.clientX, y: e.clientY, started: false };
    highlight();
  });
  function toggle(id, shift = false) {
    let s = new Set(chosen);
    if (shift && cur) {
      let i = rowsVisible.findIndex((x) => x.id === cur.id),
        j = rowsVisible.findIndex((x) => x.id === id);
      rowsVisible.slice(Math.min(i, j), Math.max(i, j) + 1).forEach((r) => s.add(r.id));
    } else {
      s.has(id) ? s.delete(id) : s.add(id);
      cur = { id, k: 'code' };
    }
    anchor = extent = null;
    selectRows(s);
    grid.focus({ preventScroll: true });
  }
  (window.WmsSheet?.events(document) || document).addEventListener('pointermove', (e) => {
    if (resizing) {
      colWidths[resizing.k] = Math.max(58, resizing.w + e.clientX - resizing.start);
      let c = $$('#data col')[columns.indexOf(resizing.k)];
      if (c) c.style.width = colWidths[resizing.k] + 'px';
      return;
    }
    if (!drag || !(e.buttons & 1)) return;
    let td = e.target.closest('#data td');
    if (!td || ['check', 'no'].includes(td.dataset.k)) return;
    if (Math.abs(e.clientX - drag.x) + Math.abs(e.clientY - drag.y) < 6) return;
    drag.started = true;
    anchor = drag.point;
    extent = { id: td.parentNode.dataset.id, k: td.dataset.k };
    highlight();
  });
  (window.WmsSheet?.events(document) || document).addEventListener('pointerup', (e) => {
    if (resizing) {
      let s = resizing;
      resizing = null;
      if (Math.abs(s.start - e.clientX) > 2) {
        paint();
        layout();
      }
      return;
    }
    let d = drag;
    drag = null;
    if (!d || d.started || e.button !== 0 || !e.target.closest('#data td')) return;
    let { id, k } = d.point;
    if (tab && k === 'code') viewGroup(rowsVisible.find((d) => d.id === id).code, tab === 1 ? calc : baseCalc);
    else if (!tab) begin(id, k);
  });
  grid.ondblclick = (e) => {
    if (e.target.matches('.sizer')) {
      let k = e.target.parentNode.dataset.k;
      colWidths[k] = Math.min(
        450,
        Math.max(75, ...rowsVisible.map((d) => String(d[k] ?? '').length * 13 + 25), columnLabel(k).length * 15 + 32),
      );
      paint();
      layout();
    }
  };
  grid.oncontextmenu = (e) => {
    let td = e.target.closest('td');
    if (tab || !td || e.target.closest('input,select')) return;
    e.preventDefault();
    let id = td.parentNode.dataset.id;
    if (!region() && !chosen.has(id)) focusCell(id, td.dataset.k);
    editMenu(null, e.clientX, e.clientY);
  };
  grid.onscroll = () => {
    pop.hidden = true;
    if (edit?.k === 'code') picker?.hide();
  };
  (window.WmsSheet?.events(document) || document).addEventListener('click', (e) => {
    let a = e.target.closest('[data-a]');
    if (a) {
      attempt(() => action(a.dataset.a, a, e));
      return;
    }
    if (e.target.closest('[data-group]')) {
      let d = calc.details.get(e.target.closest('tr').dataset.id);
      viewGroup(d.code);
    }
  });
  (window.WmsSheet?.events(document) || document).addEventListener('change', (e) => {
    let t = e.target;
    if (['warehouse', 'due'].includes(t.id)) {
      warehouse = $('#warehouse').value;
      due = $('#due').value;
      requestNo++;
      measured = '';
      balances.clear();
      quick = '';
      render();
      return;
    }
    if (t.id === 'selAll') selectRows(t.checked ? rowsVisible.map((x) => x.id) : []);
    if (t.dataset.check) toggle(t.dataset.check, e.shiftKey);
    if (t.id === 'cab' || t.id === 'quick') {
      if (t.id === 'cab') cab = t.value;
      else quick = t.value;
      hit = -1;
      grid.scrollTop = 0;
      render();
      layout();
    }
  });
  (window.WmsSheet?.events(document) || document).addEventListener('input', (e) => {
    if (e.target.id === 'find') {
      search = e.target.value;
      hit = -1;
      model();
      paint();
      if (hits.length && !searchAll) locate(1);
    }
  });
  (window.WmsSheet?.events(document) || document).addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229 || e.defaultPrevented) return;
    let k = e.key.toLowerCase(),
      ctrl = e.ctrlKey || e.metaKey;
    if (dlg.open) return;
    if (window.WmsFieldSettings?.isOpen()) {
      if (ctrl && ['s', 'p', 'f'].includes(k)) e.preventDefault();
      return;
    }
    if (k === 'escape') {
      pop.hidden = true;
      if (edit) {
        cancelEdit();
        grid.focus({ preventScroll: true });
      } else if (full) action('full');
      return;
    }
    if (ctrl && ['s', 'p', 'f'].includes(k)) {
      e.preventDefault();
      if (edit && !finish()) return;
      if (k === 's') return save();
      if (k === 'p') return printDialog();
      if (tab === 6) switchTab(0);
      $('#find').select();
      return;
    }
    if (edit) {
      if (['enter', 'tab'].includes(k)) {
        e.preventDefault();
        attempt(() => finish(k === 'enter' ? 'enter' : e.shiftKey ? 'prev' : 'next'));
      }
      return;
    }
    if (e.target.id === 'find' && k === 'enter') {
      e.preventDefault();
      locate(e.shiftKey ? -1 : 1);
      return;
    }
    if (e.target.closest('input,textarea,select') || !pop.hidden || tab === 6) return;
    if (ctrl) {
      let op = { z: 'undo', y: 'redo', d: 'fillD', r: 'fillR' }[k];
      if (k === 'a') {
        e.preventDefault();
        selectRows(rowsVisible.map((x) => x.id));
        return;
      }
      if (op && !tab) {
        e.preventDefault();
        attempt(() => action(op));
      }
      return;
    }
    if (!cur || !grid.contains(document.activeElement)) return;
    let delta = { arrowup: [0, -1], arrowdown: [0, 1], arrowleft: [-1, 0], arrowright: [1, 0] }[k];
    if (delta) {
      e.preventDefault();
      move(...delta);
      return;
    }
    if (tab) return;
    if (k === 'tab') {
      e.preventDefault();
      move(e.shiftKey ? -1 : 1, 0, true);
    }
    if (k === 'delete') {
      e.preventDefault();
      attempt(() => applyBlock(null, true));
    }
    if (['enter', 'f2'].includes(k) || (e.key.length === 1 && !e.altKey)) {
      e.preventDefault();
      begin(cur.id, cur.k, e.key.length === 1 ? e.key : undefined);
    }
  });
  dlg.oncancel = (e) => {
    e.preventDefault();
    closeModal();
  };
  (window.WmsSheet?.events(document) || document).addEventListener('paste', (e) => {
    if (dlg.open || tab || !cur || (!edit && e.target.closest('input,textarea,select'))) return;
    let text = e.clipboardData.getData('text/plain');
    if (edit && !/[\n\t]/.test(text)) return;
    e.preventDefault();
    cancelEdit();
    attempt(() => applyBlock(parseRows(text)));
  });
  for (let type of ['copy', 'cut'])
    (window.WmsSheet?.events(document) || document).addEventListener(type, (e) => {
      if (dlg.open || edit || !cur || e.target.closest('input,textarea,select') || tab === 6) return;
      e.preventDefault();
      e.clipboardData.setData('text/plain', copyData());
      if (type === 'cut' && !tab) attempt(() => applyBlock(null, true, '', true));
    });
  window.WmsLookupGuard = {
    busy: () => !!(inFlight || publishing),
    dirty: () => !!(dirty || edit || (dlg.open && $('#dupChoice'))),
  };
  window.WmsSheet?.signal.addEventListener('abort', () => {
    clearTimeout(saveTimer);
    clearTimeout(toast.timer);
    $('#printStyle')?.remove();
    $('#cablist')?.remove();
  }, {once:true});
  (window.WmsSheet?.events(window) || window).addEventListener('resize', () => {
    if (!edit && !dlg.open) paint();
  });
  document.body.insertAdjacentHTML('beforeend', '<datalist id="cablist">' + options(cabinets) + '</datalist>');
  const saved = init.draft?.cursor;
  if (saved && row(saved.id) && mainKeys.includes(saved.k)) {
    cab = cap().includes(saved.cab) ? saved.cab : '';
    cur = { id: saved.id, k: saved.k };
  }
  render();
  ready = true;
  if (saved && cur) focusCell(cur.id, cur.k, false);
  if (init.stale) {
    $('#sync').innerHTML =
      '<button id="rebase" class="danger" data-a="rebase">生效版已变更 · 先核对旧草稿</button>';
  } else $('#sync').textContent = init.draft ? '已恢复个人草稿' : '';
})();
