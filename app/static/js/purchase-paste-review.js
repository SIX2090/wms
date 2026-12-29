// 采购入库保留原入口，调用时统一表格已经加载。
(function (WMS) {
    'use strict';

    WMS.showPurchasePasteReview = function (options) {
        return WMS.DocumentGrid.showPasteReview(options, '核对采购入库明细');
    };
})(window.WMS = window.WMS || {});
