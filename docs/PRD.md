id: DOC1
title: "hermes-ops v1.0.0 — UI-only viewer over james"
kind: "prd"
summary: "The UI-only hermes-ops PRD: one human owner, no LLM user; the desktop page calls james --json for machine facts, shows copyable commands, and owns no store, writes, billed actions or agent surface."
state: current
links: []
body: |
  # PRD: hermes-ops v1.0.0 — UI-only viewer over `james`

  ## 1. Why this product exists now

  The old hermes-ops product had two users: a human owner who read the page, and an LLM agent that wrote a private SQLite store through `hermes ops`. That split produced a second machine ledger beside the one that now owns the facts. It also made the agent a feature of the plugin: the bundled skill, the CLI verbs, the read-only agent tools and the session hint all existed to let a model record and act on machines.

  That model is retired. `james` v1.0.0+ is the machine ledger and the CLI: cards are local YAML/Markdown under `~/.james`, provider facts come from one process seam, and billed actions are two-step plan-and-apply operations. The agent, if one is used, talks to `james` directly; it does not need this plugin.

  This PRD therefore redefines hermes-ops as a **desktop viewer**. Its job is to make the `james` ledger legible on a page and to carry exact `james` commands that the owner can copy. It owns no machine facts, no write verbs and no agent surface.

  ## 2. What this product is

  A Hermes desktop page that calls `james <verb> --json` and renders the answers:

  - `james list --json` for the fleet list and state counts;
  - `james show <card> --json` for the detail view;
  - `james status --json` for counts, cost, staleness, mismatches, derived findings and the next action;
  - `james check --json` for findings and stable codes;
  - `james sync --adapter <name> --region <r> --json` for read-only provider proposals.

  Every displayed value comes from one of those answers at read time. The page caches nothing as truth and writes nothing back. Its two jobs are to make the `james` model legible and to put copyable `james` commands in the owner's hands.

  ## 3. Who the user is

  There is exactly one user: **the owner**, a human looking at the desktop page. There is no LLM user of this plugin.

  - No bundled `using-ops` skill, no agent tools, no session hint and no agent-facing JSON contract for a model to call.
  - An agent may use the `james` CLI as a separate tool; that is outside this product's surface.
  - The owner decides and acts. Billed actions are approved in the CLI with `--yes --plan <id>`; the page never runs them.

  The legacy v0.1/v0.2 requirements that describe the agent user are historical. They are not carried into the UI-only product by this document.

  ## 4. What the plugin refuses to own

  For each refusal, `james` already owns the capability:

  | Refusal | What would go wrong here | `james` owns it instead |
  |---|---|---|
  | No store of its own | A second machine ledger would drift from `~/.james`. | Cards are YAML/Markdown under `~/.james`; `james init` creates the store. |
  | No write verbs | A UI-held write path would bypass the ownership and plan gates. | `new`, `set`, `observe`, `import-ops`, `export` and `adopt`. |
  | No billed action | A page button could bill without the plan gate. | `start`, `stop`, `destroy` and `sync --apply` print a plan; only `--yes --plan <id>` applies it. |
  | No cost model | A second rate table would disagree with the card. | `hourly_rate`, `monthly_rate`, `rate_source` and `cost_per_day` on the card. |
  | No state or derived field | A UI-held status would contradict the file. | `state`, `address`, `size`, `specs`, `provider_id`, and `liveness`/`freshness`/`service_set` derived on read. |
  | No agent surface | An LLM user would recreate the retired dual-user product. | The `james` CLI is the agent's interface. |
  | No secrets | A credential in the page or log is a leak. | Key pointers are paths only; `james validate` refuses credential-shaped values. |

  A control that would perform any of these is out of scope by construction: the page shows the command, it does not run it.

  ## 5. Owner jobs

  1. **See what is running and what it costs.** Cards only — state, adapter and `cost_per_day`, with `?` for unknown rates. The old six-panel status table is gone; staleness, mismatches and findings live in the card detail.
  2. **Inspect one machine in a two-pane dialog.** Left: title, Notes once, Activity (the change log) and the read-only Comments state. Right: ID/Adapter, Declared, Observed, Watch and findings from `james show <card> --json`, with the `--how` source kept visible.
  3. **Understand the next action in the CLI.** The card-only page does not render the `status.next` block; use `james status --json` for that advice. The page does not choose work.
  4. **Prepare the exact command to act.** Each action opens a sub-modal that collects the required `how`/`reason`, transient region/account, and SSH/tunnel access; the page previews and copies the exact command, never executes it. Billed verbs stay plan-only: no `--yes` and no plan id are copyable.
  5. **Audit changes.** The Activity section from the card, with actor, verb and `--how` text, not a second history table.

  ## 6. Workflow loop

  - **Store setup happens once, in the CLI.** `james init --yes` creates `~/.james`; the page discovers cards by calling `james list --json`. It initialises nothing.
  - **Provider reads happen in the CLI.** `james sync --adapter <name> --region <r> --json` prints proposals; the owner applies them with the printed plan id if a write is needed. The page only renders the read.
  - **Billed actions happen in the CLI.** Plan, inspect, then `--yes --plan <id>`. The page never holds a plan id as authority.
  - **Access happens in the CLI.** `james ssh` and `james tunnel` execute through the runner seam; `--print` is the dry preview. The page may copy the command, not launch it.

  ## 7. Requirements

  The requirement register lives in the hermes-ops product store; this document does not duplicate requirement text. New UI-facing requirements replace the retired agent-facing corpus. Each requirement names the `james` command whose JSON answer proves it, so a viewer requirement can be checked without invoking a second backend.

  ## 8. Success measures

  - **One fact, one place.** No machine fact appears in both this narrative and a `james` card; every page value resolves to a named `--json` field.
  - **Read-only by construction.** No plugin verb, tool, hook or button writes to `~/.james` or calls a billed `james` command.
  - **Owner legibility.** The owner can answer "what is running, what does it cost, and what changed" from the page without reading a card file.
  - **No credentials.** No key contents, tokens or secrets appear in the page, logs, tests or this PRD.

  ## 9. Non-goals

  - Rebuilding any `james` verb in the plugin.
  - A second store, cache held as truth, or export/import step.
  - An agent/LLM user, bundled skill, agent tools or session hint.
  - A cloud console: provisioning, resize, snapshots and security groups stay in `aws`/`doctl`.
  - A secret manager, monitor with alerts, or multi-user product.

  ## 10. Known limitations and legacy state

  - The old `hermes ops` plugin is disabled; `~/.hermes/ops/ops.db` is frozen as history. The existing card was migrated with `james import-ops`.
  - `james` v1.2.0 does not expose the old ops plugin's mounts/components model; the page cannot show fields that `james` does not emit.
  - `status --json` reports derived findings but not derived rows; the page follows the documented text surface until that changes.
  - Live `destroy`, `sync --apply`, `check`/`list` AWS reads and catalog URL refresh were not exercised for the v1.2.0 release and are written down in go-james' CHANGELOG.
  - The old R1–R41 rows remain in the store for history and are marked `legacy`; the seven in-progress rows were retired with the v0.2.0 delivery. Viewer requirements begin at R42 and are recorded after the OPS-37 architecture round.
  - This PRD is the narrative record only; requirement items and delivery cards remain the sources of scope and status.
