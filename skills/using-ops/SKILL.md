---
name: using-ops
description: "Use when you start, stop or find a cloud machine."
---

# Using hermes ops

`hermes ops` keeps one **card** per cloud machine (EC2 instance or droplet) in a
single SQLite file. You are the only writer. The owner reads the cards on the
Ops page and in `hermes ops list`, so a card is only useful if it is true and
current. v0.1.0 has no cloud sync: nothing updates a card unless you do.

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

Run `hermes ops list` before you guess what is running.

## Not in v0.1.0

`sync`, `check`, `ssh`, `run`, `tunnel`, `start`, `stop`, `create` and the
`destroy` verb are stubs that say NOT IMPLEMENTED (exit 2). Do not work around
them by writing a state you did not observe.
