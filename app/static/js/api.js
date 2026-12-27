/**
 * WMS 统一 HTTP 客户端
 *
 * 解决问题：业务代码直接调 fetch/csrfFetch/$.ajax 各有各的写法，
 * 经常忘记带 CSRF token，或者忘记处理 res.status === 'success' 的判断。
 *
 * 用法：
 *   WMS.api.get('/api/categories')
 *       .then(items => console.log(items))
 *       .catch(err => showToast(err.message, 'danger'));
 *
 *   WMS.api.post('/material/delete', { ids: [1, 2, 3], admin_password: password })
 *       .then(res => showToast('删除成功', 'success'))
 *       .catch(err => showToast(err.message, 'danger'));
 *
 *   WMS.api.put('/material/123', { name: '...' })
 *   WMS.api.delete('/material/123')
 *
 * 特性：
 * - 自动从 <meta name="csrf-token"> 读取 token 并加到 X-CSRFToken 头
 * - 自动 JSON 解析
 * - 自动判断 res.status === 'success'，否则 reject
 * - 自动处理 401/419 会话过期
 * - 统一错误对象：{ status, code, message, data }
 */
(function(global) {
    'use strict';

    if (global.WMS && global.WMS.api) {
        // 防止重复定义
        return;
    }

    // ==================== 内部工具 ====================

    /**
     * 读取 CSRF token（从 meta 标签或隐藏域）
     */
    function getCsrfToken() {
        var meta = document.querySelector('meta[name="csrf-token"]');
        if (meta && meta.content) return meta.content;
        var hidden = document.querySelector('input[name="csrf_token"]');
        return hidden ? hidden.value : '';
    }

    /**
     * 构造请求头
     */
    function buildHeaders(extraHeaders, hasBody) {
        var headers = {
            'X-Requested-With': 'XMLHttpRequest'
        };
        if (hasBody && !(extraHeaders && extraHeaders['Content-Type'])) {
            headers['Content-Type'] = 'application/json';
        }
        if (extraHeaders) {
            for (var k in extraHeaders) {
                if (Object.prototype.hasOwnProperty.call(extraHeaders, k)) {
                    headers[k] = extraHeaders[k];
                }
            }
        }
        // 注入 CSRF token
        var token = getCsrfToken();
        if (token && !headers['X-CSRFToken']) {
            headers['X-CSRFToken'] = token;
        }
        return headers;
    }

    /**
     * 构造请求体
     */
    function buildBody(data) {
        if (data == null) return undefined;
        if (data instanceof FormData) return data;
        return JSON.stringify(data);
    }

    /**
     * 统一错误处理：401/419 会话过期
     */
    function handleSessionExpired() {
        if (global.__wmsSessionExpiredShown) return;
        global.__wmsSessionExpiredShown = true;
        if (global.confirm('登录已过期或会话失效，请重新登录。点击确定跳转到登录页面。')) {
            try { (global.top || global).location.href = '/login'; } catch (_e) { global.location.href = '/login'; }
        } else {
            setTimeout(function() { global.__wmsSessionExpiredShown = false; }, 5000);
        }
    }

    /**
     * 统一请求入口
     */
    // Keep one random request identity per form intent, including transport retries.
    // Explicit edits keep their existing semantics. Unnumbered forms retain a key until success.
    var documentSavePaths = ["/work_order/add", "/bom/add", "/bom/save_table", "/in_order/add", "/out_order/add", "/adjustment/add", "/after_sale_out/add", "/check/save_table", "/check/add", "/transfer/save_table", "/transfer/add", "/purchase_request/add", "/requisition/add", "/requisition/save_table", "/purchase_order/save", "/sales/add", "/subcontract/add", "/subcontract_issue/add", "/subcontract/issue/add", "/subcontract_receive/add", "/subcontract/receive/add", "/opening_stock/save"];
    // These commands create new documents; body IDs identify sources, not edits.
    var documentCommandPaths = [
        /^\/work_order\/[1-9]\d*\/(?:create_finished_in|create_return_in|create_requisition|create_child_work_order)$/,
        /^\/(?:after_sale_out|check|out_order|purchase_order|sales|subcontract|transfer)\/[1-9]\d*\/copy$/,
        /^\/in_order\/[1-9]\d*\/(?:copy|copy_to_out)$/,
        /^\/purchase_order\/[1-9]\d*\/create_in_order$/,
        /^\/purchase_order\/create_in_order_from_selection$/,
        /^\/sales\/create_outbound_from_selection$/,
        /^\/bom\/[1-9]\d*\/create_requisition$/,
        /^\/subcontract\/[1-9]\d*\/(?:issue|receive)$/
    ];
    var pendingDocumentKeys = {};
    function pendingRequestKey(intent) {
        if (!pendingDocumentKeys[intent]) pendingDocumentKeys[intent] = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2) + '-' + Math.random().toString(36).slice(2);
        return pendingDocumentKeys[intent];
    }

    function documentRequestKey(method, url, data) {
        var path = url.split('?')[0];
        var command = documentCommandPaths.some(function(pattern) { return pattern.test(path); });
        if (method !== 'POST' || (!command && (documentSavePaths.indexOf(path) < 0 || !data))) return null;
        // Only intent identification ignores command source IDs. The original body
        // has already been built and is sent unchanged, including FormData and CSRF.
        if (command) data = {};
        if (data instanceof FormData) {
            var formData = data;
            data = {};
            ['id', 'order_id', 'request_id', 'doc_id', 'order_no', 'check_no', 'transfer_no', 'adjustment_no', 'request_no', 'req_no', 'bom_no', 'issue_no', 'receive_no'].forEach(function(name) { data[name] = typeof formData.get === 'function' ? formData.get(name) : null; });
        }
        var header = data.header || {};
        if (Number(data.order_id || data.id || data.request_id || data.doc_id || header.order_id || header.id || header.request_id || header.doc_id) > 0) return null;
        var number = data.order_no || data.check_no || data.transfer_no || data.adjustment_no || data.request_no || data.req_no || data.bom_no || data.issue_no || data.receive_no || header.order_no || header.check_no || header.transfer_no;
        var intent = number ? url + ':' + String(number) : url;
        return { key: pendingRequestKey(intent), intent: intent };
    }

    function request(method, url, options, raw) {
        options = options || {};
        var data = options.data;
        var query = options.query;
        var isFormData = data instanceof FormData;
        var headers = buildHeaders(options.headers, data != null && !isFormData);
        var body = buildBody(data);
        var saveKeyUrl = url;
        // A failed print response must keep its key for the same print contents.
        var printIntent = method === 'POST' && url.split('?')[0] === '/print_queue/jobs' &&
            typeof body === 'string' && !headers['X-Idempotency-Key'] ? url + ':' + body : '';
        var saveKeyInfo = documentRequestKey(method, url, data);
        var saveKey = saveKeyInfo ? saveKeyInfo.key : '';
        if (printIntent) saveKey = pendingRequestKey(printIntent);
        if (saveKey && !headers['X-Idempotency-Key']) headers['X-Idempotency-Key'] = saveKey;

        // 拼接 query string
        if (query) {
            var qs = [];
            for (var k in query) {
                if (Object.prototype.hasOwnProperty.call(query, k)) {
                    qs.push(encodeURIComponent(k) + '=' + encodeURIComponent(query[k]));
                }
            }
            if (qs.length) {
                url += (url.indexOf('?') >= 0 ? '&' : '?') + qs.join('&');
            }
        }

        var fetchOpts = {
            method: method,
            credentials: 'same-origin',
            headers: headers,
            body: body,
            signal: options.signal
        };
        if (options.handlesErrors) fetchOpts.wmsHandlesErrors = true;
        if (options.cache) {
            fetchOpts.cache = options.cache;
        }
        var requestPromise = fetch(url, fetchOpts);
        // 只对后端明确标记的、尚未写入的预览请求确认。沿用原文件和幂等键。
        if (method === 'POST' || method === 'PUT') {
            requestPromise = requestPromise.then(async function(response) {
                if (response.status !== 409 || response.headers?.get?.('X-WMS-Decimal-Review') !== '1') return response;
                const preview = await response.clone().json();
                if (preview.code !== 'DECIMAL_REVIEW' || !preview.confirmation) return response;
                if (!global.WMS?.confirmDecimalReview) return response;
                const agreed = await global.WMS.confirmDecimalReview(preview.msg, preview.action);
                if (!agreed) throw {status: 409, code: 'IMPORT_CANCELLED', message: '已取消' + (preview.action || '导入') + '，未保存任何数据'};
                if (!isFormData) {
                    return fetch(url, {...fetchOpts,
                        headers: {...headers, 'X-WMS-Decimal-Confirmation': preview.confirmation}});
                }
                const confirmed = new FormData();
                data.forEach((value, key) => confirmed.append(key, value));
                confirmed.set('decimal_confirmation', preview.confirmation);
                return fetch(url, {...fetchOpts, body: confirmed});
            });
        }
        var finishWrite = method !== 'GET' && window.WmsSheet?.beginWrite?.();
        var result = requestPromise
        .then(function(response) {
            // 401/419: 会话过期
            if (response.status === 401 || response.status === 419) {
                handleSessionExpired();
                throw {
                    status: response.status,
                    code: 'SESSION_EXPIRED',
                    message: '登录已过期，请重新登录'
                };
            }
            // 非 2xx
            if (!response.ok) {
                if (raw === 'response' && options.allowHttpError) {
                    return response;
                }
                return response.json().catch(function() {
                    throw {
                        status: response.status,
                        code: 'HTTP_ERROR',
                        message: '请求失败 (' + response.status + ')'
                    };
                }).then(function(err) {
                    throw {
                        status: response.status,
                        code: err && err.code ? err.code : 'HTTP_ERROR',
                        message: (err && err.msg) ? err.msg : ('请求失败 (' + response.status + ')'),
                        data: err
                    };
                });
            }
            // 下载调用方需要响应头和未消费的二进制正文；仍先执行统一HTTP/会话检查。
            if (raw === 'response') return response;
            return response.json();
        })
        .then(function(res) {
            // BUG-2026-10-17-014-F06：raw 模式返回完整响应（含 status/page/total_pages），
            // 供需要分页元数据的调用方使用；默认模式仍自动解包 data。
            // PC-P1-12（2026-11-26 拍板保留）：仅清理无单号表单键（pendingDocumentKeys[url]）；
            // 带单号新建（url:order_no）在同页生命周期刻意保留幂等键以防连点触发单号冲突，
            // 换新单号或新开页面会自然生成新键（契约见 test_actual_api_attaches_and_retains_retry_keys）。
            var finishedIntent = printIntent || saveKeyUrl;
            if (res && res.status === 'success' && saveKey && pendingDocumentKeys[finishedIntent] === saveKey) delete pendingDocumentKeys[finishedIntent];
            if (raw) return res;
            // 业务状态判断
            if (res && res.status === 'success') {
                return res.data !== undefined ? res.data : res;
            }
            // 业务失败
            var err = {
                status: 200,
                code: (res && res.code) ? res.code : 'BUSINESS_ERROR',
                message: (res && res.msg) ? res.msg : '操作失败',
                data: res
            };
            throw err;
        });
        return finishWrite ? result.finally(finishWrite) : result;
    }

    // 调用方按接口条数分批后，还需满足 app.py 的 QUERY_STRING_MAX_LENGTH。
    // URLSearchParams 序列化后只有 ASCII，长度即实际传输的查询字节数。
    var maxQueryBytes = 2048;
    var materialCodesUrl = '/material/api/by_codes?';
    function splitCodeQuery(query) {
        if (query.length <= maxQueryBytes) return [query];
        var params = new URLSearchParams(query);
        var codes = params.getAll('code');
        params.delete('code');
        var filters = params.toString();
        var batches = [];
        var batch = filters;
        codes.forEach(function(code) {
            var field = new URLSearchParams({code: code}).toString();
            var next = batch ? batch + '&' + field : field;
            if (next.length > maxQueryBytes) {
                if (batch !== filters) batches.push(batch);
                next = filters ? filters + '&' + field : field;
                if (next.length > maxQueryBytes) throw new Error('单个物料编码或查询条件过长，请核对后重试');
            }
            batch = next;
        });
        batches.push(batch);
        return batches;
    }

    async function getMaterialBatches(query, options) {
        var rows = [];
        for (var batch of splitCodeQuery(query)) {
            var result = await request('GET', materialCodesUrl + batch, options);
            if (!Array.isArray(result)) throw new Error('物料查询结果无效，请重试');
            rows.push(...result);
        }
        return rows;
    }

    // ==================== 公共 API ====================

    var api = {
        splitCodeQuery: splitCodeQuery,
        get: function(url, options) {
            if (url.length > materialCodesUrl.length + maxQueryBytes && url.startsWith(materialCodesUrl)) {
                return getMaterialBatches(url.slice(materialCodesUrl.length), options);
            }
            return request('GET', url, options);
        },
        // 返回完整响应体（不解包 data），用于需要分页元数据的场景
        getRaw: function(url, options) {
            return request('GET', url, options, true);
        },
        // 返回未消费的成功 Response（用于二进制图片/HTML 片段等非 JSON 响应）
        getResponse: function(url, options) {
            return request('GET', url, options, 'response');
        },
        postRaw: function(url, data, options) {
            options = options || {};
            options.data = data;
            return request('POST', url, options, true);
        },
        documentSaveResult: function(url, data) {
            var savedRequest = documentRequestKey('POST', url, data);
            if (!savedRequest) return Promise.resolve(null);
            return request('GET', url.replace(/\/add$/, '/save-result'), {
                headers: { 'X-Idempotency-Key': savedRequest.key },
                handlesErrors: true,
                cache: 'no-store'
            });
        },
        // 返回未消费的成功Response；调用方须核对Content-Type并处理业务错误正文。
        postResponse: function(url, data, options) {
            options = options || {};
            options.data = data;
            return request('POST', url, options, 'response');
        },
        post: function(url, data, options) {
            options = options || {};
            options.data = data;
            return request('POST', url, options);
        },
        put: function(url, data, options) {
            options = options || {};
            options.data = data;
            return request('PUT', url, options);
        },
        patch: function(url, data, options) {
            options = options || {};
            options.data = data;
            return request('PATCH', url, options);
        },
        delete: function(url, data, options) {
            options = options || {};
            if (data) options.data = data;
            return request('DELETE', url, options);
        },
        // 兼容旧风格：csrfFetch(url, options) -> WMS.api.csrfFetch(...)
        csrfFetch: function(url, options) {
            return request(options && options.method ? options.method : 'POST', url, options);
        },
        // 合同档案关键词搜索（合同编号 / 工程名称）
        getContracts: function(keyword) {
            return this.get('/api/contracts', { query: { keyword: keyword || '', active_only: 1 } });
        },
        // 暴露给业务代码的辅助函数
        getCsrfToken: getCsrfToken
    };

    // ==================== 通用写操作防连点锁 ====================
    var pendingActionLocks = Object.create(null);
    function withActionLock(key, btn, fn) {
        if (typeof btn === 'function' && fn === undefined) {
            fn = btn;
            btn = null;
        }
        var lockKey = String(key || 'default');
        if (pendingActionLocks[lockKey]) return Promise.resolve();
        pendingActionLocks[lockKey] = true;
        var isButton = !!(btn && typeof btn === 'object' && String(btn.tagName || '').toUpperCase() === 'BUTTON');
        var prevDisabled = isButton ? !!btn.disabled : false;
        if (isButton) btn.disabled = true;
        var release = function() {
            delete pendingActionLocks[lockKey];
            if (isButton) btn.disabled = prevDisabled;
        };
        try {
            var res = fn();
            if (res && typeof res.then === 'function') {
                return res.then(function(val) {
                    release();
                    return val;
                }, function(err) {
                    release();
                    throw err;
                });
            }
            release();
            return res;
        } catch (err) {
            release();
            throw err;
        }
    }

    // 挂载到全局
    global.WMS = global.WMS || {};
    global.WMS.api = api;
    global.WMS.withActionLock = withActionLock;

    // 弹窗内无 action 的老式按钮保存表单回车防刷新拦截（保留原页面 JS 资产快照）
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        document.addEventListener('submit', function(event) {
            var form = event && event.target;
            if (!form || !form.closest || event.defaultPrevented) return;
            var modal = form.closest('.modal');
            if (!modal || form.getAttribute('action')) return;
            var footerBtn = modal.querySelector('.modal-footer button[type="button"].btn-primary[onclick]');
            if (!footerBtn) return;
            event.preventDefault();
            if (typeof form.reportValidity === 'function' && !form.reportValidity()) return;
            if (!footerBtn.disabled) footerBtn.click();
        }, false);
    }
})(window);
