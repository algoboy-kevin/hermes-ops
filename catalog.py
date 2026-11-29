"""Offline spec catalog: JSON files only; nothing read at import or cached."""
from __future__ import annotations
import json
import os
from pathlib import Path
try:
    from . import store
except ImportError:
    import store  # type: ignore[no-redef]

VERSION = 1
OK = 0


class CatalogError(Exception):
    """A bad file or refusal; `rule` names the CLI refusal rule."""
    def __init__(self, message, rule="catalog_file"):
        super().__init__(message)
        self.rule = rule


class UnknownSpec(CatalogError):
    def __init__(self, spec):
        super().__init__("unknown spec %r; try: hermes ops catalog list" % spec,
                         "unknown_spec")

def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)

def _paths(seed=None, user=None):
    return (Path(seed) if seed is not None
            else Path(__file__).resolve().parent / "catalog" / "specs.json",
            Path(user) if user is not None
            else store.hermes_home() / "ops" / "catalog.json")

def _read(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise CatalogError("cannot read %s: %s" % (path, exc))
    except (ValueError, TypeError) as exc:
        raise CatalogError("invalid JSON in %s: %s" % (path, exc))
    version = doc.get("version") if isinstance(doc, dict) else None
    if (not isinstance(doc, dict) or isinstance(version, bool) or version != VERSION
            or not isinstance(doc.get("specs"), dict)):
        raise CatalogError("bad catalog in %s: need version 1 and a specs object" % path)
    for name, entry in doc["specs"].items():
        bad = "bad spec %r in %s" % (name, path)
        if not isinstance(name, str) or not isinstance(entry, dict): raise CatalogError(bad)
        if not isinstance(entry.get("provider"), str) or not isinstance(entry.get("date"), str):
            raise CatalogError(bad)
        if entry.get("arch") is not None and not isinstance(entry["arch"], str):
            raise CatalogError(bad)
        if any(not isinstance(entry.get(k), int) or isinstance(entry[k], bool)
               or entry[k] < 0 for k in ("vcpu", "ram_mb")): raise CatalogError(bad)
        disk = entry.get("disk_gb")
        if disk is not None and (not isinstance(disk, int) or isinstance(disk, bool)):
            raise CatalogError(bad)
        prices = entry.get("prices")
        if not isinstance(prices, dict): raise CatalogError(bad)
        for region, price in prices.items():
            if not isinstance(region, str) or not isinstance(price, dict) or not all(
                    _number(price.get(k)) for k in ("hour", "day")): raise CatalogError(bad)
            if any(price.get(k) is not None and not isinstance(price[k], str)
                   for k in ("source", "date")): raise CatalogError(bad)
            if price.get("stopped_day") is not None and not _number(price["stopped_day"]):
                raise CatalogError(bad)
    return doc["specs"]

def load(seed_path=None, user_path=None):
    """The user wins per spec and per price region; a read creates nothing."""
    seed, user = _paths(seed_path, user_path)
    entries = dict(_read(seed))
    if user.exists():
        for name, entry in _read(user).items():
            old = entries.get(name)
            if old is None:
                entries[name] = entry
                continue
            prices = dict(old.get("prices") or {})
            prices.update(entry.get("prices") or {})
            merged = dict(old, **entry)
            merged["prices"] = prices
            entries[name] = merged
    return entries

def price_for(entry, region):
    """REGION's price, else `*`, else None."""
    prices = (entry or {}).get("prices") or {}
    return prices.get(region) or prices.get("*")

def save(entries, path=None):
    """Write the user file atomically: a full tmp file, then os.replace."""
    target = Path(path) if path is not None else _paths()[1]
    tmp = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"version": VERSION, "specs": entries},
                                  indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(target))
    except OSError as exc:
        raise CatalogError("cannot write %s: %s" % (target, exc))

def set_price(entries, spec, region, hour, source, today, *, stopped_day=None,
              provider=None, vcpu=None, ram_mb=None, arch=None):
    """Return a new entry map with one price; never mutate the input."""
    if not _number(hour) or hour <= 0: raise CatalogError("--hour must be greater than 0", "range")
    if not source or not str(source).strip() or not region or not str(region).strip():
        raise CatalogError("set-price needs --source and a REGION", "missing")
    out = {name: dict(entry) for name, entry in entries.items()}
    entry = out.get(spec)
    if entry is None:
        if not provider or vcpu is None or ram_mb is None: raise UnknownSpec(spec)
        entry = dict(provider=provider, arch=arch, vcpu=vcpu, ram_mb=ram_mb,
                     disk_gb=None, date=today, prices={})
        out[spec] = entry
    price = dict(hour=hour, day=round(hour * 24, 4), source=str(source), date=today)
    if stopped_day is not None: price["stopped_day"] = stopped_day
    prices = dict(entry.get("prices") or {})
    prices[region] = price
    entry["prices"] = prices
    return out

def refresh(entries, account, slugs, today, *, runner=None):
    """One `doctl size list` through cloud's runner; all requested slugs or none."""
    import cloud
    import providers
    import spawn
    argv = ["doctl", "--context", account, "compute", "size", "list", "--output", "json"]
    try:
        payload = cloud._call("refresh", argv, runner or spawn.run_command,
                              cloud._DO_DENIED, folded=True)
    except providers.ProviderError as exc:
        raise CatalogError(str(exc), "provider")
    found = {row.get("slug"): row for row in payload if isinstance(row, dict)} \
        if isinstance(payload, list) else {}
    out = {name: dict(entry) for name, entry in entries.items()}
    for slug in [text.strip() for text in (slugs or "").split(",") if text.strip()]:
        row = found.get(slug)
        if row is None or not row.get("available"): raise UnknownSpec(slug)
        hour = row.get("price_hourly")
        if not _number(hour): raise CatalogError("no hourly price for %r" % slug, "format")
        out[slug] = dict(
            provider="digitalocean", arch=None, vcpu=row.get("vcpus"),
            ram_mb=row.get("memory"), disk_gb=row.get("disk"), date=today,
            prices={"*": dict(hour=hour, day=round(hour * 24, 4),
                              source="doctl size list", date=today)})
    return out, argv

def enrich(entry, spec, region, fields):
    """Fill rates and observed size facts the owner did not supply."""
    fields = dict(fields)
    price = price_for(entry, region)
    suffix = None
    if price:
        for key, field in (("day", "running_rate"), ("stopped_day", "stopped_rate")):
            if price.get(key) is not None and fields.get(field) is None:
                fields[field] = price[key]
                if field == "running_rate" and not fields.get("rate_source"):
                    fields["rate_source"] = "catalog"
        suffix = "rates from catalog %s %s %s" % (spec, region, entry["date"])
    observed = dict(size_slug=spec, cpu_count=entry["vcpu"], ram_mb=entry["ram_mb"])
    if entry.get("disk_gb") is not None: observed["storage_gb"] = entry["disk_gb"]
    return fields, observed, "catalog:%s@%s" % (spec, entry["date"]), suffix

def apply_fields(entry, spec, region, card):
    """The empty fields `catalog apply` may fill on an existing card."""
    fields = {key: card.get(key) for key in ("running_rate", "stopped_rate")}
    declared, observed, how, suffix = enrich(entry, spec, region, fields)
    observed = {key: value for key, value in observed.items()
                if key != "size_slug" and value is not None and card.get(key) is None}
    declared = {key: value for key, value in declared.items()
                if value is not None and card.get(key) is None}
    rates = any(key in declared for key in ("running_rate", "stopped_rate"))
    if rates and card.get("rate_source") is None:
        declared["rate_source"] = "catalog"
    else:
        declared.pop("rate_source", None)
    return declared, observed, how, suffix

def list_view(entries, provider=None):
    """Sorted text lines and JSON rows."""
    lines, rows = [], []
    for name in sorted(entries):
        entry = entries[name]
        if provider and entry.get("provider") != provider: continue
        rows.append(dict(name=name, **entry))
        lines.append("%s  %s  %s  %dx  %s  %d price(s)" % (
            name, entry["provider"], entry.get("arch") or "-", entry["vcpu"],
            entry["ram_mb"], len(entry.get("prices") or {})))
    return ("".join(line + "\n" for line in lines) or "(empty)\n"), rows

def show_view(entries, spec):
    """Every field and price row of one spec, plus its JSON object."""
    if spec not in entries: raise UnknownSpec(spec)
    entry = entries[spec]
    lines = ["%s  %s: %s" % (spec, field, "-" if entry.get(field) is None else entry[field])
             for field in ("provider", "arch", "vcpu", "ram_mb", "disk_gb", "date")]
    lines += ["%s  price %s: %s" % (spec, region, json.dumps(price, sort_keys=True))
              for region, price in sorted((entry.get("prices") or {}).items())]
    return "\n".join(lines) + "\n", dict(name=spec, **entry)

def _json(payload):
    return json.dumps(dict(ok=True, exit=OK, **payload)) + "\n"

def dispatch(args, *, now, json_mode):
    """The four catalog verbs. Never opens the store or starts a process."""
    action = args.catalog_action
    entries = load()
    if action == "list":
        text, specs = list_view(entries, getattr(args, "provider", None))
        return OK, _json({"specs": specs}) if json_mode else text, ""
    if action == "show":
        text, spec = show_view(entries, args.spec)
        return OK, _json({"spec": spec}) if json_mode else text, ""
    if action == "set-price":
        entries = set_price(entries, args.spec, args.region, args.hour, args.source,
                            now[:10], stopped_day=args.stopped_day, provider=args.provider,
                            vcpu=args.vcpu, ram_mb=args.ram_mb, arch=args.arch)
        save(entries)
        return OK, _json({"spec": entries[args.spec]}) if json_mode else \
            "set-price %s %s\n" % (args.spec, args.region), ""
    if getattr(args, "provider", None) == "aws":
        raise CatalogError("aws prices are entered with: hermes ops catalog set-price",
                           "format")
    if (getattr(args, "provider", None) != "digitalocean" or not args.account
            or not (args.specs or "").replace(",", "").strip()):
        raise CatalogError("refresh needs --provider digitalocean --account A"
                           " --spec SLUG[,SLUG...]", "missing")
    entries, argv = refresh(entries, args.account, args.specs, now[:10])
    save(entries)
    return OK, _json({"specs": list(entries.values()), "argv": argv}) if json_mode else \
        "refresh %s\n" % " ".join(argv), ""
