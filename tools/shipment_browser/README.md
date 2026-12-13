# WMS 发货工作台

这是独立的 Windows x64 客户端，配合含有「货拉拉选单」「跨越速运选单」按钮的 WMS 使用。无需替换 WMS 启动器。需要 .NET Framework 4.8 与 Microsoft Edge WebView2 Runtime。

## 使用

- 完整解压，运行 WmsShipment.exe。核对并输入本公司 WMS 的 HTTPS 地址。本机运行服务时可使用 http://127.0.0.1:8080 。使用 WMS 账号登录。
- 打开销售管理 → 发货信息，从送货单下推或手工登记。点「货拉拉选单」或「跨越速运选单」，在平台窗口手动完成登录和验证码。
- 打开单张运单详情，或用鼠标划选表格中一行的文字，再点击顶部「选取当前订单」。遇到多个单号时，请只选一个订单范围，包含单号、字段名和对应值。
- 核对原值和平台信息，勾选要填入的项目。多张送货单请先指定对应的终点行。确认填入后仍需点击保存。没读到的地址和费用可手动补充，实际结算以账单为准。纸质送货单回单需另行确认。

登录会话由平台控制。各平台使用独立 WebView2 窗口，本地资料位于当前 Windows 用户的 %LOCALAPPDATA%\WmsShipmentBrowser。共用设备请使用各自 Windows 账号并在交接前退出各平台。不保存登录密码到 WMS。平台要求手机验证、限制内嵌浏览器或改变页面格式时，请按平台提示操作，必要时改用手工登记。

## 构建

在仓库根目录用 PowerShell 7 执行以下命令，目标目录应尚不存在。脚本从 NuGet 获取固定版本的 WebView2 SDK 并校验 SHA256，也可通过 -SdkArchive 传入已下载的同版本包。

```powershell
pwsh -File tools/shipment_browser/build.ps1 -OutputDirectory "$env:TEMP\WmsShipment"
```

分发时保留全部 DLL、LICENSE.txt、NOTICE.txt 和本使用说明。网页格式解析测试可执行 `python -m pytest --noconftest tests/test_shipment_browser.py`。平台账号的实际联调需由使用人完成登录和选单。
