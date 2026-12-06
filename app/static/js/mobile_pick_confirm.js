(function () {
    'use strict';

    var form = document.getElementById('pickConfirmForm');
    var submitBtn = document.getElementById('pickConfirmSubmitBtn');
    var mismatchBox = document.getElementById('acceptMismatchCheckbox');
    var countdownEl = document.getElementById('pickConfirmCountdown');
    var clockEl = document.getElementById('countdownClock');

    if (mismatchBox && submitBtn) {
        mismatchBox.addEventListener('change', function () {
            submitBtn.disabled = !mismatchBox.checked;
        });
    }

    if (form && submitBtn) {
        form.addEventListener('submit', function () {
            submitBtn.disabled = true;
            submitBtn.textContent = '正在确认出库...';
        });
    }

    if (countdownEl && clockEl) {
        var remaining = parseInt(countdownEl.getAttribute('data-remaining') || '0', 10);
        if (isNaN(remaining) || remaining < 0) {
            remaining = 0;
        }
        var renderClock = function () {
            var mins = Math.floor(remaining / 60);
            var secs = remaining % 60;
            clockEl.textContent =
                (mins < 10 ? '0' : '') + mins + ':' + (secs < 10 ? '0' : '') + secs;
            if (remaining <= 0 && submitBtn) {
                submitBtn.disabled = true;
                submitBtn.textContent = '二维码已过期，请让仓管刷新';
            }
        };
        renderClock();
        if (remaining > 0) {
            var timer = window.setInterval(function () {
                remaining -= 1;
                if (remaining <= 0) {
                    remaining = 0;
                    window.clearInterval(timer);
                }
                renderClock();
            }, 1000);
        }
    }
})();
