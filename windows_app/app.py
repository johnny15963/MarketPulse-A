import json
import logging
from pathlib import Path
import sys
import time

from PySide6.QtCore import QObject, QProcess, QTimer, QLockFile, Qt, QAbstractNativeEventFilter, QEvent
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from . import __version__
from .core import now, parse_stamp
from .process_guard import WindowsJob
from .schedule import live_due, milliseconds_to_next_minute, minute_slot
from .ui import MainWindow
from .view import DEFAULT_INDEX_OVERLAYS, make_view


class SessionEvents(QAbstractNativeEventFilter):
    """Windows lock notifications are independent of window focus changes."""

    WM_WTSSESSION_CHANGE = 0x02B1

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.api, self.hwnd = None, None
        if sys.platform == 'win32' and QApplication.platformName() == 'windows':
            import ctypes
            from ctypes import wintypes
            self.api = ctypes.WinDLL('wtsapi32', use_last_error=True)
            self.api.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
            self.api.WTSRegisterSessionNotification.restype = wintypes.BOOL
            self.api.WTSUnRegisterSessionNotification.argtypes = [wintypes.HWND]
            self.hwnd = int(controller.window.winId())
            if not self.api.WTSRegisterSessionNotification(self.hwnd, 0):
                raise ctypes.WinError(ctypes.get_last_error())

    def nativeEventFilter(self, event_type, message):
        if self.hwnd:
            import ctypes
            from ctypes import wintypes
            msg = wintypes.MSG.from_address(int(message))
            if msg.hWnd == self.hwnd and msg.message == self.WM_WTSSESSION_CHANGE and msg.wParam in (7, 8):
                self.controller.system_locked = msg.wParam == 7
                self.controller.activity()
        return False, 0

    def close(self):
        if self.api and self.hwnd:
            self.api.WTSUnRegisterSessionNotification(self.hwnd)
            self.hwnd = None


class Controller(QObject):
    def __init__(self, application, window, store, offline=False):
        super().__init__(window)
        self.application, self.window, self.store = application, window, store
        self.offline, self.active, self.closing = offline, False, False
        self.system_locked = False
        self.selected, self.jobs = None, {}
        self.index_overlays = set(DEFAULT_INDEX_OVERLAYS)
        self.last_live_minute, self.notice = None, ''
        window.refreshRequested.connect(self.refresh)
        window.daySelected.connect(self.select_day)
        window.indexToggled.connect(self.toggle_index)
        application.applicationStateChanged.connect(self.activity)
        application.aboutToQuit.connect(self.shutdown)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.minute_timer = QTimer(self)
        self.minute_timer.setSingleShot(True)
        self.minute_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.minute_timer.timeout.connect(self.refresh_on_minute)
        if not self.offline:
            self.minute_timer.start(milliseconds_to_next_minute(now()))
        self.render()

    def activity(self, state=None):
        active = (not self.closing and not self.system_locked and not self.offline and self.window.isVisible()
                  and not self.window.isMinimized() and self.application.applicationState() == Qt.ApplicationState.ApplicationActive)
        if active == self.active:
            return
        self.active = active
        if active and self.selected is None:
            self.refresh()
        else:
            self.stop_jobs()
            self.render()

    def start_job(self, mode):
        if mode in self.jobs or not self.active:
            return
        process = QProcess(self)
        try:
            guard = WindowsJob()
        except Exception as exc:
            self.notice = '无法建立同步任务保护：'+str(exc)
            process.deleteLater()
            return
        self.jobs[mode] = (process, guard)
        command = [] if getattr(sys, 'frozen', False) else ['-m', 'windows_app.launcher']
        command += ['--worker', mode, '--database', str(self.store.path.resolve())]
        process.setProgram(sys.executable)
        process.setArguments(command)
        process.setWorkingDirectory(str(Path(__file__).resolve().parent.parent))
        process.setStandardOutputFile(QProcess.nullDevice())
        process.setStandardErrorFile(QProcess.nullDevice())
        def started():
            try:
                guard.assign(int(process.processId()))
            except Exception as exc:
                self.notice = '同步任务保护失败，已停止本轮更新：'+str(exc)
                self.stop_job(mode)
        process.started.connect(started)
        process.finished.connect(lambda code, status: self.finished(mode, process, code))
        process.errorOccurred.connect(lambda error: self.finished(mode, process, -1) if error == QProcess.ProcessError.FailedToStart else None)
        deadline = QTimer(process)
        deadline.setSingleShot(True)
        deadline.timeout.connect(lambda: self.stop_job(mode, '本轮同步超时，已保存批次保留，稍后补缺'))
        deadline.start(75000)
        moment = now()
        self.store.mark('job:'+mode, moment.date().isoformat(), 'running', '正在启动同步任务')
        self.last_live_minute = minute_slot(moment)
        process.start()

    def finished(self, mode, process, code):
        if mode not in self.jobs or self.jobs[mode][0] is not process:
            return
        _, guard = self.jobs.pop(mode)
        guard.close()
        if code:
            self.notice = '同步进程未完成，已保存批次保留；请刷新重试，详情见数据目录日志。'
            self.store.mark('job:'+mode, now().date().isoformat(), 'error', self.notice)
        process.deleteLater()
        self.render()

    def stop_job(self, mode, message='窗口不在前台，同步已暂停；已保存批次保留'):
        job = self.jobs.pop(mode, None)
        if job:
            process, guard = job
            guard.close()
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
                process.waitForFinished(1500)
            self.store.mark('job:'+mode, now().date().isoformat(), 'paused', message)
            if message != '窗口不在前台，同步已暂停；已保存批次保留':
                self.notice = message
            process.deleteLater()

    def stop_jobs(self):
        for mode in list(self.jobs):
            self.stop_job(mode)

    def refresh(self):
        self.notice = ''
        if not self.offline and self.active:
            self.start_job('live')
        self.render()

    def select_day(self, day):
        self.stop_jobs()
        self.selected = day
        if day is None:
            self.refresh()
        else:
            self.notice = ''
            self.render()

    def toggle_index(self, index, checked):
        if checked:
            self.index_overlays.add(index)
        else:
            self.index_overlays.discard(index)
        self.render()

    def tick(self):
        self.activity()
        self.render()

    def refresh_on_minute(self):
        moment = now()
        self.minute_timer.start(milliseconds_to_next_minute(moment))
        if self.active and self.selected is None and live_due(moment, self.last_live_minute):
            self.start_job('live')

    def render(self):
        local = self.store.view(self.selected, minutes_only=True)
        if self.selected not in local['sessions']:
            self.selected = None
        view = make_view(local, self.selected, index_overlays=self.index_overlays)
        view['busy'] = bool(self.jobs)
        latest = {}
        for row in local['marks']:
            category = row['category']
            if category.startswith('job:') and category[4:] in self.jobs:
                if category not in latest or parse_stamp(row['checkedAt']) >= parse_stamp(latest[category]['checkedAt']):
                    latest[category] = row
        jobs = [row['message'] for row in latest.values()]
        if jobs:
            status = ' · '.join(jobs)
        elif self.offline:
            status = '离线查看本机分时'
        elif self.selected:
            status = '历史回看 · 返回最新后恢复自动更新'
        elif self.active:
            status = f"{view['phase']} · 前台盘中按整分刷新"
        else:
            status = '同步已暂停，返回本窗口后检查更新'
        view['status'] = self.notice or status
        self.window.render(view)
        return view

    def shutdown(self):
        self.closing = True
        self.timer.stop()
        self.minute_timer.stop()
        self.stop_jobs()


def run_app(store, offline=False, diagnostics=None, check_worker=False):
    application = QApplication(sys.argv[:1])
    application.setApplicationName('MarketPulse')
    application.setOrganizationName('MarketPulse')
    application.setApplicationVersion(__version__)
    lock = QLockFile(str(store.path)+'.lock')
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        if diagnostics:
            raise RuntimeError('同一数据库已在另一窗口打开')
        QMessageBox.information(None, '市场量能', '此行情库已经打开，请切换到已有窗口。')
        return 0
    window = MainWindow()
    if diagnostics and QApplication.platformName() == 'windows':
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    icon = Path(__file__).parent / 'assets' / 'market.ico'
    window.setWindowIcon(QIcon(str(icon)))
    controller = Controller(application, window, store, offline)
    window.show()
    session_events = SessionEvents(controller)
    application.installNativeEventFilter(session_events)
    QTimer.singleShot(0, controller.activity)
    if diagnostics:
        diagnostics.mkdir(parents=True, exist_ok=True)
        def capture(payload):
            try:
                from py_mini_racer import MiniRacer
                with MiniRacer() as js:
                    v8 = js.eval('6 * 7')
                view = controller.render()
                window.grab().save(str(diagnostics / 'window.png'))
                with store.connect(True) as db:
                    integrity = db.execute('PRAGMA quick_check').fetchone()[0]
                panel = json.loads(payload) if payload else None
                if not panel or panel['titles'] != ['市场量能']:
                    raise RuntimeError(f'市场量能页面未正确渲染：{panel}')
                result = {'version': __version__, 'frozen': bool(getattr(sys, 'frozen', False)), 'platform': application.platformName(), 'session_notifications': bool(session_events.hwnd), 'database': str(store.path.resolve()), 'integrity': integrity, 'v8': v8, 'has_data': view['has_data'], **panel}
                result.update(window_size=[window.width(), window.height()], chart_zoom=window.energy_view.zoomFactor())
                result['index_overlays'] = [key for key, toggle in window.index_toggles.items() if toggle.isChecked()]
                result['date_options'] = [window.date_combo.itemText(i) for i in range(window.date_combo.count())]
                result['buttons'] = [button.text() for button in window.findChildren(QPushButton)]
                if check_worker:
                    with store.connect(True) as db:
                        result['worker_minute_rows'] = db.execute('SELECT COUNT(*) FROM minutes').fetchone()[0]
                    if not result['worker_minute_rows']:
                        raise RuntimeError('Qt子进程未入库任何分时数据')
                (diagnostics / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            except Exception:
                logging.exception('自检失败')
                application.exit(1)
                return
            application.quit()
        controller.timer.stop()
        if check_worker:
            def launch_check():
                controller.active = True
                controller.start_job('live')
            QTimer.singleShot(100, launch_check)
        watcher = QTimer(window)
        started_at = time.monotonic()
        def watch():
            if window.energy_rendered and not controller.jobs:
                watcher.stop()
                window.energy_view.page().runJavaScript('''JSON.stringify({
                    titles: Array.from(document.querySelectorAll('h2'), h => h.textContent),
                    plot_count: document.querySelectorAll('svg.energy-chart').length,
                    index_paths: [...document.querySelectorAll('path.all-a-line, path.average-price-line')]
                        .map(path => path.getAttribute('class').split(' ').pop()),
                    index_legends: [...document.querySelectorAll('line.average-price-line, line.all-a-line')]
                        .map(line => line.nextElementSibling.textContent),
                    note_count: document.querySelectorAll('.energy-note').length,
                    checkpoint_rows: document.querySelectorAll('.energy-panel tbody tr').length,
                    amount: document.querySelector('.energy-totals strong')?.textContent
                })''', capture)
            elif time.monotonic() - started_at > (85 if check_worker else 20):
                logging.error('市场量能自检等待超时')
                application.exit(1)
        watcher.timeout.connect(watch)
        watcher.start(700)
    code = application.exec()
    application.removeNativeEventFilter(session_events)
    session_events.close()
    window.deleteLater()
    application.sendPostedEvents(window, QEvent.Type.DeferredDelete)
    lock.unlock()
    return code
