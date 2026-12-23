import unittest
from unittest.mock import patch
import trade_journal
from web import review_dashboard as dashboard
import test_trade_journal as fixtures


class DashboardTests(unittest.TestCase):
    setUp = fixtures.TradeJournalTests.setUp
    tearDown = fixtures.TradeJournalTests.tearDown
    body = fixtures.TradeJournalTests.body

    def test_r_uses_actual_journal_results_not_broker_amounts(self):
        for i, (result, r) in enumerate(
            [(True, 2), (False, -1), ("breakeven", 0), (True, None), ("not_taken", None)]
        ):
            trade_journal.save(self.body(str(i) * 24, profitable=result, realized_r=r, day="2026-12-15"))
        deleted = trade_journal.save(self.body("f" * 24, realized_r=9, day="2026-12-15"))["entry"]
        trade_journal.save(dict(action="delete", id=deleted["id"], version=deleted["version"]))
        trade_journal.save(self.body("e" * 24, realized_r=100, day="2026-11-15"))
        with patch.object(
            dashboard.live_analytics, "records", side_effect=AssertionError("R must not load broker data")
        ):
            data = dashboard.snapshot("2026-12", "r")
        s = data["summary"]
        self.assertEqual((s["value"], s["count"], s["recorded"], s["missing"]), (1, 4, 3, 1))
        self.assertAlmostEqual(s["win_rate"], 100 / 3)
        self.assertEqual((s["payoff"], s["profit_factor"]), (2, 2))
        self.assertEqual(data["daily"][0]["journal_count"], 4)
        self.assertEqual(data["daily"][0]["grades"], {"A+": 4})

    def test_money_reuses_broker_positions_without_adding_manual_results(self):
        trade_journal.save(self.body(day="2026-12-15", realized_r=25))
        rows = [
            dict(day="2026-12-15", state="closed", net=98, gross=100),
            dict(day="2026-12-15", state="closed", net=-52, gross=-50),
            dict(day="2026-12-16", state="closed", net=None, gross=10),
            dict(day="2026-11-15", state="closed", net=800, gross=800),
        ]
        with patch.object(dashboard.live_analytics, "records", return_value=rows):
            net = dashboard.snapshot("2026-12", "usd", "net")
            gross = dashboard.snapshot("2026-12", "usd", "gross")
        self.assertEqual(net["summary"]["value"], 46)
        self.assertEqual(
            (net["summary"]["count"], net["summary"]["recorded"], net["summary"]["missing"]), (3, 2, 1)
        )
        self.assertEqual(gross["summary"]["value"], 60)
        self.assertIsNone(net["daily"][1]["value"])
        self.assertEqual(net["daily"][0]["grades"], {"A+": 1})

    def test_empty_zero_no_losses_and_validation(self):
        with patch.object(dashboard.live_analytics, "records", return_value=[]):
            s = dashboard.snapshot("2026-12")["summary"]
        self.assertIsNone(s["value"])
        self.assertIsNone(s["win_rate"])
        trade_journal.save(self.body(day="2026-12-15", realized_r=0))
        s = dashboard.snapshot("2026-12", "r")["summary"]
        self.assertEqual(s["value"], 0)
        self.assertFalse(s["no_losses"])
        trade_journal.save(self.body("b" * 24, day="2026-12-15", realized_r=2))
        self.assertTrue(dashboard.snapshot("2026-12", "r")["summary"]["no_losses"])
        for args in [("2026-13",), ("2026-1",), ("2026-12", "x"), ("2026-12", "usd", "x")]:
            with self.assertRaises(ValueError):
                dashboard.snapshot(*args)
