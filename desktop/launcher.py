"""Phoenix as a Windows desktop app: starts the connector and the web app on this PC only.

Run from source with: python -m desktop.launcher
"""
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from zoneinfo import ZoneInfo

import uvicorn

from app.connector import Connector
from app.db import Database
from app.llm import LLMError, Ollama
from app.main import create_app

PORT = 8765
OLLAMA_URL = "http://127.0.0.1:11434"
FROZEN = getattr(sys, "frozen", False)
HOME = Path(sys.executable).parent if FROZEN else Path(__file__).parent.parent


def data_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "Phoenix"


def start_connector(token: str):
    bundled = HOME / "node" / "node.exe"
    node = str(bundled) if bundled.exists() else shutil.which("node")
    if not node:
        raise RuntimeError("Node.js was not found. Reinstall Phoenix.")
    process = subprocess.Popen(
        [node, str(HOME / "connector" / "index.js")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        env=os.environ | {"CONNECTOR_TOKEN": token, "HOST": "127.0.0.1", "PORT": "0",
                          "EXIT_ON_STDIN_CLOSE": "1"})
    for line in process.stdout:
        if line.startswith("listening "):
            # keep reading, or a full pipe would freeze the connector
            threading.Thread(target=lambda: [None for _ in process.stdout], daemon=True).start()
            return process, f"http://127.0.0.1:{int(line.split()[1])}"
    raise RuntimeError("The WhatsApp connector did not start.")


class Running:
    def __init__(self, url, node, connector_client, server, thread):
        self.url, self.node, self.connector_client = url, node, connector_client
        self.server, self.thread = server, thread

    def stop(self) -> None:
        self.node.stdin.close()  # the connector unlinks every device, then exits
        try:
            self.node.wait(30)
        except subprocess.TimeoutExpired:
            self.node.kill()
        self.server.should_exit = True
        self.thread.join(10)


def start(data: Path, port: int = PORT) -> Running:
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"  # never send local traffic to a proxy
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", port))
    except OSError:  # taken by another program, or by a Phoenix that has only just closed
        sock.bind(("127.0.0.1", 0))
    token = secrets.token_hex(32)
    node, connector_url = start_connector(token)
    try:
        connector = Connector(connector_url, token)
        app = create_app(Database(data_dir=data), connector=connector,
                         llm=Ollama(OLLAMA_URL, os.environ.get("AI_MODEL") or "qwen2.5:7b"), desktop=True)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError("The web app did not start.")
            time.sleep(0.05)
    except BaseException:
        node.kill()
        raise
    return Running(f"http://127.0.0.1:{sock.getsockname()[1]}", node, connector, server, thread)


def offer_model(ollama: Ollama) -> None:
    try:
        if ollama.has_model():
            print("AI model ready.")
            return
    except LLMError:
        print("Ollama is not running, so AI analysis is off. Install it from https://ollama.com/download,\n"
              "then start Phoenix again. Everything else works without it.")
        return
    if input(f"Download the AI model {ollama.name} now? It is several GB. [y/N] ").strip().lower() != "y":
        print("Skipped. AI analysis stays off until the model is downloaded.")
        return
    try:
        ollama.pull(lambda percent: print(f"\r  downloading {percent:3d}%", end="", flush=True))
        print("\nAI model ready.")
    except LLMError as error:
        print(f"\n{error}")


def already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/login", timeout=3) as response:
            return b"Phoenix" in response.read()
    except OSError:
        return False


def main() -> None:
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    url = f"http://127.0.0.1:{PORT}"
    if "--check" not in sys.argv and already_running(url):
        webbrowser.open(url)
        return
    try:
        running = start(data_dir())
    except (OSError, RuntimeError) as error:
        print(f"Phoenix could not start: {error}")
        if "--check" not in sys.argv:
            input("Press Enter to close.")
        sys.exit(1)
    print(f"Phoenix is running at {running.url}\nKeep this window open. Close it to stop Phoenix.")
    try:
        if "--check" in sys.argv:  # used by the build to prove the packaged app starts
            with urllib.request.urlopen(f"{running.url}/setup", timeout=20) as response:
                response.read()
            with urllib.request.urlopen(f"{running.url}/static/style.css", timeout=20) as response:
                response.read()
            ZoneInfo("Asia/Kolkata")  # fails if time zone data was left out of the package
            return
        webbrowser.open(running.url)
        offer_model(Ollama(OLLAMA_URL, os.environ.get("AI_MODEL") or "qwen2.5:7b"))
        while running.thread.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        running.stop()


if __name__ == "__main__":
    main()
