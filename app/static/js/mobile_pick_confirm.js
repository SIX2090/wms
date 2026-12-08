(function () {
    'use strict';

    var form = document.getElementById('pickConfirmForm');
    var submitBtn = document.getElementById('pickConfirmSubmitBtn');
    var mismatchBox = document.getElementById('acceptMismatchCheckbox');
    var countdownEl = document.getElementById('pickConfirmCountdown');
    var clockEl = document.getElementById('countdownClock');

    var isExpired = false;
    var isSubmitting = false;

    var syncSubmitState = function () {
        if (!submitBtn) return;
        if (isSubmitting) {
            submitBtn.disabled = true;
            return;
        }
        if (isExpired) {
            submitBtn.disabled = true;
            submitBtn.textContent = '二维码已过期，请让仓管刷新';
            return;
        }
        if (mismatchBox) {
            submitBtn.disabled = !mismatchBox.checked;
        }
    };

    if (mismatchBox && submitBtn) {
        mismatchBox.addEventListener('change', syncSubmitState);
    }

    if (form && submitBtn) {
        form.addEventListener('submit', function (event) {
            if (isExpired || (mismatchBox && !mismatchBox.checked)) {
                event.preventDefault();
                syncSubmitState();
                return;
            }
            isSubmitting = true;
            submitBtn.disabled = true;
            submitBtn.textContent = '正在确认出库...';
        });
    }

    if (countdownEl && clockEl) {
        var initialRemaining = parseInt(countdownEl.getAttribute('data-remaining') || '0', 10);
        if (isNaN(initialRemaining) || initialRemaining < 0) {
            initialRemaining = 0;
        }
        var expiresAt = Date.now() + initialRemaining * 1000;
        var timer = null;
        var renderClock = function () {
            var remaining = Math.max(0, Math.ceil((expiresAt - Date.now()) / 1000));
            var mins = Math.floor(remaining / 60);
            var secs = remaining % 60;
            clockEl.textContent =
                (mins < 10 ? '0' : '') + mins + ':' + (secs < 10 ? '0' : '') + secs;
            if (remaining <= 0) {
                isExpired = true;
                if (timer) {
                    window.clearInterval(timer);
                    timer = null;
                }
                syncSubmitState();
            }
        };
        renderClock();
        if (!isExpired) {
            timer = window.setInterval(renderClock, 1000);
            document.addEventListener('visibilitychange', function () {
                if (!document.hidden) renderClock();
            });
        }
    }
})();
