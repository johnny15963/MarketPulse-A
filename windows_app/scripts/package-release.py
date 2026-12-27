"""Build a distribution archive from explicit source/runtime allowlists."""
from pathlib import Path
import hashlib
import os
from runpy import run_path
import shutil
import zipfile


project = Path(__file__).resolve().parents[1]
workspace = project.parent
dist = Path(os.environ.get('MARKET_RELEASE_DIR', project / 'dist'))
dist.mkdir(parents=True, exist_ok=True)


def safe(name):
    path = Path(name)
    return not ({'validation', '__pycache__', '.venv-windows', 'data'} & set(path.parts)) and not path.name.lower().endswith(('.db', '.sqlite', '.sqlite3', '-wal', '-shm', '.log', '.env', '.pyc'))


def archive(target, paths, base):
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for path in sorted(set(paths)):
            name = path.relative_to(base)
            if not safe(name):
                raise ValueError(f'Non-release data rejected: {name}')
            output.write(path, name.as_posix())
    with zipfile.ZipFile(target) as check:
        if check.testzip() is not None:
            raise ValueError(f'Archive integrity failed: {target}')


def main():
    version = run_path(str(project / '__init__.py'))['__version__']
    executable = dist / 'MarketPulse.exe'
    if not executable.is_file():
        raise FileNotFoundError(f'Build {executable.name} first')
    shutil.copyfile(workspace / 'WINDOWS_APP.md', dist / 'WINDOWS_APP.md')
    shutil.copyfile(project / 'VALIDATION.md', dist / 'VALIDATION.md')
    (dist / 'README.txt').write_text(
        f'MarketPulse Windows 桌面版 {version}\n\n'
        f'解压本包后双击 {executable.name}。支持 Windows 10/11 64位，无需安装 Python。\n'
        '左侧默认打开「市场量能」。前台盘中按北京时间整分刷新，分时数据保存到本机 SQLite。\n'
        '启动时叠加全A指数 883421 和平均股价。点击顶部圆点可分别显示或隐藏。\n'
        '在「板块自选」中新建分组，按 6 位股票代码添加自选股。点击「移至板块」可换组。\n'
        '点击股票行的 ↑ 或 ↓ 调整组内顺序，程序会自动保存。搜索时请先清空搜索框。\n'
        '在「板块分时」中选择板块，叠加比较个股相对昨收的分时涨跌幅。鼠标悬停可看同刻股价。\n'
        '列表默认按涨跌幅降序排列，点击「涨跌幅」表头依次切换升序、自选顺序和降序，个股颜色和勾选状态保持不变。\n'
        '默认显示全部个股分时线。点击「全不选」后可用股票名称前的圆点挑选个股，点击「全选」恢复当前板块的全部曲线。\n'
        '默认数据目录为 %LOCALAPPDATA%\\MarketPulse。保留最近 5 个交易日的分时，长期保存板块和自选股。\n'
        '升级请退出旧程序后替换同名 EXE，沿用原数据目录。\n'
        '使用说明：WINDOWS_APP.md；验证说明：VALIDATION.md；第三方许可：licenses。\n'
        '构建源码及自动测试：MarketPulse-source.zip。该源码包仅包含程序和公开测试夹具，不含用户数据。\n'
        '本地版本未使用商业代码签名证书。\n', encoding='utf-8')
    license_dir = dist / 'licenses'
    license_dir.mkdir(exist_ok=True)
    shutil.copytree(project / 'licenses', license_dir, dirs_exist_ok=True)
    shutil.copytree(project / 'assets' / 'licenses', license_dir / 'AkShare', dirs_exist_ok=True)
    shutil.copyfile(project / 'assets' / 'THIRD_PARTY_NOTICES.md', license_dir / 'DATA_ADAPTER_NOTICES.md')
    sources = list(project.glob('*.py')) + [project / 'MarketPulse.spec', project / 'version_info.txt', project / 'VALIDATION.md']
    sources += [p for p in (project / 'assets').rglob('*') if p.is_file() and p.suffix in {'.js', '.ico', '.md', '.txt', '.xlsx'}]
    sources += [p for p in (project / 'licenses').rglob('*') if p.is_file()]
    sources += [p for p in (project / 'scripts').glob('*') if p.suffix in {'.py', '.ps1'}]
    sources += list((workspace / 'tests' / 'windows').glob('*.py'))
    sources += [workspace / 'requirements-windows.txt', workspace / 'WINDOWS_APP.md', workspace / 'market_energy_panel.py', workspace / 'scripts' / 'export_android_history.py']
    archive(dist / 'MarketPulse-source.zip', sources, workspace)
    payload = [executable, executable.with_suffix('.exe.sha256'), dist / 'README.txt', dist / 'WINDOWS_APP.md', dist / 'VALIDATION.md', dist / 'MarketPulse-source.zip']
    payload += [p for p in license_dir.rglob('*') if p.is_file()]
    release = dist / 'MarketPulse-release.zip'
    archive(release, payload, dist)
    digest = hashlib.sha256(release.read_bytes()).hexdigest()
    (dist / 'MarketPulse-release.zip.sha256').write_text(digest + '  MarketPulse-release.zip\n',
                                                        encoding='ascii', newline='\n')
    print(f'Release: {release}\nBytes: {release.stat().st_size}\nSHA256: {digest}')


if __name__ == '__main__':
    main()
