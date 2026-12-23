import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from unittest.mock import patch
import journal_app as app
import trade_journal as journal
import journal_broker as broker
import journal_matching as matching
from test_journal_broker import trade
from web import review_dashboard
import review_calendar


class JournalMatchingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        stamp = int(datetime(2026, 12, 15, 10, 0, tzinfo=ZoneInfo("America/New_York")).timestamp() * 1000)
        self.rows = [dict(trade(), entry_ms=stamp, exit_ms=stamp + 600000)]
        for p in (
            patch.object(app, "DATA", Path(self.tmp.name)),
            patch.object(broker, "records", side_effect=lambda: self.rows),
        ):
            p.start()
            self.addCleanup(p.stop)

    def create(self, ident="a" * 24, **kw):
        return journal.save(
            dict(
                dict(
                    id=ident,
                    version=0,
                    day="2026-12-15",
                    time="10:01",
                    symbol="NQ",
                    notes="入场时的想法",
                    in_system=None,
                    profitable=None,
                    grade=None,
                    images=[],
                    entry_emotions=["焦虑"],
                ),
                **kw,
            )
        )["entry"]

    def test_unique_link_preserves_original_and_deduplicates(self):
        e = self.create()
        result = matching.auto_link(["2026-12-15"])
        self.assertEqual(result, dict(linked=1, pending=0))
        linked = journal.snapshot()["entries"][0]
        self.assertEqual(linked["id"], e["id"])
        self.assertEqual(linked["notes"], e["notes"])
        self.assertEqual(linked["entry_emotions"], ["焦虑"])
        self.assertEqual(linked["time"], "10:00")
        self.assertTrue(linked["profitable"])
        self.assertEqual(matching.auto_link(["2026-12-15"])["linked"], 0)
        self.assertEqual(journal.snapshot()["entries"][0]["version"], 2)

    def test_sunday_night_attaches_to_monday(self):
        stamp = int(datetime(2026, 12, 20, 21, 49, tzinfo=ZoneInfo("America/New_York")).timestamp() * 1000)
        self.rows[0].update(
            day="2026-12-21", entry_ms=stamp, exit_ms=stamp + 300000, symbol="MYMH7", product="MYM"
        )
        self.create(day="2026-12-21", symbol="YM", time="21:49")
        self.assertEqual(matching.auto_link(["2026-12-21"])["linked"], 1)
        linked = journal.snapshot()["entries"][0]
        self.assertEqual((linked["day"], linked["entry_day"]), ("2026-12-21", "2026-12-20"))

    def test_two_accounts_ambiguous_and_two_journals_ambiguous(self):
        self.create()
        self.rows.append(dict(self.rows[0], id="csv:b", account="two", fill_keys=["two:fill"]))
        self.assertEqual(matching.auto_link(["2026-12-15"])["linked"], 0)
        self.rows.pop()
        self.create("b" * 24, time="10:00")
        self.assertEqual(matching.auto_link(["2026-12-15"])["linked"], 0)

    def test_different_symbol_time_day_and_observation_are_not_linked(self):
        self.create(symbol="ES")
        self.create("b" * 24, time="10:03")
        self.create("c" * 24, time="")
        self.create("d" * 24, profitable="not_taken")
        self.create("e" * 24, profitable=True)
        self.assertEqual(matching.auto_link(["2026-12-14"])["linked"], 0)
        self.assertEqual(matching.auto_link(["2026-12-15"])["linked"], 0)

    def test_unfilled_journal_stays_out_of_calendar_and_dashboard(self):
        self.create()
        cal = review_calendar.snapshot(day="2026-12-15")
        self.assertEqual(cal["calendar_days"], [])
        data = review_dashboard.snapshot("2026-12", "r")
        self.assertEqual(data["summary"]["count"], 0)
        self.assertEqual(data["summary"]["journal_count"], 0)


if __name__ == "__main__":
    unittest.main()
