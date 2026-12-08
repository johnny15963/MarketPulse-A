# Windows 市场量能客户端

双击 `windows_app/dist/MarketPulse.exe` 启动，适用于 Windows 10/11 64位。程序内置图表渲染组件，无需另外安装 Python 或部署服务。

## 看盘与刷新

Windows 客户端展示沪深累计成交额双日对比、平均股价和同花顺全A涨跌幅，以及同期成交额差值柱。把鼠标停在差值柱上可查看该分钟的两日累计成交额和差额。10:30、11:30、14:00、15:00 的分时明细表可在每日行情复盘查看。

每次启动默认同时叠加全A指数 883421 和平均股价。点击顶部圆点可分别显示或隐藏对应曲线，右侧涨跌幅刻度根据当前显示的指数更新。两种指数的颜色图例始终显示在图表下方。

默认窗口为 610 × 440，图表缩放 50%。

首次联网时采集来源能够提供的分时数据，按批次保存到本机 SQLite。数据显示按北京时间，差额按前一交易日同一时刻计算。未来时点及缺失数据留空，前一交易日分时不完整时暂停计算差额。腾讯分时在联网验证中提供了最近五个交易日，平均股价 800005 和全A 883421 提供了最近一个交易日。此范围以来源实际返回为准。

窗口在前台并选择「最新交易日」时，交易时段在每个北京时间整分检查更新，例如 09:30:00、09:31:00。上一轮请求仍在运行时，顺延到下一个整分。午休暂停，收盘数据检查至 15:05。窗口失去前台焦点、最小化或锁屏会暂停采集，返回时立即检查。手动刷新可立即更新来源当前提供的分时数据。

日期下拉框最多显示最近 5 个交易日里已保存分时的日期。最新日期自动更新，选择较早日期可离线回看，点击「返回最新」恢复自动更新。窗口内最早一天通常缺少前一交易日分时，因此暂不显示同期差值。每个来源的分时记录独立保存，历史日期缺少某个指数时只留空该曲线。实时累计额来自腾讯沪深两市场真实金额。平均股价使用东方财富 800005，接口不可用时读取通达信 880003 并注明来源。已有 830000 分时的历史日期优先显示该日的 830000 曲线。平均股价每次只使用一个代码的数据。全A继续使用同花顺沪深 883421，支持同代码备用地址。

## 本地保存

数据库 `market.db` 位于 `%LOCALAPPDATA%\MarketPulse`。客户端启动和采集时自动删除超出最近 5 个交易日的分时记录。每日行情复盘使用独立数据库。

## 构建

依赖在 `requirements-windows.txt`，包括 Python 3.10、PySide6 Qt Widgets 和 Qt WebEngine、requests、mini-racer。图表的共享源码在 `market_energy_panel.py`。

```powershell
powershell -ExecutionPolicy Bypass -File windows_app/scripts/build.ps1
.\.venv-windows\Scripts\python.exe windows_app/scripts/package-release.py
```

默认生成 `windows_app/dist/MarketPulse.exe`。每次更新沿用同一个文件名。`-Directory` 可生成带独立依赖 DLL 的目录构建。许可说明见 `windows_app/licenses/`。本地构建未使用商业代码签名证书。

```powershell
.\.venv-windows\Scripts\python.exe -m windows_app.launcher
.\windows_app\dist\MarketPulse.exe --data-dir E:\my-market-data
.\windows_app\dist\MarketPulse.exe --offline
```

验收记录见 [VALIDATION.md](windows_app/VALIDATION.md)。
