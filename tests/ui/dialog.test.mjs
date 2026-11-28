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
  assert.equal(EMPTY.actions, "Planned for v0.2.0. These do nothing yet.")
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
