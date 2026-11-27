"""`kb init`'s parts that need no database (FR-INI-04, FR-INI-05)."""

from __future__ import annotations

import pytest

from kb.adapters.inbound import cli
from kb.adapters.outbound.provisioning import scaffold_sources


def test_a_missing_sources_file_is_written_from_the_template(tmp_path):
    # Covers: FR-INI-04
    target = tmp_path / "config" / "sources.yaml"
    assert scaffold_sources(target) is True
    assert "sources:" in target.read_text(encoding="utf-8")


def test_an_existing_sources_file_is_never_touched(tmp_path):
    # Covers: FR-INI-04
    target = tmp_path / "sources.yaml"
    target.write_text("mine: true\n", encoding="utf-8")
    assert scaffold_sources(target) is False
    assert target.read_text(encoding="utf-8") == "mine: true\n"


def test_an_empty_directory_where_the_file_belongs_is_replaced(tmp_path):
    # Covers: FR-INI-04
    # What a container runtime leaves behind when a file mount's source is absent.
    target = tmp_path / "sources.yaml"
    target.mkdir()
    assert scaffold_sources(target) is True
    assert target.is_file()


def test_a_directory_with_something_in_it_is_reported_not_deleted(tmp_path):
    # Covers: FR-INI-04
    target = tmp_path / "sources.yaml"
    target.mkdir()
    (target / "keep").write_text("x", encoding="utf-8")
    with pytest.raises(RuntimeError):
        scaffold_sources(target)
    assert (target / "keep").exists()


def test_init_names_the_missing_setting_and_creates_nothing(monkeypatch):
    # Covers: FR-INI-05
    monkeypatch.delenv("READER_PASSWORD", raising=False)

    class Container:
        store = object()  # would fail on first use: init must not get that far

    with pytest.raises(cli._Reportable) as caught:
        cli._init(Container())
    assert caught.value.payload["error"]["variable"] == "READER_PASSWORD"
