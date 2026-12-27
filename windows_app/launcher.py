"""Frozen and source entry points share the same worker and database implementation."""
import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import multiprocessing
import os
from pathlib import Path
import sys
import time


def arguments():
    parser = argparse.ArgumentParser(description='市场量能 · 本机行情库')
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--database', type=Path)
    parser.add_argument('--worker', choices=('live', 'history'))
    parser.add_argument('--date')
    parser.add_argument('--revise', action='store_true')
    parser.add_argument('--offline', action='store_true', help='使用本机行情和自选股，停用联网采集和查名')
    parser.add_argument('--self-test', type=Path, help='离屏启动界面并向指定目录写入诊断结果和截图')
    parser.add_argument('--native-ui', action='store_true', help='自检时使用隐藏的原生Windows窗口')
    parser.add_argument('--check-worker', action='store_true', help='自检时验证Qt子进程真实分时入库')
    parser.add_argument('--check-sector', action='store_true', help='自检时联网读取首个非空板块的个股分时')
    return parser.parse_args()


def default_data_dir():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData' / 'Local'))) / 'MarketPulse'


def main():
    args = arguments()
    folder = args.data_dir or default_data_dir()
    database = args.database or folder / 'market.db'
    folder = database.parent
    folder.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(handlers=[RotatingFileHandler(folder / ('worker-'+args.worker+'.log' if args.worker else 'application.log'), maxBytes=500000, backupCount=2, encoding='utf-8')], level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    from windows_app.store import Store
    store = Store(database)
    store.initialize()
    if args.worker:
        from windows_app.feeds import HttpMarketFeed
        from windows_app.sync import SyncEngine
        from windows_app.core import valid_day
        if args.date and not valid_day(args.date):
            raise ValueError('历史日期格式无效')
        try:
            SyncEngine(store, HttpMarketFeed(), deadline=time.monotonic() + (65 if args.worker == 'live' else 570)).run(args.worker, args.date, args.revise)
            return 0
        except Exception:
            logging.exception('同步任务未完成')
            return 1
    if args.self_test:
        os.environ['QT_QPA_PLATFORM'] = 'windows' if args.native_ui else 'offscreen'
        if os.name == 'nt':
            os.environ.setdefault('QT_QPA_FONTDIR', str(Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'))
    # The SVG is light enough for software rendering, including on remote desktops.
    os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS', '--disable-gpu')
    from windows_app.app import run_app
    return run_app(store, offline=args.offline or bool(args.self_test), diagnostics=args.self_test,
                   check_worker=args.check_worker, check_sector=args.check_sector and not args.offline)


if __name__ == '__main__':
    multiprocessing.freeze_support()
    try:
        sys.exit(main())
    except Exception as exc:
        logging.exception('启动失败')
        if '--worker' not in sys.argv and '--self-test' not in sys.argv:
            try:
                from PySide6.QtWidgets import QApplication, QMessageBox
                application = QApplication.instance() or QApplication([])
                QMessageBox.critical(None, '市场量能启动失败', str(exc))
            except Exception:
                pass
        raise
