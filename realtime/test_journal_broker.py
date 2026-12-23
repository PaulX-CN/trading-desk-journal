import tempfile
import json
from datetime import datetime
import unittest
from pathlib import Path
from unittest.mock import patch
import journal_app as app
import journal_broker as broker
import trade_journal as journal
from web import review_dashboard


def trade(ident="csv:a", account="one", gross=200, keys=None):
    return dict(
        id=ident,
        account=account,
        day="2026-12-15",
        symbol="MNQZ6",
        product="MNQ",
        side="Long",
        quantity=2,
        entry=25000,
        exit=25050,
        entry_ms=1797346800000,
        exit_ms=1797347400000,
        gross=gross,
        net=gross - 4,
        state="closed",
        fill_keys=keys or [account + ":fill1"],
    )


class BrokerJournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = patch.object(app, "DATA", Path(self.tmp.name))
        self.p.start()
        self.addCleanup(self.p.stop)
        self.rows = [trade()]
        self.p2 = patch.object(broker, "records", side_effect=lambda: self.rows)
        self.p2.start()
        self.addCleanup(self.p2.stop)

    def body(self, ident="a" * 24, **kw):
        return dict(
            dict(
                id=ident,
                version=0,
                day="2026-12-15",
                time="10:00",
                symbol="NQ",
                notes="我的理由",
                grade="A",
                in_system=True,
                profitable=None,
                images=[],
                broker_links=[{"id": "csv:a"}],
                initial_risk=100,
            ),
            **kw,
        )

    def test_auto_be_uses_gross_per_contract_not_net_or_monetary_cutoff(self):
        for name, tick_cash in [
            ("MNQ", 0.5),
            ("NQ", 5),
            ("MES", 1.25),
            ("ES", 12.5),
            ("MGC", 1),
            ("MYM", 0.5),
            ("MCL", 1),
        ]:
            for side in ["Long", "Short"]:
                for ticks in (-4, -3, 0, 3, 4):
                    t = dict(
                        trade(gross=tick_cash * 4 * ticks), side=side, product=name, quantity=4, stopped=True
                    )
                    self.assertEqual(
                        broker.automatic_exit(t),
                        "be" if abs(ticks) <= 3 else "sl" if ticks < 0 else "protected",
                    )
        self.assertEqual(broker.automatic_exit(dict(trade(), gross=None, net=-4.4, fees=4.4)), "be")
        self.assertEqual(
            broker.automatic_exit(dict(trade(), gross=None, net=-4, entry=25000, exit=24999.75)), "be"
        )
        self.assertEqual(broker.automatic_exit(dict(trade(gross=1), planned_tp=True)), "tp")
        self.assertEqual(broker.automatic_exit(dict(trade(gross=-9), stopped=False)), "other")
        self.assertEqual(broker.automatic_exit(trade(gross=-9)), "likely_sl")

    def test_be_broker_classification_cash_and_follow_up(self):
        self.rows[0].update(stopped=True, gross=-3, net=-7, exit=24999.25, mfe=dict(amount=110, upper=110))
        entry = journal.save(self.body(be_target_hit=True))["entry"]
        self.assertEqual(entry["exit_tag"], "")
        self.assertEqual(
            (entry["exit_kind"], entry["profitable"], entry["be_return"]), ("be", "breakeven", "whole")
        )
        self.assertTrue(entry["be_target_hit"])
        self.assertEqual(entry["realized_r"], -0.03)
        self.assertEqual(broker.snapshot(entry["day"])["trades"][0]["auto_exit"], "be")
        entry = journal.save(dict(entry, broker_basis="net"))["entry"]
        self.assertEqual(entry["realized_r"], -0.07)
        self.assertEqual(entry["broker"]["pnl"], -7)
        self.assertEqual(journal.snapshot(dict(profitable="breakeven"))["total"], 1)
        summary = review_dashboard.snapshot("2026-12", "r")["summary"]
        self.assertEqual((summary["losses"], summary["flat"], summary["value"]), (0, 1, -0.07))
        level = journal.snapshot(dict(mfe="1"))["thresholds"]["levels"][1]
        self.assertEqual((level["be"], level["sl"]), (1, 0))
        changed = journal.save(dict(entry, exit_tag="sl"))["entry"]
        self.assertIs(changed["profitable"], False)
        self.assertEqual(changed["be_return"], "")
        self.assertIsNone(changed["be_target_hit"])
        again = journal.save(dict(changed, exit_tag=""))["entry"]
        self.assertEqual(again["exit_kind"], "be")
        self.rows[0].update(gross=0, net=-4)
        self.assertEqual(journal.snapshot()["entries"][0]["realized_r"], -0.04)
        self.rows[0].update(gross=2, net=-2)
        self.assertEqual(journal.snapshot()["entries"][0]["profitable"], "breakeven")
        self.rows[0].update(gross=-15, net=-19, stopped=None)
        level = journal.snapshot(dict(mfe="1"))["thresholds"]["levels"][1]
        self.assertEqual((level["be"], level["sl"], level["estimated_sl"]), (0, 1, 1))

    def test_multiple_entries_do_not_treat_offsetting_profit_and_loss_as_be_exit(self):
        self.rows.append(trade("csv:b", "two", gross=-200))
        e = journal.save(self.body(broker_links=[dict(id=r["id"]) for r in self.rows]))["entry"]
        self.assertEqual((e["exit_kind"], e["be_return"]), ("mixed", ""))
        self.rows[0].update(gross=2)
        self.rows[1].update(gross=-1)
        updated = journal.snapshot()["entries"][0]
        self.assertEqual((updated["exit_kind"], updated["be_return"]), ("be", "whole"))
        self.assertEqual(updated["realized_r"], 0.01)

    def test_tp_manual_and_auto_preserve_realized_only(self):
        self.rows[0]["mfe"] = dict(amount=300, upper=300)
        first = journal.save(
            self.body(
                exit_tag="tp", max_profit_r=1, max_profit_price=24000, be_return="runner", be_target_hit=True
            )
        )["entry"]
        self.assertTrue(first["planned_tp"])
        self.assertEqual(first["realized_r"], 2)
        self.assertIsNone(first["max_profit_r"])
        self.assertIsNone(first["max_profit_price"])
        self.assertEqual(first["be_return"], "")
        self.assertNotIn("mfe", first)
        stats = journal.snapshot(dict(mfe="1"))
        self.assertEqual(stats["thresholds"]["missing"], 0)
        self.assertEqual(stats["thresholds"]["measured"], 0)
        edited = journal.save(dict(first, exit_tag="other"))["entry"]
        self.assertEqual(edited["max_profit_r"], 3)
        self.rows[0]["planned_tp"] = True
        automatic = journal.save(dict(edited, exit_tag=""))["entry"]
        self.assertTrue(automatic["planned_tp"])
        self.assertIsNone(automatic["max_profit_r"])
        self.rows.append(trade("csv:b", "two"))
        mixed = journal.save(dict(automatic, broker_links=[dict(id=r["id"]) for r in self.rows]))["entry"]
        self.assertFalse(mixed["planned_tp"])
        self.rows[1]["planned_tp"] = True
        self.assertTrue(journal.snapshot()["entries"][0]["planned_tp"])

    def test_link_sync_and_r_without_overwriting_notes(self):
        entry = journal.save(self.body())["entry"]
        self.assertEqual(entry["realized_r"], 2)
        self.assertIs(entry["profitable"], True)
        self.rows[0]["gross"] = -50
        got = journal.snapshot()["entries"][0]
        self.assertEqual(got["realized_r"], -0.5)
        self.assertIs(got["profitable"], False)
        self.assertEqual(got["notes"], "我的理由")
        self.assertEqual(got["version"], 1)
        self.assertEqual(review_dashboard.snapshot("2026-12", "r")["summary"]["value"], -0.5)

    def test_desk_half_loss_uses_budget_while_actual_risk_stays_separate(self):
        self.rows = [
            dict(
                trade("topstep:a", gross=-100),
                quantity=1,
                entry=200,
                exit=250,
                side="Short",
                risk_budget=250,
                net=-101.50,
            )
        ]
        body = self.body(
            broker_links=[{"id": "topstep:a"}], initial_stop=250, initial_risk=None, max_profit_price=160
        )
        got = journal.save(body)["entry"]
        self.assertEqual(got["initial_risk"], 100)
        self.assertEqual(got["r_basis_amount"], 250)
        self.assertEqual(got["r_basis"], "budget")
        self.assertEqual(got["realized_r"], -0.4)
        self.assertEqual(got["max_profit_r"], 0.32)
        self.assertEqual(review_dashboard.snapshot("2026-12", "r")["summary"]["value"], -0.4)
        net = journal.save(dict(got, broker_basis="net"))["entry"]
        self.assertEqual(net["realized_r"], -0.406)
        changed = journal.save(dict(net, initial_stop=251, initial_risk=999, r_basis_amount=1))["entry"]
        self.assertEqual(changed["realized_r"], -0.406)
        self.assertEqual(changed["r_basis_amount"], 250)

    def test_existing_desk_journal_refresh_rescales_old_manual_peak_only_once(self):
        self.rows = [dict(trade("topstep:a", gross=-100), risk_budget=250)]
        saved = journal.save(self.body(broker_links=[{"id": "topstep:a"}], max_profit_r=2))["entry"]
        self.assertEqual(saved["max_profit_r"], 0.8)
        with app.db() as c:
            raw = json.loads(c.execute("SELECT body FROM trade_journal").fetchone()[0])
            raw.pop("r_basis", None)
            raw.pop("r_basis_amount", None)
            raw.update(realized_r=-1, max_profit_r=2)
            c.execute("UPDATE trade_journal SET body=?", (json.dumps(raw),))
        got = journal.snapshot()["entries"][0]
        self.assertEqual(got["realized_r"], -0.4)
        self.assertEqual(got["max_profit_r"], 0.8)
        self.assertEqual(got["notes"], "我的理由")
        again = journal.save(got)["entry"]
        self.assertEqual(again["max_profit_r"], 0.8)
        self.assertEqual(journal.snapshot()["entries"][0]["max_profit_r"], 0.8)

    def test_desk_budget_is_constant_after_scale_in_and_cannot_be_supplied_by_client(self):
        self.rows = [dict(trade("topstep:a", gross=300), risk_budget=250)]
        got = journal.save(self.body(broker_links=[{"id": "topstep:a"}], initial_stop=24975))["entry"]
        self.assertEqual(got["realized_r"], 1.2)
        self.rows[0].update(quantity=4, entry=25005)
        refreshed = journal.snapshot()["entries"][0]
        self.assertEqual(refreshed["realized_r"], 1.2)
        self.assertEqual(refreshed["r_basis_amount"], 250)
        self.rows = [trade()]
        self.assertIsNone(broker.risk_budget([dict(trade(), risk_budget=250)]))

    def test_duplicate_rejected_delete_restore_conflict(self):
        saved = journal.save(self.body())["entry"]
        with self.assertRaisesRegex(ValueError, "已关联"):
            journal.save(self.body("b" * 24))
        deleted = journal.save(dict(saved, action="delete"))["entry"]
        journal.save(self.body("b" * 24))
        with self.assertRaisesRegex(ValueError, "已关联"):
            journal.save(dict(deleted, action="restore"))

    def test_one_link_per_new_review_allows_legacy_edits(self):
        self.rows.append(trade("csv:b", "two", 100))
        body = self.body(broker_links=[{"id": "csv:a"}, {"id": "csv:b"}])
        with self.assertRaisesRegex(ValueError, "只能关联一笔"):
            journal.save(body, single_link=True)
        old = journal.save(body)["entry"]
        edited = journal.save(dict(old, notes="保留原复盘"), single_link=True)["entry"]
        self.assertEqual(len(edited["broker_links"]), 2)
        narrowed = journal.save(dict(edited, broker_links=[{"id": "csv:b"}]), single_link=True)["entry"]
        self.assertEqual(len(narrowed["broker_links"]), 1)

    def test_multi_account_same_ids_are_distinct_and_aggregate_r(self):
        self.rows.append(trade("csv:b", "two", 100))
        got = journal.save(
            self.body(broker_links=[{"id": "csv:a"}, {"id": "csv:b"}], initial_risk=150, broker_basis="net")
        )["entry"]
        self.assertAlmostEqual(got["realized_r"], 292 / 150, places=4)
        self.assertEqual(got["broker"]["pnl"], 292)
        self.assertEqual(len(got["broker"]["trades"]), 2)

    def test_regroup_uses_durable_fills_and_conflicts_excluded(self):
        journal.save(self.body())
        self.rows = [trade("csv:new", keys=["one:fill1", "one:fill2"])]
        self.assertEqual(journal.snapshot()["entries"][0]["broker"]["trades"][0]["id"], "csv:new")
        self.assertEqual(broker.snapshot("2026-12-15")["trades"][0]["journal_ids"], ["a" * 24])
        self.rows.append(trade("csv:b", keys=["one:fill3"]))
        journal.save(self.body("b" * 24, broker_links=[{"id": "csv:b"}]))
        self.rows = [trade("csv:merged", keys=["one:fill1", "one:fill2", "one:fill3"])]
        entries = journal.snapshot()["entries"]
        self.assertTrue(all(e["broker"]["status"] == "conflict" and e["realized_r"] is None for e in entries))
        self.assertIsNone(review_dashboard.snapshot("2026-12", "r")["summary"]["value"])

    def test_missing_or_split_does_not_keep_stale_money(self):
        journal.save(self.body())
        self.rows = []
        entry = journal.snapshot()["entries"][0]
        self.assertEqual(entry["broker"]["status"], "missing")
        self.assertIsNone(entry["realized_r"])
        self.assertEqual(entry["notes"], "我的理由")
        entry.update(broker_links=[], initial_risk=None, realized_r=1, profitable=True)
        self.assertEqual(journal.save(entry)["entry"]["realized_r"], 1)

    def test_date_risk_not_taken_and_net_validation(self):
        for kw in [
            dict(day="2026-12-14"),
            dict(initial_risk=0),
            dict(initial_risk="nan"),
            dict(profitable="not_taken"),
        ]:
            with self.assertRaises(ValueError):
                journal.save(self.body(**kw))
        self.rows[0]["net"] = None
        with self.assertRaisesRegex(ValueError, "缺少"):
            journal.save(self.body(broker_basis="net"))
        entry = journal.save(self.body(initial_risk=None))["entry"]
        self.assertIsNone(entry["realized_r"])
        self.assertIs(entry["profitable"], True)

    def test_linked_time_and_symbol_saved_and_old_links_refresh(self):
        self.rows[0]["entry_ms"] = int(datetime.fromisoformat("2026-12-15T15:04:00+00:00").timestamp() * 1000)
        saved = journal.save(self.body(time="11:30", symbol="ES"))["entry"]
        self.assertEqual((saved["time"], saved["symbol"]), ("10:04", "NQ"))
        with app.db() as c:
            raw = json.loads(c.execute("SELECT body FROM trade_journal").fetchone()[0])
            self.assertEqual((raw["time"], raw["symbol"]), ("10:04", "NQ"))
            raw.update(time="11:30", symbol="ES")  # Existing association saved by the old UI.
            c.execute("UPDATE trade_journal SET body=?", (json.dumps(raw),))
        current = journal.snapshot()["entries"][0]
        self.assertEqual((current["time"], current["symbol"]), ("10:04", "NQ"))
        self.assertEqual(current["notes"], "我的理由")
        self.rows.append(dict(trade("csv:b", "two"), entry_ms=self.rows[0]["entry_ms"] - 180000))
        changed = journal.save(dict(current, broker_links=[{"id": "csv:a"}, {"id": "csv:b"}]))["entry"]
        self.assertEqual(changed["time"], "10:01")
        unlinked = journal.save(dict(changed, broker_links=[], time="12:00", symbol="GC"))["entry"]
        self.assertEqual((unlinked["time"], unlinked["symbol"]), ("12:00", "GC"))

    def test_multi_symbol_metadata_does_not_arbitrarily_choose_one(self):
        other = dict(trade("csv:b", "two"), product="MES", symbol="MESZ6")
        self.assertEqual(broker.metadata([trade(), other])["symbol"], "ES / NQ")

    def test_peak_price_auto_amount_r_persistence_and_refresh(self):
        entry = journal.save(self.body(max_profit_price=25075, max_profit_r=999))["entry"]
        self.assertEqual(entry["max_profit_amount"], 300)
        self.assertEqual(entry["max_profit_r"], 3)
        self.assertEqual(entry["max_profit_price"], 25075)
        self.rows[0]["entry"] = 25025
        refreshed = journal.snapshot()["entries"][0]
        self.assertEqual(refreshed["max_profit_amount"], 200)
        self.assertEqual(refreshed["max_profit_r"], 2)
        self.assertIn("全仓折算", " ".join(journal.profit_labels(refreshed)))
        manual = journal.save(dict(refreshed, max_profit_price=None, max_profit_r=4))["entry"]
        self.assertIsNone(manual["max_profit_amount"])
        self.assertEqual(manual["max_profit_r"], 4)

    def test_peak_price_short_zero_missing_risk_and_validation(self):
        row = dict(trade(), side="Short")
        self.assertEqual(broker.peak_profit(24975, [row]), 100)
        self.assertEqual(broker.peak_profit(25000, [row]), 0)
        for price in (True, "NaN", 0, 24999):
            with self.assertRaises(ValueError):
                journal.save(self.body(max_profit_price=price))
        with self.assertRaises(ValueError):
            broker.peak_profit(25075, [trade(), dict(row, id="b")])
        entry = journal.save(self.body(max_profit_price=25075, initial_risk=None))["entry"]
        self.assertEqual(entry["max_profit_amount"], 300)
        self.assertIsNone(entry["max_profit_r"])
        self.rows = []
        refreshed = journal.snapshot()["entries"][0]
        self.assertIsNone(refreshed["max_profit_amount"])
        self.assertIsNone(refreshed["max_profit_r"])

    def test_initial_stop_uses_actual_micro_contract_and_ignores_client_amount(self):
        entry = journal.save(self.body(initial_stop=24975, initial_risk=999))["entry"]
        self.assertEqual(entry["initial_stop"], 24975)
        self.assertEqual(entry["initial_risk"], 100)  # 25 points * 2 MNQ * $2
        self.assertEqual(entry["realized_r"], 2)
        self.rows[0]["quantity"] = 3
        entry = journal.snapshot()["entries"][0]
        self.assertEqual(entry["initial_risk"], 150)
        self.assertAlmostEqual(entry["realized_r"], 1.3333)
        self.rows[0]["entry"] = 24950
        entry = journal.snapshot()["entries"][0]
        self.assertIsNone(entry["initial_risk"])
        self.assertIsNone(entry["realized_r"])
        self.assertTrue(entry["broker"]["risk_error"])

    def test_stop_contract_values_short_and_combined_accounts(self):
        for product, value in broker.POINT_VALUES.items():
            row = dict(trade(), product=product, symbol=product + "Z6", side="Short", entry=100, quantity=3)
            self.assertEqual(broker.stop_risk(102, [row]), 6 * value)
        trade()
        large = dict(trade("csv:b", "two"), product="NQ", symbol="NQZ6", entry=25010, quantity=1)
        self.rows.append(large)
        entry = journal.save(self.body(initial_stop=24990, broker_links=[{"id": "csv:a"}, {"id": "csv:b"}]))[
            "entry"
        ]
        self.assertEqual(entry["initial_risk"], 440)  # 10*2*2 + 20*1*20

    def test_stop_validation_and_return_to_manual_amount(self):
        for value in (True, "NaN", 0, 25000, 25001):
            with self.assertRaises(ValueError):
                journal.save(self.body(initial_stop=value))
        for changed in (dict(symbol="MNQH7"), dict(symbol="MESZ6", product="MES"), dict(side="Short")):
            with self.assertRaises(ValueError):
                broker.stop_risk(24990, [trade(), dict(trade("csv:b"), **changed)])
        with self.assertRaisesRegex(ValueError, "暂不支持"):
            broker.stop_risk(24990, [dict(trade(), symbol="RTYZ6", product="RTY")])
        entry = journal.save(self.body(initial_stop=24990))["entry"]
        changed = journal.save(dict(entry, initial_stop=None, initial_risk=100))["entry"]
        self.assertIsNone(changed["initial_stop"])
        self.assertEqual(changed["initial_risk"], 100)
        self.assertEqual(changed["realized_r"], 2)

    def test_untrusted_fill_ids_ignored_and_no_duplicate_r(self):
        entry = journal.save(self.body(broker_links=[dict(id="csv:a", fills=["forged"]), dict(id="csv:a")]))[
            "entry"
        ]
        self.assertEqual(entry["broker_links"], [dict(id="csv:a", fills=["one:fill1"])])
        self.assertEqual(entry["realized_r"], 2)


if __name__ == "__main__":
    unittest.main()
