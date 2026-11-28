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
//: state updates that reached a component the last render no longer contained
const staleUpdates = []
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

const touched = new Set()

function slot() {
  const key = currentPath + "#" + hookIndex
  hookIndex += 1
  touched.add(key)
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
    if (found.dead) {
      // React warns about a state update on an unmounted component. The dialog's `alive`
      // flag is what keeps a late answer from ever reaching here; record it so a check can
      // see it.
      staleUpdates.push(true)
      return
    }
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

/**
 * React runs an effect's cleanup when its component unmounts (the dialog's Escape
 * listener is one of those); this renderer keeps slots by hook path, so a slot the last
 * pass did not touch belongs to a component that is gone.
 */
const sweepUnmounted = () => {
  for (const key of Array.from(slots.keys())) {
    if (touched.has(key)) continue
    const found = slots.get(key)
    if (found && found.cleanup) {
      try {
        found.cleanup()
      } catch (err) {
        renderErrors.push(err)
        check(false, "an unmount cleanup threw: " + (err && err.stack ? err.stack : err))
      }
    }
    if (found) found.dead = true
    slots.delete(key)
  }
}

const renderRoot = (element) => {
  currentPath = "root"
  hookIndex = 0
  touched.clear()
  tree = walk(element, "root")
  sweepUnmounted()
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
  // R13's walk: the page may not open a window from any control it renders (no navigation).
  opens: [],
  open(...args) {
    this.opens.push(args)
  },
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

// The dialog's Notes section renders the card's markdown through the SDK's chat
// renderer; the stub records the text it was handed so a check can compare it.
const markdownTexts = []

// The dialog's Copy button is the page's only clipboard write, so the harness owns a
// clipboard: every writeText call is recorded and nothing else may reach one.
const clipboardWrites = []
Object.defineProperty(globalThis, "navigator", {
  value: { clipboard: { writeText: (text) => { clipboardWrites.push(text) } } },
  configurable: true,
  writable: true
})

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
  MessageTextContent: (props) => {
    markdownTexts.push(props.text)
    return createElement("div", { "data-testid": "markdown" }, props.text)
  },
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

/** The API's payload for one card, read from the fixture the real API produced. */
const detailFixture = (name) => {
  try {
    return JSON.parse(readFileSync(join(FIXTURES, "detail-" + name + ".json"), "utf8"))
  } catch (err) {
    return null
  }
}

function fakeServer(options = {}) {
  const state = {
    calls: [],
    cards: options.cardsPayload || CARDS,
    delayMs: options.delayMs || 0,
    failCards: options.failCards || "",
    neverResolve: Boolean(options.neverResolve),
    release: null,
    // the per-card detail route (GET /cards/<name>)
    detailDelayMs: options.detailDelayMs || 0,
    detailFail: options.detailFail || "",
    detailNever: Boolean(options.detailNever),
    deferred: Boolean(options.deferred),
    detailPayloads: options.detailPayloads || null,
    pending: []
  }
  const ctx = {
    rest: (path, opts) => {
      const method = (opts && opts.method) || "GET"
      const call = { path, method, body: opts && opts.body }
      state.calls.push(call)
      recorded.push(call)
      if (path === "/cards") {
        if (state.failCards) return Promise.reject(new Error(state.failCards))
        if (state.neverResolve) {
          return new Promise((resolve, reject) => { state.release = { resolve, reject } })
        }
        if (state.delayMs > 0) {
          return new Promise((resolve) => realSetTimeout(() => resolve(state.cards), state.delayMs))
        }
        return Promise.resolve(state.cards)
      }
      const match = /^\/cards\/(.+)$/.exec(path)
      if (!match) return Promise.reject(new Error("no route " + method + " " + path))
      const cardName = decodeURIComponent(match[1])
      const payload = (state.detailPayloads && state.detailPayloads[cardName])
        ? state.detailPayloads[cardName]
        : detailFixture(cardName)
      if (!payload) return Promise.reject(new Error("404 GET " + path))
      if (state.detailFail) return Promise.reject(new Error(state.detailFail))
      if (state.deferred) {
        return new Promise((resolve, reject) => { state.pending.push({ name: cardName, resolve, reject }) })
      }
      if (state.detailNever) return new Promise(() => {})
      if (state.detailDelayMs > 0) {
        return new Promise((resolve) => realSetTimeout(() => resolve(payload), state.detailDelayMs))
      }
      return Promise.resolve(payload)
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
const detailCalls = () => calls().filter((call) => call.path.startsWith("/cards/"))
const tiles = () => byId("card-tile")
const tileNames = () => tiles().map((node) => node.props["data-name"])
const tileOf = (name) => tiles().find((node) => node.props["data-name"] === name)
const chipOf = (tab) => byId("status-tab").find((node) => node.props["data-tab"] === tab)
const writes = () => withProps((props) => props["data-write"] === "1")

/** A key press as the desktop window delivers it: every keydown listener gets it. */
async function keydown(key, label) {
  const list = (windowStub.listeners.keydown || []).slice()
  if (!list.length) {
    check(false, (label || "keydown " + key) + ": no keydown listener is registered")
    return
  }
  for (const handler of list) handler({ type: "keydown", key })
  await settle()
}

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
  markdownTexts.length = 0
  clipboardWrites.length = 0
  staleUpdates.length = 0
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
let dialogModel
try {
  pluginModule = await import(pathToFileURL(PLUGIN_PATH).href + "?t=" + Date.now())
  plugin = pluginModule.default
  core = pluginModule.core
  dialogModel = pluginModule.dialogModel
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

  // OPS-28: four condition toggles, Drift only right after Mismatch only
  check(byId("filter-toggle").length === 4,
    "R4: four condition toggles (got " + byId("filter-toggle").length + ")")
  check(JSON.stringify(byId("filter-toggle").map((node) => node.props["data-key"])) ===
    JSON.stringify(["staleOnly", "mismatchOnly", "driftOnly", "throwawayOnly"]),
    "R4: the toggle order is stale, mismatch, drift, throwaway (got " +
    JSON.stringify(byId("filter-toggle").map((node) => node.props["data-key"])) + ")")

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
  check(reserved.length === 0, "R11: the page itself carries no reserved control, only the dialog does (got " + reserved.length + ")")
  check(byId("reserved-badge").length === 0, "R11: no v0.2.0 badge on the page, so the version chip is the only version badge")
  check(byId("version-chip").length === 1, "R11: exactly one version chip")
  const syncish = all((node) => {
    const props = propsOf(node)
    return props && /sync|refresh/i.test(String(props["aria-label"] || ""))
  })
  check(syncish.length === 1 && syncish[0].props["data-testid"] === "refresh",
    "R11: exactly one sync control on the page, the refresh icon (got " + JSON.stringify(syncish.map((node) => node.props["data-testid"])) + ")")
  // OPS-28 replaced the v0.2.0 promise with the stored-data line: the tooltip is the
  // dialog model's refreshTitle, and the sync age now rides the notes banner.
  const title = String(propsAt("refresh").title)
  check(!title.includes("v0.2.0"), "R11: the sync icon's tooltip no longer promises cloud syncing in v0.2.0 (got " + JSON.stringify(title) + ")")
  check(title === dialogModel.refreshTitle(CARDS.summary),
    "R11: the refresh tooltip is dialogModel.refreshTitle(summary) (got " + JSON.stringify(title) + ")")
  check(title.startsWith("Re-reads the cards (it does not sync the cloud)."),
    "R11: the tooltip says the page does not sync the cloud (got " + JSON.stringify(title) + ")")
  check(title.includes("last sync 1h ago"), "R11: the tooltip carries the same sync line (got " + JSON.stringify(title) + ")")
  check(propsAt("refresh")["aria-label"] === "Refresh", "R11: the sync icon's aria-label stays Refresh")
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
  // OPS-15 replaced the placeholder with the real dialog, so this line no longer says
  // "renders no element": selecting a tile must mount the dialog for that name.
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder")
  check(propsAt("ops-page")["data-selected"] === "gms-recorder",
    "R12: a tile click selects its card (got " + JSON.stringify(propsAt("ops-page")["data-selected"]) + ")")
  await clickNode(tileOf("many-mounts"), "tile many-mounts")
  check(propsAt("ops-page")["data-selected"] === "many-mounts",
    "R12: a second click moves the selection (got " + JSON.stringify(propsAt("ops-page")["data-selected"]) + ")")
  check(one("card-dialog") !== undefined, "R12: the card dialog renders for the selected card")
  check(tiles().length === 7, "R12: the grid is still behind the dialog (got " + tiles().length + ")")
  noRenderErrors("R12")
}

// ================================================================== D1 open + frame
{
  const server = await open({ detailNever: true })
  const before = calls().length
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (never)")
  const asked = detailCalls()
  check(asked.length === 1,
    "D1: exactly one GET /cards/<name> (got " + JSON.stringify(asked.map((call) => call.method + " " + call.path)) + ")")
  check(asked.length === 1 && asked[0].method === "GET" && asked[0].path === "/cards/gms-recorder",
    "D1: the request is the encoded card path (got " + (asked[0] && asked[0].path) + ")")
  check(calls().length === before + 1, "D1: the tile click made exactly one request (got " +
    (calls().length - before) + ")")
  check(one("card-dialog") !== undefined, "D1: the dialog shell is already there while the detail is in flight")
  check(text(one("dialog-name")) === "gms-recorder", "D1: dialog-name is the name prop while loading (got " +
    JSON.stringify(text(one("dialog-name"))) + ")")
  check(one("dialog-close") !== undefined, "D1: dialog-close renders while loading")
  check(one("dialog-loading") !== undefined, "D1: dialog-loading renders while loading")
  check(one("dialog-meta") === undefined, "D1: no dialog-meta before the payload")
  check(one("dialog-error") === undefined, "D1: no dialog-error before the payload")
  noRenderErrors("D1")
  void server
}

// ===================================================================== D2 content
{
  check(typeof dialogModel === "object" && dialogModel !== null, "D2: the plugin exports dialogModel")
  const model = dialogModel || { mountRows: () => [], factRows: () => [], logRows: () => [], EMPTY: {} }
  const hasText = (value) => nodes().some((node) => node.text === value)
  const names = CARDS.cards.map((card) => card.name)
  check(names.length === 7, "D2: the fixture holds 7 cards (got " + names.length + ")")

  for (const name of names) {
    const fixture = JSON.parse(readFileSync(join(FIXTURES, "detail-" + name + ".json"), "utf8"))
    await open({})
    await clickNode(tileOf(name), "tile " + name)

    check(one("card-dialog") !== undefined, "D2: " + name + " opens the dialog")
    check(text(one("dialog-title")).trim() === name, "D2: " + name + " dialog-title has the name (got " +
      JSON.stringify(text(one("dialog-title"))) + ")")
    check(text(one("dialog-state")).trim() === core.stateLabel(fixture.card.state),
      "D2: " + name + " dialog-state reads " + core.stateLabel(fixture.card.state) + " (got " +
      JSON.stringify(text(one("dialog-state"))) + ")")
    const purpose = one("dialog-purpose")
    check(Boolean(fixture.card.purpose) === Boolean(purpose),
      "D2: " + name + " dialog-purpose present exactly when the fixture has a purpose")
    if (purpose) {
      check(text(purpose).trim() === fixture.card.purpose,
        "D2: " + name + " dialog-purpose text (got " + JSON.stringify(text(purpose)) + ")")
    }

    // Notes: the card's markdown goes to the chat renderer, unwrapped
    if (fixture.card.notes) {
      check(markdownTexts.includes(fixture.card.notes),
        "D2: " + name + " hands the fixture notes to MessageTextContent")
      check(within(one("dialog-notes"), "markdown").length === 1,
        "D2: " + name + " renders the markdown component inside dialog-notes")
    } else {
      check(text(one("dialog-notes")).includes("No notes yet"),
        "D2: " + name + " notes empty text (got " + JSON.stringify(text(one("dialog-notes"))) + ")")
      check(text(one("dialog-notes")).includes("hermes ops set " + name + " --notes"),
        "D2: " + name + " empty notes names the CLI")
    }

    // Mounts
    const expectedMounts = model.mountRows(fixture.card)
    check(byId("mount-row").length === expectedMounts.length, "D2: " + name + " mount-row count is " +
      expectedMounts.length + " (got " + byId("mount-row").length + ")")
    if (expectedMounts.length === 0) {
      check(hasText("No product recorded on this card."), "D2: " + name + " shows the empty mounts text")
    }

    // Activity
    check(byId("activity-row").length === fixture.log.length, "D2: " + name + " activity-row count is " +
      fixture.log.length + " (got " + byId("activity-row").length + ")")
    for (const row of byId("activity-row")) {
      const kind = within(row, "activity-kind")
      const body = within(row, "activity-text")
      check(kind.length === 1 && text(kind[0]).trim().length > 0, "D2: " + name + " every row has activity-kind")
      check(body.length === 1 && text(body[0]).trim().length > 0, "D2: " + name + " every row has activity-text")
    }
    noRenderErrors("D2 " + name)
  }

  // the mismatch flag shows both tags
  await open({})
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (mismatch)")
  const chips = byId("mount-mismatch").map((node) => text(node))
  check(chips.length === 2, "D2: gms-recorder carries two mount-mismatch chips (got " + chips.length + ")")
  check(chips.every((chip) => chip.includes("82ddc55") && chip.includes("9f3a1c2")),
    "D2: the mismatch chips carry both tags (got " + JSON.stringify(chips) + ")")
  noRenderErrors("D2 mismatch")

  // an empty log reads as the empty sentence
  const quiet = JSON.parse(readFileSync(join(FIXTURES, "detail-quiet-box.json"), "utf8"))
  await open({ detailPayloads: { "quiet-box": { ...quiet, log: [], log_total: 0 } } })
  await clickNode(tileOf("quiet-box"), "tile quiet-box (empty log)")
  check(byId("activity-row").length === 0, "D2: an empty log draws no activity-row")
  check(hasText("No activity yet."), "D2: an empty log shows the empty activity text")
  noRenderErrors("D2 empty log")
}

// ====================================================================== D3 footer
{
  const base = JSON.parse(readFileSync(join(FIXTURES, "detail-gms-recorder.json"), "utf8"))
  const rows = []
  for (let index = 0; index < 50; index += 1) {
    rows.push({ ...base.log[index % base.log.length], id: 1000 + index })
  }
  const big = { ...base, log: rows, log_total: 120 }
  await open({ detailPayloads: { "gms-recorder": big } })
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (50 of 120)")
  check(byId("activity-row").length === 50, "D3: the served log draws 50 rows (got " + byId("activity-row").length + ")")
  check(one("activity-footer") !== undefined, "D3: more rows than shown draws the footer")
  check(text(one("activity-footer")).trim() ===
    "Showing the latest 50 of 120. Read the rest with: hermes ops log gms-recorder --limit 120",
    "D3: the footer text (got " + JSON.stringify(text(one("activity-footer"))) + ")")
  noRenderErrors("D3 footer")

  await open({})
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (whole log)")
  check(one("activity-footer") === undefined, "D3: the unmodified fixture has no footer")
  noRenderErrors("D3 no footer")
}

// ================================================================= D4 facts rail
{
  const fixture = JSON.parse(readFileSync(join(FIXTURES, "detail-gms-recorder.json"), "utf8"))
  await open({})
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder")
  const expected = dialogModel.factRows(fixture, Date.now())
  const rows = byId("fact-row")
  check(rows.length === 21, "D4: twenty-one fact rows (got " + rows.length + ")")
  // The order is S5 section 3's, pinned literally here: deriving it from factRows would
  // let a swapped pair of rows agree with itself.
  const expectedKeys = [
    "state", "type", "account", "region", "size_slug", "cpu_count", "ram_mb", "storage_gb",
    "disk_used_gb", "address", "route", "login", "key_pointer", "keep", "rates", "dollars",
    "observed", "how", "incarnations", "created", "updated"
  ]
  check(JSON.stringify(rows.map((node) => node.props["data-key"])) === JSON.stringify(expectedKeys),
    "D4: the data-keys are the rail's order (got " +
    JSON.stringify(rows.map((node) => node.props["data-key"])) + ")")
  rows.forEach((node, index) => {
    const label = within(node, "fact-label")[0]
    check(Boolean(label) && text(label).trim() === expected[index].label,
      "D4: row " + expected[index].key + " label is " + expected[index].label)
  })
  const valueOf = (key) => {
    const row = rows.find((node) => node.props["data-key"] === key)
    const value = row ? within(row, "fact-value")[0] : null
    return value ? text(value).trim() : ""
  }
  check(valueOf("address") === "10.0.0.4", "D4: Address 10.0.0.4 (got " + valueOf("address") + ")")
  check(valueOf("rates") === "$1.20/day running \u00b7 $1.20/day stopped (manual)",
    "D4: Rates (got " + JSON.stringify(valueOf("rates")) + ")")
  check(valueOf("dollars") === "$1.20/day", "D4: $/day now (got " + JSON.stringify(valueOf("dollars")) + ")")
  check(valueOf("incarnations") === "1 \u00b7 d-1 \u00b7 started 2026-11-27T09:00:00Z",
    "D4: Incarnations (got " + JSON.stringify(valueOf("incarnations")) + ")")
  check((one("dialog-meta").props.style || {}).width === "18rem", "D4: the rail is 18rem wide (got " +
    JSON.stringify((one("dialog-meta").props.style || {}).width) + ")")
  const frame = one("card-dialog").props.style || {}
  check(frame.width === "min(1180px, 92vw)", "D4: the frame width (got " + JSON.stringify(frame.width) + ")")
  check(frame.height === "min(780px, 88vh)", "D4: the frame height (got " + JSON.stringify(frame.height) + ")")
  noRenderErrors("D4")

  await open({})
  await clickNode(tileOf("naked-run"), "tile naked-run")
  const nakedRow = byId("fact-row").find((node) => node.props["data-key"] === "dollars")
  check(Boolean(nakedRow) && text(within(nakedRow, "fact-value")[0]).trim() === "?",
    "D4: naked-run $/day now is ?")
  noRenderErrors("D4 naked")
}

// =================================================================== D5 edit+copy
{
  const fixture = JSON.parse(readFileSync(join(FIXTURES, "detail-gms-recorder.json"), "utf8"))
  await open({})
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder")
  check(text(one("edit-command")) === fixture.command, "D5: edit-command is the fixture command (got " +
    JSON.stringify(text(one("edit-command"))) + ")")
  check(clipboardWrites.length === 0, "D5: nothing was written to the clipboard yet")
  const iconOf = () => {
    const kids = flatten(one("copy-command"))
    const icon = kids.find((node) => node.props && node.props["data-icon"])
    return icon ? icon.props["data-icon"] : ""
  }
  check(iconOf() === "copy", "D5: the copy button starts as the copy icon (got " + iconOf() + ")")
  const before = calls().length
  await click("copy-command", "copy command")
  check(clipboardWrites.length === 1 && clipboardWrites[0] === fixture.command,
    "D5: the click wrote the command exactly once (got " + JSON.stringify(clipboardWrites) + ")")
  check(calls().length === before, "D5: the copy made no request (got " + (calls().length - before) + ")")
  check(iconOf() === "check", "D5: after the copy the icon is check (got " + iconOf() + ")")
  noRenderErrors("D5")

  await open({ detailNever: true })
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (never)")
  check(one("copy-command") === undefined, "D5: no copy button while the detail is in flight")
  check(one("edit-command") === undefined, "D5: no edit command while the detail is in flight")
  noRenderErrors("D5 loading")
}

// ==================================================================== D6 actions
{
  await open({})
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder")
  const grid = one("actions-grid")
  check(Boolean(grid), "D6: the actions grid renders")
  const inside = grid ? within(grid, "action-button") : []
  check(inside.length === 6, "D6: six action buttons inside actions-grid (got " + inside.length + ")")
  check(JSON.stringify(inside.map((node) => node.props["data-id"])) ===
    JSON.stringify(["sync", "check", "ssh", "tunnel", "start", "stop"]),
    "D6: the order is sync, check, ssh, tunnel, start, stop (got " +
    JSON.stringify(inside.map((node) => node.props["data-id"])) + ")")
  const fixture = JSON.parse(readFileSync(join(FIXTURES, "detail-gms-recorder.json"), "utf8"))
  const models = dialogModel.actionButtons(fixture)
  inside.forEach((node, index) => {
    const props = node.props
    const model = models[index]
    const id = props["data-id"]
    check(props.type === "button", "D6: " + id + " is type=button")
    check(text(node).includes(model.label), "D6: " + id + " carries its label " + model.label)
    check(within(node, "reserved-badge").length === 0 && !text(node).includes("v0.2.0"),
      "D6: " + id + " carries no v0.2.0 badge any more")
    const icon = flatten(node).find((each) => each.props && each.props["data-icon"])
    check(Boolean(icon) && icon.props["data-icon"] === model.icon,
      "D6: " + id + " draws its own icon " + model.icon + " (got " + (icon && icon.props["data-icon"]) + ")")
    const handlers = Object.keys(props).filter((key) => key.startsWith("on") && typeof props[key] === "function")
    if (model.command) {
      check(props.disabled === undefined, "D6: " + id + " is enabled (it has a command)")
      check(props["aria-disabled"] === undefined, "D6: " + id + " carries no aria-disabled when enabled")
      check(props.title === model.command, "D6: " + id + " tooltips its command (got " + JSON.stringify(props.title) + ")")
      check(typeof props.onClick === "function", "D6: " + id + " has a click handler")
    } else {
      check(props.disabled === true, "D6: " + id + " is disabled (the state forbids the verb)")
      check(props["aria-disabled"] === "true", "D6: " + id + " carries aria-disabled")
      check(props.title === model.reason, "D6: " + id + " tooltips the API's reason (got " + JSON.stringify(props.title) + ")")
      check(handlers.length === 0, "D6: " + id + " has no handler (found " + JSON.stringify(handlers) + ")")
    }
  })
  check(text(one("actions-hint")).trim() === dialogModel.EMPTY.actions,
    "D6: the actions hint is dialogModel.EMPTY.actions (got " + JSON.stringify(text(one("actions-hint"))) + ")")
  check(text(one("actions-hint")).trim() ===
    "Copies the command: paste it in a terminal. The page never runs one.",
    "D6: the hint says the page copies, never runs (got " + JSON.stringify(text(one("actions-hint"))) + ")")
  // The ReservedButton component stays defined; the dialog no longer renders it.
  check(byId("reserved-control").length === 0,
    "D6: the dialog renders no reserved control any more (got " + byId("reserved-control").length + ")")
  const inDialog = new Set(flatten(one("card-dialog")))
  const outside = byId("reserved-control").filter((node) => !inDialog.has(node))
  check(outside.length === 0,
    "D6: every reserved control is inside the dialog; the page has none outside it (got " +
    JSON.stringify(outside.map((node) => node.props["data-id"])) + ")")
  noRenderErrors("D6")
}

// ===================================================================== D7 closing
{
  await open({})
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder")
  check(windowStub.count("keydown") === 1, "D7: one keydown listener while the dialog is open (got " +
    windowStub.count("keydown") + ")")

  await keydown("Escape", "Escape")
  check(propsAt("ops-page")["data-selected"] === "", "D7: Escape clears the selection (got " +
    JSON.stringify(propsAt("ops-page")["data-selected"]) + ")")
  check(one("card-dialog") === undefined, "D7: Escape closes the dialog")
  check(windowStub.removed.some((entry) => entry.type === "keydown"),
    "D7: closing removed the keydown listener (removed " + JSON.stringify(windowStub.removed.map((e) => e.type)) + ")")
  check(windowStub.count("keydown") === 0, "D7: no keydown listener survives the close (got " +
    windowStub.count("keydown") + ")")

  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (close button)")
  check(one("card-dialog") !== undefined, "D7: the dialog reopens")
  await click("dialog-close", "close button")
  check(one("card-dialog") === undefined, "D7: the close button closes the dialog")
  check(propsAt("ops-page")["data-selected"] === "", "D7: the close button clears the selection")

  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (backdrop)")
  const backdrop = one("dialog-backdrop")
  check(Boolean(backdrop), "D7: the backdrop renders")
  backdrop.props.onClick({ target: backdrop, currentTarget: backdrop, stopPropagation() {} })
  await settle()
  check(one("card-dialog") === undefined, "D7: a backdrop click on the backdrop itself closes")

  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (inner click)")
  const inner = one("dialog-backdrop")
  inner.props.onClick({ target: { tagName: "SPAN" }, currentTarget: inner, stopPropagation() {} })
  await settle()
  check(one("card-dialog") !== undefined, "D7: a click inside the dialog does not close it")

  await keydown("Enter", "Enter")
  check(one("card-dialog") !== undefined, "D7: Enter does not close the dialog")
  await keydown("esc", "esc")
  check(one("card-dialog") !== undefined, "D7: 'esc' is not the close key")

  await keydown("Escape", "Escape again")
  check(one("card-dialog") === undefined, "D7: Escape closes it again")
  noRenderErrors("D7")
}

// ====================================================== D8 failure and late answers
{
  await open({ detailFail: "boom" })
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (failing detail)")
  check(one("card-dialog") !== undefined, "D8: the dialog stays after a failed detail")
  check(one("dialog-error") !== undefined, "D8: dialog-error renders")
  check(text(one("dialog-error")).includes("boom"), "D8: dialog-error carries the message (got " +
    JSON.stringify(text(one("dialog-error"))).slice(0, 160) + ")")
  check(text(one("dialog-error")).includes("quit and reopen Hermes"),
    "D8: dialog-error carries the restart hint")
  check(one("dialog-meta") === undefined, "D8: no rail after a failure")
  noRenderErrors("D8 fail")
  await click("dialog-close", "close after a failure")
  check(one("card-dialog") === undefined, "D8: close still works after a failure")

  // a late answer for the previous card is ignored
  const server = await open({ deferred: true })
  await clickNode(tileOf("gms-recorder"), "tile A")
  check(server.state.pending.length === 1, "D8: A's detail is in flight (got " + server.state.pending.length + ")")
  await click("dialog-close", "close A")
  await clickNode(tileOf("many-mounts"), "tile B")
  check(server.state.pending.length === 2, "D8: B's detail is in flight (got " + server.state.pending.length + ")")
  server.state.pending[1].resolve(JSON.parse(readFileSync(join(FIXTURES, "detail-many-mounts.json"), "utf8")))
  await settle()
  check(text(one("dialog-title")).trim() === "many-mounts", "D8: B's data is shown (got " +
    JSON.stringify(text(one("dialog-title"))) + ")")
  server.state.pending[0].resolve(JSON.parse(readFileSync(join(FIXTURES, "detail-gms-recorder.json"), "utf8")))
  await settle()
  check(staleUpdates.length === 0,
    "D8: A's late answer never reached the closed dialog (stale state updates: " +
    staleUpdates.length + ")")
  check(text(one("dialog-title")).trim() === "many-mounts",
    "D8: A's late answer did not replace B's data (got " + JSON.stringify(text(one("dialog-title"))) + ")")
  noRenderErrors("D8 late")
}

// ============================================ D10 parent additions (OPS-15 review)
{
  await open({ detailFail: "boom" })
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (failing detail, D10)")
  check(byId("dialog-loading").length === 0, "D10: no loader once the detail request has failed")

  await open({})
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder (D10)")
  const detailFx = JSON.parse(readFileSync(join(FIXTURES, "detail-gms-recorder.json"), "utf8"))
  const grid = one("actions-grid")
  check(grid && grid.props.style.gridTemplateColumns === "1fr 1fr",
    "D10: the actions are a two-column grid (got " + (grid && grid.props.style.gridTemplateColumns) + ")")
  const keys = byId("fact-row").map((node) => node.props["data-key"])
  const values = byId("fact-value")
  const titleOf = (key) => values[keys.indexOf(key)].props.title
  check(titleOf("observed") === detailFx.card.last_observed_at,
    "D10: Last observed carries its ISO stamp as a tooltip (got " + titleOf("observed") + ")")
  check(titleOf("created") === detailFx.card.created_at,
    "D10: Created carries its ISO stamp as a tooltip (got " + titleOf("created") + ")")
  check(titleOf("state") === undefined, "D10: the State row has no tooltip")
  check(one("dialog-state").props.style.color === core.STATE_COLOR.running,
    "D10: the title chip uses the running colour (got " + one("dialog-state").props.style.color + ")")
  check(text(one("dialog-type")).trim() === "droplet",
    "D10: the header band names the type (got " + JSON.stringify(text(one("dialog-type"))) + ")")
  const line = (row) => row.field + ": " + (row.old == null ? "-" : row.old) + " -> " + (row.new == null ? "-" : row.new)
  const texts = byId("activity-text").map((node) => text(node).trim())
  check(texts.length === detailFx.log.length && texts[0] === line(detailFx.log[0]) &&
    texts[texts.length - 1] === line(detailFx.log[detailFx.log.length - 1]),
    "D10: the activity keeps the API's newest-first order (got " + JSON.stringify(texts.slice(0, 2)) + ")")
  noRenderErrors("D10")
}

// ============================================================== D9 read-only walk
{
  await open({})
  await clickNode(tileOf("gms-recorder"), "tile gms-recorder")
  const before = calls().length
  const navBefore = hostStub.last
  const buttons = within(one("actions-grid"), "action-button")
  check(buttons.length === 6, "D9: the dialog's six action buttons are there to click")
  const enabledCount = buttons.filter((node) => typeof node.props.onClick === "function").length
  for (const node of buttons) {
    const handler = node.props.onClick
    if (typeof handler === "function") {
      try {
        handler({ preventDefault() {}, stopPropagation() {} })
      } catch (err) {
        check(false, "D9: clicking " + node.props["data-id"] + " threw: " + (err && err.message))
      }
    }
  }
  await settle()
  check(calls().length === before, "D9: the six dialog action buttons asked for nothing (got " +
    (calls().length - before) + ")")
  check(hostStub.last === navBefore, "D9: no action button navigated (host.last " + hostStub.last + ")")
  check(clipboardWrites.length === enabledCount,
    "D9: each enabled action button wrote its command exactly once (got " + clipboardWrites.length +
    " for " + enabledCount + " enabled)")
  // the Copy button is the one other thing a user can press in the dialog: one clipboard
  // write, still no request
  const afterActions = clipboardWrites.length
  await click("copy-command", "copy command")
  check(calls().length === before, "D9: Copy asks for nothing (got " + (calls().length - before) + ")")
  check(clipboardWrites.length === afterActions + 1, "D9: Copy wrote the command exactly once (got " +
    clipboardWrites.length + ")")
  const wrong = recorded.filter((call) => call.method !== "GET" || !call.path.startsWith("/cards"))
  check(recorded.length > 0 && wrong.length === 0,
    "D9: every recorded request of the walk is a GET under /cards (offenders: " +
    JSON.stringify(wrong.slice(0, 5)) + ")")
  noRenderErrors("D9")
}

// ================================ E1 OPS-17: header, cards row, notes banner, New instance
{
  await open({})
  const header = one("header-band")
  check(Boolean(header), "E1: the header band renders")
  const inHeader = (id) => within(header, id)
  check(inHeader("header-title").length === 1 && text(inHeader("header-title")[0]).trim() === "Ops",
    "E1: the header band holds the title Ops")
  const chipNode = inHeader("version-chip")[0]
  check(Boolean(chipNode) && text(chipNode).trim() === "v" + core.VERSION,
    "E1: the version chip reads v + the plugin version (got " + JSON.stringify(chipNode && text(chipNode)) + ")")
  const order = flatten(header).map((node) => (propsOf(node) || {})["data-testid"]).filter(Boolean)
  check(order.indexOf("header-title") < order.indexOf("version-chip"),
    "E1: the header order is title, then version chip (got " + JSON.stringify(order) + ")")
  check(inHeader("fleet-summary").length === 0 && inHeader("refresh").length === 0 &&
    inHeader("new-instance").length === 0,
    "E1: the header band holds no fleet line, no Refresh and no New instance")
  check(inHeader("reserved-control").length === 0, "E1: no Sync all in the header band: there is one sync icon, in the Cards row")

  const row = one("cards-row")
  check(Boolean(row), "E1: the Cards row renders")
  const rowIds = flatten(row).map((node) => (propsOf(node) || {})["data-testid"]).filter(Boolean)
  check(rowIds.indexOf("tab-strip") >= 0 && rowIds.indexOf("tab-strip") < rowIds.indexOf("refresh") &&
    rowIds.indexOf("refresh") + 1 === rowIds.indexOf("new-instance"),
    "E1: the row is tab strip, Refresh, New instance, in that order (got " + JSON.stringify(rowIds) + ")")
  const newProps = propsAt("new-instance")
  check(newProps.variant === "default" && text(one("new-instance")).includes("New instance"),
    "E1: New instance is the default (blue) button with its label (got " + JSON.stringify(newProps.variant) + ")")
  check(flatten(one("new-instance")).some((node) => node.props && node.props["data-icon"] === "add"),
    "E1: New instance carries the plus icon")
  check(String((one("cards-row").props.style || {}).display) === "flex" &&
    (flatten(one("cards-row")).find((node) => node.props && node.props.style &&
      node.props.style.marginLeft === "auto") !== undefined),
    "E1: Refresh and New instance sit at the right end of the row (margin-left auto)")

  const banner = one("notes-banner")
  check(Boolean(banner), "E1: the notes banner renders")
  check(text(one("notes-text")) === dialogModel.BANNER_TEXT && text(one("notes-text")).includes("You don't run the cards"),
    "E1: the banner says the agent runs the cards")
  const fleet = within(banner, "fleet-summary")
  check(fleet.length === 1 && fleet[0].props["data-parts"] === core.fleetParts(CARDS.summary).join(" | "),
    "E1: the fleet line is inside the banner (data-parts " + JSON.stringify(fleet[0] && fleet[0].props["data-parts"]) + ")")
  check(text(fleet[0]).includes("fleet $") && text(fleet[0]).includes("unpriced"),
    "E1: the fleet line shows the cost and the unpriced count (got " + JSON.stringify(text(fleet[0])) + ")")
  const before = calls().length
  await click("banner-dismiss", "Got it")
  check(one("notes-banner") === undefined && one("fleet-summary") === undefined,
    "E1: Got it hides the banner and the fleet line")
  check(calls().length === before, "E1: Got it made no request")
  check(tiles().length === 7 && one("cards-row") !== undefined, "E1: the rest of the page stays")
  await click("refresh", "refresh after Got it")
  check(one("notes-banner") === undefined, "E1: a Refresh does not bring the banner back")
  noRenderErrors("E1")

  await open({})
  check(one("notes-banner") !== undefined, "E1: a fresh open shows the banner again (session-only hide)")
  noRenderErrors("E1 reopen")
}

{
  await open({ cardsPayload: EMPTY })
  check(one("notes-banner") !== undefined && one("new-instance") !== undefined,
    "E2: the banner and New instance render over an empty store")
  check(text(one("fleet-summary")).includes("$0.00"), "E2: the empty store shows the fleet $0.00 line")
  noRenderErrors("E2")
}

{
  await open({})
  check(one("new-instance-dialog") === undefined, "E3: no New instance dialog before the click")
  const before = calls().length
  await click("new-instance", "New instance")
  check(one("new-instance-dialog") !== undefined, "E3: New instance opens the dialog")
  check(text(one("new-instance-title")).trim() === "New instance", "E3: the dialog title")
  check(text(one("new-instance-intro")) === dialogModel.NEW_INSTANCE.intro &&
    text(one("new-instance-intro")).includes("does not create cards"),
    "E3: the dialog says the page does not create cards")
  check(text(one("new-instance-command")) === dialogModel.NEW_INSTANCE.command &&
    text(one("new-instance-command")).startsWith("hermes ops add <name> --type ec2|droplet"),
    "E3: the dialog shows the hermes ops add template (got " + JSON.stringify(text(one("new-instance-command"))) + ")")
  check(calls().length === before, "E3: opening the dialog made no request (got " + (calls().length - before) + ")")
  check(writes().length === 0, "E3: nothing in the dialog is a write")

  check(clipboardWrites.length === 0, "E4: nothing was copied yet")
  const iconOf = () => {
    const found = flatten(one("new-instance-copy")).find((node) => node.props && node.props["data-icon"])
    return found ? found.props["data-icon"] : ""
  }
  check(iconOf() === "copy", "E4: the copy button starts as the copy icon")
  await click("new-instance-copy", "copy the template")
  check(clipboardWrites.length === 1 && clipboardWrites[0] === dialogModel.NEW_INSTANCE.command,
    "E4: Copy wrote exactly the template, once (got " + JSON.stringify(clipboardWrites) + ")")
  check(iconOf() === "check", "E4: after Copy the icon is check")
  check(calls().length === before, "E4: Copy made no request")

  await click("new-instance-close", "close button")
  check(one("new-instance-dialog") === undefined, "E5: the close button closes it")
  await click("new-instance", "New instance again")
  await keydown("Escape", "Escape")
  check(one("new-instance-dialog") === undefined, "E5: Escape closes it")
  await click("new-instance", "New instance a third time")
  const backdrop = one("new-instance-backdrop")
  const inner = one("new-instance-dialog")
  backdrop.props.onClick({ target: inner, currentTarget: backdrop, stopPropagation() {} })
  await settle()
  check(one("new-instance-dialog") !== undefined, "E5: a click inside the dialog does not close it")
  backdrop.props.onClick({ target: backdrop, currentTarget: backdrop, stopPropagation() {} })
  await settle()
  check(one("new-instance-dialog") === undefined, "E5: a click on the backdrop itself closes it")
  check(one("card-dialog") === undefined, "E5: the card dialog never opened")
  check(clipboardWrites.length === 1, "E5: closing wrote nothing to the clipboard")
  noRenderErrors("E3-E5")
}

// ============================================ A95 OPS-28: the stored-data page (render)
{
  await open({})
  const banner = one("notes-banner")
  check(Boolean(banner), "A95: the notes banner renders")
  const line = within(banner, "sync-summary")
  check(line.length === 1, "A95: the banner carries one sync-summary line (got " + line.length + ")")
  const age = within(banner, "sync-age")[0]
  check(Boolean(age) && text(age) === "last sync 1h ago",
    "A95: the sync line reads 'last sync 1h ago' (got " + JSON.stringify(age && text(age)) + ")")
  check(Boolean(age) && age.props["data-tone"] === "muted",
    "A95: a fresh sync is muted (got " + (age && age.props["data-tone"]) + ")")
  const attention = within(banner, "sync-attention")[0]
  check(Boolean(attention) && text(attention) === "  |  2 untracked  |  1 drifted",
    "A95: the attention parts are joined by '  |  ' after the sync line (got " +
    JSON.stringify(attention && text(attention)) + ")")
  const bannerIds = flatten(banner).map((node) => (propsOf(node) || {})["data-testid"]).filter(Boolean)
  check(bannerIds.indexOf("fleet-summary") >= 0 &&
    bannerIds.indexOf("fleet-summary") < bannerIds.indexOf("sync-summary"),
    "A95: the sync line follows the unchanged fleet line (got " + JSON.stringify(bannerIds) + ")")

  // the drifted tile and the dead tile
  check(byId("chip-drift").length === 1, "A95: exactly one DRIFT chip (got " + byId("chip-drift").length + ")")
  const driftChip = within(tileOf("gms-recorder"), "chip-drift")[0]
  check(Boolean(driftChip) && text(driftChip) === "DRIFT",
    "A95: the drifted tile carries DRIFT (got " + JSON.stringify(driftChip && text(driftChip)) + ")")
  check(Boolean(driftChip) && (driftChip.props.style || {}).color === "#d29922",
    "A95: the DRIFT chip is amber (got " + JSON.stringify(driftChip && driftChip.props.style) + ")")
  check(Boolean(driftChip) && (driftChip.props.style || {}).fontWeight === 600,
    "A95: the DRIFT chip uses the mismatch chip's weight")
  check(byId("chip-dead").length === 1, "A95: exactly one dead mark (got " + byId("chip-dead").length + ")")
  const deadChip = within(tileOf("old-ec2"), "chip-dead")[0]
  check(Boolean(deadChip) && text(deadChip) === "dead",
    "A95: the dead tile carries 'dead' (got " + JSON.stringify(deadChip && text(deadChip)) + ")")
  check(Boolean(deadChip) && (deadChip.props.style || {}).color ===
    "var(--ui-text-quaternary, var(--muted-foreground))",
    "A95: the dead mark is muted (got " + JSON.stringify(deadChip && deadChip.props.style) + ")")
  const gmsIds = flatten(tileOf("gms-recorder")).map((node) => (propsOf(node) || {})["data-testid"]).filter(Boolean)
  check(gmsIds.indexOf("chip-mismatch") + 1 === gmsIds.indexOf("chip-drift"),
    "A95: DRIFT follows MISMATCH (got " + JSON.stringify(gmsIds) + ")")
  const oldIds = flatten(tileOf("old-ec2")).map((node) => (propsOf(node) || {})["data-testid"]).filter(Boolean)
  check(oldIds.indexOf("chip-observed") + 1 === oldIds.indexOf("chip-dead"),
    "A95: the dead mark follows the observed chip (got " + JSON.stringify(oldIds) + ")")
  check(within(tileOf("gms-recorder"), "chip-dead").length === 0, "A95: an alive tile has no dead mark")
  for (const name of ["quiet-box", "draft-box", "gone-box", "naked-run", "many-mounts"]) {
    check(within(tileOf(name), "chip-drift").length === 0, "A95: " + name + " is not drifted")
    check(within(tileOf(name), "chip-dead").length === 0, "A95: " + name + " is not dead")
  }

  // the untracked list, below the grid and independent of the tab and the filters
  const section = one("untracked-section")
  check(Boolean(section), "A95: the untracked section renders")
  const label = within(section, "untracked-label")[0]
  check(Boolean(label) && text(label).trim() === "Untracked (2)",
    "A95: the label is Untracked (N) with the full count (got " + JSON.stringify(label && text(label)) + ")")
  const rows = within(section, "untracked-row")
  check(rows.length === 2, "A95: one row per untracked instance (got " + rows.length + ")")
  const rowLabels = rows.map((row) => text(within(row, "untracked-row-label")[0]))
  check(rowLabels[0] === "d-900  droplet prod/ap-southeast-1  s-1vcpu-1gb  stopped  -",
    "A95: the first row label (got " + JSON.stringify(rowLabels[0]) + ")")
  check(rowLabels[1] === "i-900  ec2 prod/ap-southeast-1  t3.micro  running  $0.01/day",
    "A95: the second row label (got " + JSON.stringify(rowLabels[1]) + ")")
  const copies = within(section, "untracked-copy")
  check(copies.length === 2, "A95: one copy button per row (got " + copies.length + ")")
  check(copies.every((node) => String(node.props.title).includes("<name>")),
    "A95: the copy tooltip says the owner picks the name")
  check(within(section, "untracked-more").length === 0, "A95: two rows fit the limit, so no more line")
  const beforeCopy = calls().length
  const navBeforeCopy = hostStub.last
  await clickNode(copies[0], "A95 untracked copy")
  check(clipboardWrites.length === 1 && clipboardWrites[0] === "hermes ops adopt d-900 <name>",
    "A95: the copy button writes the adopt command (got " + JSON.stringify(clipboardWrites) + ")")
  check(calls().length === beforeCopy, "A95: the untracked copy made no request")
  check(hostStub.last === navBeforeCopy, "A95: the untracked copy did not navigate")
  const copiedIcon = flatten(within(one("untracked-section"), "untracked-copy")[0])
    .find((node) => node.props && node.props["data-icon"])
  check(Boolean(copiedIcon) && copiedIcon.props["data-icon"] === "check",
    "A95: the copied row shows the check icon (got " + (copiedIcon && copiedIcon.props["data-icon"]) + ")")

  // Drift only, then Clear filters
  const toggle = (key) => byId("filter-toggle").find((node) => node.props["data-key"] === key)
  check(Boolean(toggle("driftOnly")) && text(toggle("driftOnly")).includes("Drift only"),
    "A95: the funnel carries a Drift only toggle")
  await clickNode(toggle("driftOnly"), "filter driftOnly")
  check(JSON.stringify(tileNames()) === JSON.stringify(["gms-recorder"]),
    "A95: Drift only leaves the drifted card (got " + JSON.stringify(tileNames()) + ")")
  check(Number(propsAt("filter-button")["data-active-count"]) === 1, "A95: Drift only counts as one filter")
  check(byId("filter-dot").length === 1, "A95: the funnel dot lights up")
  check(within(one("untracked-section"), "untracked-row").length === 2,
    "A95: the untracked section ignores the filters")
  await click("filter-clear", "clear filters")
  check(tiles().length === 7, "A95: Clear filters restores the seven tiles (got " + tiles().length + ")")
  check(Number(propsAt("filter-button")["data-active-count"]) === 0, "A95: Clear filters resets the funnel")
  // and it ignores the status tab too
  await clickNode(chipOf("destroyed"), "chip destroyed")
  check(JSON.stringify(tileNames()) === JSON.stringify(["gone-box"]), "A95: the destroyed tab shows gone-box")
  check(within(one("untracked-section"), "untracked-row").length === 2,
    "A95: the untracked section ignores the status tab")
  await clickNode(chipOf("all"), "chip all")
  noRenderErrors("A95")

  // a fresh store: never synced, amber, no untracked section
  await open({ cardsPayload: EMPTY })
  const emptyAge = within(one("notes-banner"), "sync-age")[0]
  check(Boolean(emptyAge) && text(emptyAge) === "never synced: hermes ops sync",
    "A95: an empty store says never synced (got " + JSON.stringify(emptyAge && text(emptyAge)) + ")")
  check(Boolean(emptyAge) && emptyAge.props["data-tone"] === "amber",
    "A95: never synced is amber (got " + (emptyAge && emptyAge.props["data-tone"]) + ")")
  check(within(one("notes-banner"), "sync-attention").length === 0,
    "A95: an empty store has no attention parts")
  check(one("untracked-section") === undefined, "A95: an empty store has no untracked section")
  noRenderErrors("A95 empty")

  // a stale sync: same text, amber
  await open({ cardsPayload: { ...CARDS,
    summary: { ...CARDS.summary, sync: { ...CARDS.summary.sync, stale: true } } } })
  const staleAge = within(one("notes-banner"), "sync-age")[0]
  check(Boolean(staleAge) && staleAge.props["data-tone"] === "amber",
    "A95: a stale sync is amber (got " + (staleAge && staleAge.props["data-tone"]) + ")")
  check(Boolean(staleAge) && text(staleAge) === "last sync 1h ago",
    "A95: stale changes the tone, not the text (got " + JSON.stringify(staleAge && text(staleAge)) + ")")
  noRenderErrors("A95 stale")

  // an older payload: none of the new keys, no new lines, no crash
  const oldCards = CARDS.cards.map((card) => {
    const copy = { ...card }
    delete copy.drift
    delete copy.liveness
    delete copy.checked_at
    return copy
  })
  const olderPayload = {
    cards: oldCards,
    summary: {
      by_state: CARDS.summary.by_state,
      cards_total: CARDS.summary.cards_total,
      fleet_dollars_per_day: CARDS.summary.fleet_dollars_per_day,
      unpriced: CARDS.summary.unpriced,
      stale: CARDS.summary.stale
    }
  }
  await open({ cardsPayload: olderPayload })
  check(tiles().length === 7, "A95: an older payload still draws the seven tiles (got " + tiles().length + ")")
  check(one("notes-banner") !== undefined, "A95: the banner still renders for an older payload")
  check(one("sync-summary") === undefined, "A95: an older payload draws no sync line")
  check(one("untracked-section") === undefined, "A95: an older payload draws no untracked section")
  check(byId("chip-drift").length === 0 && byId("chip-dead").length === 0,
    "A95: an older payload draws neither new chip")
  check(String(propsAt("refresh").title) === "Re-reads the cards (it does not sync the cloud).",
    "A95: before any sync data the tooltip is the bare promise (got " +
    JSON.stringify(propsAt("refresh").title) + ")")
  noRenderErrors("A95 older")

  // before the first payload the tooltip carries no sync text either
  await open({ neverResolve: true })
  check(String(propsAt("refresh").title) === "Re-reads the cards (it does not sync the cloud).",
    "A95: the tooltip before the first payload (got " + JSON.stringify(propsAt("refresh").title) + ")")
  noRenderErrors("A95 pre-payload")
}

// ============================================= A97 OPS-28: the copy-command buttons
{
  for (const name of ["gms-recorder", "old-ec2"]) {
    const fixture = JSON.parse(readFileSync(join(FIXTURES, "detail-" + name + ".json"), "utf8"))
    const models = dialogModel.actionButtons(fixture)
    await open({})
    await clickNode(tileOf(name), "A97 tile " + name)
    check(within(one("actions-grid"), "action-button").length === 6,
      "A97: " + name + " draws six action buttons")
    const callsBefore = calls().length
    const navBefore = hostStub.last
    for (let index = 0; index < models.length; index += 1) {
      const model = models[index]
      const node = within(one("actions-grid"), "action-button")[index]
      check(Boolean(node) && node.props["data-id"] === model.id,
        "A97: " + name + " button " + index + " is " + model.id)
      if (!model.command) {
        check(node.props.disabled === true, "A97: " + name + " " + model.id + " is disabled")
        check(node.props.title === model.reason,
          "A97: " + name + " " + model.id + " tooltips the API's reason (got " +
          JSON.stringify(node.props.title) + ")")
        check(!("onClick" in node.props),
          "A97: a disabled button carries no onClick at all (" + model.id + ")")
        check(node.props["aria-disabled"] === "true", "A97: " + name + " " + model.id + " carries aria-disabled")
        continue
      }
      const before = clipboardWrites.length
      await clickNode(node, "A97 " + name + " " + model.id)
      check(clipboardWrites.length === before + 1 && clipboardWrites[before] === model.command,
        "A97: " + model.id + " is the one clipboard write, exactly its command (got " +
        JSON.stringify(clipboardWrites.slice(before)) + ")")
      const fresh = within(one("actions-grid"), "action-button")[index]
      const icon = flatten(fresh).find((each) => each.props && each.props["data-icon"])
      check(Boolean(icon) && icon.props["data-icon"] === "check",
        "A97: " + model.id + " shows the check icon after its copy (got " +
        (icon && icon.props["data-icon"]) + ")")
      // every other button keeps its own icon: one copied state, not all six
      const checked = within(one("actions-grid"), "action-button").filter((item) =>
        flatten(item).some((each) => each.props && each.props["data-icon"] === "check"))
      check(checked.length === 1 && checked[0].props["data-id"] === model.id,
        "A97: exactly one button shows the check icon, the one just copied (got " +
        JSON.stringify(checked.map((item) => item.props["data-id"])) + ")")
      check(node.props.disabled === undefined,
        "A97: an enabled button is not disabled")
    }
    check(calls().length === callsBefore, "A97: " + name + " action buttons made no request (got " +
      (calls().length - callsBefore) + ")")
    check(hostStub.last === navBefore, "A97: " + name + " action buttons did not navigate")
    check(byId("dialog-backdrop").length === 1 && one("card-dialog") !== undefined,
      "A97: the dialog stays open after the copies")
    noRenderErrors("A97 " + name)
  }
}

// ==================================================== R13 read-only walk, R14 no errors
{
  // OPS-28 extends the walk: every action button and every untracked copy button is clicked,
  // and the whole walk must stay GET-only and navigate nowhere.
  const navBefore = hostStub.last
  await open({})
  await clickNode(tileOf("gms-recorder"), "R13 tile gms-recorder")
  const beforeWalk = calls().length
  for (const node of within(one("actions-grid"), "action-button")) {
    if (typeof node.props.onClick === "function") {
      node.props.onClick({ preventDefault() {}, stopPropagation() {} })
    }
  }
  await settle()
  for (const node of byId("untracked-copy")) {
    if (typeof node.props.onClick === "function") {
      node.props.onClick({ preventDefault() {}, stopPropagation() {} })
    }
  }
  await settle()
  check(calls().length === beforeWalk, "R13: the action and untracked-copy walk asked for nothing (got " +
    (calls().length - beforeWalk) + ")")
  check(hostStub.last === navBefore, "R13: the walk navigated nowhere (host.last " + hostStub.last + ")")
  check(windowStub.opens.length === 0,
    "R13: the walk opened no window (window.open calls: " + windowStub.opens.length + ")")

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
