"""With a web address set, the server keeps it through later updates and uses a public certificate."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).parent.parent / "deploy"
NAME = "phoenix-test.centralindia.cloudapp.azure.com"


def install(tmp_path, **env):
    if not (tmp_path / "deploy").exists():
        shutil.copytree(DEPLOY, tmp_path / "deploy", ignore=shutil.ignore_patterns(".env"))
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "docker").write_text("#!/bin/bash\n")
        (tmp_path / "bin" / "docker").chmod(0o755)
    full = os.environ | {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "PHOENIX_IP": "203.0.113.7"} | env
    out = subprocess.run(["bash", str(tmp_path / "deploy" / "aws" / "install.sh")], env=full,
                         capture_output=True, text=True, check=True).stdout
    settings = dict(line.split("=", 1) for line in (tmp_path / "deploy" / ".env").read_text().splitlines())
    return out, settings


def test_without_a_name_the_number_address_is_used(tmp_path):
    out, settings = install(tmp_path)
    assert settings["PHOENIX_HOST"] == "203.0.113.7" and "PHOENIX_CADDYFILE" not in settings
    assert "https://203.0.113.7" in out


def test_a_name_is_kept_by_later_updates(tmp_path):
    install(tmp_path, PHOENIX_DOMAIN=NAME)
    out, settings = install(tmp_path)  # what update.sh does: no name given again
    assert settings["PHOENIX_HOST"] == NAME and settings["PHOENIX_CADDYFILE"] == "Caddyfile.public"
    assert f"https://{NAME}" in out
    assert (tmp_path / "deploy" / ".env").read_text().count("PHOENIX_DOMAIN=") == 1


def test_a_name_that_is_not_a_web_address_is_refused(tmp_path):
    install(tmp_path)
    bad = subprocess.run(["bash", str(tmp_path / "deploy" / "aws" / "install.sh")], capture_output=True,
                         env=os.environ | {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
                                           "PHOENIX_IP": "203.0.113.7", "PHOENIX_DOMAIN": "bad name;rm"})
    assert bad.returncode != 0 and "rm" not in (tmp_path / "deploy" / ".env").read_text()


def test_the_public_settings_ask_for_a_trusted_certificate():
    public = (DEPLOY / "Caddyfile.public").read_text()
    assert "tls internal" not in public and "reverse_proxy phoenix:8000" in public
    assert "${PHOENIX_CADDYFILE:-Caddyfile}" in (DEPLOY / "docker-compose.yml").read_text()


def test_the_compose_files_can_be_read():
    yaml = pytest.importorskip("yaml")
    for path in DEPLOY.glob("*.yml"):
        assert yaml.safe_load(path.read_text())["services"], path.name
