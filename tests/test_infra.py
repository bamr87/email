"""The hosted instance stays consistent with the server it runs (infra/README.md)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from fleetmail.config import Settings

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra"

# What every provider root takes and gives: the table in infra/README.md.
VARIABLES = {"environment", "region", "size", "ssh_public_key", "ssh_source", "budget_usd"}
OUTPUTS = {"public_address", "admin_username", "name"}


def server_env() -> dict[str, str]:
    lines = (INFRA / "server.env").read_text(encoding="utf-8").splitlines()
    pairs = (line.partition("=") for line in lines if line.strip() and not line.startswith("#"))
    return {key: value for key, _, value in pairs}


def roots() -> list[Path]:
    return sorted(path.parent for path in INFRA.glob("*/main.tf"))


def test_the_hosted_settings_are_ones_the_server_reads() -> None:
    documented = set(re.findall(r"^#? ?(EMAIL_[A-Z_]+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M))
    assert set(server_env()) <= documented


def test_compose_hands_every_hosted_setting_to_the_container() -> None:
    # A setting compose does not pass on would be accepted and do nothing.
    files = ("docker-compose.yml", "docker-compose.inbound.yml")
    compose = "".join((ROOT / name).read_text(encoding="utf-8") for name in files)
    for name in server_env():
        assert f"{name}: ${{{name}" in compose, name


def test_the_hosted_settings_open_the_door_for_a_real_domain() -> None:
    settings = Settings.from_env({**server_env(), "EMAIL_INBOUND_LISTEN": "0.0.0.0:2525"})
    assert settings.inbound
    assert settings.domain in settings.inbound_domains
    # The default domain is reserved: no MX record can ever point mail at it.
    assert not settings.domain.endswith(".test")


@pytest.mark.parametrize(("shell", "script"), [("bash", "deploy.sh"), ("sh", "host-up.sh")])
def test_the_scripts_parse(shell: str, script: str) -> None:
    subprocess.run([shell, "-n", str(INFRA / script)], check=True)


def test_there_is_a_root_module() -> None:
    assert roots()


@pytest.mark.parametrize("root", roots(), ids=lambda path: path.name)
def test_every_provider_root_keeps_the_interface(root: Path) -> None:
    variables = set(re.findall(r'^variable "(\w+)"', (root / "variables.tf").read_text(encoding="utf-8"), re.M))
    outputs = set(re.findall(r'^output "(\w+)"', (root / "outputs.tf").read_text(encoding="utf-8"), re.M))
    assert variables == VARIABLES
    assert outputs == OUTPUTS
    assert (root / "prod.tfvars").is_file()


@pytest.mark.parametrize("root", roots(), ids=lambda path: path.name)
def test_no_root_opens_ssh_or_the_inbox_to_the_internet(root: Path) -> None:
    text = (root / "main.tf").read_text(encoding="utf-8")
    # One rule may name the internet, and it is port 25.
    assert text.count('"Internet"') == 1
    assert '"0.0.0.0/0"' not in text
    assert "8025" not in text
    assert "1025" not in text
