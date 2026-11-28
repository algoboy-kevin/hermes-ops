/**
 * Dialog model (pure) tests for the `ops` card dialog — OPS-15.
 *
 * Same method as tests/ui/core.test.mjs: plain node cannot import desktop/plugin.js
 * (it imports `react` and `@hermes/plugin-sdk`, and this repo has no node_modules), so
 * the test CUTS the delimited `dialog model` section out of the real file, writes it to
 * a temp .mjs and imports that. The section is self-contained (its own constants and
 * the `export const dialogModel` statement), which is what makes this work and is itself
 * asserted by tests/test_desktop_assets.py.
 *
 * The card, its mounts, incarnations and log are the payload the real API produced
 * (tests/ui/fixtures/detail-*.json), so the model cannot drift from what the dialog will
 * receive. `NOW` is the fixtures' frozen clock.
 *
 * Run: node --test tests/ui/dialog.test.mjs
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
const END = "// ===== end dialog model ====="

/** Everything between the two marker lines, exclusive, as a standalone ESM module. */
function dialogSource(text) {
  const lines = text.split("\n")
  const start = lines.indexOf(BEGIN)
  assert.notEqual(start, -1, `desktop/plugin.js has no "${BEGIN}" line`)
  const stop = lines.indexOf(END)
  assert.notEqual(stop, -1, `desktop/plugin.js has no "${END}" line`)
  assert.ok(stop > start, "the dialog model section ends before it starts")
  return lines.slice(start + 1, stop).join("\n") + "\n"
}

const tmpfile = path.join(os.tmpdir(), `ops-dialog-${process.pid}-${Date.now()}.mjs`)
fs.writeFileSync(tmpfile, dialogSource(fs.readFileSync(PLUGIN, "utf8")), "utf8")
after(() => fs.rmSync(tmpfile, { force: true }))

const { dialogModel } = await import(pathToFileURL(tmpfile).href)

// ------------------------------------------------------------------- fixtures
const readFixture = (name) => JSON.parse(fs.readFileSync(path.join(FIXTURES, name), "utf8"))

const gms = readFixture("detail-gms-recorder.json")
const many = readFixture("detail-many-mounts.json")
const draft = readFixture("detail-draft-box.json")
const naked = readFixture("detail-naked-run.json")
const gone = readFixture("detail-gone-box.json")
const old = readFixture("detail-old-ec2.json")

/** The fixtures' frozen clock. */
const NOW = Date.parse("2026-11-27T12:00:00Z")
const iso = (offsetMs) => new Date(NOW + offsetMs).toISOString()

const MONEY = "\u00b7" // the middle dot between the two rates

// -------------------------------------------------------------- relativeTime
test("test_relative_time", () => {
  const { relativeTime, DASH } = dialogModel
  assert.equal(DASH, "-")
  assert.equal(relativeTime(null, NOW), "-")
  assert.equal(relativeTime(undefined, NOW), "-")
  assert.equal(relativeTime("", NOW), "-")
  assert.equal(relativeTime("garbage", NOW), "-")
  assert.equal(relativeTime(iso(-30 * 1000), NOW), "just now")
  assert.equal(relativeTime(iso(-59 * 1000), NOW), "just now")
  assert.equal(relativeTime(iso(-60 * 1000), NOW), "1m ago")
  assert.equal(relativeTime(iso(-3599 * 1000), NOW), "59m ago")
  assert.equal(relativeTime(iso(-3600 * 1000), NOW), "1h ago")
  assert.equal(relativeTime(iso(-86400 * 1000), NOW), "1d ago")
  assert.equal(relativeTime(iso(-3 * 86400 * 1000), NOW), "3d ago")
  // a future timestamp is not "in -1m": it reads as just now
  assert.equal(relativeTime(iso(10 * 1000), NOW), "just now")
})

// ---------------------------------------------------------------- mountRows
test("test_mount_rows", () => {
  const rows = dialogModel.mountRows(gms.card)
  assert.equal(rows.length, 2)
  // product ascending, then observed before declared
  assert.deepEqual(rows.map((row) => row.source), ["observed", "declared"])
  assert.deepEqual(rows.map((row) => row.build_tag), ["82ddc55", "9f3a1c2"])
  assert.deepEqual(rows.map((row) => row.product), ["gms", "gms"])
  for (const row of rows) {
    assert.equal(row.mismatch, true)
    assert.equal(row.tags, "observed 82ddc55 != declared 9f3a1c2")
    assert.deepEqual(Object.keys(row).sort(),
      ["build_tag", "mismatch", "product", "seen_at", "source", "tags"])
  }
  // seen_at is the fixture's own stamp, read off the row that source came from
  const seenOf = (source) => gms.card.mounts.find((row) => row.source === source).seen_at
  assert.deepEqual(rows.map((row) => row.seen_at), [seenOf("observed"), seenOf("declared")])

  const manyRows = dialogModel.mountRows(many.card)
  assert.deepEqual(manyRows.map((row) => row.product), ["gms", "hub", "rec"])
  for (const row of manyRows) {
    assert.equal(row.mismatch, false)
    assert.equal(row.tags, "")
  }

  assert.deepEqual(dialogModel.mountRows(draft.card), [])
  assert.deepEqual(dialogModel.mountRows({}), [])
  // the fixture order is preserved inside one product/source pair no further: the card is
  // never mutated
  const before = JSON.stringify(gms.card)
  dialogModel.mountRows(gms.card)
  assert.equal(JSON.stringify(gms.card), before)
})

// ------------------------------------------------------------------ logRows
test("test_log_rows", () => {
  const rows = dialogModel.logRows(gms.log, NOW)
  assert.equal(rows.length, gms.log.length)
  assert.deepEqual(rows.map((row) => row.id), gms.log.map((row) => row.id), "same order as the API")
  assert.equal(rows[0].text, "mount:gms:observed: - -> 82ddc55")
  assert.equal(rows[0].note, gms.log[0].note)
  assert.equal(rows[0].at, gms.log[0].at)
  assert.equal(rows[0].kind, gms.log[0].kind)
  assert.equal(rows[0].actor, gms.log[0].actor)
  // 09:00Z against a 12:00Z clock
  assert.equal(rows[0].when, "3h ago")
  // a null note reads as an empty string, never null
  const setRow = rows.find((row) => row.id === 9)
  assert.equal(setRow.note, "")

  // an empty-string value prints the dash, like null and undefined do
  const empty = dialogModel.logRows([{
    id: 1, at: "2026-11-27T11:59:30Z", card: "x", field: "notes", kind: "set",
    actor: "agent", old: "", new: "x", note: null
  }], NOW)[0]
  assert.equal(empty.text, "notes: - -> x")
  assert.equal(empty.when, "just now")
  assert.equal(empty.note, "")

  assert.deepEqual(dialogModel.logRows(null, NOW), [])
  assert.deepEqual(dialogModel.logRows(undefined, NOW), [])
})

// ---------------------------------------------------------------- logFooter
test("test_log_footer", () => {
  assert.equal(dialogModel.logFooter("gms-recorder", 50, 50), "")
  assert.equal(dialogModel.logFooter("gms-recorder", 50, 12), "")
  assert.equal(dialogModel.logFooter("gms-recorder", 50, 120),
    "Showing the latest 50 of 120. Read the rest with: hermes ops log gms-recorder --limit 120")
  assert.equal(dialogModel.logFooter("naked-run", 6, 6), "")
})

// ----------------------------------------------------------------- factRows
test("test_fact_rows_order_and_values", () => {
  const rows = dialogModel.factRows(gms, NOW)
  assert.deepEqual(rows.map((row) => row.label), [
    "State", "Type", "Account", "Region", "Size", "CPU", "RAM", "Storage (provisioned)",
    "Disk used", "Address", "Route", "Login", "Key pointer", "Keep", "Rates", "$/day now",
    "Last observed", "How observed", "Incarnations", "Created", "Updated"
  ])
  assert.deepEqual(rows.map((row) => row.key), [
    "state", "type", "account", "region", "size_slug", "cpu_count", "ram_mb", "storage_gb",
    "disk_used_gb", "address", "route", "login", "key_pointer", "keep", "rates", "dollars",
    "observed", "how", "incarnations", "created", "updated"
  ])
  const value = (key) => rows.find((row) => row.key === key).value
  const title = (key) => rows.find((row) => row.key === key).title

  assert.equal(value("state"), "Running")
  assert.equal(value("type"), "droplet")
  assert.equal(value("account"), "do-prod")
  assert.equal(value("region"), "sgp1")
  assert.equal(value("size_slug"), "-")
  assert.equal(value("cpu_count"), "-")
  assert.equal(value("ram_mb"), "-")
  assert.equal(value("address"), "10.0.0.4")
  assert.equal(value("login"), "-:22")
  assert.equal(value("key_pointer"), "-")
  assert.equal(value("keep"), "keep")
  assert.equal(value("rates"), "$1.20/day running " + MONEY + " $1.20/day stopped (manual)")
  assert.equal(value("dollars"), "$1.20/day")
  assert.equal(value("observed"), gms.card.observed_text)
  assert.equal(title("observed"), gms.card.last_observed_at)
  assert.equal(value("how"), "doctl compute droplet list")
  assert.equal(value("incarnations"), "1 " + MONEY + " d-1 " + MONEY + " started 2026-11-27T09:00:00Z")
  assert.equal(value("created"), dialogModel.relativeTime(gms.card.created_at, NOW))
  assert.equal(value("created"), "1d ago")
  assert.equal(title("created"), gms.card.created_at)
  assert.equal(value("updated"), dialogModel.relativeTime(gms.card.updated_at, NOW))
  assert.equal(title("updated"), gms.card.updated_at)

  // the number-shaped rows carry their unit
  const sized = dialogModel.factRows({ card: {
    name: "sized", state: "running", type: "ec2", account: "a", region: "r",
    cpu_count: 4, ram_mb: 8192, storage_gb: 40, disk_used_gb: 12.5,
    login_user: "ubuntu", ssh_port: 2222, key_pointer: "~/.ssh/id", keep: "throwaway",
    running_rate: 0.5, stopped_rate: 0.1, rate_source: null, dollars_per_day: 0.5
  }, incarnations: [] }, NOW)
  const sizedValue = (key) => sized.find((row) => row.key === key).value
  assert.equal(sizedValue("cpu_count"), "4")
  assert.equal(sizedValue("ram_mb"), "8192 MB")
  assert.equal(sizedValue("storage_gb"), "40 GB")
  assert.equal(sizedValue("disk_used_gb"), "12.5 GB")
  assert.equal(sizedValue("login"), "ubuntu:2222")
  assert.equal(sizedValue("rates"), "$0.50/day running " + MONEY + " $0.10/day stopped")
  assert.equal(sizedValue("incarnations"), "0")
})

test("test_fact_rows_unknowns", () => {
  const value = (detail, key) => detail && dialogModel.factRows(detail, NOW)
    .find((row) => row.key === key).value

  assert.equal(value(naked, "dollars"), "?")
  assert.equal(value(naked, "rates"), "-")
  assert.equal(value(naked, "login"), "-:22")

  assert.ok(value(draft, "observed").includes("never"), value(draft, "observed"))
  assert.equal(value(draft, "incarnations"), "0")
  assert.equal(value(draft, "dollars"), "$0.00/day")

  assert.equal(value(gone, "state"), "Destroyed")
  assert.ok(value(gone, "incarnations").includes("none open"), value(gone, "incarnations"))
})

// ------------------------------------------------------------- dialogTitle
test("test_dialog_title_and_close_key", () => {
  assert.deepEqual(dialogModel.dialogTitle(gms),
    { name: "gms-recorder", state: "running", type: "droplet", purpose: "record calls" })
  // a card without a purpose reads as an empty string, never undefined
  assert.equal(dialogModel.dialogTitle(draft).purpose, "")
  assert.equal(dialogModel.isCloseKey("Escape"), true)
  assert.equal(dialogModel.isCloseKey("Enter"), false)
  assert.equal(dialogModel.isCloseKey("esc"), false)
})

// ------------------------------------------------------------------- EMPTY
test("test_empty_texts", () => {
  const { EMPTY } = dialogModel
  const notes = EMPTY.notes("gms-recorder")
  assert.ok(notes.includes("hermes ops set gms-recorder --notes"), notes)
  assert.ok(notes.includes("No notes yet"), notes)
  assert.equal(EMPTY.mounts, "No product recorded on this card.")
  assert.equal(EMPTY.activity, "No activity yet.")
  assert.equal(EMPTY.actions,
    "Copies the command: paste it in a terminal. The page never runs one.")
})

// ------------------------------------------------------------- INCARNATIONS (parent)
test("test_incarnations_use_the_open_row_and_the_latest_start", () => {
  const card = { name: "x", state: "running" }
  const two = [
    { provider_id: "i-1", started_at: "2026-11-26T08:00:00Z", ended_at: "2026-11-27T08:00:00Z" },
    { provider_id: "i-2", started_at: "2026-11-27T09:00:00Z", ended_at: null }
  ]
  const value = (incarnations) => dialogModel.factRows({ card, incarnations }, Date.parse("2026-11-27T12:00:00Z"))
    .find((row) => row.key === "incarnations").value
  assert.equal(value(two), "2 \u00b7 i-2 \u00b7 started 2026-11-27T09:00:00Z")
  assert.equal(value([two[0]]), "1 \u00b7 none open \u00b7 started 2026-11-26T08:00:00Z")
  assert.equal(value([]), "0")
})

// ------------------------------------------------------------- OPS-17 banner, dialog, version
test("test_banner_text_says_the_agent_runs_the_cards_and_names_the_four_states", () => {
  const text = dialogModel.BANNER_TEXT
  assert.ok(text.startsWith("You don't run the cards."), text)
  for (const needle of ["hermes ops", "using-ops", "Drafted:", "Running and Stopped:",
    "Destroyed:", "estimates from the stored rates"]) {
    assert.ok(text.includes(needle), "the banner lost " + needle)
  }
})

test("test_new_instance_text_is_the_add_template_and_creates_nothing", () => {
  const text = dialogModel.NEW_INSTANCE
  assert.equal(text.title, "New instance")
  assert.equal(text.intro, "The page does not create cards. Ask the agent, or run this in a terminal:")
  assert.equal(text.command,
    "hermes ops add <name> --type ec2|droplet --account <profile> --region <region>" +
    " [--purpose \"<text>\"]")
  assert.ok(text.hint.includes("using-ops") && text.hint.includes("hermes ops observe"), text.hint)
})

test("test_version_label_is_v_plus_the_version", () => {
  assert.equal(dialogModel.versionLabel("0.1.0"), "v0.1.0")
  assert.equal(dialogModel.versionLabel("0.0.0"), "v0.0.0")
})

test("test_plain_text_strings_carry_no_markdown_backticks", () => {
  // The banner, the New instance dialog and the empty state are rendered as plain text, so a
  // backtick would show literally (owner's screenshot, 2026-11-27).
  for (const text of [dialogModel.BANNER_TEXT, dialogModel.NEW_INSTANCE.intro,
    dialogModel.NEW_INSTANCE.command, dialogModel.NEW_INSTANCE.hint]) {
    assert.ok(!text.includes("`"), text)
  }
})

// ================================================= OPS-28 (R38, R39): the stored-data lines
/* The dialog model gained five pure functions: the banner's sync line and attention parts, the
 * untracked rows, the six action buttons and the Refresh tooltip. The cards payload is the one
 * the real API produced; the core section is cut the same way core.test.mjs cuts it, because
 * the sync line must use the SAME age buckets as core.formatAge without referencing it. */

const cardsPayload = readFixture("cards.json")

const CORE_BEGIN = "// ===== core (pure, exported for tests) ====="
const CORE_END = "// ===== end core ====="
const coreTmp = path.join(os.tmpdir(), `ops-core-for-dialog-${process.pid}-${Date.now()}.mjs`)
{
  const lines = fs.readFileSync(PLUGIN, "utf8").split("\n")
  const start = lines.indexOf(CORE_BEGIN)
  const stop = lines.indexOf(CORE_END)
  assert.ok(start !== -1 && stop > start, "desktop/plugin.js has one core section")
  fs.writeFileSync(coreTmp, lines.slice(start + 1, stop).join("\n") + "\n", "utf8")
}
after(() => fs.rmSync(coreTmp, { force: true }))
const { core } = await import(pathToFileURL(coreTmp).href)

// ---------------------------------------------------------------- syncLine
test("test_sync_line", () => {
  const { syncLine } = dialogModel
  const never = { text: "never synced: hermes ops sync", tone: "amber" }
  assert.deepEqual(syncLine(null), never)
  assert.deepEqual(syncLine(undefined), never)
  assert.deepEqual(syncLine({}), never)
  assert.deepEqual(syncLine({ sync: null }), never)
  // the fixture store synced 3600 s before the frozen clock, and it is fresh
  assert.equal(cardsPayload.summary.sync.age_s, 3600)
  assert.equal(cardsPayload.summary.sync.stale, false)
  assert.deepEqual(syncLine(cardsPayload.summary), { text: "last sync 1h ago", tone: "muted" })
  assert.deepEqual(syncLine({ sync: { age_s: 0, stale: false } }),
    { text: "last sync just now", tone: "muted" })
  assert.deepEqual(syncLine({ sync: { age_s: 59, stale: false } }),
    { text: "last sync just now", tone: "muted" })
  assert.deepEqual(syncLine({ sync: { age_s: 3 * 3600, stale: false } }),
    { text: "last sync 3h ago", tone: "muted" })
  assert.deepEqual(syncLine({ sync: { age_s: 2 * 86400, stale: false } }),
    { text: "last sync 2d ago", tone: "muted" })
  // stale changes the tone, never the text
  assert.deepEqual(syncLine({ sync: { age_s: 90000, stale: true } }),
    { text: "last sync 1d ago", tone: "amber" })
  assert.deepEqual(Object.keys(syncLine(cardsPayload.summary)).sort(), ["text", "tone"])
})

test("test_sync_line_uses_core_format_age_buckets", () => {
  // One test pins the copied bucket logic to core.formatAge: the dialog section may not
  // reference `core.`, so the eight-bucket ladder is duplicated and held in step here.
  for (const seconds of [0, 59, 60, 3599, 3600, 86399, 86400, 172800]) {
    const text = dialogModel.syncLine({ sync: { age_s: seconds, stale: false } }).text
    const bucket = text.replace(/^last sync /, "").replace(/ ago$/, "")
    assert.equal(bucket, core.formatAge(seconds),
      "the sync line's bucket at " + seconds + " s is core.formatAge's (" + bucket + " vs " +
      core.formatAge(seconds) + ")")
  }
})

// ------------------------------------------------------------ attentionParts
test("test_attention_parts", () => {
  const { attentionParts } = dialogModel
  assert.equal(cardsPayload.summary.untracked, 2)
  assert.equal(cardsPayload.summary.drifted, 1)
  assert.deepEqual(attentionParts(cardsPayload.summary), ["2 untracked", "1 drifted"])
  assert.deepEqual(attentionParts({ untracked: 3, drifted: 0 }), ["3 untracked"])
  assert.deepEqual(attentionParts({ untracked: 0, drifted: 4 }), ["4 drifted"])
  assert.deepEqual(attentionParts({ untracked: 0, drifted: 0 }), [])
  assert.deepEqual(attentionParts({}), [])
  assert.deepEqual(attentionParts(null), [])
  assert.deepEqual(attentionParts(undefined), [])
  assert.deepEqual(attentionParts({ untracked: null, drifted: null }), [])
})

// ------------------------------------------------------------- untrackedRows
test("test_untracked_rows", () => {
  const list = cardsPayload.untracked
  assert.equal(list.length, 2)
  assert.equal(list[0].dollars_per_day, null)
  const all = dialogModel.untrackedRows(list)
  assert.equal(all.rows.length, 2)
  assert.equal(all.more, 0)
  assert.deepEqual(all.rows.map((row) => row.key), ["d-900", "i-900"])
  assert.equal(all.rows[0].label,
    "d-900  droplet prod/ap-southeast-1  s-1vcpu-1gb  stopped  -")
  assert.equal(all.rows[1].label,
    "i-900  ec2 prod/ap-southeast-1  t3.micro  running  $0.01/day")
  assert.equal(all.rows[0].command, "hermes ops adopt d-900 <name>")
  assert.equal(all.rows[1].command, "hermes ops adopt i-900 <name>")
  // the literal <name> is kept on purpose: the owner chooses the card name, and the tooltip
  // says so
  assert.ok(all.rows[0].command.includes("<name>"))
  for (const row of all.rows) {
    assert.ok(row.title.includes("<name>") && row.title.includes("you choose"), row.title)
    for (const key of ["key", "label", "command", "title"]) {
      assert.equal(typeof row[key], "string", row.key + "." + key)
    }
  }

  const one = dialogModel.untrackedRows(list, 1)
  assert.equal(one.rows.length, 1)
  assert.equal(one.more, 1)
  assert.deepEqual(one.rows.map((row) => row.key), ["d-900"])

  const none = dialogModel.untrackedRows(list, 0)
  assert.deepEqual(none.rows, [])
  assert.equal(none.more, 2)

  // the default limit is 20
  const many = []
  for (let index = 0; index < 25; index += 1) {
    many.push({ provider_id: "p-" + index, provider: "ec2", account: "a", region: "r",
      size: "t3.micro", state: "running", dollars_per_day: 1 })
  }
  const capped = dialogModel.untrackedRows(many)
  assert.equal(capped.rows.length, 20)
  assert.equal(capped.more, 5)
  assert.equal(capped.rows[19].key, "p-19")

  assert.deepEqual(dialogModel.untrackedRows([]), { rows: [], more: 0 })
  assert.deepEqual(dialogModel.untrackedRows(undefined), { rows: [], more: 0 })
  assert.deepEqual(dialogModel.untrackedRows(null), { rows: [], more: 0 })
  // the list is never mutated
  const before = JSON.stringify(list)
  dialogModel.untrackedRows(list, 1)
  assert.equal(JSON.stringify(list), before)
})

// ------------------------------------------------------------ actionButtons
test("test_action_buttons", () => {
  const ids = ["sync", "check", "ssh", "tunnel", "start", "stop"]
  const rowOf = (rows, id) => rows.find((row) => row.id === id)

  const running = dialogModel.actionButtons(gms)
  assert.deepEqual(running.map((row) => row.id), ids)
  assert.deepEqual(running.map((row) => row.label), ["Sync", "Check", "SSH", "Tunnel", "Start", "Stop"])
  assert.deepEqual(running.map((row) => row.icon),
    ["sync", "pulse", "terminal", "plug", "play", "debug-stop"])
  for (const row of running) {
    assert.deepEqual(Object.keys(row).sort(), ["command", "icon", "id", "label", "reason"])
  }
  // the running card: start is the verb the state forbids, stop works (stop reads stop_plan)
  assert.equal(rowOf(running, "sync").command, "hermes ops sync --account do-prod --region sgp1")
  assert.equal(rowOf(running, "check").command, "hermes ops check gms-recorder")
  assert.equal(rowOf(running, "ssh").command, "hermes ops ssh gms-recorder")
  assert.equal(rowOf(running, "tunnel").command,
    "hermes ops tunnel gms-recorder -L 8080:localhost:80 --print")
  assert.equal(rowOf(running, "stop").command, "hermes ops stop gms-recorder")
  assert.equal(rowOf(running, "start").command, null)
  assert.equal(rowOf(running, "start").reason, "gms-recorder is running; start needs stopped")
  assert.equal(rowOf(running, "stop").reason, null)

  // the stopped card: start is the one that works, start reads start_plan
  const stopped = dialogModel.actionButtons(old)
  assert.equal(rowOf(stopped, "start").command, "hermes ops start old-ec2")
  assert.equal(rowOf(stopped, "start").reason, null)
  for (const id of ["check", "ssh", "tunnel", "stop"]) {
    assert.equal(rowOf(stopped, id).command, null, id)
    assert.equal(rowOf(stopped, id).reason, "old-ec2 is stopped; " + id + " needs running", id)
  }
  assert.equal(rowOf(stopped, "stop").command, null)

  // drafted and destroyed: only sync is a command
  for (const detail of [draft, gone]) {
    const rows = dialogModel.actionButtons(detail)
    const name = detail.card.name
    assert.deepEqual(rows.filter((row) => row.command).map((row) => row.id), ["sync"], name)
    for (const id of ["check", "ssh", "tunnel", "start", "stop"]) {
      assert.equal(rowOf(rows, id).command, null, name + "." + id)
      assert.ok(String(rowOf(rows, id).reason).startsWith(name + " is " + detail.card.state),
        name + "." + id + " reason: " + rowOf(rows, id).reason)
    }
  }

  // an older detail without `commands`: all six disabled, one reason
  for (const detail of [{ card: { name: "x" } }, { card: { name: "x" }, commands: null }, null]) {
    const older = dialogModel.actionButtons(detail)
    assert.deepEqual(older.map((row) => row.id), ids)
    for (const row of older) {
      assert.equal(row.command, null, row.id)
      assert.equal(row.reason, "not available from this API", row.id)
    }
  }
})

// ------------------------------------------------------------- refreshTitle
test("test_refresh_title", () => {
  const base = "Re-reads the cards (it does not sync the cloud)."
  assert.equal(dialogModel.refreshTitle(null), base)
  assert.equal(dialogModel.refreshTitle(undefined), base)
  assert.equal(dialogModel.refreshTitle(cardsPayload.summary), base + " last sync 1h ago")
  // an older payload carries no sync key: the title adds nothing
  assert.equal(dialogModel.refreshTitle({ untracked: 0, drifted: 0 }), base)
  // a fresh store says so in the tooltip
  assert.equal(dialogModel.refreshTitle({ sync: null }), base + " never synced: hermes ops sync")
  // the old promise is gone
  assert.ok(!dialogModel.refreshTitle(cardsPayload.summary).includes("v0.2.0"))
})
