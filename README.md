# hermes-ops

A read-only Hermes desktop page over [`james`](https://github.com/algoboy-kevin/go-james). The
plugin keeps no ledger of its own: one page lists the cloud machines you keep, with cost per
day, mounted build, state and specs, and shows what changed. Every value is a named field from
a `james --json` verb; the page has no agent tools, no hooks and no CLI verbs, and it never
writes.

Built the same way as [hermes-product](https://github.com/algoboy-kevin/hermes-product):
one repo per plugin, product knowledge in the `hermes product` store, delivery on a Hermes
kanban board.

## Where things live

| What | Where |
|---|---|
| Requirements, features, specs, release notes | `hermes product list --project hermes-ops` (the store, not this repo) |
| Delivery | kanban board `hermes-ops` (`hermes kanban --board hermes-ops list`) |
| Pointer file | [`docs/PRODUCT.md`](docs/PRODUCT.md) |

## Dev loop

```
make test       # pytest
make test-ui    # the desktop page's node tests
make doctor     # hermes plugins doctor
make validate   # catalog admission checks
make sync       # copy into ~/.hermes/plugins/ops (copy, never symlink)
make enable     # hermes plugins enable ops
```

## Branches and versions

`main` holds released code only; each release is a tagged merge. The version lives in
`plugin.yaml`, `dashboard/manifest.json` and `desktop/plugin.js` (`const VERSION`) and all
three must agree; it is bumped in the cut commit, never before. The current release is 1.0.0.

## License

MIT
