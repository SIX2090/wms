(function(global) {
    'use strict';

    var shell = document.getElementById('mobileRequisitionShell');
    if (!shell || shell.dataset.bound === '1') return;
    if (!global.WMS || !global.WMS.api) {
        var feedback = document.getElementById('reqScanFeedback');
        feedback.hidden = false;
        feedback.textContent = '领料功能加载失败，请刷新页面重试。';
        return;
    }
    shell.dataset.bound = '1';

    var locationEnabled = shell.dataset.locationEnabled === '1';
    var initialReqNo = (shell.dataset.initialReqNo || '').trim();
    var initialWoNo = (shell.dataset.initialWoNo || '').trim();
    var initialReqId = Number(shell.dataset.initialReqId || 0);
    var initialWoId = Number(shell.dataset.initialWoId || 0);
    var initialTab = (shell.dataset.initialTab || 'pending').trim();

    var scanInput = document.getElementById('reqScanInput');
    var scanCameraBtn = document.getElementById('reqScanCameraBtn');
    var scanResolveBtn = document.getElementById('reqScanResolveBtn');
    var scanFeedback = document.getElementById('reqScanFeedback');
    var barcodeModal = document.getElementById('reqBarcodeModal');
    var barcodeVideo = document.getElementById('reqBarcodeVideo');
    var closeCameraBtn = document.getElementById('reqCloseCameraBtn');
    var closeCameraBackdrop = document.getElementById('reqCloseCameraBackdrop');

    var tabBtnPending = document.getElementById('tabBtnPending');
    var tabBtnWorkOrders = document.getElementById('tabBtnWorkOrders');
    var tabBadgePending = document.getElementById('tabBadgePending');
    var tabBadgeWorkOrders = document.getElementById('tabBadgeWorkOrders');
    var warehouseFilter = document.getElementById('reqWarehouseFilter');
    var searchFilter = document.getElementById('reqSearchFilter');
    var refreshBtn = document.getElementById('reqRefreshBtn');

    var pendingListContainer = document.getElementById('pendingListContainer');
    var workOrderListContainer = document.getElementById('workOrderListContainer');

    var detailPanel = document.getElementById('reqDetailPanel');
    var detailReqNo = document.getElementById('detailReqNo');
    var detailReqStatus = document.getElementById('detailReqStatus');
    var detailKindBadge = document.getElementById('detailKindBadge');
    var detailReqMeta = document.getElementById('detailReqMeta');
    var detailVerifySummary = document.getElementById('detailVerifySummary');
    var detailLocationInput = document.getElementById('detailLocationInput');
    var detailLocationOptions = document.getElementById('detailLocationOptions');
    var detailOverReasonInput = document.getElementById('detailOverReasonInput');
    var detailLinesList = document.getElementById('detailLinesList');
    var detailCompleteBtn = document.getElementById('detailCompleteBtn');
    var detailBackBtn = document.getElementById('detailBackBtn');

    var woPushPanel = document.getElementById('woPushPanel');
    var woPushNo = document.getElementById('woPushNo');
    var woPushStatus = document.getElementById('woPushStatus');
    var woPushMeta = document.getElementById('woPushMeta');
    var woExistingPendingBox = document.getElementById('woExistingPendingBox');
    var woPushKindSelect = document.getElementById('woPushKindSelect');
    var woPushPickerInput = document.getElementById('woPushPickerInput');
    var woPushLocationInput = document.getElementById('woPushLocationInput');
    var woPushOverReasonInput = document.getElementById('woPushOverReasonInput');
    var woPushLinesList = document.getElementById('woPushLinesList');
    var woCreateDraftBtn = document.getElementById('woCreateDraftBtn');
    var woQuickCompleteBtn = document.getElementById('woQuickCompleteBtn');
    var woPushBackBtn = document.getElementById('woPushBackBtn');

    var unscannedModal = document.getElementById('reqUnscannedModal');
    var unscannedModalMsg = document.getElementById('reqUnscannedModalMsg');
    var unscannedCancelBtn = document.getElementById('reqUnscannedCancelBtn');
    var unscannedConfirmBtn = document.getElementById('reqUnscannedConfirmBtn');

    var activeTab = initialTab === 'work_orders' ? 'work_orders' : 'pending';
    var taskState = { pending_requisitions: [], work_orders: [] };
    var activeReq = null;
    var activeWo = null;
    var zxingReader = null;
    var activeActionKey = '';
    var pendingCompletePayload = null;
    var browseVersion = 0, modified = false, opening = false, resolving = 0, posting = false;
    var editVersion = 0;
    function markModified() {
        modified = true;
        ++editVersion;
    }
    var prev = document.getElementById('reqPrev');
    var next = document.getElementById('reqNext');
    var find = document.getElementById('reqFind');
    var findNo = document.getElementById('reqFindNo');
    var discardDialog = document.getElementById('reqDiscard');

    function taskRows() {
        if (!activeReq || activeReq.status !== 'pending' || !activeReq.warehouse) return [];
        return (taskState.pending_requisitions || []).filter(function(row) {
            return row.warehouse === activeReq.warehouse;
        });
    }
    function updateBrowse() {
        if (!prev) return;
        var rows = taskRows();
        var i = rows.findIndex(function(row) { return row.id === activeReq.id; });
        var busy = posting || opening || resolving || pendingCompletePayload || i < 0;
        prev.disabled = !!busy || i === 0;
        next.disabled = !!busy || i === rows.length - 1;
        find.disabled = !!busy;
        document.getElementById('reqPosition').textContent = i < 0 ? '当前任务外' : (i + 1) + ' / ' + rows.length;
    }
    function leaveTask(action) {
        if (opening || resolving || posting || pendingCompletePayload) {
            setFeedback('请等待当前操作完成', 'warn');
            return;
        }
        if (discardDialog.open) return;
        if (!modified) return action();
        return confirmDiscard(action);
    }
    function confirmDiscard(action) {
        if (detailPanel.hidden) document.body.appendChild(discardDialog);
        discardDialog.returnValue = 'stay';
        discardDialog.onclose = function() {
            if (discardDialog.returnValue === 'discard') action();
        };
        discardDialog.showModal();
    }
    function browseTask(step) {
        var rows = taskRows();
        var i = rows.findIndex(function(row) { return row.id === activeReq.id; });
        if (i < 0) return;
        var target = step ? rows[i + step] : rows.find(function(row) {
            return row.req_no && row.req_no.toUpperCase() === findNo.value.trim().toUpperCase();
        });
        if (!target) return setFeedback('当前仓库的待领料任务中未找到该单号', 'warn');
        if (target.id !== activeReq.id) loadRequisitionDetail(target.id, target);
    }

    function newIdempotencyKey(prefix) {
        if (global.crypto && typeof global.crypto.randomUUID === 'function') {
            return prefix + '_' + global.crypto.randomUUID();
        }
        return prefix + '_' + Date.now() + '_' + Math.random().toString(16).slice(2, 10);
    }

    function fmtQty(v) {
        var n = Number(v || 0);
        if (!Number.isFinite(n)) return '0';
        return Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.?0+$/, '');
    }

    function setFeedback(msg, level) {
        if (!scanFeedback) return;
        if (!msg) {
            scanFeedback.hidden = true;
            scanFeedback.textContent = '';
            scanFeedback.className = 'mreq-feedback';
            return;
        }
        scanFeedback.hidden = false;
        scanFeedback.textContent = msg;
        scanFeedback.className = 'mreq-feedback ' + (level || 'ok');
    }

    function switchTab(tab) {
        activeTab = tab === 'work_orders' ? 'work_orders' : 'pending';
        tabBtnPending.classList.toggle('active', activeTab === 'pending');
        tabBtnPending.setAttribute('aria-selected', activeTab === 'pending' ? 'true' : 'false');
        tabBtnWorkOrders.classList.toggle('active', activeTab === 'work_orders');
        tabBtnWorkOrders.setAttribute('aria-selected', activeTab === 'work_orders' ? 'true' : 'false');
        pendingListContainer.hidden = activeTab !== 'pending';
        workOrderListContainer.hidden = activeTab !== 'work_orders';
    }

    function closePanels() {
        ++browseVersion;
        modified = false;
        pendingCompletePayload = null;
        activeReq = null;
        activeWo = null;
        detailPanel.hidden = true;
        woPushPanel.hidden = true;
    }

    function renderTaskLists() {
        var pending = taskState.pending_requisitions || [];
        var workOrders = taskState.work_orders || [];
        tabBadgePending.textContent = String(pending.length);
        tabBadgeWorkOrders.textContent = String(workOrders.length);

        pendingListContainer.innerHTML = '';
        if (!pending.length) {
            var emptyReq = document.createElement('div');
            emptyReq.className = 'mreq-empty';
            emptyReq.textContent = '暂无待发工单领料草稿，可切换到「按工单领料」快速下推。';
            pendingListContainer.appendChild(emptyReq);
        } else {
            pending.forEach(function(item) {
                var card = document.createElement('div');
                card.className = 'mreq-card';

                var head = document.createElement('div');
                head.className = 'mreq-card-head';
                var title = document.createElement('span');
                title.className = 'mreq-card-title';
                title.textContent = item.req_no;
                head.appendChild(title);

                var badge = document.createElement('span');
                badge.className = item.requisition_kind === 'supplement' ? 'mreq-pill mreq-pill-warn' : 'mreq-pill';
                badge.textContent = item.requisition_kind === 'supplement' ? '超领/补料' : '待发领料';
                head.appendChild(badge);
                card.appendChild(head);

                var meta = document.createElement('div');
                meta.className = 'mreq-card-meta';
                var parts = [
                    '仓库：' + (item.warehouse || '未指定'),
                    item.work_order_no ? ('工单：' + item.work_order_no) : '工单：手工',
                    item.finished_material_name ? ('成品：' + item.finished_material_name) : '',
                    '明细：' + item.item_count + ' 项 / 共 ' + fmtQty(item.total_quantity)
                ].filter(Boolean);
                meta.textContent = parts.join(' ｜ ');
                card.appendChild(meta);

                if (item.summary_text) {
                    var sum = document.createElement('div');
                    sum.className = 'mreq-card-summary';
                    sum.textContent = item.summary_text;
                    card.appendChild(sum);
                }

                var btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'btn btn-primary btn-sm w-100';
                btn.textContent = '进入扫码核料与过账';
                btn.addEventListener('click', function() {
                    loadRequisitionDetail(item.id);
                });
                card.appendChild(btn);
                pendingListContainer.appendChild(card);
            });
        }

        workOrderListContainer.innerHTML = '';
        if (!workOrders.length) {
            var emptyWo = document.createElement('div');
            emptyWo.className = 'mreq-empty';
            emptyWo.textContent = '暂无已下达或生产中的工单。';
            workOrderListContainer.appendChild(emptyWo);
        } else {
            workOrders.forEach(function(wo) {
                var card = document.createElement('div');
                card.className = 'mreq-card wo-card';

                var head = document.createElement('div');
                head.className = 'mreq-card-head';
                var title = document.createElement('span');
                title.className = 'mreq-card-title';
                title.textContent = wo.work_order_no;
                head.appendChild(title);

                var badge = document.createElement('span');
                badge.className = 'mreq-pill';
                badge.textContent = wo.status_label || wo.status;
                head.appendChild(badge);
                card.appendChild(head);

                var meta = document.createElement('div');
                meta.className = 'mreq-card-meta';
                meta.textContent = [
                    '成品：' + (wo.material_code || '') + ' ' + (wo.material_name || ''),
                    '发料仓：' + (wo.issue_warehouse || '-'),
                    '计划量：' + fmtQty(wo.planned_quantity),
                    '齐套率：' + fmtQty(wo.material_issue_rate) + '%'
                ].join(' ｜ ');
                card.appendChild(meta);

                var sum = document.createElement('div');
                sum.className = 'mreq-card-summary';
                if (wo.pending_req_count > 0) {
                    sum.textContent = '已有待发草稿：' + (wo.pending_req_nos || []).join('、');
                } else if (wo.remaining_line_count > 0) {
                    sum.textContent = '尚有 ' + wo.remaining_line_count + ' 项待领用料，点击可下推或直发过账。';
                } else {
                    sum.textContent = '计划用料已全额领齐/已占用，如需超额请选「超领/补料」。';
                }
                card.appendChild(sum);

                var btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'btn btn-outline-primary btn-sm w-100';
                btn.textContent = '打开工单领料操作';
                btn.addEventListener('click', function() {
                    openWorkOrderByCode(wo.work_order_no);
                });
                card.appendChild(btn);
                workOrderListContainer.appendChild(card);
            });
        }
    }

    var taskSequence = 0;
    function loadTasks() {
        var sequence = ++taskSequence;
        taskState = {pending_requisitions: [], work_orders: []};
        updateBrowse();
        pendingListContainer.textContent = workOrderListContainer.textContent = '正在加载领料任务…';
        tabBadgePending.textContent = tabBadgeWorkOrders.textContent = '…';
        var q = (searchFilter.value || '').trim();
        var wh = (warehouseFilter.value || '').trim();
        return global.WMS.api.get('/mobile/api/requisition/tasks', {
            query: { q: q, warehouse: wh }
        }).then(function(data) {
            if (sequence !== taskSequence) return;
            taskState = data || { pending_requisitions: [], work_orders: [] };
            renderTaskLists();
            updateBrowse();
            return taskState;
        }).catch(function(err) {
            if (sequence !== taskSequence) return;
            tabBadgePending.textContent = tabBadgeWorkOrders.textContent = '-';
            pendingListContainer.textContent = workOrderListContainer.textContent =
                (err && err.message) || '加载领料任务失败，请点击刷新重试。';
        });
    }

    function checkAnyLineOverQuota() {
        if (!activeReq || !activeReq.work_order_id) {
            return activeReq && activeReq.requisition_kind === 'supplement';
        }
        var lines = activeReq.items || [];
        return lines.some(function(ln) {
            var q = Number(ln.edited_qty !== undefined ? ln.edited_qty : ln.quantity);
            if (!ln.in_bom) return true;
            return q > Number(ln.wo_remaining_quota || 0) + 1e-6;
        });
    }

    function updateDetailVerifySummary() {
        if (!activeReq) return;
        var lines = activeReq.items || [];
        var total = lines.length;
        var verified = 0;
        var full = 0;
        lines.forEach(function(ln) {
            var target = Number(ln.edited_qty !== undefined ? ln.edited_qty : ln.quantity);
            var scanned = Number(ln.scanned_qty || 0);
            if (scanned > 1e-6) verified += 1;
            if (target > 1e-6 && scanned + 1e-6 >= target) full += 1;
        });
        detailVerifySummary.textContent = '核料进度：已扫码命中 ' + verified + '/' + total + ' 项（全核齐 ' + full + ' 项）。扫物料条码自动+1，未全扫亦可二次确认放行。';

        var needsOver = checkAnyLineOverQuota() || activeReq.requisition_kind === 'supplement';
        detailOverReasonInput.classList.toggle('mreq-over-required', needsOver && !(detailOverReasonInput.value || '').trim());
        detailKindBadge.hidden = !needsOver;
    }

    function renderRequisitionDetail() {
        modified = false;
        if (findNo) findNo.value = '';
        updateBrowse();
        if (!activeReq) return;
        woPushPanel.hidden = true;
        detailPanel.hidden = false;
        activeActionKey = newIdempotencyKey('mreq_comp_' + activeReq.id);

        detailReqNo.textContent = activeReq.req_no;
        var isCompleted = activeReq.status === 'completed';
        detailReqStatus.textContent = isCompleted ? '已完成' : (activeReq.status === 'pending' ? '待领料草稿' : activeReq.status);
        detailReqStatus.className = isCompleted ? 'mreq-pill mreq-pill-done' : 'mreq-pill';
        detailReqMeta.textContent = [
            '仓库：' + (activeReq.warehouse || '-'),
            activeReq.work_order_no ? ('工单：' + activeReq.work_order_no) : '工单：手工',
            activeReq.finished_material_name ? ('成品：' + activeReq.finished_material_name) : ''
        ].filter(Boolean).join(' ｜ ');

        detailLocationInput.value = activeReq.location || '';
        detailLocationOptions.innerHTML = '';
        (activeReq.warehouse_locations || []).forEach(function(loc) {
            var opt = document.createElement('option');
            opt.value = loc;
            detailLocationOptions.appendChild(opt);
        });
        detailOverReasonInput.value = activeReq.over_issue_reason || '';
        detailLocationInput.disabled = isCompleted;
        detailOverReasonInput.disabled = isCompleted;
        detailCompleteBtn.disabled = isCompleted;
        detailCompleteBtn.hidden = isCompleted;

        detailLinesList.innerHTML = '';
        (activeReq.items || []).forEach(function(ln) {
            if (ln.edited_qty === undefined) {
                ln.edited_qty = ln.quantity;
            }
            var scanned = Number(ln.scanned_qty || 0);
            var target = Number(ln.edited_qty);
            var row = document.createElement('div');
            row.className = 'mreq-line-row';
            if (scanned > target + 1e-6) {
                row.classList.add('scanned-over');
            } else if (scanned > 1e-6) {
                row.classList.add('scanned-hit');
            }

            var top = document.createElement('div');
            top.className = 'mreq-line-top';
            var titleWrap = document.createElement('div');
            var title = document.createElement('div');
            title.className = 'mreq-line-title';
            title.textContent = (ln.material_code || '') + ' ' + (ln.material_name || '');
            var sub = document.createElement('div');
            sub.className = 'mreq-line-sub';
            var subParts = [
                ln.material_spec ? ('规格：' + ln.material_spec) : '',
                '本仓库存：' + fmtQty(ln.warehouse_stock) + (ln.unit_name || ''),
                activeReq.work_order_id ? ('可标准领余量：' + fmtQty(ln.wo_remaining_quota)) : ''
            ].filter(Boolean);
            sub.textContent = subParts.join(' ｜ ');
            titleWrap.appendChild(title);
            titleWrap.appendChild(sub);

            var scanBadge = document.createElement('span');
            scanBadge.className = scanned > 1e-6 ? 'mreq-pill mreq-pill-done' : 'mreq-pill';
            scanBadge.textContent = '已核 ' + fmtQty(scanned) + ' / ' + fmtQty(target) + ' ' + (ln.unit_name || '');
            top.appendChild(titleWrap);
            top.appendChild(scanBadge);
            row.appendChild(top);

            var ctrl = document.createElement('div');
            ctrl.className = 'mreq-line-controls';

            var plusBtn = document.createElement('button');
            plusBtn.type = 'button';
            plusBtn.className = 'btn btn-sm btn-outline-success';
            plusBtn.textContent = '+1 核料';
            plusBtn.disabled = isCompleted;
            plusBtn.addEventListener('click', function() {
                ln.scanned_qty = Number(ln.scanned_qty || 0) + 1;
                updateScanLine(ln);
            });
            ctrl.appendChild(plusBtn);

            var qtyGroup = document.createElement('div');
            qtyGroup.className = 'mreq-qty-group';
            var lbl = document.createElement('span');
            lbl.className = 'small text-muted';
            lbl.textContent = '实发：';
            var qtyInput = document.createElement('input');
            qtyInput.type = 'number';
            qtyInput.step = '0.01';
            qtyInput.min = '0.01';
            qtyInput.className = 'form-control form-control-sm mreq-qty-input';
            qtyInput.value = String(target);
            qtyInput.disabled = isCompleted;
            qtyInput.addEventListener('input', function() {
                ln.edited_qty = qtyInput.value;
                updateScanLine(ln);
            });
            qtyGroup.appendChild(lbl);
            qtyGroup.appendChild(qtyInput);
            ctrl.appendChild(qtyGroup);

            row.appendChild(ctrl);
            detailLinesList.appendChild(row);
        });

        updateDetailVerifySummary();
        detailPanel.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    function updateScanLine(line) {
        markModified();
        var row = detailLinesList.children[activeReq.items.indexOf(line)];
        var scanned = Number(line.scanned_qty || 0);
        var target = Number(line.edited_qty);
        var over = scanned > target + 1e-6;
        row.classList.toggle('scanned-over', over);
        row.classList.toggle('scanned-hit', !over && scanned > 1e-6);
        var badge = row.querySelector('.mreq-pill');
        badge.classList.toggle('mreq-pill-done', scanned > 1e-6);
        badge.textContent = '已核 ' + fmtQty(scanned) + ' / ' + (line.edited_qty || '—') + ' ' + (line.unit_name || '');
        updateDetailVerifySummary();
    }

    // An earlier discard decision never covers input made while the request was pending.
    async function openTask(request, apply, fallback) {
        var version = ++browseVersion;
        var edits = editVersion;
        opening = true;
        updateBrowse();
        try {
            var result = await request();
            if (version !== browseVersion) return;
            function switchTask() {
                if (version === browseVersion) apply(result);
            }
            if (edits !== editVersion) confirmDiscard(switchTask);
            else switchTask();
        } catch (err) {
            if (version === browseVersion) setFeedback((err && err.message) || fallback, 'err');
        } finally {
            opening = false;
            updateBrowse();
        }
    }

    function loadRequisitionDetail(reqId, expected, reload) {
        function open() {
            var scope = taskSequence;
            return openTask(function() {
                return global.WMS.api.get('/mobile/api/requisition/' + reqId);
            }, function(data) {
                if (!data || Number(data.id) !== Number(reqId) || (expected &&
                    (scope !== taskSequence || data.warehouse !== expected.warehouse ||
                     data.req_no !== expected.req_no || data.status !== 'pending'))) {
                    setFeedback('任务已变化，请刷新后再试', 'warn');
                    return;
                }
                activeWo = null;
                activeReq = data;
                renderRequisitionDetail();
            }, '加载领料单详情失败');
        }
        return reload ? open() : leaveTask(open);
    }

    function renderWorkOrderPushPanel() {
        modified = false;
        if (!activeWo) return;
        detailPanel.hidden = true;
        woPushPanel.hidden = false;
        activeActionKey = newIdempotencyKey('mreq_wo_' + activeWo.id);

        woPushNo.textContent = activeWo.work_order_no;
        woPushStatus.textContent = activeWo.status_label || activeWo.status;
        woPushMeta.textContent = [
            '成品：' + (activeWo.material_code || '') + ' ' + (activeWo.material_name || ''),
            '发料仓：' + (activeWo.issue_warehouse || '-'),
            '计划：' + fmtQty(activeWo.planned_quantity)
        ].join(' ｜ ');

        var pendings = activeWo.pending_requisitions || [];
        if (pendings.length) {
            woExistingPendingBox.hidden = false;
            woExistingPendingBox.innerHTML = '';
            var info = document.createElement('div');
            info.textContent = '该工单已有待发领料草稿，可直接点开核对过账：';
            woExistingPendingBox.appendChild(info);
            pendings.forEach(function(pr) {
                var linkBtn = document.createElement('button');
                linkBtn.type = 'button';
                linkBtn.className = 'btn btn-sm btn-warning mt-1 me-2';
                linkBtn.textContent = '打开 ' + pr.req_no;
                linkBtn.addEventListener('click', function() {
                    loadRequisitionDetail(pr.id);
                });
                woExistingPendingBox.appendChild(linkBtn);
            });
        } else {
            woExistingPendingBox.hidden = true;
            woExistingPendingBox.innerHTML = '';
        }

        var defaultHasRemaining = (activeWo.lines || []).some(function(ln) {
            return Number(ln.remaining_to_issue || 0) > 1e-6;
        });
        woPushKindSelect.value = defaultHasRemaining ? 'standard' : 'supplement';

        woPushLinesList.innerHTML = '';
        (activeWo.lines || []).forEach(function(ln) {
            if (ln.push_qty === undefined) {
                ln.push_qty = Number(ln.remaining_to_issue || 0) > 0 ? ln.remaining_to_issue : 0;
            }
            var row = document.createElement('div');
            row.className = 'mreq-line-row';
            var top = document.createElement('div');
            top.className = 'mreq-line-top';
            var titleWrap = document.createElement('div');
            var title = document.createElement('div');
            title.className = 'mreq-line-title';
            title.textContent = (ln.material_code || '') + ' ' + (ln.material_name || '');
            var sub = document.createElement('div');
            sub.className = 'mreq-line-sub';
            sub.textContent = [
                '计划 ' + fmtQty(ln.planned_qty),
                '待领 ' + fmtQty(ln.remaining_to_issue),
                '本仓库存 ' + fmtQty(ln.warehouse_stock) + (ln.unit || '')
            ].join(' ｜ ');
            titleWrap.appendChild(title);
            titleWrap.appendChild(sub);

            var qtyInput = document.createElement('input');
            qtyInput.type = 'number';
            qtyInput.step = '0.01';
            qtyInput.min = '0';
            qtyInput.className = 'form-control form-control-sm mreq-qty-input';
            qtyInput.value = fmtQty(ln.push_qty);
            qtyInput.addEventListener('input', function() {
                var val = Number(qtyInput.value);
                ln.push_qty = Number.isFinite(val) && val > 0 ? val : 0;
            });

            top.appendChild(titleWrap);
            top.appendChild(qtyInput);
            row.appendChild(top);
            woPushLinesList.appendChild(row);
        });

        var canPush = activeWo.status === 'released' || activeWo.status === 'in_progress';
        woCreateDraftBtn.disabled = !canPush;
        woQuickCompleteBtn.disabled = !canPush;
        woPushPanel.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    function openWorkOrderByCode(woNo) {
        return leaveTask(function() {
            var scope = taskSequence;
            return openTask(function() {
                return global.WMS.api.postRaw('/mobile/api/requisition/resolve_scan', { code: woNo });
            }, function(res) {
                if (scope !== taskSequence || !res || res.kind !== 'work_order' || !res.data ||
                    res.data.work_order_no?.toUpperCase() !== woNo.toUpperCase()) {
                    setFeedback('工单已变化，请刷新后再试', 'warn');
                    return;
                }
                activeReq = null;
                activeWo = res.data;
                renderWorkOrderPushPanel();
            }, '查询生产工单失败');
        });
    }

    function handleScanCode(rawCode) {
        if (opening || posting || pendingCompletePayload || discardDialog?.open) return;
        var version = browseVersion;
        var code = (rawCode || (scanInput ? scanInput.value : '') || '').trim();
        if (!code) {
            setFeedback('请输入或扫描领料单号、工单号或物料条码', 'warn');
            return;
        }
        ++resolving;
        updateBrowse();
        return global.WMS.api.postRaw('/mobile/api/requisition/resolve_scan', {
            code: code,
            current_req_id: activeReq ? activeReq.id : null
        }).then(function(res) {
            if (version !== browseVersion) return;
            if (!res || !res.kind) {
                setFeedback('未识别到有效结果', 'err');
                return;
            }
            if (res.kind === 'requisition' || res.kind === 'work_order') {
                if (modified || resolving > 1) {
                    setFeedback('请先处理当前单据的输入和扫码记录，再切换任务', 'warn');
                    return;
                }
                ++browseVersion;
            }
            if (res.kind === 'requisition') {
                activeWo = null;
                activeReq = res.data;
                setFeedback('已定位领料单：' + activeReq.req_no, 'ok');
                renderRequisitionDetail();
                return;
            }
            if (res.kind === 'work_order') {
                activeReq = null;
                activeWo = res.data;
                setFeedback('已定位工单：' + activeWo.work_order_no, 'ok');
                renderWorkOrderPushPanel();
                return;
            }
            if (res.kind === 'material') {
                var exact = res.data && res.data.exact;
                var matches = (res.data && res.data.matches) || [];
                if (!exact && matches.length) {
                    exact = matches[0];
                }
                if (!exact) {
                    setFeedback('未找到匹配物料', 'err');
                    return;
                }
                if (!activeReq) {
                    searchFilter.value = exact.code;
                    setFeedback('已按物料编码「' + exact.code + '」过滤待发领料单与在产工单', 'ok');
                    loadTasks();
                    return;
                }
                var hitRows = (activeReq.items || []).filter(function(ln) {
                    return Number(ln.material_id) === Number(exact.id);
                });
                if (!hitRows.length) {
                    setFeedback('警告：物料 ' + exact.code + ' ' + exact.name + ' 不在当前领料单明细中，请检查是否错拿！', 'err');
                    return;
                }
                var targetRow = hitRows[0];
                for (var i = 0; i < hitRows.length; i += 1) {
                    if (Number(hitRows[i].scanned_qty || 0) + 1e-6 < Number(hitRows[i].edited_qty)) {
                        targetRow = hitRows[i];
                        break;
                    }
                }
                targetRow.scanned_qty = Number(targetRow.scanned_qty || 0) + 1;
                var over = targetRow.scanned_qty > Number(targetRow.edited_qty) + 1e-6;
                setFeedback('核料命中：' + exact.code + ' 已核 ' + fmtQty(targetRow.scanned_qty) + (over ? '（提示：已超过计划行数量）' : ''), over ? 'warn' : 'ok');
                updateScanLine(targetRow);
            }
        }).catch(function(err) {
            setFeedback((err && err.message) || '扫码识别失败', 'err');
        }).finally(function() {
            --resolving;
            updateBrowse();
        });
    }

    function submitComplete(confirmUnscanned) {
        if (!activeReq) return;
        if (detailCompleteBtn.disabled || opening || resolving || posting) return;
        var lines = activeReq.items || [];
        var inputs = detailLinesList.querySelectorAll('.mreq-qty-input');
        if (!lines.length || inputs.length !== lines.length) {
            setFeedback('领料明细已变化，请重新打开原单核对', 'err');
            return;
        }
        for (var i = 0; i < inputs.length; i += 1) {
            if (!inputs[i].value || !inputs[i].checkValidity() || !(inputs[i].valueAsNumber > 0)) {
                setFeedback('第 ' + (i + 1) + ' 行实发数量须大于 0，最多两位小数', 'err');
                inputs[i].focus();
                return;
            }
            lines[i].edited_qty = inputs[i].valueAsNumber;
        }
        var unscannedCount = lines.filter(function(ln) {
            return ln.edited_qty > 1e-6 && Number(ln.scanned_qty || 0) <= 1e-6;
        }).length;

        var itemsPayload = lines.map(function(ln) {
            return {
                item_id: ln.id,
                quantity: Number(ln.edited_qty !== undefined ? ln.edited_qty : ln.quantity)
            };
        });
        var payload = {
            revision: activeReq.revision || '',
            location: (detailLocationInput.value || '').trim(),
            over_issue_reason: (detailOverReasonInput.value || '').trim(),
            items: itemsPayload,
            unscanned_count: unscannedCount,
            confirm_unscanned: Boolean(confirmUnscanned)
        };
        if (locationEnabled && !payload.location) {
            setFeedback('已开启库位管理，请填写或选择库位后再过账', 'err');
            detailLocationInput.focus();
            return;
        }
        posting = true;
        detailPanel.inert = true;
        pendingCompletePayload = null;
        updateBrowse();
        detailCompleteBtn.disabled = true;
        global.WMS.api.postRaw('/mobile/api/requisition/' + activeReq.id + '/complete', payload, {
            headers: {
                'X-Idempotency-Key': activeActionKey || newIdempotencyKey('mreq_comp_' + activeReq.id),
                'X-WMS-Document-Revision': activeReq.revision || ''
            }
        }).then(function(res) {
            unscannedModal.hidden = true;
            setFeedback((res && res.msg) || '领料过账成功', 'ok');
            closePanels();
            return loadTasks();
        }).catch(function(err) {
            var code = err && (err.code || (err.data && err.data.code));
            if (code === 'UNSCANNED_CONFIRM_REQUIRED') {
                pendingCompletePayload = true;
                unscannedModalMsg.textContent = (err && err.message) || ('仍有 ' + unscannedCount + ' 项物料尚未扫码核对，是否确认实发无误后继续过账？');
                unscannedModal.hidden = false;
                return;
            }
            if (code === 'DOCUMENT_EDIT_CONFLICT') {
                setFeedback('单据已被他人更新，请重新打开原单核对后再过账', 'warn');
                if (!modified) return loadRequisitionDetail(activeReq.id, null, true);
                return;
            }
            setFeedback((err && err.message) || '过账失败，请核对数量、库存或超领原因', 'err');
        }).finally(function() {
            posting = false;
            detailPanel.inert = false;
            detailCompleteBtn.disabled = activeReq?.status === 'completed';
            updateBrowse();
        });
    }

    function submitWorkOrderPush(autoComplete) {
        if (!activeWo) return;
        var selectedItems = [];
        (activeWo.lines || []).forEach(function(ln) {
            var q = Number(ln.push_qty || 0);
            if (Number.isFinite(q) && q > 0) {
                selectedItems.push({ material_id: ln.material_id, quantity: q });
            }
        });
        if (!selectedItems.length) {
            setFeedback('请至少填写一项大于 0 的领料数量', 'warn');
            return;
        }
        var kind = woPushKindSelect.value || 'standard';
        var reason = (woPushOverReasonInput.value || '').trim();
        var loc = (woPushLocationInput ? woPushLocationInput.value : '').trim();
        if (autoComplete && locationEnabled && !loc) {
            setFeedback('已开启库位管理，一步过账前请先填写库位', 'err');
            if (woPushLocationInput) woPushLocationInput.focus();
            return;
        }
        if (posting || opening || resolving) return;
        posting = true;
        woPushPanel.inert = true;
        woCreateDraftBtn.disabled = true;
        woQuickCompleteBtn.disabled = true;
        var url = autoComplete
            ? '/mobile/api/requisition/quick_pick'
            : '/mobile/api/requisition/from_work_order/' + activeWo.id;
        var body = autoComplete
            ? {
                work_order_id: activeWo.id,
                requisition_kind: kind,
                over_issue_reason: reason,
                picker: (woPushPickerInput.value || '').trim(),
                location: loc,
                auto_complete: true,
                items: selectedItems
            }
            : {
                requisition_kind: kind,
                over_issue_reason: reason,
                picker: (woPushPickerInput.value || '').trim(),
                items: selectedItems
            };
        global.WMS.api.postRaw(url, body, {
            headers: {
                'X-Idempotency-Key': activeActionKey || newIdempotencyKey('mreq_wo_' + activeWo.id)
            }
        }).then(function(res) {
            setFeedback((res && res.msg) || '操作成功', 'ok');
            var data = res && res.data;
            modified = false;
            loadTasks();
            if (!autoComplete && data && data.id) {
                return loadRequisitionDetail(data.id, null, true);
            }
            closePanels();
            return null;
        }).catch(function(err) {
            setFeedback((err && err.message) || '下推领料失败，请检查权限、超领原因或库存', 'err');
        }).finally(function() {
            posting = false;
            woPushPanel.inert = false;
            updateBrowse();
            woCreateDraftBtn.disabled = false;
            woQuickCompleteBtn.disabled = false;
        });
    }

    function stopBarcodeCamera() {
        if (zxingReader) {
            try {
                if (typeof zxingReader.reset === 'function') zxingReader.reset();
            } catch (ignored) {}
            zxingReader = null;
        }
        if (barcodeVideo && barcodeVideo.srcObject) {
            try {
                var tracks = barcodeVideo.srcObject.getTracks ? barcodeVideo.srcObject.getTracks() : [];
                tracks.forEach(function(t) { t.stop(); });
            } catch (ignored) {}
            barcodeVideo.srcObject = null;
        }
        if (barcodeModal) barcodeModal.hidden = true;
    }

    function startBarcodeCamera() {
        if (!global.isSecureContext || !navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
            setFeedback('当前页面非 HTTPS 安全环境或设备不支持摄像头调用，请手工输入条码或使用 WMS App', 'warn');
            return;
        }
        if (!global.ZXing || typeof global.ZXing.BrowserMultiFormatReader !== 'function') {
            setFeedback('扫码组件加载失败，请手工输入或扫码枪录入条码', 'err');
            return;
        }
        barcodeModal.hidden = false;
        try {
            zxingReader = new global.ZXing.BrowserMultiFormatReader();
            zxingReader.decodeFromVideoDevice(null, barcodeVideo, function(result, err) {
                if (result) {
                    var txt = String(result.getText() || '').trim();
                    stopBarcodeCamera();
                    if (txt) {
                        scanInput.value = txt;
                        handleScanCode(txt);
                    }
                }
            });
        } catch (err) {
            stopBarcodeCamera();
            setFeedback('无法打开摄像头：' + ((err && err.message) || '权限受限'), 'err');
        }
    }

    tabBtnPending.addEventListener('click', function() { switchTab('pending'); });
    tabBtnWorkOrders.addEventListener('click', function() { switchTab('work_orders'); });
    var appliedWarehouse = warehouseFilter.value;
    warehouseFilter.addEventListener('change', function() {
        var destination = warehouseFilter.value;
        warehouseFilter.value = appliedWarehouse;
        leaveTask(function() {
            closePanels();
            warehouseFilter.value = destination;
            appliedWarehouse = destination;
            loadTasks();
        });
    });
    searchFilter.addEventListener('input', function() {
        global.clearTimeout(searchFilter._timer);
        searchFilter._timer = global.setTimeout(loadTasks, 260);
    });
    refreshBtn.addEventListener('click', loadTasks);
    scanResolveBtn.addEventListener('click', function() { handleScanCode(); });
    scanInput.addEventListener('keydown', function(ev) {
        if (ev.key === 'Enter') {
            ev.preventDefault();
            handleScanCode();
        }
    });
    scanCameraBtn.addEventListener('click', startBarcodeCamera);
    closeCameraBtn.addEventListener('click', stopBarcodeCamera);
    closeCameraBackdrop.addEventListener('click', stopBarcodeCamera);
    global.addEventListener('pagehide', stopBarcodeCamera);

    if (prev) {
        prev.addEventListener('click', function() { browseTask(-1); });
        next.addEventListener('click', function() { browseTask(1); });
        find.addEventListener('click', function() { browseTask(0); });
        detailPanel.addEventListener('input', function(event) {
            if (event.target !== findNo) markModified();
        });
    }
    detailBackBtn.addEventListener('click', function() {
        leaveTask(function() { closePanels(); loadTasks(); });
    });
    detailOverReasonInput.addEventListener('input', updateDetailVerifySummary);
    detailCompleteBtn.addEventListener('click', function() { submitComplete(false); });
    unscannedCancelBtn.addEventListener('click', function() {
        pendingCompletePayload = null;
        updateBrowse();
        unscannedModal.hidden = true;
    });
    unscannedConfirmBtn.addEventListener('click', function() {
        if (pendingCompletePayload) {
            submitComplete(true);
        }
    });

    woPushPanel.addEventListener('input', markModified);
    woPushBackBtn.addEventListener('click', function() {
        leaveTask(function() { closePanels(); loadTasks(); });
    });
    woCreateDraftBtn.addEventListener('click', function() { submitWorkOrderPush(false); });
    woQuickCompleteBtn.addEventListener('click', function() { submitWorkOrderPush(true); });

    switchTab(activeTab);
    loadTasks().then(function() {
        if (initialReqId > 0) {
            loadRequisitionDetail(initialReqId);
        } else if (initialReqNo) {
            handleScanCode(initialReqNo);
        } else if (initialWoNo) {
            openWorkOrderByCode(initialWoNo);
        }
    });
})(window);
