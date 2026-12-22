"""Per-launch diagnostics without recording usage responses or credentials."""
import faulthandler
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from monitor_app.app_storage import application_directory

_active = False
_active_handler = None
_duplicate_launch = False


def reset_log(reason="launch"):
    """Reuse the same file, including when the existing app is activated again."""
    if _active_handler is None:
        return
    _active_handler.acquire()
    try:
        _active_handler.flush()
        _active_handler.stream.seek(0)
        _active_handler.stream.truncate(0)
        logging.info("APP_START python=%s entry=%s", sys.version.split()[0], Path(sys.argv[0]).name)
        logging.info("LOG_RESET reason=%s", reason)
    finally:
        _active_handler.release()


def mark_duplicate_launch():
    """Distinguish a finished activation request from the resident app exiting."""
    global _duplicate_launch
    _duplicate_launch = True


def _open_log(log_dir):
    def open_in(directory):
        directory.mkdir(parents=True, exist_ok=True)
        return directory, logging.FileHandler(directory / "usage.log", mode="a", encoding="utf-8")

    if log_dir is not None:
        return open_in(Path(log_dir))
    if sys.platform == "darwin":
        return open_in(Path.home() / "Library" / "Logs" / "AI CLI Monitor")
    portable = application_directory() / "logs"
    app_data = os.environ.get("LOCALAPPDATA")
    fallback = Path(app_data) if app_data else Path.home() / ".local" / "state"
    for directory in (portable, fallback / "ai-cli-monitor" / "logs"):
        try:
            return open_in(directory)
        except OSError:
            continue
    return open_in(Path(tempfile.gettempdir()) / "ai-cli-monitor-logs")


def run_logged(callback, log_dir=None):
    """Cover both entry points, including imports and otherwise hidden errors."""
    global _active, _active_handler, _duplicate_launch
    if _active:
        return callback()
    # Append mode keeps the resident process writing at the new end after a relaunch truncates the log.
    directory, handler = _open_log(log_dir)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s pid=%(process)d thread=%(threadName)s %(message)s"))
    logger = logging.getLogger()
    previous_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    previous_error_hook = sys.excepthook
    previous_thread_hook = threading.excepthook
    previous_unraisable_hook = sys.unraisablehook
    was_fault_enabled = faulthandler.is_enabled()
    started = time.monotonic()
    outcome, code = "normal", 0

    def callback_error(exc_type, value, traceback):
        # Qt hands an error raised in a slot or an event handler to sys.excepthook and carries on.
        logging.error("QT_CALLBACK_ERROR", exc_info=(exc_type, value, traceback))

    def thread_error(args):
        logging.error("THREAD_ERROR name=%s", args.thread.name if args.thread else "unknown",
                      exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    def unraisable_error(args):
        logging.error("UNRAISABLE_ERROR %s", args.err_msg or "",
                      exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    try:
        _active = True
        _active_handler, _duplicate_launch = handler, False
        sys.excepthook = callback_error
        threading.excepthook = thread_error
        sys.unraisablehook = unraisable_error
        faulthandler.enable(file=handler.stream, all_threads=True)
        reset_log()
        try:
            result = callback()
            code = result if isinstance(result, int) else 0
            if code:
                outcome = "error"
            return result
        except SystemExit as error:
            code = error.code if isinstance(error.code, int) else (0 if error.code is None else 1)
            outcome = "normal" if code == 0 else "error"
            if code:
                logging.exception("APP_SYSTEM_EXIT")
            raise
        except BaseException:
            outcome, code = "exception", 1
            logging.exception("APP_UNHANDLED_ERROR")
            raise
    finally:
        logger.log(logging.INFO if not code else logging.ERROR,
                   "%s status=%s code=%s uptime_seconds=%.1f",
                   "DUPLICATE_LAUNCH_EXIT" if _duplicate_launch else "APP_EXIT",
                   outcome, code, time.monotonic() - started)
        faulthandler.disable()
        sys.excepthook = previous_error_hook
        threading.excepthook = previous_thread_hook
        sys.unraisablehook = previous_unraisable_hook
        _active = False
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        handler.close()
        _active_handler, _duplicate_launch = None, False
        if was_fault_enabled and sys.stderr is not None:
            faulthandler.enable()  # last: it fails on a stderr without a file descriptor
