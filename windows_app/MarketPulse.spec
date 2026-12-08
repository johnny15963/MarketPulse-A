# -*- mode: python ; coding: utf-8 -*-
"""Reproducible Windows bundle. Set MARKET_BUILD_ONEFILE=0 for a replaceable-DLL folder build."""
from pathlib import Path
import os
from PyInstaller.utils.hooks import collect_all, copy_metadata

project = Path(SPECPATH).resolve()
workspace = project.parent
mr_datas, mr_binaries, mr_imports = collect_all('py_mini_racer')
# mini-racer 0.12.4 explicitly resolves these at sys._MEIPASS in a frozen app.
runtime_names = {'mini_racer.dll', 'icudtl.dat', 'snapshot_blob.bin'}
mr_datas = [(source, '.' if Path(source).name in runtime_names else target)
            for source, target in mr_datas]
mr_binaries = [(source, '.' if Path(source).name in runtime_names else target)
               for source, target in mr_binaries]
datas = mr_datas + copy_metadata('mini-racer')
datas += [(str(path), str(Path('windows_app/assets') / path.relative_to(project / 'assets').parent))
          for path in (project / 'assets').rglob('*')
          if path.is_file() and 'fixtures' not in path.relative_to(project / 'assets').parts
          and path.suffix.lower() in {'.js', '.ico', '.md', '.txt'}]
datas += [(str(project / 'licenses'), 'windows_app/licenses')]
one_file = os.environ.get('MARKET_BUILD_ONEFILE', '1') != '0'
icon = project / 'assets' / 'market.ico'

a = Analysis(
    [str(project / 'launcher.py')],
    pathex=[str(workspace)],
    binaries=mr_binaries,
    datas=datas,
    hiddenimports=mr_imports,
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['tkinter', 'pandas', 'numpy', 'akshare', 'matplotlib', 'scipy',
              'PySide6.QtDesigner'],
    noarchive=False,
)
# Keep Qt WebEngine's runtime and the plugins used by the desktop controls.
qt_plugins = {
    'platforms/qwindows.dll', 'platforms/qoffscreen.dll',
    'imageformats/qico.dll', 'styles/qmodernwindowsstyle.dll',
    'networkinformation/qnetworklistmanager.dll',
    'tls/qschannelbackend.dll', 'tls/qcertonlybackend.dll',
}
def needed_binary(entry):
    name = entry[0].replace('\\', '/').lower()
    if name == 'pyside6/qt6svg.dll':
        return False
    if name.startswith('pyside6/plugins/'):
        return name.removeprefix('pyside6/plugins/') in qt_plugins
    return True
a.binaries = [entry for entry in a.binaries if needed_binary(entry)]
pyz = PYZ(a.pure)
options = dict(name='MarketPulse', debug=False, bootloader_ignore_signals=False,
               strip=False, upx=False, console=False, disable_windowed_traceback=False,
               version=str(project / 'version_info.txt'),
               icon=str(icon) if icon.exists() else None)
if one_file:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], **options)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **options)
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='MarketPulse')
