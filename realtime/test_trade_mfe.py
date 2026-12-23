from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import journal_app
import journal_broker
import trade_journal
import trade_mfe as m
import trading_desk
from web import broker_removals as removal, live_analytics as analytics
from imports import review
from test_review import BASE, data


class ExcursionTests(unittest.TestCase):
    def test_scaled_trade_and_partial_seconds(self):
        events = [(1020, 2, 100), (2110, 1, 103), (3800, -2, 110), (5200, -1, 100)]
        result = m.peak(
            events, 1, 2, {1: (200, 90), 2: (108, 100), 3: (120, 90), 4: (130, 100), 5: (145, 80)}
        )
        self.assertEqual(result["amount"], 94)
        self.assertEqual(result["upper"], 400)
        self.assertEqual(result["peak_ms"], 4000)
        self.assertEqual(result["price"], 130)
        self.assertEqual(result["missing"], 0)

    def test_short_be_and_missing_seconds(self):
        events = [(1430, 1, 100), (4050, -1, 100)]
        result = m.peak(events, -1, 5, {1: (105, 99), 3: (102, 91), 4: (101, 90)})
        self.assertEqual(result["amount"], 45)
        self.assertEqual(result["upper"], 50)
        self.assertEqual(result["missing"], 1)
        self.assertIsNone(m.peak(events, -1, 5, {}))
        self.assertIsNone(m.peak(events, -1, 5, {8: (110, 95)}))
        with self.assertRaises(ValueError):
            m.peak(events[:1], -1, 5, {2: (100, 90)})

    def test_quote_tracker_excludes_pre_and_post_trade(self):
        tracker = m.Tracker()
        p = dict(side=1, point=2, contractId="x")
        for t, pr in [(500, 150), (2000, 104), (2500, 106), (4000, 200)]:
            tracker.observe("x", t, pr)
        tracker.observe("other", 2200, 300)
        fills = [
            dict(creationTimestamp="1970-01-01T00:00:01.050Z", size=2, side=0, price=100),
            dict(creationTimestamp="1970-01-01T00:00:03.050Z", size=2, side=1, price=98),
        ]
        tracker.update(p, fills)
        self.assertEqual(p["observedMfe"]["amount"], 24)

    def test_manual_wins_and_no_inferred_stop(self):
        manual = dict(max_profit_r=1.2, profitable=False)
        m.apply_peak(manual, [dict(mfe=dict(amount=320, upper=320))])
        self.assertEqual(manual["max_profit_r"], 1.2)
        report = m.summary(
            [
                manual,
                dict(profitable=False, max_profit_r=2, exit_tag="be"),
                dict(profitable=False, max_profit_r=1, exit_tag="sl"),
                dict(profitable="breakeven", max_profit_r=0.5),
                dict(profitable=False, mfe_auto=True, mfe=dict(amount=15, upper=160)),
            ],
            fallback=250,
        )
        self.assertEqual([g["reached"] for g in report["levels"]], [4, 3, 1])
        self.assertEqual(report["levels"][0]["uncertain"], 1)
        self.assertEqual(report["levels"][1]["be"], 1)
        self.assertEqual(report["levels"][1]["sl"], 1)
        self.assertEqual(report["levels"][1]["other_loss"], 1)

    def test_planned_tp_requires_the_entire_trade(self):
        p = dict(
            side=-1, gross=50, plannedTarget=100, exit=100, pairs=[dict(tp=5), dict(tp=8)], close_ids=[5, 8]
        )
        self.assertTrue(m.planned_target(p))
        self.assertFalse(m.planned_target(dict(p, close_ids=[5, 9])))
        self.assertFalse(m.planned_target(dict(p, events=[dict(kind="移动 TP")])))
        self.assertFalse(m.planned_target(dict(p, exit=101)))
        self.assertFalse(m.planned_target(dict(p, close_ids=[])))
        self.assertEqual(m.batches([dict(planned_tp=True)], []), [])
        self.assertEqual(m.summary([dict(profitable=True, planned_tp=True)])["missing"], 0)

    def test_expiry_matches_actual_contract_only(self):
        row = dict(day="2026-12-15", symbol="MNQH7")
        self.assertEqual(m.contract_for(row, [dict(name="MNQZ6", id="CON.F.US.MNQ.Z26")]), "CON.F.US.MNQ.H27")
        self.assertIsNone(m.contract_for(row, [dict(name="NQH7", id="CON.F.US.ENQ.H27")]))


class BrokerRemovalTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for obj, key, val in [
            (journal_app, "DATA", root / "app"),
            (analytics, "ROOT", root),
            (trading_desk, "PATH", root / "desk/desk.sqlite"),
        ]:
            patcher = patch.object(obj, key, val)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.folder = root / "data/imports"
        self.source = root / "trades.csv"
        self.source.write_bytes(data([BASE, ["2", *BASE[1:]]]))
        review.import_file(self.source, "acct", self.folder)
        self.row = journal_broker.records()[0]

    def test_manual_csv_tp_excluded_from_backfill(self):
        r = self.row
        body = dict(
            id="a" * 24, day=r["day"], version=0, images=[], exit_tag="tp", broker_links=[dict(id=r["id"])]
        )
        first = trade_journal.save(body)["entry"]
        self.assertTrue(analytics.records(for_mfe=True)[0]["planned_tp"])
        trade_journal.save(dict(first, exit_tag="other"))
        self.assertFalse(analytics.records(for_mfe=True)[0].get("planned_tp"))

    def test_delete_group_and_block_reimport(self):
        r = self.row
        self.assertEqual(r["quantity"], 2)
        body = dict(
            id="a" * 24,
            day=r["day"],
            version=0,
            images=[],
            notes="keep",
            grade="B",
            broker_links=[dict(id=r["id"])],
        )
        trade_journal.save(body)
        with self.assertRaises(ValueError):
            removal.change(dict(action="delete", id=r["id"], revision="old"))
        removal.change(dict(action="delete", id=r["id"], revision=r["revision"]))
        self.assertEqual(analytics.records(), [])
        self.assertEqual(trade_journal.snapshot()["entries"], [])
        self.assertNotIn("removed", journal_broker.snapshot(r["day"]))
        with review.connect(self.folder) as db:
            for table in ("trades", "excluded_trades"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM deleted_fills").fetchone()[0], 2)
        self.assertEqual(review.import_file(self.source, None, self.folder)["excluded"], 2)
        self.assertEqual(review.import_file(self.source, "acct", self.folder)["excluded"], 2)
        with self.assertRaises(ValueError):
            removal.change(dict(action="restore", id=r["id"]))
        self.assertEqual(journal_broker.records(), [])
        self.assertEqual(review.import_file(self.source, "other", self.folder)["imported"], 2)
        self.assertEqual([r["account"] for r in journal_broker.records()], ["other"])

    def test_reject_reversible_action_from_old_page(self):
        r = self.row
        with self.assertRaises(ValueError):
            removal.change(dict(action="remove", id=r["id"], revision=r["revision"]))
        self.assertEqual(len(journal_broker.records()), 1)

    def test_auto_peak_and_override(self):
        r = analytics.records(for_mfe=True)[0]
        m.store({r["_key"]: dict(amount=100, upper=125, source="history")})
        entry = trade_journal.save(
            dict(
                id="a" * 24,
                day=r["day"],
                version=0,
                images=[],
                grade="B",
                initial_risk=100,
                broker_links=[dict(id=r["id"])],
            )
        )["entry"]
        self.assertTrue(entry["mfe_auto"])
        self.assertEqual(entry["max_profit_r"], 1)
        report = trade_journal.snapshot(dict(mfe="1", mfe_basis="250"))["thresholds"]
        self.assertEqual(report["measured"], 1)
        self.assertEqual(report["levels"][1]["reached"], 1)
        entry = trade_journal.save(dict(entry, max_profit_r=2, exit_tag="other"))["entry"]
        self.assertEqual(entry["max_profit_r"], 2)
        self.assertFalse(entry.get("mfe_auto"))
