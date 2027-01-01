# 2027-01 BUG 修复与待办记录

## （新发现）货拉拉每日同步（待现场验收）

### BUG-2027-01-01-001: 零点自动任务可在完成缺单比对前获得导出授权

- **复现与影响** 411dfc7c0 的自动任务可由本机接单端在领取后直接请求 authorize。即使尚无 compare 返回的缺单结果，只要请求带有格式合法的订单且库中缺单，服务就会允许导出并登记结果未知批次。正常扩展按顺序请求，尚无现场误导出的证据。
- **根因与修正** app/services/hll_relay.py 的 _authorize 原来只在已有比对结果时校验内容。自动任务现在必须先取得同一任务的缺单结果，否则返回 409。保留单号、完成状态、实付、企业、日期、既有任务与写入校验。不改库表。
- **同类排查** 网页和扩展经 app/routes/hll_enterprise.py 唯一 relay_step 入口。tools/shipment_browser/hll-export.js 在空列表、无已完成订单时直接结束，接单扩展先核对两轮再提交比对。人工同步保留原确认协议。对 app、tools、tests、scripts 的调用检索未见移动端、AI、导入、打印或报表另行派发自动任务。发货、签收及库存不变。
- **验证** tests/test_hll_relay.py 的 test_daily_export_requires_missing_compare 模拟元旦零点领取上年末任务，核对跳过比对时拒绝且无批次。受管组 hll-midnight-baseline 为 33 过 1 败，hll-midnight-checked 为 34 过。保留用例仅撤销服务端两行的 hll-midnight-rollback 再次出现相同失败。最终相邻回归见 hll-midnight-final。
- **生效确认** 待确认。使用服务器本地时间，须在 00:00 至 00:15 前保持专用接单页在线、会话有效。自动运行标记在派发前写入，未产生运单不代表没有设置写入。正式 CI、生产服务重启与首个真实午夜核对另行验收。
