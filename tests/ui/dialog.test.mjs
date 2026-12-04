/**
 * Dialog model (pure) tests for the `ops` card dialog — OPS-41.
 *
 * Same method as tests/ui/core.test.mjs: plain node cannot import desktop/plugin.js
 * (it imports `react` and `@hermes/plugin-sdk`, and this repo has no node_modules), so
 * the test CUTS the delimited `dialog model` section out of the real file, writes it to
 * a temp .mjs and imports that. The section is self-contained (its own constants and
 * the `export const dialogModel` statement), which is what makes this work and is itself
 * asserted by tests/test_desktop_assets.py.
 *
 * `detail-*.json` are the bodies the real API returned for `GET /card/{id}` over fake
 * james v1.2.0 shapes (tests/test_ui_fixtures.py): `show.card` keys capitalised, `Watch`
 * null, `change_log[].at` empty, an empty `observed.address` on the stopped card.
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

const GMS = readFixture("detail-gms-recorder.json")
const STORAGE = readFixture("detail-gms-storage1-fit.json")

const DASH = "\u2014"

// ------------------------------------------------------------- empty marks
test("test_shown_text_and_present", () => {
  const { shown, text, present } = dialogModel
  assert.equal(dialogModel.DASH, DASH)
  assert.equal(shown(""), DASH)
  assert.equal(shown(null), DASH)
  assert.equal(shown(undefined), DASH)
  assert.equal(shown("x"), "x")
  assert.equal(shown(0), "0")
  assert.equal(shown(false), "false")

  // `text` prints a value as sent: an absent field is nothing, never a dash
  assert.equal(text(""), "")
  assert.equal(text(null), "")
  assert.equal(text(undefined), "")
  assert.equal(text(22), "22")

  // 0 and false are values; "" and null are not
  assert.equal(present(0), true)
  assert.equal(present(false), true)
  assert.equal(present(""), false)
  assert.equal(present(null), false)
  assert.equal(present(undefined), false)
})

// ------------------------------------------------------------ declaredRows
test("test_declared_rows_omit_empty_fields_in_schema_order", () => {
  const gms = dialogModel.declaredRows(GMS.card)
  assert.deepEqual(gms.map((row) => row.key),
    ["purpose", "keep", "port", "hourly_rate", "rate_source", "desired_builds"])
  const value = (rows, key) => rows.find((row) => row.key === key).value
  assert.equal(value(gms, "purpose"), "record calls")
  assert.equal(value(gms, "keep"), "false", "a false Keep is a value, not an empty field")
  assert.equal(value(gms, "port"), "0", "james' 0 is printed as 0")
  assert.equal(value(gms, "hourly_rate"), "0.05")
  assert.equal(value(gms, "rate_source"), "manual")
  for (const row of gms) {
    assert.deepEqual(Object.keys(row).sort(), ["key", "label", "value"])
    assert.equal(typeof row.label, "string")
    assert.ok(row.label.length > 0)
  }

  const storage = dialogModel.declaredRows(STORAGE.card)
  assert.deepEqual(storage.map((row) => row.key),
    ["purpose", "keep", "key_pointer", "login_user", "port", "rate_source"])
  assert.equal(value(storage, "keep"), "true")
  assert.equal(value(storage, "login_user"), "ubuntu")
  assert.equal(value(storage, "port"), "22")
  // KeyPointer stays a path string: the page never opens a key
  assert.equal(value(storage, "key_pointer"), "~/.ssh/kevin-tailscale-tokyo.pem")
  // Notes is not a Declared row any more: the dialog prints it once, under the title
  assert.equal(storage.some((row) => row.key === "notes"), false)
  assert.equal(dialogModel.DECLARED_FIELDS.some((entry) => entry[0] === "notes"), false)

  assert.deepEqual(dialogModel.declaredRows({}), [])
  assert.deepEqual(dialogModel.declaredRows(null), [])
  assert.deepEqual(dialogModel.declaredRows({ declared: {} }), [])
})

// --------------------------------------------------------------- notesText
test("test_notes_text_is_the_one_notes_value_or_nothing", () => {
  // the storage card carries a description: it comes back verbatim, as a string
  assert.equal(dialogModel.notesText(STORAGE.card),
    "v0.1.2-dev fit run; rollback compose.aster.yaml.pre-gms24")
  assert.equal(STORAGE.card.declared.notes, dialogModel.notesText(STORAGE.card))
  // the recorder's Notes is james' empty string: nothing to print, so nothing is returned
  assert.equal(GMS.card.declared.notes, "")
  assert.equal(dialogModel.notesText(GMS.card), "")
  // an absent card, an absent Declared and an absent Notes are all "no notes", never "undefined"
  assert.equal(dialogModel.notesText(null), "")
  assert.equal(dialogModel.notesText(undefined), "")
  assert.equal(dialogModel.notesText({}), "")
  assert.equal(dialogModel.notesText({ declared: null }), "")
  assert.equal(dialogModel.notesText({ declared: { notes: null } }), "")
  assert.equal(dialogModel.notesText({ declared: { notes: "" } }), "")
  // 0 is a value, so it prints as "0"
  assert.equal(dialogModel.notesText({ declared: { notes: 0 } }), "0")
})

// ------------------------------------------------------------ observedRows
test("test_observed_rows_always_render_and_dash_the_empty", () => {
  const rows = dialogModel.observedRows(GMS.card)
  assert.deepEqual(rows.map((row) => row.key),
    ["state", "address", "size", "specs", "running_build", "provider_id", "workloads"])
  const value = (key) => rows.find((row) => row.key === key).value
  assert.equal(value("state"), "running")
  assert.equal(value("address"), "10.0.0.4")
  assert.equal(value("size"), "s-1vcpu-1gb")
  assert.equal(value("specs"), "1 vCPU \u00b7 1 GiB", "OPS-52: the specs row is the GiB conversion")
  assert.equal(value("running_build"), "82ddc55")
  assert.equal(value("provider_id"), "398124477")

  const stopped = dialogModel.observedRows(STORAGE.card)
  const stoppedValue = (key) => stopped.find((row) => row.key === key).value
  // the stopped card has no address and no running build: an em dash, never a guess
  assert.equal(stoppedValue("address"), DASH)
  assert.equal(stoppedValue("running_build"), DASH)
  assert.equal(stoppedValue("state"), "stopped")
  assert.equal(stoppedValue("size"), "t4g.large")
  // all six rows render even when james sent nothing
  const empty = dialogModel.observedRows({})
  assert.equal(empty.length, 6)
  assert.ok(empty.every((row) => row.value === DASH))
})

// ------------------------------------------------------------- changeRows
test("test_change_rows_keep_how_verbatim_and_dash_the_empty_at", () => {
  const rows = dialogModel.changeRows(GMS.card)
  assert.equal(rows.length, 1)
  assert.deepEqual(rows[0], {
    field: "state", verb: "observe", how: "doctl compute droplet list", at: DASH
  })
  // the live `At` is "" and reads as the dash; no age is derived from it
  assert.equal(GMS.card.change_log[0].at, "")
  const storage = dialogModel.changeRows(STORAGE.card)
  assert.equal(storage[0].how, "james import-ops")
  assert.equal(storage[0].at, DASH)

  assert.deepEqual(dialogModel.changeRows({}), [])
  assert.deepEqual(dialogModel.changeRows(null), [])
  assert.deepEqual(dialogModel.changeRows({ change_log: null }), [])
  // every field is a string, never undefined
  for (const row of rows.concat(storage)) {
    for (const key of ["field", "verb", "how", "at"]) {
      assert.equal(typeof row[key], "string", key)
    }
  }
})

// ------------------------------------------------------------ findingRows
test("test_finding_rows_are_verbatim", () => {
  const rows = dialogModel.findingRows(STORAGE.findings)
  assert.equal(rows.length, 1)
  for (const key of ["code", "severity", "field", "message", "fix"]) {
    assert.equal(rows[0][key], STORAGE.findings[0][key], key)
  }
  assert.equal(rows[0].card, "", "the finding carries no card path here")
  assert.deepEqual(Object.keys(rows[0]), ["code", "severity", "card", "field", "message", "fix"])
  assert.equal(rows[0].code, "watch_not_configured")
  assert.equal(rows[0].severity, "warning")

  assert.deepEqual(dialogModel.findingRows(null), [])
  assert.deepEqual(dialogModel.findingRows(undefined), [])
  assert.deepEqual(dialogModel.findingRows([]), [])
  // an absent field is an empty string, never the word "undefined"
  const bare = dialogModel.findingRows([{ code: "x" }])[0]
  assert.equal(bare.code, "x")
  for (const key of ["severity", "card", "field", "message", "fix"]) assert.equal(bare[key], "", key)
})

// ------------------------------------------------------------- detailTitle
test("test_detail_title_and_close_key", () => {
  assert.deepEqual(dialogModel.detailTitle(GMS),
    { name: "gms-recorder", adapter: "digitalocean", state: "running", cost: "1.20" })
  assert.deepEqual(dialogModel.detailTitle(STORAGE),
    { name: "gms-storage1-fit", adapter: "aws", state: "stopped", cost: "?" })
  assert.equal(dialogModel.detailTitle(null).name, DASH)
  assert.equal(dialogModel.detailTitle(null).state, "")
  assert.equal(dialogModel.isCloseKey("Escape"), true)
  assert.equal(dialogModel.isCloseKey("Enter"), false)
  assert.equal(dialogModel.isCloseKey("esc"), false)
})

// ------------------------------------------------------------------- watch
test("test_watch_is_not_declared_never_inferred", () => {
  assert.equal(dialogModel.NOT_DECLARED, "not declared")
  assert.equal(dialogModel.watchText(GMS.card), "not declared")
  assert.equal(dialogModel.watchText(STORAGE.card), "not declared")
  assert.equal(dialogModel.watchText({ watch: null }), "not declared")
  assert.equal(dialogModel.watchText({ watch: "" }), "not declared")
  assert.equal(dialogModel.watchText({}), "not declared")
  assert.equal(dialogModel.watchText({ watch: "process: gms" }), "process: gms")
  assert.equal(dialogModel.watchText({ watch: { process: "gms" } }), "{\"process\":\"gms\"}")
})

// ------------------------------------------------------------ refresh title
test("test_refresh_title_promises_a_reread_only", () => {
  const title = dialogModel.REFRESH_TITLE
  assert.ok(title.includes("/status") && title.includes("/cards"), title)
  assert.ok(title.includes("does not sync"), title)
  // R44/A119: the retired agent CLI, its skill hint and the agent surface are absent.
  // The needles are assembled at run time so a repo-wide grep for them stays empty.
  for (const needle of ["hermes " + "ops", "using" + "-ops", "agent"]) {
    assert.ok(!title.toLowerCase().includes(needle), needle)
  }
})

// ------------------------------------------------- removed renderers are gone
test("test_the_computed_renderers_are_not_in_the_model", () => {
  // Every model function that computed a fact james no longer emits is deleted, not stubbed.
  // `relativeTime` is back for a different job (OPS-51, R45.7): it phrases `change_log[].at`,
  // which james DOES send, from an injected clock — it derives no staleness and no age of an
  // observation, and nothing on the page reads the wall clock except this call site.
  for (const gone of ["factRows", "mountRows", "logRows", "logFooter", "incarnationText",
    "syncLine", "attentionParts", "untrackedRows", "actionButtons", "refreshTitle",
    "money", "ratesText", "loginText", "measured", "ageText",
    "BANNER_TEXT", "NEW_INSTANCE", "ADOPT_TOOLTIP", "EMPTY"]) {
    assert.equal(dialogModel[gone], undefined, gone + " must not exist on the model")
  }
  // what is left is the named-field reader set
  assert.deepEqual(Object.keys(dialogModel).sort(), [
    "COMMENTS_NOTE", "DASH", "DECLARED_FIELDS", "HISTORY_HELP", "NOT_DECLARED", "NO_DATE",
    "NO_DATE_TITLE", "OBSERVED_FIELDS", "REFRESH_TITLE", "SPECS_PATTERN", "VERB_LEADS",
    "VERB_STANDALONE",
    "activityRows", "changeRows", "declaredRows", "detailTitle", "findingRows", "isCloseKey",
    "notesText", "observedRows", "present", "relativeTime", "shown", "sourceLine", "specsShort",
    "text", "verbParts", "watchText", "workloadList"
  ])
})

test("test_activity_rows_phrase_the_verb_and_the_field", () => {
  assert.deepEqual(dialogModel.verbParts("observe", "state"), { lead: "observed", field: "state" })
  assert.deepEqual(dialogModel.verbParts("import-ops", "specs"), { lead: "imported", field: "specs" })
  assert.deepEqual(dialogModel.verbParts("set", "notes"), { lead: "set", field: "notes" })
  assert.deepEqual(dialogModel.verbParts("new", "name"), { lead: "created the card", field: "" })
  assert.deepEqual(dialogModel.verbParts("start", "state"), { lead: "planned start", field: "" })
  // an unknown verb keeps james' own word: the pane never invents a friendlier verb
  assert.deepEqual(dialogModel.verbParts("rotate-build", "running_build"),
    { lead: "rotate-build", field: "running_build" })
  assert.deepEqual(dialogModel.verbParts("", "state"), { lead: dialogModel.DASH, field: "" })
})

test("test_relative_time_reads_the_stamp_it_is_given", () => {
  const now = "2026-12-04T12:00:00Z"
  assert.deepEqual(dialogModel.relativeTime("", now),
    { text: "no date", title: dialogModel.NO_DATE_TITLE })
  assert.equal(dialogModel.relativeTime("2026-12-04T11:59:30Z", now).text, "under a min ago")
  assert.equal(dialogModel.relativeTime("2026-12-04T11:55:00Z", now).text, "5 min ago")
  assert.equal(dialogModel.relativeTime("2026-12-04T09:00:00Z", now).text, "3 h ago")
  assert.equal(dialogModel.relativeTime("2026-12-03T12:00:00Z", now).text, "1 day ago")
  assert.equal(dialogModel.relativeTime("2026-11-01T12:00:00Z", now).text, "2026-11-01")
  // the raw stamp is always the tooltip, so a relative phrase never hides the fact
  assert.equal(dialogModel.relativeTime("2026-12-04T09:00:00Z", now).title, "2026-12-04T09:00:00Z")
  // a stamp that does not parse, or one in the future, prints as sent — never guessed
  assert.deepEqual(dialogModel.relativeTime("not a date", now),
    { text: "not a date", title: "not a date" })
  assert.deepEqual(dialogModel.relativeTime("2027-01-01T00:00:00Z", now),
    { text: "2027-01-01T00:00:00Z", title: "2027-01-01T00:00:00Z" })
})

test("test_activity_rows_carry_the_source_only_for_the_expand", () => {
  const card = {
    change_log: [
      { field: "state", verb: "observe", how: "aws ec2 describe-instances --instance-ids i-080a", at: "" },
      { field: "size", verb: "import-ops", how: "sqlite3 ops-frozen.db", at: "2026-12-04T11:00:00Z" }
    ]
  }
  const rows = dialogModel.activityRows(card, "2026-12-04T12:00:00Z")
  assert.equal(rows.length, 2)
  assert.equal(rows[0].lead, "observed")
  assert.equal(rows[0].fieldText, "state")
  assert.equal(rows[0].when.text, "no date")
  assert.equal(rows[1].lead, "imported")
  assert.equal(rows[1].when.text, "1 h ago")
  // `how` is never part of the collapsed line; it is only what the expand prints
  assert.equal(dialogModel.sourceLine(rows[0]),
    "source: aws ec2 describe-instances --instance-ids i-080a")
  assert.deepEqual(dialogModel.activityRows({}, "2026-12-04T12:00:00Z"), [])
  assert.deepEqual(dialogModel.activityRows(null, "2026-12-04T12:00:00Z"), [])
})

test("test_specs_shorten_by_unit_conversion_only", () => {
  // OPS-52 / R45.9: one pattern, one conversion, no rounding into a different machine size.
  assert.equal(dialogModel.specsShort("2 vCPU / 7802 MiB"), "2 vCPU \u00b7 7.6 GiB")
  assert.equal(dialogModel.specsShort("4 vCPU / 16384 MiB"), "4 vCPU \u00b7 16 GiB")
  assert.equal(dialogModel.specsShort("1 vCPU / 1024 MiB"), "1 vCPU \u00b7 1 GiB")
  // anything the pattern does not match is returned exactly as sent
  assert.equal(dialogModel.specsShort("2 vCPU / 7.6 GB"), "2 vCPU / 7.6 GB")
  assert.equal(dialogModel.specsShort("shared vCPU, 2 threads"), "shared vCPU, 2 threads")
  assert.equal(dialogModel.specsShort(""), "")
  assert.equal(dialogModel.specsShort(null), "")
  // 7802 MiB is 7.6 GiB: the page must never print the rounded 8 that a provider would
  assert.ok(!dialogModel.specsShort("2 vCPU / 7802 MiB").includes(" 8 "))

  // and the Observed row is the one place it applies
  const rows = dialogModel.observedRows({ observed: { specs: "2 vCPU / 7802 MiB", size: "t4g.large" } })
  const specs = rows.find((row) => row.key === "specs")
  const size = rows.find((row) => row.key === "size")
  assert.equal(specs.value, "2 vCPU \u00b7 7.6 GiB")
  assert.equal(size.value, "t4g.large", "size stays verbatim")
  const empty = dialogModel.observedRows({ observed: { specs: "" } }).find((row) => row.key === "specs")
  assert.equal(empty.value, dialogModel.DASH)
})

test("test_workload_rows_come_from_the_members_james_sends", () => {
  // declared.desired_builds: a name-keyed map, printed as one line, versions verbatim
  const declared = dialogModel.declaredRows({
    declared: { purpose: "p", desired_builds: { gms: "v0.2.0", grafana: "11.2.0" } }
  })
  const builds = declared.find((row) => row.key === "desired_builds")
  assert.ok(builds, "declared.desired_builds renders a Workloads row")
  assert.equal(builds.label, "Workloads")
  assert.equal(builds.value, "gms v0.2.0 \u00b7 grafana 11.2.0")

  // observed.workloads: a list, kept in file order, never sorted and never converted
  const observed = dialogModel.observedRows({
    observed: { state: "running", workloads: [
      { name: "gms", version: "v0.1.2-dev-aff9ff8" },
      { name: "gmd", version: "v0.3.1" }
    ] }
  })
  const workloads = observed.find((row) => row.key === "workloads")
  assert.ok(workloads, "observed.workloads renders a Workloads row")
  assert.equal(workloads.value, "gms v0.1.2-dev-aff9ff8 \u00b7 gmd v0.3.1")

  // absence is no row at all — james omits the members, so the page invents no dash
  assert.equal(dialogModel.declaredRows({ declared: {} })
    .some((row) => row.key === "desired_builds"), false)
  assert.equal(dialogModel.observedRows({ observed: {} })
    .some((row) => row.key === "workloads"), false)
  assert.equal(dialogModel.workloadList(undefined), "")
  assert.equal(dialogModel.workloadList({}), "")
})
