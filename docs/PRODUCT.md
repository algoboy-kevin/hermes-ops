---
id: DOC6
title: "hermes-ops product pointers"
kind: "index"
summary: "Where the product model, the delivery board and the release notes live for this repository."
state: "current"
links: []
body: |
  ## Product model (david, in this repository)

  - `docs/requirements/` — 48 requirements, one file each (`R1`-`R48`), each with its own criteria,
    priority, phase and state. `R1`-`R41` are `dropped`: they describe the v0.1/v0.2 private store,
    CLI and agent surface that OPS-40/OPS-41 deleted (ruling: `DOC5`).
  - `docs/features/` — 14 features (`F1`-`F14`); `F1`-`F13` are `cut` for the same reason, `F14` is
    the live UI-only viewer.
  - `docs/specs/` — `S9` is the v1.0.0 contract (viewer over `james`); `S1`-`S8` are `superseded`.
  - `docs/PRD.md` — why the product exists, users, boundaries and owner jobs.
  - `docs/supporting/` — release notes and the re-scope decision (`DOC5`).

  ## Delivery

  Kanban board `hermes-ops` (`hermes kanban --board hermes-ops list`). Status lives in the item
  files and the board, never in this document.

  ## Read first

  `david status`, `david next`, `david check`, `david show DOC1 --body`.
---

# Product pointer

Product knowledge for this repo lives in this repository's david workspace (`.david/` plus the item
files under `docs/`). The `hermes product` store was retired on 2026-12-04: its rows were ported
here, and the v0.1/v0.2 half was retired with a recorded reason (`DOC5`).

- Product model: `david status`, `david list`, `david show <REF>`
- Delivery: kanban board `hermes-ops` (`hermes kanban --board hermes-ops list`)
- Release notes: `docs/supporting/DOC2`-`DOC4` (historical); the next cut writes `CHANGELOG.md`
- Repo root recorded here: `/Users/kevin/Documents/Github/hermes-ops`

Status lives in the item files and the board, never in this file.
