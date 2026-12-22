"""Dispatch the monitor's hooks without starting its UI or replacing its logs."""
from __future__ import annotations

import sys


def main() -> int:
    match sys.argv[1:]:
        case ["codex"]:
            from monitor_app.codex_hook import main as codex_main
            return codex_main(["hook"])
        case ["claude"]:
            from monitor_app.claude_status import main as claude_main
            return claude_main(["hook"])
        case ["claude-statusline"]:
            from monitor_app.claude_status import main as claude_main
            return claude_main(["statusline"])
        case ["antigravity"]:
            from monitor_app.antigravity_hook import main as antigravity_main
            return antigravity_main()
        case _:
            return 2


if __name__ == "__main__":
    raise SystemExit(main())
