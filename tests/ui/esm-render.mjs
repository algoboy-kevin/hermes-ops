/**
 * Registration + render smoke tests for the `ops` desktop page — OPS-41.
 *
 * Same method as the product page's tests/ui/esm-render.mjs: the REAL
 * desktop/plugin.js is imported as an ESM module through a Node loader that maps
 * @hermes/plugin-sdk / react / react/jsx-runtime onto stubs, then register(ctx) is
 * called with a fake host and the page is RENDERED with no browser. The stub pair
 * here is a small stateful renderer, so a click actually changes the view.
 *
 * The payloads are the bodies the REAL routes answered (tests/ui/fixtures/): /status,
 * /cards and /info as tests/test_ui_fixtures.py produced them over fake james v1.2.0
 * shapes, /card/{id} per card, and `empty.json` as an empty store answered live
 * (`HOME=<tmp> james init --yes`, then status/list --json).
 *
 * The page is read-only: the harness records every ctx.rest() call and forbids any
 * non-GET, and replaces setTimeout/setInterval with throwing stubs for the whole run,
 * so a timer created by the page fails the run.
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

const f = (name) => JSON.parse(readFileSync(join(FIXTURES, name), "utf8"))
const STATUS = f("status.json")
const CARDS = f("cards.json")
const INFO = f("info.json")
const EMPTY = f("empty.json")
const DETAIL = {
  "gms-recorder": f("detail-gms-recorder.json"),
  "gms-storage1-fit": f("detail-gms-storage1-fit.json")
}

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
// The page reads the wall clock through Date.now (focus refetch only: no timers); the
// harness owns that clock.
let clockNow = 1796000000000
Date.now = () => clockNow
const advance = (ms) => { clockNow += ms }

// --------------------------------------------------------------------------- mini react
/* A stateful, path-keyed renderer: every component invocation gets a stable slot
 * path, so useState survives a re-render. Components are invoked eagerly; intrinsic
 * elements keep their props so a test can find a node and call onClick.
 * An effect whose deps change runs its PREVIOUS cleanup first, as React does. */
const slots = new Map()
const effects = []
const renderErrors = []
const staleUpdates = []
let dirty = false
let tree = null
let currentPath = "root"
let hookIndex = 0
let mountedElement = null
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

const windowStub = {
  listeners: {},
  removed: [],
  opens: [],
  open(...args) { this.opens.push(args) },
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
  count(type) { return (this.listeners[type] || []).length }
}

globalThis.window = windowStub

// The page keeps exactly one clipboard seam (`copyText`); the harness owns the clipboard
// so anything that reaches it is visible. OPS-42 wires the copy buttons onto it.
const clipboardWrites = []
Object.defineProperty(globalThis, "navigator", {
  value: { clipboard: { writeText: (value) => { clipboardWrites.push(value) } } },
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
    { "data-testid": "empty-frame", title: props.title, description: props.description },
    props.title, props.description),
  ErrorState: (props) => createElement("div",
    { "data-testid": "error-frame", title: props.title, message: props.message, description: props.description },
    props.title, props.message, props.description),
  Loader: () => createElement("div", { "data-testid": "loader" }),
  MessageTextContent: (props) => createElement("div", { "data-testid": "markdown" }, props.text),
  cn: (...parts) => parts.filter(Boolean).join(" "),
  host: hostStub
}

globalThis.__opsReact = { createElement, useState, useEffect, useCallback }

// --------------------------------------------------------------------------- fake host
const recorded = []
let serverState = null

/** A rejection shaped like the API's error body: {error, code, fix}. */
const backendError = (body) => {
  const problem = new Error(body.error || "backend error")
  problem.body = body
  return problem
}

function fakeServer(options = {}) {
  const state = {
    calls: [],
    status: options.statusPayload || STATUS,
    cards: options.cardsPayload || CARDS,
    info: options.infoPayload || INFO,
    failStatus: options.failStatus || null,
    failCards: options.failCards || null,
    neverStatus: Boolean(options.neverStatus),
    delayMs: options.delayMs || 0,
    details: options.details || DETAIL
  }
  const answer = (payload) => (state.delayMs > 0
    ? new Promise((resolve) => realSetTimeout(() => resolve(payload), state.delayMs))
    : Promise.resolve(payload))
  const ctx = {
    rest: (path, opts) => {
      const method = (opts && opts.method) || "GET"
      state.calls.push({ path, method, body: opts && opts.body })
      recorded.push({ path, method, body: opts && opts.body })
      if (path === "/status") {
        if (state.neverStatus) return new Promise(() => {})
        if (state.failStatus) return Promise.reject(backendError(state.failStatus))
        return answer(state.status)
      }
      if (path === "/cards") {
        if (state.failCards) return Promise.reject(backendError(state.failCards))
        return answer(state.cards)
      }
      if (path === "/info") return answer(state.info)
      const match = /^\/card\/(.+)$/.exec(path)
      if (match) {
        const id = decodeURIComponent(match[1])
        const payload = state.details[id]
        if (!payload) {
          return Promise.reject(backendError({
            error: "no card named " + id, code: "unresolved_ref", fix: "james list --json"
          }))
        }
        return answer(payload)
      }
      return Promise.reject(new Error("no route " + method + " " + path))
    },
    storage: { get: (key, fallback) => fallback, set: () => {} },
    register: () => () => {},
    registerMany: () => () => {}
  }
  return { ctx, state }
}

// The page is registered once against a ctx that forwards to the live fake host, so every
// session mounts the REAL page component through the registered route.
let live = null
const liveCtx = {
  rest: (path, opts) => live.rest(path, opts),
  storage: { get: (key, fallback) => live.storage.get(key, fallback), set: () => {} },
  register: () => () => {},
  registerMany: () => () => {}
}

const calls = () => serverState.calls
const paths = () => calls().map((call) => call.path)
const tiles = () => byId("card-tile")
const tileIds = () => tiles().map((node) => node.props["data-id"])
const tileOf = (id) => tiles().find((node) => node.props["data-id"] === id)
const chipOf = (tab) => byId("status-tab").find((node) => node.props["data-tab"] === tab)
const writes = () => withProps((props) => props["data-write"] === "1")

async function keydown(key, label) {
  const list = (windowStub.listeners.keydown || []).slice()
  if (!list.length) {
    check(false, (label || "keydown " + key) + ": no keydown listener is registered")
    return
  }
  for (const handler of list) handler({ type: "keydown", key })
  await settle()
}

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

async function open(options) {
  teardown()
  const server = fakeServer(options)
  serverState = server.state
  live = server.ctx
  slots.clear()
  effects.splice(0, effects.length)
  renderErrors.length = 0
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
let commandModel
try {
  pluginModule = await import(pathToFileURL(PLUGIN_PATH).href + "?t=" + Date.now())
  plugin = pluginModule.default
  core = pluginModule.core
  dialogModel = pluginModule.dialogModel
  commandModel = pluginModule.commandModel
} catch (err) {
  console.log("FAIL: the plugin failed to import: " + (err && err.stack ? err.stack : err))
  process.exit(1)
}

check(typeof core === "object" && core !== null, "R0: named export `core` exists")
check(typeof dialogModel === "object" && dialogModel !== null, "R0: named export `dialogModel` exists")
check(typeof commandModel === "object" && commandModel !== null, "R0: named export `commandModel` exists")
check(plugin && plugin.id === "ops", "R0: plugin id is ops")
check(plugin && plugin.name === "Ops", "R0: plugin name is Ops")
check(plugin && typeof plugin.register === "function", "R0: register is a function")

// Forbid page timers from here on: a page that schedules one throws, and the throw lands
// in renderErrors / fails the run.
const timerHits = []
globalThis.setTimeout = (...args) => { timerHits.push(args); throw new Error("the page created a timer") }
globalThis.setInterval = (...args) => { timerHits.push(args); throw new Error("the page created an interval") }
globalThis.requestAnimationFrame = (...args) => { timerHits.push(args); throw new Error("the page asked for a frame") }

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
check(areaOf("routes").length === 1, "R1: one ROUTES_AREA page contribution")
check(areaOf("sidebar.nav").length === 1, "R1: one SIDEBAR_NAV_AREA contribution")
check(areaOf("palette").length === 1, "R1: one PALETTE_AREA command")

let route = areaOf("routes")[0]
check(Boolean(route && route.data && route.data.path === "/ops"), "R1: page path is /ops")
const navEntry = areaOf("sidebar.nav")[0]
check(Boolean(navEntry && navEntry.data && navEntry.data.label === "Ops"), "R1: nav label is Ops")
check(Boolean(navEntry && navEntry.data && navEntry.data.codicon === "server"), "R1: nav codicon is server")
check(Boolean(navEntry && navEntry.order === 74), "R1: nav order is 74")
const paletteEntry = areaOf("palette")[0]
check(Boolean(paletteEntry && paletteEntry.data && paletteEntry.data.id === "ops.open"), "R1: palette id is ops.open")
if (paletteEntry && paletteEntry.data && typeof paletteEntry.data.run === "function") {
  hostStub.last = null
  paletteEntry.data.run()
  check(hostStub.last === "/ops", "R1: the palette command navigates to /ops")
} else {
  check(false, "R1: the palette command carries a run()")
}

// Re-register the page against the live fake ctx (the route above closed over `probe`).
const registered = []
plugin.register({ ...liveCtx, register: (contribution) => { registered.push(contribution); return () => {} },
  registerMany: (list) => { registered.push(...list); return () => {} } })
route = registered.find((contribution) => contribution.area === "routes")

// ========================================================================= R2 open
{
  await open({})
  const expected = ["GET /status", "GET /cards", "GET /info"].sort()
  const got = calls().map((call) => call.method + " " + call.path).sort()
  check(JSON.stringify(got) === JSON.stringify(expected),
    "R2: open makes exactly GET /status, /cards and /info (got " + JSON.stringify(got) + ")")
  check(tiles().length === 2, "R2: one tile per list.cards entry (got " + tiles().length + ")")
  check(JSON.stringify(tileIds()) === JSON.stringify(CARDS.cards.map((card) => card.id)),
    "R2: tiles keep the payload's order (got " + JSON.stringify(tileIds()) + ")")
  check(tiles().every((node) => typeof node.props["data-state"] === "string" && node.props["data-state"].length > 0),
    "R2: every tile carries data-state")
  check(String(propsAt("view-count")["data-count"]) === String(STATUS.total),
    "R2: the Cards count is status.total (got " + JSON.stringify(propsAt("view-count")["data-count"]) + ")")

  const header = one("header-band")
  check(Boolean(header), "R2: the header band renders")
  check(text(within(header, "header-title")[0]).trim() === "Ops", "R2: the header title is Ops")
  check(text(within(header, "version-chip")[0]).trim() === "v" + INFO.version,
    "R2: the version chip is info.version (got " + JSON.stringify(text(within(header, "version-chip")[0])) + ")")
  const james = one("version-footer")
  check(Boolean(james) && james.props["data-james"] === INFO.james.version,
    "R2: the footer carries info.james.version (got " + JSON.stringify(james && james.props["data-james"]) + ")")
  check(Boolean(james) && text(james).includes("james " + INFO.james.version + " (schema " + INFO.james.schema + ")"),
    "R2: the footer reads james' version and schema (got " + JSON.stringify(james && text(james)) + ")")
  check(Boolean(james) && james.props["data-plugin"] === "v" + INFO.version,
    "R2: the footer carries info.version too")
  check(!text(header).includes("undefined"), "R2: no undefined leaks into the header")
  check(within(header, "refresh").length === 0 && within(header, "filter-button").length === 0,
    "R2: the header band holds only the title and the plugin version")
  check(within(header, "version-footer").length === 0, "R2: the version footer is not in the header band")

  const row = one("cards-row")
  const ids = flatten(row).map((node) => (propsOf(node) || {})["data-testid"]).filter(Boolean)
  check(ids.indexOf("tab-strip") >= 0 && ids.indexOf("tab-strip") < ids.indexOf("refresh"),
    "R2: the row is the tab strip then Refresh (got " + JSON.stringify(ids) + ")")
  check(!text(row).includes("New instance"), "R2: there is no New instance button")
  check(one("notes-banner") === undefined, "R2: there is no notes banner")
  noRenderErrors("R2")
}

// ========================================================================= R3 chips
{
  await open({})
  check(byId("status-tab").length === STATUS.counts.length + 1,
    "R3: All plus one chip per status.counts row (got " + byId("status-tab").length + ")")
  check(text(one("status-tab")).trim() === "All \u00b7 " + STATUS.total,
    "R3: the All chip reads status.total (got " + JSON.stringify(text(one("status-tab"))) + ")")
  const chipOrder = byId("status-tab").map((node) => node.props["data-tab"])
  check(JSON.stringify(chipOrder) === JSON.stringify(["all"].concat(STATUS.counts.map((row) => row.state))),
    "R3: chips are in james' order (got " + JSON.stringify(chipOrder) + ")")
  for (const row of STATUS.counts) {
    const chip = chipOf(row.state)
    check(Boolean(chip) && Number(chip.props["data-count"]) === row.count,
      "R3: chip " + row.state + " carries james' count " + row.count)
    check(Boolean(chip) && text(chip).includes(String(row.count)), "R3: the chip shows its count")
  }

  await clickNode(chipOf("running"), "chip running")
  check(JSON.stringify(tileIds()) === JSON.stringify(["gms-recorder"]),
    "R3: the running chip leaves the running card (got " + JSON.stringify(tileIds()) + ")")
  check(chipOf("running").props["aria-pressed"] === true, "R3: the picked chip is pressed")
  check(Number(propsAt("status-tab")["data-count"]) === STATUS.total,
    "R3: a tab pick does not change james' total")
  await clickNode(chipOf("all"), "chip all")
  check(tiles().length === 2, "R3: the all chip restores both tiles")

  // the adapter funnel
  const adapters = byId("filter-adapter").map((node) => node.props["data-value"])
  check(JSON.stringify(adapters) === JSON.stringify(core.adapterOptions(CARDS.cards)),
    "R3: the funnel lists the payload's adapters (got " + JSON.stringify(adapters) + ")")
  await clickNode(byId("filter-adapter").find((node) => node.props["data-value"] === "aws"), "filter aws")
  check(JSON.stringify(tileIds()) === JSON.stringify(["gms-storage1-fit"]),
    "R3: the aws adapter leaves the aws card (got " + JSON.stringify(tileIds()) + ")")
  check(Number(propsAt("filter-button")["data-active-count"]) === 1, "R3: the funnel counts one filter")
  check(byId("filter-dot").length === 1, "R3: the funnel dot lights up")
  await click("filter-clear", "clear filters")
  check(tiles().length === 2, "R3: Clear filters restores both tiles")
  check(Number(propsAt("filter-button")["data-active-count"]) === 0, "R3: Clear filters resets the funnel")

  // both filters at once, and the filter-empty frame
  await clickNode(chipOf("running"), "chip running again")
  await clickNode(byId("filter-adapter").find((node) => node.props["data-value"] === "aws"), "filter aws again")
  check(one("filter-empty") !== undefined, "R3: a filter with no match shows the filter-empty frame")
  await click("filter-clear-inline", "clear filters inline")
  check(one("filter-empty") === undefined, "R3: the inline clear leaves the filter-empty frame")
  check(Number(propsAt("filter-button")["data-active-count"]) === 0, "R3: the inline clear resets the funnel")
  noRenderErrors("R3")
}

// ========================================================================= R4 tiles
{
  await open({})
  const gms = tileOf("gms-recorder")
  check(text(within(gms, "tile-name")[0]).trim() === "gms-recorder", "R4: the tile shows the card name")
  check(text(within(gms, "tile-adapter")[0]).trim() === "digitalocean", "R4: the tile shows the adapter")
  check(text(within(gms, "tile-state")[0]).includes("Running"), "R4: the tile shows the state label")
  check(text(within(gms, "chip-cost")[0]).trim() === "$1.20 /day",
    "R45.8: a priced chip is james' string with a $ prefix and a /day unit (got " +
    JSON.stringify(text(within(gms, "chip-cost")[0])) + ")")
  const storage = tileOf("gms-storage1-fit")
  check(text(within(storage, "chip-cost")[0]).trim() === "? /day",
    "R45.8: an unpriced chip carries its unit (got " +
    JSON.stringify(text(within(storage, "chip-cost")[0])) + ")")
  check(String(within(storage, "chip-cost")[0].props.title).includes("no declared rate"),
    "R45.8: the unpriced chip's title says why there is no number")
  check(within(gms, "tile-adapter")[0].props.className.includes("rounded-full"),
    "R45.8: the adapter is a chip, not a caption")
  check(String(within(gms, "tile-adapter")[0].props.title).includes("adapter"),
    "R45.8: the adapter chip names its source")
  // no bare `?` anywhere on the page
  check(!all((node) => text(node).trim() === "?").length, "R45.8: no bare `?` is rendered")
  check(String(gms.props["data-state"]) === "running", "R4: the tile carries data-state")
  // no derived marks survive: no mount, drift, liveness, mismatch or observed chip on a tile
  for (const id of ["chip-mount", "chip-drift", "chip-dead", "chip-mismatch", "chip-observed", "chip-more"]) {
    check(byId(id).length === 0, "R4: no " + id + " on the page")
  }
  noRenderErrors("R4")
}

// ========================================================================= R5 status table removed
{
  await open({})
  check(one("status-panels") === undefined, "R5: the six-panel status table is gone")
  for (const id of [
    "cost-strip", "stale-list", "mismatch-list", "status-findings", "derived-findings", "next-action"
  ]) {
    check(one(id) === undefined, "R5: no " + id + " on the page")
  }

  check(one("card-grid") !== undefined, "R5: the card grid still renders")
  check(tiles().length === 2, "R5: one tile per card (got " + tiles().length + ")")

  const tabs = byId("status-tab").map((node) => node.props["data-tab"])
  check(JSON.stringify(tabs) === JSON.stringify(["all"].concat(STATUS.counts.map((row) => row.state))),
    "R5: the chips still read status.total/status.counts (got " + JSON.stringify(tabs) + ")")
  check(text(chipOf("all")).trim() === "All \u00b7 " + STATUS.total, "R5: the All chip still shows status.total")
  check(text(chipOf("running")).trim() === "Running \u00b7 1", "R5: the Running chip still shows its count")
  check(text(chipOf("stopped")).trim() === "Stopped \u00b7 1", "R5: the Stopped chip still shows its count")

  const footer = one("version-footer")
  check(footer !== undefined, "R5: the version footer still renders")
  check(footer !== undefined && text(footer).includes("ops v" + INFO.version),
    "R5: the footer still carries the plugin version")
  noRenderErrors("R5")
}

// ========================================================================= R6 detail
{
  await open({})
  const before = calls().length
  await clickNode(tileOf("gms-recorder"), "open gms-recorder")
  check(calls().length === before + 1 && calls()[calls().length - 1].path === "/card/gms-recorder",
    "R6: opening a tile is one GET /card/{id} (got " + JSON.stringify(paths().slice(before)) + ")")
  const dialog = one("card-dialog")
  check(Boolean(dialog), "R6: the card dialog renders")

  // OPS-45: the dialog is two panes inside dialog-body — main text left, facts right
  const main = one("dialog-main")
  const meta = one("dialog-meta")
  const body = one("dialog-body")
  check(Boolean(main) && Boolean(meta), "R6: the dialog has two panes (dialog-main + dialog-meta)")
  check(Boolean(body) && within(body, "dialog-main").length === 1 && within(body, "dialog-meta").length === 1,
    "R6: dialog-main and dialog-meta are the two children of dialog-body")
  check(Boolean(meta) && String(meta.props.style.borderLeft).includes("1px solid") &&
    meta.props.style.overflow === "auto",
    "R6: the right pane has its own border and its own scroll")
  check(Boolean(main) && main.props.style.overflow === "auto",
    "R6: the left pane scrolls independently")

  const detail = DETAIL["gms-recorder"]
  check(text(one("dialog-title")).trim() === detail.card.name, "R6: the dialog title is show.card.name")
  check(text(one("dialog-state")).includes("Running"), "R6: the dialog shows observed.state")
  check(text(one("dialog-cost")).trim() === "$1.20 /day", "R6: the dialog shows show.cost_per_day, with its unit")
  check(text(one("dialog-adapter")).trim() === "digitalocean", "R6: the header shows show.card.adapter")

  const declared = byId("declared-row")
  check(JSON.stringify(declared.map((node) => node.props["data-key"])) ===
    JSON.stringify(dialogModel.declaredRows(detail.card).map((row) => row.key)),
    "R6: the Declared rows are the non-empty Declared fields (got " +
    JSON.stringify(declared.map((node) => node.props["data-key"])) + ")")
  check(declared.every((node) => node.props["data-key"] !== "notes"),
    "R6: Declared carries no Notes row (the notes block owns it)")
  const purpose = declared.find((node) => node.props["data-key"] === "purpose")
  check(Boolean(purpose) && text(within(purpose, "declared-value")[0]).trim() === "record calls",
    "R6: declared.purpose is printed verbatim")

  const observed = byId("observed-row")
  // the six §2.2 fields, plus the v1.4.0 workloads row when the card carries one
  const wantedObservedRows = 6 + (detail.card.observed.workloads ? 1 : 0)
  check(observed.length === wantedObservedRows,
    "R6: every Observed row renders (got " + observed.length + ", want " + wantedObservedRows + ")")
  const address = observed.find((node) => node.props["data-key"] === "address")
  check(text(within(address, "observed-value")[0]).trim() === "10.0.0.4",
    "R6: observed.address is verbatim")

  // OPS-52 / R45.9: the one shortened value is a unit conversion of james' own string
  const specsRow = observed.find((node) => node.props["data-key"] === "specs")
  check(Boolean(specsRow) &&
    text(within(specsRow, "observed-value")[0]).trim() === "1 vCPU \u00b7 1 GiB",
    "R45.9: `1 vCPU / 1024 MiB` reads `1 vCPU · 1 GiB` (got " +
    JSON.stringify(specsRow ? text(within(specsRow, "observed-value")[0]).trim() : null) + ")")

  // the change log is the left pane's Activity tab: a compact row per entry, source on expand
  const changes = within(one("change-log"), "change-row")
  check(changes.length === detail.card.change_log.length, "R6: one row per change_log entry")
  check(text(within(changes[0], "change-verb")[0]) === "observed ",
    "R6: the row leads with the verb phrase (got " + JSON.stringify(text(within(changes[0], "change-verb")[0])) + ")")
  check(text(within(changes[0], "change-field")[0]).trim() === detail.card.change_log[0].field,
    "R6: the row names the field james recorded")
  check(within(changes[0], "change-how").length === 0,
    "R6: the collapsed row renders no `how` (the source lives behind the expand)")
  check(!text(one("change-log")).includes(detail.card.change_log[0].how),
    "R6: no substring of how appears in the collapsed activity list")
  check(text(within(changes[0], "change-at")[0]).trim() === dialogModel.NO_DATE,
    "R6: an empty change_log[].at reads `no date` (got " + JSON.stringify(text(within(changes[0], "change-at")[0]).trim()) + ")")
  check(within(changes[0], "change-source").length === 0, "R6: a row starts collapsed")
  check(within(main, "change-log").length === 1 && within(meta, "change-log").length === 0,
    "R6: Activity (change-log) lives in dialog-main, not in dialog-meta")

  // the tabs: Activity selected and counted, Comments rendered disabled with no count
  check(text(one("tab-activity")).trim() === "Activity \u00b7 " + detail.card.change_log.length,
    "R45.5: the Activity tab carries the change_log count (got " + JSON.stringify(text(one("tab-activity")).trim()) + ")")
  check(one("tab-activity").props["aria-selected"] === "true", "R45.5: Activity is the selected tab")
  const commentsTab = one("tab-comments")
  check(commentsTab.props.disabled === true && commentsTab.props["aria-disabled"] === "true",
    "R45.5: the Comments tab is rendered disabled")
  check(commentsTab.props.tabIndex !== 0 && commentsTab.props.onClick === undefined,
    "R45.5: the disabled Comments tab is unfocusable and has no click target")
  check(text(commentsTab).trim() === "Comments \u00b7 \u2014" && !/\d/.test(text(commentsTab)),
    "R45.5: Comments carries no count")
  check(String(commentsTab.props.title).includes("parked in issue #81"),
    "R45.5: the Comments tab states why it is disabled")
  check(text(one("history-note")).trim() === dialogModel.COMMENTS_NOTE,
    "R45.5: the pane states the absent comments surface once, in place")

  // expanding a row reveals james' own `how`, byte for byte, and only then
  await clickNode(changes[0], "expand the first activity row")
  const source = within(one("change-log"), "change-source")
  check(source.length === 1, "R45.6: clicking a row expands exactly one source line")
  check(text(source[0]) === dialogModel.sourceLine({ how: detail.card.change_log[0].how }),
    "R45.6: the source line is `how` verbatim (got " + JSON.stringify(text(source[0])) + ")")
  check(one("change-row").props["aria-expanded"] === "true", "R45.6: the expanded row says so")
  await clickNode(one("change-row"), "collapse the first activity row")
  check(within(one("change-log"), "change-source").length === 0,
    "R45.6: a second click collapses it again")

  // an empty declared.notes draws no block: the notes block prints a value once, never a blank
  check(byId("dialog-notes").length === 0,
    "R6: an empty declared.notes renders no notes block (got " + byId("dialog-notes").length + ")")

  // identity: id and adapter only; the title owns name and cost
  check(Boolean(one("meta-id")) && Boolean(one("meta-adapter")),
    "R6: the right pane carries the card id and adapter")
  check(text(one("meta-id")).includes(detail.card.id), "R6: meta-id prints show.card.id")
  check(text(one("meta-adapter")).includes(detail.card.adapter), "R6: meta-adapter prints show.card.adapter")
  check(one("meta-name") === undefined && one("meta-cost") === undefined,
    "R6: the right pane repeats neither Name nor Cost (the title owns them)")

  // the facts moved right: declared, observed, watch, findings, commands are all in dialog-meta
  for (const id of ["declared-rows", "observed-rows", "dialog-watch", "command-panel"]) {
    check(within(meta, id).length === 1, "R6: " + id + " is inside dialog-meta")
    check(within(main, id).length === 0, "R6: " + id + " is not in dialog-main")
  }
  check(text(one("dialog-watch")).trim() === "not declared", "R6: a null Watch reads not declared")
  check(within(dialog, "detail-finding").length === 0, "R6: a card with no findings shows none")

  // Escape closes it; the listener leaves with the dialog
  await keydown("Escape", "Escape")
  check(one("card-dialog") === undefined, "R6: Escape closes the dialog")
  check(windowStub.count("keydown") === 0, "R6: the Escape listener leaves with the dialog")

  // the close button, and a backdrop click, both close it
  await clickNode(tileOf("gms-recorder"), "open again")
  await click("dialog-close", "close button")
  check(one("card-dialog") === undefined, "R6: the close button closes the dialog")
  await clickNode(tileOf("gms-recorder"), "open a third time")
  const backdrop = one("dialog-backdrop")
  const inner = one("card-dialog")
  backdrop.props.onClick({ target: inner, currentTarget: backdrop, stopPropagation() {} })
  await settle()
  check(one("card-dialog") !== undefined, "R6: a click inside the dialog does not close it")
  backdrop.props.onClick({ target: backdrop, currentTarget: backdrop, stopPropagation() {} })
  await settle()
  check(one("card-dialog") === undefined, "R6: a click on the backdrop closes it")
  noRenderErrors("R6")
}

// ============================== R7 detail with empty observed values + a finding
{
  await open({})
  await clickNode(tileOf("gms-storage1-fit"), "open gms-storage1-fit")
  const detail = DETAIL["gms-storage1-fit"]
  const observed = byId("observed-row")
  const value = (key) => text(within(observed.find((node) => node.props["data-key"] === key), "observed-value")[0]).trim()
  check(value("address") === "\u2014", "R7: an empty observed.address reads as the em dash")
  check(value("running_build") === "\u2014", "R7: an empty RunningBuild reads as the em dash")
  check(value("state") === "stopped", "R7: observed.state is verbatim")
  check(text(one("dialog-cost")).trim() === "? /day", "R7: an unpriced card says `? /day`")

  const declaredKey = (key) => {
    const row = byId("declared-row").find((node) => node.props["data-key"] === key)
    return row ? text(within(row, "declared-value")[0]).trim() : null
  }
  check(declaredKey("keep") === "true", "R7: declared.keep renders as james sent it")
  check(declaredKey("key_pointer") === detail.card.declared.key_pointer,
    "R7: declared.key_pointer is the path string, never opened")

  const findings = within(one("card-dialog"), "detail-finding")
  check(findings.length === detail.findings.length, "R7: the card's own findings render")
  check(findings[0].props["data-code"] === detail.findings[0].code, "R7: the finding code is shown")
  check(text(findings[0]).includes(detail.findings[0].fix), "R7: the finding fix is shown")
  check(within(one("dialog-meta"), "detail-finding").length === detail.findings.length &&
    within(one("dialog-main"), "detail-finding").length === 0,
    "R7: findings live in dialog-meta, not in dialog-main")

  // OPS-45: the description prints exactly once, under the title, and never as a Declared row
  const notes = byId("dialog-notes")
  check(notes.length === 1, "R7: dialog-notes renders exactly once (got " + notes.length + ")")
  check(text(notes[0]).trim() === detail.card.declared.notes,
    "R7: the notes block is declared.notes verbatim (got " + JSON.stringify(text(notes[0])) + ")")
  check(text(one("card-dialog")).split(detail.card.declared.notes).length - 1 === 1,
    "R7: the description text appears once in the whole dialog")
  check(byId("declared-row").every((node) => node.props["data-key"] !== "notes"),
    "R7: no declared-row carries Notes")
  noRenderErrors("R7")
}

// ========================================================================= R8 errors
{
  await open({ failStatus: { error: "james: list cannot run", code: "store_unavailable", fix: "" } })
  const frame = one("page-error")
  check(Boolean(frame), "R8: a failed /status renders the page error frame")
  check(text(frame).includes("The james store is not readable"), "R8: the store condition has its own title")
  check(text(frame).includes("james init --yes"), "R8: the store condition names the CLI fix")
  check(text(frame).includes("store_unavailable"), "R8: the backend code is rendered, not swallowed")
  check(one("card-tile") === undefined, "R8: an error draws no tile")
  check(one("status-panels") === undefined, "R8: an error draws no status panels")
  noRenderErrors("R8")

  await open({ failCards: { error: "james is not on PATH", code: "james_missing" } })
  check(text(one("page-error")).includes("james is not installed"), "R8: james_missing has its own title")
  noRenderErrors("R8 missing")

  // a detail 404 renders james' own message and fix inside the dialog
  await open({ details: {} })
  await clickNode(tileOf("gms-recorder"), "open a card the backend does not have")
  const dialogError = one("dialog-error")
  check(Boolean(dialogError), "R8: a failed /card/{id} renders the dialog error frame")
  check(text(dialogError).includes("no card named gms-recorder"), "R8: james' own message is shown")
  check(text(dialogError).includes("james list --json"), "R8: james' own fix is shown")
  noRenderErrors("R8 detail")
}

// ========================================================================= R9 empty
{
  await open({ statusPayload: EMPTY.status, cardsPayload: EMPTY.cards })
  check(one("empty-state") !== undefined, "R9: an empty store renders the empty state")
  check(text(one("empty-state")).includes("james new"), "R9: the empty state names the james command")
  check(text(one("empty-state")).includes("No cards yet"), "R9: the empty state has its title")
  check(one("card-tile") === undefined, "R9: no placeholder card")
  check(one("status-panels") === undefined, "R9: no status panels over an empty store")
  check(String(propsAt("view-count")["data-count"]) === "0", "R9: the Cards count is status.total 0")
  check(byId("status-tab").length === 1, "R9: only the All chip over an empty store")
  noRenderErrors("R9")
}

// ================================================= R10 the read-only walk
{
  const navBefore = hostStub.last
  await open({})
  await clickNode(tileOf("gms-recorder"), "walk: open the card")
  await click("dialog-close", "walk: close")
  await clickNode(chipOf("running"), "walk: a chip")
  await clickNode(chipOf("all"), "walk: all")
  await clickNode(byId("filter-adapter")[0], "walk: an adapter filter")
  await click("filter-clear", "walk: clear")
  await click("refresh", "walk: refresh")

  check(recorded.length > 0, "R10: the walk recorded requests")
  const allowedPaths = /^\/(status|cards|info)$|^\/card\/[a-z0-9-]+$/
  const wrong = recorded.filter((call) => call.method !== "GET" || !allowedPaths.test(call.path))
  check(wrong.length === 0, "R10: every request is a GET on /status, /cards, /info or /card/{id} (offenders: " +
    JSON.stringify(wrong.slice(0, 5)) + ")")
  check(hostStub.last === navBefore, "R10: the walk navigated nowhere")
  check(windowStub.opens.length === 0, "R10: the walk opened no window")
  check(writes().length === 0, "R10: no rendered node carries data-write")
  check(timerHits.length === 0, "R10: the page created no timer")
  check(clipboardWrites.length === 0, "R10: the walk alone copies nothing (a copy is an explicit click)")
  check(renderErrors.length === 0, "R10: no effect threw anywhere in the walk")
  check(all((node) => node.error).length === 0, "R10: no component threw anywhere in the walk")
  console.log("recorded requests: " + recorded.length + " (all GET, read-only: " + (wrong.length === 0) + ")")
}

// ===================================== R11 action sub-modal (OPS-46)
{
  await open({})
  await clickNode(tileOf("gms-recorder"), "actions: open a card")
  const detail = DETAIL["gms-recorder"]
  check(Boolean(one("command-panel")), "R11: the Commands panel renders in the dialog")

  // five Configure buttons, one per action; no command text and no copy button in the panel
  const keys = ["start", "stop", "destroy", "ssh", "tunnel"]
  for (const key of keys) {
    check(Boolean(one("command-" + key)), "R11: the " + key + " row renders")
    check(Boolean(one("configure-" + key)), "R11: the " + key + " Configure button renders")
    check(one("copy-" + key) === undefined, "R11: the panel has no copy-" + key + " button")
    check(one("command-text-" + key) === undefined, "R11: the panel prints no command text for " + key)
  }
  check(one("command-state-note") !== undefined &&
    text(one("command-state-note")).trim() === commandModel.STATE_NOTE,
    "R11: the panel carries the one honest operation-state line")
  check(one("action-dialog") === undefined, "R11: no action dialog before Configure")

  // START: the copy button waits for How
  await click("configure-start", "configure start")
  check(one("action-dialog") !== undefined, "R11: Configure opens the action dialog")
  check(one("action-dialog").props.role === "dialog" && one("action-dialog").props["aria-modal"] === "true",
    "R11: the action dialog is a modal dialog")
  check(one("action-how") !== undefined && one("action-reason") === undefined,
    "R11: START asks for How (not Reason)")
  check(one("action-copy").props.disabled === true, "R11: copy is disabled until How is filled")
  const emptyPreview = text(one("action-preview")).trim()
  check(emptyPreview === "james start gms-recorder --how \"\"",
    "R11: an empty How previews an empty quoted value (got " + JSON.stringify(emptyPreview) + ")")
  check(!emptyPreview.includes("<"), "R11: the preview carries no placeholder")

  const how = one("action-how")
  check(typeof how.props.onChange === "function", "R11: the How field is editable")
  how.props.onChange({ target: { value: "record calls" } })
  await settle()
  const expected = commandModel.build(detail, "start", { how: "record calls" }).command
  check(text(one("action-preview")).trim() === expected,
    "R11: the preview is the exact command (got " + JSON.stringify(text(one("action-preview"))) + ")")
  check(one("action-copy").props.disabled !== true, "R11: copy is enabled once the entry is complete")
  check(Boolean(one("action-note")) && text(one("action-note")).includes("transient"),
    "R11: the note names region/account as transient")
  check(Boolean(one("action-apply")) && text(one("action-apply")).length > 0,
    "R11: START carries the apply prose")

  clipboardWrites.length = 0
  await click("action-copy", "copy the start command")
  check(clipboardWrites.length === 1, "R11: the copy click is exactly one clipboard write (got " + clipboardWrites.length + ")")
  check(clipboardWrites[0] === expected,
    "R11: the copy click writes the previewed command (got " + JSON.stringify(clipboardWrites[0]) + ")")
  check(text(one("action-copy")).trim() === "Copied", "R11: the button confirms the copy")

  // Escape closes the action dialog and leaves the card open; a second Escape closes the card
  await keydown("Escape", "Escape action")
  check(one("action-dialog") === undefined, "R11: Escape closes the action dialog")
  check(one("card-dialog") !== undefined, "R11: Escape leaves the card dialog open")
  await keydown("Escape", "Escape card")
  check(one("card-dialog") === undefined && one("action-dialog") === undefined,
    "R11: a second Escape closes the card")

  // TUNNEL on a card with no observed address: nothing to copy, and the note says so
  await clickNode(tileOf("gms-storage1-fit"), "actions: open the card with no address")
  await click("configure-tunnel", "configure tunnel")
  check(one("action-dialog") !== undefined, "R11: the tunnel dialog opens")
  check(one("action-local") !== undefined && one("action-remote") !== undefined,
    "R11: TUNNEL asks for Local and Remote")
  check(one("action-address").props.readOnly === true, "R11: the address is read-only")
  check(one("action-address").props.value === "\u2014", "R11: the empty address reads as the em dash")
  const storageDetail = DETAIL["gms-storage1-fit"]
  check(one("action-user").props.value === storageDetail.card.declared.login_user,
    "R11: User is prefilled from Declared")
  check(String(one("action-port").props.value) === String(storageDetail.card.declared.port),
    "R11: Port is prefilled from Declared")
  check(one("action-key").props.value === storageDetail.card.declared.key_pointer,
    "R11: Key is prefilled from Declared")
  check(one("action-copy").props.disabled === true,
    "R11: tunnel copy is disabled without an address or a local mapping")
  check(text(one("action-note")).includes("observed.address is empty"),
    "R11: the note says the address is missing (got " + JSON.stringify(text(one("action-note"))) + ")")
  const local = one("action-local")
  local.props.onChange({ target: { value: "8080:localhost:5432" } })
  await settle()
  check(one("action-copy").props.disabled === true,
    "R11: a mapping alone does not make a card without an address copyable")

  // Cancel closes the action dialog without closing the card
  await click("action-cancel", "cancel the tunnel")
  check(one("action-dialog") === undefined && one("card-dialog") !== undefined,
    "R11: Cancel closes only the action dialog")
  check(clipboardWrites.length === 1, "R11: opening and cancelling copy nothing extra")
  noRenderErrors("R11")
}


// ========================================================================= OPS-53 tile shape + workloads
{
  // james v1.4.0 list rows carry size and specs, so the tile can say what the machine is.
  await open({})
  const storage = tileOf("gms-storage1-fit")
  check(text(within(storage, "tile-size")[0]).trim() === "t4g.large", "OPS-53: the tile shows observed.size verbatim")
  check(text(within(storage, "chip-specs")[0]).trim() === "2 vCPU \u00b7 7.6 GiB", "OPS-53: the tile shortens specs by unit conversion only")
  check(String(within(storage, "chip-specs")[0].props.title).includes("no rounding"), "OPS-53: the specs chip says how the value was converted")

  // A row that never observed them renders no chip at all: an empty chip would read as a value.
  const blank = JSON.parse(JSON.stringify(CARDS))
  blank.cards.forEach((entry) => { entry.size = ""; entry.specs = "" })
  await open({ cardsPayload: blank })
  check(tiles().every((tile) => within(tile, "chip-specs").length === 0 && within(tile, "tile-size").length === 0), "OPS-53: a card with neither member renders neither chip and no empty one")

  // The detail panes carry the two v1.4.0 members as their own rows.
  await open({})
  await clickNode(tileOf("gms-recorder"), "OPS-53: open gms-recorder")
  const recorder = DETAIL["gms-recorder"].card
  const wantedBuilds = Object.keys(recorder.declared.desired_builds)
    .map((name) => name + " " + recorder.declared.desired_builds[name]).join(" \u00b7 ")
  const declaredRow = within(one("declared-rows"), "declared-row")
    .find((row) => row.props["data-key"] === "desired_builds")
  check(Boolean(declaredRow), "OPS-53: the declared pane has a Workloads row")
  check(Boolean(declaredRow) && text(within(declaredRow, "declared-value")[0]).trim() === wantedBuilds, "OPS-53: the declared Workloads row prints name + version, as sent")
  const wantedObserved = recorder.observed.workloads
    .map((entry) => entry.name + " " + entry.version).join(" \u00b7 ")
  const observedRow = within(one("observed-rows"), "observed-row")
    .find((row) => row.props["data-key"] === "workloads")
  check(Boolean(observedRow), "OPS-53: the observed pane has a Workloads row")
  check(Boolean(observedRow) && text(within(observedRow, "observed-value")[0]).trim() === wantedObserved, "OPS-53: the observed Workloads row keeps the list order and prints each version verbatim")

  // A card that holds neither member has no such row — absence is no row, not a dash.
  await click("dialog-close", "OPS-53: close gms-recorder")
  await clickNode(tileOf("gms-storage1-fit"), "OPS-53: open gms-storage1-fit")
  check(within(one("declared-rows"), "declared-row").every((row) => row.props["data-key"] !== "desired_builds"), "OPS-53: no Workloads row when the card declares none")
  check(within(one("observed-rows"), "observed-row").every((row) => row.props["data-key"] !== "workloads"), "OPS-53: no Workloads row when the card observed none")
  noRenderErrors("OPS-53")
}

// --------------------------------------------------------------------------- verdict
if (failures === 0) {
  console.log("PASS " + checks + " checks")
  process.exit(0)
}
console.log("FAILURES " + failures + " of " + checks + " checks")
process.exit(1)
