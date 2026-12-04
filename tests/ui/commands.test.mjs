/**
 * Command model (pure) tests for the `ops` page's action commands — OPS-46.
 *
 * Same method as tests/ui/dialog.test.mjs: plain node cannot import desktop/plugin.js
 * (it imports `react` and `@hermes/plugin-sdk`, and this repo has no node_modules), so the
 * test CUTS the delimited `dialog model` + `command model` sections out of the real file,
 * writes them to a temp .mjs and imports that. The command model reads `dialogModel` for
 * the page's one empty mark, which is why both sections are cut together.
 *
 * The contract: `build(show, key, input)` turns the owner's inputs into the exact `james`
 * text, quotes free text safely, and reports `complete`/`copyable` — never a literal
 * `<owner ...>` / `<BIND:PORT:HOST:PORT>` placeholder. Billed verbs carry the PLAN step
 * only; `--yes`, `--plan`, `--apply` and `--sync` never appear in a command.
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
const KEYS = ["start", "stop", "destroy", "ssh", "tunnel"]

const build = (show, key, input) => commandModel.build(show, key, input)
const commandOf = (show, key, input) => build(show, key, input).command
const templatesOf = (show, inputByKey) => commandModel.templates(show, inputByKey)

const RICH = {
  how: "record calls",
  reason: "owner asked",
  region: "us-east-1, eu-west-1",
  account: "acct-7",
  user: "ubuntu",
  port: "2222",
  key: "~/.ssh/id_ed25519",
  local: "8080:localhost:5432",
  remote: "db.internal:5432"
}

// ------------------------------------------------------------------- shape
test("test_five_actions_in_order", () => {
  for (const show of [GMS, STORAGE, {}]) {
    const model = templatesOf(show)
    assert.equal(model.length, 5)
    assert.deepEqual(model.map((entry) => entry.key), KEYS)
    for (const entry of model) {
      assert.equal(entry.verb, entry.key)
      assert.equal(typeof entry.label, "string")
      assert.ok(entry.label.length > 0, entry.key + " carries a label")
      assert.ok(entry.command.startsWith("james " + entry.key + " "), entry.command)
      assert.equal(typeof entry.note, "string")
      assert.equal(typeof entry.apply, "string")
      assert.equal(typeof entry.complete, "boolean")
      assert.equal(typeof entry.copyable, "boolean")
      assert.ok(Array.isArray(entry.missing))
      assert.equal(entry.copyable, entry.complete, entry.key + ": copyable mirrors complete")
      assert.deepEqual(Object.keys(entry).sort(),
        ["apply", "command", "complete", "copyable", "key", "label", "missing", "note", "verb"])
    }
  }
  assert.deepEqual(templatesOf(null).map((entry) => entry.key), KEYS)
})

// ------------------------------------------------------- billed verbs: plan only
test("test_start_builds_the_exact_plan_step_from_the_owner_input", () => {
  const plain = build(GMS, "start", { how: "record calls" })
  assert.equal(plain.command, "james start gms-recorder --how \"record calls\"")
  assert.equal(plain.complete, true)
  assert.equal(plain.copyable, true)
  assert.deepEqual(plain.missing, [])
  assert.ok(plain.apply.length > 0, "start explains the apply step in prose")

  // region is comma-separated and repeatable; account is one flag
  const scoped = build(GMS, "start", {
    how: "record calls", region: "us-east-1, eu-west-1", account: "acct-7"
  })
  assert.equal(scoped.command,
    "james start gms-recorder --how \"record calls\"" +
    ' --region "us-east-1" --region "eu-west-1" --account "acct-7"')

  // empty tokens are dropped, the owner's order is kept
  const gaps = build(GMS, "start", { how: "x", region: " , us-east-1 ,, eu-west-1 , " })
  assert.equal(gaps.command,
    'james start gms-recorder --how "x" --region "us-east-1" --region "eu-west-1"')

  // whitespace-only How is not an input
  const blank = build(GMS, "start", { how: "   " })
  assert.equal(blank.complete, false)
  assert.equal(blank.copyable, false)
  assert.ok(blank.missing.some((each) => each.includes("How")), JSON.stringify(blank.missing))
  assert.ok(!blank.command.includes("<"), blank.command)
})

test("test_stop_and_destroy_build_the_exact_plan_step", () => {
  const stop = build(GMS, "stop", { reason: "owner asked" })
  assert.equal(stop.command, "james stop gms-recorder --reason \"owner asked\"")
  assert.equal(stop.complete, true)
  assert.ok(stop.apply.length > 0)

  const destroy = build(GMS, "destroy", { reason: "owner asked", region: "eu-west-1", account: "acct-7" })
  assert.equal(destroy.command,
    'james destroy gms-recorder --reason "owner asked" --region "eu-west-1" --account "acct-7"')
  assert.equal(destroy.complete, true)

  // an empty reason is reported, and still no placeholder
  for (const key of ["stop", "destroy"]) {
    const empty = build(GMS, key, {})
    assert.equal(empty.complete, false, key)
    assert.equal(empty.copyable, false, key)
    assert.ok(empty.missing.some((each) => each.includes("Reason")), key + ": " + JSON.stringify(empty.missing))
    assert.ok(!empty.command.includes("<"), empty.command)
    assert.ok(empty.command.endsWith(" --reason \"\""), empty.command)
  }
})

test("test_owner_text_is_quoted_for_a_shell_paste", () => {
  assert.equal(commandModel.quoteValue("record calls"), "\"record calls\"")
  assert.equal(commandModel.quoteValue("echo \"x\""), "\"echo \\\"x\\\"\"")
  assert.equal(build(GMS, "start", { how: "echo \"x\"" }).command,
    "james start gms-recorder --how \"echo \\\"x\\\"\"")

  // a backslash doubles, `$` and backtick escape
  assert.equal(commandModel.quoteValue("a\\b"), "\"a\\\\b\"")
  assert.equal(commandModel.quoteValue("cost $5"), "\"cost \\$5\"")
  assert.equal(commandModel.quoteValue("run `x`"), "\"run \\`x\\`\"")

  const quoted = build(GMS, "destroy", { reason: "drop $HOME and `rm`" }).command
  assert.equal(quoted, "james destroy gms-recorder --reason \"drop \\$HOME and \\`rm\\`\"")

  // missing input still produces a quoted empty string, never `<...>`
  assert.equal(commandOf(GMS, "start", {}), "james start gms-recorder --how \"\"")
})

// ----------------------------------- every owner-supplied scope/access value is quoted
test("test_scope_and_access_inputs_are_quoted_too", () => {
  const start = build(GMS, "start", { how: "x", region: "us east, eu-west", account: "prod west" })
  assert.equal(start.command,
    'james start gms-recorder --how "x" --region "us east" --region "eu-west" --account "prod west"')
  const tunnel = build(GMS, "tunnel", {
    local: "8080:host:5432", remote: "db host:5432", user: "a b", port: "22", key: "/keys/a b"
  })
  assert.equal(tunnel.command,
    'james tunnel 10.0.0.4 --local "8080:host:5432" --remote "db host:5432"' +
    ' --user "a b" --port 22 --key "/keys/a b" --print')
  assert.equal(commandModel.quotedFlag("--user", ""), "")
  assert.equal(commandModel.quotedFlag("--user", "ubuntu"), ' --user "ubuntu"')
})

// ------------------------------------------------------------------- SSH
test("test_ssh_previews_the_declared_access_and_disables_without_an_address", () => {
  const bare = build(GMS, "ssh", {})
  assert.equal(bare.command, "james ssh 10.0.0.4 --print")
  assert.equal(bare.complete, true)
  assert.equal(bare.apply, "")

  // gms-storage1-fit's Declared access, prefilled by the UI and passed as input
  const declared = build(STORAGE, "ssh", {
    user: "ubuntu", port: "22", key: "~/.ssh/kevin-tailscale-tokyo.pem"
  })
  assert.equal(declared.command,
    "james ssh " + "\u2014" +
    ' --user "ubuntu" --port 22 --key "~/.ssh/kevin-tailscale-tokyo.pem" --print')
  assert.equal(declared.complete, false, "no observed address means nothing to copy")
  assert.equal(declared.copyable, false)
  assert.ok(declared.note.includes("observed.address is empty"), declared.note)

  // overrides, and port 0/empty omits the flag
  assert.equal(commandOf(GMS, "ssh", { user: "root", port: "2222", key: "~/.ssh/k" }),
    'james ssh 10.0.0.4 --user "root" --port 2222 --key "~/.ssh/k" --print')
  assert.equal(commandOf(GMS, "ssh", { port: "0" }), "james ssh 10.0.0.4 --print")
  assert.equal(commandOf(GMS, "ssh", { port: "" }), "james ssh 10.0.0.4 --print")

  // flags come in the order --user, --port, --key, then --print last
  const ordered = commandOf(GMS, "ssh", RICH)
  const order = ["--user \"ubuntu\"", "--port 2222", "--key \"~/.ssh/id_ed25519\"", "--print"]
  const positions = order.map((part) => ordered.indexOf(part))
  assert.ok(positions.every((position) => position > 0), String(positions))
  assert.deepEqual(positions.slice().sort((a, b) => a - b), positions)
  assert.ok(ordered.endsWith(" --print"), ordered)
})

// ------------------------------------------------------------------- tunnel
test("test_tunnel_needs_a_local_mapping_and_an_address", () => {
  const plain = build(GMS, "tunnel", { local: "8080:localhost:5432" })
  assert.equal(plain.command, 'james tunnel 10.0.0.4 --local "8080:localhost:5432" --print')
  assert.equal(plain.complete, true)
  assert.equal(plain.apply, "")

  const remote = build(GMS, "tunnel", { local: "8080:localhost:5432", remote: "db.internal:5432" })
  assert.equal(remote.command,
    'james tunnel 10.0.0.4 --local "8080:localhost:5432" --remote "db.internal:5432" --print')

  const bind = build(GMS, "tunnel", { local: "127.0.0.1:8080:localhost:5432" })
  assert.equal(bind.command, 'james tunnel 10.0.0.4 --local "127.0.0.1:8080:localhost:5432" --print')

  // local is required
  const missingLocal = build(GMS, "tunnel", {})
  assert.equal(missingLocal.complete, false)
  assert.equal(missingLocal.copyable, false)
  assert.ok(missingLocal.missing.some((each) => each.includes("Local")), JSON.stringify(missingLocal.missing))
  assert.equal(missingLocal.command, "james tunnel 10.0.0.4 --local \"\" --print")

  // no address is reported even with a mapping
  const noAddress = build(STORAGE, "tunnel", { local: "8080:localhost:5432" })
  assert.equal(noAddress.complete, false)
  assert.ok(noAddress.note.includes("observed.address is empty"), noAddress.note)
  assert.ok(!noAddress.command.includes("<"), noAddress.command)

  // the mapping is named as owner-supplied, never [not in backend]
  const note = build(GMS, "tunnel", { local: "8080:localhost:5432" }).note
  assert.ok(note.includes("owner-supplied"), note)
  assert.ok(note.includes("not a card fact"), note)
  assert.ok(!note.includes("[not in backend]"), note)
})

// ------------------------------------------------------------------- inputs
test("test_inputs_are_normalised_and_cards_without_an_id_cannot_copy", () => {
  // undefined, null and numeric fields never print `undefined`
  const odd = build(GMS, "start", { how: "x", region: null, account: undefined })
  assert.equal(odd.command, "james start gms-recorder --how \"x\"")
  assert.equal(build(GMS, "ssh", { port: 22 }).command, "james ssh 10.0.0.4 --port 22 --print")

  // a show with no card at all: every action renders, none is complete
  for (const entry of templatesOf({})) {
    assert.equal(entry.complete, false, entry.key)
    assert.equal(entry.copyable, false, entry.key)
    assert.ok(!entry.command.includes("<"), entry.key + ": " + entry.command)
  }
  const noCard = build({}, "start", { how: "x" })
  assert.equal(noCard.complete, false)
  assert.ok(noCard.missing.some((each) => each.includes("ID")), JSON.stringify(noCard.missing))

  // one input object per action, passed to templates()
  const model = templatesOf(GMS, {
    start: { how: "record calls" },
    stop: { reason: "owner asked" },
    destroy: { reason: "owner asked" },
    ssh: { user: "ubuntu" },
    tunnel: { local: "8080:localhost:5432" }
  })
  assert.deepEqual(model.map((entry) => entry.complete), [true, true, true, true, true])
  assert.equal(model[0].command, "james start gms-recorder --how \"record calls\"")
  assert.equal(model[3].command, 'james ssh 10.0.0.4 --user "ubuntu" --print')
})

// --------------------------------------------------- no --yes, no plan id
test("test_no_command_carries_a_placeholder_or_a_confirmation_flag", () => {
  const shows = [GMS, STORAGE, {}, null]
  const inputs = [RICH, {}, { how: "x", reason: "y", local: "1:2" }]
  for (const show of shows) {
    for (const input of inputs) {
      for (const entry of templatesOf(show, {
        start: input, stop: input, destroy: input, ssh: input, tunnel: input
      })) {
        const text = entry.command
        for (const needle of ["<owner", "<BIND", "<", "--yes", "--plan", "--apply", "--sync",
          "plan_id", "PLAN_ID"]) {
          assert.ok(!text.includes(needle), entry.key + " carries " + needle + ": " + text)
        }
        assert.ok(!/\byes\b/.test(text), entry.key + ": " + text)
        // the copyable plan step carries no confirmation flag and no plan id
        assert.ok(!/plan/i.test(text), entry.key + ": " + text)
      }
    }
  }
  // the section itself holds no placeholder literal and no stored plan id
  const commandOnly = sectionText.slice(sectionText.indexOf("// ===== command model"))
  assert.ok(!commandOnly.includes("<owner text>"))
  assert.ok(!commandOnly.includes("<owner reason>"))
  assert.ok(!commandOnly.includes("<BIND:PORT:HOST:PORT>"))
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

  assert.equal(commandModel.regionFlags(""), "")
  assert.equal(commandModel.regionFlags("a"), " --region \"a\"")
  assert.equal(commandModel.regionFlags("a, b"), " --region \"a\" --region \"b\"")
})

// ------------------------------------------------------------------- notes
test("test_notes_name_transient_inputs_and_the_state_line_is_honest", () => {
  assert.equal(commandModel.STATE_NOTE,
    "james v1.2.0 does not report active operations; this panel prepares commands only.")

  for (const key of ["start", "stop", "destroy"]) {
    const note = build(GMS, key, { how: "x", reason: "y" }).note
    assert.ok(note.includes("transient"), key + ": " + note)
    assert.ok(note.includes("not card facts"), key + ": " + note)
    assert.ok(!note.includes("[not in backend]"), key + ": " + note)
  }
  assert.ok(build(GMS, "ssh", {}).note.includes("--print"), "SSH explains --print")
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
  assert.equal(dialogModel.DASH, "\u2014")
  // `complete` is the one gate: every incomplete entry says why
  for (const entry of templatesOf(GMS)) {
    if (entry.complete) assert.deepEqual(entry.missing, [])
    else assert.ok(entry.missing.length > 0, entry.key)
  }
})
