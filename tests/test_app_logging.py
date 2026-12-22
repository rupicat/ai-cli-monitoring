from pathlib import Path
import logging
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from monitor_app.app_logging import run_logged


class AppLoggingTests(unittest.TestCase):
    def read_log(self, directory):
        paths = [p for p in Path(directory).glob('*.log') if p.is_file()]
        self.assertEqual(len(paths), 1)
        self.assertEqual(paths[0].name, 'usage.log')
        return paths[0].read_text(encoding='utf-8')

    def test_normal_lifecycle_and_nested_entry_use_one_file_without_background_work(self):
        original_hook, original_error_hook = threading.excepthook, sys.excepthook
        def app():
            return run_logged(lambda: 0)
        with TemporaryDirectory() as directory, patch("monitor_app.app_logging.threading.Thread") as worker:
            self.assertEqual(run_logged(app, directory), 0)
            worker.assert_not_called()
            log = self.read_log(directory)
        self.assertEqual(log.count('APP_START'), 1)
        self.assertEqual(log.count('APP_EXIT'), 1)
        self.assertIn('status=normal code=0', log)
        self.assertIn('pid=', log)
        self.assertEqual((threading.excepthook, sys.excepthook), (original_hook, original_error_hook))

    def test_unhandled_error_records_traceback_and_propagates(self):
        def crash():
            raise ValueError('diagnostic test')
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, 'diagnostic test'):
                run_logged(crash, directory)
            log = self.read_log(directory)
        self.assertIn('APP_UNHANDLED_ERROR', log)
        self.assertIn('Traceback', log)
        self.assertIn('ValueError: diagnostic test', log)
        self.assertIn('status=exception code=1', log)

    def test_failed_return_and_system_exit_are_not_normal(self):
        for result in (1, 'system-exit'):
            with self.subTest(result=result), TemporaryDirectory() as directory:
                def app():
                    if result == 'system-exit':
                        raise SystemExit(2)
                    return result
                if result == 'system-exit':
                    with self.assertRaises(SystemExit):
                        run_logged(app, directory)
                else:
                    self.assertEqual(run_logged(app, directory), 1)
                self.assertIn('status=error', self.read_log(directory))

    def test_worker_and_qt_callback_errors_are_logged_without_a_console(self):
        from PySide6.QtCore import QTimer
        from tests.qt_support import qt_application

        def app():
            def worker():
                raise RuntimeError('worker test')
            thread = threading.Thread(target=worker, name='TestWorker')
            thread.start()
            thread.join()

            def callback():
                raise ValueError('callback test')
            loop = qt_application()
            QTimer.singleShot(0, callback)
            QTimer.singleShot(0, loop.quit)
            loop.exec()
            return 0
        with TemporaryDirectory() as directory, patch.object(sys, 'stderr', None):
            run_logged(app, directory)
            log = self.read_log(directory)
        self.assertIn('THREAD_ERROR name=TestWorker', log)
        self.assertIn('RuntimeError: worker test', log)
        self.assertIn('QT_CALLBACK_ERROR', log)
        self.assertIn('ValueError: callback test', log)

    def test_handled_startup_failure_keeps_traceback(self):
        from monitor_app import ai_cli_monitor
        with TemporaryDirectory() as directory, \
             patch.object(sys, 'argv', ['ai_cli_monitor.py', '--once']), \
             patch('monitor_app.ai_cli_monitor.CodexAppServer', side_effect=ai_cli_monitor.UsageError('startup test')):
            self.assertEqual(run_logged(ai_cli_monitor._main, directory), 1)
            log = self.read_log(directory)
        self.assertIn('APP_OPERATION_ERROR', log)
        self.assertIn('startup test', log)
        self.assertIn('status=error code=1', log)

    def test_duplicate_launch_and_tray_restart_relaunches(self):
        from monitor_app import ai_cli_monitor
        # 실제 창은 실행 중인 앱의 중복 실행 잠금을 건드리므로 창이 끝난 결과만 대신함
        for acquired in (True, False):
            with self.subTest(acquired=acquired), TemporaryDirectory() as directory, \
                 patch.object(sys, 'argv', ['ai_cli_monitor.py']), \
                 patch('monitor_app.process_job.relaunch') as relaunch, \
                 patch('monitor_app.ai_cli_monitor.main_gui',
                       return_value='restart' if acquired else 'already_running') as gui:
                old_log = Path(directory) / 'usage.log'
                old_log.write_text('previous session', encoding='utf-8')
                self.assertEqual(run_logged(ai_cli_monitor._main, directory), 0)
                log = self.read_log(directory)
                self.assertNotIn('previous session', log)
                self.assertEqual(log.count('APP_START'), 1)
                self.assertIn('LOG_RESET reason=launch', log)
                if acquired:
                    self.assertIn('APP_EXIT status=normal', log)
                else:
                    self.assertIn('EXISTING_INSTANCE_SHOWN', log)
                    self.assertIn('DUPLICATE_LAUNCH_EXIT status=normal', log)
                    self.assertNotIn(' APP_EXIT ', log)
            # 재시작은 같은 프로세스에서 화면만 다시 만들지 않고 새 프로세스를 띄움
            self.assertEqual(gui.call_count, 1)
            self.assertEqual(relaunch.call_count, 1 if acquired else 0)

    def test_new_launch_clears_contents_without_replacing_the_file(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'usage.log'
            path.write_text('previous session', encoding='utf-8')
            identity = path.stat().st_ino
            run_logged(lambda: logging.info('FIRST_LAUNCH_ONLY'), directory)
            self.assertIn('FIRST_LAUNCH_ONLY', self.read_log(directory))
            run_logged(lambda: logging.info('SECOND_LAUNCH_ONLY'), directory)
            log = self.read_log(directory)
            self.assertNotIn('previous session', log)
            self.assertNotIn('FIRST_LAUNCH_ONLY', log)
            self.assertIn('SECOND_LAUNCH_ONLY', log)
            self.assertEqual(path.stat().st_ino, identity)

    def test_hard_exit_leaves_start_without_false_clean_exit(self):
        source = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as directory:
            code = ('import os; from monitor_app.app_logging import run_logged; '
                    'run_logged(lambda: os._exit(17), '
                    f'log_dir={directory!r})')
            result = subprocess.run([sys.executable, '-c', code], cwd=source, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 17)
            log = self.read_log(directory)
        self.assertIn('APP_START', log)
        self.assertNotIn('APP_EXIT', log)


if __name__ == '__main__':
    unittest.main()
