"""Start the dashboard and open it in the browser once it responds.

Used by the double-click launchers ("Start AI Day Trader.command" / ".bat").
Runs Streamlit headless (no first-run email prompt) on http://localhost:8501,
or the next free port if 8501 is taken. Close the window (or Ctrl+C) to stop.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent


def free_port(start: int = 8501, tries: int = 20) -> int:
    for port in range(start, start + tries):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise SystemExit("No free port between 8501 and 8520.")


def main() -> int:
    port = free_port()
    url = f"http://localhost:{port}"
    proc = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(HERE / "app.py"),
                             "--server.headless", "true", "--server.port", str(port),
                             "--server.address", "localhost"], cwd=HERE)
    print(f"Starting AI Day Trader at {url}  (close this window to stop it)", flush=True)
    for _ in range(120):
        if proc.poll() is not None:
            print("The app stopped while starting. See the messages above.")
            return proc.returncode or 1
        try:
            urllib.request.urlopen(url + "/_stcore/health", timeout=1)
            webbrowser.open(url)
            break
        except OSError:
            time.sleep(0.5)
    else:
        print(f"The app is slow to start. Open {url} in your browser.")
    try:
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        return 0


if __name__ == "__main__":
    sys.exit(main())
