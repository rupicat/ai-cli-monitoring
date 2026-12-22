"""Exercise the Windows and macOS integration with the native API replaced by fakes."""

import ctypes
from ctypes import wintypes
import importlib
from pathlib import Path
import queue
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from monitor_app.os_integration import windows_app_switch, windows_caption, windows_instance, windows_topmost
from monitor_app.os_integration.activate_service import activate_service
from monitor_app.service_focus import ServiceFocus

ALREADY_EXISTS = 183
HANDLE_RESULTS = {"CreateMutexW", "CreateEventW", "OpenEventW", "OpenProcess", "SetWinEventHook"}
LOCK_NAME = "AiCliMonitorTray-ef5de097fce1dabb3de7f669"  # "AiCliMonitorTray-" + sha256("monitor.py")[:24]


class NativeFunction:
    """Like a ctypes function, it refuses a call that does not match its declared signature."""

    def __init__(self, name, call):
        self._name, self._call = name, call

    def __call__(self, *arguments):
        declared = getattr(self, "argtypes", None)
        assert declared is not None and hasattr(self, "restype"), f"{self._name} has no declared signature"
        assert len(arguments) == len(declared), f"{self._name} takes {len(declared)} arguments, got {len(arguments)}"
        if self._name in HANDLE_RESULTS:
            assert self.restype is wintypes.HANDLE, f"{self._name} would truncate its handle on 64-bit Windows"
        return self._call(*arguments)


class FakeLibrary:
    def __init__(self, implementation):
        self._implementation, self._functions = implementation, {}

    def __getattr__(self, name):
        if name not in self._functions:
            self._functions[name] = NativeFunction(name, getattr(self._implementation, name))
        return self._functions[name]


class FakeKernel:
    """Named mutexes and events of one Windows session, shared by every lock in a test."""

    def __init__(self):
        self.guard = threading.Lock()
        self.named = {}  # name -> [open handle count, event or None]
        self.handles = {}  # handle -> (name, event, manual reset)
        self.last_error = 0
        self.next_handle = 100
        self.process_paths = {}
        self.wait_fails = False

    def _open(self, name, event, manual_reset=False):
        self.next_handle += 1
        self.handles[self.next_handle] = (name, event, manual_reset)
        if name is not None:
            self.named.setdefault(name, [0, event])[0] += 1
        return self.next_handle

    def CreateMutexW(self, _security, _owned, name):
        with self.guard:
            self.last_error = ALREADY_EXISTS if name in self.named else 0
            return self._open(name, None)

    def CreateEventW(self, _security, manual_reset, _signaled, name):
        with self.guard:
            event = self.named[name][1] if name in self.named else threading.Event()
            return self._open(name, event, bool(manual_reset))

    def OpenEventW(self, _access, _inherit, name):
        with self.guard:
            return self._open(name, self.named[name][1]) if name in self.named else None

    def SetEvent(self, handle):
        self.handles[handle][1].set()
        return 1

    def WaitForMultipleObjects(self, count, handles, wait_all, _timeout):
        assert not wait_all, "the listener must wake for either handle"
        if self.wait_fails:
            return 0xFFFFFFFF
        while True:
            with self.guard:
                for index in range(count):
                    _name, event, manual_reset = self.handles[handles[index]]
                    if event.is_set():
                        if not manual_reset:
                            event.clear()
                        return index
            time.sleep(.005)

    def CloseHandle(self, handle):
        with self.guard:
            name, _event, _manual_reset = self.handles.pop(handle)
            if name is not None:
                self.named[name][0] -= 1
                if not self.named[name][0]:
                    del self.named[name]
        return 1

    def GetCurrentThreadId(self):
        return 5

    def OpenProcess(self, _access, _inherit, pid):
        return self._open(None, None) if pid in self.process_paths else None

    def QueryFullProcessImageNameW(self, _handle, _flags, buffer, _size):
        buffer.value = self.current_path
        return 1


class FakeUser:
    """A message queue whose GetMessageW runs the foreground hook, as Windows does while a thread waits."""

    def __init__(self, kernel, *, hook=77):
        self.kernel, self.hook_handle = kernel, hook
        self.messages = queue.Queue()
        self.callback = None
        self.foreground = 0
        self.unhooked = []
        self.may_start = threading.Event()  # Cleared by a test to hold the watch thread before its hook.
        self.may_start.set()
        self.in_message_loop = threading.Event()
        self.visible_windows, self.minimized_windows, self.buttons_down = set(), set(), set()
        self.restacked, self.restack_works = [], True  # SetWindowPos calls
        self.windows, self.window_styles = [], {}
        self.activation_calls = []
        self.restore_works = self.foreground_works = True

    def bring_to_front(self, pid):
        self.foreground = pid
        self.messages.put(("foreground", pid))

    def PeekMessageW(self, *_arguments):
        self.may_start.wait(5)
        return 0

    def SetWinEventHook(self, first, last, _module, callback, _process, _thread, flags):
        self.hook_arguments, self.callback = (first, last, flags), callback
        return self.hook_handle

    def UnhookWinEvent(self, hook):
        self.unhooked.append(hook)
        return 1

    def GetMessageW(self, *_arguments):
        self.in_message_loop.set()
        message = self.messages.get()
        if message == windows_app_switch.WM_QUIT:
            return 0
        if message == "failure":
            return -1
        self.callback(self.hook_handle, 3, message[1], 0, 0, 0, 0)
        return 1

    def TranslateMessage(self, _message):
        return 0

    def DispatchMessageW(self, _message):
        return 0

    def PostThreadMessageW(self, thread, message, _wparam, _lparam):
        if thread != self.kernel.GetCurrentThreadId():
            return 0
        self.messages.put(message)
        return 1

    def GetAsyncKeyState(self, key):
        return -0x8000 if key in self.buttons_down else 0

    def IsWindowVisible(self, hwnd):
        return getattr(hwnd, "value", hwnd) in self.visible_windows

    def IsIconic(self, hwnd):
        return getattr(hwnd, "value", hwnd) in self.minimized_windows

    def SetWindowPos(self, hwnd, after, *place_and_flags):
        self.restacked.append((hwnd.value, ctypes.c_ssize_t(after.value).value, place_and_flags))
        return self.restack_works

    def GetForegroundWindow(self):
        return self.foreground

    def GetWindowThreadProcessId(self, hwnd, pid):
        pid._obj.value = hwnd  # The fake gives every window the pid of its handle.
        self.kernel.current_path = self.kernel.process_paths.get(hwnd, "")
        return 1


    def EnumWindows(self, callback, data):
        for hwnd in self.windows:
            if not callback(hwnd, data):
                return 0
        return 1

    def GetWindowLongW(self, hwnd, index):
        assert index == -20  # GWL_EXSTYLE
        return self.window_styles.get(hwnd, 0)

    def ShowWindowAsync(self, hwnd, command):
        self.activation_calls.append(("show", hwnd, command))
        return self.restore_works

    def SetForegroundWindow(self, hwnd):
        self.activation_calls.append(("foreground", hwnd))
        return self.foreground_works


class WindowsApiTestCase(unittest.TestCase):
    def setUp(self):
        self.kernel = FakeKernel()
        self.user = FakeUser(self.kernel)
        libraries = {"kernel32": FakeLibrary(self.kernel), "user32": FakeLibrary(self.user)}

        def load(name, use_last_error=False):
            self.assertTrue(use_last_error, "get_last_error needs use_last_error=True")
            return libraries[name]

        for name, value in (
            ("WinDLL", load),
            ("WINFUNCTYPE", lambda *_types: lambda function: function),
            ("set_last_error", lambda value: setattr(self.kernel, "last_error", value)),
            ("get_last_error", lambda: self.kernel.last_error),
            ("WinError", lambda code=0: OSError(code, "fake Windows error")),
        ):
            patcher = patch.object(ctypes, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)


class InstanceLockTests(WindowsApiTestCase):
    def lock(self, identity="monitor.py"):
        requests = queue.Queue()
        lock = windows_instance.InstanceLock(identity, lambda: requests.put("show"))
        self.addCleanup(lock.close)
        return lock, requests

    def test_second_launch_fails_and_the_first_gets_one_show_request(self):
        first, first_requests = self.lock()
        second, second_requests = self.lock()
        self.assertTrue(first.acquire())
        self.assertTrue(first.held)
        self.assertFalse(second.acquire())
        self.assertFalse(second.held)
        self.assertEqual(first_requests.get(timeout=2), "show")
        with self.assertRaises(queue.Empty):
            first_requests.get(timeout=.1)
        self.assertTrue(second_requests.empty())

        second.close()
        first.close()
        self.assertFalse(first.held)
        self.assertEqual((self.kernel.handles, self.kernel.named), ({}, {}))
        self.assertNotIn("InstanceShowRequests", [thread.name for thread in threading.enumerate()])
        # The next launch is a first launch again.
        third, _requests = self.lock()
        self.assertTrue(third.acquire())

    def test_each_script_and_mode_has_its_own_lock(self):
        app, app_requests = self.lock("monitor.py")
        demo, demo_requests = self.lock("monitor.py:demo")
        self.assertTrue(app.acquire())
        self.assertTrue(demo.acquire())
        self.assertTrue(app_requests.empty() and demo_requests.empty())

    def test_the_mutex_and_the_show_event_share_the_instance_name(self):
        self.assertEqual(windows_instance.instance_name("monitor.py"), LOCK_NAME)
        first, _requests = self.lock()
        self.assertTrue(first.acquire())
        self.assertEqual(set(self.kernel.named), {"Local\\" + LOCK_NAME, "Local\\" + LOCK_NAME + "-Show"})

    def test_first_launch_that_never_listens_is_reported(self):
        self.kernel.CreateMutexW(None, False, "Local\\" + LOCK_NAME)
        second, _requests = self.lock()
        with patch.object(windows_instance.time, "sleep") as sleep, self.assertLogs(level="WARNING") as logs:
            self.assertFalse(second.acquire())
        self.assertEqual(sleep.call_count, 40)
        self.assertIn("INSTANCE_SHOW_REQUEST_UNDELIVERED", logs.output[0])

    def test_broken_listener_stops_taking_requests_it_cannot_serve(self):
        self.kernel.wait_fails = True
        first, requests = self.lock()
        with self.assertLogs(level="WARNING") as logs:
            self.assertTrue(first.acquire())
            deadline = time.monotonic() + 2
            while "Local\\" + LOCK_NAME + "-Show" in self.kernel.named and time.monotonic() < deadline:
                time.sleep(.005)
            # The next launch finds no event and reports that nobody listens.
            with patch.object(windows_instance.time, "sleep"):
                self.assertFalse(self.lock()[0].acquire())
        self.assertIn("INSTANCE_SHOW_WAIT_FAILED", logs.output[0])
        self.assertIn("INSTANCE_SHOW_REQUEST_UNDELIVERED", logs.output[-1])
        self.assertTrue(requests.empty())
        first.close()
        self.assertEqual((self.kernel.handles, self.kernel.named), ({}, {}))

    def test_stuck_listener_keeps_its_handles_through_repeated_close(self):
        entered, release = threading.Event(), threading.Event()
        first = windows_instance.InstanceLock("monitor.py", lambda: (entered.set(), release.wait(5)))
        self.assertTrue(first.acquire())
        self.assertFalse(self.lock()[0].acquire())
        self.assertTrue(entered.wait(2))  # The listener is now busy inside the callback.
        with patch.object(threading.Thread, "join", lambda thread, timeout=None: None), \
                self.assertLogs(level="WARNING") as logs:
            first.close()
            first.close()
        self.assertEqual([line.split(":")[-1] for line in logs.output], ["INSTANCE_LISTENER_STUCK"] * 2)
        self.assertFalse(first.held)  # The mutex is released so a restart can take it.
        self.assertEqual(len(self.kernel.handles), 2)  # The stop and show events stay open under the thread.
        release.set()
        first.close()
        self.assertEqual((self.kernel.handles, self.kernel.named), ({}, {}))

    def test_failing_show_callback_keeps_the_listener_alive(self):
        calls, handled = queue.Queue(), []

        def on_show_request():
            handled.append("show")
            calls.put("show")
            if len(handled) == 1:
                raise RuntimeError("window is gone")

        first = windows_instance.InstanceLock("monitor.py", on_show_request)
        self.addCleanup(first.close)
        self.assertTrue(first.acquire())
        with self.assertLogs(level="ERROR") as logs:
            self.assertFalse(self.lock()[0].acquire())
            self.assertEqual(calls.get(timeout=2), "show")
            # The second request is handled after the first failure was logged.
            self.assertFalse(self.lock()[0].acquire())
            self.assertEqual(calls.get(timeout=2), "show")
        self.assertIn("INSTANCE_SHOW_REQUEST_FAILED", logs.output[0])


class AppSwitchWatchTests(WindowsApiTestCase):
    def setUp(self):
        super().setUp()
        self.kernel.process_paths = {
            1: r"C:\Apps\Claude.exe",
            2: r"C:\Apps\Antigravity.exe",
            3: r"C:\WindowsApps\OpenAI.Codex_26_x64\app\ChatGPT.exe",
            4: r"C:\WindowsApps\OpenAI.ChatGPT_1_x64\app\ChatGPT.exe",
            5: r"C:\WindowsApps\OpenAI.Codex_26_x64\app\resources\codex.exe",
        }
        self.events = queue.Queue()
        self.watch = windows_app_switch.AppSwitchWatch()
        self.addCleanup(self.watch.stop)

    def start(self):
        return self.watch.start(self.events.put, on_foreground=lambda: self.events.put("foreground"))

    def test_ai_app_in_front_reports_its_service_after_the_foreground_change(self):
        self.assertTrue(self.start())
        self.assertTrue(self.watch.hooked)
        self.assertEqual(self.user.hook_arguments, (3, 3, 0))  # Switching to the monitor itself can cancel the countdown.
        self.kernel.process_paths[6] = r"C:\Apps\AI CLI 모니터.exe"  # the monitor and other apps that are no AI app
        for pid, service in ((1, "claude"), (2, "antigravity"), (3, "codex"), (4, None), (5, None), (6, None)):
            with self.subTest(pid=pid), patch.object(windows_app_switch.time, "time", return_value=120.5):
                self.user.bring_to_front(pid)
                self.assertEqual(self.events.get(timeout=2), "foreground")
                self.assertEqual(self.events.get(timeout=2), ServiceFocus(service, 120.5))
                self.assertEqual(self.watch.current_service(), service)
        self.assertEqual(self.kernel.handles, {})

    def test_window_that_cannot_be_named_is_not_reported_as_another_app(self):
        self.assertTrue(self.start())
        with patch.object(windows_app_switch.time, "time", return_value=3.0):
            for pid in (9, 0):  # a window whose process is gone, and no window in front
                self.user.bring_to_front(pid)
                self.assertEqual(self.events.get(timeout=2), "foreground")
                self.assertIsNone(self.watch.current_service())
            self.user.bring_to_front(1)  # the next report shows that nothing came for the two before
            self.assertEqual(self.events.get(timeout=2), "foreground")
            self.assertEqual(self.events.get(timeout=2), ServiceFocus("claude", 3.0))
        self.assertTrue(self.events.empty())

    def test_app_in_front_is_unknown_when_the_front_window_changes_during_the_lookup(self):
        self.assertTrue(self.start())
        self.user.foreground = 1
        self.assertEqual(self.watch.current_service(), "claude")
        lookup = self.watch._user.GetWindowThreadProcessId  # the declared native function the watch calls

        def another_app_comes_to_the_front(hwnd, pid):
            self.user.foreground = 4
            return self.user.GetWindowThreadProcessId(hwnd, pid)

        with patch.object(lookup, "_call", another_app_comes_to_the_front):
            self.assertIsNone(self.watch.current_service())
        self.assertEqual(self.kernel.handles, {})

    def test_stop_removes_the_hook_and_reports_nothing_more(self):
        self.assertTrue(self.start())
        callback = self.user.callback
        self.watch.stop()
        self.assertFalse(self.watch.hooked)
        self.assertEqual(self.user.unhooked, [77])
        self.assertNotIn("AppSwitchWatch", [thread.name for thread in threading.enumerate()])
        callback(77, 3, 1, 0, 0, 0, 0)  # A late event from Windows.
        self.assertTrue(self.events.empty())
        self.watch.stop()  # Stopping twice is harmless.

    def test_stop_reaches_a_watch_that_was_slow_to_start(self):
        self.user.may_start.clear()
        with (patch.object(windows_app_switch, "START_TIMEOUT", .05), patch.object(windows_app_switch, "JOIN_TIMEOUT", .05),
              self.assertLogs(level="WARNING") as logs):
            self.assertFalse(self.start())  # Not hooked yet when start() gave up waiting.
            thread = next(thread for thread in threading.enumerate() if thread.name == "AppSwitchWatch")
            self.watch.stop()  # The thread has no id yet, so nothing can be posted to it.
        self.assertIn("APP_SWITCH_THREAD_STUCK", logs.output[0])
        self.user.may_start.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())  # It left on its own instead of waiting for messages forever.
        self.assertEqual(self.user.unhooked, [77])
        self.assertFalse(self.watch.hooked)

    def test_message_loop_failure_is_logged_and_removes_the_hook(self):
        self.assertTrue(self.start())
        thread = next(thread for thread in threading.enumerate() if thread.name == "AppSwitchWatch")
        with self.assertLogs(level="ERROR") as logs:
            self.user.messages.put("failure")
            thread.join(2)
        self.assertIn("APP_SWITCH_WATCH_FAILED", logs.output[0])
        self.assertEqual(self.user.unhooked, [77])
        self.assertFalse(self.watch.hooked)

    def test_refused_hook_leaves_the_watch_off(self):
        self.user.hook_handle = 0
        with self.assertLogs(level="WARNING") as logs:
            self.assertFalse(self.start())
        self.assertIn("FOREGROUND_HOOK_FAILED", logs.output[0])
        self.assertFalse(self.watch.hooked)
        self.watch.stop()
        self.assertEqual(self.user.unhooked, [])

    def test_failing_callback_does_not_stop_later_reports(self):
        on_switch = Mock(side_effect=[RuntimeError("window is gone"), None])
        reports = queue.Queue()

        def report(focus):
            try:
                return on_switch(focus)
            finally:
                reports.put(focus)

        self.watch.start(report, on_foreground=lambda: self.events.put("foreground"))
        with self.assertLogs(level="ERROR"), patch.object(windows_app_switch.time, "time", return_value=7.0):
            for pid in (1, 2):
                self.user.bring_to_front(pid)
                self.assertEqual(self.events.get(timeout=2), "foreground")
                reports.get(timeout=2)  # the report for this window has finished, failing or not
        self.assertEqual([call.args[0] for call in on_switch.call_args_list],
                         [ServiceFocus("claude", 7.0), ServiceFocus("antigravity", 7.0)])

    def test_report_held_up_past_stop_is_dropped(self):
        entered, release = threading.Event(), threading.Event()
        self.watch.start(self.events.put, on_foreground=lambda: (entered.set(), release.wait(5)))
        self.user.bring_to_front(1)
        self.assertTrue(entered.wait(2))
        thread = next(thread for thread in threading.enumerate() if thread.name == "AppSwitchWatch")
        with patch.object(windows_app_switch, "JOIN_TIMEOUT", .05), self.assertLogs(level="WARNING"):
            self.watch.stop()  # Gives up waiting while the foreground callback is still running.
        release.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(self.events.empty())  # Claude's ServiceFocus was not reported after stop().

    def test_watch_that_cannot_stop_is_not_replaced(self):
        self.assertTrue(self.start())
        self.assertTrue(self.user.in_message_loop.wait(2))
        self.user.messages.put = lambda _message: None  # The quit message never arrives.
        with patch.object(windows_app_switch, "JOIN_TIMEOUT", .05), self.assertLogs(level="WARNING") as logs:
            self.watch.stop()
            self.assertFalse(self.watch.start(self.events.put))
        self.assertEqual([line.split(":")[-1] for line in logs.output],
                         ["APP_SWITCH_THREAD_STUCK", "APP_SWITCH_THREAD_STUCK", "APP_SWITCH_START_SKIPPED"])
        self.user.callback(77, 3, 1, 0, 0, 0, 0)  # The old hook is still live but reports nothing.
        self.assertTrue(self.events.empty())
        del self.user.messages.put


class WindowsActivationTests(WindowsApiTestCase):
    def setUp(self):
        super().setUp()
        self.kernel.process_paths = {
            1: r"C:\WindowsApps\OpenAI.ChatGPT_1_x64\app\ChatGPT.exe",
            2: r"C:\WindowsApps\OpenAI.Codex_26_x64\app\resources\codex.exe",
            3: r"C:\WindowsApps\OpenAI.Codex_26_x64\app\ChatGPT.exe",
            4: r"C:\Apps\Claude.exe",
            5: r"C:\Apps\Claude.exe",
            6: r"C:\Apps\Antigravity.exe",
            7: r"C:\Apps\Claude.exe",
            8: r"C:\Apps\Claude.exe",
        }
        self.user.windows = list(self.kernel.process_paths)
        self.user.visible_windows = set(self.user.windows) - {4}
        self.user.window_styles = {5: 0x00000080, 7: 0x08000000}
        platform = patch.object(sys, "platform", "win32")
        platform.start()
        self.addCleanup(platform.stop)

    def test_targets_only_the_requested_apps(self):
        for provider in ("codex", "claude", "antigravity"):
            self.assertTrue(activate_service(provider))
        self.assertEqual(self.user.activation_calls, [("foreground", 3), ("foreground", 8), ("foreground", 6)])
        self.assertEqual(self.kernel.handles, {})

    def test_prefers_a_visible_window_over_a_minimized_window(self):
        self.kernel.process_paths[6] = r"C:\Apps\Claude.exe"
        self.user.minimized_windows = {6}
        self.assertTrue(activate_service("claude"))
        self.assertEqual(self.user.activation_calls, [("foreground", 8)])

    def test_restores_a_minimized_window_before_requesting_foreground(self):
        self.user.minimized_windows = {8}
        self.assertTrue(activate_service("claude"))
        self.assertEqual(self.user.activation_calls, [("show", 8, 9), ("foreground", 8)])

    def test_returns_false_if_the_window_is_missing_or_windows_refuses(self):
        self.user.visible_windows.remove(3)
        self.assertFalse(activate_service("codex"))
        self.assertFalse(activate_service("unknown"))
        self.assertEqual(self.user.activation_calls, [])

        self.user.minimized_windows = {8}
        self.user.restore_works = False
        self.assertFalse(activate_service("claude"))
        self.assertEqual(self.user.activation_calls, [("show", 8, 9)])

        self.user.foreground_works = False
        self.assertFalse(activate_service("antigravity"))
        self.assertEqual(self.user.activation_calls[-1], ("foreground", 6))


class TopmostTests(WindowsApiTestCase):
    def setUp(self):
        super().setUp()
        self.user.visible_windows = {0x50}

    def test_visible_window_goes_back_on_top_without_moving_or_taking_focus(self):
        windows_topmost.restore_topmost(0x50)
        # HWND_TOPMOST, then SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_NOOWNERZORDER.
        self.assertEqual(self.user.restacked, [(0x50, -1, (0, 0, 0, 0, 0x0213))])

    def test_hidden_or_minimized_window_is_left_alone(self):
        windows_topmost.restore_topmost(0x51)
        self.user.minimized_windows = {0x50}
        windows_topmost.restore_topmost(0x50)
        self.assertEqual(self.user.restacked, [])

    def test_restacking_waits_while_a_mouse_button_is_down(self):
        for button in (1, 2, 4):
            self.user.buttons_down = {button}
            windows_topmost.restore_topmost(0x50)
        self.assertEqual(self.user.restacked, [])
        self.user.buttons_down = set()
        windows_topmost.restore_topmost(0x50)
        self.assertEqual(len(self.user.restacked), 1)

    def test_refused_restacking_is_logged(self):
        self.user.restack_works = False
        self.kernel.last_error = 5
        with self.assertLogs(level="WARNING") as logs:
            windows_topmost.restore_topmost(0x50)
        self.assertIn("TOPMOST_RESTORE_FAILED error=5", logs.output[0])


class CaptionTests(unittest.TestCase):
    def test_caption_gets_dark_mode_and_theme_colors_as_bgr(self):
        calls = []

        def set_attribute(hwnd, attribute, value, size):
            calls.append((hwnd.value, attribute, value._obj.value, size))

        dwm = SimpleNamespace(dwmapi=SimpleNamespace(DwmSetWindowAttribute=set_attribute))
        with patch.object(ctypes, "windll", dwm, create=True):
            windows_caption.paint_caption(0x1234, dark=True, border=(1, 2, 3), background=(0x10, 0x20, 0x30),
                                          text=(255, 255, 255))
            windows_caption.paint_caption(0x1234, dark=False, border=(0, 0, 0), background=(0, 0, 0), text=(0, 0, 0))
        self.assertEqual(calls[:5], [
            (0x1234, 3, 1, 4), (0x1234, 20, 1, 4),
            (0x1234, 34, 0x030201, 4), (0x1234, 35, 0x302010, 4), (0x1234, 36, 0xFFFFFF, 4),
        ])
        self.assertEqual(calls[6], (0x1234, 20, 0, 4))

    def test_missing_window_manager_raises_for_the_caller_to_ignore(self):
        with patch.object(ctypes, "windll", SimpleNamespace(), create=True), self.assertRaises(AttributeError):
            windows_caption.paint_caption(1, dark=True, border=(0, 0, 0), background=(0, 0, 0), text=(0, 0, 0))


class NativeObject:
    """Stands in for NSObject: alloc().init() gives a plain Python object."""

    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self


class MacIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.center, self.workspace_center = Mock(), Mock()
        self.frontmost = Mock(return_value=None)
        workspace = SimpleNamespace(notificationCenter=lambda: self.workspace_center,
                                    frontmostApplication=self.frontmost)
        self.lock_api = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=Mock(side_effect=[None, BlockingIOError()]))
        self.native = {
            "AppKit": SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
                                      NSWorkspaceApplicationKey="app",
                                      NSWorkspaceDidActivateApplicationNotification="activated"),
            "Foundation": SimpleNamespace(
                NSDistributedNotificationCenter=SimpleNamespace(defaultCenter=lambda: self.center),
                NSObject=NativeObject),
            "fcntl": self.lock_api,
            "objc": SimpleNamespace(typedSelector=lambda _signature: lambda function: function),
        }
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def module(self, leaf):
        """The macOS module built on the stand-ins; later imports do not find it."""
        package = importlib.import_module("monitor_app.os_integration")
        name = f"{package.__name__}.{leaf}"
        missing = object()
        before = getattr(package, leaf, missing)
        with patch.dict(sys.modules, self.native):
            sys.modules.pop(name, None)
            module = importlib.import_module(name)
        if before is missing:
            delattr(package, leaf)
        else:
            setattr(package, leaf, before)
        return module

    def locks(self, mode, on_show_request):
        instance = self.module("macos_instance")
        with patch.object(instance, "data_directory", return_value=self.folder), \
             patch.object(instance.os, "getuid", return_value=123, create=True):
            first, second = (instance.InstanceLock(mode, on_show_request) for _ in range(2))
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        return first, second

    def test_second_launch_asks_the_first_one_to_show_its_window(self):
        requests = Mock()
        first, second = self.locks("app", requests)
        self.assertTrue(first.acquire())
        observer = self.center.addObserver_selector_name_object_.call_args.args[0]
        self.center.addObserver_selector_name_object_.assert_called_once_with(
            observer, "showRequested:", "ai-cli-monitor.123.app.show", None)
        self.assertFalse(second.acquire())
        self.center.postNotificationName_object_userInfo_deliverImmediately_.assert_called_once_with(
            "ai-cli-monitor.123.app.show", None, None, True)
        self.center.addObserver_selector_name_object_.assert_called_once()  # The second launch does not listen.
        self.assertEqual([call.args[1] for call in self.lock_api.flock.call_args_list], [6, 6])  # Exclusive, no wait.
        self.assertEqual({Path(call.args[0].name) for call in self.lock_api.flock.call_args_list},
                         {self.folder / "menubar-app.lock"})
        requests.assert_not_called()
        observer.showRequested_(None)
        requests.assert_called_once_with()

        first.close()
        self.center.removeObserver_name_object_.assert_called_once_with(observer, "ai-cli-monitor.123.app.show", None)
        first.close()
        second.close()
        self.center.removeObserver_name_object_.assert_called_once()

    def test_demo_has_a_lock_and_a_show_request_of_its_own(self):
        first, _second = self.locks("demo", Mock())
        self.assertTrue(first.acquire())
        self.assertEqual(self.center.addObserver_selector_name_object_.call_args.args[2],
                         "ai-cli-monitor.123.demo.show")
        self.assertEqual(Path(self.lock_api.flock.call_args.args[0].name), self.folder / "menubar-demo.lock")

    def test_app_switch_reports_ai_apps_until_the_watch_stops(self):
        app_switch = self.module("macos_app_switch")
        seen = []
        watch = app_switch.AppSwitchWatch()
        watch.start(seen.append)
        observer = self.workspace_center.addObserver_selector_name_object_.call_args.args[0]
        self.workspace_center.addObserver_selector_name_object_.assert_called_once_with(
            observer, "applicationActivated:", "activated", None)

        def activated(executable):
            app = Mock()
            app.executableURL.return_value.lastPathComponent.return_value = executable
            return Mock(userInfo=lambda: {"app": app})

        with patch.object(app_switch.time, "time", return_value=50.0):
            for executable in ("Claude", "Finder", "Antigravity", "ChatGPT"):
                observer.applicationActivated_(activated(executable))
            observer.applicationActivated_(Mock(userInfo=lambda: {}))  # No app in the notification.
        self.assertEqual(seen, [ServiceFocus("claude", 50.0), ServiceFocus(None, 50.0),
                                ServiceFocus("antigravity", 50.0), ServiceFocus("codex", 50.0),
                                ServiceFocus(None, 50.0)])
        self.frontmost.return_value = activated("ChatGPT").userInfo()["app"]
        self.assertEqual(watch.current_service(), "codex")

        watch.start(seen.append)  # Starting again replaces the observer instead of adding a second one.
        self.workspace_center.removeObserver_.assert_called_once_with(observer)
        second = self.workspace_center.addObserver_selector_name_object_.call_args.args[0]
        watch.stop()
        watch.stop()
        self.assertEqual([call.args[0] for call in self.workspace_center.removeObserver_.call_args_list],
                         [observer, second])


class MacActivationTests(unittest.TestCase):
    def setUp(self):
        self.lookup = Mock(return_value=[])
        self.app = SimpleNamespace(activateWithOptions_=Mock(return_value=True))
        self.monitor = SimpleNamespace(yieldActivationToApplication_=Mock())
        self.native = SimpleNamespace(
            NSRunningApplication=SimpleNamespace(runningApplicationsWithBundleIdentifier_=self.lookup),
            NSApplication=SimpleNamespace(sharedApplication=lambda: self.monitor),
            NSApplicationActivateIgnoringOtherApps=2,
        )

    def activate(self, provider):
        with patch.object(sys, "platform", "darwin"), patch.dict(sys.modules, {"AppKit": self.native}):
            sys.modules.pop("monitor_app.os_integration.macos_activate_service", None)
            return activate_service(provider)

    def test_activates_running_apps_using_their_bundle_identifiers(self):
        # Simulate the legacy ChatGPT app also running under its different identifier.
        classic_app = Mock()
        self.lookup.side_effect = {
            "com.openai.codex": [self.app],
            "com.anthropic.claudefordesktop": [self.app],
            "com.google.antigravity": [self.app],
            "com.openai.chat": [classic_app],
        }.get
        for provider in ("codex", "claude", "antigravity"):
            self.assertTrue(self.activate(provider))
        self.assertEqual([call.args[0] for call in self.lookup.call_args_list],
                         ["com.openai.codex", "com.anthropic.claudefordesktop", "com.google.antigravity"])
        self.assertEqual(self.monitor.yieldActivationToApplication_.call_count, 3)
        self.monitor.yieldActivationToApplication_.assert_called_with(self.app)
        self.app.activateWithOptions_.assert_called_with(0)
        classic_app.activateWithOptions_.assert_not_called()

    def test_uses_the_activation_option_on_macos_without_cooperative_activation(self):
        del self.monitor.yieldActivationToApplication_
        self.lookup.return_value = [self.app]
        self.app.activateWithOptions_.return_value = False
        self.assertFalse(self.activate("codex"))
        self.app.activateWithOptions_.assert_called_once_with(2)

    def test_returns_false_if_the_app_is_missing(self):
        self.assertFalse(self.activate("codex"))
        self.assertFalse(self.activate("unknown"))
        self.lookup.assert_called_once_with("com.openai.codex")
        self.monitor.yieldActivationToApplication_.assert_not_called()


if __name__ == "__main__":
    unittest.main()
