// 采购入库紧凑粘贴的临时核对区。只维护输入框，校验与写入仍由原表格负责。
(function (WMS) {
    'use strict';

    WMS.showPurchasePasteReview = function (options) {
        function add(parent, tag, text, className) {
            const el = document.createElement(tag);
            if (className) el.className = className;
            if (text != null) el.textContent = text;
            parent.appendChild(el);
            return el;
        }

        const dialog = document.createElement('dialog');
        dialog.className = 'purchase-paste-review';
        const title = options.title || '核对采购入库明细';
        dialog.setAttribute('aria-label', title);
        add(dialog, 'h2', title);
        const status = add(dialog, 'p');
        status.setAttribute('role', 'status');
        const scroll = add(dialog, 'div', null, 'review-scroll');
        const table = add(scroll, 'table');
        const head = add(add(table, 'thead'), 'tr');
        const labels = ['源行', '单据行', ...options.columns.map(col => col.label)];
        labels.forEach(label => { add(head, 'th', label).scope = 'col'; });
        const body = add(table, 'tbody');
        const cells = options.rows.map((row, i) => {
            const tr = add(body, 'tr');
            const source = i + 1 + options.headerRows;
            add(tr, 'th', source).scope = 'row';
            add(tr, 'td', options.startRow + i);
            return options.columns.map((col, j) => {
                const td = add(tr, 'td');
                const input = add(td, 'textarea');
                input.rows = 1;
                input.wrap = 'off';
                input.spellcheck = false;
                input.value = row[j] ?? '';
                input.setAttribute('aria-label', '源行 ' + source + ' ' + col.label);
                const hint = add(td, 'small');
                hint.id = 'purchase-review-error-' + i + '-' + j;
                input.setAttribute('aria-describedby', hint.id);
                return { input, hint };
            });
        });
        const original = add(dialog, 'details');
        add(original, 'summary', '查看原始粘贴内容');
        const raw = add(original, 'textarea');
        raw.readOnly = true;
        raw.wrap = 'off';
        raw.value = options.text;
        raw.setAttribute('aria-label', '原始粘贴内容');

        const actions = add(dialog, 'div', null, 'review-actions');
        function button(label, style) {
            const btn = add(actions, 'button', label, 'btn btn-sm ' + style);
            btn.type = 'button';
            return btn;
        }
        const next = button('下一处错误', 'btn-outline-primary');
        const cancel = button('取消', 'btn-outline-secondary');
        const submit = button('重新校验并填入', 'btn-primary');

        let problems = [];
        let current = -1;
        function focusNext() {
            if (!problems.length) return;
            current = (current + 1) % problems.length;
            const input = problems[current].input;
            input.focus({ preventScroll: true });
            input.select();
            input.parentElement.scrollIntoView({ block: 'center', inline: 'nearest' });
        }

        function update(errors, message) {
            problems.forEach(({ input, hint }) => {
                input.removeAttribute('aria-invalid');
                hint.textContent = '';
            });
            problems = [];
            current = -1;
            const ordered = [...errors].sort((a, b) => a.row - b.row || a.colIndex - b.colIndex);
            for (const error of ordered) {
                const cell = cells[error.row - options.startRow][error.colIndex];
                cell.input.setAttribute('aria-invalid', 'true');
                cell.hint.textContent = error.message.replace(/^第 \d+ 行「[^」]+」/, '');
                problems.push(cell);
            }
            const count = problems.length ? '，有 ' + problems.length + ' 处需修改' : '';
            const source = options.headerRows ? '源行包含表头。' : '';
            status.textContent = '共 ' + cells.length + ' 行' + count + '。尚未填入单据。' + source + (message || '');
            next.disabled = !problems.length;
            focusNext();
        }

        function close() {
            if (!dialog.isConnected) return;
            options.onClose();
            dialog.close();
            dialog.remove();
        }

        next.addEventListener('click', focusNext);
        cancel.addEventListener('click', close);
        dialog.addEventListener('cancel', event => {
            event.preventDefault();
            close();
        });
        dialog.addEventListener('keydown', event => {
            event.stopPropagation();
            if (event.key === 'Enter' && !event.isComposing && body.contains(event.target)) {
                event.preventDefault();
                focusNext();
            }
        });
        submit.addEventListener('click', async () => {
            if (submit.disabled) return;
            submit.disabled = true;
            submit.textContent = '正在校验…';
            const edits = cells.map(row => row.map(({ input }) => {
                input.readOnly = true;
                return input.value;
            }));
            try {
                if (await options.retry(edits)) close();
            } finally {
                cells.forEach(row => row.forEach(({ input }) => { input.readOnly = false; }));
                submit.disabled = false;
                submit.textContent = '重新校验并填入';
            }
        });
        document.body.appendChild(dialog);
        dialog.showModal();
        update(options.errors, options.message);
        return { update, close };
    };
})(window.WMS = window.WMS || {});
