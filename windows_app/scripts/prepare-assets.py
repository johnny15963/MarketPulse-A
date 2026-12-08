"""Generate the code-native application icon and collect redistributable license texts."""
from importlib import metadata
from pathlib import Path
import shutil
import struct
import sys

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter, QColor, QPen, QPainterPath


project = Path(__file__).resolve().parents[1]
assets = project / 'assets'
licenses = project / 'licenses'
assets.mkdir(parents=True, exist_ok=True)
licenses.mkdir(parents=True, exist_ok=True)


def icon():
    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        im = QImage(size, size, QImage.Format.Format_ARGB32)
        im.fill(Qt.GlobalColor.transparent)
        painter = QPainter(im)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 48, size / 48)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#0b172b'))
        painter.drawRoundedRect(0, 0, 48, 48, 10, 10)
        pen = QPen(QColor('#ff4d4f'), 3.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        path.moveTo(8, 33); path.lineTo(17, 24); path.lineTo(23, 28); path.lineTo(38, 13)
        path.moveTo(29, 13); path.lineTo(38, 13); path.lineTo(38, 22)
        painter.drawPath(path)
        painter.end()
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not im.save(buffer, 'PNG'):
            raise RuntimeError('无法生成PNG图标')
        buffer.close()
        images.append((size, bytes(data)))
    offset = 6 + 16 * len(images)
    headers, payload = [], []
    for size, data in images:
        headers.append(struct.pack('<BBBBHHII', size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        payload.append(data)
        offset += len(data)
    (assets / 'market.ico').write_bytes(struct.pack('<HHH', 0, 1, len(images)) + b''.join(headers) + b''.join(payload))


def collect_licenses():
    packages = ['PySide6-Essentials', 'PySide6-Addons', 'shiboken6', 'mini-racer', 'requests', 'urllib3', 'certifi', 'charset-normalizer', 'idna', 'pyinstaller']
    inventory = []
    for name in packages:
        dist = metadata.distribution(name)
        inventory.append(f'{dist.metadata["Name"]}=={dist.version}')
        target = licenses / name
        target.mkdir(exist_ok=True)
        for file in dist.files or []:
            filename = Path(str(file)).name.lower()
            if not (filename.startswith(('license', 'licence', 'copying')) or filename in ('notice', 'notice.txt', 'authors.md')):
                continue
            source = Path(dist.locate_file(file))
            if source.is_file():
                relative = str(file).replace('/', '__').replace('\\', '__')
                shutil.copyfile(source, target / relative)
    (licenses / 'VERSIONS.txt').write_text('\n'.join(inventory) + '\n', encoding='utf-8')
    python_license = Path(sys.base_prefix) / 'LICENSE.txt'
    if python_license.exists():
        shutil.copyfile(python_license, licenses / 'PYTHON-LICENSE.txt')


if __name__ == '__main__':
    icon()
    collect_licenses()
    print('Application icon and dependency license inventory prepared.')
