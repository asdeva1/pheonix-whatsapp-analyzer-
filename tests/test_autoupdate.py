"""The server updates itself only when nobody is working, and keeps a backup first."""
import os
import subprocess
import time
from pathlib import Path

import pytest

from app import idle
from app.db import Database
from app.security import create_session
from app.cli import create_user

SCRIPT = Path(__file__).parent.parent / "deploy" / "aws" / "auto-update.sh"
PASSWORD = "synthetic-password-12"


def database(tmp_path):
    db = Database(None, tmp_path)
    create_user(db, "examiner", PASSWORD)
    return db


def test_idle_when_nobody_is_working(tmp_path):
    assert idle.busy(database(tmp_path)) == ""


def test_busy_while_someone_is_signed_in_and_active(tmp_path):
    db = database(tmp_path)
    with db.connect() as con:
        create_session(con, 1)
    assert "signed in" in idle.busy(db)
    with db.connect() as con:
        con.execute("UPDATE sessions SET last_seen = ?", (time.time() - 3600,))
    assert idle.busy(db) == ""


def test_busy_while_files_are_being_copied(tmp_path):
    db = database(tmp_path)
    with db.connect() as con:
        con.execute("PRAGMA foreign_keys = OFF")
        con.execute("INSERT INTO copy_jobs (case_id, state, total, started_at, updated_at) VALUES (1,'running',5,0,?)",
                    (time.time(),))
    assert "copied" in idle.busy(db)


def server(tmp_path, busy=False, build_fails=False):
    """A copy of the repository behind its origin by one commit, with a stand-in for docker."""
    def git(where, *args):
        subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)

    origin, clone, tools = tmp_path / "origin", tmp_path / "clone", tmp_path / "bin"
    (origin / "deploy" / "aws").mkdir(parents=True)
    (origin / "deploy" / "aws" / "auto-update.sh").write_text(SCRIPT.read_text())
    (origin / "deploy" / "aws" / "update.sh").write_text(
        f"#!/bin/bash\ngit -C \"$(dirname \"$0\")/../..\" pull -q --ff-only\necho built >> {tmp_path}/built\n"
        + ("exit 1\n" if build_fails else ""))
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    git(origin, "add", "."), git(origin, "commit", "-qm", "one")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    (origin / "new").write_text("x")
    git(origin, "add", "."), git(origin, "commit", "-qm", "two")
    tools.mkdir()
    (tools / "docker").write_text(f"#!/bin/bash\necho \"$@\" >> {tmp_path}/docker\n"
                                  f"if [[ \"$*\" == *app.idle* ]]; then exit {1 if busy else 0}; fi\n")
    (tools / "docker").chmod(0o755)

    def run():
        env = os.environ | {"PATH": f"{tools}:{os.environ['PATH']}", "PHOENIX_BACKUPS": str(tmp_path / "backups")}
        return subprocess.run(["bash", str(clone / "deploy" / "aws" / "auto-update.sh")], env=env,
                              capture_output=True, text=True)

    return run


def built(tmp_path):
    path = tmp_path / "built"
    return len(path.read_text().split()) if path.exists() else 0


def test_a_new_version_is_backed_up_then_installed_once(tmp_path):
    run = server(tmp_path)
    assert run().returncode == 0
    assert built(tmp_path) == 1 and "compose cp phoenix:/data" in (tmp_path / "docker").read_text()
    assert run().returncode == 0 and built(tmp_path) == 1


def test_nothing_is_installed_while_someone_is_working(tmp_path):
    run = server(tmp_path, busy=True)
    assert run().returncode == 0 and built(tmp_path) == 0


def test_a_failed_build_is_tried_again(tmp_path):
    run = server(tmp_path, build_fails=True)
    assert run().returncode != 0 and run().returncode != 0
    assert built(tmp_path) == 2


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root to give the folder to another user")
def test_the_timer_runs_as_root_on_a_folder_another_user_owns(tmp_path):
    run = server(tmp_path)
    subprocess.run(["chown", "-R", "65534:65534", str(tmp_path / "clone")], check=True)
    assert run().returncode == 0 and built(tmp_path) == 1
