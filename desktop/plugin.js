/*
 * ops — desktop page (plain ESM, loaded uncompiled by Hermes Desktop).
 *
 * One page for the cloud machines you keep: a header band with the fleet estimate and
 * the reserved `Sync all` control, one tab strip, the status chips with their tallies,
 * a funnel filter, and a grid of card tiles — one tile per machine, read-only.
 *
 * Everything comes from the read-only backend at /api/plugins/ops (dashboard/plugin_api.py):
 * `GET /cards` once on open, `GET /cards/{name}` when a tile opens. The page never
 * writes, the agent does, through `hermes ops`.
 *
 * Shape (S5 section 1):
 *   [ <server> Ops  fleet $3.38/day (estimate) | 1 unpriced | 3 stale  <refresh> [Sync all v0.2.0] ]
 *   [ Cards 7 ]
 *   [ All 7 | Drafted 1 | Running 4 | Stopped 1 | Destroyed 1 ]   [funnel]
 *   [ tile ][ tile ][ tile ] ...
 *
 * The `core` section below is the pure half: no React, no SDK, no fetch, no DOM and no
 * clock (every `now` is a parameter). tests/ui/core.test.mjs cuts it out and pins it;
 * tests/test_desktop_assets.py guards the shape of this file. OPS-14 part B replaces
 * the placeholder plugin object at the bottom with the page components, and OPS-15 adds
 * the card dialog.
 */

import { createElement as h } from "react"
import { ROUTES_AREA, SIDEBAR_NAV_AREA, PALETTE_AREA, host } from "@hermes/plugin-sdk"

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

/*
 * Placeholder plugin object (OPS-14 part A). OPS-14 part B replaces `render` with the
 * page components; the id, the route, the nav order and the palette command stay.
 */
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
        render: () => h("div", null, "Ops")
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
