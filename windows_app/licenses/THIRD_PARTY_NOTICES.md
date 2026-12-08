# 第三方组件说明

市场量能 Windows 桌面版使用下列开源运行时。应用自身业务源码位于本工作区，不因本说明改变其所有权。

- **Qt / PySide6 / Shiboken**：Qt 6.8.3，使用 LGPLv3 许可版本，动态链接 Qt DLL。Copyright (C) The Qt Company Ltd. and other contributors。本目录提供 LGPL-3.0-only.txt 和 GPL-3.0-only.txt；官方 wheel 中附带的商用许可提示是可选商业许可说明，本应用使用开源许可。Qt 对应源码：https://download.qt.io/archive/qt/6.8/6.8.3/single/ ，PySide/Shiboken 对应源码：https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.8.3-src/ 。
- **Qt WebEngine 6.8.3 / Chromium**：用于在本地渲染日报区块。对应源码为 Qt 6.8.3 发布目录的 `qtwebengine-everywhere-src-6.8.3.tar.xz`。Qt 的第三方归属说明见 https://doc.qt.io/qt-6.8/qtwebengine-licensing.html ，Chromium 第三方归属也可查看内置资源页 `chrome://credits/`。
- **mini-racer 0.12.4 / V8**：随包执行固定本地同花顺脚本；具体许可见 `mini-racer` 子目录。
- **Requests、urllib3、certifi、charset-normalizer、idna**：用于 HTTPS 和字符编码，许可见各同名子目录。
- **PyInstaller**：用于打包嵌入式 Python 及动态库，适用 GPL 与其引导程序分发例外，许可随目录保留。
- **AkShare ths.js**：本地固定脚本，来源与 MIT 全文由行情适配层保留。
- **Python 3.10**：PSF 许可，正文见 PYTHON-LICENSE.txt。

单文件EXE启动时会将Python和Qt等动态组件解压到用户临时目录，行情数据库保存在独立用户数据目录，不在EXE或临时目录里。

为便于按LGPL要求替换Qt动态库，本工程提供可复现的目录分发构建：运行 `windows_app/scripts/build.ps1 -Directory`，输出的 `_internal/PySide6` 动态库可替换为ABI兼容版本后运行。业务源码及打包脚本均在项目中，不禁止为调试库修改而逆向工程。重新分发时，应同时保留本许可目录及相应源码/构建说明访问方式。
