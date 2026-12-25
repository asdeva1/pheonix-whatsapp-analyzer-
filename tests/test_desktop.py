"""Desktop (no Docker) mode: first-run account, local-only access, model download, launcher."""
import json
import os
import shutil
import socket
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.cli import create_user
from app.llm import Ollama
from app.main import create_app
from desktop import launcher
from test_app import PASSWORD, database  # noqa: F401  (fixture)

ROOT = Path(__file__).parent.parent
node_ready = bool(shutil.which("node")) and (ROOT / "connector" / "node_modules").is_dir()


def desktop_client(database):
    return TestClient(create_app(database, desktop=True), base_url="http://127.0.0.1:8765")


def setup(client, password=PASSWORD, repeat=PASSWORD):
    return client.post("/setup", data={"username": "examiner", "password": password, "repeat": repeat},
                       follow_redirects=False)


def test_first_run_creates_the_account_once(database):
    client = desktop_client(database)
    assert client.get("/login", follow_redirects=False).headers["location"] == "/setup"
    assert "Create your Phoenix account" in client.get("/setup").text
    assert setup(client, "short", "short").status_code == 400
    assert setup(client, PASSWORD, PASSWORD + "x").status_code == 400
    assert setup(client).headers["location"] == "/login"
    assert client.get("/setup").status_code == 404
    assert setup(client).status_code == 404
    signed_in = client.post("/login", data={"username": "examiner", "password": PASSWORD},
                            follow_redirects=False)
    assert signed_in.status_code == 303


def test_server_mode_has_no_setup_page(database):
    client = TestClient(create_app(database), base_url="https://testserver")
    assert client.get("/setup").status_code == 404
    assert setup(client).status_code == 404


def test_desktop_answers_only_to_local_names(database):
    create_user(database, "examiner", PASSWORD)
    client = desktop_client(database)
    assert client.get("/login").status_code == 200
    assert client.get("/login", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/login", headers={"host": "localhost:8765"}).status_code == 200


@pytest.fixture
def stand_in_ollama():
    models = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"models": [{"name": m} for m in models]}).encode())

        def do_POST(self):
            wanted = json.loads(self.rfile.read(int(self.headers["content-length"])))["model"]
            self.send_response(200)
            self.end_headers()
            lines = [{"status": "pulling", "total": 100, "completed": 40},
                     {"status": "pulling", "total": 100, "completed": 100}]
            if wanted == "missing":
                lines.append({"error": "file does not exist"})
            else:
                models.append(wanted)
                lines.append({"status": "success"})
            for line in lines:
                self.wfile.write(json.dumps(line).encode() + b"\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_model_download(stand_in_ollama):
    ollama = Ollama(stand_in_ollama, "qwen2.5:7b")
    assert ollama.has_model() is False
    seen = []
    ollama.pull(seen.append)
    assert seen == [40, 100]
    assert ollama.has_model() is True
    with pytest.raises(RuntimeError, match="file does not exist"):
        Ollama(stand_in_ollama, "missing").pull(seen.append)


@pytest.mark.skipif(not node_ready, reason="needs Node and `npm install` in connector/")
def test_launcher_starts_and_stops_everything(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    running = launcher.start(tmp_path, port=0)
    try:
        assert running.url.startswith("http://127.0.0.1:")
        with urllib.request.urlopen(f"{running.url}/setup", timeout=10) as response:
            assert response.status == 200
        assert running.connector_client.status(1) is None  # token accepted, no session yet
        assert (tmp_path / "phoenix.db").exists()
    finally:
        running.stop()
    assert running.node.returncode == 0  # ended itself, so it had the chance to unlink devices
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(f"{running.url}/login", timeout=2)


@pytest.mark.skipif(not node_ready, reason="needs Node and `npm install` in connector/")
def test_launcher_uses_another_port_when_the_usual_one_is_busy(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with socket.socket() as other_program:
        other_program.bind(("127.0.0.1", 0))
        other_program.listen()
        busy = other_program.getsockname()[1]
        running = launcher.start(tmp_path, port=busy)
        try:
            assert not running.url.endswith(f":{busy}")
        finally:
            running.stop()
