"""The hosted instance stays consistent with the server it runs (infra/README.md)."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from fleetmail.config import Settings

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra"
AZURE = INFRA / "azure"


def server_env() -> dict[str, str]:
    lines = (INFRA / "server.env").read_text(encoding="utf-8").splitlines()
    pairs = (line.partition("=") for line in lines if line.strip() and not line.startswith("#"))
    return {key: value for key, _, value in pairs}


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


def declared(name: str) -> set[str]:
    return set(re.findall(r"^param (\w+) ", (AZURE / name).read_text(encoding="utf-8"), re.M))


def test_the_parameter_file_names_only_parameters_the_template_declares() -> None:
    given = set(json.loads((AZURE / "parameters.json").read_text(encoding="utf-8"))["parameters"])
    assert given <= declared("main.bicep")


def test_nothing_about_the_operator_is_written_in_the_repository() -> None:
    # The key and the address SSH is allowed from belong to whoever deploys.
    given = set(json.loads((AZURE / "parameters.json").read_text(encoding="utf-8"))["parameters"])
    assert {"sshPublicKey", "sshSource"} <= declared("main.bicep")
    assert not given & {"sshPublicKey", "sshSource"}


def test_the_template_and_the_host_module_agree() -> None:
    # main.bicep hands host.bicep every parameter it declares, and no other.
    main = (AZURE / "main.bicep").read_text(encoding="utf-8")
    handed = set(re.findall(r"^    (\w+): \w+$", main[main.index("module host") :], re.M))
    assert handed == declared("host.bicep")


def test_only_port_25_is_open_to_the_internet() -> None:
    text = (AZURE / "host.bicep").read_text(encoding="utf-8")
    assert sorted(re.findall(r"sourceAddressPrefix: (.+)", text)) == ["'Internet'", "sshFrom"]
    assert sorted(re.findall(r"destinationPortRange: '(\d+)'", text)) == ["22", "25"]
    smtp = text[text.index("var smtpRule") : text.index("var sshRule")]
    assert "'Internet'" in smtp
    assert "destinationPortRange: '25'" in smtp
    # The inbox and the local SMTP listener are never named: they stay on loopback.
    assert "8025" not in text
    assert "1025" not in text


def test_the_first_boot_document_holds_nothing_about_the_server() -> None:
    # Azure does not let it change on a machine that exists (infra/README.md).
    text = (INFRA / "cloud-init.yml").read_text(encoding="utf-8")
    assert text.startswith("#cloud-config\n")
    assert "EMAIL_" not in text
    assert "loadFileAsBase64('../cloud-init.yml')" in (AZURE / "host.bicep").read_text(encoding="utf-8")
