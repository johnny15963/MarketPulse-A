import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEvent, QObject, Signal, Qt
from PySide6.QtWidgets import QApplication

from windows_app.app import Controller
from windows_app.process_guard import WindowsJob
from windows_app.store import Store
from windows_app.ui import MainWindow


class ApplicationState(QObject):
    applicationStateChanged=Signal(object)
    aboutToQuit=Signal()

    def __init__(self):
        super().__init__()
        self.state=Qt.ApplicationState.ApplicationInactive

    def applicationState(self):
        return self.state


class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        store=Store(Path(self.temp.name)/'market.db')
        store.initialize()
        self.window=MainWindow()
        self.window.show()
        self.qt.processEvents()
        self.app=ApplicationState()
        self.controller=Controller(self.app,self.window,store)
        self.controller.timer.stop()

    def tearDown(self):
        self.controller.shutdown()
        self.window.close()
        self.window.deleteLater()
        self.qt.sendPostedEvents(self.window, QEvent.Type.DeferredDelete)
        self.temp.cleanup()

    def test_foreground_resume_once_background_and_lock_pause(self):
        with patch.object(self.controller,'refresh') as refresh,patch.object(self.controller,'stop_jobs') as stop:
            self.controller.activity()
            refresh.assert_not_called()
            self.app.state=Qt.ApplicationState.ApplicationActive
            self.controller.activity()
            self.controller.activity()
            self.assertEqual(refresh.call_count,1)
            self.controller.system_locked=True
            self.controller.activity()
            self.assertEqual(stop.call_count,1)
            self.assertFalse(self.controller.active)
            self.controller.system_locked=False
            self.controller.activity()
            self.assertEqual(refresh.call_count,2)
            self.app.state=Qt.ApplicationState.ApplicationInactive
            self.controller.activity()
            self.assertEqual(stop.call_count,2)

    def test_no_duplicate_worker_and_pause_reaps_actual_child(self):
        self.controller.active=True
        self.controller.start_job('live')
        first=self.controller.jobs['live'][0]
        first.waitForStarted(5000)
        self.controller.start_job('live')
        self.assertIs(first,self.controller.jobs['live'][0])
        self.controller.stop_jobs()
        self.assertFalse(self.controller.jobs)
        self.assertEqual(first.state(),first.ProcessState.NotRunning)

    def test_offline_never_starts_network(self):
        self.controller.offline=True
        self.app.state=Qt.ApplicationState.ApplicationActive
        with patch.object(self.controller,'start_job') as start:
            self.controller.activity()
            self.controller.refresh()
            self.controller.tick()
            start.assert_not_called()

    def test_status_uses_latest_job_and_failed_exit_is_visible(self):
        from unittest.mock import MagicMock
        from windows_app.core import now
        with self.controller.store.connect() as db:
            db.execute('INSERT INTO marks VALUES(?,?,?,?,?)',('job:live','2026-01-01','idle','old job','2026-01-01T12:00:00+08:00'))
        self.controller.store.mark('job:live',now().date().isoformat(),'running','latest job')
        process,guard=MagicMock(),MagicMock()
        self.controller.jobs['live']=(process,guard)
        view=self.controller.render()
        self.assertIn('latest job',view['status'])
        self.assertNotIn('old job',view['status'])
        self.controller.finished('live',process,1)
        self.assertIn('同步进程未完成',self.controller.render()['status'])


@unittest.skipUnless(os.name=='nt','Windows job object')
class ProcessGuardTests(unittest.TestCase):
    def test_closing_job_terminates_only_assigned_worker_tree(self):
        guard=WindowsJob()
        with tempfile.TemporaryDirectory() as temp:
            pidfile=Path(temp)/'child.txt'
            # The gate ensures the descendant is started after the parent joins the job.
            gate=Path(temp)/'go'
            code='import subprocess,time,pathlib,sys\np=pathlib.Path(sys.argv[1])\nwhile not p.exists(): time.sleep(.01)\nc=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"],creationflags=0x08000000)\npathlib.Path(sys.argv[2]).write_text(str(c.pid))\ntime.sleep(60)'
            process=subprocess.Popen([sys.executable,'-c',code,str(gate),str(pidfile)],creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                guard.assign(process.pid)
                gate.touch()
                deadline=time.monotonic()+5
                while not pidfile.exists() and time.monotonic()<deadline:
                    time.sleep(.02)
                self.assertTrue(pidfile.exists())
                import ctypes
                from ctypes import wintypes
                api=ctypes.WinDLL('kernel32',use_last_error=True)
                api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
                api.OpenProcess.restype=wintypes.HANDLE
                api.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
                api.WaitForSingleObject.restype=wintypes.DWORD
                api.CloseHandle.argtypes=[wintypes.HANDLE]
                handle=api.OpenProcess(0x100000,False,int(pidfile.read_text()))
                self.assertTrue(handle)
                try:
                    guard.close()
                    process.wait(timeout=5)
                    self.assertEqual(api.WaitForSingleObject(handle,5000),0)
                finally:
                    api.CloseHandle(handle)
            finally:
                guard.close()
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)


if __name__=='__main__':
    unittest.main()
