# Windows 行情适配器第三方声明

`ths.js` 原样复制自 AkShare 1.17.6 分发包的 `akshare/data/ths.js`，
用于生成同花顺公开行情请求所需的 `v` 标识。本程序在无网络能力、无原生桥的
本地 mini-racer JavaScript 引擎中执行随包脚本，不执行下载的脚本。

AkShare 项目：https://github.com/akfamily/akshare

MIT 许可证完整保留在 `licenses/AKSHARE-LICENSE.txt`。
本程序不依赖或打包 AkShare、pandas、原日报脚本运行时。

mini-racer 使用 Mozilla Public License 2.0，并附带 V8 与 ICU 的许可证。
其他发行依赖及对应许可证参见安装包的 `windows_app/licenses` 目录。
