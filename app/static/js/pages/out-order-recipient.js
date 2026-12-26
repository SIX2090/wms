// ==================== 领料人搜索下拉 ====================
(function() {
    var pickerInput = document.getElementById('pickerInput');
    var pickerDropdown = document.getElementById('pickerDropdown');
    var pickerSearchBtn = document.getElementById('pickerSearchBtn');
    var pickerActiveIndex = -1;
    var pickerResults = [];
    var pickerVersion = 0;
    var pickerQueryActive = false;
    var searchTimer = null;

    if (!pickerInput || !pickerDropdown) return;

    function hidePickerDropdown() {
        clearTimeout(searchTimer);
        pickerVersion++;
        pickerQueryActive = false;
        pickerDropdown.style.display = 'none';
        pickerActiveIndex = -1;
        pickerResults = [];
    }

    function isCurrentPicker(keyword, version) {
        return pickerQueryActive && pickerVersion === version && pickerInput.isConnected !== false &&
            pickerInput.value.trim() === keyword;
    }

    function showPickerDropdown(keyword) {
        hidePickerDropdown();
        pickerQueryActive = true;
        var version = pickerVersion;
        WMS.api.getRaw('/employee/api/search?q=' + encodeURIComponent(keyword || ''))
            .then(function(res) {
                if (!isCurrentPicker(keyword, version)) return;
                if (!(res && res.status === 'success' && Array.isArray(res.data) &&
                    res.data.every(function(emp) { return emp && typeof emp === 'object'; }))) {
                    throw new Error('员工查询返回格式异常');
                }
                var data = res.data;
                pickerResults = data;
                if (data.length === 0) {
                    pickerDropdown.style.display = 'none';
                    return;
                }
                pickerDropdown.innerHTML = data.map(function(emp, i) {
                    return '<div class="picker-dropdown-item" data-index="' + i + '">' +
                        '<span class="emp-name">' + escapeHtml(emp.name) + '</span>' +
                        (emp.department ? '<span class="emp-dept">' + escapeHtml(emp.department) + '</span>' : '') +
                        (emp.phone ? '<span class="emp-phone">' + escapeHtml(emp.phone) + '</span>' : '') +
                        '</div>';
                }).join('');
                pickerDropdown.querySelectorAll('.picker-dropdown-item').forEach(function(item) {
                    item.addEventListener('mousedown', function(e) { e.preventDefault(); });
                    item.addEventListener('click', function() {
                        selectEmployee(parseInt(this.dataset.index));
                    });
                });
                pickerDropdown.style.display = 'block';
                WMS.positionDropdown(pickerInput, pickerDropdown, {maxHeight: 220, gap: 2});
                pickerActiveIndex = -1;
            })
            .catch(function() {
                if (!isCurrentPicker(keyword, version)) return;
                hidePickerDropdown();
                showToast('员工查询失败，请重试', 'danger');
            });
    }

    function selectEmployee(index) {
        var emp = pickerResults[index];
        if (!emp) return;
        pickerInput.value = emp.name;
        hidePickerDropdown();
    }



    pickerInput.addEventListener('input', function() {
        hidePickerDropdown();
        var val = this.value.trim();
        if (val.length === 0) {
            pickerDropdown.style.display = 'none';
            return;
        }
        searchTimer = setTimeout(function() { showPickerDropdown(val); }, 300);
    });

    pickerInput.addEventListener('focus', function() {
        hidePickerDropdown();
        if (this.value.trim().length > 0) {
            showPickerDropdown(this.value.trim());
        }
    });
    pickerInput.addEventListener('blur', hidePickerDropdown);

    pickerSearchBtn.addEventListener('click', function(e) {
        e.stopPropagation();
        showPickerDropdown(pickerInput.value.trim());
    });

    pickerInput.addEventListener('keydown', function(e) {
        if (e.key === 'Escape') { hidePickerDropdown(); return; }
        if (pickerDropdown.style.display !== 'block') return;
        var items = pickerDropdown.querySelectorAll('.picker-dropdown-item');
        if (e.key === 'ArrowDown') {
            e.preventDefault();
            pickerActiveIndex = Math.min(pickerActiveIndex + 1, items.length - 1);
            items.forEach(function(item, i) { item.classList.toggle('active', i === pickerActiveIndex); });
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            pickerActiveIndex = Math.max(pickerActiveIndex - 1, 0);
            items.forEach(function(item, i) { item.classList.toggle('active', i === pickerActiveIndex); });
        } else if (e.key === 'Enter') {
            if (pickerActiveIndex >= 0 && pickerActiveIndex < pickerResults.length) {
                e.preventDefault();
                selectEmployee(pickerActiveIndex);
            }
        }
    });

    ;(globalThis.WmsSheet?.events(document) || document).addEventListener('click', function(e) {
        if (!e.target.closest('.picker-input')) {
            hidePickerDropdown();
        }
    });
})();
