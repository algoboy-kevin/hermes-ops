/**
 * Registration + render smoke tests for the `ops` desktop page — OPS-14 part B.
 *
 * Same method as the product page's tests/ui/esm-render.mjs: the REAL
 * desktop/plugin.js is imported as an ESM module through a Node loader that maps
 * @hermes/plugin-sdk / react / react/jsx-runtime onto stubs, then register(ctx) is
 * called with a fake host and the page is RENDERED with no browser. The stub pair
 * here is a small stateful renderer, so a click actually changes the view.
 *
 * The payloads are the ones the REAL API produced (tests/ui/fixtures/, regenerated
 * by tests/test_ui_fixtures.py with a frozen clock). The one derived payload is
 * cards.json with its `stopped` card removed — it exists to prove a zero-count
 * status chip stays on the page.
 *
 * The page is read-only: the harness records every ctx.rest() call and forbids any
 * non-GET, and replaces setTimeout/setInterval with throwing stubs for the whole
 * run, so a timer created by the page fails the run.
 *
 * Run: node tests/ui/esm-render.mjs   → prints PASS, exits non-zero on a failure.
 */

import { readFileSync } from "node:fs"
import { fileURLToPath, pathToFileURL } from "node:url"
import { dirname, join } from "node:path"
import { register } from "node:module"

const __dirname = dirname(fileURLToPath(import.meta.url))
const PLUGIN_PATH = join(__dirname, "..", "..", "desktop", "plugin.js")
const FIXTURES = join(__dirname, "fixtures")
const CARDS = JSON.parse(readFileSync(join(FIXTURES, "cards.json"), "utf8"))
const EMPTY = JSON.parse(readFileSync(join(FIXTURES, "empty.json"), "utf8"))

// --------------------------------------------------------------------------- harness
let failures = 0
let checks = 0
const check = (condition, message) => {
  checks += 1
  if (!condition) {
    failures += 1
    console.error("FAIL: " + message)
  }
}

// --------------------------------------------------------------------------- clock
// The page reads the wall clock through Date.now (S5 section 5: no timers); the
// harness owns that clock so "10 s later" and "31 s later" are exact.
let clockNow = 1796000000000
Date.now = () => clockNow
const advance = (ms) => { clockNow += ms }

// --------------------------------------------------------------------------- mini react
/* A stateful, path-keyed renderer: every component invocation gets a stable slot
 * path, so useState survives a re-render. Components are invoked eagerly;
 * intrinsic elements keep their props so a test can find a node and call onClick.
 * An effect whose deps change runs its PREVIOUS cleanup first, as React does —
 * otherwise a re-registered window listener would pile up. */
const slots = new Map()
const effects = []
const renderErrors = []
let dirty = false
let tree = null
let currentPath = "root"
let hookIndex = 0
let mountedElement = null
// The harness' own clock ticks: a real 0 ms timer, kept OUTSIDE the stubs the page
// sees (a page that schedules one throws).
const realSetTimeout = globalThis.setTimeout

const sameDeps = (a, b) => {
  if (a === b) return true
  if (!a || !b || a.length !== b.length) return false
  for (let i = 0; i < a.length; i += 1) if (!Object.is(a[i], b[i])) return false
  return true
}

function slot() {
  const key = currentPath + "#" + hookIndex
  hookIndex += 1
  let found = slots.get(key)
  if (!found) {
    found = { ready: false, deps: null, value: undefined, cleanup: null }
    slots.set(key, found)
  }
  return found
}

function useState(initial) {
  const found = slot()
  if (!found.ready) {
    found.value = typeof initial === "function" ? initial() : initial
    found.ready = true
  }
  const set = (next) => {
    const value = typeof next === "function" ? next(found.value) : next
    if (Object.is(value, found.value)) return
    found.value = value
    dirty = true
  }
  return [found.value, set]
}

function useEffect(fn, deps) {
  const found = slot()
  const next = deps || null
  if (!found.ready || !sameDeps(found.deps, next)) {
    found.deps = next
    found.ready = true
    effects.push({ found, fn })
  }
}

function useCallback(fn, deps) {
  const found = slot()
  const next = deps || null
  if (!found.ready || !sameDeps(found.deps, next)) {
    found.value = fn
    found.deps = next
    found.ready = true
  }
  return found.value
}

const createElement = (type, props, ...children) => {
  const merged = { ...(props || {}) }
  const kids = children.length ? children
    : (merged.children !== undefined ? [].concat(merged.children) : [])
  if (kids.length) merged.children = kids
  return { $$el: true, type, props: merged }
}

function walk(element, nodePath) {
  if (element === null || element === undefined || element === false || element === true) return null
  if (Array.isArray(element)) {
    return element.map((child, i) => walk(child, nodePath + "." + i)).filter(Boolean)
  }
  if (typeof element === "string" || typeof element === "number") return { text: String(element) }
  if (!element || !element.$$el) return null
  const { type, props } = element
  if (typeof type === "function") {
    const prevPath = currentPath
    const prevIndex = hookIndex
    currentPath = nodePath
    hookIndex = 0
    let out = null
    let error = null
    try {
      out = type(props)
    } catch (err) {
      error = err
      renderErrors.push(err)
    }
    const inner = walk(out, nodePath + "/r")
    currentPath = prevPath
    hookIndex = prevIndex
    return { component: type.name || "Component", props, error, node: inner }
  }
  const kids = props.children !== undefined ? [].concat(props.children) : []
  return {
    type,
    props,
    children: kids.map((child, i) => walk(child, nodePath + "." + i)).flat(Infinity).filter(Boolean)
  }
}

const renderRoot = (element) => {
  currentPath = "root"
  hookIndex = 0
  tree = walk(element, "root")
}

const tick = () => new Promise((resolve) => realSetTimeout(resolve, 0))

const settle = async () => {
  for (let i = 0; i < 300; i += 1) {
    await tick()
    let progressed = false
    if (dirty) {
      dirty = false
      renderRoot(mountedElement)
      progressed = true
    }
    if (effects.length) {
      const batch = effects.splice(0, effects.length)
      for (const item of batch) {
        if (item.found.cleanup) {
          try {
            item.found.cleanup()
          } catch (err) {
            renderErrors.push(err)
            check(false, "an effect cleanup threw: " + (err && err.stack ? err.stack : err))
          }
          item.found.cleanup = null
        }
        try {
          const cleanup = item.fn()
          item.found.cleanup = typeof cleanup === "function" ? cleanup : null
        } catch (err) {
          renderErrors.push(err)
          check(false, "an effect threw: " + (err && err.stack ? err.stack : err))
        }
      }
      progressed = true
    }
    if (!progressed) return
  }
  check(false, "settle() did not quiesce: the page may be looping")
}

const flatten = (node, out = []) => {
  if (!node) return out
  if (Array.isArray(node)) {
    node.forEach((child) => flatten(child, out))
    return out
  }
  out.push(node)
  if (node.children) node.children.forEach((child) => flatten(child, out))
  if (node.node) flatten(node.node, out)
  return out
}

const nodes = () => flatten(tree)
const all = (predicate) => nodes().filter(predicate)
// A component wrapper keeps the props it was handed, so a data-testid would be
// counted twice (wrapper + rendered element). Match rendered elements only.
const propsOf = (node) => (!node.component && node.props) || null
const withProps = (predicate) => all((node) => {
  const props = propsOf(node)
  return props ? predicate(props) : false
})
const byId = (id) => withProps((props) => props["data-testid"] === id)
const one = (id) => byId(id)[0]
const propsAt = (id) => (one(id) ? one(id).props : {})
const textOf = (node) => {
  if (!node) return ""
  if (node.text !== undefined) return node.text
  let out = ""
  if (node.children) out += node.children.map(textOf).join(" ")
  if (node.node) out += " " + textOf(node.node)
  return out
}
const text = (node) => textOf(node)
const within = (node, id) => flatten(node).filter((item) =>
  !item.component && item.props && item.props["data-testid"] === id)

async function clickNode(node, label) {
  const handler = node && node.props && node.props.onClick
  if (typeof handler !== "function") {
    check(false, label + ": nothing to click (no node, or it carries no onClick)")
    return
  }
  handler({ preventDefault() {}, stopPropagation() {} })
  await settle()
}

const click = (id, label) => clickNode(one(id), label || "click " + id)

const noRenderErrors = (label) => {
  const thrown = all((node) => node.error)
  check(thrown.length === 0, label + ": a component threw (" + (thrown[0] && thrown[0].error) + ")")
  check(renderErrors.length === 0, label + ": an effect threw (" + (renderErrors[0] && renderErrors[0].message) + ")")
}

// --------------------------------------------------------------------------- stubs
const hostStub = { navigate: (path) => { hostStub.last = path } }
const passthrough = (tagName) => (props) => createElement(tagName, props,
  ...(props.children !== undefined ? [].concat(props.children) : []))

// A fake window: the page registers its focus listener here and must take it back.
const windowStub = {
  listeners: {},
  removed: [],
  addEventListener(type, handler) {
    if (!this.listeners[type]) this.listeners[type] = []
    this.listeners[type].push(handler)
  },
  removeEventListener(type, handler) {
    this.removed.push({ type, handler })
    this.listeners[type] = (this.listeners[type] || []).filter((each) => each !== handler)
  },
  dispatch(type) {
    const list = (this.listeners[type] || []).slice()
    for (const handler of list) handler({ type })
  },
  count(type) {
    return (this.listeners[type] || []).length
  }
}

globalThis.window = windowStub

globalThis.__opsUIKit = {
  Button: passthrough("button"),
  Codicon: (props) => createElement("span", { "data-icon": props.name }),
  Contribute: (props) => createElement("contribute", { area: props.area, id: props.id }, props.children),
  DropdownMenu: passthrough("div"),
  DropdownMenuContent: passthrough("div"),
  DropdownMenuItem: passthrough("div"),
  DropdownMenuSeparator: () => createElement("hr", {}),
  DropdownMenuTrigger: passthrough("div"),
  EmptyState: (props) => createElement("div",
    { "data-testid": "empty-state", title: props.title, description: props.description },
    props.title, props.description),
  ErrorState: (props) => createElement("div",
    { "data-testid": "error-state", message: props.message || props.description || props.title },
    props.title, props.message, props.description),
  Loader: () => createElement("div", { "data-testid": "loader" }),
  cn: (...parts) => parts.filter(Boolean).join(" "),
  host: hostStub
}

globalThis.__opsReact = { createElement, useState, useEffect, useCallback }

// --------------------------------------------------------------------------- fixtures
const withoutStopped = {
  cards: CARDS.cards.filter((card) => card.state !== "stopped"),
  summary: {
    ...CARDS.summary,
    cards_total: CARDS.cards.length - 1,
    by_state: { ...CARDS.summary.by_state, stopped: 0 }
  }
}

// --------------------------------------------------------------------------- fake host
const recorded = []
let serverState = null

function fakeServer(options = {}) {
  const state = {
    calls: [],
    cards: options.cardsPayload || CARDS,
    delayMs: options.delayMs || 0,
    failCards: options.failCards || "",
    neverResolve: Boolean(options.neverResolve),
    release: null
  }
  const ctx = {
    rest: (path, opts) => {
      const method = (opts && opts.method) || "GET"
      const call = { path, method, body: opts && opts.body }
      state.calls.push(call)
      recorded.push(call)
      if (path !== "/cards") return Promise.reject(new Error("no route " + method + " " + path))
      if (state.failCards) return Promise.reject(new Error(state.failCards))
      if (state.neverResolve) {
        return new Promise((resolve, reject) => { state.release = { resolve, reject } })
      }
      if (state.delayMs > 0) {
        return new Promise((resolve) => realSetTimeout(() => resolve(state.cards), state.delayMs))
      }
      return Promise.resolve(state.cards)
    },
    storage: { get: (key, fallback) => fallback, set: () => {} },
    register: () => () => {},
    registerMany: () => () => {}
  }
  return { ctx, state }
}

// The page is registered once against a ctx that forwards to the live fake host,
// so every session mounts the REAL page component through the registered route.
let live = null
const liveCtx = {
  rest: (path, opts) => live.rest(path, opts),
  storage: { get: (key, fallback) => live.storage.get(key, fallback), set: () => {} },
  register: () => () => {},
  registerMany: () => () => {}
}

const calls = () => serverState.calls
const cardsCalls = () => calls().filter((call) => call.path === "/cards")
const tiles = () => byId("card-tile")
const tileNames = () => tiles().map((node) => node.props["data-name"])
const tileOf = (name) => tiles().find((node) => node.props["data-name"] === name)
const chipOf = (tab) => byId("status-tab").find((node) => node.props["data-tab"] === tab)
const writes = () => withProps((props) => props["data-write"] === "1")

/** Every listener and effect cleanup this session registered, taken back. */
function teardown() {
  for (const found of slots.values()) {
    if (found.cleanup) {
      try {
        found.cleanup()
      } catch (err) {
        renderErrors.push(err)
        check(false, "a cleanup threw: " + (err && err.stack ? err.stack : err))
      }
      found.cleanup = null
    }
  }
}

async function unmount() {
  teardown()
  slots.clear()
  effects.splice(0, effects.length)
  dirty = false
  tree = null
  mountedElement = null
}

async function open(options) {
  teardown()
  const server = fakeServer(options)
  serverState = server.state
  live = server.ctx
  slots.clear()
  effects.splice(0, effects.length)
  renderErrors.length = 0
  dirty = false
  mountedElement = route.render()
  renderRoot(mountedElement)
  await settle()
  noRenderErrors("mount")
  return server
}

// --------------------------------------------------------------------------- import
register(new URL("./loader-hooks.mjs", import.meta.url))

const source = readFileSync(PLUGIN_PATH, "utf8")
const importMatches = source.match(/from\s+["'][^"']+["']/g) || []
const allowed = new Set(['from "@hermes/plugin-sdk"', 'from "react"', 'from "react/jsx-runtime"',
  "from '@hermes/plugin-sdk'", "from 'react'", "from 'react/jsx-runtime'"])
const illegal = importMatches.map((match) => match.trim()).filter((match) => !allowed.has(match))
check(illegal.length === 0, "R0: import-scan found illegal specifiers: " + JSON.stringify(illegal))

let pluginModule
let plugin
let core
try {
  pluginModule = await import(pathToFileURL(PLUGIN_PATH).href + "?t=" + Date.now())
  plugin = pluginModule.default
  core = pluginModule.core
} catch (err) {
  console.log("FAIL: the plugin failed to import: " + (err && err.stack ? err.stack : err))
  process.exit(1)
}

check(typeof core === "object" && core !== null, "R0: named export `core` exists")
check(plugin && plugin.id === "ops", "R0: plugin id is ops")
check(plugin && plugin.name === "Ops", "R0: plugin name is Ops")
check(plugin && typeof plugin.register === "function", "R0: register is a function")

// Forbid page timers from here on: a page that schedules one throws, and the throw
// lands in renderErrors / fails the run.
const timerHits = []
const forbidTimers = () => {
  globalThis.setTimeout = (...args) => { timerHits.push(args); throw new Error("the page created a timer") }
  globalThis.setInterval = (...args) => { timerHits.push(args); throw new Error("the page created an interval") }
  globalThis.requestAnimationFrame = (...args) => { timerHits.push(args); throw new Error("the page asked for a frame") }
}
forbidTimers()

// --------------------------------------------------------------------------- R1 register
const contributions = []
const probe = {
  rest: () => Promise.reject(new Error("probe context has no backend")),
  storage: { get: (key, fallback) => fallback, set: () => {} },
  register: (contribution) => { contributions.push(contribution); return () => {} },
  registerMany: (list) => { contributions.push(...list); return () => {} }
}
try {
  plugin.register(probe)
  check(true, "R1: register() completed")
} catch (err) {
  check(false, "R1: register() threw: " + (err && err.stack ? err.stack : err))
}

const areaOf = (area) => contributions.filter((contribution) => contribution.area === area)
check(areaOf("routes").length === 1, "R1: one ROUTES_AREA page contribution (got " + areaOf("routes").length + ")")
check(areaOf("sidebar.nav").length === 1, "R1: one SIDEBAR_NAV_AREA contribution (got " + areaOf("sidebar.nav").length + ")")
check(areaOf("palette").length === 1, "R1: one PALETTE_AREA command (got " + areaOf("palette").length + ")")

let route = areaOf("routes")[0]
check(Boolean(route && route.data && route.data.path === "/ops"), "R1: page path is /ops")
const navEntry = areaOf("sidebar.nav")[0]
check(Boolean(navEntry && navEntry.data && navEntry.data.label === "Ops"), "R1: nav label is Ops")
check(Boolean(navEntry && navEntry.data && navEntry.data.codicon === "server"), "R1: nav codicon is server")
check(Boolean(navEntry && navEntry.order === 74), "R1: nav order is 74 (got " + (navEntry && navEntry.order) + ")")
const paletteEntry = areaOf("palette")[0]
check(Boolean(paletteEntry && paletteEntry.data && paletteEntry.data.id === "ops.open"), "R1: palette id is ops.open")
check(Boolean(paletteEntry && paletteEntry.data && paletteEntry.data.label === "Open Ops"), "R1: palette label is Open Ops")
if (paletteEntry && paletteEntry.data && typeof paletteEntry.data.run === "function") {
  hostStub.last = null
  paletteEntry.data.run()
  check(hostStub.last === "/ops", "R1: the palette command navigates to /ops (got " + hostStub.last + ")")
} else {
  check(false, "R1: the palette command carries a run()")
}

// Re-register the page against the live fake ctx (the route above closed over `probe`).
const registered = []
plugin.register({ ...liveCtx, register: (contribution) => { registered.push(contribution); return () => {} },
  registerMany: (list) => { registered.push(...list); return () => {} } })
route = registered.find((contribution) => contribution.area === "routes")

// =========================================================================== R2 open
{
  const server = await open({})
  check(calls().length === 1, "R2: exactly one request on open (got " + calls().length + ": " +
    JSON.stringify(calls().map((call) => call.method + " " + call.path)) + ")")
  check(cardsCalls().length === 1 && cardsCalls()[0].method === "GET",
    "R2: that request is GET /cards")
  check(tiles().length === 7, "R2: seven tiles (got " + tiles().length + ")")
  const expected = core.sortCards(CARDS.cards).map((card) => card.name)
  check(JSON.stringify(tileNames()) === JSON.stringify(expected),
    "R2: tile order is core.sortCards: " + JSON.stringify(tileNames()) + " != " + JSON.stringify(expected))
  check(tiles().every((node) => typeof node.props["data-state"] === "string" && node.props["data-state"].length > 0),
    "R2: every tile carries data-state")
  const tally = core.tallies(CARDS.cards)
  for (const tab of ["all"].concat(core.STATES)) {
    const chip = chipOf(tab)
    check(Boolean(chip) && Number(chip.props["data-count"]) === tally[tab],
      "R2: chip " + tab + " count is " + tally[tab] + " (got " + (chip && chip.props["data-count"]) + ")")
  }
  check(propsAt("fleet-summary")["data-parts"] === core.fleetParts(CARDS.summary).join(" | "),
    "R2: fleet-summary data-parts is core.fleetParts joined by | (got " +
    JSON.stringify(propsAt("fleet-summary")["data-parts"]) + ")")
  check(one("header-band") !== undefined, "R2: the header band renders")
  check(one("ops-page") !== undefined, "R2: the page root renders")
  noRenderErrors("R2")
  void server
}

// =========================================================================== R3 chips
{
  await open({})
  const countOf = (tab) => (chipOf(tab) || { props: {} }).props["data-count"]
  const before = {}
  for (const tab of ["all"].concat(core.STATES)) before[tab] = countOf(tab)
  await clickNode(chipOf("running"), "chip running")
  const expectedRunning = core.filterCards(core.sortCards(CARDS.cards), { tab: "running" })
    .map((card) => card.name).sort()
  check(JSON.stringify(tileNames().slice().sort()) === JSON.stringify(expectedRunning),
    "R3: the running chip leaves the running tiles: " + JSON.stringify(tileNames()) +
    " != " + JSON.stringify(expectedRunning))
  const after = {}
  for (const tab of ["all"].concat(core.STATES)) after[tab] = countOf(tab)
  check(JSON.stringify(before) === JSON.stringify(after), "R3: chip counts do not change on a tab pick")
  check(Boolean(chipOf("running")) && chipOf("running").props["aria-pressed"] === true,
    "R3: the picked chip is pressed")
  await clickNode(chipOf("all"), "chip all")
  check(tiles().length === 7, "R3: the all chip restores 7 tiles (got " + tiles().length + ")")
  noRenderErrors("R3")

  await open({ cardsPayload: withoutStopped })
  const stopped = chipOf("stopped")
  check(Boolean(stopped), "R3: a zero-count state chip stays on the page")
  check(Boolean(stopped) && Number(stopped.props["data-count"]) === 0,
    "R3: that chip reads data-count 0 (got " + (stopped && stopped.props["data-count"]) + ")")
  check(byId("status-tab").length === 5, "R3: still five status chips (got " + byId("status-tab").length + ")")
  check(!tileNames().includes("old-ec2"), "R3: the derived payload has no stopped card")
  noRenderErrors("R3 (zero chip)")
}

// ======================================================================== R4 filters
{
  await open({})
  const filters = { type: "", staleOnly: false, mismatchOnly: false, throwawayOnly: false }
  const expectVisible = (label) => {
    const expected = core.filterCards(core.sortCards(CARDS.cards), { tab: "all", ...filters })
      .map((card) => card.name)
    check(JSON.stringify(tileNames()) === JSON.stringify(expected),
      label + ": visible names " + JSON.stringify(tileNames()) + " != " + JSON.stringify(expected))
  }
  const expectActive = (label) => {
    const count = core.activeFilterCount(filters)
    check(Number(propsAt("filter-button")["data-active-count"]) === count,
      label + ": filter-button data-active-count is " + count + " (got " +
      propsAt("filter-button")["data-active-count"] + ")")
    check(byId("filter-dot").length === (count > 0 ? 1 : 0),
      label + ": the dot is present exactly when a filter is on (got " + byId("filter-dot").length + ")")
  }
  const typeItem = (value) => byId("filter-type").find((node) => node.props["data-value"] === value)
  const toggleItem = (key) => byId("filter-toggle").find((node) => node.props["data-key"] === key)

  expectActive("R4 initial")
  await clickNode(typeItem("droplet"), "filter type droplet")
  filters.type = "droplet"
  expectVisible("R4 droplet")
  expectActive("R4 droplet")

  await clickNode(toggleItem("staleOnly"), "filter staleOnly")
  filters.staleOnly = true
  expectVisible("R4 droplet+stale")
  expectActive("R4 droplet+stale")

  await clickNode(toggleItem("mismatchOnly"), "filter mismatchOnly")
  filters.mismatchOnly = true
  expectVisible("R4 droplet+stale+mismatch")

  await clickNode(toggleItem("throwawayOnly"), "filter throwawayOnly")
  filters.throwawayOnly = true
  expectVisible("R4 all four")
  expectActive("R4 all four")
  check(tiles().length === 0, "R4: a filter set that hides every card leaves no tile (got " + tiles().length + ")")
  check(one("filter-empty") !== undefined, "R4: that state shows the filter-empty line")
  check(text(one("filter-empty")).includes("No card matches the filters."),
    "R4: the filter-empty line says so")
  noRenderErrors("R4")
}

// ==================================================================== R4b filter clear
{
  await open({})
  await clickNode(byId("filter-type").find((node) => node.props["data-value"] === "droplet"), "filter type droplet")
  await clickNode(byId("filter-toggle").find((node) => node.props["data-key"] === "mismatchOnly"), "filter mismatch")
  check(tiles().length === 1 && tileNames()[0] === "gms-recorder",
    "R4b: droplet + mismatch leaves gms-recorder (got " + JSON.stringify(tileNames()) + ")")
  check(Number(propsAt("filter-button")["data-active-count"]) === 2, "R4b: two filters are counted")
  await click("filter-clear", "filter clear")
  check(tiles().length === 7, "R4b: Clear filters restores 7 tiles (got " + tiles().length + ")")
  check(Number(propsAt("filter-button")["data-active-count"]) === 0, "R4b: the funnel count resets to 0")
  check(byId("filter-dot").length === 0, "R4b: the dot goes away")
  noRenderErrors("R4b")
}

// =================================================================== R4c filter-empty clear
{
  await open({})
  await clickNode(byId("filter-type").find((node) => node.props["data-value"] === "droplet"), "filter droplet")
  await clickNode(byId("filter-toggle").find((node) => node.props["data-key"] === "throwawayOnly"), "filter throwaway")
  check(tiles().length === 0, "R4c: droplet + throwaway hides every card")
  check(one("filter-clear-inline") !== undefined, "R4c: filter-empty carries an inline clear")
  await click("filter-clear-inline", "inline clear")
  check(tiles().length === 7, "R4c: the inline clear restores 7 tiles (got " + tiles().length + ")")
  noRenderErrors("R4c")
}

// ===================================================================== R5 tile anatomy
{
  await open({})
  const gms = tileOf("gms-recorder")
  check(Boolean(gms), "R5: gms-recorder has a tile")
  check(within(gms, "chip-mismatch").length === 1, "R5: gms-recorder carries chip-mismatch")
  check(text(within(gms, "chip-dollar")[0]) === "$1.20/day",
    "R5: gms-recorder chip-dollar is $1.20/day (got " + JSON.stringify(text(within(gms, "chip-dollar")[0])) + ")")
  check(String((within(gms, "chip-dollar")[0] || { props: {} }).props.title || "").includes("manual"),
    "R5: gms-recorder chip-dollar title names the rate source")
  const gmsMounts = within(gms, "chip-mount").map(text)
  check(JSON.stringify(gmsMounts) === JSON.stringify(["gms@82ddc55"]),
    "R5: gms-recorder has one chip-mount gms@82ddc55 (got " + JSON.stringify(gmsMounts) + ")")

  const naked = tileOf("naked-run")
  check(text(within(naked, "chip-dollar")[0]) === "?", "R5: naked-run chip-dollar is ?")

  const draft = tileOf("draft-box")
  check((within(draft, "chip-observed")[0] || { props: {} }).props["data-tone"] === "warn",
    "R5: draft-box chip-observed data-tone is warn")
  check(text(within(draft, "chip-observed")[0]) === "never", "R5: draft-box chip-observed says never")

  const many = tileOf("many-mounts")
  check(within(many, "chip-mount").length === 2, "R5: many-mounts has two chip-mount (got " +
    within(many, "chip-mount").length + ")")
  check(text(within(many, "chip-more")[0]) === "+1", "R5: many-mounts chip-more is +1 (got " +
    JSON.stringify(text(within(many, "chip-more")[0])) + ")")

  const keepIconOf = (name) => (within(tileOf(name), "tile-keep")[0] || { props: {} }).props["data-icon"]
  check(keepIconOf("old-ec2") === "clock",
    "R5: old-ec2 (throwaway) keeps a clock (got " + keepIconOf("old-ec2") + ")")
  check(keepIconOf("quiet-box") === "pin",
    "R5: quiet-box (keep) keeps a pin (got " + keepIconOf("quiet-box") + ")")

  const opacityOf = (name) => Number(((tileOf(name) || { props: {} }).props.style || {}).opacity)
  check(opacityOf("gone-box") < 1, "R5: the destroyed tile is dimmed (opacity " + opacityOf("gone-box") + ")")
  check(opacityOf("gms-recorder") === 1, "R5: a live tile is not dimmed")

  for (const card of CARDS.cards) {
    const tile = tileOf(card.name)
    check(text(within(tile, "tile-name")[0]) === card.name, "R5: " + card.name + " tile-name")
    check(text(within(tile, "tile-account-region")[0]) === card.account + "/" + card.region,
      "R5: " + card.name + " tile-account-region")
    check(text(within(tile, "tile-state")[0]).trim() === core.stateLabel(card.state),
      "R5: " + card.name + " tile-state reads " + core.stateLabel(card.state) + " (got " +
      JSON.stringify(text(within(tile, "tile-state")[0])) + ")")
    check(text(within(tile, "tile-type")[0]) === card.type, "R5: " + card.name + " tile-type")
  }
  noRenderErrors("R5")
}

// ====================================================================== R6 empty state
{
  await open({ cardsPayload: EMPTY })
  check(one("empty-state") !== undefined, "R6: empty payload shows empty-state")
  check(text(one("empty-state")).includes(core.EMPTY_TEXT), "R6: empty-state carries core.EMPTY_TEXT")
  check(tiles().length === 0, "R6: empty payload draws no tile (got " + tiles().length + ")")
  check(byId("status-tab").length === 5, "R6: the five status chips stay (got " + byId("status-tab").length + ")")
  for (const tab of ["all"].concat(core.STATES)) {
    check(chipOf(tab) && Number(chipOf(tab).props["data-count"]) === 0, "R6: chip " + tab + " reads 0")
  }
  check(one("header-band") !== undefined, "R6: the header band renders over an empty payload")
  check(one("page-loading") === undefined && one("page-error") === undefined,
    "R6: an empty payload is neither loading nor an error")
  noRenderErrors("R6")
}

// ======================================================================== R7 page error
{
  await open({ failCards: "boom" })
  check(one("page-error") !== undefined, "R7: a failed first load shows page-error")
  check(text(one("page-error")).includes("boom"), "R7: page-error carries the message (got " +
    JSON.stringify(text(one("page-error"))).slice(0, 200) + ")")
  check(text(one("page-error")).includes("quit and reopen Hermes"),
    "R7: page-error carries the restart hint")
  check(tiles().length === 0, "R7: no tile behind an error (got " + tiles().length + ")")
  check(one("header-band") !== undefined, "R7: the header band renders in the error state")
  const root = one("ops-page")
  check(Boolean(root) && Array.isArray(root.props.children) && root.props.children.length > 0,
    "R7: the page root is not blank")
  noRenderErrors("R7")
}

// ======================================================================= R8 page loading
{
  const server = await open({ neverResolve: true })
  check(one("page-loading") !== undefined, "R8: the loading frame renders while /cards is in flight")
  check(one("header-band") !== undefined, "R8: the header band renders while loading")
  check(tiles().length === 0, "R8: no tile before the payload arrives")
  noRenderErrors("R8")
  check(Boolean(server.state.release) && typeof server.state.release.resolve === "function",
    "R8: the harness holds the in-flight request")
  if (server.state.release) server.state.release.resolve(CARDS)
  await settle()
  check(tiles().length === 7, "R8: resolving the request draws the 7 tiles (got " + tiles().length + ")")
  check(one("page-loading") === undefined, "R8: the loading frame goes away")
  noRenderErrors("R8 resolved")
}

// ================================================================== R9 refresh + focus
{
  await open({})
  check(cardsCalls().length === 1, "R9: one GET /cards on open (got " + cardsCalls().length + ")")
  await click("refresh", "refresh")
  check(cardsCalls().length === 2, "R9: Refresh asks again (got " + cardsCalls().length + ")")
  check(windowStub.count("focus") === 1, "R9: exactly one focus listener (got " + windowStub.count("focus") + ")")

  advance(10000)
  windowStub.dispatch("focus")
  await settle()
  check(cardsCalls().length === 2, "R9: a focus 10 s after the load does not refetch (got " + cardsCalls().length + ")")

  advance(21000)
  windowStub.dispatch("focus")
  await settle()
  check(cardsCalls().length === 3, "R9: a focus 31 s after the load refetches (got " + cardsCalls().length + ")")
  noRenderErrors("R9")

  const removedBefore = windowStub.removed.length
  const callsBefore = cardsCalls().length
  await unmount()
  check(windowStub.removed.length === removedBefore + 1, "R9: unmount removes the focus listener (removed " +
    (windowStub.removed.length - removedBefore) + ")")
  check(windowStub.count("focus") === 0, "R9: no focus listener survives unmount (got " + windowStub.count("focus") + ")")
  advance(60000)
  windowStub.dispatch("focus")
  await settle()
  check(cardsCalls().length === callsBefore, "R9: a focus after unmount asks nothing (got " +
    cardsCalls().length + " vs " + callsBefore + ")")
}

// ============================================== R9b focus before the first load lands
{
  await open({ neverResolve: true })
  check(cardsCalls().length === 1, "R9b: one GET /cards in flight")
  windowStub.dispatch("focus")
  await settle()
  check(cardsCalls().length === 2, "R9b: one focus adds at most one request, never two (got " +
    cardsCalls().length + ")")
  noRenderErrors("R9b")
  await unmount()
}

// ============================================================ R10 refresh failure keeps data
{
  const server = await open({})
  check(tiles().length === 7, "R10: the first load lands")
  server.state.failCards = "boom"
  await click("refresh", "refresh")
  check(tiles().length === 7, "R10: a failed refresh keeps the tiles (got " + tiles().length + ")")
  check(one("refresh-error") !== undefined, "R10: a failed refresh shows refresh-error")
  check(text(one("refresh-error")).includes("boom"), "R10: refresh-error carries the message")
  check(one("page-error") === undefined, "R10: a failed refresh does not replace the page with page-error")
  check(one("header-band") !== undefined, "R10: the header band survives a failed refresh")
  noRenderErrors("R10")
}

// ============================================================ R11 reserved controls
{
  await open({})
  const reserved = byId("reserved-control")
  check(reserved.length === 1, "R11: the page carries exactly one reserved control (got " + reserved.length + ")")
  for (const node of reserved) {
    const props = node.props
    check(props.disabled === true, "R11: " + props["data-id"] + " is disabled")
    check(props["aria-disabled"] === "true", "R11: " + props["data-id"] + " carries aria-disabled")
    check(props.type === "button", "R11: " + props["data-id"] + " is type=button")
    check(props.title === "Available in v0.2.0", "R11: " + props["data-id"] + " carries the tooltip")
    check(text(node).includes("v0.2.0"), "R11: " + props["data-id"] + " carries the v0.2.0 badge")
    const handlers = Object.keys(props).filter((key) => key.startsWith("on") && typeof props[key] === "function")
    check(handlers.length === 0, "R11: " + props["data-id"] + " has no handler (found " + JSON.stringify(handlers) + ")")
  }
  const only = reserved[0] || { props: {} }
  check(only.props["data-id"] === "sync-all", "R11: the header reserved control is sync-all")
  check(only.props["data-requirement"] === "R6", "R11: sync-all serves R6")
  check(Number((only.props.style || {}).opacity) === 0.6, "R11: the reserved control is muted")
  check((only.props.style || {}).cursor === "not-allowed", "R11: the reserved control shows the not-allowed cursor")
  noRenderErrors("R11")
}

// ======================================== R16 parent additions (OPS-14b review)
{
  await open({})
  const mismatchTexts = byId("chip-mismatch").map((node) => text(node))
  check(mismatchTexts.length === 1 && mismatchTexts[0] === "MISMATCH",
    "R16: the mismatch chip reads MISMATCH (got " + JSON.stringify(mismatchTexts) + ")")
  check(text(one("view-count")) === "7" && one("view-count").props["data-count"] === "7",
    "R16: the Cards tab shows its count 7")
  const typeItem = (value) => byId("filter-type").find((node) => node.props["data-value"] === value)
  await clickNode(typeItem("droplet"), "filter droplet on")
  check(Number(propsAt("filter-button")["data-active-count"]) === 1, "R16: the droplet filter is on")
  await clickNode(typeItem("droplet"), "filter droplet off")
  check(Number(propsAt("filter-button")["data-active-count"]) === 0,
    "R16: picking the active type again clears it")
  check(tiles().length === 7, "R16: the cleared type shows all 7 tiles (got " + tiles().length + ")")
  noRenderErrors("R16")

  await open({ cardsPayload: withoutStopped })
  const mutedStyle = (tab) => (chipOf(tab).props.style || {})
  check(Number(mutedStyle("stopped").opacity) < 1, "R16: the zero-count chip is muted")
  check(mutedStyle("running").opacity === undefined || Number(mutedStyle("running").opacity) === 1,
    "R16: a chip with cards is not muted")

  await open({ cardsPayload: EMPTY })
  check(byId("view-count").length === 0, "R16: the Cards tab hides its count at zero")
  noRenderErrors("R16 (empty)")
}

// ====================================================================== R12 selection
{
  await open({})
  const testidsOf = () => JSON.stringify(byId("ops-page").length === 0 ? [] :
    nodes().filter((node) => node.props && node.props["data-testid"])
      .map((node) => node.props["data-testid"]).sort())
  const before = testidsOf()
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder")
  check(propsAt("ops-page")["data-selected"] === "gms-recorder",
    "R12: a tile click selects its card (got " + JSON.stringify(propsAt("ops-page")["data-selected"]) + ")")
  await clickNode(tileOf("many-mounts"), "tile many-mounts")
  check(propsAt("ops-page")["data-selected"] === "many-mounts",
    "R12: a second click moves the selection (got " + JSON.stringify(propsAt("ops-page")["data-selected"]) + ")")
  check(testidsOf() === before, "R12: the placeholder dialog renders no element")
  noRenderErrors("R12")
}

// ==================================================== R13 read-only walk, R14 no errors
{
  check(recorded.length > 0, "R13: the walk recorded requests")
  const wrong = recorded.filter((call) => call.method !== "GET" || !call.path.startsWith("/cards"))
  check(wrong.length === 0, "R13: every request is a GET under /cards (offenders: " +
    JSON.stringify(wrong.slice(0, 5)) + ")")
  check(writes().length === 0, "R13: no rendered node carries data-write (got " + writes().length + ")")
  // Nothing can fire from a reserved control, so nothing it carries could ever write.
  const armed = byId("reserved-control").filter((node) =>
    Object.keys(node.props).some((key) => key.startsWith("on") && typeof node.props[key] === "function"))
  check(armed.length === 0, "R13: no reserved control carries a callable prop (got " + armed.length + ")")
  check(timerHits.length === 0, "R13: the page created no timer (got " + timerHits.length + ")")
  check(renderErrors.length === 0, "R14: no render error at the end of the walk")
  check(all((node) => node.error).length === 0, "R14: no component threw anywhere in the walk")
  console.log("recorded requests: " + recorded.length + " (all GET /cards: " +
    (wrong.length === 0) + ")")
}

// --------------------------------------------------------------------------- verdict
if (failures === 0) {
  console.log("PASS " + checks + " checks")
  process.exit(0)
}
console.log("FAILURES " + failures + " of " + checks + " checks")
process.exit(1)
