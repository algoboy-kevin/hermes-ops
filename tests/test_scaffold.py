"""Scaffold tests for the `ops` plugin.

Pins only what is already decided for v1.0.0: the manifest is a UI-only plugin and
``register(ctx)`` registers nothing (no CLI, no tools, no skill, no prompt hint).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import ruamel.yaml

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


class RecordingCtx:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def register_cli_command(self, **kwargs) -> None:
        self.calls.append(("cli", kwargs))

    def register_tool(self, **kwargs) -> None:
        self.calls.append(("tool", kwargs))

    def register_skill(self, *args, **kwargs) -> None:
        self.calls.append(("skill", args))

    def register_system_prompt_section(self, *args, **kwargs) -> None:
        self.calls.append(("prompt", args))


def test_manifest_fields():
    m = _manifest()
    assert m["name"] == "ops"
    assert m["kind"] == "standalone"
    assert m["provides_tools"] == []
    assert m["provides_hooks"] == []
    assert isinstance(m["version"], str) and m["version"].count(".") == 2


def test_register_registers_nothing():
    ctx = RecordingCtx()
    _load_package().register(ctx)
    assert ctx.calls == []


def test_register_never_raises_when_the_host_is_broken():
    class Broken:
        def register_cli_command(self, **kwargs):
            raise RuntimeError("host refused")

        def register_tool(self, **kwargs):
            raise RuntimeError("host refused")

        def register_skill(self, *args, **kwargs):
            raise RuntimeError("host refused")

        def register_system_prompt_section(self, *args, **kwargs):
            raise RuntimeError("host refused")

    _load_package().register(Broken())


def test_the_package_copy_of_spawn_cannot_start_a_process():
    """Parent hardening (OPS-21 review): a real `aws` ran once through the PACKAGE copy of
    spawn.py, which conftest's module-level bomb did not reach. subprocess itself is bombed."""
    root = Path(__file__).resolve().parent.parent
    name = "ops_pkg_spawn_probe"
    spec = importlib.util.spec_from_file_location(
        name, root / "__init__.py", submodule_search_locations=[str(root)])
    package = importlib.util.module_from_spec(spec)
    sys.modules[name] = package
    try:
        spec.loader.exec_module(package)
        package_spawn = importlib.import_module(name + ".spawn")
        with pytest.raises(AssertionError, match="a test must not start a process"):
            package_spawn.run_command(["aws", "--version"], timeout=5)
    finally:
        for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
            del sys.modules[key]
