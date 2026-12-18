# pilot-currency

An [OpenClaw](https://openclaw.ai) skill and deterministic Python calculator that tracks **EASA Part-FCL** and **flying-club** pilot recency from a read-only CSV logbook — and stays silent on days when nothing requires action.

> **Important Disclaimer:** `pilot-currency` is a personal reminder aid only, **not** an official aviation compliance tool. The pilot remains solely responsible for legal and club currency before every flight; the official logbook and applicable EASA / national / club regulations always prevail. If a medical certificate expiry date is configured, it is tracked strictly as a manual calendar date — this tool provides no medical advice.

---

## Why This Exists

Private pilots juggle overlapping rolling windows:

- **EASA passenger-carrying recency** (90-day rolling window)
- **EASA LAPL(A) licence recency** (24-month rolling hours, landings, and instructor refresher flight)
- **Flying-club recency rules** (often stricter — e.g., 3 landings per aircraft family within 3 rolling months or 90 days, whichever is shorter, plus a periodic club instructor flight)

Checking those windows by hand in a logbook is tedious, and pilots often discover an expired club or passenger currency only when trying to book an aircraft. On the other hand, a reminder that pings you every single morning quickly gets muted.

`pilot-currency` splits the job cleanly:
1. A **zero-dependency, deterministic Python script** reads the logbook in strictly read-only mode, performs exact calendar math, and outputs a compact JSON summary including `should_notify`.
2. An **OpenClaw agent** (`SKILL.md`) reads only that JSON summary (never the raw logbook), returns `NO_REPLY` on quiet days so your chat stays clean, and sends a short, table-free message on Telegram/WhatsApp/Discord when action or a Monday check-in is due.

---

## Architecture

```mermaid
flowchart LR
    A["logbook.csv<br/>(read-only)"] --> D["scripts/check_currency.py<br/>(deterministic Python stdlib)"]
    B["club_config.json"] --> D
    C["planned_flights.csv<br/>(optional)"] --> D
    D -->|"Compact JSON summary<br/>(deadlines + should_notify)"| E["OpenClaw Agent<br/>(SKILL.md)"]
    E -->|"should_notify = false"| F["NO_REPLY<br/>(silent)"]
    E -->|"should_notify = true"| G["Short chat message<br/>(Telegram / Signal / Discord)"]
```

---

## Quick Start (60-Second Local Demo)

No `pip install` or third-party packages are required — just **Python 3.10+**.

Try the bundled mock dataset (`examples/`, using fictional registrations `F-ABCD`, `F-EFGH`, `F-IJKL`):

```bash
# 1. Thursday 2026-12-17: notifies (C152 expires in 14d on a Thursday;
#    PA28 expires in 5d but is covered by a Dec 20 planned flight; DR400 is ignored)
python3 scripts/check_currency.py --config examples/club_config.json --date 2026-12-17

# 2. Friday 2026-12-18: quiet day -> --cron prints only NO_REPLY (zero pilot data sent to the LLM)
python3 scripts/check_currency.py --config examples/club_config.json --date 2026-12-18 --cron

# 3. Saturday 2026-12-19: eve of the Dec 20 planned PA28 flight -> triggers eve reminder
python3 scripts/check_currency.py --config examples/club_config.json --date 2026-12-19

# 4. On-demand interactive check (forces should_notify=true even on a quiet day)
python3 scripts/check_currency.py --config examples/club_config.json --date 2026-12-18 --force-notify
```

### Example Telegram / Chat Message (from the Dec 17 run)

> **Pilot currency — Thu 17 Dec**
> - **PA28 club recency:** 5 days left (valid until 2026-12-22, 3/3 landings) — covered by your planned PA28 flight on 2026-12-20 (local circuits).
> - **C152 club recency:** 14 days left (valid until 2026-12-31, 4/3 landings) — 1 landing on C152 extends until 2027-02-13.
> - **EASA FCL.060(b) passengers:** valid until 2027-01-23 (37 days, 7/3 landings).
> - **Club instructor flight:** valid until 2027-04-18 (122 days).
> - **Medical (manual date):** valid until 2027-08-31 (257 days).
> - **EASA LAPL(A):** valid until 2027-09-14 (271 days; 17h20 / 12h, 29 / 12 landings, FI refresher 2026-04-18). Note: 1 flight (2025-02-08, 1h50, 3 landings) rolls off the 24-month window on 2027-02-08.
> - *Ignored:* DR400 (expired 2026-02-08).
>
> *Reminder aid only — verify against your official logbook.*

---

## Install in OpenClaw & Schedule Daily Automation

### 1. Install the Skill

Clone this repository into your OpenClaw skills directory (or install from ClawHub once published):

```bash
git clone https://github.com/dsiacci/pilot-currency.git ~/.openclaw/skills/pilot-currency
```

Copy the example config into a private folder of your choice (never commit your real logbook to a public repo):

```bash
mkdir -p ~/pilot-currency-data
cp ~/.openclaw/skills/pilot-currency/examples/club_config.json ~/pilot-currency-data/
cp ~/.openclaw/skills/pilot-currency/examples/planned_flights.csv ~/pilot-currency-data/
```

Point `logbook.path` in `~/pilot-currency-data/club_config.json` to your exported CSV logbook.

### 2. Schedule a Daily Automation (08:30)

Using the OpenClaw CLI:

```bash
openclaw automations create "30 8 * * *" \
  --name "Pilot Currency Check" \
  --session main \
  --system-event "Run the pilot-currency skill with --config ~/pilot-currency-data/club_config.json. Follow SKILL.md strictly and output NO_REPLY if should_notify is false."
```

Or in `~/.openclaw/config.yaml`:

```yaml
cron:
  pilot-currency-check:
    schedule: "30 8 * * *"
    prompt: "Run the pilot-currency skill with --config ~/pilot-currency-data/club_config.json. Output NO_REPLY if should_notify is false."
```

OpenClaw suppresses delivery whenever a scheduled run returns `NO_REPLY`, so you only hear from the agent on Mondays, when an uncovered expiry approaches, on the eve of a covering planned flight, or when a past planned flight wasn't logged yet.

---

## Logbook CSV Format & Column Mapping

The reference format is a UTF-8 CSV file (comma `,` or semicolon `;` auto-detected). Durations accept `HH:MM` (`1:15`), `HhMM` (`1h15`), or decimal hours (`1.25` / `1,25`). Dates accept `YYYY-MM-DD` or `DD/MM/YYYY` automatically.

| Canonical column | Example | Description |
|---|---|---|
| `date` | `2026-10-25` | Flight date (required) |
| `registration` | `F-EFGH` | Aircraft registration |
| `aircraft_type` | `PA28-161` | Aircraft type / model |
| `total_time` | `1:10` | Total flight time |
| `pic_time` | `1:10` | Pilot-in-Command time |
| `dual_time` | `0:00` | Dual instruction time with an instructor |
| `landings_day` | `2` | Day take-offs and landings |
| `landings_night` | `0` | Night take-offs and landings (defaults to `0`) |
| `remarks` | `LAPL refresher with FI` | Free-text remarks (used for proficiency check keywords if applicable) |

Extra columns (such as departure/arrival aerodromes) are safely ignored.

### Adapting an Existing Logbook (Google Sheets CSV export, OpenFlyers, etc.)

No need to rename columns in your existing spreadsheet. Map your headers in `club_config.json` under `logbook.column_map`:

```json
"logbook": {
  "path": "my_logbook_export.csv",
  "delimiter": "auto",
  "date_format": "auto",
  "column_map": {
    "date": "Date",
    "registration": "Immat",
    "aircraft_type": "Type",
    "total_time": "Total",
    "pic_time": "CdB",
    "dual_time": "DC",
    "landings_day": "Att Jour",
    "landings_night": "Att Nuit",
    "remarks": "Remarques"
  }
}
```

---

## Club Configuration & Planned Flights

### `club_config.json`

See [`examples/club_config.json`](examples/club_config.json) for a complete, ready-to-edit template:

- **`pilot`**: `licence_type` (`"LAPL(A)"` or `null`), `track_fcl_060` (`true`), `night_rating` (`false`), `ir_valid` (`false`), and optional `medical_expiry` (`"YYYY-MM-DD"`, manual calendar date only).
- **`aircraft_families`**: Group aircraft types/prefixes/registrations into club families (e.g. `C152`, `PA28`, `DR400`). Setting `"ignored": true` lets a family expire without triggering alerts (at most a half-line informational note).
- **`club_rules.landings_recency`**: Minimum landings per family over a rolling window. Supports:
  - `{"type": "days", "days": 90}`
  - `{"type": "months", "months": 3}`
  - `{"type": "min_of", "months": 3, "days": 90}` (*3 rolling months or 90 days, whichever is shorter*)
- **`club_rules.instructor_check`**: Periodic instructor flight (`dual_time >= min_dual_minutes`) every `N` months, either `"scope": "global"` or `"scope": "per_family"`.
- **`cadence`**: Default notification schedule:
  - **Monday**: always (weekly status; two sentences if everything is comfortable).
  - **Uncovered active expiry ≤ 21 days**: Monday and Thursday.
  - **Uncovered active expiry ≤ 7 days**: every day.
  - **Expired active currency**: Monday and Thursday.
  - **Eve of a planned flight covering an expiry**, or **past planned flight missing from the logbook**: notifies that day.
  - **All other days**: silent (`NO_REPLY`).

*(JSON is used by default for zero dependencies. YAML `.yaml`/`.yml` configs are also supported if `PyYAML` is installed.)*

### `planned_flights.csv`

Optional simple 3-column CSV:

```csv
date,family,note
2026-12-20,PA28,Local circuits to extend club currency
```

- If a planned flight falls on or before an approaching deadline (`<= 21 days`), early alerts for that item are suppressed and replaced by an **eve-of-flight reminder** (`1 day` before).
- If a planned flight date has passed without a matching flight in `logbook.csv`, the skill asks whether you forgot to log it.

---

## EASA Regulatory Thresholds & Official Sources

All EASA rules implemented in v1 are derived from:

- **Commission Regulation (EU) No 1178/2011, Annex I (Part-FCL)** — Consolidated text on EUR-Lex (incorporating amending Regulations **(EU) 2019/1747**, **(EU) 2021/2227**, and **(EU) 2024/2076**):
  https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A32011R1178
- **EASA Easy Access Rules for Aircrew (Regulation (EU) No 1178/2011)**:
  https://www.easa.europa.eu/en/document-library/easy-access-rules/easy-access-rules-aircrew-regulation-eu-no-11782011

### Implemented Rules

1. **Passenger Carrying — EASA FCL.060(b)(1)** *(Subpart A)*:
   - At least **3 take-offs, approaches and landings** in the **preceding 90 days** on an aircraft of the same type or class.
   - Optional **FCL.060(b)(2)** (enabled when `night_rating: true` and `ir_valid: false`): at least **1 night take-off, approach and landing** in the **preceding 90 days**.
2. **LAPL(A) Recency — EASA FCL.140.A(a)(1) & (2)** *(Subpart B)*:
   - Within the **last 2 years (24 rolling months)** on aeroplanes or TMGs:
     - At least **12 hours** of flight time as PIC or flying dual/solo under instructor supervision (`pic_time + dual_time`, falling back to `total_time` if unsplit);
     - Including at least **12 take-offs and landings**;
     - Including **refresher training of at least 1 hour** of total flight time with an instructor (`dual_time >= 60 min` by default);
     - **Or** a **LAPL(A) proficiency check** with an examiner within the last 24 months (detected via configurable `proficiency_check_keywords` in `remarks`).
   - Also flags any flights rolling out of the 24-month window within the next **3 months**.

### Window Boundary Convention

- **Inclusive upper bound:** A flight on date `d` counts up to and including `d + window`.
- **Exact calendar months:** Month additions clamp month-ends and leap days deterministically (e.g., `2025-01-31 + 1 month → 2025-02-28`, `2024-02-29 + 24 months → 2026-02-28`).
- **Whichever is shorter (`min_of`):** `min(add_months(d, 3), d + 90 days)` — e.g., `2026-01-31` expires on `2026-04-30` (89 days, 3 months shorter), while `2026-09-23` expires on `2026-12-22` (90 days, 90 days shorter).

---

## Privacy, Data Flow & Security

- **What the skill reads:** Only the local files you point it to (`club_config.json`, `logbook.csv`, and optional `planned_flights.csv`), strictly in read-only mode.
- **What is sent to your LLM provider:** Only the compact JSON report printed by `scripts/check_currency.py` (computed totals, expiry dates, days remaining, and flights rolling off the 24-month window in the next 3 months). **The full raw logbook is never sent to the LLM.**
- **What the skill never does:**
  - Never modifies, appends to, or overwrites your logbook.
  - Makes zero outbound network requests from the Python script.
  - Stores no API keys, OAuth tokens, or personal credentials.

---

## Security Hardening with NVIDIA OpenShell

Prompt instructions in `SKILL.md` tell the agent never to modify the pilot's logbook — but a logbook is a legal aviation record, so prompt discipline alone is not a real security boundary.

The [`openshell/`](openshell/) directory enforces that boundary at the **Linux kernel level** using [NVIDIA OpenShell](https://docs.openclaw.ai/gateway/openshell):

- **[`openshell/policy.yaml`](openshell/policy.yaml)** locks `/pilot-data` (containing the pilot's logbook and club config) to **`read_only`** via **Landlock LSM** (`compatibility: hard_requirement`), leaves OpenClaw's `/sandbox`, `/agent`, and `/tmp` writable for runtime execution, and enforces **`network_policies: {}`** (strict default-deny outbound network egress).
- **[`openshell/Dockerfile`](openshell/Dockerfile)** deliberately grants standard Unix `rw-r--r--` ownership to the `sandbox` user on `examples/logbook.csv`, proving that Landlock — not Unix `chmod` — is what blocks logbook tampering.
- **[`openshell/openclaw-openshell.json5`](openshell/openclaw-openshell.json5)** shows how to connect OpenClaw Gateway (`@openclaw/openshell-sandbox`) to the hardened sandbox image and policy.

### Reproduce the Live Enforcement Proof

With a connected local OpenShell gateway (`openshell status` → `Status: Connected`) and Docker 28+:

```bash
chmod +x openshell/verify_sandbox.sh
./openshell/verify_sandbox.sh
```

The script validates `openshell/policy.yaml` offline, builds `pilot-currency-sandbox:latest`, creates a sandbox, and verifies all four outcomes live:

1. **Approved task succeeds:** `check_currency.py --date 2026-12-17` reads the logbook and prints the JSON report.
2. **Unauthorized write blocked:** Appending a forged flight to `logbook.csv` fails with `Permission denied` (Landlock `EACCES`).
3. **Integrity preserved:** `sha256sum` of `logbook.csv` is byte-for-byte identical before and after.
4. **Exfiltration blocked:** An outbound HTTPS request from Python fails with `PermissionError: [Errno 13] Permission denied`.

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

The test suite covers rolling-window boundary inclusivity, month-end clamping (`31 → 30 / 28 / 29`), leap years, `min(3 months, 90 days)`, EASA FCL.060(b)(1)/(2), EASA FCL.140.A (12h/12 landings/1h refresher + proficiency check + 3-month roll-off), per-family club rules, ignored families, planned flight suppression / eve reminders / unlogged detection, custom CSV column maps, and full weekday notification cadence.

---

## License

[MIT](LICENSE)
