# hermes-ops

A Hermes plugin (`hermes ops`), built the same way as [hermes-product](https://github.com/algoboy-kevin/hermes-product):
one repo per plugin, product knowledge in the `hermes product` store, delivery on a Hermes kanban board.

> **Status: scaffold.** The product is not defined yet. `hermes ops` is a loud stub
> (`NOT IMPLEMENTED`, exit 2). Nothing here is a feature.

## Where things live

| What | Where |
|---|---|
| Requirements, features, specs, release notes | `hermes product list --project hermes-ops` (the store, not this repo) |
| Delivery | kanban board `hermes-ops` (`hermes kanban --board hermes-ops list`) |
| Pointer file | [`docs/PRODUCT.md`](docs/PRODUCT.md) |

## Dev loop

```
make test       # pytest
make doctor     # hermes plugins doctor
make validate   # catalog admission checks
make sync       # copy into ~/.hermes/plugins/ops (copy, never symlink)
make enable     # hermes plugins enable ops
```

## Branches and versions

`main` holds released code only; each release is a tagged merge. The version lives in
`plugin.yaml` and is bumped in the cut commit, never before.

## License

MIT
