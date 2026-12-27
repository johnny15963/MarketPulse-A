# MarketPulse-A

Windows 市场量能与自选股看板适用于 Windows 10 和 Windows 11 x64。解压 [MarketPulse-release.zip](release/MarketPulse-release.zip)，双击 `MarketPulse.exe` 启动。默认打开「市场量能」。在「板块自选」中按股票代码添加自选股并自定义分组，在「板块分时」中选择分组，即可叠加比较组内个股相对昨收的分时涨跌幅。行情、板块和自选股保存在本机 SQLite。

点击「板块自选」中个股旁的 ↑ 或 ↓ 可调整自选顺序，程序会自动保存。「板块分时」默认按涨跌幅从高到低排列。点击「涨跌幅」表头可循环切换升序、自选顺序和降序，个股颜色和勾选状态保持不变。

发布包使用 Git LFS。通过 Git 获取仓库时，安装 Git LFS 后在仓库根目录运行 `git lfs pull` 即可下载发布包。也可以在 GitHub 上打开发布包并下载。

[使用与构建说明](WINDOWS_APP.md) · [发布包 SHA-256](release/MarketPulse-release.zip.sha256)
