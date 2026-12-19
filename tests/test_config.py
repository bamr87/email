from __future__ import annotations

import logging

import pytest

from fleetmail.__main__ import _NoHealthChecks
from fleetmail.config import DEFAULT_ALLOWED_HOSTS, Settings


def test_defaults_bind_loopback_and_never_need_configuring():
    settings = Settings.from_env({})
    assert (settings.smtp_host, settings.smtp_port) == ("127.0.0.1", 1025)
    assert (settings.http_host, settings.http_port) == ("127.0.0.1", 8025)
    assert settings.domain == "fleet.test"
    assert settings.sender == "agent@fleet.test"
    assert settings.allowed_hosts == DEFAULT_ALLOWED_HOSTS


def test_empty_values_from_compose_mean_the_default():
    blank = {name: "" for name in ("EMAIL_DOMAIN", "EMAIL_ALLOWED_HOSTS", "EMAIL_MAX_MESSAGES", "EMAIL_DATA_DIR")}
    assert Settings.from_env(blank) == Settings.from_env({})


def test_allowed_hosts_add_to_the_defaults():
    # The container's health check asks on localhost, so a custom list must
    # never lock it out.
    settings = Settings.from_env({"EMAIL_ALLOWED_HOSTS": "Mail.Internal, email"})
    assert settings.allowed_hosts == (*DEFAULT_ALLOWED_HOSTS, "mail.internal")
    assert Settings.from_env({"EMAIL_ALLOWED_HOSTS": "mail.internal,*"}).allowed_hosts == ("*",)


def test_listen_and_limits_are_read_and_checked():
    settings = Settings.from_env(
        {"EMAIL_SMTP_LISTEN": "0.0.0.0:2525", "EMAIL_HTTP_LISTEN": "0.0.0.0:9000", "EMAIL_MAX_RECIPIENTS": "5"}
    )
    assert (settings.smtp_host, settings.smtp_port, settings.http_port) == ("0.0.0.0", 2525, 9000)
    assert settings.max_recipients == 5
    for bad in ({"EMAIL_SMTP_LISTEN": "1025"}, {"EMAIL_HTTP_LISTEN": "host:port"}, {"EMAIL_MAX_MESSAGES": "0"}):
        with pytest.raises(ValueError):
            Settings.from_env(bad)


def test_the_internet_door_is_closed_unless_it_is_given_a_listener():
    assert Settings.from_env({}).inbound is False
    # Domains alone open nothing.
    quiet = Settings.from_env({"EMAIL_INBOUND_DOMAINS": "agents.example"})
    assert quiet.inbound is False and quiet.inbound_domains == ()


def test_the_door_takes_mail_for_the_server_domain_or_the_named_ones():
    own = Settings.from_env({"EMAIL_INBOUND_LISTEN": "0.0.0.0:2525", "EMAIL_DOMAIN": "Agents.Example"})
    assert own.inbound is True
    assert (own.inbound_host, own.inbound_port, own.inbound_domains) == ("0.0.0.0", 2525, ("agents.example",))
    named = Settings.from_env(
        {
            "EMAIL_INBOUND_LISTEN": "0.0.0.0:2525",
            "EMAIL_INBOUND_DOMAINS": "Agents.Example., mail.agents.example,agents.example",
        }
    )
    assert named.inbound_domains == ("agents.example", "mail.agents.example")
    assert named.domain == "fleet.test"


@pytest.mark.parametrize("domains", ["*", "*.example.com", "localhost", "exa mple.com", "user@example.com"])
def test_the_door_never_takes_a_wildcard_or_a_malformed_domain(domains):
    with pytest.raises(ValueError, match="EMAIL_INBOUND_DOMAINS"):
        Settings.from_env({"EMAIL_INBOUND_LISTEN": "0.0.0.0:2525", "EMAIL_INBOUND_DOMAINS": domains})


def test_health_checks_stay_out_of_the_access_log():
    def record(path: str) -> logging.LogRecord:
        args = ("127.0.0.1:5000", "GET", path, "1.1", 200)
        return logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None)

    quiet = _NoHealthChecks()
    assert quiet.filter(record("/healthz")) is False
    assert quiet.filter(record("/api/messages")) is True
