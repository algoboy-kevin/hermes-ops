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
    #: The card dialog's Copy button is the one clipboard write this asset may make
    #: (S5 section 3); every other clipboard use stays forbidden. The scoped rule — the
    #: exact call, exactly once, inside `function CardDialog` — lives in
    #: test_plugin_js_uses_no_timers_and_clipboard_only_in_the_dialog_copy.
    ("navigator.clipboard", r"navigator\s*\.\s*clipboard(?!\s*\.\s*writeText)"),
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


#: OPS-14 part B added the page components BELOW the core. The core is part A's
#: contract, pinned here byte for byte: the digest is of the text between the two
#: markers (inclusive). Re-pinned once, on the owner's 2026-11-27 review of the installed page
#: (OPS-17): `RESERVED.header` (the header's Sync all) was removed and `EMPTY_TEXT` lost its
#: duplicate "No cards yet." and its backticks; the diff against def6106 is exactly those two
#: hunks. Any other core change must fail this test. Re-pinned a second time by the v0.1.0
#: version bump (`const VERSION` is inside the core): that line is the only difference. Re-pinned a
#: third time by the v0.2.0 page (OPS-28: `tileModel` drift/dead, the `driftOnly` filter) and a
#: fourth by the v0.2.0 version bump (`const VERSION` again, in its own commit).
#: Re-pinned a third time by OPS-28 (v0.2.0 page): `tileModel` gained drift/dead,
#: `filterCards`/`activeFilterCount`/`initialNav`/`navReducer` gained `driftOnly`; nothing
#: else in the core changed (five hunks: filterCards, activeFilterCount, tileModel,
#: initialNav+NAV_KEYS, clearFilters).
#: Re-pinned a fifth time by the v1.0.0 version bump (OPS-39): `const VERSION` again, and that
#: line is the only difference.
CORE_SHA256 = "45102b6517a8fe0e881106000a17d9aa8227783f5f3a6d7aa3682d5a72ce5d13"


def core_bytes(text: str) -> bytes:
    """The delimited core section, both marker lines included."""
    start = text.find(CORE_BEGIN)
    assert start != -1, f'the core section marker "{CORE_BEGIN}" is missing'
    end = text.find(CORE_END, start)
    assert end != -1, f'the core section is not closed by "{CORE_END}"'
    return text[start:end + len(CORE_END)].encode("utf-8")


def test_core_section_is_byte_identical_to_part_a() -> None:
    import hashlib

    digest = hashlib.sha256(core_bytes(source())).hexdigest()
    assert digest == CORE_SHA256, (
        f"the core section changed: sha256 {digest} != {CORE_SHA256} (part A is frozen)"
    )


def test_plugin_js_uses_no_timers_and_clipboard_only_in_the_dialog_copy() -> None:
    """S5 section 5: refetch on focus and on Refresh, never on a timer.

    The dialogs' Copy buttons are the only clipboard writes the page may make (S5 sections 3
    and 3b), and both go through ONE function: `navigator.clipboard` may appear ONLY as the
    single call `navigator.clipboard.writeText(`, exactly once, inside `function copyText`.
    """
    text = without_comments(source())
    found = [
        token
        for token in ("setInterval", "setTimeout", "requestAnimationFrame", "localStorage")
        if token in text
    ]
    assert found == [], f"desktop/plugin.js reaches for {found} outside a comment"

    assert text.count("navigator.clipboard") == 1, (
        "navigator.clipboard may appear exactly once — inside copyText — found "
        f"{text.count('navigator.clipboard')}"
    )
    assert text.count("navigator.clipboard.writeText(") == 1, (
        "the one clipboard use must be the call `navigator.clipboard.writeText(`"
    )

    start = text.find("function copyText")
    assert start != -1, "desktop/plugin.js must define `function copyText`"
    after = text.find("\nfunction ", start + len("function copyText"))
    segment = text[start:] if after == -1 else text[start:after]
    assert "navigator.clipboard.writeText(" in segment, (
        "the one clipboard write must live inside `function copyText`"
    )
    assert text.count("copyText(") == 5, (
        "copyText is defined once and called by exactly four places (CardDialog's edit copy, "
        "NewInstanceDialog, the six action buttons, the untracked rows); found "
        f"{text.count('copyText(')} occurrences of `copyText(`"
    )


def test_reserved_buttons_have_no_handlers() -> None:
    """S5 section 4: a reserved control is disabled, badged and inert."""
    text = source()
    start = text.find("function ReservedButton")
    assert start != -1, "desktop/plugin.js must define `function ReservedButton`"
    after = text.find("\nfunction ", start + len("function ReservedButton"))
    segment = text[start:] if after == -1 else text[start:after]
    for token in ("onClick", "onMouse", "onKey", "onFocus"):
        assert token not in segment, f"ReservedButton must carry no {token} handler"
    assert "disabled: true" in segment, "ReservedButton must render a disabled button"


#: OPS-15's pure half: the dialog model, cut out and pinned by tests/ui/dialog.test.mjs.
DIALOG_BEGIN = "// ===== dialog model (pure, exported for tests) ====="
DIALOG_END = "// ===== end dialog model ====="

#: The dialog model is as pure as the core: no React, no SDK, no host, no DOM, no clock.
FORBIDDEN_IN_DIALOG = (
    "createElement",
    "useState",
    "useEffect",
    "core.",
    "host.",
    "ctx.",
    "Date.now",
    "new Date",
    "Math.random",
    "document.",
    "window.",
    "navigator",
)


def dialog_section(text: str) -> str:
    start = text.find(DIALOG_BEGIN)
    assert start != -1, f'the dialog model marker "{DIALOG_BEGIN}" is missing'
    end = text.find(DIALOG_END, start)
    assert end != -1, f'the dialog model section is not closed by "{DIALOG_END}"'
    return text[start:end]


def test_dialog_model_section_is_pure() -> None:
    """The dialog model is self-contained: no React, no SDK, no DOM, no clock."""
    block = dialog_section(source())
    found = [token for token in FORBIDDEN_IN_DIALOG if token in block]
    assert found == [], f"the pure dialog model must not use {found}"
    assert "export const dialogModel" in block, (
        "the dialog model object is the last statement of the block"
    )


def test_core_still_pinned_and_dialog_section_present() -> None:
    """The frozen core and the new dialog model live side by side, one of each."""
    import hashlib

    text = source()
    digest = hashlib.sha256(core_bytes(text)).hexdigest()
    assert digest == CORE_SHA256, (
        f"the core section changed: sha256 {digest} != {CORE_SHA256} (part A is frozen)"
    )
    assert text.count(CORE_BEGIN) == 1 and text.count(CORE_END) == 1, (
        "each core marker must appear exactly once"
    )
    assert text.count(DIALOG_BEGIN) == 1 and text.count(DIALOG_END) == 1, (
        "each dialog marker must appear exactly once"
    )
    assert "export const dialogModel" in text, "the dialog model export is missing"
