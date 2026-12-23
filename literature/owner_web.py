"""Run the existing workspace locally, with an extra owner-only unlock step."""
import argparse
import os
from pathlib import Path
import secrets
import sys

from literature.evidence import checksum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8511, choices=range(1024, 65536), metavar="PORT")
    args = parser.parse_args()
    from streamlit.web import cli
    from literature.research import open_library
    with open_library():
        pass  # Verify the owner's protected filesystem before enabling the UI.
    token = secrets.token_urlsafe(24)
    # Only this launcher process. Never edit the user's credentials or .env.
    os.environ["DASHSCOPE_API_KEY"] = ""
    os.environ["DEEPSEEK_API_KEY"] = ""
    os.environ["HELIX_READER_DIGEST"] = checksum(token)
    print("本机负责人临时口令（仅本次运行有效，请勿分享）", token, flush=True)
    app = Path(__file__).resolve().parents[1] / "app.py"
    sys.argv = ["streamlit", "run", str(app), "--server.address=127.0.0.1",
                f"--server.port={args.port}", "--server.headless=true",
                "--browser.gatherUsageStats=false", "--server.enableXsrfProtection=true"]
    cli.main()


if __name__ == "__main__":
    main()
