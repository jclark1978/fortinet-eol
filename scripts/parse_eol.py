#!/usr/bin/env python3
"""Fetch Fortinet's hardware lifecycle RSS feed and write clean EOL datasets.

Source: https://support.fortinet.com/rss/Hardware.xml

Outputs (in --out-dir, default ./data):
  hardware_eol.json            all models, plus feed metadata
  hardware_eol.csv             same rows, spreadsheet-friendly
  by-category/<category>.json  one small file per product family

Standard library only, so it runs anywhere Python 3.9+ is installed.

Usage:
  python scripts/parse_eol.py                     # fetch live feed
  python scripts/parse_eol.py --input Hardware.xml  # parse a saved copy
  python scripts/parse_eol.py --changes changes.md  # also write a diff summary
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

FEED_URL = "https://support.fortinet.com/rss/Hardware.xml"

# If the feed suddenly has far fewer items than this, something is wrong
# (outage, error page, truncated download). Fail rather than overwrite good data.
MIN_EXPECTED_ITEMS = 500

FIELDS = [
    "model",
    "category",
    "end_of_order",
    "last_service_extension",
    "end_of_support",
    "last_supported_software",
    "notice_published",
    "title_raw",
]

# Description labels in the feed -> our field names
LABELS = {
    "Category": "category",
    "End of Order": "end_of_order",
    "Last Service Extension": "last_service_extension",
    "End of Support": "end_of_support",
    "Last Supported Software Version": "last_supported_software",
}

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Family files bigger than this get split into model-number tiers, so an agent
# can read one in a single fetch. Every family but FortiGate is well under it.
SPLIT_THRESHOLD_CHARS = 40_000
# "FortiGate-60F", "FortiWiFi-81F-2R", "FortiGate-Rugged-60D" -> leading model number
MODEL_NUM_RE = re.compile(r"^[A-Za-z]+(?:[- ]Rugged)?[- ](\d+)")
TIERS = [
    ("entry-level", "entry-level (model numbers 1-99, e.g. 40F, 60F, 90G)"),
    ("mid-range", "mid-range (model numbers 100-999, e.g. 100F, 200G, 600F)"),
    ("high-end", "high-end (model numbers 1000+, e.g. 1000F, 3700F, 5001E blades)"),
    ("other", "other (no model number: VM, cloud and miscellaneous)"),
]
REVISION_RE = re.compile(r"\s*#(\d+)$")


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "fortinet-eol-parser/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def clean_value(value: str) -> str | None:
    value = value.strip().rstrip(",").strip()
    return None if value in ("", "N/A") else value


def parse_description(desc: str) -> dict:
    """'Category: X, <br/>End of Order: 2026-01-01, <br/>...' -> dict"""
    out = {}
    for part in re.split(r"<br\s*/?>", desc):
        if ":" not in part:
            continue
        label, value = part.split(":", 1)
        key = LABELS.get(label.strip())
        if key:
            out[key] = clean_value(value)
    return out


def parse_feed(xml_bytes: bytes) -> tuple[dict, list[dict]]:
    root = ET.fromstring(xml_bytes)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("No <channel> element; this is not the expected RSS feed")

    meta = {
        "source": FEED_URL,
        "feed_title": (channel.findtext("title") or "").strip(),
        "feed_last_build_date": to_iso(channel.findtext("lastBuildDate")),
    }

    records: dict[str, dict] = {}
    for item in channel.findall("item"):
        title_raw = (item.findtext("title") or "").strip()
        if not title_raw:
            continue
        # Collapse stray whitespace ("FortiGate 5053B  Power converter tray")
        title = re.sub(r"\s+", " ", title_raw)
        # A "#1" suffix marks a revised notice for the same model
        model = REVISION_RE.sub("", title)

        rec = {"model": model, "title_raw": title_raw}
        rec.update(parse_description(item.findtext("description") or ""))
        rec["notice_published"] = to_iso(item.findtext("pubDate"))

        for f in ("end_of_order", "last_service_extension", "end_of_support"):
            v = rec.get(f)
            if v is not None and not DATE_RE.match(v):
                print(f"WARN: unexpected date '{v}' for {f} on {title_raw}", file=sys.stderr)

        # Same model listed twice: the most recently published notice wins
        prev = records.get(model)
        if prev is None or (rec["notice_published"] or "") >= (prev["notice_published"] or ""):
            records[model] = rec

    rows = sorted(records.values(), key=lambda r: ((r.get("category") or "").lower(), r["model"].lower()))
    rows = [{f: r.get(f) for f in FIELDS} for r in rows]
    return meta, rows


def to_iso(rfc822: str | None) -> str | None:
    if not rfc822:
        return None
    try:
        return parsedate_to_datetime(rfc822.strip()).isoformat()
    except (TypeError, ValueError):
        return rfc822.strip()


def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-") or "Uncategorized"


def write_outputs(out_dir: Path, meta: dict, rows: list[dict]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    meta = {**meta, "record_count": len(rows)}
    (out_dir / "hardware_eol.json").write_text(
        json.dumps({"meta": meta, "records": rows}, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    with (out_dir / "hardware_eol.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if v is None else v) for k, v in r.items()})

    cat_dir = out_dir / "by-category"
    if cat_dir.exists():
        shutil.rmtree(cat_dir)  # categories can appear or disappear; rebuild each run
    cat_dir.mkdir()

    by_cat: dict[str, list[dict]] = {}
    for r in rows:
        by_cat.setdefault(r.get("category") or "Uncategorized", []).append(r)

    def dump(path: Path, payload: dict) -> int:
        text = json.dumps(payload, indent=1, ensure_ascii=False) + "\n"
        path.write_text(text, encoding="utf-8")
        return len(text)

    families = {}
    file_of: dict[str, str] = {}  # model -> file it was written to
    for cat, cat_rows in sorted(by_cat.items()):
        base = {"category": cat, "source": meta["source"]}
        single = json.dumps({**base, "records": cat_rows}, indent=1, ensure_ascii=False)
        if len(single) <= SPLIT_THRESHOLD_CHARS:
            fname = f"{slug(cat)}.json"
            dump(cat_dir / fname, {**base, "records": cat_rows})
            families[cat] = {"count": len(cat_rows), "files": {"all": f"by-category/{fname}"}}
            file_of.update({r["model"]: f"by-category/{fname}" for r in cat_rows})
            continue

        # Too big for one read: split by model-number tier
        sub = cat_dir / slug(cat)
        sub.mkdir()
        tiers: dict[str, list[dict]] = {}
        for r in cat_rows:
            tiers.setdefault(model_tier(r["model"]), []).append(r)
        files = {}
        for key, label in TIERS:
            if key not in tiers:
                continue
            fname = f"{key}.json"
            dump(sub / fname, {**base, "tier": label, "records": tiers[key]})
            files[label] = f"by-category/{slug(cat)}/{fname}"
            file_of.update({r["model"]: files[label] for r in tiers[key]})
        families[cat] = {"count": len(cat_rows), "files": files}

    index = {
        "how_to_use": (
            "Find the product family the question is about, then read only the file listed for it. "
            "Large families are split by model number: pick the tier whose range contains the model's "
            "number (FortiGate-60F -> 60 -> entry-level). Models without a number (VM, cloud, chassis "
            "names) are in 'other'. Before reading a family file, check 'filed_elsewhere': it lists "
            "models whose name doesn't match the family Fortinet filed them under (FortiSwitch-5203B "
            "is filed under FortiGate). If the model is still not found, search hardware_eol.csv, "
            "which holds every model. Paths are relative to the data/ folder: "
            "https://raw.githubusercontent.com/jclark1978/fortinet-eol/main/data/<path>"
        ),
        "source": meta["source"],
        "feed_last_build_date": meta.get("feed_last_build_date"),
        "families": families,
        "filed_elsewhere": {
            r["model"]: file_of[r["model"]] for r in sorted(rows, key=lambda r: r["model"].lower()) if filed_elsewhere(r)
        },
    }
    (out_dir / "categories.json").write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8")


def filed_elsewhere(rec: dict) -> bool:
    """True when the model name points to a different family than Fortinet's category.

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


def model_tier(model: str) -> str:
    """FortiGate-60F -> entry, FortiWiFi-81F-2R -> entry, FortiGate-1000D -> high, FortiGate-VM -> other."""
    m = MODEL_NUM_RE.match(model)
    if not m:
        return "other"
    n = int(m.group(1))
    if n < 100:
        return "entry-level"
    if n < 1000:
        return "mid-range"
    return "high-end"


def diff_summary(old_rows: list[dict], new_rows: list[dict]) -> str:
    """Markdown summary of added, changed and removed models."""
    old = {r["model"]: r for r in old_rows}
    new = {r["model"]: r for r in new_rows}
    added = [new[m] for m in new if m not in old]
    removed = [old[m] for m in old if m not in new]
    changed = []
    for m in new:
        if m in old:
            diffs = [f for f in FIELDS if f not in ("title_raw", "notice_published") and old[m].get(f) != new[m].get(f)]
            if diffs:
                changed.append((new[m], old[m], diffs))

    if not (added or removed or changed):
        return ""

    lines = [f"{len(added)} new, {len(changed)} changed, {len(removed)} removed", ""]
    if added:
        lines.append("New EOL notices:")
        for r in sorted(added, key=lambda r: (r.get("end_of_order") or "", r["model"])):
            lines.append(f"- {r['model']} ({r.get('category')}): EOO {r.get('end_of_order')}, EOS {r.get('end_of_support')}")
        lines.append("")
    if changed:
        lines.append("Changed:")
        for r, o, diffs in changed:
            detail = "; ".join(f"{f} {o.get(f)} -> {r.get(f)}" for f in diffs)
            lines.append(f"- {r['model']}: {detail}")
        lines.append("")
    if removed:
        lines.append("Removed from feed:")
        for r in removed:
            lines.append(f"- {r['model']} ({r.get('category')})")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", help="parse a saved XML file instead of fetching")
    ap.add_argument("--url", default=FEED_URL)
    ap.add_argument("--out-dir", default="data")
    ap.add_argument("--changes", help="write a markdown summary of changes vs. the existing data to this path")
    args = ap.parse_args()

    xml_bytes = Path(args.input).read_bytes() if args.input else fetch(args.url)
    meta, rows = parse_feed(xml_bytes)

    if len(rows) < MIN_EXPECTED_ITEMS:
        print(f"ERROR: only {len(rows)} records parsed (expected >= {MIN_EXPECTED_ITEMS}). Not writing.", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir)
    existing = out_dir / "hardware_eol.json"
    old_rows = json.loads(existing.read_text(encoding="utf-8"))["records"] if existing.exists() else []

    write_outputs(out_dir, meta, rows)

    if args.changes:
        Path(args.changes).write_text(diff_summary(old_rows, rows) if old_rows else f"Initial load: {len(rows)} models\n", encoding="utf-8")

    print(f"Wrote {len(rows)} models across {len({r.get('category') for r in rows})} categories to {out_dir}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
