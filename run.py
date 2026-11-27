"""
Launcher for AI Clinical Coding & Medication Intelligence Agent
Starts the FastAPI server and automatically opens the Reviewer UI in your default browser.
"""

import os
import socket
import threading
import time
import webbrowser
import uvicorn


def load_dotenv(path: str = ".env") -> None:
    """Local secrets (e.g. the dev PostgreSQL URL) from an untracked .env file. Real environment
    variables win. Only the launcher reads it; tests and containers never do."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def find_available_port(start_port: int = 8000, max_attempts: int = 10) -> int:
    """Finds the first available TCP port starting from start_port."""
    for port in range(start_port, start_port + max_attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start_port


def open_browser(port: int):
    """Waits for uvicorn to initialize, then pops open the default browser."""
    time.sleep(1.2)
    url = f"http://127.0.0.1:{port}/ui/"
    print(f"\n[+] Opening Reviewer UI automatically at: {url}\n")
    webbrowser.open(url)


if __name__ == "__main__":
    load_dotenv()
    port = find_available_port(8000)

    print("=" * 70)
    print("  AI Clinical Coding & Medication Intelligence Agent")
    print("  Version: 1.0.0 | Grounded Clinical Decision Support")
    print("=" * 70)
    print(f"  Web Reviewer UI : http://127.0.0.1:{port}/ui/")
    print(f"  Interactive API Docs : http://127.0.0.1:{port}/docs")
    print(f"  FHIR R4 Bundles : http://127.0.0.1:{port}/v1/documents/{{id}}/fhir")
    print("=" * 70)

    # Launch browser automatically once
    if not os.environ.get("UVICORN_BROWSER_LAUNCHED"):
        os.environ["UVICORN_BROWSER_LAUNCHED"] = "1"
        threading.Thread(target=open_browser, args=(port,), daemon=True).start()

    # Hot reload only in development (D4); production runs without the reloader
    from src.config import settings
    uvicorn.run("src.api.app:app", host="127.0.0.1", port=port,
                reload=settings.ENVIRONMENT == "development",
                reload_dirs=["src", "frontend"] if settings.ENVIRONMENT == "development" else None)
