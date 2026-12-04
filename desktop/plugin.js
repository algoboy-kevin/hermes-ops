/*
 * ops — desktop page (plain ESM, loaded uncompiled by Hermes Desktop).
 *
 * One page for the cloud machines you keep: the header band with the title and the plugin
 * + james versions, one Cards row with the refresh icon, the status chips james counts, an
 * adapter funnel, a grid of card tiles, and the version footer. The page is card-only: the
 * findings, derived findings, change log and watch live in the card detail a tile opens.
 *
 * Everything comes from the read-only backend at /api/plugins/ops
 * (dashboard/plugin_api.py), which answers with `james --json` envelopes verbatim:
 * `GET /info` once for the versions, `GET /status` and `GET /cards` on open and on refresh,
 * `GET /card/{id}` when a tile opens. The page writes nothing and derives nothing: a cost,
 * a path, a state or a finding is printed as james sent it. There is no mount model, no
 * incarnation, no liveness verdict, no drift row, no sync age and no untracked list,
 * because james does not emit them.
 *
 * Shape (§2.2 of the OPS-37 architecture):
 *   [ <server> Ops  v1.0.0  james v1.2.0 · schema 1 ]
 *   [ Cards 2                                             <refresh> ]
 *   [ All · 2 | Running · 1 | Stopped · 1 ]                   [funnel]
 *   [ tile ][ tile ] ...
 *   [ ops v1.0.0 · james v1.2.0 (schema 1) ]
 *
 * The `core` section below is the pure half: no React, no SDK, no fetch, no DOM and no
 * clock (every `now` is a parameter). tests/ui/core.test.mjs cuts it out and pins it;
 * tests/test_desktop_assets.py guards the shape of this file.
 */

import { createElement as h, useCallback, useEffect, useState } from "react"
import {
  Button,
  Codicon,
  Contribute,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  EmptyState,
  ErrorState,
  Loader,
  PALETTE_AREA,
  ROUTES_AREA,
  SIDEBAR_NAV_AREA,
  WORKSPACE_PAGE_HEADER_AREA,
  cn,
  host
} from "@hermes/plugin-sdk"

// ===== core (pure, exported for tests) =====
/* No React, no SDK, no fetch, no DOM, no clock in this block: it is the half of the
 * page that can be pinned without a browser. It is self-contained (its own ROUTE,
 * PLUGIN_ID and VERSION, and the `core` export last) so a test can cut it out. */

const ROUTE = "/ops"
const PLUGIN_ID = "ops"
const VERSION = "1.0.4"

//: presentation only: james owns the state vocabulary (`status.counts[].state`), so this
//: map is an accent lookup, never a list of states. An unknown state renders neutral grey.
const STATE_COLOR = {
  running: "#3fb950",
  stopped: "#d29922",
  drafted: "#8b949e",
  destroyed: "#b85c5c"
}

/** A state's accent colour; anything this map does not know falls back to grey. */
function stateColor(state) {
  return STATE_COLOR[state] || "#8b949e"
}

/** "running" reads as "Running" on a chip. Nothing at all reads as nothing: a state
 *  james did not send is omitted, never replaced with an invented word. */
function stateLabel(state) {
  if (state === null || state === undefined || state === "") return ""
  const words = String(state)
  return words.charAt(0).toUpperCase() + words.slice(1)
}

/** james' `status.counts[]` in the order james sent it: `[{state, count}]`, untouched. */
function countRows(status) {
  const rows = status && Array.isArray(status.counts) ? status.counts : []
  return rows
    .filter((row) => row && typeof row.state === "string" && row.state)
    .map((row) => ({ state: row.state, count: row.count }))
}

/** The one fleet number the header and the `All` chip show: `status.total`, never
 *  `len(cards)`. `null` when james omitted it, so the page can omit the count too. */
function totalOf(status) {
  if (!status || status.total === null || status.total === undefined) return null
  const total = Number(status.total)
  return Number.isFinite(total) ? total : null
}

/** The adapter filter's options: the distinct `list.cards[].adapter` values, in payload
 *  order. No hard-coded vocabulary — a new adapter appears by itself. */
function adapterOptions(cards) {
  const seen = []
  for (const card of cards || []) {
    const adapter = card && card.adapter
    if (typeof adapter === "string" && adapter && seen.indexOf(adapter) === -1) seen.push(adapter)
  }
  return seen
}

/** The visible cards: the state tab AND the adapter, both an equality test on the same
 *  payload field. Returns a new array; a missing `filters` filters nothing. */
function filterCards(cards, filters) {
  const options = filters || {}
  const tab = options.tab && options.tab !== "all" ? options.tab : ""
  const adapter = options.adapter || ""
  return (cards || []).filter((card) => {
    if (!card) return false
    if (tab && card.state !== tab) return false
    if (adapter && card.adapter !== adapter) return false
    return true
  })
}

/** How many funnel filters are on (the dot on the funnel): the tab is not one of them. */
function activeFilterCount(filters) {
  return filters && filters.adapter ? 1 : 0
}

/** james' `cost_per_day` as text: the string it sent, `?` kept as `?` (the pinned
 *  unpriced value), and nothing at all when the field is missing. No arithmetic. */
function dayCost(value) {
  if (value === null || value === undefined || value === "") return ""
  const text = String(value)
  // the unit is part of the chip (OPS-52): a bare `?` reads as a broken glyph, so an unpriced
  // card says `? /day` and a priced one `$1.20 /day`. james' own number is printed verbatim.
  return text === "?" ? "? /day" : "$" + text + " /day"
}

/** A james array field, or none: a `null` array renders as "none", never as a row. */
function asRows(value) {
  return Array.isArray(value) ? value : []
}

/** The backend's error code, when it sent one (james_missing, store_unavailable, ...). */
function errorCode(error) {
  if (!error) return ""
  if (error.body && typeof error.body === "object" && error.body.code) return String(error.body.code)
  return error.code ? String(error.code) : ""
}

/** The server's message, whatever shape the host's rest() rejected with. */
function errorMessage(error) {
  if (!error) return "The backend rejected that request."
  if (typeof error === "string") return error
  if (error.body && typeof error.body === "object" && error.body.error) return String(error.body.error)
  if (typeof error.message === "string" && error.message.trim()) return error.message
  if (error.error) return String(error.error)
  return String(error)
}

/** The API's `fix` hint, verbatim when present. */
function errorFix(error) {
  return error && error.body && typeof error.body === "object" && error.body.fix
    ? String(error.body.fix)
    : ""
}

/** The stable page states of §4: a title for the condition and the fix james named.
 *  `store_unavailable` is a fixed sentence — the page never echoes a filesystem path. */
function errorText(code, message, fix) {
  if (code === "james_missing") {
    return {
      title: "james is not installed",
      description: "Install james v1.3.0, then reopen this page."
    }
  }
  if (code === "store_unavailable") {
    return {
      title: "The james store is not readable",
      description: "Run `james init --yes` in a terminal, then reopen this page."
    }
  }
  if (code === "schema_too_new") {
    return {
      title: "This store uses a newer james schema",
      description: "Update james before reading it — nothing has been changed."
    }
  }
  const detail = String(message || "The backend rejected that request.")
  const suffix = fix ? " Fix: " + fix : ""
  if (code === "unresolved_ref") {
    return { title: "That card is not in the store", description: detail + suffix }
  }
  return { title: "The cards could not be loaded", description: detail + suffix }
}

/** The two versions, each from its own field: `info.version` is the plugin's string
 *  (plugin.yaml) and `info.james.version` is james' own, verbatim. Never `info.version.version`. */
function versionLabels(info) {
  const payload = info || {}
  const plugin = typeof payload.version === "string" && payload.version ? payload.version : VERSION
  const james = payload.james && typeof payload.james.version === "string" ? payload.james.version : ""
  const schema = payload.james && payload.james.schema !== null && payload.james.schema !== undefined
    ? String(payload.james.schema)
    : ""
  return { plugin: "v" + plugin, james, schema }
}

//: refetch on focus once the data is older than this (§7.1); no timers
const STALE_REFETCH_MS = 30000

/** Whether a focus refetch is due: never loaded, or loaded more than `afterMs` ago. */
function shouldRefetch(loadedAtMs, nowMs, afterMs = STALE_REFETCH_MS) {
  if (loadedAtMs === null || loadedAtMs === undefined) return true
  return nowMs - loadedAtMs > afterMs
}

const initialNav = Object.freeze({
  tab: "all",
  filters: Object.freeze({ adapter: "" }),
  selected: null
})

/** The page's nav state: the state tab, the adapter funnel and the open card. Never mutates. */
function navReducer(state, action) {
  const current = state || initialNav
  const next = action || {}
  switch (next.type) {
    case "setTab":
      if (typeof next.tab !== "string" || !next.tab) return state
      return { ...current, tab: next.tab }
    case "setAdapter":
      if (typeof next.value !== "string") return state
      return { ...current, filters: { ...current.filters, adapter: next.value } }
    case "clearFilters":
      return { ...current, filters: { adapter: "" } }
    case "select":
      if (!next.id) return state
      return { ...current, selected: next.id }
    case "close":
      return { ...current, selected: null }
    default:
      return current
  }
}

const statusPath = "/status"
const cardsPath = "/cards"
const infoPath = "/info"

/** `/card/{id}`, the id encoded so a stray character cannot rewrite the route. */
function cardPath(id) {
  return "/card/" + encodeURIComponent(id)
}

/** S4 §4: an empty store is an instruction, not a placeholder row. james owns the write. */
const EMPTY_TEXT = "The store holds no card yet. Create one in a terminal: james new <name>," +
  " then refresh this page."

export const core = {
  ROUTE,
  PLUGIN_ID,
  VERSION,
  STATE_COLOR,
  stateColor,
  stateLabel,
  countRows,
  totalOf,
  adapterOptions,
  filterCards,
  activeFilterCount,
  dayCost,
  asRows,
  errorCode,
  errorMessage,
  errorFix,
  errorText,
  versionLabels,
  STALE_REFETCH_MS,
  shouldRefetch,
  initialNav,
  navReducer,
  statusPath,
  cardsPath,
  infoPath,
  cardPath,
  EMPTY_TEXT
}
// ===== end core =====

// ===== dialog model (pure, exported for tests) =====
/* The page's pure render model: every string the card dialog and the findings strips show,
 * read from one james payload. Self-contained like the core above — no React, no SDK, no
 * fetch, no DOM and no clock — and the `dialogModel` export is its last statement, so
 * tests/ui/dialog.test.mjs can cut it out and pin it.
 *
 * `show.card` keys are capitalised (`ID`, `Name`, `Adapter`, `Declared`, `Observed`,
 * `Watch`, `ChangeLog`) and are used at exactly those spellings. */

/** The page's one empty mark: an empty string, null and undefined all read as an em dash. */
const DASH = "\u2014"
const NOT_DECLARED = "not declared"

/** A value the page prints, with the em dash for james' empty string. */
function shown(value) {
  if (value === null || value === undefined || value === "") return DASH
  return String(value)
}

/** A value the page prints as sent: no dash, an absent field is simply nothing. */
function text(value) {
  return value === null || value === undefined ? "" : String(value)
}

/** Whether a declared field carries a value at all (0 and false are values; "" is not). */
function present(value) {
  return value !== null && value !== undefined && value !== ""
}

//: the Declared fields of §2.2, in the schema's order, with the label the rail shows.
//: `Notes` is not one of them: the dialog prints it once, under the title.
const DECLARED_FIELDS = [
  ["purpose", "Purpose"],
  ["keep", "Keep"],
  ["key_pointer", "Key pointer"],
  ["login_user", "Login user"],
  ["port", "Port"],
  ["route", "Route"],
  ["hourly_rate", "Hourly rate"],
  ["monthly_rate", "Monthly rate"],
  ["rate_source", "Rate source"],
  ["desired_build", "Desired build"]
]

/** Declared: the fields james sent a value for, in schema order (v1.3.0 lower-case keys). `key_pointer` is a path
 *  string and stays text — the page never opens it. */
function declaredRows(card) {
  const declared = (card && card.declared) || {}
  const rows = DECLARED_FIELDS
    .filter((entry) => present(declared[entry[0]]))
    .map((entry) => ({ key: entry[0], label: entry[1], value: String(declared[entry[0]]) }))
  // `declared.desired_builds` (james v1.4.0) is a name-keyed map, so it has no
  // DECLARED_FIELDS member and is appended here. James omits the member when the card
  // declares none: absence is no row at all, never an empty value.
  const builds = workloadList(declared.desired_builds)
  if (builds) rows.push({ key: "desired_builds", label: "Workloads", value: builds })
  return rows
}

/** `desired_builds` / `workloads` as one readable line: `gms v0.2.0 · gmd v0.3.1`. The
 *  versions are printed exactly as james sent them — a tag or a semver, never converted. */
function workloadList(value) {
  if (value === null || typeof value !== "object") return ""
  const names = Object.keys(value)
  if (!names.length) return ""
  return names.map((name) => name + " " + String(value[name])).join(" \u00b7 ")
}

/** `declared.notes`, printed exactly once (under the dialog's title): as sent, and nothing
 *  at all when james sent none — the dialog never invents a description. */
function notesText(card) {
  const declared = (card && card.declared) || {}
  return present(declared.notes) ? String(declared.notes) : ""
}

//: the Observed fields of §2.2 — every one renders, with the dash when james sent ""
const OBSERVED_FIELDS = [
  ["state", "State"],
  ["address", "Address"],
  ["size", "Size"],
  ["specs", "Specs"],
  ["running_build", "Running build"],
  ["provider_id", "Provider id"]
]

/** `observed.specs` shortened by UNIT CONVERSION ONLY (OPS-52): `2 vCPU / 7802 MiB` reads
 *  `2 vCPU · 7.6 GiB`. Anything that does not match the one pattern is returned untouched —
 *  the page never rounds a declared value into a different machine size. It lives in the
 *  dialog model, not the core, so the dialog section stays importable on its own. */
const SPECS_PATTERN = /^(\d+)\s*vCPU\s*\/\s*(\d+)\s*MiB$/

function specsShort(specs) {
  const raw = specs === null || specs === undefined ? "" : String(specs)
  const match = SPECS_PATTERN.exec(raw.trim())
  if (!match) return raw
  const gib = Math.round((Number(match[2]) / 1024) * 10) / 10
  return match[1] + " vCPU \u00b7 " + String(gib).replace(/\.0$/, "") + " GiB"
}

/** Observed: the six fields, each as sent. An empty address reads `—`, never a guess. */
function observedRows(card) {
  const observed = (card && card.observed) || {}
  const rows = OBSERVED_FIELDS.map((entry) => {
    const raw = observed[entry[0]]
    // the one shortened value: a declared `N MiB` specs string, converted and nothing more
    const value = entry[0] === "specs" ? specsShort(raw) : shown(raw)
    return { key: entry[0], label: entry[1], value: shown(value) }
  })
  // `observed.workloads` (james v1.4.0): the list in file order, one line, versions
  // verbatim. Omitted when the card observed none — no placeholder, no dash.
  const workloads = Array.isArray(observed.workloads) ? observed.workloads : []
  if (workloads.length) {
    rows.push({
      key: "workloads",
      label: "Workloads",
      value: workloads.map((entry) => shown(entry && entry.name) + " " + shown(entry && entry.version)).join(" \u00b7 ")
    })
  }
  return rows
}

/** `show.card.change_log[]`: field, verb, how (kept verbatim) and the stamp. Live `At` is
 *  "" and reads `—`; no age is derived from it. */
function changeRows(card) {
  const log = card && Array.isArray(card.change_log) ? card.change_log : []
  return log.map((row) => ({
    field: shown(row && row.field),
    verb: shown(row && row.verb),
    how: shown(row && row.how),
    at: shown(row && row.at)
  }))
}

//: How the page phrases a change-log verb. A verb outside these two maps keeps james' own
//: word: the pane states what was recorded and never invents a friendlier verb.
const VERB_LEADS = { observe: "observed", set: "set", "import-ops": "imported", adopt: "adopted", sync: "synced" }
const VERB_STANDALONE = { new: "created the card", start: "planned start", stop: "planned stop", destroy: "planned destroy" }

/** The verb's own words, and whether the row still prints the field after them. */
function verbParts(verb, field) {
  const word = text(verb)
  const name = text(field)
  if (!word) return { lead: DASH, field: "" }
  if (VERB_STANDALONE[word]) return { lead: VERB_STANDALONE[word], field: "" }
  return { lead: VERB_LEADS[word] || word, field: name }
}

/** The Activity pane's date rule. `at` is james' own stamp: a relative phrase when it parses,
 *  the stamp itself when it does not, `no date` when james recorded none. Never a guess. */
const NO_DATE = "no date"
const NO_DATE_TITLE = "james recorded no timestamp for this entry (import-ops)"

function relativeTime(at, nowIso) {
  const raw = text(at)
  if (!raw) return { text: NO_DATE, title: NO_DATE_TITLE }
  const then = Date.parse(raw)
  const now = Date.parse(text(nowIso))
  if (!Number.isFinite(then) || !Number.isFinite(now) || then > now) return { text: raw, title: raw }
  const seconds = Math.floor((now - then) / 1000)
  if (seconds < 60) return { text: "under a min ago", title: raw }
  if (seconds < 3600) return { text: Math.floor(seconds / 60) + " min ago", title: raw }
  if (seconds < 86400) return { text: Math.floor(seconds / 3600) + " h ago", title: raw }
  if (seconds < 30 * 86400) {
    const days = Math.floor(seconds / 86400)
    return { text: days + (days === 1 ? " day ago" : " days ago"), title: raw }
  }
  return { text: raw.slice(0, 10), title: raw }
}

/** One Activity row: what happened (verb, field) and when. `how` is carried for the row's
 *  expand only — it is never part of the collapsed line. `nowIso` is injected, so the phrase
 *  is a pure function of the payload and one clock reading (no timer, no polling). */
function activityRows(card, nowIso) {
  const log = card && Array.isArray(card.change_log) ? card.change_log : []
  return log.map((row) => {
    const parts = verbParts(row && row.verb, row && row.field)
    return {
      verb: text(row && row.verb),
      field: text(row && row.field),
      lead: parts.lead,
      fieldText: parts.field,
      how: shown(row && row.how),
      when: relativeTime(row && row.at, nowIso)
    }
  })
}

/** The expanded row's one line: the source james recorded, verbatim and selectable. */
function sourceLine(row) {
  return "source: " + shown(row && row.how)
}

const COMMENTS_NOTE = "Comments are not a james surface yet (parked in issue #81)."
const HISTORY_HELP =
  "Activity rows are the card's change log. Verb and date are james' own fields; click a row for the exact source."

/** `findings[]` (status, show or check): the named fields verbatim; a null array is no rows. */
function findingRows(list) {
  const rows = Array.isArray(list) ? list : []
  return rows.map((row) => ({
    code: text(row && row.code),
    severity: text(row && row.severity),
    card: text(row && row.card),
    field: text(row && row.field),
    message: text(row && row.message),
    fix: text(row && row.fix)
  }))
}

/** The dialog's title row: the card's name, adapter, observed state and cost. */
function detailTitle(detail) {
  const card = (detail && detail.card) || {}
  const observed = card.observed || {}
  return {
    name: shown(card.name),
    adapter: text(card.adapter),
    state: text(observed.state),
    cost: text(detail && detail.cost_per_day)
  }
}

/** `show.card.watch`: live value is null, and the page says "not declared" — it never infers one. */
function watchText(card) {
  const watch = card && card.watch
  if (!present(watch)) return NOT_DECLARED
  if (typeof watch === "string") return watch
  return JSON.stringify(watch)
}

/** Escape closes the dialog; nothing else does. */
function isCloseKey(key) {
  return key === "Escape"
}

/** The Refresh button's own promise: the page re-reads james, it never syncs the cloud. */
const REFRESH_TITLE = "Re-reads /status and /cards from james (it does not sync the cloud)."

export const dialogModel = {
  DASH,
  NOT_DECLARED,
  shown,
  text,
  present,
  DECLARED_FIELDS,
  declaredRows,
  notesText,
  OBSERVED_FIELDS,
  observedRows,
  workloadList,
  specsShort,
  SPECS_PATTERN,
  changeRows,
  VERB_LEADS,
  VERB_STANDALONE,
  verbParts,
  NO_DATE,
  NO_DATE_TITLE,
  relativeTime,
  activityRows,
  sourceLine,
  COMMENTS_NOTE,
  HISTORY_HELP,
  findingRows,
  detailTitle,
  watchText,
  isCloseKey,
  REFRESH_TITLE
}
// ===== end dialog model =====

// ===== command model (pure, exported for tests) =====
/* The action-command contract (OPS-46): the page holds no literal placeholder. The owner
 * types the words a verb needs into the action dialog, and `build(show, key, input)` turns
 * them into the exact `james` text, says whether the entry is complete, and quotes free text
 * so the copied line survives a shell paste. The page still only copies: it never runs a
 * james verb, never holds a plan id and never approves anything.
 *
 * Billed verbs carry the PLAN step only; the apply step stays prose. `region`, `account` and
 * the tunnel's local/remote mapping are transient inputs for one command — not card facts —
 * and the notes say exactly that instead of naming them `[not in backend]`.
 *
 * This section reads `dialogModel` (defined directly above) for the one empty mark and the
 * one "present" test; tests/ui/commands.test.mjs cuts both sections out together.
 */

//: What the panel says about james' operation state. Honest, and nothing more: no polling.
const STATE_NOTE = "james does not report active operations; this panel prepares" +
  " commands only."

//: What every billed verb says about its two transient scope fields.
const SCOPE_NOTE = "region and account are transient inputs for this command only \u2014" +
  " they are not card facts and are not saved to the card"

//: The tunnel's one honest note: the mapping is the owner's, for this command only.
const TUNNEL_NOTE = "the --local/--remote mapping is owner-supplied for this command" +
  " only; it is not a card fact"

//: The apply step is prose on purpose: no copyable string carries `--yes` or a plan id.
const APPLY_PROSE = "The copy above is the plan step only. Review the plan james prints," +
  " then apply it in a terminal yourself: james v1.2.0 does not return the plan id to" +
  " this page, so the page cannot run or approve anything."

//: The five actions, in the order the panel shows them.
const COMMAND_KEYS = ["start", "stop", "destroy", "ssh", "tunnel"]
const COMMAND_LABELS = { start: "Start", stop: "Stop", destroy: "Destroy", ssh: "SSH", tunnel: "Tunnel" }
const VERB_PREFIX = {
  start: "james start ",
  stop: "james stop ",
  destroy: "james destroy ",
  ssh: "james ssh ",
  tunnel: "james tunnel "
}

//: Every input an action can carry. Absent, null and non-strings all read as "".
const INPUT_FIELDS = ["how", "reason", "region", "account", "user", "port", "key", "local", "remote"]

const MISSING_ADDRESS = "observed.address is empty \u2014 nothing to prepare."

/** The input object, normalised to strings so a missing field can never print `undefined`. */
function actionInput(input) {
  const source = input && typeof input === "object" ? input : {}
  const out = {}
  for (const field of INPUT_FIELDS) {
    out[field] = source[field] === undefined || source[field] === null ? "" : String(source[field])
  }
  return out
}

/** Quote owner-supplied free text for a shell paste: backslash, double quote, `$`, backtick. */
function quoteValue(value) {
  const text = String(value === undefined || value === null ? "" : value)
  return '"' + text
    .replace(/\\/g, "\\\\")
    .replace(/"/g, '\\"')
    .replace(/\$/g, "\\$")
    .replace(/`/g, "\\`") + '"'
}

/** `--flag value` only when the field carries a value; an empty field omits the whole flag. */
function commandFlag(name, value) {
  return dialogModel.present(value) ? " " + name + " " + String(value) : ""
}

/** `--flag "value"` for owner-supplied text that may contain spaces or shell characters. */
function quotedFlag(name, value) {
  return dialogModel.present(value) ? " " + name + " " + quoteValue(value) : ""
}

/** `--port n` only for a real port: james stores 0 for "not declared", so 0 omits the flag. */
function portFlag(value) {
  const port = Number(value)
  if (!Number.isFinite(port) || port <= 0) return ""
  return " --port " + String(value)
}

/** One `--region <token>` per non-empty comma-separated token, in the owner's order. */
function regionFlags(region) {
  return String(region === undefined || region === null ? "" : region)
    .split(",")
    .map((token) => token.trim())
    .filter((token) => token.length > 0)
    .map((token) => " --region " + quoteValue(token))
    .join("")
}

/** `james ssh <address> [--user u] [--port n] [--key k] --print` — the access flags in order. */
function accessFlags(input) {
  return quotedFlag("--user", input.user) + portFlag(input.port) + quotedFlag("--key", input.key)
}

/**
 * Build one action entry from the card and the owner's inputs.
 * `complete` is the single gate the Copy button obeys; `missing` names what is still needed.
 * The command never carries a `<...>` placeholder: an unfilled value is an empty quoted
 * string (or an omitted flag) and `complete` is false.
 */
function build(show, key, input) {
  const card = (show && show.card) || {}
  const observed = card.observed || {}
  const values = actionInput(input)
  const id = dialogModel.shown(card.id)
  const address = dialogModel.shown(observed.address)
  const hasAddress = dialogModel.present(observed.address)
  const hasID = dialogModel.present(card.id)
  const how = values.how.trim()
  const reason = values.reason.trim()
  const local = values.local.trim()
  const verb = key
  const label = COMMAND_LABELS[key] || key
  const missing = []

  if (key === "start" || key === "stop" || key === "destroy") {
    if (!hasID) missing.push("this card has no ID.")
    if (key === "start" && !how) missing.push("How is required.")
    if (key !== "start" && !reason) missing.push("Reason is required.")
    const flag = key === "start" ? " --how " + quoteValue(values.how) : " --reason " + quoteValue(values.reason)
    const command = VERB_PREFIX[key] + id + flag + regionFlags(values.region) +
      quotedFlag("--account", values.account)
    return {
      key, label, verb, command,
      note: SCOPE_NOTE,
      apply: APPLY_PROSE,
      complete: missing.length === 0,
      copyable: missing.length === 0,
      missing
    }
  }

  if (key === "ssh") {
    if (!hasAddress) missing.push(MISSING_ADDRESS)
    const command = VERB_PREFIX[key] + address + accessFlags(values) + " --print"
    return {
      key, label, verb, command,
      note: hasAddress ? "--print prints the connection instead of opening one." : MISSING_ADDRESS,
      apply: "",
      complete: missing.length === 0,
      copyable: missing.length === 0,
      missing
    }
  }

  // tunnel: an address and a local mapping are required; remote is optional.
  if (!hasAddress) missing.push(MISSING_ADDRESS)
  if (!local) missing.push("Local is required ([BIND:]PORT:HOST:PORT).")
  const mapping = local ? " --local " + quoteValue(local) : " --local " + quoteValue("")
  const command = VERB_PREFIX[key] + address + mapping + quotedFlag("--remote", values.remote) +
    accessFlags(values) + " --print"
  return {
    key, label, verb, command,
    note: hasAddress ? TUNNEL_NOTE : TUNNEL_NOTE + ". " + MISSING_ADDRESS,
    apply: "",
    complete: missing.length === 0,
    copyable: missing.length === 0,
    missing
  }
}

/** The five actions, in order. `inputByKey` lets the UI hold one input object per action. */
function commandTemplates(show, inputByKey) {
  const byKey = inputByKey && typeof inputByKey === "object" ? inputByKey : {}
  return COMMAND_KEYS.map((key) => build(show, key, byKey[key]))
}

export const commandModel = {
  STATE_NOTE,
  SCOPE_NOTE,
  TUNNEL_NOTE,
  APPLY_PROSE,
  MISSING_ADDRESS,
  COMMAND_KEYS,
  VERB_PREFIX,
  INPUT_FIELDS,
  actionInput,
  quoteValue,
  commandFlag,
  quotedFlag,
  portFlag,
  regionFlags,
  accessFlags,
  build,
  templates: commandTemplates
}
// ===== end command model =====

/*
 * The page: header band, one tab strip, the status chips james counts, the adapter funnel,
 * the tile grid, the status strips and the card dialog. Layout-critical values are INLINE
 * (the app serves a precompiled stylesheet); colours read the app CSS variables with the
 * same fallbacks the product page uses; class strings are the ones that already render
 * correctly in the desktop app.
 */

const chip = (active) =>
  cn(
    "flex min-w-0 items-center justify-center gap-1 rounded-[3px] px-2.5 py-0.5 text-[0.6875rem]",
    "font-medium whitespace-nowrap transition-colors cursor-pointer border-0",
    active ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground"
  )

const TRACK = "inline-flex items-center gap-0.5 rounded-[5px] bg-(--ui-bg-tertiary) p-0.5"
/** The tab strip: flat labels on the page, spaced, nothing to click into. */
const STRIP = { display: "flex", alignItems: "baseline", gap: 20, flexWrap: "wrap" }

const UI = {
  text: "var(--ui-text-secondary, var(--foreground))",
  tertiary: "var(--ui-text-tertiary, var(--muted-foreground))",
  quaternary: "var(--ui-text-quaternary, var(--muted-foreground))",
  stroke: "var(--ui-stroke-tertiary, var(--border))",
  chip: "var(--ui-bg-quaternary, var(--card))",
  accent: "var(--ui-accent, #58a6ff)"
}

const trackStyle = { background: "var(--ui-bg-tertiary)" }
const mutedText = { fontSize: 11.5, color: UI.quaternary }
const mono = { fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace" }
/** A section heading inside the page or the dialog: small, quiet, upper-cased. */
const sectionLabel = {
  fontSize: 10,
  fontWeight: 600,
  textTransform: "uppercase",
  letterSpacing: "0.04em",
  color: UI.quaternary
}

/**
 * The page header band: the title and the plugin version from `info.version`. Nothing long
 * lives here — the app's header row is small and clips text — so james' own version is in
 * the footer at the bottom of the page.
 */
function HeaderBand({ info }) {
  const labels = core.versionLabels(info)
  return h(Contribute, { area: WORKSPACE_PAGE_HEADER_AREA, id: "ops:header" },
    h("div", { "data-testid": "header-band", className: "flex items-center gap-3" },
      h(Codicon, { name: "server", size: "0.95rem" }),
      h("span", { "data-testid": "header-title", className: "text-xs font-semibold" }, "Ops"),
      h("span", {
        "data-testid": "version-chip",
        "data-version": labels.plugin,
        style: {
          borderRadius: 999, background: UI.chip, padding: "1px 7px", fontSize: 10.5,
          color: UI.quaternary, whiteSpace: "nowrap"
        }
      }, labels.plugin)))
}

/**
 * The version footer: the plugin's `info.version` beside james' own `info.james.version`
 * and schema, both verbatim. Until /info answers, only the plugin's declared version shows
 * — the page never guesses a backend version.
 */
function VersionFooter({ info }) {
  const labels = core.versionLabels(info)
  return h("div", {
    "data-testid": "version-footer",
    "data-plugin": labels.plugin,
    "data-james": labels.james,
    style: { ...mutedText, padding: "10px 0 2px", whiteSpace: "nowrap" }
  },
    "ops " + labels.plugin,
    labels.james
      ? "  \u00b7  james " + labels.james + (labels.schema ? " (schema " + labels.schema + ")" : "")
      : "")
}

/**
 * The Cards row: the tab strip on the left, the one refresh icon at the right end. There is
 * no New button: `james new` is a CLI write, not a page action.
 */
function CardsRow({ count, onRefresh }) {
  return h("div", {
    "data-testid": "cards-row",
    style: { display: "flex", alignItems: "center", gap: 8 }
  },
    h(TabStrip, { count }),
    h("span", { style: { marginLeft: "auto", display: "flex", alignItems: "center", gap: 8 } },
      h(Button, {
        size: "xs",
        variant: "ghost",
        "data-testid": "refresh",
        "aria-label": "Refresh",
        title: dialogModel.REFRESH_TITLE,
        className: "gap-1 text-xs",
        onClick: onRefresh
      }, h(Codicon, { name: "refresh", size: "0.8rem" }))))
}

/**
 * The one-tab strip: a bare strip like the product page's focus bar — the label on the page
 * background, brighter with a 2px underline, and james' `status.total` beside it. The count
 * is omitted when james did not send one; it is never `len(cards)`.
 */
function TabStrip({ count }) {
  const hasCount = count !== null && count !== undefined
  return h("span", { "data-testid": "tab-strip", role: "group", "aria-label": "views", style: STRIP },
    h("button", {
      type: "button",
      "data-testid": "view-tab",
      "data-view": "cards",
      "data-count": hasCount ? count : "",
      "aria-pressed": true,
      className: "flex shrink-0 cursor-default items-baseline gap-1.5 border-0 bg-transparent " +
        "px-0 pb-2 text-[0.8125rem] leading-none text-foreground"
    },
      h("span", {
        className: "whitespace-nowrap",
        style: { fontWeight: 600, paddingBottom: 5, borderBottom: "2px solid " + UI.quaternary }
      }, "Cards"),
      hasCount
        ? h("span", {
          "data-testid": "view-count",
          "data-view": "cards",
          "data-count": String(count),
          style: { fontSize: 10.5, color: UI.quaternary, fontVariantNumeric: "tabular-nums" }
        }, String(count))
        : null))
}

/**
 * The boxed status chips: `All · status.total` plus one per `status.counts[]` row, in the
 * order james sent them, with james' own count. The page has no state vocabulary of its own,
 * so a state james did not count has no chip and no zero is invented.
 */
function StatusChips({ rows, total, tab, onPick }) {
  const allChip = h("button", {
    key: "all",
    type: "button",
    "data-testid": "status-tab",
    "data-tab": "all",
    "data-count": total === null ? "" : total,
    "aria-pressed": tab === "all",
    onClick: () => onPick("all"),
    className: chip(tab === "all")
  }, h("span", { className: "whitespace-nowrap" },
    total === null ? "All" : "All \u00b7 " + total))

  const stateChips = rows.map((row) => h("button", {
    key: row.state,
    type: "button",
    "data-testid": "status-tab",
    "data-tab": row.state,
    "data-count": row.count,
    "aria-pressed": tab === row.state,
    onClick: () => onPick(row.state),
    title: core.stateLabel(row.state),
    className: chip(tab === row.state)
  }, h("span", { className: "whitespace-nowrap" },
    core.stateLabel(row.state) + " \u00b7 " + row.count)))

  return h("span", { className: TRACK, role: "group", "aria-label": "states", style: trackStyle },
    [allChip].concat(stateChips))
}

/**
 * The funnel: the adapters the payload actually carries. Picking the active adapter again
 * clears it; the dot on the icon shows that a filter is on.
 */
function FilterMenu({ adapters, filters, onAdapter, onClear }) {
  const activeCount = core.activeFilterCount(filters)
  return h(DropdownMenu, null,
    h(DropdownMenuTrigger, { asChild: true },
      h(Button, {
        size: "xs",
        variant: "ghost",
        "data-testid": "filter-button",
        "data-active-count": activeCount,
        "aria-label": "Filter cards",
        title: "Filter cards",
        className: "gap-1 text-xs"
      },
        h(Codicon, { name: "filter", size: "0.8rem" }),
        activeCount > 0
          ? h("span", {
            "data-testid": "filter-dot",
            style: { width: 6, height: 6, borderRadius: 999, background: UI.accent, display: "inline-block" }
          })
          : null)),

    h(DropdownMenuContent, { align: "start", className: "min-w-[12rem] p-1" },
      h("div", { className: "px-2 py-1 text-[10px] font-semibold uppercase text-(--ui-text-tertiary)" },
        "adapter"),
      adapters.length === 0
        ? h("div", { className: "px-2 py-1 text-xs text-muted-foreground" }, "none listed")
        : adapters.map((value) => {
          const active = filters.adapter === value
          return h(DropdownMenuItem, {
            key: value,
            "data-testid": "filter-adapter",
            "data-value": value,
            "data-active": active ? "1" : "0",
            onClick: () => onAdapter(active ? "" : value),
            className: cn("flex items-center gap-2 cursor-pointer text-xs py-1.5", active && "font-semibold")
          },
            h("span", { className: "flex-1" }, value),
            active ? h(Codicon, { name: "check", size: "0.8rem" }) : null)
        }),

      h(DropdownMenuSeparator, null),

      h(DropdownMenuItem, {
        "data-testid": "filter-clear",
        onClick: onClear,
        className: "flex items-center gap-2 cursor-pointer text-xs py-1.5"
      }, h(Codicon, { name: "clear-all", size: "0.8rem" }), "Clear filters")))
}

/**
 * One machine: a single button, accent border in the state colour, dimmed when destroyed.
 * Everything inside is a `list.cards[]` field printed as sent — id, name, adapter, state
 * and cost_per_day. There is no join to `status.*` and no derived mark.
 *
 * Since james v1.4.0 a `list --json` row carries `size` and `specs` verbatim, so the tile
 * shows the machine it is: the provider size beside the adapter badge and the cpu/memory
 * short (OPS-53). Both are james' own strings — `specs` goes through the same unit-only
 * conversion the card view uses, and a row without them renders no empty chip.
 */
function Tile({ card, onSelect }) {
  const state = card.state
  const tone = core.stateColor(state)
  const cost = core.dayCost(card.cost_per_day)
  // james v1.4.0 rows carry `specs`; "" means the card never observed it, and an empty
  // chip would read as a value, so it renders nothing at all.
  const specs = card.specs ? dialogModel.specsShort(card.specs) : ""
  const label = core.stateLabel(state)
  const unpriced = cost === "? /day"
  return h("button", {
    type: "button",
    "data-testid": "card-tile",
    "data-id": card.id || card.name || "",
    "data-name": card.name || card.id || "",
    "data-state": state || "",
    onClick: () => onSelect(card.id || card.name),
    className: cn(
      "group relative flex w-full cursor-pointer flex-col gap-1.5 rounded-md border",
      "border-(--ui-stroke-tertiary) border-l-2 bg-(--ui-bg-elevated) p-2.5 text-left",
      "transition-colors hover:bg-primary/[0.06]"
    ),
    style: { borderLeftColor: tone, opacity: state === "destroyed" ? 0.55 : 1 }
  },
    h("div", { className: "flex items-center gap-2" },
      h("span", {
        "data-testid": "tile-adapter",
        title: "adapter, as james reports it",
        className: "rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px font-mono text-[10px] " +
          "text-(--ui-text-quaternary)"
      }, card.adapter || ""),
      card.size
        ? h("span", {
          "data-testid": "tile-size",
          title: "observed.size, the provider's own slug",
          className: "rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px font-mono text-[10px] " +
            "text-(--ui-text-tertiary)"
        }, card.size)
        : null,
      label
        ? h("span", {
          "data-testid": "tile-state",
          className: "inline-flex items-center gap-1 rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px " +
            "text-[0.625rem] font-medium",
          style: { color: tone }
        },
          h("span", {
            style: { width: 6, height: 6, borderRadius: 999, background: tone, display: "inline-block" }
          }),
          label)
        : null),

    h("div", {
      "data-testid": "tile-name",
      className: "line-clamp-1 text-xs font-semibold leading-snug"
    }, card.name || card.id || ""),

    h("div", { className: "mt-0.5 flex flex-wrap items-center gap-1 text-[0.625rem] text-(--ui-text-tertiary)" },
      specs
        ? h("span", {
          "data-testid": "chip-specs",
          className: "rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px font-mono tabular-nums",
          title: "observed.specs, converted from MiB to GiB (no rounding)"
        }, specs)
        : null,
      cost
        ? h("span", {
          "data-testid": "chip-cost",
          "data-unpriced": unpriced ? "true" : "false",
          className: "rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px tabular-nums",
          title: unpriced
            ? "cost_per_day: james found no declared rate for this card"
            : "cost_per_day, as james reports it"
        }, cost)
        : null))
}

/**
 * The five action rows: a label, the one honest note, and a Configure button that opens the
 * action dialog. No command text and no Copy button live here: a command exists only once
 * the owner has supplied its inputs (OPS-46). The one state line at the bottom says what
 * james does not report — the panel does not pretend to watch an operation.
 */
function CommandPanel({ commands, onConfigure }) {
  return h("div", { "data-testid": "command-panel" },
    h("div", { style: { ...sectionLabel, margin: "18px 0 6px" } }, "Commands"),
    h("div", { style: { ...mutedText, marginBottom: 4 } },
      "Plan steps only: the page prepares text, it never runs a james verb."),
    commands.map((entry) => h("div", {
      key: entry.key,
      "data-testid": "command-" + entry.key,
      "data-verb": entry.verb,
      style: {
        display: "flex", alignItems: "center", gap: 8, padding: "6px 0",
        borderTop: "1px solid " + UI.stroke
      }
    },
      h("div", { style: { display: "flex", flexDirection: "column", gap: 1, minWidth: 0 } },
        h("span", { style: sectionLabel }, entry.label),
        entry.note
          ? h("span", { "data-testid": "command-note-" + entry.key, style: mutedText }, entry.note)
          : null),
      h("button", {
        type: "button",
        "data-testid": "configure-" + entry.key,
        "aria-label": "Configure the " + entry.label + " command",
        onClick: () => onConfigure(entry.key),
        style: {
          marginLeft: "auto", flexShrink: 0, borderRadius: 4, border: "1px solid " + UI.stroke,
          background: UI.chip, padding: "2px 9px", fontSize: 10.5, color: UI.text, cursor: "pointer"
        }
      }, "Configure"))),
    h("div", {
      "data-testid": "command-state-note",
      style: { ...mutedText, marginTop: 10 }
    }, commandModel.STATE_NOTE)
  )
}

/** A labelled action field: one text input, or a textarea for How/Reason. */
function ActionField({ label, testid, value, onChange, placeholder, readOnly, required, multiline }) {
  const shared = {
    "data-testid": testid,
    value,
    readOnly: Boolean(readOnly),
    placeholder: placeholder || "",
    "aria-label": label,
    onChange: readOnly ? undefined : (event) => onChange(event && event.target ? event.target.value : ""),
    style: {
      width: "100%", boxSizing: "border-box", borderRadius: 4, border: "1px solid " + UI.stroke,
      background: "transparent", color: UI.text, fontSize: 12, padding: "4px 6px",
      ...(multiline ? { minHeight: 52, resize: "vertical", fontFamily: "inherit" } : {}),
      ...(readOnly ? { ...mono, color: UI.tertiary } : {})
    }
  }
  return h("label", { style: { display: "flex", flexDirection: "column", gap: 2 } },
    h("span", { style: { ...sectionLabel, marginBottom: 1 } },
      label + (required ? " \u00b7 required" : "")),
    multiline ? h("textarea", shared) : h("input", { ...shared, type: "text" }))
}

/** What an SSH/Tunnel dialog starts with: the card's declared access, or empty fields. */
function actionPrefill(card, key) {
  if (key !== "ssh" && key !== "tunnel") return {}
  const declared = (card && card.declared) || {}
  const port = Number(declared.port)
  return {
    user: dialogModel.present(declared.login_user) ? String(declared.login_user) : "",
    port: Number.isFinite(port) && port > 0 ? String(declared.port) : "",
    key: dialogModel.present(declared.key_pointer) ? String(declared.key_pointer) : ""
  }
}

/**
 * The action sub-modal: collects the inputs one verb needs, previews the exact command and
 * copies it only when it is complete. It holds its own copied state, writes the clipboard
 * through the page's one `copyText` seam, and runs nothing. The card dialog owns Escape, so
 * this dialog registers no listener of its own.
 */
function ActionDialog({ show, actionKey, onClose }) {
  const card = (show && show.card) || {}
  const observed = card.observed || {}
  const [input, setInput] = useState(() => actionPrefill(card, actionKey))
  const [copyState, setCopyState] = useState({ done: false, ok: false })
  const entry = commandModel.build(show, actionKey, input)
  const edit = (field) => (value) => setInput((previous) => ({ ...previous, [field]: value }))
  const copy = () => {
    if (!entry.complete) return
    setCopyState({ done: true, ok: copyText(entry.command) })
  }
  const copyLabel = copyState.done ? (copyState.ok ? "Copied" : "Copy failed") : "Copy"
  const isBilled = actionKey === "start" || actionKey === "stop" || actionKey === "destroy"
  const isAccess = actionKey === "ssh" || actionKey === "tunnel"

  return h("div", {
    "data-testid": "action-backdrop",
    onClick: (event) => { if (event.target === event.currentTarget) onClose() },
    style: {
      position: "fixed", inset: 0, zIndex: 70, background: "rgba(0, 0, 0, 0.35)",
      display: "grid", placeItems: "center", padding: 16
    }
  },
  h("div", {
    "data-testid": "action-dialog",
    role: "dialog",
    "aria-modal": "true",
    "aria-label": entry.label + " command for " + dialogModel.shown(card.id),
    style: {
      width: "min(560px, 92vw)", maxHeight: "min(640px, 88vh)", display: "flex",
      flexDirection: "column", background: "var(--ui-bg-elevated)",
      border: "1px solid " + UI.stroke, borderRadius: 10,
      boxShadow: "0 20px 50px rgba(0, 0, 0, 0.4)", overflow: "hidden"
    }
  },
    h("div", {
      style: { display: "flex", alignItems: "center", gap: 8, padding: "10px 14px", borderBottom: "1px solid " + UI.stroke }
    },
      h("span", { "data-testid": "action-label", style: { fontSize: 13, fontWeight: 650, color: UI.text } }, entry.label),
      h("span", { "data-testid": "action-card-id", style: { ...mono, fontSize: 10.5, color: UI.quaternary } },
        dialogModel.shown(card.id)),
      h("button", {
        type: "button",
        "data-testid": "action-close",
        "aria-label": "close action",
        onClick: onClose,
        style: {
          marginLeft: "auto", display: "grid", placeItems: "center", width: 24, height: 24,
          borderRadius: 4, border: 0, background: "transparent", color: UI.tertiary, cursor: "pointer"
        }
      }, h(Codicon, { name: "close", size: "0.85rem" }))),

    h("div", {
      "data-testid": "action-body",
      style: { overflow: "auto", padding: "12px 14px 16px", display: "flex", flexDirection: "column", gap: 10 }
    },
      actionKey === "start"
        ? h(ActionField, { key: "how", label: "How", testid: "action-how", value: input.how || "",
          onChange: edit("how"), placeholder: "what should this machine do?", required: true, multiline: true })
        : null,
      (actionKey === "stop" || actionKey === "destroy")
        ? h(ActionField, { key: "reason", label: "Reason", testid: "action-reason", value: input.reason || "",
          onChange: edit("reason"), placeholder: "why is this allowed?", required: true, multiline: true })
        : null,

      isBilled
        ? h("div", { style: { display: "flex", gap: 8 } },
          h(ActionField, { key: "region", label: "Region", testid: "action-region", value: input.region || "",
            onChange: edit("region"), placeholder: "us-east-1, eu-west-1" }),
          h(ActionField, { key: "account", label: "Account", testid: "action-account", value: input.account || "",
            onChange: edit("account"), placeholder: "optional" }))
        : null,

      isAccess
        ? h(ActionField, { key: "address", label: "Address", testid: "action-address", readOnly: true,
          value: dialogModel.shown(observed.address) })
        : null,
      isAccess
        ? h("div", { style: { display: "flex", gap: 8 } },
          h(ActionField, { key: "user", label: "User", testid: "action-user", value: input.user || "",
            onChange: edit("user"), placeholder: "optional" }),
          h(ActionField, { key: "port", label: "Port", testid: "action-port", value: input.port || "",
            onChange: edit("port"), placeholder: "22" }))
        : null,
      isAccess
        ? h(ActionField, { key: "key", label: "Key", testid: "action-key", value: input.key || "",
          onChange: edit("key"), placeholder: "optional" })
        : null,

      actionKey === "tunnel"
        ? h(ActionField, { key: "local", label: "Local mapping", testid: "action-local", value: input.local || "",
          onChange: edit("local"), placeholder: "[BIND:]PORT:HOST:PORT", required: true })
        : null,
      actionKey === "tunnel"
        ? h(ActionField, { key: "remote", label: "Remote", testid: "action-remote", value: input.remote || "",
          onChange: edit("remote"), placeholder: "HOST:PORT (optional)" })
        : null,

      h("div", { style: { display: "flex", flexDirection: "column", gap: 3 } },
        h("span", { style: sectionLabel }, "Command"),
        h("div", {
          "data-testid": "action-preview",
          style: {
            ...mono, fontSize: 11.5, color: UI.text, background: UI.chip,
            border: "1px solid " + UI.stroke, borderRadius: 4, padding: "6px 8px",
            wordBreak: "break-all", whiteSpace: "pre-wrap"
          }
        }, entry.command)),

      entry.complete
        ? null
        : h("div", { "data-testid": "action-missing", style: mutedText }, entry.missing.join(" ")),
      h("div", { "data-testid": "action-note", style: mutedText }, entry.note),
      entry.apply
        ? h("div", { "data-testid": "action-apply", style: mutedText }, entry.apply)
        : null,

      h("div", { style: { display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 2 } },
        h("button", {
          type: "button",
          "data-testid": "action-cancel",
          onClick: onClose,
          style: {
            borderRadius: 4, border: "1px solid " + UI.stroke, background: "transparent",
            padding: "3px 10px", fontSize: 11, color: UI.text, cursor: "pointer"
          }
        }, "Cancel"),
        h("button", {
          type: "button",
          "data-testid": "action-copy",
          disabled: !entry.complete,
          "aria-label": "Copy the " + entry.label + " command",
          title: entry.complete ? "Copies this text; nothing runs." : entry.missing.join(" "),
          onClick: entry.complete ? copy : undefined,
          style: {
            borderRadius: 4, border: "1px solid " + UI.stroke, background: UI.chip,
            padding: "3px 10px", fontSize: 11,
            color: entry.complete ? UI.text : UI.quaternary,
            cursor: entry.complete ? "pointer" : "not-allowed"
          }
        }, copyLabel))))
  )
}

/**
 * The card dialog: one `GET /card/{id}` and nothing else. `dialog-body` is a flex row of two
 * panes: `dialog-main` on the left carries the card's own text (title, the description once,
 * the history pane — Activity as verb+date rows with the source behind a per-row expand,
 * beside the read-only Comments tab — and the body), and `dialog-meta` on
 * the right carries identity, Declared, Observed, Watch, findings and the command panel. Each
 * pane scrolls on its own. Every card string comes from `dialogModel` and every command text
 * from `commandModel`, so the dialog cannot invent either.
 */
function CardDialog({ ctx, id, onClose }) {
  const [detail, setDetail] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  // Which action's sub-modal is open, if any. The card dialog owns this one piece of state
  // so Escape can close the action dialog without closing the card. No command is ever
  // executed: `copyText` in the action dialog is the only effect a command can have.
  const [actionKey, setActionKey] = useState("")
  // View state for the history pane (OPS-51): which tab is showing and which Activity row is
  // expanded. Neither is a card fact and neither is ever sent anywhere.
  const [historyTab, setHistoryTab] = useState("activity")
  const [openRow, setOpenRow] = useState(-1)

  // One GET per (ctx, id). `alive` is false once this run is over, so a late answer for a
  // previous id — or one that lands after unmount — cannot touch the dialog.
  useEffect(() => {
    let alive = true
    setDetail(null)
    setError(null)
    setLoading(true)
    Promise.resolve(ctx.rest(core.cardPath(id)))
      .then((payload) => { if (alive) setDetail(payload || null) })
      .catch((problem) => { if (alive) setError(problem || new Error("Request failed")) })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [ctx, id])

  // Escape closes the action dialog first; only a second Escape closes the card. One
  // listener, so the card cannot close on the same keypress that closed the action dialog.
  useEffect(() => {
    if (typeof window === "undefined" || !window || !window.addEventListener) return undefined
    const onKey = (event) => {
      if (!dialogModel.isCloseKey(event.key)) return
      if (actionKey) { setActionKey(""); return }
      onClose()
    }
    window.addEventListener("keydown", onKey)
    return () => { window.removeEventListener("keydown", onKey) }
  }, [onClose, actionKey])

  const card = detail && detail.card ? detail.card : null
  const title = dialogModel.detailTitle(detail)
  const declared = dialogModel.declaredRows(card)
  const notes = dialogModel.notesText(card)
  const observed = dialogModel.observedRows(card)
  const changes = dialogModel.activityRows(card, new Date().toISOString())
  const findings = dialogModel.findingRows(detail && detail.findings)
  const tone = core.stateColor(title.state)
  const cost = core.dayCost(title.cost)
  const commands = commandModel.templates(detail)

  return h("div", {
    "data-testid": "dialog-backdrop",
    onClick: (event) => { if (event.target === event.currentTarget) onClose() },
    style: {
      position: "fixed", inset: 0, zIndex: 60, background: "rgba(0, 0, 0, 0.45)",
      display: "grid", placeItems: "center", padding: 24
    }
  },
    h("div", {
      "data-testid": "card-dialog",
      role: "dialog",
      "aria-modal": "true",
      "aria-label": "card",
      style: {
        width: "min(980px, 92vw)", height: "min(720px, 88vh)", display: "flex",
        flexDirection: "column", background: "var(--ui-bg-elevated)",
        border: "1px solid " + UI.stroke, borderRadius: 10,
        boxShadow: "0 24px 60px rgba(0, 0, 0, 0.35)", overflow: "hidden"
      }
    },

      // header band: the id, the adapter, the close button
      h("div", {
        style: {
          display: "flex", alignItems: "center", gap: 8, padding: "10px 14px",
          borderBottom: "1px solid " + UI.stroke
        }
      },
        h("span", {
          "data-testid": "dialog-id",
          style: { ...mono, fontSize: 11, color: UI.quaternary }
        }, id),
        h("span", {
          "data-testid": "dialog-adapter",
          style: { ...mono, fontSize: 10, color: UI.quaternary }
        }, title.adapter),
        h("button", {
          type: "button",
          "data-testid": "dialog-close",
          "aria-label": "close card",
          onClick: onClose,
          style: {
            marginLeft: "auto", display: "grid", placeItems: "center", width: 26, height: 26,
            borderRadius: 4, border: 0, background: "transparent", color: UI.tertiary,
            cursor: "pointer"
          }
        }, h(Codicon, { name: "close", size: "0.9rem" }))),

      // the two panes: the card's own text on the left, identity/facts/commands on the right
      h("div", {
        "data-testid": "dialog-body",
        style: { display: "flex", flex: 1, minWidth: 0, minHeight: 0 }
      },
        h("div", {
          "data-testid": "dialog-main",
          style: { flex: 1, minWidth: 0, overflow: "auto", padding: "22px 24px 36px" }
        },
          loading && !detail ? h("div", { "data-testid": "dialog-loading" }, h(Loader, null)) : null,

          error
            ? h("div", {
              "data-testid": "dialog-error",
              "data-code": core.errorCode(error)
            },
              h(ErrorState, {
                title: core.errorText(core.errorCode(error), core.errorMessage(error), core.errorFix(error)).title,
                message: core.errorMessage(error),
                description: core.errorFix(error)
              }),
              core.errorCode(error)
                ? h("div", { "data-testid": "dialog-error-code", style: { ...mutedText, marginTop: 6 } },
                  "code: " + core.errorCode(error))
                : null)
            : null,

          detail ? [
            h("div", {
              key: "title",
              style: { display: "flex", alignItems: "center", gap: 8, margin: "0 0 4px", flexWrap: "wrap" }
            },
              h("h2", {
                "data-testid": "dialog-title",
                style: { fontSize: 22, fontWeight: 650, lineHeight: 1.25, margin: 0 }
              }, title.name),
              title.state
                ? h("span", {
                  "data-testid": "dialog-state",
                  style: {
                    display: "inline-flex", alignItems: "center", gap: 5, borderRadius: 999,
                    background: UI.chip, padding: "2px 8px", fontSize: 10.5, fontWeight: 600,
                    color: tone
                  }
                },
                  h("span", {
                    style: { width: 6, height: 6, borderRadius: 999, display: "inline-block", background: tone }
                  }),
                  core.stateLabel(title.state))
                : null,
              cost
                ? h("span", {
                  "data-testid": "dialog-cost",
                  style: {
                    borderRadius: 999, background: UI.chip, padding: "2px 8px", fontSize: 10.5,
                    color: UI.tertiary, fontVariantNumeric: "tabular-nums"
                  }
                }, cost)
                : null),

            notes
              ? h("div", {
                key: "notes",
                "data-testid": "dialog-notes",
                style: { ...mutedText, marginTop: 6, whiteSpace: "pre-wrap" }
              }, notes)
              : null,

            h("div", { key: "history", "data-testid": "history-pane", style: { marginTop: 22 } },
              h("div", {
                "data-testid": "history-tabs",
                role: "tablist",
                "aria-label": "card history",
                style: {
                  display: "flex", alignItems: "center", gap: 2,
                  borderBottom: "1px solid " + UI.stroke
                }
              },
                h("button", {
                  type: "button",
                  role: "tab",
                  "data-testid": "tab-activity",
                  "aria-selected": historyTab === "activity" ? "true" : "false",
                  onClick: () => setHistoryTab("activity"),
                  style: {
                    background: "transparent", border: 0, marginBottom: -1, padding: "7px 9px",
                    borderBottom: "2px solid " + (historyTab === "activity" ? UI.text : "transparent"),
                    fontSize: 11, fontWeight: historyTab === "activity" ? 650 : 500,
                    letterSpacing: "0.02em", color: historyTab === "activity" ? UI.text : UI.quaternary,
                    cursor: "pointer"
                  }
                }, "Activity \u00b7 " + changes.length),
                h("button", {
                  type: "button",
                  role: "tab",
                  "data-testid": "tab-comments",
                  "aria-selected": "false",
                  "aria-disabled": "true",
                  disabled: true,
                  title: dialogModel.COMMENTS_NOTE,
                  style: {
                    background: "transparent", border: 0, marginBottom: -1, padding: "7px 9px",
                    borderBottom: "2px solid transparent", fontSize: 11, fontWeight: 500,
                    letterSpacing: "0.02em", color: UI.quaternary, cursor: "not-allowed"
                  }
                }, "Comments \u00b7 " + dialogModel.DASH),
                h("span", {
                  "data-testid": "history-help",
                  title: dialogModel.HISTORY_HELP,
                  "aria-label": "about this history pane",
                  role: "img",
                  style: {
                    marginLeft: "auto", display: "inline-flex", alignItems: "center",
                    color: UI.quaternary, cursor: "help"
                  }
                }, h(Codicon, { name: "question", size: "0.85rem" }))),

              historyTab === "activity"
                ? h("div", {
                  key: "log",
                  role: "tabpanel",
                  "aria-label": "activity",
                  "data-testid": "change-log",
                  style: { paddingTop: 2 }
                },
                  changes.length
                    ? changes.map((row, index) => h("div", { key: "row:" + index },
                      h("button", {
                        type: "button",
                        "data-testid": "change-row",
                        "aria-expanded": openRow === index ? "true" : "false",
                        onClick: () => setOpenRow(openRow === index ? -1 : index),
                        style: {
                          display: "grid", gridTemplateColumns: "minmax(0, 1fr) auto", gap: 10,
                          alignItems: "baseline", width: "100%", textAlign: "left",
                          padding: "6px 0", background: "transparent", cursor: "pointer",
                          border: 0, borderTop: "1px solid " + UI.stroke, color: UI.text
                        }
                      },
                        h("span", { style: { fontSize: 12, minWidth: 0, wordBreak: "break-word" } },
                          h("span", { "data-testid": "change-verb" }, row.lead + (row.fieldText ? " " : "")),
                          row.fieldText
                            ? h("span", {
                              "data-testid": "change-field",
                              style: { ...mono, fontSize: 11.5, color: UI.text }
                            }, row.fieldText)
                            : null),
                        h("span", {
                          "data-testid": "change-at",
                          title: row.when.title,
                          style: { ...mono, fontSize: 10.5, color: UI.quaternary, whiteSpace: "nowrap" }
                        }, row.when.text)),
                      openRow === index
                        ? h("div", {
                          "data-testid": "change-source",
                          style: {
                            ...mono, fontSize: 11, color: UI.tertiary, padding: "0 0 8px",
                            whiteSpace: "pre-wrap", wordBreak: "break-word", userSelect: "text"
                          }
                        }, dialogModel.sourceLine(row))
                        : null))
                    : h("div", { style: { ...mutedText, padding: "10px 0" } }, "no activity recorded"))
                : null,

              h("div", {
                "data-testid": "history-note",
                style: { ...mutedText, fontSize: 10.5, marginTop: 10 }
              }, dialogModel.COMMENTS_NOTE)),

            detail.body
              ? h("div", { key: "body" },
                h("div", { style: { ...sectionLabel, margin: "18px 0 6px" } },
                  detail.section ? "Body \u00b7 " + detail.section : "Body"),
                h("div", {
                  "data-testid": "dialog-body-text",
                  style: { ...mono, fontSize: 11.5, color: UI.text, whiteSpace: "pre-wrap", wordBreak: "break-word" }
                }, detail.body))
              : null
          ] : null),

        detail
          ? h("aside", {
            "data-testid": "dialog-meta",
            "aria-label": "card facts",
            style: {
              width: "min(22rem, 40%)", flexShrink: 0, borderLeft: "1px solid " + UI.stroke,
              overflow: "auto", padding: "16px 14px 24px", display: "flex",
              flexDirection: "column", gap: 12, minHeight: 0
            }
          },
            h("div", { "data-testid": "meta-id" },
              h("div", { style: sectionLabel }, "Id"),
              h("div", { style: { ...mono, fontSize: 12, color: UI.text, wordBreak: "break-all" } },
                dialogModel.shown(card && card.id))),
            h("div", { "data-testid": "meta-adapter" },
              h("div", { style: sectionLabel }, "Adapter"),
              h("div", { style: { ...mono, fontSize: 12, color: UI.text } },
                dialogModel.shown(card && card.adapter))),

            h("div", { "data-testid": "declared-rows", style: { display: "flex", flexDirection: "column", gap: 4 } },
              h("div", { style: sectionLabel }, "Declared"),
              declared.length
                ? declared.map((row) => h("div", {
                  key: row.key,
                  "data-testid": "declared-row",
                  "data-key": row.key,
                  style: { display: "grid", gridTemplateColumns: "86px minmax(0, 1fr)", gap: 8 }
                },
                  h("span", { style: sectionLabel }, row.label),
                  h("span", {
                    "data-testid": "declared-value",
                    style: { ...(row.key === "key_pointer" ? mono : {}), fontSize: 12, color: UI.text, wordBreak: "break-word" }
                  }, row.value)))
                : h("div", { style: mutedText }, "nothing declared")),

            h("div", { "data-testid": "observed-rows", style: { display: "flex", flexDirection: "column", gap: 4 } },
              h("div", { style: sectionLabel }, "Observed"),
              observed.map((row) => h("div", {
                key: row.key,
                "data-testid": "observed-row",
                "data-key": row.key,
                style: { display: "grid", gridTemplateColumns: "86px minmax(0, 1fr)", gap: 8 }
              },
                h("span", { style: sectionLabel }, row.label),
                h("span", {
                  "data-testid": "observed-value",
                  title: row.value === dialogModel.DASH ? undefined : row.value,
                  style: { ...mono, fontSize: 12, color: UI.text, wordBreak: "break-word" }
                }, row.value)))),

            h("div", { style: { display: "flex", flexDirection: "column", gap: 4 } },
              h("div", { style: sectionLabel }, "Watch"),
              h("div", {
                "data-testid": "dialog-watch",
                style: { fontSize: 12, color: UI.text }
              }, dialogModel.watchText(card))),

            h("div", { style: { display: "flex", flexDirection: "column", gap: 4 } },
              h("div", { style: sectionLabel }, "Findings"),
              findings.length
                ? findings.map((row, index) => h("div", {
                  key: row.code + ":" + index,
                  "data-testid": "detail-finding",
                  "data-code": row.code,
                  style: {
                    display: "flex", flexDirection: "column", gap: 2, padding: "5px 0",
                    borderTop: "1px solid " + UI.stroke
                  }
                },
                  h("div", { style: { display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" } },
                    h("span", { style: { ...mono, fontSize: 11, fontWeight: 600, color: UI.text } },
                      row.code || "finding"),
                    row.severity
                      ? h("span", {
                        style: { borderRadius: 999, background: UI.chip, padding: "0 6px", fontSize: 10, color: UI.tertiary }
                      }, row.severity)
                      : null,
                    row.field
                      ? h("span", { style: { ...mono, fontSize: 10.5, color: UI.quaternary } }, row.field)
                      : null),
                  row.message
                    ? h("div", { style: { fontSize: 11.5, color: UI.text } }, row.message)
                    : null,
                  row.fix ? h("div", { style: mutedText }, "fix: " + row.fix) : null))
                : h("div", { style: mutedText }, "none")),

            h(CommandPanel, {
              key: "commands",
              commands,
              onConfigure: (key) => setActionKey(key)
            }))
          : null),

      actionKey
        ? h(ActionDialog, {
          key: "action:" + actionKey,
          show: detail,
          actionKey,
          onClose: () => setActionKey("")
        })
        : null))
}

/**
 * The page's one and only clipboard seam: the action dialog's Copy button calls it, on a
 * click, with the text it previews. Returns whether the copy went through. (OPS-46 keeps
 * the copy control inside the action sub-modal; the seam is still one clipboard write.)
 */
function copyText(text) {
  try {
    if (typeof navigator !== "undefined") navigator.clipboard.writeText(text)
    return true
  } catch (failure) {
    return false
  }
}

/** The page: /status + /cards + /info, one nav state, no writes. */
function OpsPage({ ctx }) {
  const [nav, setNav] = useState(core.initialNav)
  const [status, setStatus] = useState(null)
  const [cards, setCards] = useState(null)
  const [info, setInfo] = useState(null)
  const [failure, setFailure] = useState(null)
  const [loading, setLoading] = useState(true)
  const [loadedAt, setLoadedAt] = useState(null)
  // One stable per-instance cell (no useRef in the import set): `alive` is false once the
  // page unmounts, so a late answer cannot set state on a dead component.
  const [life] = useState(() => ({ alive: true }))

  const dispatch = useCallback((action) => setNav((previous) => core.navReducer(previous, action)), [])

  // `load` is stable per ctx, which is what lets the mount effect name it once (deps [ctx]).
  const load = useCallback(() => {
    setLoading(true)
    return Promise.all([
      Promise.resolve(ctx.rest(core.statusPath)),
      Promise.resolve(ctx.rest(core.cardsPath))
    ])
      .then((answers) => {
        if (!life.alive) return
        const statusPayload = answers[0] || null
        setStatus(statusPayload)
        setCards(answers[1] && Array.isArray(answers[1].cards) ? answers[1].cards : null)
        setLoadedAt(Date.now())
        setFailure(null)
      })
      .catch((problem) => {
        if (!life.alive) return
        setFailure(problem || new Error("Request failed"))
      })
      .finally(() => {
        if (life.alive) setLoading(false)
      })
  }, [ctx, life])

  useEffect(() => {
    life.alive = true
    load()
    return () => { life.alive = false }
  }, [ctx, load])

  // The version line's only source. A failure hides the james version and leaves the chip
  // on the plugin's declared version — never a guessed backend version.
  useEffect(() => {
    let alive = true
    Promise.resolve(ctx.rest(core.infoPath))
      .then((payload) => { if (alive) setInfo(payload || null) })
      .catch(() => { if (alive) setInfo(null) })
    return () => { alive = false }
  }, [ctx])

  // Refetch on window focus once the data is older than the window. No timers.
  useEffect(() => {
    if (typeof window === "undefined" || !window || !window.addEventListener) return undefined
    const onFocus = () => { if (core.shouldRefetch(loadedAt, Date.now())) load() }
    window.addEventListener("focus", onFocus)
    return () => { window.removeEventListener("focus", onFocus) }
  }, [ctx, load, loadedAt])

  const total = core.totalOf(status)
  const counts = core.countRows(status)
  const adapters = core.adapterOptions(cards)
  const visible = cards ? core.filterCards(cards, { tab: nav.tab, ...nav.filters }) : []
  const error = status ? null : failure
  const refreshError = status ? failure : null

  const content = () => {
    if (error) {
      const code = core.errorCode(error)
      const text = core.errorText(code, core.errorMessage(error), core.errorFix(error))
      return h("div", { "data-testid": "page-error", "data-code": code },
        h(ErrorState, {
          title: text.title,
          message: core.errorMessage(error),
          description: text.description
        }),
        code
          ? h("div", { "data-testid": "page-error-code", style: { ...mutedText, marginTop: 6 } }, "code: " + code)
          : null)
    }
    if (loading && !status) return h("div", { "data-testid": "page-loading" }, h(Loader, null))
    if (!status || cards === null) return null
    if (cards.length === 0) {
      return h("div", { "data-testid": "empty-state" },
        h(EmptyState, { title: "No cards yet", description: core.EMPTY_TEXT }))
    }
    if (visible.length === 0) {
      return h("div", {
        "data-testid": "filter-empty",
        className: "flex items-center gap-2",
        style: mutedText
      },
        "No card matches the filters.",
        h("button", {
          type: "button",
          "data-testid": "filter-clear-inline",
          onClick: () => dispatch({ type: "clearFilters" }),
          className: "cursor-pointer border-0 bg-transparent text-xs underline"
        }, "Clear filters"))
    }
    return h("div", {
      "data-testid": "card-grid",
      style: {
        display: "grid",
        gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))",
        gap: 8,
        alignContent: "start"
      }
    }, visible.map((card) => h(Tile, {
      key: card.id || card.name,
      card,
      onSelect: (id) => dispatch({ type: "select", id })
    })))
  }

  return h("div", {
    "data-testid": "ops-page",
    "data-selected": nav.selected || "",
    className: "relative flex h-full min-h-0 flex-col"
  },
    h(HeaderBand, { info }),

    h("div", { className: "flex min-h-0 flex-1 flex-col gap-2 px-3 pb-2 pt-4" },
      h(CardsRow, { count: total, onRefresh: load }),
      h("div", { className: "flex flex-wrap items-center gap-2" },
        h(StatusChips, {
          rows: counts,
          total,
          tab: nav.tab,
          onPick: (tab) => dispatch({ type: "setTab", tab })
        }),
        h(FilterMenu, {
          adapters,
          filters: nav.filters,
          onAdapter: (value) => dispatch({ type: "setAdapter", value }),
          onClear: () => dispatch({ type: "clearFilters" })
        })),
      refreshError
        ? h("div", { "data-testid": "refresh-error", style: { fontSize: 11.5, color: "#d29922" } },
          "Refresh failed: " + core.errorMessage(refreshError))
        : null,
      h("div", { className: "flex min-h-0 flex-1 gap-3" },
        h("div", { className: "flex-1 min-w-0 overflow-auto" },
          content(),
          h(VersionFooter, { info })))),

    nav.selected
      ? h(CardDialog, { ctx, id: nav.selected, onClose: () => dispatch({ type: "close" }) })
      : null)
}

const plugin = {
  id: PLUGIN_ID,
  name: "Ops",
  description: "Cards for the cloud machines you keep, read from james --json: state, cost per day and what changed. Read-only.",
  register(ctx) {
    ctx.registerMany([
      {
        id: "page",
        area: ROUTES_AREA,
        data: { path: ROUTE },
        render: () => h(OpsPage, { ctx })
      },
      {
        id: "nav",
        area: SIDEBAR_NAV_AREA,
        order: 74,
        data: { path: ROUTE, label: "Ops", codicon: "server" }
      },
      {
        id: "open",
        area: PALETTE_AREA,
        data: {
          id: "ops.open",
          label: "Open Ops",
          keywords: ["ops", "cards", "instances", "ec2", "droplet"],
          run: () => host.navigate(ROUTE)
        }
      }
    ])
  }
}

export default plugin
