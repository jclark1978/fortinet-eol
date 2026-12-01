# fortinet-eol

Fortinet product lifecycle dates for hardware, software and services, parsed from
Fortinet's official RSS feeds into clean JSON and CSV. A GitHub Action refreshes all
three every Monday and commits only when Fortinet's data changes.

| Dataset | Source feed | What it covers | Dates |
|---|---|---|---|
| `hardware` | [Hardware.xml](https://support.fortinet.com/rss/Hardware.xml) | Appliances, models, accessories, transceivers (about 1,500) | End of Order, Last Service Extension, End of Support, Last Supported Software |
| `software` | [Software.xml](https://support.fortinet.com/rss/Software.xml) | OS and application releases by major.minor version: FortiOS 7.4, FortiManager 7.6, FortiSwitchOS 7.2 (about 770) | Release, End of Engineering Support, End of Support |
| `services` | [Services.xml](https://support.fortinet.com/rss/Services.xml) | Subscriptions, bundles, licenses, cloud and professional services (about 160) | End of Order, Last Service Extension, End of Support |

## Layout

```
data/
  index.json                         start here: the three datasets and their index files
  hardware/
    index.json                       families, files, and filed_elsewhere
    by-category/<Family>.json        one file per family (FortiSwitch, FortiAP, ...)
    by-category/FortiGate/<tier>.json  entry-level (1-99), mid-range (100-999), high-end (1000+), other (VM)
    all.json, all.csv                every hardware record
  software/
    index.json                       products, latest version listed, files
    by-product/<Product>.json        every version of one product (FortiOS.json, FortiManager.json, ...)
    all.json, all.csv
  services/
    index.json
    services.json                    every service record (one small file)
    all.json, all.csv
scripts/parse_eol.py                 the parser (Python standard library only)
```

## Record fields

**Hardware**: `model`, `category`, `end_of_order`, `last_service_extension`,
`end_of_support`, `last_supported_software`, `notice_published`, `title_raw`

**Software**: `product`, `version` (major.minor), `release`, `end_of_engineering_support`,
`end_of_support`, `notice_published`, `title`

**Services**: `name`, `category`, `end_of_order`, `last_service_extension`,
`end_of_support`, `notice_published`, `title_raw`

Dates are `YYYY-MM-DD`. Missing values (`N/A` in the feed) are `null` in JSON and empty in CSV.

## Notes for AI agents

- Raw URLs: `https://raw.githubusercontent.com/jclark1978/fortinet-eol/main/data/<path>`
- Read `data/index.json`, then the dataset's `index.json`, then only the one file it
  points to. Don't load `all.json` for a lookup.
- **Hardware:** check `filed_elsewhere` in `hardware/index.json` first. Fortinet files some
  models under a family their name doesn't suggest (FortiSwitch-5203B is under FortiGate).
  FortiWiFi and FortiGate-Rugged models are in the FortiGate tier files.
- **Software:** lifecycle is per major.minor release, not per patch. FortiOS 7.4.8 follows
  the FortiOS 7.4 dates. FortiGate firmware is `FortiOS`, FortiSwitch firmware is
  `FortiSwitchOS`, and FortiClient is split by platform.
- **Services:** names are free text, so read `services/services.json` and search by keyword.
- **Not found:** search the dataset's `all.csv` before saying an item isn't listed.
  With a shell: `curl -fsSL <raw URL>/hardware/all.csv | grep -i "<term>"`.
  If it's still missing, it isn't in Fortinet's feed. Don't conclude anything about its
  status; confirm on the Fortinet Support portal.
- Status isn't stored. Compare the dates to today's date.
- When Fortinet reissues a notice, the newest one is kept.

## Schedule

`.github/workflows/update-eol.yml` runs every Monday at 10:17 UTC and can be started by
hand from the Actions tab (**Run workflow**). Each run lists new, changed and removed
items per dataset on the run page and in the commit message. If any feed returns far
fewer records than expected, the run fails without touching the data.

## Run locally

```bash
python3 scripts/parse_eol.py                        # fetch all three feeds
python3 scripts/parse_eol.py --input-dir saved/     # parse Hardware.xml, Software.xml, Services.xml from a folder
```
