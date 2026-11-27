"""OPS-14: static guards on the ops desktop page asset (no fastapi, no node).

``desktop/plugin.js`` is loaded UNCOMPILED by the Hermes desktop app, so the shape of
the file is itself a contract: it may import only `react` and the plugin SDK, it must
not reach for a browser API (localStorage, the clipboard) or the network directly (the
host's REST door is the only way out), the pure `core` section must stay free of React,
the SDK, the DOM and the clock, and the file must stay one reasonably sized module
because the app reads it from disk on every start.

The behaviour of `core` is pinned separately, in node: ``tests/ui/core.test.mjs``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "desktop" / "plugin.js"
PLUGIN_YAML = ROOT / "plugin.yaml"
MANIFEST = ROOT / "dashboard" / "manifest.json"

ALLOWED_IMPORTS = {"react", "@hermes/plugin-sdk", "react/jsx-runtime"}
MAX_BYTES = 120000

#: Calls a browser page may use and this asset may not: the host owns them.
#: `fetch`/`eval` are matched at a CALL position (no identifier character before them),
#: so the frozen helper name `shouldRefetch(` is not a `fetch(` call while a real call —
#: `fetch(...)`, `.fetch(...)` — still is.
FORBIDDEN_APIS = (
    ("localStorage", r"localStorage"),
    ("fetch(", r"(?<![A-Za-z0-9_$])fetch\s*\("),
    ("eval(", r"(?<![A-Za-z0-9_$])eval\s*\("),
    ("new Function", r"new\s+Function"),
    ("XMLHttpRequest", r"XMLHttpRequest"),
    ("http://", r"http://"),
    ("https://", r"https://"),
    ("navigator.clipboard", r"navigator\s*\.\s*clipboard"),
)

#: The pure block may not touch React, the SDK, the DOM or the clock.
FORBIDDEN_IN_CORE = (
    "createElement",
    "useState",
    "useEffect",
    "host.",
    "ctx.",
    "Date.now",
    "new Date",
    "Math.random",
    "document.",
    "window.",
)

CORE_BEGIN = "// ===== core (pure, exported for tests) ====="
CORE_END = "// ===== end core ====="


def source() -> str:
    assert PLUGIN.is_file(), "desktop/plugin.js is missing (the /ops page would not load)"
    return PLUGIN.read_text(encoding="utf-8")


def without_comments(text: str) -> str:
    """The source with `/* */` and `//` comments removed, strings left intact."""
    out = []
    index = 0
    quote = None
    while index < len(text):
        char = text[index]
        pair = text[index:index + 2]
        if quote is not None:
            out.append(char)
            if char == "\\" and index + 1 < len(text):
                out.append(text[index + 1])
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in "\"'`":
            quote = char
            out.append(char)
            index += 1
            continue
        if pair == "/*":
            end = text.find("*/", index + 2)
            index = len(text) if end == -1 else end + 2
            continue
        if pair == "//":
            end = text.find("\n", index)
            index = len(text) if end == -1 else end
            continue
        out.append(char)
        index += 1
    return "".join(out)


def core_section(text: str) -> str:
    start = text.find(CORE_BEGIN)
    assert start != -1, f'the core section marker "{CORE_BEGIN}" is missing'
    end = text.find(CORE_END, start)
    assert end != -1, f'the core section is not closed by "{CORE_END}"'
    return text[start:end]


def declared_version() -> str:
    found = re.search(r'const\s+VERSION\s*=\s*"([^"]*)"', source())
    assert found is not None, 'desktop/plugin.js must carry `const VERSION = "..."`'
    return found.group(1)


def test_plugin_js_imports_only_the_allowed_specifiers() -> None:
    specifiers = re.findall(r"""from\s+['"]([^'"]+)['"]""", source())
    assert specifiers, "no imports found: the page must import react and the SDK"
    illegal = [specifier for specifier in specifiers if specifier not in ALLOWED_IMPORTS]
    assert illegal == [], (
        f"desktop/plugin.js imports {illegal}; only {sorted(ALLOWED_IMPORTS)} are allowed"
    )
    relative = [specifier for specifier in specifiers if specifier.startswith(".")]
    assert relative == [], f"a desktop plugin is one self-contained file: no relative imports {relative}"


def test_plugin_js_has_no_forbidden_apis() -> None:
    text = without_comments(source())
    found = [label for label, pattern in FORBIDDEN_APIS if re.search(pattern, text)]
    assert found == [], f"desktop/plugin.js reaches for {found} outside a comment"


def test_plugin_js_default_export_and_core() -> None:
    text = source()
    assert "export default plugin" in text, "the default export must be the plugin object"
    assert "export const core" in text, "the pure core must be a named export"
    assert "id: PLUGIN_ID" in text, "the plugin object must carry id: PLUGIN_ID"
    assert "register(ctx)" in text, "the plugin must expose register(ctx)"
    size = PLUGIN.stat().st_size
    assert size < MAX_BYTES, f"desktop/plugin.js is {size} bytes, over the {MAX_BYTES}-byte budget"


def test_version_parity() -> None:
    """`const VERSION` in plugin.js, plugin.yaml and the manifest are one version."""
    version = declared_version()
    yaml_version = None
    for line in PLUGIN_YAML.read_text(encoding="utf-8").splitlines():
        if line.startswith("version:"):
            yaml_version = line.split(":", 1)[1].strip().strip('"').strip("'")
            break
    assert yaml_version is not None, "plugin.yaml carries no version line"
    manifest_version = json.loads(MANIFEST.read_text(encoding="utf-8"))["version"]
    assert version == yaml_version == manifest_version, (
        f"version drift: plugin.js={version!r} plugin.yaml={yaml_version!r}"
        f" manifest={manifest_version!r}"
    )


def test_core_section_is_pure() -> None:
    block = core_section(source())
    found = [token for token in FORBIDDEN_IN_CORE if token in block]
    assert found == [], f"the pure core must not use {found}"
    assert "export const core" in block, "the core object is the last statement of the block"
