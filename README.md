# fortinet-eol

Fortinet hardware end-of-life dates, parsed from Fortinet's official
[Product Lifecycle (Hardware) RSS feed](https://support.fortinet.com/rss/Hardware.xml)
into clean JSON and CSV. A GitHub Action refreshes it every Monday and commits only
when Fortinet's data changes.

## Files

| File | What it is |
|---|---|
| `data/hardware_eol.json` | Every model (about 1,500), plus feed metadata |
| `data/hardware_eol.csv` | Same rows for Excel or Sheets |
| `data/categories.json` | Start here: every product family, its record count and which file(s) to read |
| `data/by-category/<Family>.json` | One small file per family (FortiSwitch, FortiAP, FortiAnalyzer, ...) |
| `data/by-category/FortiGate/*.json` | FortiGate is split by model number: `entry-level` (1-99), `mid-range` (100-999), `high-end` (1000+), `other` (VM, no number) |
| `scripts/parse_eol.py` | The parser (Python standard library only) |

## Record fields

| Field | Meaning |
|---|---|
| `model` | Model or SKU, cleaned (extra spaces and `#1` revision suffixes removed) |
| `category` | Fortinet's product family label |
| `end_of_order` | Last day to order (EOO), `YYYY-MM-DD` |
| `last_service_extension` | Last day to buy or extend a support contract |
| `end_of_support` | End of support (EOS), `YYYY-MM-DD` |
| `last_supported_software` | Last supported OS version when Fortinet lists one, else `null` |
| `notice_published` | When Fortinet published the notice (ISO 8601) |
| `title_raw` | The title exactly as it appears in the feed |

Missing values (`N/A` in the feed) are `null` in JSON and empty in CSV.

## Notes for AI agents

- Don't load `hardware_eol.json` whole. Read `data/categories.json` (about 13 KB),
  find the family, and open only the file it lists. A FortiSwitch question never
  needs FortiGate data.
- Check `filed_elsewhere` in `categories.json` first. Fortinet files some models
  under a family their name doesn't suggest (FortiSwitch-5203B is under FortiGate,
  FortiAP-U models under ControllerWireless). It maps each of those models to its file.
- If a model still isn't found, search `hardware_eol.csv` before saying it isn't
  listed. With a shell: `curl -fsSL <raw URL>/hardware_eol.csv | grep -i "<model>"`.
- Any family too big for one read (over 40K characters, currently only FortiGate) is
  split by model number. Pick the tier that contains the model's number: FortiGate-60F
  is 60, so `entry-level`. FortiWiFi and FortiGate-Rugged models are in the FortiGate tiers.
- Raw URLs: `https://raw.githubusercontent.com/jclark1978/fortinet-eol/main/data/<file>`
- Model names follow Fortinet's naming, e.g. `FortiGate-100F`, `FortiSwitch-1048E`,
  `FortiAP-231F`. Variants such as `-USG`, `-LENC`, `-DC` are separate records.
- Status is not stored. Compare the dates to today: on or after `end_of_order` means
  end of sale; on or after `end_of_support` means unsupported.
- If a model isn't anywhere in the data, it isn't in Fortinet's lifecycle feed. Don't
  conclude it's orderable; confirm on the Fortinet Support portal.
- When Fortinet reissues a notice for a model, the newest notice is kept.

## Schedule

`.github/workflows/update-eol.yml` runs every Monday at 10:17 UTC and can be started
by hand from the Actions tab (**Run workflow**). Each run writes a summary of new,
changed and removed models to the run page and to the commit message. If the feed
returns fewer than 500 records, the run fails without touching the data.

## Run locally

```bash
python3 scripts/parse_eol.py                       # fetch the live feed
python3 scripts/parse_eol.py --input Hardware.xml  # parse a saved copy
```
