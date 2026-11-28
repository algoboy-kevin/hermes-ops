/**
 * Node module-customization hooks for the `ops` desktop page tests.
 *
 * Same pattern as the product page's tests/ui/loader-hooks.mjs (itself from
 * kanban-gantt): map the three specifiers a desktop plugin may import
 * ("@hermes/plugin-sdk", "react", "react/jsx-runtime") onto local stubs, so the
 * REAL desktop/plugin.js can be imported by Node with no browser, no bundler and
 * no node_modules.
 *
 * The stubs are GENERATED here instead of written to a directory: `load()`
 * returns their source, and the generated modules read globalThis.__opsUIKit /
 * globalThis.__opsReact at EVALUATION time — after the test has installed them
 * and before plugin.js runs.
 *
 * The SDK stub exports EXACTLY the names desktop/plugin.js imports, so an import
 * the real SDK does not carry fails here first.
 *
 * Usage, at the top of a test file (before any import of plugin.js):
 *
 *   import { register } from "node:module"
 *   register(new URL("./loader-hooks.mjs", import.meta.url))
 *   const { core } = await import("../../desktop/plugin.js")
 */

const STUB_URLS = {
  "@hermes/plugin-sdk": "ops-stub:sdk",
  react: "ops-stub:react",
  "react/jsx-runtime": "ops-stub:jsx-runtime"
}

export function resolve(specifier, context, nextResolve) {
  if (STUB_URLS[specifier]) {
    return { url: STUB_URLS[specifier], shortCircuit: true }
  }
  return nextResolve(specifier, context)
}

// Exactly the names desktop/plugin.js imports from @hermes/plugin-sdk.
const SDK_SOURCE = [
  'const K = globalThis.__opsUIKit || {}',
  'const tag = (name) => (K[name] !== undefined ? K[name] : name)',
  'export const Button = tag("Button")',
  'export const Codicon = tag("Codicon")',
  'export const Contribute = tag("Contribute")',
  'export const DropdownMenu = tag("DropdownMenu")',
  'export const DropdownMenuContent = tag("DropdownMenuContent")',
  'export const DropdownMenuItem = tag("DropdownMenuItem")',
  'export const DropdownMenuSeparator = tag("DropdownMenuSeparator")',
  'export const DropdownMenuTrigger = tag("DropdownMenuTrigger")',
  'export const EmptyState = tag("EmptyState")',
  'export const ErrorState = tag("ErrorState")',
  'export const Loader = tag("Loader")',
  'export const MessageTextContent = tag("MessageTextContent")',
  'export const ROUTES_AREA = "routes"',
  'export const SIDEBAR_NAV_AREA = "sidebar.nav"',
  'export const PALETTE_AREA = "palette"',
  'export const WORKSPACE_PAGE_HEADER_AREA = "workspace.pageHeader"',
  'export const cn = (...parts) => (K.cn ? K.cn(...parts) : parts.filter(Boolean).join(" "))',
  'export const host = K.host || { navigate: () => {} }',
  ''
].join('\n')

// Exactly the names desktop/plugin.js imports from react.
const REACT_SOURCE = [
  'const R = globalThis.__opsReact || {}',
  'const fallbackCreate = (type, props, ...children) => {',
  '  const merged = { ...(props || {}) }',
  '  const kids = children.length ? children : (merged.children !== undefined ? [].concat(merged.children) : [])',
  '  if (kids.length) merged.children = kids',
  '  return { $$el: true, type, props: merged }',
  '}',
  'export const createElement = R.createElement || fallbackCreate',
  'export const useState = R.useState || ((initial) => [',
  '  typeof initial === "function" ? initial() : initial, () => {}])',
  'export const useEffect = R.useEffect || (() => {})',
  'export const useCallback = R.useCallback || ((fn) => fn)',
  ''
].join('\n')

// plugin.js is written with `createElement as h`, never JSX, but the specifier
// has to resolve all the same — the import scan in the asset test allows it.
const JSX_SOURCE = [
  'const R = globalThis.__opsReact || {}',
  'export const jsx = R.jsx || ((type, props) => (R.createElement || ((t, p) => ({ $$el: true, type: t, props: p || {} })))(type, props))',
  'export const jsxs = jsx',
  'export const Fragment = "Fragment"',
  ''
].join('\n')

export async function load(url, context, nextLoad) {
  if (url === STUB_URLS["@hermes/plugin-sdk"]) {
    return { format: "module", source: SDK_SOURCE, shortCircuit: true }
  }
  if (url === STUB_URLS.react) {
    return { format: "module", source: REACT_SOURCE, shortCircuit: true }
  }
  if (url === STUB_URLS["react/jsx-runtime"]) {
    return { format: "module", source: JSX_SOURCE, shortCircuit: true }
  }
  return nextLoad(url, context)
}
