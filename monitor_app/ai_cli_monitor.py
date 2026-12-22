"""Application entry points for AI CLI Monitor."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime

from monitor_app import process_job
from monitor_app.codex_app_server import CodexAppServer, UsageError
from monitor_app.monitor_i18n import Message
from monitor_app.monitor_usage import parse_limits
from monitor_app.os_integration.open_service import open_service_command


def main_gui(demo: bool = False) -> str:
    """Run the monitor window; returns how it ended: "quit", "restart" or "already_running"."""
    try:
        from monitor_app.qt.app import run_app
    except ModuleNotFoundError as exc:
        if (exc.name or "").split(".")[0] not in ("PySide6", "shiboken6"):
            raise  # another module is missing: its own name says more than the PySide6 advice would
        raise UsageError(Message("app.pyside_missing")) from exc
    return run_app(demo=demo)


def main() -> int:
    service_result = open_service_command(sys.argv[1:])
    if service_result is not None:
        return service_result
    from monitor_app.app_logging import run_logged
    return run_logged(_main)


def _main() -> int:
    parser = argparse.ArgumentParser(description="AI CLI 모니터 표시")
    parser.add_argument("--once", action="store_true", help="사용량 JSON만 조회, GUI 미실행")
    parser.add_argument("--demo", action="store_true", help="로그인 없이 화면 배치 시험")
    args = parser.parse_args()
    try:
        if args.once:
            with CodexAppServer() as client:
                plan, quotas, credits = parse_limits(client.read_limits())
            safe = {"plan": plan, "limits": [
                {"label": q.label, "remainingPercent": q.remaining,
                 "resetsAt": datetime.fromtimestamp(q.resets_at).isoformat() if q.resets_at else None}
                for q in quotas], "credits": credits}
            print(json.dumps(safe, ensure_ascii=False, indent=2))
            return 0
        from monitor_app.app_logging import mark_duplicate_launch

        result = main_gui(demo=args.demo)
        if result == "already_running":
            logging.info("EXISTING_INSTANCE_SHOWN")
            mark_duplicate_launch()
        elif result == "restart":  # 잠금을 놓은 뒤 새 프로세스로 다시 실행(바뀐 exe·코드도 반영)
            process_job.relaunch()
        return 0
    except (UsageError, OSError, RuntimeError) as exc:
        logging.exception("APP_OPERATION_ERROR")
        print(f"오류: {exc}", file=sys.stderr)
        return 1
