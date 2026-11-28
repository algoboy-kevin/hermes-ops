---
name: using-ops
description: "Use when you start, stop or find a cloud machine."
---

# Using hermes ops

`hermes ops` keeps one **card** per cloud machine (EC2 instance or droplet) in a
single SQLite file. You are the only writer. The owner reads the cards on the
Ops page and in `hermes ops list`, so a card is only useful if it is true and
current. v0.2.0 reads the clouds: `hermes ops sync` and `hermes ops check`
update the observed fields, and nothing else on a card changes unless you do.

## When to write (same turn, not later)

Update the card in the same turn that you:

- start, stop, reboot, create or destroy a machine;
- deploy a build to it, or see which build is running on it;
- learn or change its address, size, disk, route or key pointer;
- connect to it or run a check and see something different from the card.

If you found a machine that has no card, add one. If a card is wrong because
you made a mistake, correct it; a card that should never have existed goes to
`destroyed` with `hermes ops observe NAME state=destroyed --how "created by
mistake: <why>"` (there is no delete).

## Two verbs, two kinds of truth

- `hermes ops set NAME FIELD=VALUE ...`: what the **owner declared**: purpose,
  notes, keep/throwaway, the key pointer, login user, port, route, the cost
  rates and their source, and which build a product *should* be on
  (`--mount PRODUCT=TAG`).
- `hermes ops observe NAME FIELD=VALUE ... --how "TEXT"`: what you **saw**:
  state, address, size, specs, and the build actually running
  (`--mount PRODUCT=TAG`), with `--incarnation PROVIDER_ID` when the provider id
  of the machine changed. `--how` is required.

Using the wrong verb is refused and the error prints the exact command to
retry. Nothing is written on a refusal.

## The --how text must be true

Write the command you ran or the API you read, for example
`aws ec2 describe-instances --profile kevin`, `doctl compute droplet get ID`,
`ssh host cat /opt/gms/BUILD`. Never write "I think", "probably" or a guess: if
you did not observe it, do not use `observe`; either leave the field alone or
put the owner's statement in `set` with a `--note`.

## Money

- Write `running_rate` and `stopped_rate` (dollars per day) only from a source
  you can name, and set `rate_source` to `api`, `catalog` or `manual`.
- Never compute a price from memory. If you do not know it, leave it unset: the
  list shows `?` and counts the card as unpriced, which is the honest answer.

## Never store secrets

No key, token, password or config content in any value, note or `--how`. The
`key_pointer` field holds a **path or a provider key name**, never the contents.

## Reading

- `hermes ops list` (add `--all` for destroyed): one line per card, `STALE`
  when not observed for 24 hours, `MISMATCH` when the build seen differs from
  the one declared, and the fleet $/day line.
- `hermes ops show NAME`, `hermes ops log [NAME]`, `hermes ops lint`.
- Add `--json` to any verb for one JSON object. Add `--dry-run` to a write verb
  to see its changes without writing.

Run `hermes ops list` before you guess what is running. When the session hint
ends with `Check first: N stale, N drift, N untracked, N unpriced.`, those are
the cards worth reading first.

## v0.2.0 rules

1. Read before you write: `ops_list` or `hermes ops list` first; never ask the
   owner for an address, key path or build tag the store knows.
2. Never type an observed field that `sync` or `check` can read; use
   `observe --how` only for facts neither can reach.
3. Read the sync proposal (`ops_sync_proposal` or `hermes ops sync`), then apply
   THAT proposal id with `hermes ops sync --apply ID`; if the apply refuses
   because the cloud changed, read the new proposal.
4. A billed action is a two-step: `hermes ops stop NAME` (or start) prints a
   plan; show it to the owner and wait for his word; only then `--yes --plan ID`.
5. Use `--max-age` before syncing; a fresh sync is not repeated.
6. Never put a secret in a `run` command line or a note: commands are logged and
   notes are shown on the page.
7. An UNKNOWN is not "gone": say which call was denied; a failed read never
   means the machine is absent.
8. After acting, record what changed with `observe --how`, and report what you
   did NOT verify.

## Tools

Four read-only tools return the same JSON as the matching `--json` verb:
`ops_list` (`list`), `ops_show NAME` (`show`), `ops_lint` (`lint`) and
`ops_sync_proposal` (`sync`). None of them writes: no tool applies a proposal,
starts, stops or runs anything. Every write stays a CLI verb (`add`, `set`,
`observe`, `adopt`, `check`, `start`, `stop`, `run`), so a change is always a
command the owner can see.

## Not yet

`create`, `destroy` and `fetch` are stubs that say NOT IMPLEMENTED (exit 2). Do
not work around them by writing a state you did not observe.
