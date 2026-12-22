"""Console-free launcher for AI CLI Monitor. The .py entry point remains supported."""
from pathlib import Path
import ctypes
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from monitor_app.os_integration.open_service import open_service_command

if __name__ == "__main__":
    service_result = open_service_command(sys.argv[1:])
    if service_result is not None:
        raise SystemExit(service_result)

from monitor_app.app_logging import run_logged
from monitor_app.monitor_i18n import error_text, text
from monitor_app.monitor_preferences import load_preferences


def launch():
    from monitor_app.ai_cli_monitor import main
    return main()


def show_startup_error(error: Exception | None = None) -> None:
    language = load_preferences().language
    detail = text(language, "app.start_python") if error is None else error_text(language, error)
    message = text(language, "app.start_failed") + "\n" + detail
    ctypes.windll.user32.MessageBoxW(None, message, text(language, "app.title"), 0x10)


try:
    result = run_logged(launch)
    if result:
        show_startup_error()
except Exception as error:
    show_startup_error(error)
