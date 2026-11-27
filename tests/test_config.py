"""The environment is read in one module; these pin what it does with it."""

from __future__ import annotations

import pytest

from kb.config import (
    MissingSetting,
    Settings,
    ProvisionSettings,
    WebhookSettings,
    process_environment,
)


def test_the_webhook_refuses_to_start_without_a_secret():
    # Covers: NFR-CFG-01
    with pytest.raises(MissingSetting) as caught:
        WebhookSettings.from_env({})
    assert caught.value.variable == "WEBHOOK_SECRET"


def test_the_webhook_binds_loopback_unless_told_otherwise():
    # Covers: NFR-CFG-01
    settings = WebhookSettings.from_env({"WEBHOOK_SECRET": "s"})
    assert (settings.host, settings.port) == ("127.0.0.1", 8323)

    settings = WebhookSettings.from_env(
        {"WEBHOOK_SECRET": "s", "WEBHOOK_HOST": "0.0.0.0", "WEBHOOK_PORT": "9000"}
    )
    assert (settings.host, settings.port) == ("0.0.0.0", 9000)


DSN = "postgresql://kb_reader@kb-db:5432/kb"


def test_the_mcp_server_binds_loopback_unless_told_otherwise():
    # Covers: NFR-CFG-06
    settings = Settings.from_env({"DATABASE_URL": DSN})
    assert (settings.mcp_host, settings.mcp_port) == ("127.0.0.1", 8322)

    settings = Settings.from_env(
        {"DATABASE_URL": DSN, "MCP_HOST": "0.0.0.0", "MCP_PORT": "9000"}
    )
    assert (settings.mcp_host, settings.mcp_port) == ("0.0.0.0", 9000)


def test_init_needs_a_reader_password_and_treats_the_admin_one_as_optional():
    # Covers: NFR-CFG-01
    with pytest.raises(MissingSetting) as caught:
        ProvisionSettings.from_env({})
    assert caught.value.variable == "READER_PASSWORD"

    only_reader = ProvisionSettings.from_env({"READER_PASSWORD": "r"})
    assert only_reader.admin_password is None

    both = ProvisionSettings.from_env({"READER_PASSWORD": "r", "ADMIN_DB_PASSWORD": "a"})
    assert both.admin_password == "a"


def test_the_environment_is_read_through_one_function(monkeypatch):
    # Covers: NFR-CFG-01
    monkeypatch.setenv("DATABASE_URL", DSN)
    assert process_environment()["DATABASE_URL"] == DSN
