# -*- coding: utf-8 -*-
"""BUG-2026-09-10-002 回归：Android 查库存候选展示契约（源码锚点）。

用户实测两点：①输「电线」点查询只弹「物料不存在」——要求精确未命中时
回退模糊列表；②候选只显示前 8 条且名称/规格/品牌挤一行省略号截断——
要求列出全部命中物料、名称/规格/品牌逐行完整显示。

沙箱无 Android SDK 无法编译 Kotlin，按仓库先例（verify_bug_2026_09_03_004）
用源码锚点锁定契约，APK 由 GitHub Actions 构建发布。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCREENS = ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/ui/screens/ScanScreens.kt"
VIEWMODEL = ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/ui/viewmodel/scan/ScanViewModel.kt"

screens_src = SCREENS.read_text(encoding="utf-8")
vm_src = VIEWMODEL.read_text(encoding="utf-8")


def test_search_button_ime_and_typing_query_the_same_warehouse_list():
    block = screens_src.split("fun StockQueryScreen(", 1)[1].split("private fun StockListSection(", 1)[0]
    assert "KeyboardActions(onSearch = { submitListSearch() })" in block
    assert 'StockQuerySearchAction(Icons.Outlined.Search, "查询") { submitListSearch() }' in block
    assert "viewModel.onStockListKeywordChange(it)" in block
    assert "LaunchedEffect(showingDetail, warehouseCode, pendingListKeyword)" in block
    assert "delay(500)" in block
    assert "viewModel.loadStockList()" in block
    submit = block.split("fun submitListSearch()", 1)[1].split("fun openMaterial(", 1)[0]
    assert "queryMaterialByKeyword" not in submit
    assert "viewModel.searchStockArchive(detailCode)" in block
    assert "viewModel.searchMaterialByCode(barcode)" in block
    # 搜索结果点开详情时使用物料编码，而不把名称当唯一键。
    assert "viewModel.searchMaterialByCode(code)" in block


def test_stock_list_waits_for_intent_and_clearing_never_fetches_the_whole_warehouse():
    page = screens_src.split("fun StockQueryScreen(", 1)[1].split("private fun StockListSection(", 1)[0]
    effect = page.split("LaunchedEffect(showingDetail, warehouseCode, pendingListKeyword)", 1)[1].split("LaunchedEffect(", 1)[0]
    assert "pendingListKeyword.isNullOrBlank()" in effect
    assert effect.count("viewModel.loadStockList()") == 1
    assert "pendingListKeyword = it.takeIf(String::isNotBlank)" in page
    clear = page.split('"清空搜索") {', 1)[1].split("StockQuerySearchAction(", 1)[0]
    assert 'viewModel.onStockListKeywordChange("")' in clear
    change = vm_src.split("fun onStockListKeywordChange(", 1)[1].split("fun setStockListSort(", 1)[0]
    assert "stockListKeyword == text && text.isNotBlank()" in change
    assert "clearStockList()" in change
    assert "loadStockList" not in clear
    assert "viewModel.loadStockList()" in page.split("fun submitListSearch()", 1)[1].split("fun openMaterial(", 1)[0]


def test_suggestion_list_shows_all_matches_scrollable():
    block = screens_src.split("private fun StockListSection(", 1)[1].split("private fun StockListSortFilterBar(", 1)[0]
    assert "items(uiState.stockListItems" in block
    assert not re.search(r"stockListItems\.take\(\d+\)", block)
    assert "LazyColumn(" in block
    assert "uiState.stockListPage < uiState.stockListTotalPages" in block
    assert "LaunchedEffect(uiState.stockListPage) { onLoadMore() }" in block


def test_suggestion_item_displays_name_spec_brand_fully():
    row = screens_src.split("internal fun StockListRow(", 1)[1].split("fun StocktakeScreen(", 1)[0]
    assert "material.name.orEmpty()" in row
    assert '"规格: $it"' in row and '"品牌: $it"' in row
    assert "TextOverflow.Ellipsis" not in row and "maxLines" not in row


def test_empty_state_message_for_no_match():
    block = screens_src.split("private fun StockListSection(", 1)[1].split("private fun StockListSortFilterBar(", 1)[0]
    assert 'else -> "本仓没有匹配的库存记录"' in block
    assert 'stockListFilter.isNotBlank() -> "本仓当前筛选无匹配"' in block
    assert 'hitsInArchive == 0 -> "全公司档案按编码、名称、规格也未匹配"' in block
    assert 'else -> "全公司档案匹配 $hitsInArchive 项"' in block


def test_archive_search_handles_brand_and_spec_aliases_separately_from_stock():
    archive = screens_src.split("private fun StockQueryArchiveMatches(", 1)[1].split("private fun StockListSection(", 1)[0]
    assert "uiState.materialSuggestions" in archive and "items(matches" in archive
    assert "MaterialSearchLimitHint(total, matches.size)" in archive
    assert "onSelect(code)" in archive
    assert "material.spec" in archive and "material.brand" in archive
    assert "TextOverflow.Ellipsis" not in archive and "maxLines" not in archive
    assert "material.stock" not in archive
    assert "val matches = uiState.materialSuggestions" in archive
    assert "uiState.scannedMaterial?.takeUnless { searchingArchive }" in screens_src
    assert 'TextButton(onClick = onSearchArchive) { Text("查全公司物料档案") }' in screens_src
    request = vm_src.split("fun searchStockArchive(", 1)[1].split("fun queryMaterialByKeyword(", 1)[0]
    assert "repository.searchMaterialMatches(text)" in request
    assert "getMaterialInfo" not in request and "it.copy(stock = null)" in request
    assert "currentCoroutineContext().ensureActive()" in request
    assert "owner.generation != RetrofitClient.sessionSnapshot().generation" in request
