/**
 * Command model (pure) tests for the `ops` page's copyable commands — OPS-42.
 *
 * Same method as tests/ui/dialog.test.mjs: plain node cannot import desktop/plugin.js
 * (it imports `react` and `@hermes/plugin-sdk`, and this repo has no node_modules), so the
 * test CUTS the delimited `dialog model` + `command model` sections out of the real file,
 * writes them to a temp .mjs and imports that. The command model reads `dialogModel` for
 * the page's one empty mark, which is why both sections are cut together.
 *
 * The contract is §5 of the OPS-37 architecture: exact `james` text built from named
 * fields of `show.card`; billed verbs carry the PLAN step only; `--yes` and a plan id are
 * never copyable; region/account and the tunnel's local/remote mapping are not card fields
 * and are named `[not in backend]` instead of invented.
 *
 * Run: node --test tests/ui/commands.test.mjs
 */

import assert from "node:assert/strict"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { after, test } from "node:test"
import { fileURLToPath, pathToFileURL } from "node:url"

const HERE = path.dirname(fileURLToPath(import.meta.url))
const ROOT = path.resolve(HERE, "..", "..")
const PLUGIN = path.join(ROOT, "desktop", "plugin.js")
const FIXTURES = path.join(HERE, "fixtures")

const BEGIN = "// ===== dialog model (pure, exported for tests) ====="
const END = "// ===== end command model ====="

/** The two pure sections, as one standalone module (dialogModel above commandModel). */
function commandSource(text) {
  const start = text.indexOf(BEGIN)
  assert.notEqual(start, -1, `desktop/plugin.js has no "${BEGIN}" line`)
  const stop = text.indexOf(END)
  assert.notEqual(stop, -1, `desktop/plugin.js has no "${END}" line`)
  assert.ok(stop > start, "the command model section ends before it starts")
  return text.slice(start, stop + END.length) + "\n"
}

const sectionText = commandSource(fs.readFileSync(PLUGIN, "utf8"))
const tmpfile = path.join(os.tmpdir(), `ops-commands-${process.pid}-${Date.now()}.mjs`)
fs.writeFileSync(tmpfile, sectionText, "utf8")
after(() => fs.rmSync(tmpfile, { force: true }))

const { commandModel, dialogModel } = await import(pathToFileURL(tmpfile).href)

// ------------------------------------------------------------------- fixtures
const readFixture = (name) => JSON.parse(fs.readFileSync(path.join(FIXTURES, name), "utf8"))
const GMS = readFixture("detail-gms-recorder.json")
const STORAGE = readFixture("detail-gms-storage1-fit.json")
const DASH = "\u2014"
const KEYS = ["start", "stop", "destroy", "ssh", "tunnel"]

const at = (show, key) => commandModel.templates(show).find((entry) => entry.key === key)
const commandsOf = (show) => commandModel.templates(show).map((entry) => entry.command)

// ------------------------------------------------------------------- shape
test("test_five_templates_in_order", () => {
  for (const show of [GMS, STORAGE, {}]) {
    const model = commandModel.templates(show)
    assert.equal(model.length, 5)
    assert.deepEqual(model.map((entry) => entry.key), KEYS)
    for (const entry of model) {
      assert.equal(entry.verb, entry.key)
      assert.equal(typeof entry.label, "string")
      assert.ok(entry.label.length > 0, entry.key + " carries a label")
      assert.ok(entry.command.startsWith("james " + entry.key + " "), entry.command)
      assert.equal(typeof entry.note, "string")
      assert.equal(typeof entry.apply, "string")
      assert.equal(typeof entry.copyable, "boolean")
      assert.deepEqual(Object.keys(entry).sort(),
        ["apply", "command", "copyable", "key", "label", "note", "verb"])
    }
  }
})

// ------------------------------------------------------- billed verbs: plan only
test("test_billed_commands_are_the_plan_step_only", () => {
  assert.equal(at(GMS, "start").command, "james start gms-recorder --how \"<owner text>\"")
  assert.equal(at(GMS, "stop").command, "james stop gms-recorder --reason \"<owner reason>\"")
  assert.equal(at(GMS, "destroy").command, "james destroy gms-recorder --reason \"<owner reason>\"")
  assert.equal(at(STORAGE, "start").command, "james start gms-storage1-fit --how \"<owner text>\"")

  // the owner's words are a placeholder, never a fabricated sentence
  for (const key of ["start", "stop", "destroy"]) {
    const entry = at(GMS, key)
    assert.ok(entry.command.includes("<"), key + " keeps an owner-supplied placeholder")
    assert.ok(entry.apply.length > 0, key + " explains the apply step in prose")
    // the copyable plan step carries no confirmation flag and no plan id
    assert.ok(!entry.command.includes("--yes"), entry.command)
    assert.ok(!/--plan\b/.test(entry.command), entry.command)
    assert.ok(!/plan/i.test(entry.command), entry.command)
  }
  // access verbs are previews: the apply step is not prose but the command itself is dry
  assert.equal(at(GMS, "ssh").apply, "")
  assert.equal(at(GMS, "tunnel").apply, "")
})

// ------------------------------------------------------------------- SSH
test("test_ssh_omits_empty_flags_and_disables_on_empty_address", () => {
  // gms-recorder: LoginUser "", Port 0, KeyPointer "" — every optional flag is omitted
  const gms = at(GMS, "ssh")
  assert.equal(gms.command, "james ssh 10.0.0.4 --print")
  assert.equal(gms.copyable, true)

  // gms-storage1-fit: no observed address, so the template shows the dash and cannot copy
  const stopped = at(STORAGE, "ssh")
  assert.equal(stopped.command,
    "james ssh " + DASH + " --user ubuntu --port 22 --key ~/.ssh/kevin-tailscale-tokyo.pem --print")
  assert.equal(stopped.copyable, false)
  assert.ok(stopped.note.includes("Observed.Address is empty"), stopped.note)

  // flags come in the §5 order, and --print is last
  const order = ["--user ubuntu", "--port 22", "--key ~/.ssh/kevin-tailscale-tokyo.pem", "--print"]
  const positions = order.map((part) => stopped.command.indexOf(part))
  assert.ok(positions.every((position) => position > 0), String(positions))
  assert.deepEqual(positions.slice().sort((a, b) => a - b), positions)
  assert.ok(stopped.command.endsWith(" --print"))
})

// ------------------------------------------------------------------- tunnel
test("test_tunnel_is_a_preview_with_an_owner_supplied_mapping", () => {
  const gms = at(GMS, "tunnel")
  assert.equal(gms.command, "james tunnel 10.0.0.4 --local <BIND:PORT:HOST:PORT> --print")
  assert.equal(gms.copyable, true)
  assert.ok(gms.note.includes(commandModel.NOT_IN_BACKEND), gms.note)
  // local/remote mapping is the owner's: no fabricated port pair
  assert.ok(!/\d+:\d+/.test(gms.command), gms.command)

  const stopped = at(STORAGE, "tunnel")
  assert.ok(stopped.command.includes(" --local <BIND:PORT:HOST:PORT>"))
  assert.ok(stopped.command.includes(" --user ubuntu --port 22 "))
  assert.ok(stopped.command.endsWith(" --print"))
  assert.equal(stopped.copyable, false)
})

// ------------------------------------------------------------------- notes
test("test_notes_name_what_is_not_in_the_backend", () => {
  assert.equal(commandModel.NOT_IN_BACKEND, "[not in backend]")
  for (const key of ["start", "stop", "destroy"]) {
    const note = at(GMS, key).note
    assert.ok(note.includes("[not in backend]"), note)
    assert.ok(note.includes("--region") && note.includes("--account"), note)
    // the command itself never invents a region or an account
    assert.ok(!at(GMS, key).command.includes("--region"))
    assert.ok(!at(GMS, key).command.includes("--account"))
  }
  const tunnel = at(GMS, "tunnel").note
  assert.ok(tunnel.includes("[not in backend]"), tunnel)
  assert.ok(tunnel.includes("--local") || tunnel.includes("mapping"), tunnel)
})

// ------------------------------------------------------------------- copyability
test("test_copy_is_disabled_exactly_when_the_fields_are_missing", () => {
  const gms = commandModel.templates(GMS)
  assert.ok(gms.every((entry) => entry.copyable === true), "a card with an address copies all five")

  const stopped = commandModel.templates(STORAGE)
  const byKey = (key) => stopped.find((entry) => entry.key === key)
  // billed verbs need the card id, which this card has
  assert.equal(byKey("start").copyable, true)
  assert.equal(byKey("stop").copyable, true)
  assert.equal(byKey("destroy").copyable, true)
  // access verbs need an observed address, which this card does not have
  assert.equal(byKey("ssh").copyable, false)
  assert.equal(byKey("tunnel").copyable, false)

  // a show with no card at all: every template still renders, none of them copyable
  const empty = commandModel.templates({})
  assert.equal(empty.length, 5)
  for (const entry of empty) {
    assert.equal(entry.copyable, false, entry.key)
  }
  assert.equal(at({}, "start").command, "james start " + DASH + " --how \"<owner text>\"")
  assert.equal(at({}, "ssh").command, "james ssh " + DASH + " --print")

  // an empty env is the same as no show
  assert.equal(commandModel.templates(null).length, 5)
  assert.ok(commandModel.templates(null).every((entry) => entry.copyable === false))
})

// --------------------------------------------------- no --yes, no plan id
test("test_no_copyable_string_carries_yes_or_a_plan_id", () => {
  for (const show of [GMS, STORAGE, {}]) {
    for (const entry of commandModel.templates(show)) {
      const text = entry.command
      assert.ok(!text.includes("--yes"), entry.key + ": " + text)
      assert.ok(!/\byes\b/.test(text), entry.key + ": " + text)
      assert.ok(!/--plan\b/.test(text), entry.key + ": " + text)
      assert.ok(!/plan[-_ ]?id/i.test(text), entry.key + ": " + text)
      assert.ok(!/\bplan\b/i.test(text), entry.key + ": " + text)
      assert.ok(!text.includes("--apply"), entry.key + ": " + text)
      assert.ok(!text.includes("--sync"), entry.key + ": " + text)
    }
  }
  // the section carries no stored plan id either: no hex-looking token after "plan"
  assert.ok(!/plan\s+[0-9a-f]{6,}/i.test(sectionText))
})

// --------------------------------------------------------------- port handling
test("test_port_zero_and_empty_strings_omit_their_flags", () => {
  assert.equal(commandModel.portFlag(0), "")
  assert.equal(commandModel.portFlag("0"), "")
  assert.equal(commandModel.portFlag(""), "")
  assert.equal(commandModel.portFlag(null), "")
  assert.equal(commandModel.portFlag(undefined), "")
  assert.equal(commandModel.portFlag(22), " --port 22")
  assert.equal(commandModel.portFlag("2222"), " --port 2222")

  assert.equal(commandModel.commandFlag("--user", ""), "")
  assert.equal(commandModel.commandFlag("--user", null), "")
  assert.equal(commandModel.commandFlag("--user", "ubuntu"), " --user ubuntu")

  const card = {
    card: {
      ID: "x",
      Declared: { LoginUser: "", Port: "0", KeyPointer: "" },
      Observed: { Address: "1.2.3.4" }
    }
  }
  assert.equal(at(card, "ssh").command, "james ssh 1.2.3.4 --print")
  assert.equal(at(card, "tunnel").command, "james tunnel 1.2.3.4 --local <BIND:PORT:HOST:PORT> --print")
})

// ------------------------------------------------------------------- purity
test("test_the_command_section_reaches_no_clipboard_network_or_clock", () => {
  const commandOnly = sectionText.slice(sectionText.indexOf("// ===== command model"))
  for (const token of ["navigator", "clipboard", "writeText", "fetch(", "XMLHttpRequest",
    "localStorage", "Date.now", "new Date", "Math.random", "document.", "window.",
    "createElement", "useState", "useEffect", "ctx.", "host."]) {
    assert.ok(!commandOnly.includes(token), "the pure command model must not use " + token)
  }
  // it builds text only: no execution API of any kind
  for (const token of ["exec", "spawn", "execSync", "child_process"]) {
    assert.ok(!commandOnly.includes(token), "the command model must not " + token)
  }
  assert.ok(sectionText.includes("export const commandModel"), "the model is exported")
  // the dialog model it reads is the one above it, unchanged in name
  assert.equal(dialogModel.DASH, DASH)
})
