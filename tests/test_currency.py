"""Unit tests for the deterministic pilot-currency engine.

Covers:
  - Rolling day & calendar-month windows (inclusive upper bound)
  - Month-end clamping (31 -> 30 / 28 / 29) and leap-year transitions
  - "Whichever is shorter" (min(3 months, 90 days)) in short vs long quarters
  - EASA FCL.060(b)(1) day and FCL.060(b)(2) night passenger currency
  - EASA FCL.140.A LAPL(A) 24-month recency (12h, 12 landings, 1h FI refresher,
    proficiency check alternative, and 3-month roll-off lookahead)
  - Club per-family rules, ignored families, and instructor checks
  - Planned flights (covering expiry, eve reminder, past unlogged flight alert)
  - Notification cadence across every day of the week (quiet days -> NO_REPLY)
  - Custom CSV column mapping, semicolon delimiters, French dates, HH:MM & decimal durations
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_currency as cc  # noqa: E402


def write_text(directory: Path, name: str, content: str) -> Path:
    path = directory / name
    path.write_text(content.lstrip("\n"), encoding="utf-8")
    return path


def base_config() -> dict:
    return {
        "pilot": {
            "licence_type": "LAPL(A)",
            "track_fcl_060": True,
            "night_rating": False,
            "ir_valid": False,
        },
        "logbook": {
            "delimiter": "auto",
            "date_format": "auto",
            "lapl_refresher_min_minutes": 60,
            "proficiency_check_keywords": ["proficiency check", "lpc"],
        },
        "aircraft_families": {
            "C152": {"types": ["C152"], "ignored": False},
            "PA28": {"types": ["PA28", "PA28-161"], "ignored": False},
            "DR400": {"types": ["DR400"], "ignored": True},
        },
        "club_rules": {
            "landings_recency": {
                "enabled": True,
                "min_landings": 3,
                "window": {"type": "min_of", "months": 3, "days": 90},
            },
            "instructor_check": {
                "enabled": True,
                "scope": "global",
                "min_dual_minutes": 1,
                "window": {"type": "months", "months": 12},
            },
        },
        "cadence": {
            "weekly_weekdays": [0],
            "warning_weekdays": [0, 3],
            "expired_weekdays": [0, 3],
            "warning_days": 21,
            "critical_days": 7,
            "planned_flight_reminder_days": 1,
        },
    }


def get_item(report: dict, item_id: str) -> dict:
    for item in report["items"]:
        if item["id"] == item_id:
            return item
    raise AssertionError(f"Item {item_id!r} not found in report items")


class TestCalendarAndWindowArithmetic(unittest.TestCase):
    def test_month_end_clamping(self) -> None:
        # 31 Jan -> 28 Feb (non-leap) and 29 Feb (leap)
        self.assertEqual(cc.add_months(date(2025, 1, 31), 1), date(2025, 2, 28))
        self.assertEqual(cc.add_months(date(2024, 1, 31), 1), date(2024, 2, 29))
        # 31 Aug + 3 months -> 30 Nov (31 -> 30)
        self.assertEqual(cc.add_months(date(2025, 8, 31), 3), date(2025, 11, 30))
        # 31 Mar + 1 month -> 30 Apr
        self.assertEqual(cc.add_months(date(2026, 3, 31), 1), date(2026, 4, 30))

    def test_leap_year_24_month_window(self) -> None:
        # Flight on leap day 2024-02-29 counts until 2026-02-28 inclusive
        window_24m = {"type": "months", "months": 24}
        self.assertEqual(cc.flight_expiry_date(date(2024, 2, 29), window_24m), date(2026, 2, 28))
        # Flight on 2024-02-28 counts until 2026-02-28 inclusive
        self.assertEqual(cc.flight_expiry_date(date(2024, 2, 28), window_24m), date(2026, 2, 28))
        # Flight on 2022-02-28 + 24 months in leap year -> 2024-02-28
        self.assertEqual(cc.flight_expiry_date(date(2022, 2, 28), window_24m), date(2024, 2, 28))

    def test_min_of_3_months_or_90_days(self) -> None:
        w = {"type": "min_of", "months": 3, "days": 90}
        # Jan 31 + 3 months = Apr 30 (89 days in non-leap 2026) < May 1 (90 days) -> 3 months wins!
        self.assertEqual(cc.flight_expiry_date(date(2026, 1, 31), w), date(2026, 4, 30))
        # May 1 + 3 months = Aug 1 (92 days) > Jul 30 (90 days) -> 90 days wins!
        self.assertEqual(cc.flight_expiry_date(date(2026, 5, 1), w), date(2026, 7, 30))
        # Sep 23 + 3 months = Dec 23 (91 days) > Dec 22 (90 days) -> 90 days wins!
        self.assertEqual(cc.flight_expiry_date(date(2026, 9, 23), w), date(2026, 12, 22))
        # Leap year: Jan 31 2024 + 3 months = Apr 30 (90 days) == 90 days
        self.assertEqual(cc.flight_expiry_date(date(2024, 1, 31), w), date(2024, 4, 30))

    def test_duration_parsing(self) -> None:
        self.assertEqual(cc.parse_duration_minutes("1:15"), 75)
        self.assertEqual(cc.parse_duration_minutes("0:45"), 45)
        self.assertEqual(cc.parse_duration_minutes("1h30"), 90)
        self.assertEqual(cc.parse_duration_minutes("1.25"), 75)
        self.assertEqual(cc.parse_duration_minutes("1,5"), 90)
        self.assertEqual(cc.parse_duration_minutes(""), 0)


class TestCurrencyRules(unittest.TestCase):
    def test_inclusive_boundary_and_pivot_flight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            lb = write_text(
                tmp_dir,
                "logbook.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2026-09-20,F-ABCD,C152,1:00,1:00,0:00,1,0,
                2026-10-15,F-ABCD,C152,1:00,1:00,0:00,2,0,
                """,
            )
            cfg = base_config()

            # 2026-09-20 + 90 days = 2026-12-19 (inclusive!)
            r_last_day = cc.evaluate_currency(lb, cfg, date(2026, 12, 19))
            fcl060 = get_item(r_last_day, "easa_fcl_060_day")
            self.assertTrue(fcl060["is_valid"])
            self.assertEqual(fcl060["valid_until"], "2026-12-19")
            self.assertEqual(fcl060["days_remaining"], 0)
            self.assertEqual(fcl060["current"]["landings"], 3)

            # Next day (2026-12-20): expired!
            r_next_day = cc.evaluate_currency(lb, cfg, date(2026, 12, 20))
            fcl060_exp = get_item(r_next_day, "easa_fcl_060_day")
            self.assertFalse(fcl060_exp["is_valid"])
            self.assertEqual(fcl060_exp["status"], "expired")
            self.assertEqual(fcl060_exp["valid_until"], "2026-12-19")
            self.assertEqual(fcl060_exp["days_remaining"], -1)
            self.assertEqual(fcl060_exp["current"]["landings"], 2)

    def test_night_passenger_currency_fcl_060_b2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            lb = write_text(
                tmp_dir,
                "logbook.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2026-10-01,F-ABCD,C152,1:00,1:00,0:00,2,1,Night circuit
                """,
            )
            cfg = base_config()
            cfg["pilot"]["night_rating"] = True
            cfg["pilot"]["ir_valid"] = False

            report = cc.evaluate_currency(lb, cfg, date(2026, 12, 17))
            night = get_item(report, "easa_fcl_060_night")
            self.assertTrue(night["is_valid"])
            self.assertEqual(night["valid_until"], "2026-12-30")
            self.assertEqual(night["days_remaining"], 13)

            # With valid IR, FCL.060(b)(2) night landing check is waived
            cfg["pilot"]["ir_valid"] = True
            report_ir = cc.evaluate_currency(lb, cfg, date(2026, 12, 17))
            self.assertFalse(any(i["id"] == "easa_fcl_060_night" for i in report_ir["items"]))

    def test_lapl_a_requirements_rolloff_and_proficiency_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            lb = write_text(
                tmp_dir,
                "logbook.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2025-01-20,F-ABCD,C152,4:00,4:00,0:00,4,0,Long nav
                2025-06-15,F-ABCD,C152,4:00,4:00,0:00,4,0,Summer nav
                2026-03-10,F-ABCD,C152,3:00,3:00,0:00,3,0,Spring nav
                2026-05-01,F-ABCD,C152,1:00,0:00,1:00,1,0,Refresher with FI
                """,
            )
            cfg = base_config()
            # Total = 12h00, 12 landings, 1h00 dual -> valid until 2027-01-20 (earliest pivot)
            r = cc.evaluate_currency(lb, cfg, date(2026, 12, 17))
            lapl = get_item(r, "easa_lapl_a")
            self.assertTrue(lapl["is_valid"])
            self.assertEqual(lapl["valid_until"], "2027-01-20")
            self.assertEqual(lapl["current"]["hours"], 12.0)
            self.assertEqual(lapl["current"]["landings"], 12)
            # Flight from 2025-01-20 rolls off within next 3 months
            self.assertEqual(len(r["upcoming_expiring_flights_24m"]), 1)
            self.assertEqual(r["upcoming_expiring_flights_24m"][0]["rolls_off_on"], "2027-01-20")

            # Now test proficiency check alternative FCL.140.A(a)(2) with < 12h
            lb_pc = write_text(
                tmp_dir,
                "logbook_pc.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2026-06-01,F-ABCD,C152,1:10,0:00,1:10,3,0,LAPL proficiency check with FE
                """,
            )
            r_pc = cc.evaluate_currency(lb_pc, cfg, date(2026, 12, 17))
            lapl_pc = get_item(r_pc, "easa_lapl_a")
            self.assertTrue(lapl_pc["is_valid"])
            self.assertEqual(lapl_pc["valid_until"], "2028-06-01")

    def test_ignored_family_never_triggers_alert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # C152 & PA28 are both very comfortable; DR400 (ignored) is expired
            lb = write_text(
                tmp_dir,
                "logbook.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2025-01-10,F-IJKL,DR400,1:00,1:00,0:00,3,0,Old DR400
                2026-11-20,F-ABCD,C152,6:00,6:00,0:00,6,0,
                2026-11-25,F-EFGH,PA28,5:00,5:00,0:00,6,0,
                2026-12-01,F-ABCD,C152,1:30,0:00,1:30,3,0,Refresher
                """,
            )
            cfg = base_config()
            # Thursday 2026-12-17: expired active items would fire on Thu, ignored must NOT
            r = cc.evaluate_currency(lb, cfg, date(2026, 12, 17))
            self.assertFalse(r["should_notify"])
            self.assertEqual(r["notification_reasons"], ["quiet_day"])
            self.assertEqual(len(r["ignored_families"]), 1)
            self.assertEqual(r["ignored_families"][0]["family"], "DR400")
            self.assertFalse(r["ignored_families"][0]["is_valid"])

    def test_planned_flight_suppresses_early_alert_and_reminds_eve_and_unlogged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # PA28 expires on 2026-12-22 (5 days from Dec 17)
            lb = write_text(
                tmp_dir,
                "logbook.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2026-09-23,F-EFGH,PA28,1:00,1:00,0:00,1,0,
                2026-10-25,F-EFGH,PA28,1:00,1:00,0:00,2,0,
                2026-11-20,F-ABCD,C152,9:00,9:00,0:00,9,0,
                2026-12-01,F-ABCD,C152,1:30,0:00,1:30,3,0,Refresher
                """,
            )
            planned = write_text(
                tmp_dir,
                "planned_flights.csv",
                """
                date,family,note
                2026-12-20,PA28,Club pattern flight
                """,
            )
            cfg = base_config()

            # Friday 2026-12-18 (PA28 is 4 days away -> normally critical daily alert,
            # but covered by Dec 20 planned flight -> silent!)
            r_fri = cc.evaluate_currency(lb, cfg, date(2026, 12, 18), planned_path=planned)
            self.assertFalse(r_fri["should_notify"])
            pa28 = get_item(r_fri, "club_landings_pa28")
            self.assertIsNotNone(pa28["covered_by_planned_flight"])
            self.assertEqual(pa28["covered_by_planned_flight"]["date"], "2026-12-20")

            # Saturday 2026-12-19 (eve of Dec 20 flight -> reminds!)
            r_sat = cc.evaluate_currency(lb, cfg, date(2026, 12, 19), planned_path=planned)
            self.assertTrue(r_sat["should_notify"])
            self.assertIn("planned_flight_reminder_eve", r_sat["notification_reasons"])
            self.assertEqual(len(r_sat["planned_flight_reminders"]), 1)

            # Tuesday 2026-12-22 (Dec 20 flight still not logged -> asks "did you log it?")
            r_tue = cc.evaluate_currency(lb, cfg, date(2026, 12, 22), planned_path=planned)
            self.assertTrue(r_tue["should_notify"])
            self.assertIn("unlogged_planned_flight", r_tue["notification_reasons"])
            self.assertEqual(len(r_tue["unlogged_planned_flights"]), 1)
            self.assertEqual(r_tue["unlogged_planned_flights"][0]["date"], "2026-12-20")

    def test_cadence_by_weekday(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # Scenario 1: All comfortable (> 21 days)
            lb_ok = write_text(
                tmp_dir,
                "ok.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2026-11-20,F-ABCD,C152,6:00,6:00,0:00,6,0,
                2026-11-25,F-EFGH,PA28,5:00,5:00,0:00,6,0,
                2026-12-01,F-ABCD,C152,1:30,0:00,1:30,3,0,Refresher
                """,
            )
            cfg = base_config()
            # Mon Dec 14 -> notify; Tue Dec 15..Sun Dec 20 -> quiet
            for day_offset, expected in [
                (0, True),   # Mon Dec 14
                (1, False),  # Tue
                (2, False),  # Wed
                (3, False),  # Thu
                (4, False),  # Fri
                (5, False),  # Sat
                (6, False),  # Sun
            ]:
                d = date(2026, 12, 14 + day_offset)
                r = cc.evaluate_currency(lb_ok, cfg, d)
                self.assertEqual(r["should_notify"], expected, f"Failed for {d} ({d.strftime('%A')})")

            # Scenario 2: One club family at ~14 days (between 8 and 21) -> Mon & Thu only
            lb_warn = write_text(
                tmp_dir,
                "warn.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2026-10-02,F-ABCD,C152,6:00,6:00,0:00,3,0,
                2026-11-25,F-EFGH,PA28,5:00,5:00,0:00,6,0,
                2026-12-01,F-EFGH,PA28,1:30,0:00,1:30,3,0,Refresher
                """,
            )
            # C152 expires 2026-12-31 (17 days on Mon Dec 14, 14 days on Thu Dec 17, 11 days on Sun Dec 20)
            for day_offset, expected in [
                (0, True),   # Mon
                (1, False),  # Tue
                (2, False),  # Wed
                (3, True),   # Thu
                (4, False),  # Fri
                (5, False),  # Sat
                (6, False),  # Sun
            ]:
                d = date(2026, 12, 14 + day_offset)
                r = cc.evaluate_currency(lb_warn, cfg, d)
                self.assertEqual(r["should_notify"], expected, f"Warn cadence failed on {d}")

            # Scenario 3: Critical <= 7 days (uncovered) -> EVERY day
            # On Fri Dec 25, C152 expires Dec 31 (6 days left) -> notify even on Fri & Sat!
            self.assertTrue(cc.evaluate_currency(lb_warn, cfg, date(2026, 12, 25))["should_notify"])
            self.assertTrue(cc.evaluate_currency(lb_warn, cfg, date(2026, 12, 26))["should_notify"])

            # Scenario 4: Expired -> Mon & Thu only (not Tue/Wed/Fri)
            # On Tue Jan 5 2027, C152 expired Dec 31 -> quiet on Tue, notify on Thu Jan 7
            self.assertFalse(cc.evaluate_currency(lb_warn, cfg, date(2027, 1, 5))["should_notify"])
            self.assertTrue(cc.evaluate_currency(lb_warn, cfg, date(2027, 1, 7))["should_notify"])

    def test_custom_column_map_semicolon_french_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            lb = write_text(
                tmp_dir,
                "carnet_fr.csv",
                """
                Date Vol;Immat;Modele;Temps;PIC;DC;Att Jour;Att Nuit;Notes
                15/11/2026;F-ABCD;C152;1,25;1,25;0;3;0;Tours de piste
                """,
            )
            cfg = base_config()
            cfg["logbook"]["column_map"] = {
                "date": "Date Vol",
                "registration": "Immat",
                "aircraft_type": "Modele",
                "total_time": "Temps",
                "pic_time": "PIC",
                "dual_time": "DC",
                "landings_day": "Att Jour",
                "landings_night": "Att Nuit",
                "remarks": "Notes",
            }
            r = cc.evaluate_currency(lb, cfg, date(2026, 12, 17))
            self.assertEqual(r["flights_read"], 1)
            c152 = get_item(r, "club_landings_c152")
            self.assertTrue(c152["is_valid"])
            self.assertEqual(c152["current"]["landings"], 3)
            self.assertEqual(c152["valid_until"], "2027-02-13")

    def test_examples_demo_dataset_end_to_end(self) -> None:
        cfg = cc.load_config(ROOT / "examples" / "club_config.json")
        lb = ROOT / "examples" / "logbook.csv"
        planned = ROOT / "examples" / "planned_flights.csv"

        # Thursday 2026-12-17: notifies (C152 at 14d on Thu), PA28 at 5d covered by Dec 20, DR400 ignored
        r17 = cc.evaluate_currency(lb, cfg, date(2026, 12, 17), planned_path=planned)
        self.assertTrue(r17["should_notify"])
        pa28 = get_item(r17, "club_landings_pa28")
        self.assertEqual(pa28["days_remaining"], 5)
        self.assertIsNotNone(pa28["covered_by_planned_flight"])
        self.assertEqual(r17["ignored_families"][0]["family"], "DR400")
        # FCL.060 (37d) & LAPL (271d) are outside warning window -> not flagged as covered
        self.assertIsNone(get_item(r17, "easa_fcl_060_day")["covered_by_planned_flight"])
        self.assertIsNone(get_item(r17, "easa_lapl_a")["covered_by_planned_flight"])

        # Friday 2026-12-18: quiet day -> NO_REPLY!
        r18 = cc.evaluate_currency(lb, cfg, date(2026, 12, 18), planned_path=planned)
        self.assertFalse(r18["should_notify"])

        # Saturday 2026-12-19: eve of Dec 20 PA28 flight -> reminds!
        r19 = cc.evaluate_currency(lb, cfg, date(2026, 12, 19), planned_path=planned)
        self.assertTrue(r19["should_notify"])
        self.assertIn("planned_flight_reminder_eve", r19["notification_reasons"])
        self.assertEqual(r19["planned_flight_reminders"][0]["covers_items"], ["Club PA28 Recency"])

    def test_future_flights_excluded_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            lb = write_text(
                tmp_dir,
                "future.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2026-11-15,F-ABCD,C152,1:00,1:00,0:00,3,0,Completed
                2026-12-25,F-ABCD,C152,1:00,1:00,0:00,3,0,Future entry
                """,
            )
            r = cc.evaluate_currency(lb, base_config(), date(2026, 12, 17))
            self.assertEqual(r["flights_read"], 1)
            self.assertEqual(len(r["warnings"]), 1)
            self.assertIn("2026-12-25", r["warnings"][0])

    def test_lapl_expired_when_only_refresher_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            lb = write_text(
                tmp_dir,
                "no_refresher.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2026-06-01,F-ABCD,C152,7:00,7:00,0:00,7,0,Solo
                2026-09-01,F-ABCD,C152,6:00,6:00,0:00,6,0,Solo
                2026-10-01,F-ABCD,C152,0:45,0:00,0:45,2,0,Short dual (< 1h)
                """,
            )
            r = cc.evaluate_currency(lb, base_config(), date(2026, 12, 17))
            lapl = get_item(r, "easa_lapl_a")
            self.assertFalse(lapl["is_valid"])
            self.assertTrue(lapl["sub_checks"]["flight_time_12h"]["is_valid"])
            self.assertTrue(lapl["sub_checks"]["landings_12"]["is_valid"])
            self.assertFalse(lapl["sub_checks"]["refresher_1h_fi"]["is_valid"])
            self.assertIn("refresher flight", lapl["to_extend"].lower())

    def test_club_instructor_per_family_and_medical_expiry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            lb = write_text(
                tmp_dir,
                "per_fam.csv",
                """
                date,registration,aircraft_type,total_time,pic_time,dual_time,landings_day,landings_night,remarks
                2026-10-01,F-ABCD,C152,1:00,0:00,1:00,3,0,C152 FI check
                2026-11-01,F-EFGH,PA28,1:00,1:00,0:00,3,0,PA28 solo
                """,
            )
            cfg = base_config()
            cfg["club_rules"]["instructor_check"]["scope"] = "per_family"
            cfg["pilot"]["medical_expiry"] = "2026-12-22"  # 5 days from Dec 17

            r = cc.evaluate_currency(lb, cfg, date(2026, 12, 17))
            self.assertTrue(get_item(r, "club_instructor_c152")["is_valid"])
            self.assertFalse(get_item(r, "club_instructor_pa28")["is_valid"])
            med = get_item(r, "medical_certificate")
            self.assertTrue(med["is_valid"])
            self.assertEqual(med["days_remaining"], 5)
            # Friday Dec 18: medical is 4 days away -> daily critical alert!
            r_fri = cc.evaluate_currency(lb, cfg, date(2026, 12, 18))
            self.assertTrue(r_fri["should_notify"])
            self.assertIn("critical_expiry_within_7d", r_fri["notification_reasons"])

    def test_force_notify_and_logbook_untouched(self) -> None:
        lb = ROOT / "examples" / "logbook.csv"
        before_bytes = lb.read_bytes()
        cfg = cc.load_config(ROOT / "examples" / "club_config.json")
        planned = ROOT / "examples" / "planned_flights.csv"

        r = cc.evaluate_currency(lb, cfg, date(2026, 12, 18), planned_path=planned, force_notify=True)
        self.assertTrue(r["should_notify"])
        self.assertFalse(r["scheduled_should_notify"])
        self.assertIn("forced_on_demand", r["notification_reasons"])
        self.assertEqual(lb.read_bytes(), before_bytes)

    def test_cli_cron_mode_outputs_only_no_reply_on_quiet_day(self) -> None:
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cc.main([
                "--config",
                str(ROOT / "examples" / "club_config.json"),
                "--date",
                "2026-12-18",
                "--cron",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "NO_REPLY")


if __name__ == "__main__":
    unittest.main()
