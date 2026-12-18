#!/usr/bin/env python3
"""Deterministic EASA & flying-club pilot currency calculator.

Reads a pilot logbook (CSV), club/pilot configuration (JSON, or YAML if PyYAML
is installed), and optional planned flights (CSV) in strictly read-only mode,
and emits a structured JSON report on stdout.

No third-party dependencies are required (Python 3.10+ standard library only).

Disclaimer: This tool is a personal reminder aid only, not an official aviation
compliance system. The pilot remains solely responsible for legal currency; the
official logbook and applicable regulations always prevail.
"""

from __future__ import annotations

import argparse
import calendar
import csv
import json
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable


DISCLAIMER = (
    "Personal reminder aid only, not an official compliance tool. "
    "The pilot remains solely responsible for regulatory and club currency; "
    "the official logbook and applicable EASA/club regulations always prevail."
)

DEFAULT_COLUMN_MAP: dict[str, list[str]] = {
    "date": ["date", "flight_date", "jour"],
    "registration": ["registration", "immatriculation", "immat", "tail", "aircraft_id"],
    "aircraft_type": ["aircraft_type", "type", "aircraft", "model", "type_avion"],
    "total_time": ["total_time", "total", "block_time", "flight_time", "temps_total", "duree"],
    "pic_time": ["pic_time", "pic", "cdb", "pilot_in_command", "temps_cdb"],
    "dual_time": ["dual_time", "dual", "dc", "instructor_time", "double_commande", "temps_dc"],
    "landings_day": ["landings_day", "day_landings", "landings", "att_jour", "atterrissages_jour"],
    "landings_night": ["landings_night", "night_landings", "att_nuit", "atterrissages_nuit"],
    "remarks": ["remarks", "notes", "comment", "comments", "remarques"],
}

DEFAULT_CADENCE: dict[str, Any] = {
    "weekly_weekdays": [0],          # Monday
    "warning_weekdays": [0, 3],      # Monday & Thursday
    "expired_weekdays": [0, 3],      # Monday & Thursday
    "warning_days": 21,
    "critical_days": 7,
    "planned_flight_reminder_days": 1,
}


@dataclass(frozen=True)
class Flight:
    flight_date: date
    registration: str
    aircraft_type: str
    family: str | None
    total_min: int
    pic_min: int
    dual_min: int
    landings_day: int
    landings_night: int
    remarks: str
    row_number: int

    @property
    def total_landings(self) -> int:
        return self.landings_day + self.landings_night

    @property
    def lapl_credit_min(self) -> int:
        """EASA FCL.140.A(a)(1): PIC or dual/solo under instructor supervision."""
        split_total = self.pic_min + self.dual_min
        return split_total if split_total > 0 else self.total_min


@dataclass(frozen=True)
class PlannedFlight:
    flight_date: date
    family: str
    note: str
    row_number: int


# ---------------------------------------------------------------------------
# Calendar & rolling-window arithmetic
# ---------------------------------------------------------------------------

def add_months(d: date, months: int) -> date:
    """Add (or subtract) calendar months, clamping end-of-month and leap days."""
    total_months = (d.year * 12 + (d.month - 1)) + months
    year = total_months // 12
    month = (total_months % 12) + 1
    max_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, max_day))


def flight_expiry_date(flight_date: date, window: dict[str, Any]) -> date:
    """Return the last calendar date (inclusive) on which a flight counts.

    Supported window types:
      - {"type": "days", "days": 90}
      - {"type": "months", "months": 24}
      - {"type": "min_of", "months": 3, "days": 90}
    """
    wtype = window.get("type")
    if wtype == "days":
        return flight_date + timedelta(days=int(window["days"]))
    if wtype == "months":
        return add_months(flight_date, int(window["months"]))
    if wtype == "min_of":
        candidates: list[date] = []
        if "months" in window:
            candidates.append(add_months(flight_date, int(window["months"])))
        if "days" in window:
            candidates.append(flight_date + timedelta(days=int(window["days"])))
        if not candidates:
            raise ValueError("min_of window requires 'months' and/or 'days'")
        return min(candidates)
    raise ValueError(f"Unsupported window type: {wtype!r}")


def format_window_label(window: dict[str, Any]) -> str:
    wtype = window.get("type")
    if wtype == "days":
        return f"{int(window['days'])} days"
    if wtype == "months":
        return f"{int(window['months'])} months"
    if wtype == "min_of":
        parts = []
        if "months" in window:
            parts.append(f"{int(window['months'])} months")
        if "days" in window:
            parts.append(f"{int(window['days'])} days")
        return f"min({', '.join(parts)})"
    return str(window)


def format_minutes_hm(minutes: int) -> str:
    sign = "-" if minutes < 0 else ""
    total = abs(int(minutes))
    hours, mins = divmod(total, 60)
    return f"{sign}{hours}h{mins:02d}"


def minutes_to_hours(minutes: int) -> float:
    return round(minutes / 60.0, 2)


# ---------------------------------------------------------------------------
# Parsing helpers (read-only)
# ---------------------------------------------------------------------------

def load_config(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "YAML config requested, but PyYAML is not installed. "
                "Use JSON (zero dependencies) or install PyYAML."
            ) from exc
        data = yaml.safe_load(raw)
    else:
        data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Configuration root must be a JSON/YAML object.")
    return data


def detect_delimiter(sample_lines: str, configured: str = "auto") -> str:
    if configured and configured != "auto":
        return configured
    first_line = next((line for line in sample_lines.splitlines() if line.strip()), "")
    semicolons = first_line.count(";")
    commas = first_line.count(",")
    if semicolons > commas:
        return ";"
    return ","


def parse_date(raw: str, date_format: str = "auto") -> date:
    val = raw.strip()
    if not val:
        raise ValueError("Empty date")
    if date_format and date_format != "auto":
        return datetime.strptime(val, date_format).date()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(val, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date format: {val!r}")


def parse_duration_minutes(raw: str) -> int:
    val = raw.strip()
    if not val:
        return 0
    # HH:MM or H:MM (also handles HHhMM like 1h15)
    normalized = val.lower().replace("h", ":")
    if ":" in normalized:
        parts = normalized.split(":")
        if len(parts) not in (2, 3):
            raise ValueError(f"Invalid duration: {val!r}")
        hours = int(parts[0].strip() or "0")
        mins = int(parts[1].strip() or "0")
        if hours < 0 or mins < 0 or mins >= 60:
            raise ValueError(f"Invalid duration: {val!r}")
        return hours * 60 + mins
    # Decimal hours (supports comma decimal separator)
    hours_f = float(val.replace(",", "."))
    if hours_f < 0:
        raise ValueError(f"Negative duration: {val!r}")
    return int(round(hours_f * 60))


def parse_int(raw: str) -> int:
    val = raw.strip()
    if not val:
        return 0
    return int(float(val.replace(",", ".")))


def build_header_lookup(
    headers: list[str],
    custom_map: dict[str, str] | None,
) -> dict[str, str]:
    """Map canonical field names -> actual CSV header names."""
    norm_to_actual = {h.strip().lower(): h for h in headers if h is not None}
    resolved: dict[str, str] = {}
    custom = custom_map or {}

    for canonical, aliases in DEFAULT_COLUMN_MAP.items():
        # Explicit mapping takes precedence
        if canonical in custom and custom[canonical]:
            target = custom[canonical].strip().lower()
            if target in norm_to_actual:
                resolved[canonical] = norm_to_actual[target]
                continue
        # Otherwise check canonical name and built-in aliases
        for alias in aliases:
            if alias.lower() in norm_to_actual:
                resolved[canonical] = norm_to_actual[alias.lower()]
                break
    return resolved


def resolve_family(
    aircraft_type: str,
    registration: str,
    families_cfg: dict[str, Any],
) -> str | None:
    ac_norm = aircraft_type.strip().upper()
    reg_norm = registration.strip().upper()

    for fam_name, spec in families_cfg.items():
        if not isinstance(spec, dict):
            continue
        regs = [r.strip().upper() for r in spec.get("registrations", [])]
        if reg_norm and reg_norm in regs:
            return fam_name
        types = [t.strip().upper() for t in spec.get("types", [])]
        if ac_norm in types:
            return fam_name
        prefixes = [p.strip().upper() for p in spec.get("type_prefixes", [])]
        if any(ac_norm.startswith(p) for p in prefixes if p):
            return fam_name
    return None


def load_logbook(
    path: Path,
    config: dict[str, Any],
    as_of: date,
) -> tuple[list[Flight], list[str]]:
    logbook_cfg = config.get("logbook", {})
    families_cfg = config.get("aircraft_families", {})
    delimiter_cfg = str(logbook_cfg.get("delimiter", "auto"))
    date_fmt = str(logbook_cfg.get("date_format", "auto"))
    custom_map = logbook_cfg.get("column_map", {})

    text = path.read_text(encoding="utf-8-sig")
    delimiter = detect_delimiter(text, delimiter_cfg)

    flights: list[Flight] = []
    warnings: list[str] = []

    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    if not reader.fieldnames:
        return flights, ["Logbook CSV has no header row."]

    col_lookup = build_header_lookup(list(reader.fieldnames), custom_map)
    if "date" not in col_lookup:
        raise ValueError(
            "Logbook CSV is missing a recognizable 'date' column. "
            "Configure logbook.column_map.date in your config file."
        )

    def get_cell(row: dict[str, Any], field: str) -> str:
        header = col_lookup.get(field)
        if not header:
            return ""
        val = row.get(header)
        return str(val).strip() if val is not None else ""

    for idx, row in enumerate(reader, start=2):
        # Skip completely empty rows
        if not any((str(v).strip() for v in row.values() if v is not None)):
            continue
        raw_date = get_cell(row, "date")
        if not raw_date:
            warnings.append(f"Row {idx}: skipped because date is empty.")
            continue
        fdate = parse_date(raw_date, date_fmt)
        if fdate > as_of:
            warnings.append(
                f"Row {idx}: flight dated {fdate.isoformat()} is after reference date "
                f"{as_of.isoformat()} and was excluded from completed flights."
            )
            continue

        reg = get_cell(row, "registration")
        ac_type = get_cell(row, "aircraft_type")
        family = resolve_family(ac_type, reg, families_cfg)

        total_min = parse_duration_minutes(get_cell(row, "total_time"))
        pic_min = parse_duration_minutes(get_cell(row, "pic_time"))
        dual_min = parse_duration_minutes(get_cell(row, "dual_time"))
        if total_min == 0 and (pic_min > 0 or dual_min > 0):
            total_min = pic_min + dual_min

        ld_day = parse_int(get_cell(row, "landings_day"))
        ld_night = parse_int(get_cell(row, "landings_night"))
        remarks = get_cell(row, "remarks")

        flights.append(
            Flight(
                flight_date=fdate,
                registration=reg,
                aircraft_type=ac_type,
                family=family,
                total_min=total_min,
                pic_min=pic_min,
                dual_min=dual_min,
                landings_day=ld_day,
                landings_night=ld_night,
                remarks=remarks,
                row_number=idx,
            )
        )

    flights.sort(key=lambda f: (f.flight_date, f.row_number))
    return flights, warnings


def load_planned_flights(path: Path, date_format: str = "auto") -> list[PlannedFlight]:
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8-sig")
    delimiter = detect_delimiter(text, "auto")
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    if not reader.fieldnames:
        return []

    norm_headers = {h.strip().lower(): h for h in reader.fieldnames if h is not None}

    def pick(row: dict[str, Any], names: list[str]) -> str:
        for name in names:
            actual = norm_headers.get(name)
            if actual and row.get(actual) is not None:
                return str(row[actual]).strip()
        return ""

    planned: list[PlannedFlight] = []
    for idx, row in enumerate(reader, start=2):
        if not any((str(v).strip() for v in row.values() if v is not None)):
            continue
        raw_date = pick(row, ["date", "flight_date"])
        if not raw_date:
            continue
        fdate = parse_date(raw_date, date_format)
        family = pick(row, ["family", "aircraft_family", "aircraft_type", "type"])
        note = pick(row, ["note", "notes", "remarks", "description"])
        planned.append(
            PlannedFlight(
                flight_date=fdate,
                family=family,
                note=note,
                row_number=idx,
            )
        )

    planned.sort(key=lambda p: (p.flight_date, p.row_number))
    return planned


# ---------------------------------------------------------------------------
# Rolling-window rule evaluators
# ---------------------------------------------------------------------------

def evaluate_cumulative_metric(
    flights: list[Flight],
    as_of: date,
    window: dict[str, Any],
    threshold: int,
    metric_fn: Callable[[Flight], int],
) -> dict[str, Any]:
    """Evaluate a rolling-window cumulative requirement (integer units).

    Units are integer counts (landings) or integer minutes (flight time) to
    guarantee exact arithmetic without floating-point drift.
    """
    scored: list[tuple[Flight, date, int]] = []
    for f in flights:
        val = metric_fn(f)
        if val > 0:
            scored.append((f, flight_expiry_date(f.flight_date, window), val))

    active = [(f, exp, val) for (f, exp, val) in scored if as_of <= exp]
    current_total = sum(val for (_, _, val) in active)

    if current_total >= threshold:
        # Sort by expiry descending to find the pivot flight keeping total >= threshold
        active_desc = sorted(active, key=lambda item: (item[1], item[0].flight_date), reverse=True)
        running = 0
        valid_until = active_desc[0][1]
        for (_, exp, val) in active_desc:
            running += val
            valid_until = exp
            if running >= threshold:
                break

        # What drops out on valid_until + 1?
        after_expiry = [(f, exp, val) for (f, exp, val) in active_desc if exp > valid_until]
        remaining_after = sum(val for (_, _, val) in after_expiry)
        needed_to_extend = max(0, threshold - remaining_after)
        next_expiry = min((exp for (_, exp, _) in after_expiry), default=None)

        days_remaining = (valid_until - as_of).days
        return {
            "is_valid": True,
            "status": "valid",
            "current": current_total,
            "required": threshold,
            "deficit": 0,
            "valid_until": valid_until.isoformat(),
            "days_remaining": days_remaining,
            "needed_to_extend": needed_to_extend,
            "extends_to_if_met": next_expiry.isoformat() if next_expiry else None,
            "active_flights_count": len(active),
        }

    # Expired or never met: find the most recent past expiry date where total >= threshold
    past_expiries = sorted(
        {exp for (_, exp, _) in scored if exp < as_of},
        reverse=True,
    )
    last_valid: date | None = None
    for candidate_day in past_expiries:
        total_on_day = sum(
            val
            for (f, exp, val) in scored
            if f.flight_date <= candidate_day <= exp
        )
        if total_on_day >= threshold:
            last_valid = candidate_day
            break

    deficit = threshold - current_total
    return {
        "is_valid": False,
        "status": "expired" if last_valid is not None else "not_met",
        "current": current_total,
        "required": threshold,
        "deficit": deficit,
        "valid_until": last_valid.isoformat() if last_valid else None,
        "days_remaining": (last_valid - as_of).days if last_valid else None,
        "needed_to_extend": deficit,
        "extends_to_if_met": None,
        "active_flights_count": len(active),
    }


def evaluate_event_rule(
    flights: list[Flight],
    as_of: date,
    window: dict[str, Any],
    predicate: Callable[[Flight], bool],
) -> dict[str, Any]:
    """Evaluate a rule requiring at least one qualifying flight in the window."""
    qualifying = [
        (f, flight_expiry_date(f.flight_date, window))
        for f in flights
        if predicate(f)
    ]
    if not qualifying:
        return {
            "is_valid": False,
            "status": "not_met",
            "latest_flight_date": None,
            "valid_until": None,
            "days_remaining": None,
            "active_flights_count": 0,
        }

    qualifying.sort(key=lambda item: (item[1], item[0].flight_date), reverse=True)
    latest_flight, valid_until = qualifying[0]
    days_remaining = (valid_until - as_of).days
    is_valid = as_of <= valid_until
    return {
        "is_valid": is_valid,
        "status": "valid" if is_valid else "expired",
        "latest_flight_date": latest_flight.flight_date.isoformat(),
        "valid_until": valid_until.isoformat(),
        "days_remaining": days_remaining,
        "active_flights_count": sum(1 for (_, exp) in qualifying if as_of <= exp),
    }


def has_keyword(remarks: str, keywords: list[str]) -> bool:
    lower = remarks.lower()
    return any(kw.lower() in lower for kw in keywords if kw.strip())


# ---------------------------------------------------------------------------
# Domain rules: EASA + Club + Medical + Planned flights
# ---------------------------------------------------------------------------

def evaluate_easa_fcl_060_day(flights: list[Flight], as_of: date) -> dict[str, Any]:
    window = {"type": "days", "days": 90}
    res = evaluate_cumulative_metric(
        flights=flights,
        as_of=as_of,
        window=window,
        threshold=3,
        metric_fn=lambda f: f.total_landings,
    )
    if res["is_valid"]:
        n = res["needed_to_extend"]
        if res["extends_to_if_met"]:
            action = (
                f"Complete {n} landing(s) on or before {res['valid_until']} "
                f"to extend until {res['extends_to_if_met']}."
            )
        else:
            action = (
                f"Complete {n} landing(s) on or before {res['valid_until']} "
                "for a fresh 90-day window."
            )
    else:
        action = f"Complete {res['deficit']} landing(s) (without passengers) to regain FCL.060(b)(1) currency."

    return {
        "id": "easa_fcl_060_day",
        "category": "easa",
        "family": None,
        "ignored": False,
        "name": "EASA FCL.060(b)(1) Passenger Currency (Day)",
        "regulation": "Commission Regulation (EU) No 1178/2011, Annex I (Part-FCL), FCL.060(b)(1)",
        "window": format_window_label(window),
        "is_valid": res["is_valid"],
        "status": res["status"],
        "valid_until": res["valid_until"],
        "days_remaining": res["days_remaining"],
        "current": {"landings": res["current"]},
        "required": {"landings": res["required"]},
        "to_extend": action,
    }


def evaluate_easa_fcl_060_night(flights: list[Flight], as_of: date) -> dict[str, Any]:
    window = {"type": "days", "days": 90}
    res = evaluate_cumulative_metric(
        flights=flights,
        as_of=as_of,
        window=window,
        threshold=1,
        metric_fn=lambda f: f.landings_night,
    )
    if res["is_valid"]:
        action = (
            f"Complete 1 night landing on or before {res['valid_until']} "
            "to keep night passenger privileges."
        )
    else:
        action = "Complete 1 night take-off, approach and landing to carry passengers at night."

    return {
        "id": "easa_fcl_060_night",
        "category": "easa",
        "family": None,
        "ignored": False,
        "name": "EASA FCL.060(b)(2) Passenger Currency (Night)",
        "regulation": "Commission Regulation (EU) No 1178/2011, Annex I (Part-FCL), FCL.060(b)(2)",
        "window": format_window_label(window),
        "is_valid": res["is_valid"],
        "status": res["status"],
        "valid_until": res["valid_until"],
        "days_remaining": res["days_remaining"],
        "current": {"night_landings": res["current"]},
        "required": {"night_landings": res["required"]},
        "to_extend": action,
    }


def evaluate_easa_lapl_a(
    flights: list[Flight],
    as_of: date,
    config: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Evaluate EASA FCL.140.A LAPL(A) rolling 24-month recency."""
    window = {"type": "months", "months": 24}
    logbook_cfg = config.get("logbook", {})
    pc_keywords = logbook_cfg.get("proficiency_check_keywords", ["proficiency check", "lpc"])
    refresher_min_minutes = int(logbook_cfg.get("lapl_refresher_min_minutes", 60))

    hours_res = evaluate_cumulative_metric(
        flights=flights,
        as_of=as_of,
        window=window,
        threshold=12 * 60,  # 720 minutes
        metric_fn=lambda f: f.lapl_credit_min,
    )
    landings_res = evaluate_cumulative_metric(
        flights=flights,
        as_of=as_of,
        window=window,
        threshold=12,
        metric_fn=lambda f: f.total_landings,
    )
    refresher_res = evaluate_event_rule(
        flights=flights,
        as_of=as_of,
        window=window,
        predicate=lambda f: f.dual_min >= refresher_min_minutes,
    )
    pc_res = evaluate_event_rule(
        flights=flights,
        as_of=as_of,
        window=window,
        predicate=lambda f: has_keyword(f.remarks, pc_keywords),
    )

    exp_valid = hours_res["is_valid"] and landings_res["is_valid"] and refresher_res["is_valid"]
    pc_valid = pc_res["is_valid"]
    overall_valid = exp_valid or pc_valid

    # Determine valid_until for experience pathway
    exp_dates = [
        date.fromisoformat(r["valid_until"])
        for r in (hours_res, landings_res, refresher_res)
        if r["valid_until"] is not None
    ]
    exp_valid_until: date | None = None
    if exp_valid:
        exp_valid_until = min(
            date.fromisoformat(hours_res["valid_until"]),
            date.fromisoformat(landings_res["valid_until"]),
            date.fromisoformat(refresher_res["valid_until"]),
        )
    elif len(exp_dates) == 3:
        exp_valid_until = min(exp_dates)

    pc_valid_until = date.fromisoformat(pc_res["valid_until"]) if pc_res["valid_until"] else None

    if overall_valid:
        valid_candidates = [
            d for d, ok in ((exp_valid_until, exp_valid), (pc_valid_until, pc_valid))
            if ok and d is not None
        ]
        valid_until_date = max(valid_candidates)
        status = "valid"
    else:
        past_candidates = [d for d in (exp_valid_until, pc_valid_until) if d is not None]
        valid_until_date = max(past_candidates) if past_candidates else None
        status = "expired" if valid_until_date is not None else "not_met"

    days_remaining = (valid_until_date - as_of).days if valid_until_date else None

    # Build actionable extension guidance
    action_parts: list[str] = []
    if overall_valid:
        if pc_valid and (not exp_valid or (pc_valid_until and exp_valid_until and pc_valid_until > exp_valid_until)):
            action_parts.append(
                f"Currently valid via proficiency check until {valid_until_date.isoformat()}."
            )
        else:
            # Identify limiting sub-requirement(s)
            limiting_date = valid_until_date.isoformat() if valid_until_date else ""
            if hours_res["valid_until"] == limiting_date:
                action_parts.append(
                    f"Fly {format_minutes_hm(hours_res['needed_to_extend'])} (PIC/dual) on or before {limiting_date}"
                )
            if landings_res["valid_until"] == limiting_date:
                action_parts.append(
                    f"Log {landings_res['needed_to_extend']} landing(s) on or before {limiting_date}"
                )
            if refresher_res["valid_until"] == limiting_date:
                action_parts.append(
                    f"Complete a >= {format_minutes_hm(refresher_min_minutes)} instructor refresher flight on or before {limiting_date}"
                )
    else:
        if not hours_res["is_valid"]:
            action_parts.append(f"Need {format_minutes_hm(hours_res['deficit'])} more flight time (PIC/dual)")
        if not landings_res["is_valid"]:
            action_parts.append(f"Need {landings_res['deficit']} more landing(s)")
        if not refresher_res["is_valid"]:
            action_parts.append(
                f"Need a >= {format_minutes_hm(refresher_min_minutes)} refresher flight with an instructor"
            )
        action_parts.append("or pass a LAPL(A) proficiency check with an examiner (FCL.140.A(a)(2))")

    # Flights rolling out of the 24-month window in the next 3 months
    lookahead_end = add_months(as_of, 3)
    expiring_soon_flights: list[dict[str, Any]] = []
    for f in flights:
        exp = flight_expiry_date(f.flight_date, window)
        if as_of <= exp <= lookahead_end:
            expiring_soon_flights.append(
                {
                    "date": f.flight_date.isoformat(),
                    "rolls_off_on": exp.isoformat(),
                    "days_until_rolloff": (exp - as_of).days,
                    "registration": f.registration,
                    "aircraft_type": f.aircraft_type,
                    "hours": minutes_to_hours(f.lapl_credit_min),
                    "hours_hm": format_minutes_hm(f.lapl_credit_min),
                    "landings": f.total_landings,
                    "dual_hours": minutes_to_hours(f.dual_min),
                    "is_refresher_candidate": f.dual_min >= refresher_min_minutes,
                }
            )
    expiring_soon_flights.sort(key=lambda item: (item["rolls_off_on"], item["date"]))

    item = {
        "id": "easa_lapl_a",
        "category": "easa",
        "family": None,
        "ignored": False,
        "name": "EASA FCL.140.A LAPL(A) Recency",
        "regulation": "Commission Regulation (EU) No 1178/2011, Annex I (Part-FCL), FCL.140.A (as amended by (EU) 2019/1747 and (EU) 2024/2076)",
        "window": format_window_label(window),
        "is_valid": overall_valid,
        "status": status,
        "valid_until": valid_until_date.isoformat() if valid_until_date else None,
        "days_remaining": days_remaining,
        "current": {
            "hours": minutes_to_hours(hours_res["current"]),
            "hours_hm": format_minutes_hm(hours_res["current"]),
            "landings": landings_res["current"],
            "latest_refresher_date": refresher_res["latest_flight_date"],
            "latest_proficiency_check_date": pc_res["latest_flight_date"],
        },
        "required": {
            "hours": 12.0,
            "landings": 12,
            "refresher_flight_min_hours": minutes_to_hours(refresher_min_minutes),
        },
        "sub_checks": {
            "flight_time_12h": {
                "is_valid": hours_res["is_valid"],
                "current_hm": format_minutes_hm(hours_res["current"]),
                "valid_until": hours_res["valid_until"],
                "days_remaining": hours_res["days_remaining"],
                "needed_to_extend_hm": format_minutes_hm(hours_res["needed_to_extend"]),
            },
            "landings_12": {
                "is_valid": landings_res["is_valid"],
                "current": landings_res["current"],
                "valid_until": landings_res["valid_until"],
                "days_remaining": landings_res["days_remaining"],
                "needed_to_extend": landings_res["needed_to_extend"],
            },
            "refresher_1h_fi": {
                "is_valid": refresher_res["is_valid"],
                "latest_flight_date": refresher_res["latest_flight_date"],
                "valid_until": refresher_res["valid_until"],
                "days_remaining": refresher_res["days_remaining"],
            },
            "proficiency_check": {
                "is_valid": pc_res["is_valid"],
                "latest_flight_date": pc_res["latest_flight_date"],
                "valid_until": pc_res["valid_until"],
                "days_remaining": pc_res["days_remaining"],
            },
        },
        "to_extend": "; ".join(action_parts) + "." if action_parts else "",
    }
    return item, expiring_soon_flights


def evaluate_club_rules(
    flights: list[Flight],
    as_of: date,
    config: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate per-family club landing rules and club instructor check rules."""
    families_cfg = config.get("aircraft_families", {})
    club_cfg = config.get("club_rules", {})
    active_items: list[dict[str, Any]] = []
    ignored_items: list[dict[str, Any]] = []

    # 1. Per-family landings recency
    landings_rule = club_cfg.get("landings_recency")
    if landings_rule and landings_rule.get("enabled", True):
        default_min = int(landings_rule.get("min_landings", 3))
        default_window = landings_rule.get(
            "window", {"type": "min_of", "months": 3, "days": 90}
        )
        per_family_overrides = landings_rule.get("per_family", {})

        for fam_name, fam_spec in families_cfg.items():
            if not isinstance(fam_spec, dict):
                continue
            is_ignored = bool(fam_spec.get("ignored", False))
            fam_override = per_family_overrides.get(fam_name, {})
            min_landings = int(fam_override.get("min_landings", default_min))
            window = fam_override.get("window", default_window)

            fam_flights = [f for f in flights if f.family == fam_name]
            res = evaluate_cumulative_metric(
                flights=fam_flights,
                as_of=as_of,
                window=window,
                threshold=min_landings,
                metric_fn=lambda f: f.total_landings,
            )

            if res["is_valid"]:
                n = res["needed_to_extend"]
                if res["extends_to_if_met"]:
                    action = (
                        f"Complete {n} landing(s) on {fam_name} on or before {res['valid_until']} "
                        f"to extend until {res['extends_to_if_met']}."
                    )
                else:
                    action = (
                        f"Complete {n} landing(s) on {fam_name} on or before {res['valid_until']} "
                        f"for a fresh {format_window_label(window)} window."
                    )
            else:
                action = (
                    f"Complete {res['deficit']} landing(s) on {fam_name} "
                    "(with an instructor if required by club rules) to regain currency."
                )

            item = {
                "id": f"club_landings_{fam_name.lower()}",
                "category": "club",
                "family": fam_name,
                "ignored": is_ignored,
                "name": f"Club {fam_name} Recency",
                "window": format_window_label(window),
                "is_valid": res["is_valid"],
                "status": res["status"],
                "valid_until": res["valid_until"],
                "days_remaining": res["days_remaining"],
                "current": {"landings": res["current"]},
                "required": {"landings": res["required"]},
                "to_extend": action,
            }
            if is_ignored:
                ignored_items.append(item)
            else:
                active_items.append(item)

    # 2. Club instructor check
    fi_rule = club_cfg.get("instructor_check")
    if fi_rule and fi_rule.get("enabled", True):
        window = fi_rule.get("window", {"type": "months", "months": 12})
        min_dual = int(fi_rule.get("min_dual_minutes", 1))
        scope = str(fi_rule.get("scope", "global"))

        if scope == "per_family":
            for fam_name, fam_spec in families_cfg.items():
                if not isinstance(fam_spec, dict):
                    continue
                is_ignored = bool(fam_spec.get("ignored", False))
                fam_flights = [f for f in flights if f.family == fam_name]
                res = evaluate_event_rule(
                    flights=fam_flights,
                    as_of=as_of,
                    window=window,
                    predicate=lambda f, md=min_dual: f.dual_min >= md,
                )
                action = (
                    f"Schedule an instructor flight on {fam_name} on or before {res['valid_until']}."
                    if res["is_valid"]
                    else f"Complete an instructor flight on {fam_name} to restore club check currency."
                )
                item = {
                    "id": f"club_instructor_{fam_name.lower()}",
                    "category": "club",
                    "family": fam_name,
                    "ignored": is_ignored,
                    "name": f"Club Instructor Check ({fam_name})",
                    "window": format_window_label(window),
                    "is_valid": res["is_valid"],
                    "status": res["status"],
                    "valid_until": res["valid_until"],
                    "days_remaining": res["days_remaining"],
                    "current": {"latest_instructor_flight": res["latest_flight_date"]},
                    "required": {"min_dual_minutes": min_dual},
                    "to_extend": action,
                }
                if is_ignored:
                    ignored_items.append(item)
                else:
                    active_items.append(item)
        else:
            res = evaluate_event_rule(
                flights=flights,
                as_of=as_of,
                window=window,
                predicate=lambda f: f.dual_min >= min_dual,
            )
            action = (
                f"Schedule a club instructor flight on or before {res['valid_until']}."
                if res["is_valid"]
                else "Complete a club instructor flight to restore club check currency."
            )
            active_items.append(
                {
                    "id": "club_instructor_global",
                    "category": "club",
                    "family": None,
                    "ignored": False,
                    "name": "Club Instructor Flight",
                    "window": format_window_label(window),
                    "is_valid": res["is_valid"],
                    "status": res["status"],
                    "valid_until": res["valid_until"],
                    "days_remaining": res["days_remaining"],
                    "current": {"latest_instructor_flight": res["latest_flight_date"]},
                    "required": {"min_dual_minutes": min_dual},
                    "to_extend": action,
                }
            )

    return active_items, ignored_items


def evaluate_medical_date(as_of: date, medical_expiry_str: str | None) -> dict[str, Any] | None:
    if not medical_expiry_str:
        return None
    exp = parse_date(medical_expiry_str, "auto")
    days_remaining = (exp - as_of).days
    is_valid = as_of <= exp
    return {
        "id": "medical_certificate",
        "category": "administrative",
        "family": None,
        "ignored": False,
        "name": "Medical Certificate (Manual Expiry Date)",
        "window": "fixed date",
        "is_valid": is_valid,
        "status": "valid" if is_valid else "expired",
        "valid_until": exp.isoformat(),
        "days_remaining": days_remaining,
        "current": {"recorded_expiry": exp.isoformat()},
        "required": {"note": "Manual reminder only; no medical advice."},
        "to_extend": (
            f"Renew medical certificate on or before {exp.isoformat()}."
            if is_valid
            else f"Recorded medical certificate expiry ({exp.isoformat()}) has passed."
        ),
    }


def apply_planned_flights(
    items: list[dict[str, Any]],
    flights: list[Flight],
    planned: list[PlannedFlight],
    as_of: date,
    reminder_days: int = 1,
    warning_days: int = 21,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Attach covering planned flights to items in the alert window, detect eve reminders and unlogged flights."""
    upcoming_planned = [p for p in planned if p.flight_date >= as_of]
    past_planned = [p for p in planned if p.flight_date < as_of]

    # 1. Detect past planned flights not logged in the logbook
    unlogged: list[dict[str, Any]] = []
    for p in past_planned:
        matched = any(
            f.flight_date == p.flight_date
            and (
                not p.family
                or (f.family and f.family.lower() == p.family.lower())
                or f.aircraft_type.lower() == p.family.lower()
            )
            for f in flights
        )
        if not matched:
            unlogged.append(
                {
                    "date": p.flight_date.isoformat(),
                    "family": p.family or None,
                    "note": p.note,
                    "days_ago": (as_of - p.flight_date).days,
                }
            )

    # 2. Match upcoming planned flights against items within the warning window
    reminders_today: list[dict[str, Any]] = []
    reminded_keys: set[tuple[str, str]] = set()

    for item in items:
        item["covered_by_planned_flight"] = None
        if not item["is_valid"] or not item["valid_until"]:
            continue
        if item["category"] == "administrative":
            continue
        if item["days_remaining"] is None or item["days_remaining"] > warning_days:
            continue
        valid_until = date.fromisoformat(item["valid_until"])
        item_family = item.get("family")

        covering_candidates: list[PlannedFlight] = []
        for p in upcoming_planned:
            if not (as_of <= p.flight_date <= valid_until):
                continue
            if item_family:
                if p.family.lower() == item_family.lower():
                    covering_candidates.append(p)
            else:
                # Class-wide / global item: any upcoming flight covers landings/hours
                # (only skip if the item is specifically an instructor-only rule and note doesn't mention FI/instructor?
                # Keep it explicit: for instructor-only items, require FI/instructor/dual in note.)
                if "instructor" in item["id"]:
                    if has_keyword(p.note, ["instructor", "fi", "dual", "refresher", "check"]):
                        covering_candidates.append(p)
                elif item["id"] == "easa_fcl_060_night":
                    if has_keyword(p.note, ["night", "nuit"]):
                        covering_candidates.append(p)
                elif item["id"] == "easa_lapl_a":
                    refresher_sub = item.get("sub_checks", {}).get("refresher_1h_fi", {})
                    if refresher_sub.get("valid_until") == item["valid_until"]:
                        if has_keyword(p.note, ["instructor", "fi", "dual", "refresher", "check"]):
                            covering_candidates.append(p)
                    else:
                        covering_candidates.append(p)
                else:
                    covering_candidates.append(p)

        if covering_candidates:
            chosen = covering_candidates[0]  # earliest covering flight
            days_until = (chosen.flight_date - as_of).days
            item["covered_by_planned_flight"] = {
                "date": chosen.flight_date.isoformat(),
                "family": chosen.family or None,
                "note": chosen.note,
                "days_until_flight": days_until,
            }
            if days_until == reminder_days:
                key = (chosen.flight_date.isoformat(), chosen.family)
                if key not in reminded_keys:
                    reminded_keys.add(key)
                    reminders_today.append(
                        {
                            "date": chosen.flight_date.isoformat(),
                            "family": chosen.family or None,
                            "note": chosen.note,
                            "days_until_flight": days_until,
                            "covers_items": [item["name"]],
                        }
                    )
                else:
                    for rem in reminders_today:
                        if (rem["date"], rem["family"] or "") == key:
                            rem["covers_items"].append(item["name"])

    upcoming_serialized = [
        {
            "date": p.flight_date.isoformat(),
            "family": p.family or None,
            "note": p.note,
            "days_until_flight": (p.flight_date - as_of).days,
        }
        for p in upcoming_planned
    ]
    return reminders_today, unlogged, upcoming_serialized


# ---------------------------------------------------------------------------
# Notification cadence decision
# ---------------------------------------------------------------------------

def decide_notification(
    as_of: date,
    items: list[dict[str, Any]],
    planned_reminders: list[dict[str, Any]],
    unlogged_planned: list[dict[str, Any]],
    cadence_cfg: dict[str, Any],
) -> tuple[bool, list[str]]:
    cfg = {**DEFAULT_CADENCE, **(cadence_cfg or {})}
    weekday = as_of.weekday()  # 0=Mon .. 6=Sun
    weekly_days = set(int(d) for d in cfg["weekly_weekdays"])
    warning_days_of_week = set(int(d) for d in cfg["warning_weekdays"])
    expired_days_of_week = set(int(d) for d in cfg["expired_weekdays"])
    warning_threshold = int(cfg["warning_days"])
    critical_threshold = int(cfg["critical_days"])

    reasons: list[str] = []

    if weekday in weekly_days:
        reasons.append("weekly_summary_day")

    if planned_reminders:
        reasons.append("planned_flight_reminder_eve")

    if unlogged_planned:
        reasons.append("unlogged_planned_flight")

    for item in items:
        if item.get("ignored"):
            continue
        is_valid = item["is_valid"]
        days_rem = item["days_remaining"]
        covered = item.get("covered_by_planned_flight") is not None

        if not is_valid:
            if weekday in expired_days_of_week and "expired_currency" not in reasons:
                reasons.append("expired_currency")
            continue

        if days_rem is None or covered:
            continue

        if days_rem <= critical_threshold:
            if "critical_expiry_within_7d" not in reasons:
                reasons.append("critical_expiry_within_7d")
        elif days_rem <= warning_threshold:
            if weekday in warning_days_of_week and "upcoming_expiry_within_21d" not in reasons:
                reasons.append("upcoming_expiry_within_21d")

    return (len(reasons) > 0), reasons


def item_sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
    """Sort most urgent items first: expired -> soonest valid_until -> never met."""
    if not item["is_valid"]:
        days = item["days_remaining"]
        return (0, days if days is not None else -999999, item["name"])
    days = item["days_remaining"]
    return (1, days if days is not None else 999999, item["name"])


# ---------------------------------------------------------------------------
# Main orchestration
# ---------------------------------------------------------------------------

def evaluate_currency(
    logbook_path: Path,
    config: dict[str, Any],
    as_of: date,
    planned_path: Path | None = None,
    force_notify: bool = False,
) -> dict[str, Any]:
    flights, warnings = load_logbook(logbook_path, config, as_of)

    pilot_cfg = config.get("pilot", {})
    logbook_cfg = config.get("logbook", {})
    cadence_cfg = config.get("cadence", {})

    items: list[dict[str, Any]] = []
    upcoming_expiring_24m: list[dict[str, Any]] = []

    # 1. EASA FCL.060(b)(1) Day passenger currency
    if pilot_cfg.get("track_fcl_060", True):
        items.append(evaluate_easa_fcl_060_day(flights, as_of))

    # 2. Optional EASA FCL.060(b)(2) Night passenger currency
    if pilot_cfg.get("night_rating", False) and not pilot_cfg.get("ir_valid", False):
        items.append(evaluate_easa_fcl_060_night(flights, as_of))

    # 3. EASA FCL.140.A LAPL(A) recency
    if str(pilot_cfg.get("licence_type", "LAPL(A)")).upper() == "LAPL(A)":
        lapl_item, upcoming_expiring_24m = evaluate_easa_lapl_a(flights, as_of, config)
        items.append(lapl_item)

    # 4. Club rules (active vs ignored families)
    club_active, club_ignored = evaluate_club_rules(flights, as_of, config)
    items.extend(club_active)

    # 5. Optional manual medical expiry date
    med_item = evaluate_medical_date(as_of, pilot_cfg.get("medical_expiry"))
    if med_item:
        items.append(med_item)

    # 6. Planned flights
    planned: list[PlannedFlight] = []
    if planned_path is not None:
        planned = load_planned_flights(planned_path, str(logbook_cfg.get("date_format", "auto")))

    reminder_days = int(cadence_cfg.get("planned_flight_reminder_days", DEFAULT_CADENCE["planned_flight_reminder_days"]))
    warning_days = int(cadence_cfg.get("warning_days", DEFAULT_CADENCE["warning_days"]))
    planned_reminders, unlogged_planned, upcoming_planned = apply_planned_flights(
        items=items,
        flights=flights,
        planned=planned,
        as_of=as_of,
        reminder_days=reminder_days,
        warning_days=warning_days,
    )

    items.sort(key=item_sort_key)
    club_ignored.sort(key=item_sort_key)

    scheduled_notify, reasons = decide_notification(
        as_of=as_of,
        items=items,
        planned_reminders=planned_reminders,
        unlogged_planned=unlogged_planned,
        cadence_cfg=cadence_cfg,
    )
    should_notify = True if force_notify else scheduled_notify
    if force_notify and "forced_on_demand" not in reasons:
        reasons = ["forced_on_demand", *reasons]

    all_comfortable = (
        all(item["is_valid"] and (item["days_remaining"] is None or item["days_remaining"] > 21) for item in items)
        and not unlogged_planned
        and not planned_reminders
    )

    return {
        "as_of": as_of.isoformat(),
        "weekday": as_of.strftime("%A"),
        "should_notify": should_notify,
        "scheduled_should_notify": scheduled_notify,
        "notification_reasons": reasons if reasons else ["quiet_day"],
        "all_comfortable": all_comfortable,
        "flights_read": len(flights),
        "latest_logged_flight": flights[-1].flight_date.isoformat() if flights else None,
        "items": items,
        "ignored_families": club_ignored,
        "upcoming_expiring_flights_24m": upcoming_expiring_24m,
        "planned_flight_reminders": planned_reminders,
        "unlogged_planned_flights": unlogged_planned,
        "upcoming_planned_flights": upcoming_planned,
        "warnings": warnings,
        "disclaimer": DISCLAIMER,
    }


def resolve_input_path(cli_value: str | None, cfg_value: str | None, config_dir: Path) -> Path | None:
    if cli_value:
        return Path(cli_value)
    if cfg_value:
        p = Path(cfg_value)
        return p if p.is_absolute() else (config_dir / p)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check EASA and flying-club pilot currency from a read-only CSV logbook."
    )
    parser.add_argument("--config", required=True, help="Path to club_config.json (or YAML).")
    parser.add_argument("--logbook", help="Path to CSV logbook (overrides config logbook.path).")
    parser.add_argument("--planned", help="Optional path to planned_flights.csv.")
    parser.add_argument(
        "--date",
        dest="as_of",
        help="Reference date in YYYY-MM-DD format (defaults to today).",
    )
    parser.add_argument(
        "--force-notify",
        action="store_true",
        help="Force should_notify=true for interactive on-demand checks.",
    )
    parser.add_argument(
        "--cron",
        action="store_true",
        help="Scheduled automation mode: print only NO_REPLY when should_notify is false (zero logbook data sent to the LLM on quiet days).",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Output compact single-line JSON instead of indented JSON.",
    )
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    config = load_config(config_path)

    logbook_path = resolve_input_path(
        args.logbook,
        config.get("logbook", {}).get("path"),
        config_path.parent,
    )
    if logbook_path is None:
        parser.error("Provide --logbook or set logbook.path in the config file.")

    planned_path = resolve_input_path(
        args.planned,
        config.get("planned_flights", {}).get("path"),
        config_path.parent,
    )

    as_of = parse_date(args.as_of, "%Y-%m-%d") if args.as_of else date.today()
    report = evaluate_currency(
        logbook_path=logbook_path,
        config=config,
        as_of=as_of,
        planned_path=planned_path,
        force_notify=args.force_notify,
    )

    if args.cron and not report["should_notify"]:
        print("NO_REPLY")
        return 0

    if args.compact:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
