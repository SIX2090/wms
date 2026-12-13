(() => {
    const panels = [...document.querySelectorAll('.project-overview details')];
    document.getElementById('printProjects')?.addEventListener('click', () => {
        const closed = panels.filter(panel => !panel.open);
        closed.forEach(panel => { panel.open = true; });
        window.addEventListener('afterprint', () => {
            closed.forEach(panel => { panel.open = false; });
        }, {once: true});
        window.print();
    });
    const anchor = panels.find(panel => '#' + panel.id === location.hash);
    if (anchor) anchor.open = true;
    for (const form of document.querySelectorAll('form.milestone')) {
        const fields = form.elements;
        const update = () => {
            const linking = fields.stage.value === '委外';
            const values = linking ? ['关联', '解除'] : ['进行中', '完成', '受阻'];
            fields.state.replaceChildren(...values.map(value => new Option(value, value)));
            fields.number.parentElement.hidden = !linking;
            fields.number.required = linking;
        };
        fields.stage.addEventListener('change', update);
        update();
        let identity, key;
        form.addEventListener('submit', async event => {
            event.preventDefault();
            const button = form.querySelector('button');
            if (button.disabled) return;
            const data = Object.fromEntries(new FormData(form));
            data.version = Number(form.dataset.version);
            data.due ||= null;
            if (identity !== JSON.stringify(data)) {
                identity = JSON.stringify(data);
                key = crypto.randomUUID();
            }
            button.disabled = true;
            try {
                const result = await WMS.api.postRaw(form.dataset.url, data,
                    {headers: {'X-Idempotency-Key': key}});
                if (result.status !== 'success') throw new Error(result.msg);
                location.hash = form.closest('details').id;
                location.reload();
            } catch (error) {
                form.querySelector('output').textContent = error.message || '保存失败，请检查网络后重试';
                button.disabled = false;
            }
        });
    }
})();
