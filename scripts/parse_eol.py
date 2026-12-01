#!/usr/bin/env python3
"""Fetch Fortinet's product lifecycle RSS feeds and write clean EOL datasets.

Feeds:
  hardware  https://support.fortinet.com/rss/Hardware.xml
  software  https://support.fortinet.com/rss/Software.xml
  services  https://support.fortinet.com/rss/Services.xml

Output (in --out-dir, default ./data):
  index.json                       entry point: what each dataset holds and where
  hardware/index.json              product families, their files, filed_elsewhere
  hardware/by-category/...         one file per family (large ones split by model tier)
  software/index.json              products and their files
  software/by-product/<Product>.json   every version of one product (FortiOS, FortiManager, ...)
  services/services.json           every service, subscription and license SKU (small)
  <dataset>/all.json, all.csv      full dataset, for searching

Standard library only, so it runs anywhere Python 3.9+ is installed.

Usage:
  python scripts/parse_eol.py                          # fetch all three feeds
  python scripts/parse_eol.py --input-dir saved/       # parse Hardware.xml etc. from a folder
  python scripts/parse_eol.py --changes changes.md     # also write a change summary
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path

BASE_FEED = "https://support.fortinet.com/rss/"
RAW_BASE = "https://raw.githubusercontent.com/jclark1978/fortinet-eol/main/data/"

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
REVISION_RE = re.compile(r"\s*#(\d+)$")
# "FortiOS 7.4", "FortiNAC 9.1*", "FortiClient (Windows) 7.2" -> product, version
SOFTWARE_TITLE_RE = re.compile(r"^(.*?)\s+v?(\d+(?:\.\d+)*[A-Za-z0-9.]*)\*?$")

# Family files bigger than this get split into model-number tiers, so an agent
# can read one in a single fetch. Only FortiGate hardware is over it today.
SPLIT_THRESHOLD_CHARS = 40_000
# "FortiGate-60F", "FortiWiFi-81F-2R", "FortiGate-Rugged-60D" -> leading model number
MODEL_NUM_RE = re.compile(r"^[A-Za-z]+(?:[- ]Rugged)?[- ](\d+)")
TIERS = [
    ("entry-level", "entry-level (model numbers 1-99, e.g. 40F, 60F, 90G)"),
    ("mid-range", "mid-range (model numbers 100-999, e.g. 100F, 200G, 600F)"),
    ("high-end", "high-end (model numbers 1000+, e.g. 1000F, 3700F, 5001E blades)"),
    ("other", "other (no model number: VM, cloud and miscellaneous)"),
]

DATASETS = {
    "hardware": {
        "feed": "Hardware.xml",
        "min_items": 500,
        "key": "model",
        "fields": ["model", "category", "end_of_order", "last_service_extension", "end_of_support",
                   "last_supported_software", "notice_published", "title_raw"],
        "labels": {
            "Category": "category",
            "End of Order": "end_of_order",
            "Last Service Extension": "last_service_extension",
            "End of Support": "end_of_support",
            "Last Supported Software Version": "last_supported_software",
        },
    },
    "software": {
        "feed": "Software.xml",
        "min_items": 300,
        "key": "title",
        "fields": ["product", "version", "release", "end_of_engineering_support", "end_of_support",
                   "notice_published", "title"],
        "labels": {
            "Release": "release",
            "End of Engineering Support": "end_of_engineering_support",
            "End of Support": "end_of_support",
        },
    },
    "services": {
        "feed": "Services.xml",
        "min_items": 50,
        "key": "name",
        "fields": ["name", "category", "end_of_order", "last_service_extension", "end_of_support",
                   "notice_published", "title_raw"],
        "labels": {
            "Category": "category",
            "End of Order": "end_of_order",
            "Last Service Extension": "last_service_extension",
            "End of Support": "end_of_support",
        },
    },
}

DATE_FIELDS = {"end_of_order", "last_service_extension", "end_of_support", "release", "end_of_engineering_support"}


# ---------------------------------------------------------------- parsing

def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "fortinet-eol-parser/2.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def to_iso(rfc822: str | None) -> str | None:
    if not rfc822:
        return None
    try:
        return parsedate_to_datetime(rfc822.strip()).isoformat()
    except (TypeError, ValueError):
        return rfc822.strip()


def clean_value(value: str) -> str | None:
    value = value.strip().rstrip(",").strip()
    return None if value in ("", "N/A") else value


def parse_description(desc: str, labels: dict) -> dict:
    """'Category: X, <br/>End of Order: 2026-01-01, <br/>...' -> dict"""
    out = {}
    for part in re.split(r"<br\s*/?>", desc):
        if ":" not in part:
            continue
        label, value = part.split(":", 1)
        key = labels.get(label.strip())
        if key:
            out[key] = clean_value(value)
    return out


def version_key(v: str | None) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.]", v or "0"))


def parse_feed(name: str, xml_bytes: bytes) -> tuple[dict, list[dict]]:
    cfg = DATASETS[name]
    channel = ET.fromstring(xml_bytes).find("channel")
    if channel is None:
        raise ValueError(f"{name}: no <channel> element; not the expected RSS feed")

    meta = {
        "source": BASE_FEED + cfg["feed"],
        "feed_title": (channel.findtext("title") or "").strip(),
        "feed_last_build_date": to_iso(channel.findtext("lastBuildDate")),
    }

    records: dict[str, dict] = {}
    for item in channel.findall("item"):
        title_raw = (item.findtext("title") or "").strip()
        if not title_raw:
            continue
        title = re.sub(r"\s+", " ", title_raw)  # collapse stray spaces
        rec = parse_description(item.findtext("description") or "", cfg["labels"])
        rec["notice_published"] = to_iso(item.findtext("pubDate"))

        if name == "software":
            m = SOFTWARE_TITLE_RE.match(title)
            rec["product"], rec["version"] = (m.group(1), m.group(2)) if m else (title, None)
            rec["title"] = title
            key = title
        else:
            key = REVISION_RE.sub("", title)  # "#1" marks a revised notice for the same item
            rec[cfg["key"]] = key
            rec["title_raw"] = title_raw

        for f in DATE_FIELDS & rec.keys():
            if rec[f] is not None and not DATE_RE.match(rec[f]):
                print(f"WARN {name}: unexpected date '{rec[f]}' for {f} on {title_raw}", file=sys.stderr)

        # Same item listed twice: the most recently published notice wins
        prev = records.get(key)
        if prev is None or (rec["notice_published"] or "") >= (prev["notice_published"] or ""):
            records[key] = rec

    if name == "software":
        order = lambda r: (r["product"].lower(), version_key(r["version"]))
    else:
        order = lambda r: ((r.get("category") or "").lower(), r[cfg["key"]].lower())
    rows = [{f: r.get(f) for f in cfg["fields"]} for r in sorted(records.values(), key=order)]
    return meta, rows


# ---------------------------------------------------------------- writing

def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-") or "Uncategorized"


def dump(path: Path, payload) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=1, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")
    return len(text)


def write_all(ds_dir: Path, name: str, meta: dict, rows: list[dict]) -> None:
    fields = DATASETS[name]["fields"]
    dump(ds_dir / "all.json", {"meta": {**meta, "record_count": len(rows)}, "records": rows})
    with (ds_dir / "all.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if v is None else v) for k, v in r.items()})


def model_tier(model: str) -> str:
    """FortiGate-60F -> entry-level, FortiGate-1000D -> high-end, FortiGate-VM -> other."""
    m = MODEL_NUM_RE.match(model)
    if not m:
        return "other"
    n = int(m.group(1))
    return "entry-level" if n < 100 else "mid-range" if n < 1000 else "high-end"


def filed_elsewhere(rec: dict) -> bool:
    """True when a hardware model's name points to a different family than Fortinet's category.

    FortiSwitch-5203B (category FortiGate) -> True
    FortiWiFi-60F (category FortiGate)     -> False, documented in the FortiGate tiers
    FortiVoiceEnterprise-100E (FortiVoice) -> False, the name starts with the family
    """
    m = re.match(r"(Forti[A-Za-z]+)", rec["model"])
    if not m:
        return False
    name, cat = m.group(1).lower(), (rec.get("category") or "").lower()
    if not cat or cat.startswith(name) or name.startswith(cat):
        return False
    if cat == "fortigate" and name in ("fortiwifi", "fortigaterugged"):
        return False
    return True


def write_hardware(ds_dir: Path, meta: dict, rows: list[dict]) -> dict:
    by_cat: dict[str, list[dict]] = {}
    for r in rows:
        by_cat.setdefault(r.get("category") or "Uncategorized", []).append(r)

    families, file_of = {}, {}
    for cat, cat_rows in sorted(by_cat.items()):
        base = {"category": cat, "source": meta["source"]}
        if len(json.dumps({**base, "records": cat_rows}, indent=1, ensure_ascii=False)) <= SPLIT_THRESHOLD_CHARS:
            path = f"hardware/by-category/{slug(cat)}.json"
            dump(ds_dir.parent / path, {**base, "records": cat_rows})
            families[cat] = {"count": len(cat_rows), "files": {"all": path}}
            file_of.update({r["model"]: path for r in cat_rows})
            continue
        tiers: dict[str, list[dict]] = {}
        for r in cat_rows:
            tiers.setdefault(model_tier(r["model"]), []).append(r)
        files = {}
        for key, label in TIERS:
            if key in tiers:
                path = f"hardware/by-category/{slug(cat)}/{key}.json"
                dump(ds_dir.parent / path, {**base, "tier": label, "records": tiers[key]})
                files[label] = path
                file_of.update({r["model"]: path for r in tiers[key]})
        families[cat] = {"count": len(cat_rows), "files": files}

    return {
        "how_to_use": (
            "Check 'filed_elsewhere' first: it lists models whose name doesn't match the family Fortinet "
            "filed them under (FortiSwitch-5203B is filed under FortiGate). Otherwise find the family and read "
            "only its file. FortiGate is split by model number: pick the tier containing the model's number "
            "(FortiGate-60F -> 60 -> entry-level); FortiWiFi and FortiGate-Rugged are in the FortiGate tiers. "
            "If still not found, search hardware/all.csv. Paths are relative to " + RAW_BASE
        ),
        "source": meta["source"],
        "feed_last_build_date": meta["feed_last_build_date"],
        "record_count": len(rows),
        "families": families,
        "filed_elsewhere": {
            r["model"]: file_of[r["model"]] for r in sorted(rows, key=lambda r: r["model"].lower()) if filed_elsewhere(r)
        },
    }


def write_software(ds_dir: Path, meta: dict, rows: list[dict]) -> dict:
    by_prod: dict[str, list[dict]] = {}
    for r in rows:
        by_prod.setdefault(r["product"], []).append(r)
    products = {}
    for prod, prod_rows in sorted(by_prod.items(), key=lambda kv: kv[0].lower()):
        path = f"software/by-product/{slug(prod)}.json"
        dump(ds_dir.parent / path, {"product": prod, "source": meta["source"], "records": prod_rows})
        latest = max(prod_rows, key=lambda r: version_key(r["version"]))
        products[prod] = {"count": len(prod_rows), "latest_version_listed": latest["version"], "file": path}
    return {
        "how_to_use": (
            "Software lifecycle is per major.minor release (FortiOS 7.4, FortiManager 7.6), not per patch. "
            "Find the product and read its file. FortiGate firmware is 'FortiOS'; FortiSwitch firmware is "
            "'FortiSwitchOS'; FortiClient is split by platform (Windows, Mac, Linux). If not found, search "
            "software/all.csv. Paths are relative to " + RAW_BASE
        ),
        "source": meta["source"],
        "feed_last_build_date": meta["feed_last_build_date"],
        "record_count": len(rows),
        "products": products,
    }


def write_services(ds_dir: Path, meta: dict, rows: list[dict]) -> dict:
    dump(ds_dir / "services.json", {"source": meta["source"], "records": rows})
    cats: dict[str, int] = {}
    for r in rows:
        c = r.get("category") or "Uncategorized"
        cats[c] = cats.get(c, 0) + 1
    return {
        "how_to_use": (
            "Services, subscriptions, bundles and license SKUs. Names are free text, so read "
            "services/services.json (one small file) and search the 'name' field by keyword. "
            "Paths are relative to " + RAW_BASE
        ),
        "source": meta["source"],
        "feed_last_build_date": meta["feed_last_build_date"],
        "record_count": len(rows),
        "file": "services/services.json",
        "categories": dict(sorted(cats.items())),
    }


WRITERS = {"hardware": write_hardware, "software": write_software, "services": write_services}


# ---------------------------------------------------------------- change summary

def diff_summary(name: str, old_rows: list[dict], new_rows: list[dict]) -> str:
    cfg = DATASETS[name]
    key = cfg["key"]
    old = {r[key]: r for r in old_rows}
    new = {r[key]: r for r in new_rows}
    skip = {"title_raw", "notice_published", "title"}
    added = [new[k] for k in new if k not in old]
    removed = [old[k] for k in old if k not in new]
    changed = []
    for k in new:
        if k in old:
            diffs = [f for f in cfg["fields"] if f not in skip and old[k].get(f) != new[k].get(f)]
            if diffs:
                changed.append((k, old[k], new[k], diffs))
    if not (added or removed or changed):
        return ""

    def brief(r):
        if name == "software":
            return f"released {r.get('release')}, EOES {r.get('end_of_engineering_support')}, EOS {r.get('end_of_support')}"
        return f"({r.get('category')}): EOO {r.get('end_of_order')}, EOS {r.get('end_of_support')}"

    lines = [f"### {name.title()}: {len(added)} new, {len(changed)} changed, {len(removed)} removed", ""]
    if added:
        lines += ["New:"] + [f"- {r[key]} {brief(r)}" for r in added] + [""]
    if changed:
        lines += ["Changed:"] + [
            f"- {k}: " + "; ".join(f"{f} {o.get(f)} -> {n.get(f)}" for f in diffs) for k, o, n, diffs in changed
        ] + [""]
    if removed:
        lines += ["Removed from feed:"] + [f"- {r[key]}" for r in removed] + [""]
    return "\n".join(lines)


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input-dir", help="folder holding Hardware.xml, Software.xml and Services.xml")
    ap.add_argument("--out-dir", default="data")
    ap.add_argument("--changes", help="write a markdown summary of changes vs. the existing data to this path")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    parsed = {}
    for name, cfg in DATASETS.items():
        xml_bytes = (Path(args.input_dir) / cfg["feed"]).read_bytes() if args.input_dir else fetch(BASE_FEED + cfg["feed"])
        meta, rows = parse_feed(name, xml_bytes)
        if len(rows) < cfg["min_items"]:
            print(f"ERROR {name}: only {len(rows)} records (expected >= {cfg['min_items']}). Nothing written.", file=sys.stderr)
            return 1
        parsed[name] = (meta, rows)

    changes, top = [], {}
    for name, (meta, rows) in parsed.items():
        ds_dir = out_dir / name
        old_file = ds_dir / "all.json"
        old_rows = json.loads(old_file.read_text(encoding="utf-8"))["records"] if old_file.exists() else []
        if ds_dir.exists():
            shutil.rmtree(ds_dir)  # files can appear or disappear; rebuild each run
        ds_dir.mkdir(parents=True)

        write_all(ds_dir, name, meta, rows)
        index = WRITERS[name](ds_dir, meta, rows)
        dump(ds_dir / "index.json", index)
        top[name] = {
            "index": f"{name}/index.json",
            "record_count": len(rows),
            "feed_last_build_date": meta["feed_last_build_date"],
            "source": meta["source"],
        }
        summary = diff_summary(name, old_rows, rows) if old_rows else f"### {name.title()}: initial load, {len(rows)} records\n"
        if summary:
            changes.append(summary)
        print(f"{name}: {len(rows)} records")

    dump(out_dir / "index.json", {
        "how_to_use": (
            "Pick the dataset, read its index.json, then read only the file it points to. "
            "hardware = appliances, models and accessories (End of Order, Last Service Extension, End of Support). "
            "software = OS and application releases by major.minor version (Release, End of Engineering Support, "
            "End of Support). services = subscriptions, bundles, licenses and professional services (End of Order, "
            "Last Service Extension, End of Support). Paths are relative to " + RAW_BASE
        ),
        "datasets": top,
    })

    if args.changes:
        Path(args.changes).write_text("\n".join(changes), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
