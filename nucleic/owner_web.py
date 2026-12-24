"""里程碑 B 本机工作台启动器：在现有 Helix 网页上开启三个小核酸页签。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    port = os.environ.get("HELIX_B_PORT", "8513")
    env = os.environ.copy()
    env["HELIX_MILESTONE_B_UI"] = "1"
    env["PYTHONUTF8"] = "1"
    cmd = [sys.executable, "-m", "streamlit", "run", str(root / "app.py"),
           "--server.address", "127.0.0.1", "--server.port", port,
           "--browser.gatherUsageStats", "false"]
    raise SystemExit(subprocess.call(cmd, cwd=str(root), env=env))


if __name__ == "__main__":
    main()
