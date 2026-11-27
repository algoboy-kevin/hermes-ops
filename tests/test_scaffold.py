"""Scaffold tests for the `ops` plugin.

Pins only what is already decided: the manifest, that register(ctx) registers the one
CLI command and never raises, and that the CLI is a loud stub (exit 2), never a silent
success. No behaviour is tested because none exists yet.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

import pytest
import ruamel.yaml

from cli import CLI_NAME, NOT_IMPLEMENTED_EXIT, ops_command, register_cli

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_YAML = ROOT / "plugin.yaml"


def _manifest() -> dict:
    return ruamel.yaml.YAML(typ="safe").load(PLUGIN_YAML.read_text())


def _load_package():
    name = "ops_plugin_under_test"
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class FakeCtx:
    def __init__(self) -> None:
        self.cli: list[dict] = []

    def register_cli_command(self, **kwargs) -> None:
        self.cli.append(kwargs)


def test_manifest_fields():
    m = _manifest()
    assert m["name"] == "ops"
    assert m["kind"] == "standalone"
    assert m["provides_tools"] == []
    assert m["provides_hooks"] == []
    assert isinstance(m["version"], str) and m["version"].count(".") == 2


def test_register_adds_exactly_the_ops_cli_command():
    ctx = FakeCtx()
    _load_package().register(ctx)
    assert [c["name"] for c in ctx.cli] == [CLI_NAME] == ["ops"]
    # The package loads cli.py as a submodule, so compare by name, not identity.
    assert ctx.cli[0]["setup_fn"].__name__ == register_cli.__name__
    assert ctx.cli[0]["handler_fn"].__name__ == ops_command.__name__


def test_register_never_raises_when_the_host_rejects_the_command():
    class Broken:
        def register_cli_command(self, **kwargs):
            raise RuntimeError("host refused")

    _load_package().register(Broken())


def test_cli_is_a_loud_stub(capsys):
    parser = argparse.ArgumentParser(prog="hermes ops")
    register_cli(parser)
    rc = ops_command(parser.parse_args([]))
    assert rc == NOT_IMPLEMENTED_EXIT == 2
    assert "NOT IMPLEMENTED" in capsys.readouterr().err
