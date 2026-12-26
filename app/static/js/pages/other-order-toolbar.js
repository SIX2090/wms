(function() {
    const listen = window.WmsSheet?.listen || ((target, ...args) => target.addEventListener(...args));
    // 工具栏按钮统一事件分发
    document.querySelectorAll('.other-order-toolbar [data-action]').forEach(function(btn) {
        listen(btn, 'click', function(ev) {
            var action = this.getAttribute('data-action');
            if (this.tagName === 'A') return;  // 链接走默认
            // 委托给父页面的全局函数
            if (typeof window.handleOtherOrderToolbar === 'function') {
                window.handleOtherOrderToolbar(action, ev);
            } else {
                // fallback: showToast 提示
                if (typeof showToast === 'function') {
                    showToast('操作 [' + action + '] 暂未实现', 'info');
                }
            }
        });
    });
})();
