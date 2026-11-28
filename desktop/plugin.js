/*
 * ops — desktop page (plain ESM, loaded uncompiled by Hermes Desktop).
 *
 * One page for the cloud machines you keep: a header band with the title, the plugin version
 * and the reserved `Sync all` control, a Cards row with Refresh and the blue New instance
 * button, a notes banner holding the fleet estimate, the status chips with their tallies,
 * a funnel filter, and a grid of card tiles — one tile per machine, read-only.
 *
 * Everything comes from the read-only backend at /api/plugins/ops (dashboard/plugin_api.py):
 * `GET /cards` once on open, `GET /cards/{name}` when a tile opens. The page never
 * writes, the agent does, through `hermes ops`.
 *
 * Shape (S5 section 1):
 *   [ <server> Ops  v0.1.0                                          [Sync all v0.2.0] ]
 *   [ Cards 7                                              <refresh> [+ New instance] ]
 *   [ You don't run the cards ... fleet $3.38/day (estimate) | 1 unpriced   Got it     ]
 *   [ All 7 | Drafted 1 | Running 4 | Stopped 1 | Destroyed 1 ]   [funnel]
 *   [ tile ][ tile ][ tile ] ...
 *
 * The `core` section below is the pure half: no React, no SDK, no fetch, no DOM and no
 * clock (every `now` is a parameter). tests/ui/core.test.mjs cuts it out and pins it;
 * tests/test_desktop_assets.py guards the shape of this file. OPS-14 part B replaces
 * the placeholder plugin object at the bottom with the page components, and OPS-15 adds
 * the card dialog.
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
  MessageTextContent,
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
const VERSION = "0.0.0"

//: lifecycle order — the status chips render in this order
const STATES = ["drafted", "running", "stopped", "destroyed"]
//: attention order — the sort under `All`: what needs a look first
const ATTENTION = ["running", "stopped", "drafted", "destroyed"]

const STATE_COLOR = {
  running: "#3fb950",
  stopped: "#d29922",
  drafted: "#8b949e",
  destroyed: "#b85c5c"
}

/** A state's accent colour; anything unknown falls back to the drafted grey. */
function stateColor(state) {
  return STATE_COLOR[state] || "#8b949e"
}

/** "running" reads as "Running" on a chip; nothing at all reads as "Unknown". */
function stateLabel(state) {
  if (state === null || state === undefined || state === "") return "Unknown"
  const text = String(state)
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** Attention order, then name ascending; unknown states last. Returns a new array. */
function sortCards(cards) {
  const rank = new Map(ATTENTION.map((state, index) => [state, index]))
  const unknown = rank.size
  return (cards || []).slice().sort((left, right) => {
    const leftRank = rank.has(left.state) ? rank.get(left.state) : unknown
    const rightRank = rank.has(right.state) ? rank.get(right.state) : unknown
    if (leftRank !== rightRank) return leftRank - rightRank
    if (left.name < right.name) return -1
    if (left.name > right.name) return 1
    return 0
  })
}

/** {all, drafted, running, stopped, destroyed} for the chips: zeros kept. */
function tallies(cards) {
  const counted = { all: 0, drafted: 0, running: 0, stopped: 0, destroyed: 0 }
  for (const card of cards || []) {
    counted.all += 1
    if (STATES.indexOf(card.state) !== -1) counted[card.state] += 1
  }
  return counted
}

/** True when at least one product's observed tag differs from its declared tag. */
function hasMismatch(card) {
  return Boolean(card && Array.isArray(card.mismatch) && card.mismatch.length > 0)
}

/**
 * The visible cards: the tab (a state, or "all"/"" for every state) AND every other
 * active condition. Returns a new array; a missing `filters` filters nothing.
 */
function filterCards(cards, filters) {
  const options = filters || {}
  const tab = options.tab && options.tab !== "all" ? options.tab : ""
  const type = options.type || ""
  return (cards || []).filter((card) => {
    if (tab && card.state !== tab) return false
    if (type && card.type !== type) return false
    if (options.staleOnly && !card.stale) return false
    if (options.mismatchOnly && !hasMismatch(card)) return false
    if (options.throwawayOnly && card.keep !== "throwaway") return false
    return true
  })
}

/** How many filters are on (the dot on the funnel): the tab is not one of them. */
function activeFilterCount(filters) {
  const options = filters || {}
  let count = 0
  if (options.type) count += 1
  if (options.staleOnly) count += 1
  if (options.mismatchOnly) count += 1
  if (options.throwawayOnly) count += 1
  return count
}

/** "never", "just now", "42m", "3h", "2d" — coarse, for a chip. */
function formatAge(seconds) {
  if (seconds === null || seconds === undefined) return "never"
  const value = Number(seconds)
  if (!Number.isFinite(value)) return "never"
  if (value < 60) return "just now"
  if (value < 3600) return Math.floor(value / 60) + "m"
  if (value < 86400) return Math.floor(value / 3600) + "h"
  return Math.floor(value / 86400) + "d"
}

/** The observation chip: muted when fresh, amber when stale or never observed. */
function observedChip(card) {
  const current = card || {}
  const stamp = current.last_observed_at
  const age = current.observed_age_s
  if (!stamp || age === null || age === undefined) return { text: "never", tone: "warn" }
  if (current.stale) return { text: "STALE " + formatAge(age), tone: "warn" }
  const text = formatAge(age)
  return { text: text === "just now" ? "observed just now" : "observed " + text + " ago", tone: "muted" }
}

/** The $/day chip: "?" when the state has no stored rate, with a title saying why. */
function dollarChip(card) {
  const current = card || {}
  const value = current.dollars_per_day
  if (value === null || value === undefined) {
    return {
      text: "?",
      title: "No rate stored for this state. The agent writes rates with hermes ops set."
    }
  }
  const title = "Estimate from stored rates" +
    (current.rate_source ? " (source: " + current.rate_source + ")" : "")
  return { text: "$" + Number(value).toFixed(2) + "/day", title }
}

/**
 * Up to `max` mount chips: one per product (ascending), the observed tag when the
 * product was observed, else the declared one marked "(declared)". `more` is the rest.
 */
function mountChips(card, max = 2) {
  const rows = (card && card.mounts) || []
  const chosen = new Map()
  for (const row of rows) {
    if (!row || !row.product) continue
    if (row.source === "observed") chosen.set(row.product, row)
    else if (!chosen.has(row.product)) chosen.set(row.product, row)
  }
  const labels = Array.from(chosen.keys()).sort().map((product) => {
    const row = chosen.get(product)
    return product + "@" + row.build_tag + (row.source === "observed" ? "" : "(declared)")
  })
  return { shown: labels.slice(0, max), more: Math.max(0, labels.length - max) }
}

/** The keep marker: a pin for keep, a clock for throwaway, nothing for neither. */
function keepIcon(card) {
  if (!card) return null
  if (card.keep === "keep") return "pin"
  if (card.keep === "throwaway") return "clock"
  return null
}

/** The header band's fleet line: one part per fact that applies (S5 section 1). */
function fleetParts(summary) {
  const current = summary || {}
  const parts = [
    "fleet $" + Number(current.fleet_dollars_per_day || 0).toFixed(2) + "/day (estimate)"
  ]
  if (current.unpriced > 0) parts.push(current.unpriced + " unpriced")
  if (current.stale > 0) parts.push(current.stale + " stale")
  return parts
}

/** Everything one tile draws, derived from the list payload alone. */
function tileModel(card) {
  const state = card.state
  return {
    name: card.name,
    accountRegion: card.account + "/" + card.region,
    state,
    color: stateColor(state),
    type: card.type,
    keepIcon: keepIcon(card),
    purpose: card.purpose || "",
    dollar: dollarChip(card),
    mounts: mountChips(card),
    observed: observedChip(card),
    mismatch: hasMismatch(card),
    dimmed: state === "destroyed"
  }
}

/**
 * The reserved (disabled) controls, defined once (S5 section 4): enabling one later is
 * a one-line change tied to the requirement it serves. Frozen: nothing may add to it
 * by accident.
 */
const RESERVED = Object.freeze({
  header: Object.freeze([
    Object.freeze({ id: "sync-all", label: "Sync all", icon: "sync", requirement: "R6", where: "header" })
  ]),
  dialog: Object.freeze([
    Object.freeze({ id: "sync", label: "Sync", icon: "sync", requirement: "R6" }),
    Object.freeze({ id: "check", label: "Check", icon: "pulse", requirement: "R11" }),
    Object.freeze({ id: "ssh", label: "SSH", icon: "terminal", requirement: "R14" }),
    Object.freeze({ id: "tunnel", label: "Tunnel", icon: "plug", requirement: "R14" }),
    Object.freeze({ id: "start", label: "Start", icon: "play", requirement: "R15" }),
    Object.freeze({ id: "stop", label: "Stop", icon: "debug-stop", requirement: "R15" })
  ])
})

const RESERVED_TOOLTIP = "Available in v0.2.0"
const RESERVED_BADGE = "v0.2.0"

/** S5 section 1: the sentence the page shows when the store holds no card. */
const EMPTY_TEXT = "No cards yet. The agent creates them with `hermes ops add <name>" +
  " --type ec2|droplet --account <profile> --region <region>` (skill: using-ops)."

//: refetch on focus once the data is older than this (S5 section 5); no timers
const STALE_REFETCH_MS = 30000

/** Whether a focus refetch is due: never loaded, or loaded more than `afterMs` ago. */
function shouldRefetch(loadedAtMs, nowMs, afterMs = STALE_REFETCH_MS) {
  if (loadedAtMs === null || loadedAtMs === undefined) return true
  return nowMs - loadedAtMs > afterMs
}

const initialNav = Object.freeze({
  tab: "all",
  filters: Object.freeze({ type: "", staleOnly: false, mismatchOnly: false, throwawayOnly: false }),
  selected: null
})

const NAV_KEYS = ["staleOnly", "mismatchOnly", "throwawayOnly"]
const FILTER_TYPES = ["", "ec2", "droplet"]

/** The page's nav state: tab, funnel filters and the open card. Never mutates. */
function navReducer(state, action) {
  const current = state || initialNav
  const next = action || {}
  switch (next.type) {
    case "setTab":
      if (["all"].concat(STATES).indexOf(next.tab) === -1) return state
      return { ...current, tab: next.tab }
    case "setType":
      if (FILTER_TYPES.indexOf(next.value) === -1) return state
      return { ...current, filters: { ...current.filters, type: next.value } }
    case "toggle":
      if (NAV_KEYS.indexOf(next.key) === -1) return state
      return { ...current, filters: { ...current.filters, [next.key]: !current.filters[next.key] } }
    case "clearFilters":
      return {
        ...current,
        filters: { type: "", staleOnly: false, mismatchOnly: false, throwawayOnly: false }
      }
    case "select":
      return { ...current, selected: next.name }
    case "close":
      return { ...current, selected: null }
    default:
      return state
  }
}

/** Whatever the host threw, as a sentence: its message, a plain string, or a fallback. */
function errorMessage(error) {
  if (error && typeof error.message === "string") return error.message
  if (typeof error === "string") return error
  return "Request failed"
}

const cardsPath = "/cards"

/** `/cards/{name}`, the name encoded so a slash or a space cannot rewrite the route. */
function cardPath(name) {
  return "/cards/" + encodeURIComponent(name)
}

export const core = {
  ROUTE,
  PLUGIN_ID,
  VERSION,
  STATES,
  ATTENTION,
  STATE_COLOR,
  stateColor,
  stateLabel,
  sortCards,
  tallies,
  filterCards,
  activeFilterCount,
  formatAge,
  observedChip,
  dollarChip,
  mountChips,
  hasMismatch,
  keepIcon,
  fleetParts,
  tileModel,
  RESERVED,
  RESERVED_TOOLTIP,
  RESERVED_BADGE,
  EMPTY_TEXT,
  STALE_REFETCH_MS,
  shouldRefetch,
  initialNav,
  navReducer,
  errorMessage,
  cardsPath,
  cardPath
}
// ===== end core =====

// ===== dialog model (pure, exported for tests) =====
/* The card dialog's pure half (S5 section 3): every string the dialog shows, derived from
 * one `GET /cards/{name}` payload. Self-contained like the core above — no React, no SDK,
 * no fetch, no DOM, no clock (`now` is a parameter) — and the `dialogModel` export is its
 * last statement, so tests/ui/dialog.test.mjs can cut it out and pin it. */

const DASH = "-"

/** The empty sentence of each section (S5 section 3): notes names the command to fill it. */
const EMPTY = {
  notes: (name) => "No notes yet. The agent adds them with `hermes ops set " + name + " --notes ...`.",
  mounts: "No product recorded on this card.",
  activity: "No activity yet.",
  actions: "Planned for v0.2.0. These do nothing yet."
}

/** A read-only page's "-": null, undefined and "" all read as the same empty. */
function shown(value) {
  if (value === null || value === undefined || value === "") return DASH
  return String(value)
}

/** "running" reads as "Running", the same capitals the page's chips use. */
function capitalised(state) {
  if (state === null || state === undefined || state === "") return "Unknown"
  const text = String(state)
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** "just now", "12m ago", "3h ago", "2d ago"; a missing or unusable stamp reads "-". */
function relativeTime(iso, nowMs) {
  if (iso === null || iso === undefined || iso === "") return DASH
  const parsed = Date.parse(iso)
  if (!Number.isFinite(parsed)) return DASH
  const seconds = Math.floor((nowMs - parsed) / 1000)
  if (seconds < 60) return "just now"
  if (seconds < 3600) return Math.floor(seconds / 60) + "m ago"
  if (seconds < 86400) return Math.floor(seconds / 3600) + "h ago"
  return Math.floor(seconds / 86400) + "d ago"
}

/** Observed before declared when one product has both rows. */
function sourceRank(source) {
  return source === "observed" ? 0 : 1
}

/** One row per mount: product ascending, then source; a mismatch row carries both tags. */
function mountRows(card) {
  const current = card || {}
  const mounts = Array.isArray(current.mounts) ? current.mounts.slice() : []
  const flags = Array.isArray(current.mismatch) ? current.mismatch : []
  const flagOf = new Map(flags
    .filter((flag) => flag && flag.product)
    .map((flag) => [flag.product, flag]))
  mounts.sort((left, right) => {
    if (left.product < right.product) return -1
    if (left.product > right.product) return 1
    return sourceRank(left.source) - sourceRank(right.source)
  })
  return mounts.map((row) => {
    const flag = flagOf.get(row.product) || null
    return {
      product: row.product,
      build_tag: row.build_tag,
      source: row.source,
      seen_at: row.seen_at,
      mismatch: Boolean(flag),
      tags: flag ? "observed " + flag.observed + " != declared " + flag.declared : ""
    }
  })
}

/** The activity rows, in the order the API sent them (newest first). */
function logRows(log, nowMs) {
  const rows = Array.isArray(log) ? log : []
  return rows.map((row) => ({
    id: row.id,
    when: relativeTime(row.at, nowMs),
    at: row.at,
    kind: row.kind,
    actor: row.actor,
    text: shown(row.field) + ": " + shown(row.old) + " -> " + shown(row.new),
    note: row.note || ""
  }))
}

/** The line under the activity list when the API holds more rows than it sent. */
function logFooter(name, shownCount, total) {
  if (total === null || total === undefined || total <= shownCount) return ""
  return "Showing the latest " + shownCount + " of " + total + ". Read the rest with: " +
    "hermes ops log " + name + " --limit " + total
}

/** "$1.20/day"; "?" when the state has no stored rate. */
function money(value) {
  if (value === null || value === undefined) return "?"
  return "$" + Number(value).toFixed(2) + "/day"
}

/** "4", "8192 MB", "40 GB": the number rows of the rail, with their unit. */
function measured(value, unit) {
  if (value === null || value === undefined || value === "") return DASH
  return String(value) + (unit ? " " + unit : "")
}

/** "user:port"; "-" only when neither side of the login is known. */
function loginText(card) {
  const noUser = card.login_user === null || card.login_user === undefined
  const noPort = card.ssh_port === null || card.ssh_port === undefined
  if (noUser && noPort) return DASH
  return (card.login_user || DASH) + ":" + (noPort ? DASH : card.ssh_port)
}

/** Both stored rates and their source, or "-" when the card has neither. */
function ratesText(card) {
  const noRunning = card.running_rate === null || card.running_rate === undefined
  const noStopped = card.stopped_rate === null || card.stopped_rate === undefined
  if (noRunning && noStopped) return DASH
  const source = card.rate_source ? " (" + card.rate_source + ")" : ""
  return money(card.running_rate) + " running \u00b7 " + money(card.stopped_rate) +
    " stopped" + source
}

/** "1 · d-1 · started <iso>"; "0" when the card never had an incarnation. */
function incarnationText(incarnations) {
  const rows = Array.isArray(incarnations) ? incarnations : []
  if (rows.length === 0) return "0"
  const open = rows.filter((row) => row && (row.ended_at === null || row.ended_at === undefined))
  const current = open.length ? shown(open[open.length - 1].provider_id) : "none open"
  const last = rows[rows.length - 1] || {}
  return rows.length + " \u00b7 " + current + " \u00b7 started " + shown(last.started_at)
}

/**
 * The metadata rail in S5 section 3's order. `title` is the raw ISO behind a relative time
 * (the tooltip); every other row has "".
 */
function factRows(detail, nowMs) {
  const payload = detail || {}
  const card = payload.card || {}
  return [
    { key: "state", label: "State", value: capitalised(card.state), title: "" },
    { key: "type", label: "Type", value: shown(card.type), title: "" },
    { key: "account", label: "Account", value: shown(card.account), title: "" },
    { key: "region", label: "Region", value: shown(card.region), title: "" },
    { key: "size_slug", label: "Size", value: shown(card.size_slug), title: "" },
    { key: "cpu_count", label: "CPU", value: measured(card.cpu_count, ""), title: "" },
    { key: "ram_mb", label: "RAM", value: measured(card.ram_mb, "MB"), title: "" },
    {
      key: "storage_gb", label: "Storage (provisioned)",
      value: measured(card.storage_gb, "GB"), title: ""
    },
    { key: "disk_used_gb", label: "Disk used", value: measured(card.disk_used_gb, "GB"), title: "" },
    { key: "address", label: "Address", value: shown(card.address), title: "" },
    { key: "route", label: "Route", value: shown(card.route), title: "" },
    { key: "login", label: "Login", value: loginText(card), title: "" },
    { key: "key_pointer", label: "Key pointer", value: shown(card.key_pointer), title: "" },
    { key: "keep", label: "Keep", value: shown(card.keep), title: "" },
    { key: "rates", label: "Rates", value: ratesText(card), title: "" },
    { key: "dollars", label: "$/day now", value: money(card.dollars_per_day), title: "" },
    {
      key: "observed", label: "Last observed", value: shown(card.observed_text),
      title: card.last_observed_at || ""
    },
    { key: "how", label: "How observed", value: shown(card.last_observed_how), title: "" },
    {
      key: "incarnations", label: "Incarnations",
      value: incarnationText(payload.incarnations), title: ""
    },
    {
      key: "created", label: "Created", value: relativeTime(card.created_at, nowMs),
      title: card.created_at || ""
    },
    {
      key: "updated", label: "Updated", value: relativeTime(card.updated_at, nowMs),
      title: card.updated_at || ""
    }
  ]
}

/** The dialog's header name/type and its title row. */
function dialogTitle(detail) {
  const card = (detail && detail.card) || {}
  return {
    name: shown(card.name),
    state: card.state,
    type: shown(card.type),
    purpose: card.purpose || ""
  }
}

/** Escape closes the dialog; nothing else does (S5 section 3). */
function isCloseKey(key) {
  return key === "Escape"
}

/** The notes banner (S5 section 1): what the owner needs to know before reading the page. */
const BANNER_TEXT = "You don't run the cards. The agent does: it creates and updates them with" +
  " `hermes ops` (skill: using-ops), and this page only shows what it recorded. Drafted: planned," +
  " not seen yet. Running and Stopped: as last observed. Destroyed: kept for history. Costs are" +
  " estimates from the stored rates."

/** The New instance dialog (S5 section 3b): it teaches the command, it creates nothing. */
const NEW_INSTANCE = {
  title: "New instance",
  intro: "The page does not create cards. Ask the agent, or run this in a terminal:",
  command: "hermes ops add <name> --type ec2|droplet --account <profile> --region <region>" +
    " [--purpose \"<text>\"]",
  hint: "The agent knows this from the using-ops skill. Afterwards `hermes ops observe` records" +
    " what the cloud shows."
}

/** The version chip after the title: `v` + the plugin version. */
function versionLabel(version) {
  return "v" + version
}

export const dialogModel = {
  DASH,
  EMPTY,
  relativeTime,
  mountRows,
  logRows,
  logFooter,
  factRows,
  dialogTitle,
  isCloseKey,
  BANNER_TEXT,
  NEW_INSTANCE,
  versionLabel
}
// ===== end dialog model =====

/*
 * The page (OPS-14 part B): header band, one tab strip, the status chips with their tallies,
 * the funnel filter, the tile grid, the empty/error/loading frames and the refresh rules.
 * OPS-15 replaces CardDialog; everything else here is final for v0.1.0.
 *
 * Layout-critical values are INLINE (the app serves a precompiled stylesheet); colours read
 * the app CSS variables with the same fallbacks the product page uses; class strings are the
 * ones that already render correctly in the desktop app.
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
/** A section heading inside the card dialog: small, quiet, upper-cased. */
const sectionLabel = {
  fontSize: 10,
  fontWeight: 600,
  textTransform: "uppercase",
  letterSpacing: "0.04em",
  color: UI.quaternary
}

/** What the error frame tells an owner whose plugin just changed (S5 section 5). */
const RESTART_HINT = "If this page was just updated, quit and reopen Hermes:" +
  " the plugin API is read at startup."

/**
 * The page header band (S5 section 1): title, the plugin version chip, reserved `Sync all`.
 * Contributed to WORKSPACE_PAGE_HEADER_AREA so it rides the app's own header row, which is
 * small and clips text: nothing long lives here (the fleet cost is in the notes banner).
 */
function HeaderBand() {
  return h(Contribute, { area: WORKSPACE_PAGE_HEADER_AREA, id: "ops:header" },
    h("div", { "data-testid": "header-band", className: "flex items-center gap-3" },
      h(Codicon, { name: "server", size: "0.95rem" }),
      h("span", { "data-testid": "header-title", className: "text-xs font-semibold" }, "Ops"),
      h("span", {
        "data-testid": "version-chip",
        style: {
          borderRadius: 999, background: UI.chip, padding: "1px 7px", fontSize: 10.5,
          color: UI.quaternary, whiteSpace: "nowrap"
        }
      }, dialogModel.versionLabel(core.VERSION)),
      h("span", { className: "ml-auto flex items-center gap-2" },
        h(ReservedButton, { item: core.RESERVED.header[0] }))))
}

/**
 * The Cards row (S5 section 1): the tab strip on the left; at the right end Refresh, then the
 * blue New instance button, like the kanban board's New task.
 */
function CardsRow({ count, onRefresh, onNew }) {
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
        title: "Refresh",
        className: "gap-1 text-xs",
        onClick: onRefresh
      }, h(Codicon, { name: "refresh", size: "0.8rem" })),
      h(Button, {
        size: "sm",
        variant: "default",
        "data-testid": "new-instance",
        className: "gap-1.5",
        onClick: onNew
      }, h(Codicon, { name: "add", size: "0.8rem" }),
      h("span", { className: "whitespace-nowrap" }, dialogModel.NEW_INSTANCE.title))))
}

/**
 * The notes banner (S5 section 1): like the kanban board's "You don't run the cards" note.
 * It holds the fleet cost line; `Got it` hides it for the open session (no storage).
 */
function NotesBanner({ payload, onDismiss }) {
  const parts = payload && payload.summary ? core.fleetParts(payload.summary) : null
  return h("div", {
    "data-testid": "notes-banner",
    style: {
      borderRadius: 8, background: UI.chip, padding: "12px 16px", fontSize: 12.5,
      lineHeight: 1.55, color: UI.text
    }
  },
    h("div", { "data-testid": "notes-text" }, dialogModel.BANNER_TEXT),
    parts
      ? h("div", {
        "data-testid": "fleet-summary",
        "data-parts": parts.join(" | "),
        style: { marginTop: 6, fontWeight: 600, fontVariantNumeric: "tabular-nums" }
      }, parts.join("  |  "))
      : null,
    h("button", {
      type: "button",
      "data-testid": "banner-dismiss",
      onClick: onDismiss,
      style: {
        marginTop: 6, padding: 0, border: 0, background: "transparent", cursor: "pointer",
        color: UI.tertiary, fontSize: 12.5, textDecoration: "underline"
      }
    }, "Got it"))
}

/**
 * A reserved control (S5 section 4): disabled, badged, tooltipped and inert — no handler of
 * any kind, so nothing can fire from it. OPS-15 reuses it inside the card dialog.
 */
function ReservedButton({ item }) {
  const entry = item || {}
  return h("button", {
    type: "button",
    disabled: true,
    "aria-disabled": "true",
    title: core.RESERVED_TOOLTIP,
    "data-testid": "reserved-control",
    "data-id": entry.id,
    "data-requirement": entry.requirement,
    className: "inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs",
    style: {
      cursor: "not-allowed",
      opacity: 0.6,
      border: "1px dashed var(--ui-stroke-tertiary, var(--border))",
      background: "transparent",
      color: UI.tertiary
    }
  },
    h(Codicon, { name: entry.icon, size: "0.8rem" }),
    h("span", { className: "whitespace-nowrap" }, entry.label || ""),
    h("span", {
      "data-testid": "reserved-badge",
      className: "rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px text-[0.625rem]",
      style: { color: UI.quaternary }
    }, core.RESERVED_BADGE))
}

/**
 * The one-tab strip (S5 section 1): a bare strip like the product page's focus bar — label on
 * the page background, the active label brighter with a 2px underline under the LABEL only,
 * the count quiet and un-underlined, gone at zero. It holds `Cards` alone; later views slot in.
 */
function TabStrip({ count }) {
  return h("span", { "data-testid": "tab-strip", role: "group", "aria-label": "views", style: STRIP },
    h("button", {
      type: "button",
      "data-testid": "view-tab",
      "data-view": "cards",
      "data-count": count,
      "aria-pressed": true,
      className: "flex shrink-0 cursor-default items-baseline gap-1.5 border-0 bg-transparent " +
        "px-0 pb-2 text-[0.8125rem] leading-none text-foreground"
    },
      h("span", {
        className: "whitespace-nowrap",
        style: { fontWeight: 600, paddingBottom: 5, borderBottom: "2px solid " + UI.quaternary }
      }, "Cards"),
      count > 0
        ? h("span", {
          "data-testid": "view-count",
          "data-view": "cards",
          "data-count": String(count),
          style: { fontSize: 10.5, color: UI.quaternary, fontVariantNumeric: "tabular-nums" }
        }, String(count))
        : null))
}

/**
 * The boxed status chips (S5 section 1): `All` plus one per state in lifecycle order, each with
 * its count from the whole payload — never from the filtered view. A zero-count state chip
 * stays visible and muted.
 */
function StatusChips({ counts, tab, onPick }) {
  const total = counts && Number.isFinite(Number(counts.all)) ? Number(counts.all) : 0
  const allChip = h("button", {
    key: "all",
    type: "button",
    "data-testid": "status-tab",
    "data-tab": "all",
    "data-count": total,
    "aria-pressed": tab === "all",
    onClick: () => onPick("all"),
    className: chip(tab === "all")
  }, h("span", { className: "whitespace-nowrap" }, "All \u00b7 " + total))

  const stateChips = core.STATES.map((state) => {
    const count = Number((counts && counts[state]) || 0)
    return h("button", {
      key: state,
      type: "button",
      "data-testid": "status-tab",
      "data-tab": state,
      "data-count": count,
      "aria-pressed": tab === state,
      onClick: () => onPick(state),
      title: core.stateLabel(state),
      className: chip(tab === state),
      style: count === 0 ? { opacity: 0.55 } : undefined
    }, h("span", { className: "whitespace-nowrap" }, core.stateLabel(state) + " \u00b7 " + count))
  })

  return h("span", { className: TRACK, role: "group", "aria-label": "states", style: trackStyle },
    [allChip].concat(stateChips))
}

/**
 * The funnel (S5 section 1): Type (ec2, droplet) and the three conditions. Picking the active
 * type again clears it; the dot on the icon shows that at least one filter is on.
 */
function FilterMenu({ filters, onType, onToggle, onClear }) {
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
        "type"),
      ["ec2", "droplet"].map((value) => {
        const active = filters.type === value
        return h(DropdownMenuItem, {
          key: value,
          "data-testid": "filter-type",
          "data-value": value,
          "data-active": active ? "1" : "0",
          onClick: () => onType(active ? "" : value),
          className: cn("flex items-center gap-2 cursor-pointer text-xs py-1.5", active && "font-semibold")
        },
          h("span", { className: "flex-1" }, value),
          active ? h(Codicon, { name: "check", size: "0.8rem" }) : null)
      }),

      h(DropdownMenuSeparator, null),

      [["staleOnly", "Stale only"], ["mismatchOnly", "Mismatch only"],
        ["throwawayOnly", "Throwaway only"]].map(([key, label]) => {
        const active = Boolean(filters[key])
        return h(DropdownMenuItem, {
          key,
          "data-testid": "filter-toggle",
          "data-key": key,
          "data-active": active ? "1" : "0",
          onClick: () => onToggle(key),
          className: "flex items-center gap-2 cursor-pointer text-xs py-1.5"
        },
          h("span", { className: "flex-1" }, label),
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
 * One machine (S5 section 2): a single button, accent border in the state colour, dimmed when
 * destroyed. Everything inside comes from core.tileModel, so the tile cannot invent a fact.
 */
function Tile({ card, onSelect }) {
  const model = core.tileModel(card)
  return h("button", {
    type: "button",
    "data-testid": "card-tile",
    "data-name": model.name,
    "data-state": model.state || "",
    onClick: () => onSelect(model.name),
    className: cn(
      "group relative flex w-full cursor-pointer flex-col gap-1.5 rounded-md border",
      "border-(--ui-stroke-tertiary) border-l-2 bg-(--ui-bg-elevated) p-2.5 text-left",
      "transition-colors hover:bg-primary/[0.06]"
    ),
    style: { borderLeftColor: model.color, opacity: model.dimmed ? 0.55 : 1 }
  },
    h("div", { className: "flex items-center gap-2" },
      h("span", {
        "data-testid": "tile-account-region",
        className: "font-mono text-[10px] text-(--ui-text-quaternary)"
      }, model.accountRegion),
      h("span", {
        "data-testid": "tile-state",
        className: "inline-flex items-center gap-1 rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px " +
          "text-[0.625rem] font-medium",
        style: { color: model.color }
      },
        h("span", {
          style: { width: 6, height: 6, borderRadius: 999, background: model.color, display: "inline-block" }
        }),
        core.stateLabel(model.state)),
      h("span", {
        "data-testid": "tile-type",
        className: "rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px text-[0.625rem] " +
          "text-(--ui-text-tertiary)"
      }, model.type),
      model.keepIcon
        ? h("span", {
          "data-testid": "tile-keep",
          "data-icon": model.keepIcon,
          className: "ml-auto",
          style: { color: UI.quaternary, lineHeight: 0 }
        }, h(Codicon, { name: model.keepIcon, size: "0.75rem" }))
        : null),

    h("div", { "data-testid": "tile-name", className: "line-clamp-1 text-xs font-semibold leading-snug" },
      model.name),

    model.purpose
      ? h("div", {
        "data-testid": "tile-purpose",
        className: "line-clamp-1 text-[11px] leading-snug text-(--ui-text-tertiary)"
      }, model.purpose)
      : null,

    h("div", { className: "mt-0.5 flex flex-wrap items-center gap-1 text-[0.625rem] text-(--ui-text-tertiary)" },
      h("span", {
        "data-testid": "chip-dollar",
        className: "rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px tabular-nums",
        title: model.dollar.title
      }, model.dollar.text),
      model.mounts.shown.map((label) => h("span", {
        key: label,
        "data-testid": "chip-mount",
        className: "rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px",
        style: mono
      }, label)),
      model.mounts.more > 0
        ? h("span", {
          "data-testid": "chip-more",
          className: "rounded-full bg-(--ui-bg-quaternary) px-1.5 py-px tabular-nums"
        }, "+" + model.mounts.more)
        : null,
      h("span", {
        "data-testid": "chip-observed",
        "data-tone": model.observed.tone,
        style: { color: model.observed.tone === "warn" ? "#d29922" : UI.quaternary }
      }, model.observed.text),
      model.mismatch
        ? h("span", { "data-testid": "chip-mismatch", style: { color: "#f85149", fontWeight: 600 } },
          "MISMATCH")
        : null))
}

/**
 * The card dialog (S5 section 3): the card on the left — title, notes, mounts, activity —
 * and its facts, edit command and the reserved v0.2.0 actions on the right, read-only. It
 * reads ONE `GET /cards/{name}`; the Copy button is the only other side effect.
 *
 * Geometry follows the product page's DocModal; every string comes from `dialogModel`
 * above, so the dialog cannot invent a fact.
 */
function CardDialog({ ctx, name, onClose }) {
  const [detail, setDetail] = useState(null)
  const [error, setError] = useState("")
  const [loading, setLoading] = useState(true)
  const [copied, setCopied] = useState(false)
  const command = (detail && detail.command) || ""

  // One GET per (ctx, name). `alive` is false once this run is over, so a late answer for
  // a previous name — or one that lands after unmount — cannot touch the dialog.
  useEffect(() => {
    let alive = true
    setDetail(null)
    setError("")
    setLoading(true)
    Promise.resolve(ctx.rest(core.cardPath(name)))
      .then((payload) => {
        if (!alive) return
        setDetail(payload || null)
      })
      .catch((problem) => {
        if (!alive) return
        setError(core.errorMessage(problem))
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => { alive = false }
  }, [ctx, name])

  // Escape closes it (S5 section 3); the listener leaves with the component.
  useEffect(() => {
    if (typeof window === "undefined" || !window || !window.addEventListener) return undefined
    const onKey = (event) => { if (dialogModel.isCloseKey(event.key)) onClose() }
    window.addEventListener("keydown", onKey)
    return () => { window.removeEventListener("keydown", onKey) }
  }, [onClose])

  // The clipboard write lives in the one shared copyText (S5 sections 3 and 3b).
  const copy = () => {
    setCopied(copyText(command))
  }

  const nowMs = Date.now()
  const title = detail ? dialogModel.dialogTitle(detail) : null
  const facts = detail ? dialogModel.factRows(detail, nowMs) : []
  const mounts = detail ? dialogModel.mountRows(detail.card) : []
  const activity = detail ? dialogModel.logRows(detail.log, nowMs) : []
  const footer = detail ? dialogModel.logFooter(name, activity.length, detail.log_total) : ""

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
        width: "min(1180px, 92vw)", height: "min(780px, 88vh)", display: "flex",
        flexDirection: "column", background: "var(--ui-bg-elevated)",
        border: "1px solid " + UI.stroke, borderRadius: 10,
        boxShadow: "0 24px 60px rgba(0, 0, 0, 0.35)", overflow: "hidden"
      }
    },

      // header band: the mono name, the type, the close button
      h("div", {
        style: {
          display: "flex", alignItems: "center", gap: 8, padding: "10px 14px",
          borderBottom: "1px solid " + UI.stroke
        }
      },
        h("span", {
          "data-testid": "dialog-name",
          style: { ...mono, fontSize: 11, color: UI.quaternary }
        }, name),
        h("span", {
          "data-testid": "dialog-type",
          style: { ...mono, fontSize: 10, color: UI.quaternary }
        }, title ? title.type : ""),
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

      h("div", { style: { display: "flex", minHeight: 0, flex: 1 } },
        h("div", {
          "data-testid": "dialog-body",
          style: { flex: 1, minWidth: 0, overflow: "auto", padding: "22px 30px 36px" }
        },
          loading && !detail ? h("div", { "data-testid": "dialog-loading" }, h(Loader, null)) : null,

          error
            ? h("div", { "data-testid": "dialog-error" },
              h(ErrorState, {
                title: "The card could not be loaded",
                message: error,
                description: RESTART_HINT
              }))
            : null,

          detail ? [
            h("div", {
              key: "title",
              style: { display: "flex", alignItems: "center", gap: 8, margin: "0 0 4px" }
            },
              h("h2", {
                "data-testid": "dialog-title",
                style: { fontSize: 22, fontWeight: 650, lineHeight: 1.25, margin: 0 }
              }, title.name),
              h("span", {
                "data-testid": "dialog-state",
                style: {
                  display: "inline-flex", alignItems: "center", gap: 5, borderRadius: 999,
                  background: UI.chip, padding: "2px 8px", fontSize: 10.5, fontWeight: 600,
                  color: core.stateColor(title.state)
                }
              },
                h("span", {
                  style: {
                    width: 6, height: 6, borderRadius: 999, display: "inline-block",
                    background: core.stateColor(title.state)
                  }
                }),
                core.stateLabel(title.state))),

            title.purpose
              ? h("div", { key: "purpose", "data-testid": "dialog-purpose", style: mutedText },
                title.purpose)
              : null,

            h("div", { key: "notes-label", style: { ...sectionLabel, margin: "16px 0 6px" } }, "Notes"),
            h("div", { key: "notes", "data-testid": "dialog-notes" },
              detail.card.notes
                ? h(MessageTextContent, { text: detail.card.notes })
                : h("div", { style: mutedText }, dialogModel.EMPTY.notes(name))),

            h("div", { key: "mounts-label", style: { ...sectionLabel, margin: "16px 0 6px" } }, "Mounts"),
            h("div", { key: "mounts" },
              mounts.length
                ? mounts.map((row) => h("div", {
                  key: row.product + ":" + row.source,
                  "data-testid": "mount-row",
                  style: { display: "flex", alignItems: "center", gap: 8, padding: "3px 0", fontSize: 12 }
                },
                  h("span", { style: { ...mono, color: UI.text } }, row.product + "@" + row.build_tag),
                  h("span", { style: { ...mutedText, whiteSpace: "nowrap" } }, row.source),
                  h("span", { style: { ...mutedText, whiteSpace: "nowrap" } },
                    dialogModel.relativeTime(row.seen_at, nowMs)),
                  row.mismatch
                    ? h("span", {
                      "data-testid": "mount-mismatch",
                      style: { fontSize: 10.5, fontWeight: 600, color: "#f85149" }
                    }, row.tags)
                    : null))
                : h("div", { style: mutedText }, dialogModel.EMPTY.mounts)),

            h("div", { key: "activity-label", style: { ...sectionLabel, margin: "16px 0 6px" } }, "Activity"),
            h("div", { key: "activity" },
              activity.length
                ? activity.map((row) => h("div", {
                  key: row.id,
                  "data-testid": "activity-row",
                  style: {
                    display: "flex", flexDirection: "column", gap: 2, padding: "5px 0",
                    borderTop: "1px solid " + UI.stroke
                  }
                },
                  h("div", { style: { display: "flex", alignItems: "center", gap: 8, minWidth: 0 } },
                    h("span", {
                      title: row.at || "",
                      style: {
                        ...mono, fontSize: 10.5, color: UI.quaternary, whiteSpace: "nowrap"
                      }
                    }, row.when),
                    h("span", {
                      "data-testid": "activity-kind",
                      style: {
                        borderRadius: 999, background: UI.chip, padding: "0 6px", fontSize: 10,
                        color: UI.tertiary
                      }
                    }, row.kind || ""),
                    h("span", { style: { ...mutedText, whiteSpace: "nowrap" } }, row.actor || ""),
                    h("span", {
                      "data-testid": "activity-text",
                      style: { ...mono, fontSize: 11, color: UI.text, wordBreak: "break-word" }
                    }, row.text)),
                  row.note
                    ? h("div", { "data-testid": "activity-note", style: mutedText }, row.note)
                    : null))
                : h("div", { style: mutedText }, dialogModel.EMPTY.activity)),

            footer
              ? h("div", { key: "footer", "data-testid": "activity-footer", style: { ...mutedText, marginTop: 8 } },
                footer)
              : null
          ] : null),

        detail
          ? h("aside", {
            "data-testid": "dialog-meta",
            "aria-label": "card metadata",
            style: {
              width: "18rem", flexShrink: 0, borderLeft: "1px solid " + UI.stroke,
              overflow: "auto", padding: "16px 14px"
            }
          },
            h("div", { style: { display: "flex", flexDirection: "column", gap: 4 } },
              facts.map((row) => h("div", {
                key: row.key,
                "data-testid": "fact-row",
                "data-key": row.key,
                style: { display: "grid", gridTemplateColumns: "104px minmax(0, 1fr)", gap: 8 }
              },
                h("span", { "data-testid": "fact-label", style: sectionLabel }, row.label),
                h("span", {
                  "data-testid": "fact-value",
                  title: row.title || undefined,
                  style: { fontSize: 12, color: UI.text, wordBreak: "break-word" }
                },
                  row.key === "state"
                    ? h("span", {
                      style: {
                        display: "inline-flex", alignItems: "center", gap: 4,
                        color: core.stateColor(detail.card.state)
                      }
                    },
                      h("span", {
                        style: {
                          width: 6, height: 6, borderRadius: 999, display: "inline-block",
                          background: core.stateColor(detail.card.state)
                        }
                      }),
                      row.value)
                    : row.value)))),

            h("div", null,
              h("div", { style: { ...sectionLabel, margin: "16px 0 6px" } }, "Edit with"),
              h("div", {
                style: {
                  display: "flex", alignItems: "center", gap: 8, border: "1px solid " + UI.stroke,
                  borderRadius: 6, padding: "6px 8px", background: "var(--ui-bg-tertiary)"
                }
              },
                h("code", {
                  "data-testid": "edit-command",
                  style: { ...mono, fontSize: 11, flex: 1, wordBreak: "break-all" }
                }, command),
                h("button", {
                  type: "button",
                  "data-testid": "copy-command",
                  "aria-label": "copy command",
                  title: "Copy command",
                  onClick: copy,
                  style: {
                    display: "grid", placeItems: "center", width: 22, height: 22, border: 0,
                    borderRadius: 4, background: "transparent", color: UI.tertiary, cursor: "pointer"
                  }
                }, h(Codicon, { name: copied ? "check" : "copy", size: "0.8rem" })))),

            h("div", null,
              h("div", { style: { ...sectionLabel, margin: "16px 0 6px" } }, "Actions"),
              h("div", {
                "data-testid": "actions-hint",
                style: { ...mutedText, marginBottom: 6 }
              }, dialogModel.EMPTY.actions),
              h("div", {
                "data-testid": "actions-grid",
                style: { display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }
              }, core.RESERVED.dialog.map((item) => h(ReservedButton, { key: item.id, item })))))
          : null)))
}

/**
 * The page's one and only clipboard write (S5 sections 3 and 3b): both dialogs call it, on a
 * click, with the command text they show. Returns whether the copy went through.
 */
function copyText(text) {
  try {
    if (typeof navigator !== "undefined") navigator.clipboard.writeText(text)
    return true
  } catch (failure) {
    return false
  }
}

/**
 * The New instance dialog (S5 section 3b): the add-command template with Copy. It makes no
 * request and creates nothing; Escape, the close button and a backdrop click close it.
 */
function NewInstanceDialog({ onClose }) {
  const [copied, setCopied] = useState(false)
  const text = dialogModel.NEW_INSTANCE

  useEffect(() => {
    if (typeof window === "undefined" || !window || !window.addEventListener) return undefined
    const onKey = (event) => { if (dialogModel.isCloseKey(event.key)) onClose() }
    window.addEventListener("keydown", onKey)
    return () => { window.removeEventListener("keydown", onKey) }
  }, [onClose])

  return h("div", {
    "data-testid": "new-instance-backdrop",
    onClick: (event) => { if (event.target === event.currentTarget) onClose() },
    style: {
      position: "fixed", inset: 0, zIndex: 60, background: "rgba(0, 0, 0, 0.45)",
      display: "grid", placeItems: "center", padding: 24
    }
  },
    h("div", {
      "data-testid": "new-instance-dialog",
      role: "dialog",
      "aria-modal": "true",
      "aria-label": "new instance",
      style: {
        width: "min(560px, 92vw)", display: "flex", flexDirection: "column",
        background: "var(--ui-bg-elevated)", border: "1px solid " + UI.stroke, borderRadius: 10,
        boxShadow: "0 24px 60px rgba(0, 0, 0, 0.35)", overflow: "hidden"
      }
    },
      h("div", {
        style: {
          display: "flex", alignItems: "center", gap: 8, padding: "10px 14px",
          borderBottom: "1px solid " + UI.stroke
        }
      },
        h("span", {
          "data-testid": "new-instance-title",
          style: { fontSize: 13, fontWeight: 600 }
        }, text.title),
        h("button", {
          type: "button",
          "data-testid": "new-instance-close",
          "aria-label": "close new instance",
          onClick: onClose,
          style: {
            marginLeft: "auto", display: "grid", placeItems: "center", width: 26, height: 26,
            borderRadius: 4, border: 0, background: "transparent", color: UI.tertiary,
            cursor: "pointer"
          }
        }, h(Codicon, { name: "close", size: "0.9rem" }))),
      h("div", { style: { padding: "18px 22px 22px" } },
        h("div", { "data-testid": "new-instance-intro", style: { fontSize: 13, marginBottom: 10 } }, text.intro),
        h("div", {
          style: {
            display: "flex", alignItems: "center", gap: 8, border: "1px solid " + UI.stroke,
            borderRadius: 6, padding: "8px 10px", background: "var(--ui-bg-tertiary)"
          }
        },
          h("code", {
            "data-testid": "new-instance-command",
            style: { ...mono, fontSize: 11.5, flex: 1, wordBreak: "break-word" }
          }, text.command),
          h("button", {
            type: "button",
            "data-testid": "new-instance-copy",
            "aria-label": "copy command",
            title: "Copy command",
            onClick: () => setCopied(copyText(text.command)),
            style: {
              display: "grid", placeItems: "center", width: 22, height: 22, border: 0,
              borderRadius: 4, background: "transparent", color: UI.tertiary, cursor: "pointer"
            }
          }, h(Codicon, { name: copied ? "check" : "copy", size: "0.8rem" }))),
        h("div", { "data-testid": "new-instance-hint", style: { ...mutedText, marginTop: 10 } }, text.hint))))
}

/** The page: one payload, one nav state, no writes. */
function OpsPage({ ctx }) {
  const [nav, setNav] = useState(core.initialNav)
  const [payload, setPayload] = useState(null)
  const [loading, setLoading] = useState(true)
  const [failure, setFailure] = useState("")
  const [loadedAt, setLoadedAt] = useState(null)
  // Session-only UI state (no storage allowed): the notes banner and the New instance dialog.
  const [bannerHidden, setBannerHidden] = useState(false)
  const [creating, setCreating] = useState(false)
  // One stable per-instance cell (no useRef in the import set): `alive` is false once the
  // page unmounts, so a late answer cannot set state on a dead component.
  const [life] = useState(() => ({ alive: true }))

  const dispatch = useCallback((action) => setNav((previous) => core.navReducer(previous, action)), [])

  // `load` is stable per ctx, which is what lets the mount effect name it once (deps [ctx]).
  // The error/refresh-error split is decided at render from this one failure string: the
  // mount effect's `load` was captured while payload was still null, so it cannot read
  // `payload` itself without refetching on every answer.
  const load = useCallback(() => {
    setLoading(true)
    return Promise.resolve(ctx.rest(core.cardsPath))
      .then((next) => {
        if (!life.alive) return
        setPayload(next || null)
        setLoadedAt(Date.now())
        setFailure("")
      })
      .catch((problem) => {
        if (!life.alive) return
        setFailure(core.errorMessage(problem))
      })
      .finally(() => {
        if (life.alive) setLoading(false)
      })
  }, [ctx, life])

  useEffect(() => {
    life.alive = true
    load()
    return () => { life.alive = false }
  }, [ctx])

  // Refetch on window focus once the data is older than the window (S5 section 5). No timers.
  useEffect(() => {
    if (typeof window === "undefined" || !window || !window.addEventListener) return undefined
    const onFocus = () => {
      if (core.shouldRefetch(loadedAt, Date.now())) load()
    }
    window.addEventListener("focus", onFocus)
    return () => { window.removeEventListener("focus", onFocus) }
  }, [ctx, load, loadedAt])

  const cards = payload && Array.isArray(payload.cards) ? payload.cards : null
  const counts = core.tallies(cards)
  const visible = cards
    ? core.filterCards(core.sortCards(cards), { tab: nav.tab, ...nav.filters })
    : []
  const error = payload ? "" : failure
  const refreshError = payload ? failure : ""

  const content = () => {
    if (error) {
      return h("div", { "data-testid": "page-error" },
        h(ErrorState, {
          title: "The cards could not be loaded",
          message: error,
          description: RESTART_HINT
        }))
    }
    if (loading && !payload) return h("div", { "data-testid": "page-loading" }, h(Loader, null))
    if (!payload || !cards) return null
    if (cards.length === 0) {
      return h("div", { "data-testid": "empty-state" },
        h(EmptyState, { title: "No cards yet", description: core.EMPTY_TEXT }))
    }
    if (visible.length === 0) {
      return h("div", { "data-testid": "filter-empty", className: "flex items-center gap-2", style: mutedText },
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
      key: card.name,
      card,
      onSelect: (name) => dispatch({ type: "select", name })
    })))
  }

  return h("div", {
    "data-testid": "ops-page",
    "data-selected": nav.selected || "",
    className: "relative flex h-full min-h-0 flex-col"
  },
    h(HeaderBand, null),

    h("div", { className: "flex min-h-0 flex-1 flex-col gap-2 px-3 pb-2 pt-4" },
      h(CardsRow, {
        count: cards ? cards.length : 0,
        onRefresh: load,
        onNew: () => setCreating(true)
      }),
      bannerHidden
        ? null
        : h(NotesBanner, { payload, onDismiss: () => setBannerHidden(true) }),
      h("div", { className: "flex flex-wrap items-center gap-2" },
        h(StatusChips, {
          counts,
          tab: nav.tab,
          onPick: (tab) => dispatch({ type: "setTab", tab })
        }),
        h(FilterMenu, {
          filters: nav.filters,
          onType: (value) => dispatch({ type: "setType", value }),
          onToggle: (key) => dispatch({ type: "toggle", key }),
          onClear: () => dispatch({ type: "clearFilters" })
        })),
      refreshError
        ? h("div", { "data-testid": "refresh-error", style: { fontSize: 11.5, color: "#d29922" } },
          "Refresh failed: " + refreshError)
        : null,
      h("div", { className: "flex min-h-0 flex-1 gap-3" },
        h("div", { className: "flex-1 min-w-0 overflow-auto" }, content()))),

    nav.selected
      ? h(CardDialog, { ctx, name: nav.selected, onClose: () => dispatch({ type: "close" }) })
      : null,

    creating
      ? h(NewInstanceDialog, { onClose: () => setCreating(false) })
      : null)
}

const plugin = {
  id: PLUGIN_ID,
  name: "Ops",
  description: "Cards for the cloud machines you keep: cost per day, mounted build, state.",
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
