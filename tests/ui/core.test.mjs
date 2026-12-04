/**
 * Core (pure) tests for the `ops` desktop page — OPS-41.
 *
 * Plain node cannot import desktop/plugin.js: it imports `react` and
 * `@hermes/plugin-sdk`, and this repo has no node_modules. So the test CUTS the
 * delimited core section out of the real file, writes it to a temp .mjs and imports
 * that: the section is self-contained (its own ROUTE/PLUGIN_ID/VERSION, and the
 * `export const core` statement inside it), which is what makes this work and is
 * itself asserted by tests/test_desktop_assets.py.
 *
 * The payloads are NOT hand-shaped. `status.json`, `cards.json` and `info.json` are the
 * bodies the real API returned (tests/test_ui_fixtures.py drives dashboard/plugin_api.py
 * over fake james v1.2.0 shapes), and `empty.json` is the pair an empty store answered
 * live (`HOME=<tmp> james init --yes`, then `james status --json` / `james list --json`).
 * A core change therefore cannot drift from the payload the page will receive.
 *
 * Run: node --test tests/ui/core.test.mjs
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

const BEGIN = "// ===== core (pure, exported for tests) ====="
const END = "// ===== end core ====="

/** Everything between the two marker lines, exclusive, as a standalone ESM module. */
function coreSource(text) {
  const lines = text.split("\n")
  const start = lines.indexOf(BEGIN)
  assert.notEqual(start, -1, `desktop/plugin.js has no "${BEGIN}" line`)
  const stop = lines.indexOf(END)
  assert.notEqual(stop, -1, `desktop/plugin.js has no "${END}" line`)
  assert.ok(stop > start, "the core section ends before it starts")
  return lines.slice(start + 1, stop).join("\n") + "\n"
}

const tmpfile = path.join(os.tmpdir(), `ops-core-${process.pid}-${Date.now()}.mjs`)
fs.writeFileSync(tmpfile, coreSource(fs.readFileSync(PLUGIN, "utf8")), "utf8")
after(() => fs.rmSync(tmpfile, { force: true }))

const { core } = await import(pathToFileURL(tmpfile).href)

// ------------------------------------------------------------------- fixtures
const readFixture = (name) => JSON.parse(fs.readFileSync(path.join(FIXTURES, name), "utf8"))

const STATUS = readFixture("status.json")
const CARDS = readFixture("cards.json")
const INFO = readFixture("info.json")
const EMPTY = readFixture("empty.json")

const cards = CARDS.cards
const names = (list) => list.map((card) => card.id)
const byId = Object.fromEntries(cards.map((card) => [card.id, card]))

// --------------------------------------------------------------- vocabulary
test("test_state_colour_and_label_are_presentation_only", () => {
  // james owns the state vocabulary: this map is an accent lookup with a neutral fallback.
  assert.deepEqual(core.STATE_COLOR, {
    running: "#3fb950", stopped: "#d29922", drafted: "#8b949e", destroyed: "#b85c5c"
  })
  assert.equal(core.stateColor("running"), "#3fb950")
  assert.equal(core.stateColor("bogus"), "#8b949e")
  assert.equal(core.stateColor(null), "#8b949e")
  assert.equal(core.stateLabel("running"), "Running")
  assert.equal(core.stateLabel("destroyed"), "Destroyed")
  // a state james did not send is omitted, never replaced with an invented word
  assert.equal(core.stateLabel(null), "")
  assert.equal(core.stateLabel(undefined), "")
  assert.equal(core.stateLabel(""), "")
  // no client-side state list survives: the chips come from status.counts[]
  assert.equal(core.STATES, undefined)
  assert.equal(core.ATTENTION, undefined)
})

// ----------------------------------------------------------------- countRows
test("test_count_rows_are_james_counts_in_james_order", () => {
  assert.deepEqual(core.countRows(STATUS), [{ state: "running", count: 1 }, { state: "stopped", count: 1 }])
  // exactly the payload's rows, in the payload's order (no sorting, no zero-filling)
  assert.deepEqual(core.countRows(STATUS), STATUS.counts.map((row) => ({ state: row.state, count: row.count })))
  // a malformed row is dropped rather than rendered against an invented state
  assert.deepEqual(core.countRows({ counts: [{ state: "running", count: 2 }, { count: 3 }, null] }),
    [{ state: "running", count: 2 }])
  assert.deepEqual(core.countRows({ counts: null }), [])
  assert.deepEqual(core.countRows(null), [])
  assert.deepEqual(core.countRows(undefined), [])
  // the empty store answers counts: null; the page then draws no state chip at all
  assert.deepEqual(core.countRows(EMPTY.status), [])
})

// ------------------------------------------------------------------ totalOf
test("test_total_is_status_total_never_len_cards", () => {
  assert.equal(core.totalOf(STATUS), 2)
  assert.equal(STATUS.total, 2)
  // a payload whose total disagrees with the card list reports james' number
  assert.equal(core.totalOf({ total: 9, counts: [] }), 9)
  assert.equal(core.totalOf({ total: 0 }), 0)
  assert.equal(core.totalOf({}), null)
  assert.equal(core.totalOf({ total: null }), null)
  assert.equal(core.totalOf(null), null)
  assert.equal(core.totalOf(EMPTY.status), 0)
})

// ------------------------------------------------------------ adapterOptions
test("test_adapter_options_come_from_the_payload", () => {
  assert.deepEqual(core.adapterOptions(cards), ["digitalocean", "aws"])
  assert.deepEqual(core.adapterOptions(cards), cards.map((card) => card.adapter))
  // distinct, payload order, unknown adapters included by themselves
  assert.deepEqual(core.adapterOptions([
    { id: "a", adapter: "aws" }, { id: "b", adapter: "aws" }, { id: "c", adapter: "gce" }
  ]), ["aws", "gce"])
  assert.deepEqual(core.adapterOptions([{ id: "a" }, null, { id: "b", adapter: "" }]), [])
  assert.deepEqual(core.adapterOptions([]), [])
  assert.deepEqual(core.adapterOptions(undefined), [])
})

// -------------------------------------------------------------- filterCards
test("test_filter_by_tab_and_adapter", () => {
  assert.deepEqual(names(core.filterCards(cards, { tab: "all" })), ["gms-recorder", "gms-storage1-fit"])
  assert.deepEqual(names(core.filterCards(cards, { tab: "" })), names(cards))
  assert.deepEqual(names(core.filterCards(cards, { tab: "running" })), ["gms-recorder"])
  assert.deepEqual(names(core.filterCards(cards, { tab: "stopped" })), ["gms-storage1-fit"])
  assert.deepEqual(names(core.filterCards(cards, { adapter: "aws" })), ["gms-storage1-fit"])
  assert.deepEqual(names(core.filterCards(cards, { adapter: "digitalocean" })), ["gms-recorder"])
  assert.deepEqual(names(core.filterCards(cards, { tab: "running", adapter: "aws" })), [])
  assert.deepEqual(names(core.filterCards(cards, { tab: "running", adapter: "digitalocean" })), ["gms-recorder"])

  assert.equal(core.filterCards(cards, undefined).length, 2)
  assert.equal(core.filterCards(cards, {}).length, 2)

  const before = JSON.stringify(cards)
  const filtered = core.filterCards(cards, { tab: "running" })
  assert.notEqual(filtered, cards, "filterCards returns a new array")
  assert.equal(JSON.stringify(cards), before, "filterCards never mutates its input")
  assert.equal(byId["gms-recorder"].cost_per_day, "1.20", "the fixture's priced card")
})

// --------------------------------------------------------- activeFilterCount
test("test_active_filter_count", () => {
  assert.equal(core.activeFilterCount({ tab: "running" }), 0)
  assert.equal(core.activeFilterCount(undefined), 0)
  assert.equal(core.activeFilterCount({}), 0)
  assert.equal(core.activeFilterCount({ adapter: "" }), 0)
  assert.equal(core.activeFilterCount({ adapter: "aws" }), 1)
  assert.equal(core.activeFilterCount({ tab: "running", adapter: "aws" }), 1)
})

// ------------------------------------------------------------------ dayCost
test("test_day_cost_prints_james_value_without_arithmetic", () => {
  // OPS-52: the chip always carries its unit. A price is james' own string after a `$`;
  // an unpriced card says `? /day` so a bare glyph can never read as a broken value.
  assert.equal(core.dayCost(byId["gms-recorder"].cost_per_day), "$1.20 /day")
  assert.equal(core.dayCost("?"), "? /day")
  assert.equal(core.dayCost("0.00"), "$0.00 /day")
  assert.equal(core.dayCost("12"), "$12 /day")
  // an absent field is omitted, never turned into `?` (that is james' value, not the page's)
  assert.equal(core.dayCost(null), "")
  assert.equal(core.dayCost(undefined), "")
  assert.equal(core.dayCost(""), "")
  // nothing is rounded or reformatted
  for (const card of cards) {
    const text = core.dayCost(card.cost_per_day)
    assert.ok(text === "" || text === "? /day" || text === "$" + card.cost_per_day + " /day",
      card.id + ": " + text)
  }
})

// ------------------------------------------------------------------- asRows
test("test_as_rows_never_invents_a_row", () => {
  assert.deepEqual(core.asRows([]), [])
  assert.deepEqual(core.asRows(null), [], "a null array renders as none")
  assert.deepEqual(core.asRows(undefined), [])
  assert.deepEqual(core.asRows("nope"), [])
  const rows = [{ a: 1 }]
  assert.equal(core.asRows(rows), rows)
  // the real empty store answers null for every array but derived_findings
  assert.deepEqual(core.asRows(EMPTY.status.stale), [])
  assert.deepEqual(core.asRows(EMPTY.status.counts), [])
  assert.deepEqual(core.asRows(EMPTY.status.derived_findings), [])
})

// ------------------------------------------------------------------ errors
test("test_error_shape_from_the_backend", () => {
  const shaped = { body: { code: "store_unavailable", error: "james store is not readable", fix: "james init --yes" } }
  assert.equal(core.errorCode(shaped), "store_unavailable")
  assert.equal(core.errorMessage(shaped), "james store is not readable")
  assert.equal(core.errorFix(shaped), "james init --yes")

  assert.equal(core.errorCode(new Error("boom")), "")
  assert.equal(core.errorMessage(new Error("boom")), "boom")
  assert.equal(core.errorFix(new Error("boom")), "")
  assert.equal(core.errorCode("boom"), "")
  assert.equal(core.errorMessage("boom"), "boom")
  assert.equal(core.errorMessage(null), "The backend rejected that request.")
  assert.equal(core.errorCode({ code: "james_missing" }), "james_missing")
  assert.equal(core.errorFix({ body: { error: "x" } }), "")
})

test("test_error_text_is_the_architecture_section_4_state", () => {
  const missing = core.errorText("james_missing", "", "")
  assert.equal(missing.title, "james is not installed")
  assert.ok(missing.description.includes("james v1.3.0"), missing.description)

  const store = core.errorText("store_unavailable", "open /Users/x/.james: no such file", "")
  assert.equal(store.title, "The james store is not readable")
  assert.ok(store.description.includes("james init --yes"), store.description)
  // the page never echoes a filesystem path
  assert.ok(!store.description.includes("/Users"), store.description)

  const schema = core.errorText("schema_too_new", "schema 2", "")
  assert.equal(schema.title, "This store uses a newer james schema")

  const ref = core.errorText("unresolved_ref", "no card named x", "james list --json")
  assert.equal(ref.title, "That card is not in the store")
  assert.equal(ref.description, "no card named x Fix: james list --json")

  const other = core.errorText("", "exit 1", "")
  assert.equal(other.title, "The cards could not be loaded")
  assert.equal(other.description, "exit 1")
  assert.equal(core.errorText("", "", "").description, "The backend rejected that request.")
})

// ------------------------------------------------------------ versionLabels
test("test_version_labels_read_their_own_fields", () => {
  // /info: the plugin's string top-level, james' whole envelope under `james`
  assert.equal(typeof INFO.version, "string", "info.version is a string, never an object")
  // the payload carries the plugin's own version: assert the agreement, not a literal, so a
  // version bump cannot break this test (it did at 1.0.1)
  assert.equal(INFO.version, core.VERSION)
  assert.deepEqual(core.versionLabels(INFO), {
    plugin: "v" + INFO.version,
    james: INFO.james.version,
    schema: String(INFO.james.schema)
  })
  assert.ok(!core.versionLabels(INFO).james.includes("undefined"))
  assert.ok(!core.versionLabels(INFO).plugin.includes("undefined"))

  // before /info answers (or when it failed) the chip keeps the declared plugin version and
  // the james line is absent — the page never guesses a backend version
  assert.deepEqual(core.versionLabels(null), { plugin: "v" + core.VERSION, james: "", schema: "" })
  assert.deepEqual(core.versionLabels({}), { plugin: "v" + core.VERSION, james: "", schema: "" })
  assert.deepEqual(core.versionLabels({ version: "2.0.0" }).plugin, "v2.0.0")
  assert.deepEqual(core.versionLabels({ version: null }), { plugin: "v" + core.VERSION, james: "", schema: "" })
  assert.deepEqual(core.versionLabels({ version: "2.0.0", james: { version: "9.9.9", schema: 3 } }),
    { plugin: "v2.0.0", james: "9.9.9", schema: "3" })
})

// ------------------------------------------------------------ shouldRefetch
test("test_should_refetch", () => {
  assert.equal(core.STALE_REFETCH_MS, 30000)
  assert.equal(core.shouldRefetch(null, 1000), true)
  assert.equal(core.shouldRefetch(undefined, 1000), true)
  assert.equal(core.shouldRefetch(0, 30000), false, "exactly the window is not yet stale")
  assert.equal(core.shouldRefetch(0, 30001), true)
  assert.equal(core.shouldRefetch(1000, 31000), false)
  assert.equal(core.shouldRefetch(1000, 31001), true)
})

// --------------------------------------------------------------- navReducer
test("test_nav_reducer", () => {
  const deepFreeze = (value) => {
    if (value && typeof value === "object") {
      for (const key of Object.keys(value)) deepFreeze(value[key])
      Object.freeze(value)
    }
    return value
  }
  const start = deepFreeze({ tab: "all", filters: { adapter: "" }, selected: null })
  assert.deepEqual(core.initialNav, { tab: "all", filters: { adapter: "" }, selected: null })

  const tabbed = core.navReducer(start, { type: "setTab", tab: "running" })
  assert.equal(tabbed.tab, "running")
  assert.notEqual(tabbed, start)
  assert.equal(tabbed.filters.adapter, "", "a tab pick keeps the adapter")
  assert.equal(core.navReducer(start, { type: "setTab", tab: "" }), start)
  assert.equal(core.navReducer(start, { type: "setTab", tab: 7 }), start)
  assert.equal(core.navReducer(start, { type: "setTab" }), start)

  const filtered = core.navReducer(start, { type: "setAdapter", value: "aws" })
  assert.equal(filtered.filters.adapter, "aws")
  assert.equal(core.navReducer(filtered, { type: "setAdapter", value: "" }).filters.adapter, "")
  assert.equal(core.navReducer(start, { type: "setAdapter", value: 3 }), start)

  const dirty = core.navReducer(filtered, { type: "setTab", tab: "stopped" })
  const cleared = core.navReducer(dirty, { type: "clearFilters" })
  assert.deepEqual(cleared.filters, { adapter: "" })
  assert.equal(cleared.tab, "stopped", "clearFilters keeps the tab")

  const selected = core.navReducer(cleared, { type: "select", id: "gms-recorder" })
  assert.equal(selected.selected, "gms-recorder")
  assert.equal(core.navReducer(selected, { type: "close" }).selected, null)
  assert.equal(core.navReducer(start, { type: "select" }), start)

  assert.equal(core.navReducer(start, { type: "nope" }), start, "an unknown action returns the same object")
  assert.equal(core.navReducer(undefined, { type: "nope" }), core.initialNav)
  // every returned state is a new object: the frozen input is intact
  assert.deepEqual(start, { tab: "all", filters: { adapter: "" }, selected: null })
})

// ------------------------------------------------------------------ paths
test("test_paths", () => {
  assert.equal(core.statusPath, "/status")
  assert.equal(core.cardsPath, "/cards")
  assert.equal(core.infoPath, "/info")
  assert.equal(core.cardPath("gms-recorder"), "/card/gms-recorder")
  assert.equal(core.cardPath("a b/c"), "/card/a%20b%2Fc")
  // The version is read from plugin.yaml, not pinned here, so a release bump needs no edit.
  const yamlVersion = /^version:\s*"?([^"\s]+)"?\s*$/m.exec(
    fs.readFileSync(path.join(ROOT, "plugin.yaml"), "utf8"))[1]
  assert.deepEqual([core.ROUTE, core.PLUGIN_ID, core.VERSION], ["/ops", "ops", yamlVersion])
})

// --------------------------------------------------------------- empty text
test("test_empty_text_names_james_and_no_agent_surface", () => {
  assert.ok(core.EMPTY_TEXT.includes("james new"), core.EMPTY_TEXT)
  // R44/A119: the retired agent CLI, its tool names and the skill hint are all gone.
  // The needles are assembled at run time so a repo-wide grep for them stays empty.
  const needles = ["hermes " + "ops", "ops" + "_list", "ops" + "_show", "ops" + "_lint",
    "ops" + "_sync_proposal", "using" + "-ops", "agent"]
  for (const needle of needles) {
    assert.ok(!core.EMPTY_TEXT.toLowerCase().includes(needle), "EMPTY_TEXT still carries " + needle)
  }
  // the empty-state frame prints plain text under its own title: no markdown backticks
  assert.ok(!core.EMPTY_TEXT.includes("`"), core.EMPTY_TEXT)
})
