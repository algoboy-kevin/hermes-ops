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

/** What the error frame tells an owner whose plugin just changed (S5 section 5). */
const RESTART_HINT = "If this page was just updated, quit and reopen Hermes:" +
  " the plugin API is read at startup."

/**
 * The page header band (S5 section 1): title, fleet summary, Refresh, reserved `Sync all`.
 * Contributed to WORKSPACE_PAGE_HEADER_AREA so it rides the app's own header row.
 */
function HeaderBand({ payload, onRefresh }) {
  const parts = payload && payload.summary ? core.fleetParts(payload.summary) : null
  return h(Contribute, { area: WORKSPACE_PAGE_HEADER_AREA, id: "ops:header" },
    h("div", { "data-testid": "header-band", className: "flex items-center gap-3" },
      h(Codicon, { name: "server", size: "0.95rem" }),
      h("span", { "data-testid": "header-title", className: "text-xs font-semibold" }, "Ops"),
      parts
        ? h("span", {
          "data-testid": "fleet-summary",
          "data-parts": parts.join(" | "),
          style: { fontSize: 11.5, color: UI.tertiary, fontVariantNumeric: "tabular-nums" }
        }, parts.join("  |  "))
        : h("span", { "data-testid": "fleet-summary", "data-parts": "", style: mutedText }, "no data"),
      h("span", { className: "ml-auto flex items-center gap-2" },
        h(Button, {
          size: "xs",
          variant: "ghost",
          "data-testid": "refresh",
          "aria-label": "Refresh",
          title: "Refresh",
          className: "gap-1 text-xs",
          onClick: onRefresh
        }, h(Codicon, { name: "refresh", size: "0.8rem" })),
        h(ReservedButton, { item: core.RESERVED.header[0] }))))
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

/** The card dialog (S5 section 3) is OPS-15's: until then it renders nothing at all. */
function CardDialog({ ctx, name, onClose }) {
  void ctx
  void name
  void onClose
  return null
}

/** The page: one payload, one nav state, no writes. */
function OpsPage({ ctx }) {
  const [nav, setNav] = useState(core.initialNav)
  const [payload, setPayload] = useState(null)
  const [loading, setLoading] = useState(true)
  const [failure, setFailure] = useState("")
  const [loadedAt, setLoadedAt] = useState(null)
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
    h(HeaderBand, { payload, onRefresh: load }),

    h("div", { className: "flex min-h-0 flex-1 flex-col gap-2 px-3 pb-2 pt-4" },
      h(TabStrip, { count: cards ? cards.length : 0 }),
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
