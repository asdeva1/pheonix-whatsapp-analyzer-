"""Phoenix's client against the real connector service. Skipped unless Node and its packages are present."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from app.connector import Connector

HERE = Path(__file__).parent
TOKEN = "synthetic-token-" + "x" * 24

pytestmark = pytest.mark.skipif(
    not (shutil.which("node") and (HERE.parent / "connector" / "node_modules").is_dir()),
    reason="needs Node and `npm install` in connector/")


@pytest.fixture
def service():
    process = subprocess.Popen(["node", str(HERE / "stand_in_connector.mjs")], stdout=subprocess.PIPE,
                               text=True, env=os.environ | {"CONNECTOR_TOKEN": TOKEN})
    yield Connector(f"http://127.0.0.1:{process.stdout.readline().strip()}", TOKEN)
    process.terminate()
    process.wait(10)


def test_full_round_trip(service):
    assert service.status(7) is None
    service.start(7, 1791000000, 1792000000, "919000000000")
    time.sleep(0.2)
    assert service.status(7)["state"] == "waiting_qr"
    assert service.qr(7).startswith(b"<svg")
    time.sleep(0.5)
    status = service.status(7)
    assert (status["state"], status["count"]) == ("syncing", 1)
    chat, = service.collect(7, [status["chats"][0]["id"]])
    assert chat["messages"][0]["body"] == "quotation"
    assert service.stop(7) is True
    assert service.status(7) is None
