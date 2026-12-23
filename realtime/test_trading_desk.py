"""No network: actual execution reconciliation, native OCO protection and Journal identity."""

import copy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "realtime")]
import trading_desk as d
from topstep_client import BrokerError, Uncertain


class Broker:
    def __init__(self):
        self.orders = []
        self.trades = []
        self.positions = []
        self.seq = 0
        self.calls = []
        self.fail = None

    def call(self, path, body, mutation=False):
        self.calls.append((path, copy.deepcopy(body), mutation))
        if self.fail == path:
            raise Uncertain("timeout")
        if path == "Account/search":
            return {"accounts": [dict(id=1, name="test", simulated=True, canTrade=True)]}
        if path == "Order/searchOpen":
            return {"orders": copy.deepcopy([o for o in self.orders if o["status"] == 1])}
        if path == "Order/search":
            return {"orders": copy.deepcopy(self.orders)}
        if path == "Trade/search":
            return {"trades": copy.deepcopy(self.trades)}
        if path == "Position/searchOpen":
            return {"positions": copy.deepcopy(self.positions)}
        if path == "Position/partialCloseContract":
            pos = next(p for p in self.positions if p["contractId"] == body["contractId"])
            qty = body["size"]
            self.seq += 10
            ident = self.seq
            t = d.stamp()
            side = 1 if pos["type"] == 1 else 0
            price = 101
            self.orders.append(
                dict(
                    id=ident,
                    contractId=pos["contractId"],
                    side=side,
                    size=qty,
                    type=2,
                    status=2,
                    creationTimestamp=t,
                )
            )
            self.trades.append(
                dict(
                    id=ident,
                    orderId=ident,
                    contractId=pos["contractId"],
                    creationTimestamp=t,
                    price=price,
                    size=qty,
                    side=side,
                    profitAndLoss=(price - pos["averagePrice"]) * (1 if side == 1 else -1) * 2 * qty,
                    fees=0.5 * qty,
                    commissions=0,
                    voided=False,
                )
            )
            pos["size"] -= qty
            if not pos["size"]:
                self.positions.remove(pos)
            return {"success": True}
        if path == "Order/place":
            assert body["stopLossBracket"]["type"] == 4 and body["takeProfitBracket"]["type"] == 1
            direction = 1 if body["side"] == 0 else -1
            assert body["stopLossBracket"]["ticks"] * direction < 0
            assert body["takeProfitBracket"]["ticks"] * direction > 0
            assert not any(o.get("customTag") == body["customTag"] for o in self.orders)
            self.seq += 10
            ident = self.seq
            t = d.stamp()
            price = getattr(self, "price", 100.25 if direction == 1 else 100)
            self.orders.append(
                dict(
                    id=ident,
                    contractId=body["contractId"],
                    side=body["side"],
                    size=body["size"],
                    type=2,
                    status=2,
                    customTag=body["customTag"],
                    creationTimestamp=t,
                )
            )
            for k, typ in [("stopLossBracket", 4), ("takeProfitBracket", 1)]:
                self.seq += 1
                o = dict(
                    id=self.seq,
                    contractId=body["contractId"],
                    side=1 - body["side"],
                    size=body["size"],
                    type=typ,
                    status=1,
                    creationTimestamp=t,
                    customTag=None,
                )
                o["stopPrice" if typ == 4 else "limitPrice"] = price + body[k]["ticks"] * 0.25
                self.orders.append(o)
            self.trades.append(
                dict(
                    id=ident,
                    orderId=ident,
                    contractId=body["contractId"],
                    creationTimestamp=t,
                    price=price,
                    size=body["size"],
                    side=body["side"],
                    profitAndLoss=None,
                    fees=0.5 * body["size"],
                    commissions=0,
                    voided=False,
                )
            )
            pos = next((p for p in self.positions if p["contractId"] == body["contractId"]), None)
            if not pos:
                pos = dict(
                    id=ident,
                    contractId=body["contractId"],
                    type=1 if body["side"] == 0 else 2,
                    size=0,
                    averagePrice=price,
                    creationTimestamp=t,
                )
                self.positions.append(pos)
            pos["averagePrice"] = (pos["averagePrice"] * pos["size"] + price * body["size"]) / (
                pos["size"] + body["size"]
            )
            pos["size"] += body["size"]
            return {"orderId": ident, "success": True}
        if path == "Order/modify":
            o = next(o for o in self.orders if o["id"] == body["orderId"])
            o.update({k: v for k, v in body.items() if k in ("limitPrice", "stopPrice", "size")})
            return {"success": True}
        if path == "Order/cancel":
            next(o for o in self.orders if o["id"] == body["orderId"])["status"] = 3
            return {"success": True}
        raise AssertionError(path)

    def exit(self, pair, price=110, qty=None):
        tp = next(o for o in self.orders if o["id"] == pair["tp"])
        sl = next(o for o in self.orders if o["id"] == pair["sl"])
        pos = next(p for p in self.positions if p["contractId"] == tp["contractId"])
        qty = qty or tp["size"]
        side = 1 if pos["type"] == 1 else -1
        entry = pos["averagePrice"]
        tp["size"] -= qty
        sl["size"] -= qty
        if not tp["size"]:
            tp["status"] = 2
            sl["status"] = 3
        self.trades.append(
            dict(
                id=1000 + len(self.trades),
                orderId=tp["id"],
                contractId=pos["contractId"],
                creationTimestamp=d.stamp(),
                price=price,
                size=qty,
                side=1 if side == 1 else 0,
                profitAndLoss=(price - entry) * side * 2 * qty,
                fees=0.5 * qty,
                commissions=0,
                voided=False,
            )
        )
        pos["size"] -= qty
        if not pos["size"]:
            self.positions.remove(pos)


class DeskTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.client = Broker()
        self.s = d.Service(self.client, Path(self.temp.name) / "desk.sqlite", start=False)
        self.s.account = dict(id=1, name="test", simulated=True)
        self.s.contract = dict(id="mnq", name="MNQH7", tickSize=0.25, tickValue=0.5)
        self.s.chart_contract = self.s.contract
        self.s.contracts = [self.s.contract]
        self.s.quote = dict(bestBid=100, bestAsk=100.25, timestamp=d.stamp())
        self.s.quote_at = d.time.time()
        self.s.synced = d.time.time()
        self.s.market_hub = SimpleNamespace(connected=True)
        self.s.ready.set()
        p = self.s.new_plan()
        p.update(
            images=[dict(url="/images/x.png", caption="支撑后 CISD")],
            grade="B",
            entry_emotions=["平静"],
            entry_confidence="有信心",
            custom_emotion="",
        )
        self.s.save(p)
        self.patches = [
            patch.object(self.s, "from_journal", side_effect=lambda p: p),
            patch.object(self.s, "sync_journal"),
            patch("trading_desk.time.sleep"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.temp.cleanup()

    def request(self, action, **kw):
        return dict(
            action=action,
            accountId=self.s.account["id"] if self.s.account else None,
            requestId=d.secrets.token_hex(16),
            planId=self.s.current()["id"],
            **kw,
        )

    def open(self):
        return self.s.execute(self.request("open", side=1, stop=95, target=110, budget=40, fraction=1))

    def half(self, side=1):
        return self.s.execute(
            self.request(
                "open",
                side=side,
                stop=95 if side == 1 else 105,
                target=110 if side == 1 else 90,
                budget=80,
                fraction=0.5,
            )
        )

    def add(self):
        preview = self.s.position(self.s.current())["addition"]
        return self.s.execute(
            self.request("add", maxQty=preview["qty"], refillVersion=preview.get("refillVersion"))
        )

    def limit_request(self, price, index=0, restore=False):
        pos = self.s.position(self.s.current())
        choice = pos["limitChoices"][index]
        return self.request(
            "amend",
            level="target2",
            price=price,
            size=choice["qty"],
            orderId=choice["orderId"],
            targetVersion=pos["targetVersion"],
            restore=restore,
        )

    def test_limit_reduce_reprices_only_native_tp_and_reconciles_partial_fills(self):
        self.half()
        self.add()
        p = self.s.current()
        pos = self.s.position(p)
        self.assertEqual([x["qty"] for x in pos["limitChoices"]], [3])
        req = self.limit_request(104)
        self.client.calls.clear()
        self.s.execute(req)
        self.s.execute(req)
        self.assertEqual(
            [(path, b) for path, b, m in self.client.calls if m],
            [("Order/modify", dict(accountId=1, orderId=req["orderId"], limitPrice=104))],
        )
        pos = self.s.state()["position"]
        self.assertEqual(
            pos["targets"], [dict(id="target", qty=3, price=110), dict(id="target2", qty=3, price=104)]
        )
        self.assertFalse(pos["canReduceOne"])
        with self.assertRaises(BrokerError):
            self.s.execute(self.request("reduce", size=1))
        pair = next(x for x in p["pairs"] if x["tp"] == req["orderId"])
        stale = self.limit_request(105)
        self.client.exit(pair, 104, qty=1)
        with self.assertRaises(BrokerError):
            self.s.execute(stale)
        pos = self.s.state()["position"]
        self.assertEqual(pos["qty"], 5)
        self.assertEqual(pos["limitChoices"][0]["qty"], 2)
        self.assertTrue(pos["managed"])
        self.client.exit(pair, 104, qty=2)
        self.s.reconcile()
        pos = self.s.state()["position"]
        self.assertEqual(pos["qty"], 3)
        self.assertTrue(pos["managed"])
        self.assertEqual(pos["limitChoices"], [])
        self.assertEqual(pos["targets"], [dict(id="target", qty=3, price=110)])
        self.assertEqual([o["size"] for o in self.s.orders], [3, 3])
        self.assertEqual([path for path, _, m in self.client.calls if m], ["Order/modify"])

    def test_limit_reduce_short_drag_restore_and_stop(self):
        self.half(-1)
        self.add()
        self.s.execute(self.limit_request(97))
        self.s.execute(self.limit_request(96))
        pos = self.s.state()["position"]
        self.assertEqual(pos["targets"][1]["price"], 96)
        with self.assertRaises(BrokerError):
            self.s.execute(
                self.request("amend", level="target", price=97, targetVersion=pos["targetVersion"])
            )
        self.s.execute(self.request("amend", level="target", price=89, targetVersion=pos["targetVersion"]))
        self.s.execute(self.request("amend", level="stop", price=103))
        self.assertEqual([o["stopPrice"] for o in self.s.orders if o["type"] == 4], [103, 103])
        self.s.execute(self.limit_request(89, restore=True))
        pos = self.s.state()["position"]
        self.assertEqual(pos["targets"], [dict(id="target", qty=pos["qty"], price=89)])
        self.assertTrue(pos["canReduceOne"])

    def test_limit_reduce_different_sizes_and_reject_wrong_side_size_and_extra_order(self):
        self.half()
        self.s.execute(self.request("add", maxQty=2))
        pos = self.s.state()["position"]
        self.assertEqual([x["qty"] for x in pos["limitChoices"]], [2, 3])
        self.client.calls.clear()
        for price in [100, 99, 101.23, 110, 111]:
            with self.assertRaises(BrokerError):
                self.s.execute(self.limit_request(price))
        with self.assertRaises(BrokerError):
            self.s.execute(dict(self.limit_request(103), size=1))
        req = self.limit_request(103, 1)
        self.client.orders.append(dict(self.s.orders[0], id=23456))
        with self.assertRaises(BrokerError):
            self.s.execute(req)
        self.assertFalse(any(m for _, _, m in self.client.calls))
        self.client.orders.pop()
        self.s.reconcile()
        self.s.execute(self.limit_request(103, 1))
        self.assertEqual([x["qty"] for x in self.s.state()["position"]["targets"]], [2, 3])

    def test_limit_reduce_single_group_refused(self):
        self.open()
        pos = self.s.state()["position"]
        self.assertFalse(pos["limitChoices"])
        self.client.calls.clear()
        with self.assertRaises(BrokerError):
            self.s.execute(
                self.request(
                    "amend",
                    level="target2",
                    size=1,
                    orderId=self.s.current()["pairs"][0]["tp"],
                    price=105,
                    targetVersion=pos["targetVersion"],
                )
            )
        self.assertFalse(any(m for _, _, m in self.client.calls))

    def test_limit_reduce_ambiguous_ack_no_resend(self):
        self.half()
        self.add()
        req = self.limit_request(105)
        self.client.calls.clear()
        self.client.fail = "Order/modify"
        with self.assertRaises(Uncertain):
            self.s.execute(req)
        self.client.fail = None
        with self.assertRaises(BrokerError):
            self.s.execute(self.limit_request(106))
        next(o for o in self.client.orders if o["id"] == req["orderId"])["limitPrice"] = 105
        self.s.reconcile()
        self.s.execute(req)
        self.assertEqual(self.s.state()["position"]["targets"][1]["price"], 105)
        self.assertEqual([path for path, _, m in self.client.calls if m], ["Order/modify"])

    def test_limit_reduce_stop_fills_first_no_resting_sell(self):
        self.half()
        self.add()
        self.s.execute(self.limit_request(105))
        stale = self.limit_request(106)
        self.client.calls.clear()
        for pair in self.s.current()["pairs"]:
            self.client.exit(dict(tp=pair["sl"], sl=pair["tp"]), price=95)
        with self.assertRaises(BrokerError):
            self.s.execute(stale)
        self.s.reconcile()
        self.assertFalse(self.s.positions or self.s.orders)
        self.assertFalse(any(m for _, _, m in self.client.calls))

    def test_add_half_uses_current_stop_and_original_budget_same_journal(self):
        self.half()
        p = self.s.current()
        ident = p["id"]
        snapshot = copy.deepcopy(p["snapshot"])
        self.assertEqual(self.s.position(p)["qty"], 3)
        self.s.execute(self.request("amend", level="stop", price=98))
        self.s.quote.update(bestAsk=102.25, bestBid=102)
        self.client.price = 102.25
        # Existing risk: 3 * (2.25 * $2 + $1.50) = $18. New unit: $10.50 => 5 additional.
        preview = self.s.position(self.s.current())["addition"]
        self.assertEqual(preview["qty"], 5)
        self.assertEqual(preview["risk"], 70.5)
        self.add()
        p = self.s.current()
        pos = self.s.position(p)
        self.assertEqual(p["id"], ident)
        self.assertEqual(p["snapshot"], snapshot)
        self.assertEqual(p["budget"], 80)
        self.assertEqual(pos["qty"], 8)
        self.assertTrue(pos["managed"])
        self.assertEqual(pos["stop"], 98)
        self.assertAlmostEqual(pos["entry"], 101.5)
        self.assertEqual(len(p["pairs"]), 2)
        self.assertEqual(p["addition"]["phase"], "done")
        self.assertEqual(p["events"][-1]["kind"], "加仓")
        self.assertEqual(pos["addition"]["qty"], 0)
        self.assertEqual([b["size"] for path, b, _ in self.client.calls if path == "Order/place"], [3, 5])
        with self.assertRaises(BrokerError):
            self.s.execute(self.request("add", maxQty=1))

    def test_full_entry_refill_after_reduction_is_capped_on_every_cycle(self):
        self.open()
        ident = self.s.current()["id"]
        with self.assertRaisesRegex(BrokerError, "满仓入场"):
            self.add()
        self.s.execute(self.request("amend", level="stop", price=99))
        for size in [1, 2, 1]:
            self.s.execute(self.request("reduce", size=size))
            pos = self.s.state()["position"]
            preview = pos["addition"]
            self.assertEqual(preview["qty"], size)
            self.assertEqual(preview["cap"], 3)
            req = self.request(
                "add", maxQty=20, refillVersion=preview["refillVersion"], fraction=0.5, budget=100000
            )
            self.s.execute(req)
            self.s.execute(req)
            pos = self.s.state()["position"]
            self.assertEqual((pos["qty"], pos["slQty"], pos["tpQty"]), (3, 3, 3))
            self.assertEqual(pos["id"], ident)
            self.assertEqual(pos["addition"]["qty"], 0)
            self.assertEqual((pos["stop"], pos["target"]), (99, 110))
        self.assertEqual(
            [b["size"] for path, b, m in self.client.calls if path == "Order/place"], [3, 1, 2, 1]
        )

    def test_half_added_reduced_then_restored_after_native_and_market_fills(self):
        self.half(-1)
        self.add()
        p = self.s.current()
        self.s.execute(self.limit_request(97))
        self.client.exit(p["pairs"][1], price=97)
        self.s.reconcile()
        self.s.execute(self.request("amend", level="stop", price=101))
        self.s.execute(self.request("reduce", size=1))
        pos = self.s.state()["position"]
        self.assertEqual(pos["qty"], 2)
        self.assertEqual(pos["addition"]["qty"], 4)
        self.add()
        pos = self.s.state()["position"]
        self.assertEqual((pos["qty"], pos["slQty"], pos["tpQty"]), (6, 6, 6))
        self.assertEqual((pos["stop"], pos["target"]), (101, 90))

    def test_refill_timeout_no_duplicate_and_preserve_manual_target(self):
        self.open()
        self.s.execute(self.request("amend", level="stop", price=99))
        self.s.execute(self.request("amend", level="target", price=112))
        self.s.execute(self.request("reduce", size=1))
        req = self.request(
            "add", maxQty=1, refillVersion=self.s.state()["position"]["addition"]["refillVersion"]
        )
        original = self.client.call

        def timeout(path, body, mutation=False):
            result = original(path, body, mutation)
            if path == "Order/place":
                raise Uncertain("response lost after broker fill")
            return result

        self.client.call = timeout
        with self.assertRaises(Uncertain):
            self.s.execute(req)
        self.client.call = original
        self.s.reconcile()
        self.s.reconcile()
        self.s.execute(req)
        pos = self.s.state()["position"]
        self.assertTrue(pos["managed"])
        self.assertEqual((pos["initialQty"], pos["qty"], pos["slQty"], pos["tpQty"]), (3, 3, 3, 3))
        self.assertEqual((pos["stop"], pos["target"]), (99, 112))
        self.assertEqual(sum(path == "Order/place" for path, b, m in self.client.calls), 2)

    def test_refill_half_before_first_add_never_overshoots_prior_quantity(self):
        self.half()
        self.s.execute(self.request("reduce", size=1))
        self.assertEqual(self.s.state()["position"]["addition"]["qty"], 1)
        self.add()
        self.assertEqual(self.s.state()["position"]["qty"], 3)
        self.assertEqual(self.s.state()["position"]["addition"]["qty"], 0)

    def test_refill_respects_smaller_budget_costs_losses_and_stale_stop(self):
        self.open()
        self.s.execute(self.request("reduce", size=1))
        a = self.s.state()["position"]["addition"]
        self.assertEqual(a["qty"], 1)
        self.assertLessEqual(a["risk"], 40)
        self.s.execute(self.request("amend", level="stop", price=98))
        with self.assertRaisesRegex(BrokerError, "保护单已变化"):
            self.s.execute(self.request("add", maxQty=1, refillVersion=a["refillVersion"]))
        self.client.trades[-1]["profitAndLoss"] = -30
        self.s.reconcile()
        self.assertEqual(self.s.state()["position"]["addition"]["qty"], 0)
        with self.assertRaises(BrokerError):
            self.add()
        self.assertEqual(sum(path == "Order/place" for path, b, m in self.client.calls), 1)

    def test_refill_250_ceiling_and_no_profit_credit_on_quote_move(self):
        self.s.execute(self.request("open", side=1, stop=95, target=250, budget=500, fraction=1))
        self.s.execute(self.request("reduce", size=15))
        self.client.trades[-1]["profitAndLoss"] = 1000
        self.s.reconcile()
        preview = self.s.state()["position"]["addition"]
        self.assertEqual(preview["qty"], 13)
        self.assertLessEqual(preview["risk"], 250)
        self.s.quote.update(bestAsk=140, bestBid=139.75)
        self.client.price = 140
        self.s.execute(self.request("add", maxQty=20, refillVersion=preview["refillVersion"]))
        self.assertEqual(self.s.state()["position"]["qty"], 6)
        self.assertEqual(self.s.current()["addition"]["filledQty"], 1)

    def test_refill_r_tp_three_brackets_and_rejected_retry(self):
        self.half_r()
        self.add()
        self.s.execute(self.request("amend", level="stop", price=99))
        self.s.execute(self.request("reduce", size=1))
        self.s.quote.update(bestAsk=101.25, bestBid=101)
        self.client.price = 101.25
        original = self.client.call

        def reject(path, body, mutation=False):
            if path == "Order/place":
                raise BrokerError("rejected")
            return original(path, body, mutation)

        self.client.call = reject
        with self.assertRaisesRegex(BrokerError, "rejected"):
            self.add()
        self.client.call = original
        self.add()
        p = self.s.current()
        pos = self.s.state()["position"]
        self.assertEqual(len(self.s.active_pairs(p)), 3)
        self.assertEqual(pos["target"], d.r_target(pos["entry"], 99, 1, 1, 0.25))
        self.assertEqual(pos["qty"], pos["slQty"])
        self.assertEqual(pos["qty"], pos["tpQty"])
        self.s.execute(self.limit_request(101.5))
        self.assertEqual(len(self.s.state()["position"]["targets"]), 2)
        self.assertFalse(self.s.state()["position"]["addition"]["qty"])
        self.s.execute(self.limit_request(pos["target"], restore=True))
        self.assertEqual(len(self.s.state()["position"]["targets"]), 1)

    def test_add_budget_contract_multiplier_quote_and_max_size_gates(self):
        self.half()
        p = self.s.current()
        pos = self.s.position(p)
        # MES risk uses $5/point, not NQ's or MNQ's multiplier.
        mes = dict(self.s.contract, name="MESH7", tickValue=1.25)
        self.assertEqual(d.addition_size(mes, self.s.quote, dict(pos, qty=1))["qty"], 1)
        self.s.quote.update(bestAsk=109.75, bestBid=109.5)
        self.assertEqual(self.s.position(p)["addition"]["qty"], 1)
        self.s.quote.update(bestAsk=110, bestBid=109.75)
        with self.assertRaises(BrokerError):
            self.add()
        self.s.quote.update(bestAsk=100.25, bestBid=100)
        self.s.quote_at = 0
        with self.assertRaises(BrokerError):
            self.add()
        self.s.quote_at = d.time.time()
        for value in (None, 0, -1, True, 1.5):
            with self.assertRaises(BrokerError):
                self.s.execute(self.request("add", maxQty=value))
        # Click-time quantity is an upper bound; refreshed sizing may only lower it.
        self.s.execute(self.request("add", maxQty=1))
        self.assertEqual(self.s.position(self.s.current())["qty"], 4)

    def test_add_rechecks_budget_before_submitting(self):
        self.half()
        old = self.s.position(self.s.current())["addition"]["qty"]
        self.assertEqual(old, 3)
        self.s.quote.update(bestAsk=109.75, bestBid=109.5)
        self.client.price = 109.75
        self.s.execute(self.request("add", maxQty=old))
        self.assertEqual(self.s.current()["addition"]["filledQty"], 1)

    def test_add_recovery_after_accepted_timeout_keeps_one_submission(self):
        self.half(side=-1)
        original = self.client.call

        def timeout(path, body, mutation=False):
            result = original(path, body, mutation)
            if path == "Order/place":
                raise Uncertain("response lost after broker fill")
            return result

        self.client.call = timeout
        with self.assertRaises(Uncertain):
            self.add()
        self.assertTrue(self.s.switch_blocked())
        restored = d.Service(self.client, self.s.path, start=False)
        restored.account = self.s.account
        restored.contract = self.s.contract
        restored.from_journal = lambda p: p
        restored.sync_journal = lambda p: None
        restored.reconcile()
        restored.reconcile()
        p = restored.current()
        pos = restored.position(p)
        self.assertEqual(p["addition"]["phase"], "done")
        self.assertTrue(pos["managed"])
        self.assertEqual(pos["side"], -1)
        self.assertEqual(len([x for x in self.client.calls if x[0] == "Order/place"]), 2)
        self.assertFalse(restored.has_uncertain_action())

    def test_add_price_amend_failure_recovers_without_second_entry(self):
        self.half()
        self.client.price = 100.5
        self.client.fail = "Order/modify"
        with self.assertRaises(Uncertain):
            self.add()
        self.assertEqual(self.s.current()["addition"]["phase"], "protect")
        self.assertEqual(self.s.position(self.s.current())["addition"]["qty"], 0)
        self.client.fail = None
        self.s.reconcile()
        self.s.reconcile()
        self.assertEqual(self.s.current()["addition"]["phase"], "done")
        self.assertEqual({sl["stopPrice"] for _, sl, _ in self.s.active_pairs(self.s.current())}, {95})
        self.assertEqual(len([x for x in self.client.calls if x[0] == "Order/place"]), 2)

    def test_reduce_added_position_across_native_pairs_and_cancel_empty_pair(self):
        self.half()
        self.add()
        p = self.s.current()
        self.assertEqual(self.s.position(p)["qty"], 6)
        original = copy.deepcopy(p["pairs"])
        self.s.execute(self.request("reduce", size=4))
        p = self.s.current()
        pos = self.s.position(p)
        self.assertEqual(pos["qty"], 2)
        self.assertTrue(pos["managed"])
        self.assertEqual(len(self.s.active_pairs(p)), 1)
        for o in self.client.orders:
            if o["id"] in (original[1]["sl"], original[1]["tp"]):
                self.assertEqual(o["status"], 3)
        self.assertEqual(p["reduction"]["phase"], "done")
        self.s.execute(self.request("reduce", size=1))
        self.assertTrue(self.s.position(self.s.current())["managed"])
        self.client.exit(original[0])
        self.s.reconcile()
        with self.s.db() as c:
            closed = d.read(c, "plans", p["id"])
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(closed["entry_qty"], 6)

    def test_add_legacy_half_comes_from_order_audit_not_ticket(self):
        self.half()
        p = self.s.current()
        del p["entry_fraction"]
        p["ticket"] = {"fraction": 1}
        self.s.save(p)
        self.s.reconcile()
        self.assertEqual(self.s.current()["entry_fraction"], 0.5)
        self.assertGreater(self.s.position(self.s.current())["addition"]["qty"], 0)

    def test_protective_alerts_use_native_order_ids_and_real_fills_only(self):
        self.half()
        self.s.current()
        self.assertEqual(self.s.state()["protectionFills"], [])
        self.s.execute(self.request("reduce", size=1))
        self.assertEqual(self.s.state()["protectionFills"], [])
        pair = self.s.current()["pairs"][0]
        self.client.exit(pair)
        self.s.reconcile()
        events = self.s.state()["protectionFills"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "TP")
        self.assertEqual(events[0]["qty"], 2)
        self.assertEqual(events[0]["accountId"], 1)
        self.assertEqual(events, self.s.state()["protectionFills"])
        self.s.fills[-1]["orderId"] = pair["sl"]
        self.assertEqual(self.s.state()["protectionFills"][0]["kind"], "SL")
        self.s.fills[-1]["voided"] = True
        self.assertEqual(self.s.state()["protectionFills"], [])

    def test_add_rejection_leaves_existing_protection_and_allows_explicit_retry(self):
        self.half()
        original = self.client.call
        pair = copy.deepcopy(self.s.current()["pairs"])

        def reject(path, body, mutation=False):
            if path == "Order/place":
                raise BrokerError("rejected")
            return original(path, body, mutation)

        self.client.call = reject
        with self.assertRaisesRegex(BrokerError, "rejected"):
            self.add()
        self.assertEqual(self.s.current()["pairs"], pair)
        self.assertTrue(self.s.position(self.s.current())["managed"])
        self.assertEqual(self.s.current()["addition"]["phase"], "rejected")
        self.client.call = original
        self.add()
        self.assertEqual(self.s.current()["addition"]["phase"], "done")

    def test_r_target_tracks_actual_fill_and_initial_stop_not_preview(self):
        self.client.price = 102
        self.s.execute(self.request("open", side=1, stop=95, target=105.5, budget=40, fraction=1, targetR=1))
        p = self.s.current()
        pos = self.s.position(p)
        self.assertEqual(pos["entry"], 102)
        self.assertEqual(pos["stop"], 95)
        self.assertEqual(pos["target"], 109)
        self.assertEqual(p["entry_bracket"]["phase"], "done")
        self.assertEqual(p["entry_bracket"]["entry"], 102)
        self.s.execute(self.request("amend", level="target", price=112))
        self.s.reconcile()
        self.assertEqual(
            self.s.position(self.s.current())["target"], 112
        )  # Later management is never overwritten.
        self.assertEqual(sum(path == "Order/place" for path, _, _ in self.client.calls), 1)

    def test_short_r_target_and_fractional_average_tick_rounding(self):
        self.client.price = 99.5
        self.s.execute(self.request("open", side=-1, stop=105, target=90, budget=40, fraction=1, targetR=3))
        pos = self.s.position(self.s.current())
        self.assertEqual(pos["stop"], 105)
        self.assertEqual(pos["target"], 83)
        self.assertEqual(d.r_target(100.1, 95, 1, 1, 0.25), 105.25)
        self.assertEqual(d.r_target(100.1, 105, -1, 1, 0.25), 95)

    def test_manual_target_stays_at_chosen_price_after_slippage(self):
        self.client.price = 102
        self.open()
        pos = self.s.position(self.s.current())
        self.assertEqual(pos["stop"], 95)
        self.assertEqual(pos["target"], 110)

    def test_r_target_restart_after_lost_entry_response(self):
        original = self.client.call
        self.client.price = 101

        def timeout(path, body, mutation=False):
            result = original(path, body, mutation)
            if path == "Order/place":
                raise Uncertain("accepted but response lost")
            return result

        self.client.call = timeout
        with self.assertRaises(Uncertain):
            self.s.execute(
                self.request("open", side=1, stop=95, target=110, budget=40, fraction=1, targetR=2)
            )
        restored = d.Service(self.client, self.s.path, start=False)
        restored.account = self.s.account
        restored.contract = self.s.contract
        restored.from_journal = lambda p: p
        restored.sync_journal = lambda p: None
        restored.reconcile()
        restored.reconcile()
        pos = restored.position(restored.current())
        self.assertEqual(pos["target"], 113)
        self.assertEqual(pos["stop"], 95)
        self.assertEqual(restored.current()["entry_bracket"]["phase"], "done")
        self.assertFalse(restored.has_uncertain_action())
        self.assertEqual(sum(path == "Order/place" for path, _, _ in self.client.calls), 1)

    def test_r_target_recalculates_after_final_partial_fill(self):
        original = self.client.call

        def partial(path, body, mutation=False):
            if path != "Order/place":
                return original(path, body, mutation)
            result = original(path, dict(body, size=1), mutation)
            parent = next(o for o in self.client.orders if o["id"] == result["orderId"])
            parent.update(size=3, status=1, fillVolume=1)
            return result

        self.client.call = partial
        with self.assertRaises(Uncertain):
            self.s.execute(
                self.request("open", side=1, stop=95, target=110, budget=40, fraction=1, targetR=1)
            )
        p = self.s.current()
        self.assertEqual(p["entry_bracket"]["phase"], "protect")
        self.client.orders[0].update(status=2, fillVolume=3)
        self.client.trades.append(dict(self.client.trades[0], id=987, size=2, price=101))
        self.client.positions[0].update(size=3, averagePrice=100.75)
        for order in self.client.orders[1:]:
            order["size"] = 3
        self.s.reconcile()
        self.s.reconcile()
        pos = self.s.position(self.s.current())
        self.assertEqual(pos["target"], 106.5)
        self.assertEqual(pos["stop"], 95)
        self.assertEqual(self.s.current()["entry_bracket"]["phase"], "done")
        self.assertEqual(sum(path == "Order/place" for path, _, _ in self.client.calls), 1)

    def test_r_target_amend_transport_failure_is_reconciled(self):
        self.client.price = 102
        self.client.fail = "Order/modify"
        with self.assertRaises(Uncertain):
            self.s.execute(
                self.request("open", side=1, stop=95, target=110, budget=40, fraction=1, targetR=1)
            )
        self.assertTrue(self.s.switch_blocked())
        self.client.fail = None
        self.s.reconcile()
        self.s.reconcile()
        self.assertEqual(self.s.position(self.s.current())["target"], 109)
        self.assertFalse(self.s.has_uncertain_action())

    def test_invalid_r_multiple_is_rejected_before_order_submission(self):
        for r in (True, -1, "1", 1.5, 4, None):
            with self.assertRaises(BrokerError):
                self.s.execute(
                    self.request("open", side=1, stop=95, target=110, budget=40, fraction=1, targetR=r)
                )
        self.assertFalse(any(path == "Order/place" for path, _, _ in self.client.calls))

    def half_r(self, side=1):
        return self.s.execute(
            self.request(
                "open",
                side=side,
                stop=95 if side == 1 else 105,
                target=110 if side == 1 else 90,
                budget=80,
                fraction=0.5,
                targetR=1,
            )
        )

    def test_r_add_retargets_all_native_pairs_using_new_average_and_current_stop(self):
        self.half_r()
        ident = self.s.current()["id"]
        self.s.execute(self.request("amend", level="stop", price=98))
        self.s.quote.update(bestAsk=102.25, bestBid=102)
        self.client.price = 102.25
        self.add()
        p = self.s.current()
        pos = self.s.position(p)
        self.assertEqual(p["id"], ident)
        self.assertEqual(pos["qty"], 8)
        self.assertEqual(pos["entry"], 101.5)
        self.assertEqual({tp["limitPrice"] for _, _, tp in self.s.active_pairs(p)}, {105})
        self.assertEqual({sl["stopPrice"] for _, sl, _ in self.s.active_pairs(p)}, {98})
        self.assertTrue(pos["managed"])
        self.assertEqual(p["addition"]["multiple"], 1)
        self.s.execute(self.request("amend", level="stop", price=99))
        self.s.reconcile()
        self.assertEqual(self.s.position(self.s.current())["target"], 105)

    def test_short_r_add_uses_weighted_average_and_outward_tick(self):
        self.half_r(side=-1)
        self.s.execute(self.request("amend", level="stop", price=102))
        self.s.quote.update(bestBid=98, bestAsk=98.25)
        self.client.price = 98
        self.add()
        p = self.s.current()
        pos = self.s.position(p)
        self.assertEqual(pos["qty"], 9)
        self.assertAlmostEqual(pos["entry"], 98 + 2 / 3)
        self.assertEqual({tp["limitPrice"] for _, _, tp in self.s.active_pairs(p)}, {95.25})
        self.assertTrue(pos["managed"])

    def test_manual_tp_override_disables_r_retarget_on_add(self):
        self.half_r()
        self.s.execute(self.request("amend", level="target", price=111))
        self.assertEqual(self.s.current()["target_r"], 0)
        self.s.quote.update(bestAsk=102.25, bestBid=102)
        self.client.price = 102.25
        self.add()
        self.assertEqual({tp["limitPrice"] for _, _, tp in self.s.active_pairs(self.s.current())}, {111})
        self.assertEqual(self.s.current()["addition"]["multiple"], 0)

    def test_external_manual_tp_override_is_respected_on_add(self):
        self.half_r()
        for o in self.client.orders:
            if o["type"] == 1:
                o["limitPrice"] = 111
        self.s.reconcile()
        self.add()
        self.assertEqual(self.s.current()["addition"]["multiple"], 0)
        self.assertEqual({tp["limitPrice"] for _, _, tp in self.s.active_pairs(self.s.current())}, {111})

    def test_r_add_recovers_new_target_after_response_loss_and_slippage(self):
        self.half_r()
        self.s.quote.update(bestAsk=102.25, bestBid=102)
        self.client.price = 103
        original = self.client.call

        def timeout(path, body, mutation=False):
            result = original(path, body, mutation)
            if path == "Order/place":
                raise Uncertain("response lost")
            return result

        self.client.call = timeout
        with self.assertRaises(Uncertain):
            self.add()
        restored = d.Service(self.client, self.s.path, start=False)
        restored.account = self.s.account
        restored.contract = self.s.contract
        restored.from_journal = lambda p: p
        restored.sync_journal = lambda p: None
        restored.reconcile()
        restored.reconcile()
        p = restored.current()
        pos = restored.position(p)
        expected = d.r_target(pos["entry"], 95, 1, 1, 0.25)
        self.assertEqual({tp["limitPrice"] for _, _, tp in restored.active_pairs(p)}, {expected})
        self.assertEqual(p["addition"]["phase"], "done")
        self.assertTrue(pos["managed"])
        self.assertEqual(sum(path == "Order/place" for path, _, _ in self.client.calls), 2)

    def test_r_add_amend_failure_blocks_until_all_targets_match(self):
        self.half_r()
        self.s.quote.update(bestAsk=102.25, bestBid=102)
        self.client.price = 102.25
        self.client.fail = "Order/modify"
        with self.assertRaises(Uncertain):
            self.add()
        self.assertEqual(self.s.current()["addition"]["phase"], "protect")
        self.assertTrue(self.s.switch_blocked())
        self.client.fail = None
        self.s.reconcile()
        self.s.reconcile()
        p = self.s.current()
        self.assertEqual(p["addition"]["phase"], "done")
        self.assertEqual(len({tp["limitPrice"] for _, _, tp in self.s.active_pairs(p)}), 1)

    def test_risk_and_grade_gates(self):
        self.assertEqual(d.sizing(self.s.contract, self.s.quote, 1, 95, 40)["qty"], 3)
        with self.assertRaises(BrokerError):
            d.sizing(self.s.contract, self.s.quote, 1, 95, 1)
        p = self.s.current()
        p["grade"] = "C"
        self.s.save(p)
        with self.assertRaises(BrokerError):
            self.open()
        self.assertFalse(any(x[0] == "Order/place" for x in self.client.calls))

    def test_reduce_short_after_limit_exit_lost_plan_job_recovers_once(self):
        self.check_limit_then_market("MNQ", -1, 40)

    def test_reduce_long_after_limit_exit_mnq(self):
        self.check_limit_then_market("MNQ", 1, 40)

    def test_reduce_long_after_limit_exit_mes(self):
        self.check_limit_then_market("MES", 1, 96)

    def test_reduce_short_after_limit_exit_mes(self):
        self.check_limit_then_market("MES", -1, 96)

    def check_limit_then_market(self, symbol, side, budget):
        # First one-lot take-profit fills. A subsequent market close leaves one lot.
        contract = self.s.contract
        setup = self.s.current()
        contract.update(id=symbol.lower(), name=symbol + "H7", tickValue=1.25 if symbol == "MES" else 0.5)
        setup.update(contractId=contract["id"], symbol=symbol)
        self.s.select_plan(setup)
        stop, target, partial = (105, 90, 96) if side < 0 else (95, 110, 104)
        self.s.execute(self.request("open", side=side, stop=stop, target=target, budget=budget, fraction=0.5))
        self.s.execute(self.request("add", maxQty=2))
        p = self.s.current()
        self.assertEqual([x["qty"] for x in self.s.position(p)["limitChoices"]], [1, 2])
        self.s.execute(self.limit_request(partial))
        self.client.exit(p["pairs"][0], price=partial)
        self.s.reconcile()
        before = self.s.current()
        self.assertEqual(self.s.position(before)["qty"], 2)
        self.client.calls.clear()
        original = self.client.call

        def lose_job(path, body, mutation=False):
            res = original(path, body, mutation)
            if path == "Position/partialCloseContract":
                # Simulate a stale whole-plan write and a lost response.
                self.s.save(before)
                raise Uncertain("response lost")
            return res

        self.client.call = lose_job
        req = self.request("reduce", size=1)
        with self.assertRaises(Uncertain):
            self.s.execute(req)
        self.s.reconcile()
        self.s.reconcile()
        pos = self.s.state()["position"]
        self.assertEqual((pos["qty"], pos["slQty"], pos["tpQty"]), (1, 1, 1))
        self.assertTrue(pos["managed"])
        self.assertEqual((pos["stop"], pos["target"]), (stop, target))
        self.assertFalse(self.s.has_uncertain_action())
        self.s.execute(req)
        self.assertEqual(sum(x[0] == "Position/partialCloseContract" for x in self.client.calls), 1)
        legs = p["pairs"][1]
        self.assertEqual(
            {(b["orderId"], b["size"]) for path, b, m in self.client.calls if path == "Order/modify"},
            {(legs["sl"], 1), (legs["tp"], 1)},
        )
        self.assertFalse(any(path in ("Order/place", "Order/cancel") for path, _, _ in self.client.calls))
        self.assertEqual(sum(e["kind"] == "减仓" for e in self.s.current()["events"]), 1)

    def test_reduce_excludes_background_reconciliation_during_mutation(self):
        from concurrent.futures import ThreadPoolExecutor

        self.open()
        original = self.client.call

        def probe():
            if not self.s.reconcile_lock.acquire(blocking=False):
                return False
            self.s.reconcile_lock.release()
            return True

        def check(path, body, mutation=False):
            if mutation:
                with ThreadPoolExecutor(1) as pool:
                    self.assertFalse(pool.submit(probe).result(timeout=2))
            return original(path, body, mutation)

        self.client.call = check
        self.s.execute(self.request("reduce", size=1))
        self.assertEqual(self.s.current()["reduction"]["phase"], "done")

    def test_reduce_does_not_cancel_on_transient_empty_position(self):
        self.open()
        original = self.client.call

        def delayed(path, body, mutation=False):
            result = original(path, body, mutation)
            if path == "Position/partialCloseContract":
                raise Uncertain("response lost")
            if path == "Position/searchOpen" and self.client.positions[0]["size"] == 2:
                return {"positions": []}
            return result

        self.client.call = delayed
        with self.assertRaises(Uncertain):
            self.s.execute(self.request("reduce"))
        self.s.reconcile()
        self.assertFalse(any(x[0] == "Order/cancel" for x in self.client.calls))
        self.client.call = original
        self.s.reconcile()
        self.s.reconcile()
        self.assertEqual(self.s.current()["reduction"]["phase"], "done")

    def test_oversized_orders_visible_and_not_managed(self):
        self.open()
        self.client.positions[0]["size"] = 1
        self.s.reconcile()
        pos = self.s.state()["position"]
        self.assertEqual((pos["qty"], pos["slQty"], pos["tpQty"]), (1, 3, 3))
        self.assertFalse(pos["managed"])
        self.assertFalse(pos["canReduceOne"])
        with self.assertRaises(BrokerError):
            self.s.execute(self.request("reduce"))

    def test_reduce_batch_preserves_native_pair_prices_and_updates_quantity(self):
        self.open()
        p = self.s.current()
        pair = copy.deepcopy(p["pairs"][0])
        before = {o["id"]: copy.deepcopy(o) for o in self.s.orders}
        self.s.execute(self.request("reduce"))
        p = self.s.current()
        pos = self.s.state()["position"]
        self.assertEqual(pos["qty"], 2)
        self.assertTrue(pos["managed"])
        self.assertEqual(p["pairs"][0], pair)
        for order in self.s.orders:
            self.assertEqual(order["size"], 2)
            self.assertEqual(order.get("stopPrice"), before[order["id"]].get("stopPrice"))
            self.assertEqual(order.get("limitPrice"), before[order["id"]].get("limitPrice"))
        self.assertEqual(p["reduction"]["phase"], "done")
        self.assertEqual(len([e for e in p["events"] if e["kind"] == "减仓"]), 1)
        self.assertEqual(len([x for x in self.client.calls if x[0] == "Position/partialCloseContract"]), 1)

    def test_reduce_timeout_recovers_without_resending_market_order(self):
        self.open()
        original = self.client.call

        def timeout(path, body, mutation=False):
            result = original(path, body, mutation)
            if path == "Position/partialCloseContract":
                raise Uncertain("timeout after fill")
            return result

        self.client.call = timeout
        with self.assertRaises(Uncertain):
            self.s.execute(self.request("reduce"))
        self.s.reconcile()
        self.s.reconcile()
        self.assertEqual(self.s.current()["reduction"]["phase"], "done")
        self.assertTrue(self.s.state()["position"]["managed"])
        self.assertEqual(len([x for x in self.client.calls if x[0] == "Position/partialCloseContract"]), 1)

    def test_reduce_multiple_and_reject_full_or_invalid_quantity(self):
        self.open()
        for size in (0, -1, 3, 4, 1.5, True):
            with self.assertRaises(BrokerError):
                self.s.execute(self.request("reduce", size=size))
        self.assertFalse(any(x[0] == "Position/partialCloseContract" for x in self.client.calls))
        self.s.execute(self.request("reduce", size=2))
        pos = self.s.position(self.s.current())
        self.assertEqual(pos["qty"], 1)
        self.assertTrue(pos["managed"])
        self.assertEqual(self.s.current()["events"][-1]["qty"], 2)

    def test_other_contract_can_open_and_closed_trade_syncs_offscreen(self):
        self.account_fixture()
        nq = copy.deepcopy(self.s.contract)
        mes = dict(id="mes", name="MESH7", tickSize=0.25, tickValue=1.25, activeContract=True)
        self.s.contracts = [nq, mes]
        self.open()
        first = self.s.current()
        self.s.execute(self.request("select", contractId="mes"))
        second = self.s.current()
        self.assertEqual(second["symbol"], "MES")
        self.assertNotEqual(first["id"], second["id"])
        second.update(images=first["images"], grade="B", entry_emotions=["平静"], entry_confidence="有信心")
        self.s.save(second)
        self.s.quote = dict(bestBid=100, bestAsk=100.25, timestamp=d.stamp())
        self.s.quote_at = d.time.time()
        self.open()
        self.assertEqual(len(self.client.positions), 2)
        self.assertEqual(self.s.position(self.s.current())["symbol"], "MES")
        self.client.exit(first["pairs"][0])
        self.s.reconcile()
        with self.s.db() as c:
            self.assertEqual(d.read(c, "plans", first["id"])["status"], "closed")
        self.assertEqual(self.s.current()["id"], second["id"])
        self.assertEqual(self.s.current()["status"], "execution")
        self.s.execute(self.request("select", contractId="mnq"))
        self.assertEqual(self.s.current()["status"], "plan")
        self.s.execute(self.request("select", contractId="mes"))
        self.assertEqual(self.s.current()["id"], second["id"])
        self.assertTrue(self.s.position(self.s.current())["managed"])

    def test_reduce_resize_failure_remains_pending_and_recovers(self):
        self.open()
        self.client.fail = "Order/modify"
        with self.assertRaises(Uncertain):
            self.s.execute(self.request("reduce"))
        self.assertEqual(self.s.current()["reduction"]["phase"], "resize")
        self.assertFalse(self.s.state()["position"]["canReduceOne"])
        self.client.fail = None
        self.s.reconcile()
        self.s.reconcile()
        self.assertEqual(self.s.current()["reduction"]["phase"], "done")
        self.assertTrue(self.s.state()["position"]["managed"])
        self.assertEqual(len([x for x in self.client.calls if x[0] == "Position/partialCloseContract"]), 1)

    def test_reduction_recovers_after_restart_and_preserves_short_protection(self):
        self.s.execute(self.request("open", side=-1, stop=105, target=90, budget=80, fraction=1))
        original = self.client.call

        def timeout(path, body, mutation=False):
            result = original(path, body, mutation)
            if path == "Position/partialCloseContract":
                raise Uncertain("response lost")
            return result

        self.client.call = timeout
        with self.assertRaises(Uncertain):
            self.s.execute(self.request("reduce", size=2))
        restored = d.Service(self.client, self.s.path, start=False)
        restored.account = self.s.account
        restored.contract = self.s.contract
        restored.from_journal = lambda p: p
        restored.sync_journal = lambda p: None
        restored.reconcile()
        restored.reconcile()
        pos = restored.position(restored.current())
        self.assertTrue(pos["managed"])
        self.assertEqual(pos["side"], -1)
        self.assertEqual(restored.current()["reduction"]["phase"], "done")
        self.assertEqual(pos["qty"], 4)
        self.assertEqual(len([x for x in self.client.calls if x[0] == "Position/partialCloseContract"]), 1)

    def test_reconnect_keeps_previous_account_when_practice_account_appears(self):
        self.open()
        accounts = [dict(id=2, canTrade=True, isVisible=True), dict(id=1, canTrade=True, isVisible=True)]
        self.assertEqual(self.s.choose_account(accounts)["id"], 1)
        accounts[1]["canTrade"] = False
        with self.assertRaisesRegex(BrokerError, "未切换"):
            self.s.choose_account(accounts)

    def account_fixture(self):
        import threading

        original = self.client.call
        accounts = [
            dict(id=1, name="Account A", canTrade=True, simulated=True),
            dict(id=2, name="Practice", canTrade=True, simulated=True),
        ]

        def call(path, body, mutation=False):
            if path == "Account/search":
                return dict(accounts=copy.deepcopy(accounts))
            if path == "Contract/available":
                return dict(contracts=[dict(self.s.contract, activeContract=True)])
            if path == "History/retrieveBars":
                return dict(bars=[])
            if body.get("accountId") == 2 and path in (
                "Position/searchOpen",
                "Order/searchOpen",
                "Order/search",
                "Trade/search",
            ):
                return {
                    (
                        "positions"
                        if path.startswith("Position")
                        else "trades"
                        if path.startswith("Trade")
                        else "orders"
                    ): []
                }
            return original(path, body, mutation)

        self.client.call = call
        self.hub_patch = patch.object(
            d, "Hub", side_effect=lambda *a, **kw: SimpleNamespace(stop=threading.Event(), connected=True)
        )
        self.hub_patch.start()
        self.addCleanup(self.hub_patch.stop)
        return accounts

    def test_account_switch_isolates_plan_and_restores_it_without_broker_mutations(self):
        self.account_fixture()
        old = self.s.current()
        self.s.fills = [dict(id=999)]
        stale = self.request("open", side=1, stop=95, target=110, budget=40, fraction=1)
        self.s.execute(self.request("select_account", targetAccountId=2))
        new = self.s.current()
        self.assertEqual(new["accountId"], 2)
        self.assertNotEqual(new["id"], old["id"])
        self.assertEqual(new["images"], [])
        self.assertEqual(self.s.fills, [])
        self.assertEqual(self.s.state()["account"]["id"], 2)
        self.assertEqual(len(self.s.state()["accounts"]), 2)
        with self.assertRaisesRegex(BrokerError, "账户已切换"):
            self.s.execute(stale)
        self.s.execute(self.request("select_account", targetAccountId=1))
        restored = self.s.current()
        self.assertEqual(restored["id"], old["id"])
        self.assertEqual(restored["images"], old["images"])
        with self.s.db() as c:
            self.assertEqual(d.read(c, "state", "account"), 1)
        self.assertFalse(any(mutation for _, _, mutation in self.client.calls))

    def test_account_switch_with_position_keeps_background_reconciliation(self):
        accounts = self.account_fixture()
        self.open()
        old = self.s.current()
        self.s.execute(self.request("select_account", targetAccountId=2))
        new = self.s.current()
        self.assertEqual(self.s.account["id"], 2)
        self.assertNotEqual(new["id"], old["id"])
        self.assertEqual(len(self.client.positions), 1)
        self.client.exit(old["pairs"][0])
        with patch.object(d.Service, "sync_journal"):
            self.s.sync_background_accounts()
        with self.s.db() as c:
            self.assertEqual(d.read(c, "plans", old["id"])["status"], "closed")
            self.assertEqual(d.read(c, "state", "active"), new["id"])
        self.assertEqual(self.s.current()["id"], new["id"])
        self.s.execute(self.request("select_account", targetAccountId=1))
        self.assertEqual(self.s.current()["status"], "plan")
        accounts[1]["canTrade"] = False
        with self.assertRaisesRegex(BrokerError, "不可交易"):
            self.s.execute(self.request("select_account", targetAccountId=2))

    def test_account_switch_blocks_unresolved_reduction(self):
        self.account_fixture()
        self.open()
        p = self.s.current()
        p["reduction"] = {"phase": "blocked"}
        self.s.save(p)
        with self.assertRaisesRegex(BrokerError, "不能切换"):
            self.s.execute(self.request("select_account", targetAccountId=2))

    def test_account_switch_filters_closed_trades_and_preserves_all_journal_records(self):
        self.account_fixture()
        self.open()
        p = self.s.current()
        self.client.exit(p["pairs"][0])
        self.s.reconcile()
        self.assertEqual(len(self.s.state()["trades"]), 1)
        self.s.execute(self.request("select_account", targetAccountId=2))
        self.assertEqual(self.s.state()["trades"], [])
        with patch.object(d, "PATH", self.s.path):
            self.assertEqual(len(d.records()), 1)
        self.s.execute(self.request("select_account", targetAccountId=1))
        self.assertEqual(len(self.s.state()["trades"]), 1)

    def test_scratch_is_terminal_and_resets_current_plan(self):
        old = self.s.current()
        request = self.request("scratch")
        result = self.s.execute(request)
        new = self.s.current()
        self.assertNotEqual(new["id"], old["id"])
        self.assertEqual(new["status"], "plan")
        self.assertEqual(new["images"], [])
        self.assertEqual(new["grade"], "")
        with self.s.db() as c:
            self.assertEqual(d.read(c, "plans", old["id"])["status"], "scratch")
        self.assertEqual(self.s.execute(request), result)
        self.assertEqual(self.s.current()["id"], new["id"])
        with self.assertRaises(BrokerError):
            self.s.save_plan(dict(old, status="plan"))
        with patch.object(d, "PATH", self.s.path):
            self.assertEqual(d.trade_journal.review_entries([dict(id=old["id"], profitable=True)]), [])
        self.assertFalse(any(x[0] == "Order/place" for x in self.client.calls))

    def test_cannot_scratch_an_executed_plan(self):
        self.open()
        ident = self.s.current()["id"]
        with self.assertRaises(BrokerError):
            self.s.execute(self.request("scratch"))
        self.assertEqual(self.s.current()["id"], ident)

    def test_one_order_for_full_size_with_native_brackets(self):
        self.open()
        p = self.s.current()
        sent = [body for path, body, _ in self.client.calls if path == "Order/place"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["size"], 3)
        self.assertEqual(p["entry_qty"], 3)
        self.assertEqual(len(p["pairs"]), 1)
        pos = self.s.position(p)
        self.assertTrue(pos["managed"])
        self.assertEqual(pos["targets"][0]["qty"], 3)
        self.assertFalse(pos["canSplit"])
        self.assertTrue(pos["canReduceOne"])
        mutations = len([c for c in self.client.calls if c[2]])
        for action in ("split",):
            with self.assertRaises(BrokerError):
                self.s.execute(self.request(action))
        self.assertEqual(len([c for c in self.client.calls if c[2]]), mutations)
        self.s.execute(self.request("amend", level="target", price=115))
        changed = [x for x in self.client.calls if x[0] == "Order/modify" and x[1].get("limitPrice") == 115]
        self.assertEqual(len(changed), 1)

    def test_preflight_reads_overlap_and_no_fixed_entry_delay(self):
        import threading

        barrier = threading.Barrier(5)
        original = self.client.call
        seen = set()
        lock = threading.Lock()
        endpoints = {
            "Position/searchOpen",
            "Order/searchOpen",
            "Trade/search",
            "Order/search",
            "Account/search",
        }

        def parallel(path, body, mutation=False):
            with lock:
                first = path in endpoints and path not in seen
                if first:
                    seen.add(path)
            if first:
                barrier.wait(timeout=2)
            return original(path, body, mutation)

        self.client.call = parallel
        self.open()
        self.assertEqual(seen, endpoints)
        self.assertEqual(sum(path == "Account/search" for path, _, _ in self.client.calls), 1)
        d.time.sleep.assert_not_called()

    def test_actual_risk_records_stop_changes_remaining_quantity_and_flat(self):
        self.open()
        p = self.s.current()
        ident = p["id"]
        self.assertEqual(p["actualRisk"], 31.5)
        self.assertEqual(p["maxActualRisk"], 31.5)
        count = len(p["risk_history"])
        self.s.reconcile()
        self.assertEqual(len(self.s.current()["risk_history"]), count)
        self.s.execute(self.request("amend", level="stop", price=97))
        self.assertEqual(self.s.current()["actualRisk"], 19.5)
        self.client.exit(p["pairs"][0], qty=1)
        self.s.reconcile()
        self.assertEqual(self.s.current()["actualRisk"], 13)
        self.client.exit(p["pairs"][0])
        self.s.reconcile()
        with self.s.db() as c:
            closed = d.read(c, "plans", ident)
        self.assertEqual(closed["actualRisk"], 0)
        self.assertEqual(closed["maxActualRisk"], 31.5)
        with patch.object(d, "PATH", self.s.path):
            trace = d.journal_details([ident])[ident]
        self.assertEqual(trace["max_actual_risk"], 31.5)
        self.assertEqual(trace["risk_history"][-1]["qty"], 0)

    def test_risk_never_reports_zero_for_missing_protection(self):
        self.open()
        p = self.s.current()
        pos = self.client.positions[0]
        orders = copy.deepcopy(self.s.orders)
        stop = next(o for o in orders if o["type"] == 4)
        stop["stopPrice"] = 101
        self.assertEqual(d.risk_snapshot(p, pos, orders)["amount"], 0)
        stop["size"] = 2
        self.assertIsNone(d.risk_snapshot(p, pos, orders)["amount"])
        self.assertIsNone(d.risk_snapshot(p, pos, [])["amount"])
        p["side"] = -1
        pos = dict(pos, type=2, averagePrice=100)
        stop.update(size=3, side=0, stopPrice=105)
        self.assertEqual(d.risk_snapshot(p, pos, orders)["amount"], 30)

    def test_close_then_new_plan_only_from_fills(self):
        self.open()
        p = self.s.current()
        original = p["id"]
        self.client.exit(p["pairs"][0], qty=1)
        self.s.reconcile()
        self.assertEqual(self.s.current()["id"], original)
        self.assertEqual(self.s.position(self.s.current())["qty"], 2)
        self.client.exit(p["pairs"][0])
        self.s.reconcile()
        self.assertNotEqual(self.s.current()["id"], original)
        with self.s.db() as c:
            closed = d.read(c, "plans", original)
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(closed["net"], 55.5)
        self.assertEqual(closed["snapshot"]["entry_confidence"], "有信心")

    def test_duplicate_request_does_not_place_again(self):
        b = self.request("open", side=1, stop=95, target=110, budget=40, fraction=1)
        first = self.s.execute(b)
        second = self.s.execute(b)
        self.assertEqual(first, second)
        self.assertEqual(sum(x[0] == "Order/place" for x in self.client.calls), 1)

    def test_timeout_never_retries_entry(self):
        self.client.fail = "Order/place"
        b = self.request("open", side=1, stop=95, target=110, budget=40, fraction=1)
        with self.assertRaises(Uncertain):
            self.s.execute(b)
        self.assertEqual(self.s.current()["status"], "uncertain")
        with self.assertRaises(BrokerError):
            self.s.execute(b)
        self.assertEqual(sum(x[0] == "Order/place" for x in self.client.calls), 1)

    def test_accepted_timeout_recovers_native_brackets_without_resubmission(self):
        original = self.client.call

        def lost_response(path, body, mutation=False):
            result = original(path, body, mutation)
            if path == "Order/place":
                raise Uncertain("response lost after acceptance")
            return result

        self.client.call = lost_response
        with self.assertRaises(Uncertain):
            self.open()
        self.s.reconcile()
        p = self.s.current()
        self.assertEqual(p["entry_qty"], 3)
        self.assertEqual(len(p["pairs"]), 1)
        self.assertTrue(self.s.position(p)["managed"])
        self.assertEqual(sum(x[0] == "Order/place" for x in self.client.calls), 1)

    def test_partial_fill_never_submits_remaining_quantity_again(self):
        original = self.client.call
        requested = []

        def partial(path, body, mutation=False):
            if path != "Order/place":
                return original(path, body, mutation)
            requested.append(body["size"])
            result = original(path, dict(body, size=1), mutation)
            parent = next(o for o in self.client.orders if o["id"] == result["orderId"])
            parent.update(size=3, status=1, fillVolume=1)
            return result

        self.client.call = partial
        self.open()
        p = self.s.current()
        self.assertEqual(requested, [3])
        self.assertEqual(p["entry_qty"], 1)
        self.assertEqual(self.s.position(p)["qty"], 1)
        self.assertFalse(self.s.position(p)["managed"])

    def test_signed_offsets_for_both_directions_and_reported_183_ticks(self):
        short = d.bracket_orders(100, 105, 54.25, 0.25, -1)
        self.assertEqual(short["takeProfitBracket"]["ticks"], -183)
        self.assertEqual(short["stopLossBracket"]["ticks"], 20)
        long = d.bracket_orders(100, 95, 145.75, 0.25, 1)
        self.assertEqual(long["takeProfitBracket"]["ticks"], 183)
        self.assertEqual(long["stopLossBracket"]["ticks"], -20)
        for side, stop, target in [(1, 105, 110), (-1, 105, 110), (1, 95, 100)]:
            with self.assertRaises(BrokerError):
                d.bracket_orders(100, stop, target, 0.25, side)

    def test_short_entry_payload_and_readback(self):
        self.s.execute(self.request("open", side=-1, stop=105, target=90, budget=40, fraction=1))
        sent = [b for path, b, _ in self.client.calls if path == "Order/place"]
        self.assertEqual(len(sent), 1)
        for b in sent:
            self.assertEqual(b["side"], 1)
            self.assertEqual(b["stopLossBracket"]["ticks"], 20)
            self.assertEqual(b["takeProfitBracket"]["ticks"], -40)
        p = self.s.position(self.s.current())
        self.assertEqual(p["side"], -1)
        self.assertEqual(p["stop"], 105)
        self.assertEqual(p["targets"][0]["price"], 90)

    def test_confirmed_rejection_restores_same_plan_with_new_submission_tag(self):
        original = self.client.call
        tags = []

        def reject_once(path, body, mutation=False):
            if path == "Order/place" and not tags:
                tags.append(body["customTag"])
                self.client.orders.append(
                    dict(
                        id=99,
                        contractId="mnq",
                        side=body["side"],
                        size=1,
                        type=2,
                        status=5,
                        customTag=body["customTag"],
                        creationTimestamp=d.stamp(),
                    )
                )
                raise BrokerError("signed ticks rejected")
            return original(path, body, mutation)

        self.client.call = reject_once
        ident = self.s.current()["id"]
        with self.assertRaises(BrokerError):
            self.open()
        self.s.reconcile()
        p = self.s.current()
        self.assertEqual(p["id"], ident)
        self.assertEqual(p["status"], "plan")
        self.assertEqual(p["grade"], "B")
        self.assertEqual(len(p["rejected_attempts"]), 1)
        self.open()
        self.assertEqual(self.s.current()["entry_qty"], 3)
        self.assertNotIn(
            tags[0], [b["customTag"] for path, b, _ in self.client.calls if path == "Order/place"]
        )

    def test_stale_quote_blocks_entry(self):
        self.s.quote_at -= 10
        with self.assertRaises(BrokerError):
            self.open()
        self.assertFalse(any(x[0] == "Order/place" for x in self.client.calls))

    def test_restart_preserves_plan_and_pairs(self):
        self.open()
        old = self.s.current()
        new = d.Service(self.client, self.s.path, start=False)
        self.assertEqual(new.current(), old)

    def test_no_new_plan_with_open_position(self):
        self.open()
        with self.assertRaises(BrokerError):
            self.s.execute(self.request("new"))

    def test_rejected_native_bracket_never_falls_back(self):
        original = self.client.call

        def reject(path, body, mutation=False):
            if path == "Order/place":
                raise BrokerError("bracket rejected")
            return original(path, body, mutation)

        self.client.call = reject
        with self.assertRaises(BrokerError):
            self.open()
        self.assertEqual(self.s.current()["status"], "rejected")


class UnifiedJournalTest(unittest.TestCase):
    request = DeskTest.request
    open = DeskTest.open

    def setUp(self):
        DeskTest.setUp(self)
        self.patches[0].stop()
        self.patches[1].stop()
        self.data_patch = patch.object(d.journal_app, "DATA", Path(self.temp.name) / "journal")
        self.data_patch.start()
        self.path_patch = patch.object(d, "PATH", self.s.path)
        self.path_patch.start()
        self.broker_patch = patch("journal_broker.records", side_effect=d.records)
        self.broker_patch.start()

    def tearDown(self):
        self.broker_patch.stop()
        self.path_patch.stop()
        self.data_patch.stop()
        DeskTest.tearDown(self)

    def test_external_trade_keeps_journal_without_creating_a_broker_fill(self):
        import base64, io
        from PIL import Image
        import journal_broker as broker

        image = io.BytesIO()
        Image.new("RGB", (8, 8), "green").save(image, format="PNG")
        saved = self.s.save_plan(
            dict(
                self.s.current(),
                images=[
                    dict(
                        url="data:image/png;base64," + base64.b64encode(image.getvalue()).decode(),
                        caption="回踩后入场",
                    )
                ],
            )
        )
        entry = self.s.journal(saved["id"])
        self.assertEqual(broker.snapshot(entry["day"])["journals"], [])
        self.assertEqual(d.trade_journal.snapshot()["total"], 0)
        with self.assertRaises(BrokerError):
            self.s.execute(self.request("record_external", version=saved["version"] - 1))
        self.assertEqual(self.s.current()["id"], saved["id"])
        request = self.request("record_external", version=saved["version"])
        result = self.s.execute(request)
        self.assertEqual(result, dict(day=entry["day"], journalId=saved["id"]))
        new_plan = self.s.current()
        self.assertNotEqual(new_plan["id"], saved["id"])
        self.assertEqual(new_plan["status"], "plan")
        self.assertEqual(new_plan["images"], [])
        self.assertEqual(self.s.execute(request), result)
        self.assertEqual(self.s.current()["id"], new_plan["id"])
        self.assertEqual(self.client.calls, [])
        self.assertEqual(d.records(), [])
        self.assertEqual(self.s.journal(saved["id"]), entry)
        reviewed = d.trade_journal.snapshot()["entries"]
        self.assertEqual([r["id"] for r in reviewed], [entry["id"]])
        self.assertIsNone(reviewed[0]["profitable"])
        self.assertEqual(broker.snapshot(entry["day"])["journals"][0]["id"], entry["id"])
        manual = d.trade_journal.save(dict(entry, realized_r=1.25))["entry"]
        self.assertTrue(manual["profitable"])
        trade = dict(
            id="csv:one",
            account="external",
            day=entry["day"],
            symbol="MNQZ6",
            product="MNQ",
            side="Long",
            quantity=2,
            entry=25000,
            exit=25050,
            entry_ms=1797346800000,
            exit_ms=1797347400000,
            gross=200,
            net=196,
            state="closed",
            fill_keys=["one"],
        )
        with patch.object(broker, "records", return_value=[trade]):
            linked = d.trade_journal.save(dict(manual, broker_links=[dict(id="csv:one")]))["entry"]
            self.assertEqual(linked["images"], entry["images"])
            self.assertEqual(broker.snapshot(entry["day"])["trades"][0]["journal_ids"], [entry["id"]])
            self.assertEqual(d.trade_journal.snapshot()["total"], 1)

    def test_external_handoff_rebases_old_unfilled_plan(self):
        saved = self.s.save_plan(dict(self.s.current(), images=[], notes="setup"))
        old = self.s.journal(saved["id"])
        stale = d.trade_journal.save(dict(old, day="2026-12-15", time="21:45"))["entry"]
        with patch.object(d, "stamp", return_value="2026-12-21T03:13:40+00:00"):
            result = self.s.execute(self.request("record_external", version=stale["version"]))
        self.assertEqual(result["day"], "2026-12-21")
        entry = self.s.journal(saved["id"])
        self.assertEqual((entry["day"], entry["time"], entry["notes"]), ("2026-12-21", "22:13", "setup"))
        self.assertEqual(self.client.calls, [])

    def test_external_handoff_rejects_desk_execution(self):
        self.open()
        with self.assertRaises(BrokerError):
            self.s.execute(self.request("record_external", version=0))
        self.assertEqual(self.s.current()["status"], "execution")

    def test_shared_record_is_editable_without_rewriting_entry(self):
        import base64, io
        from PIL import Image

        image = io.BytesIO()
        Image.new("RGB", (8, 8), "green").save(image, format="PNG")
        p = self.s.current()
        saved = self.s.save_plan(
            dict(
                p,
                images=[
                    dict(
                        url="data:image/png;base64," + base64.b64encode(image.getvalue()).decode(),
                        caption="回踩后入场",
                    )
                ],
            )
        )
        self.assertTrue(saved["in_system"])
        self.assertEqual(saved["entry_emotions"], ["平静"])
        self.assertEqual(saved["entry_confidence"], "有信心")
        self.assertEqual(d.trade_journal.snapshot()["total"], 0)
        self.open()
        active = self.s.current()
        journal = self.s.journal(active["id"])
        self.assertEqual(d.trade_journal.snapshot()["total"], 1)
        self.assertEqual(journal["id"], p["id"])
        self.assertEqual(journal["profitable"], None)
        d.trade_journal.save(
            dict(journal, notes="盘后：这次耐心很好", custom_emotion="冷静", grade="A", in_system=False)
        )["entry"]
        for pair in active["pairs"]:
            self.client.exit(pair)
        self.s.reconcile()
        result = self.s.journal(p["id"])
        self.assertFalse(result["in_system"])
        self.assertEqual(result["notes"], "盘后：这次耐心很好")
        self.assertEqual(result["grade"], "A")
        self.assertEqual(result["custom_emotion"], "冷静")
        self.assertEqual(result["broker_links"][0]["id"], "topstep:" + p["id"])
        self.assertTrue(result["profitable"])
        self.assertGreater(result["realized_r"], 0)
        with self.s.db() as c:
            history = d.read(c, "plans", p["id"])
        self.assertTrue(history["snapshot"]["in_system"])
        self.assertEqual(history["snapshot"]["grade"], "B")
        reviewed = d.trade_journal.snapshot()["entries"]
        self.assertEqual(len(reviewed), 1)
        self.assertEqual(reviewed[0]["execution"]["entry_grade"], "B")
        self.assertEqual(reviewed[0]["grade"], "A")

    def save_setup(self):
        import base64, io
        from PIL import Image

        image = io.BytesIO()
        Image.new("RGB", (8, 8), "green").save(image, format="PNG")
        return self.s.save_plan(
            dict(
                self.s.current(),
                images=[
                    dict(
                        url="data:image/png;base64," + base64.b64encode(image.getvalue()).decode(),
                        caption="回踩后入场",
                    )
                ],
                ticket={"stop": 95},
            )
        )

    def close_trade(self, price=110):
        for pair in self.s.current()["pairs"]:
            self.client.exit(pair, price)
        self.s.reconcile()

    def test_full_planned_tp_skips_peak_but_reentry_loss_does_not(self):
        first = self.save_setup()
        self.open()
        self.close_trade()
        trade = self.s.state()["trades"][0]
        self.assertTrue(trade["planned_tp"])
        self.assertIsNone(trade["mfe"])
        self.assertNotIn("observedMfe", self.s.current())
        with self.s.db() as c:
            self.assertNotIn("observedMfe", d.read(c, "plans", first["id"]))
        self.open()
        self.close_trade(95)
        self.assertFalse(self.s.state()["trades"][0]["planned_tp"])
        self.assertEqual(self.s.state()["plan"]["linkedCount"], 0)
        self.assertEqual(d.trade_journal.snapshot()["total"], 2)

    def test_reenter_until_scratch_copies_setup_and_isolates_reviews(self):
        first = self.save_setup()
        self.open()
        self.close_trade()
        next_plan = self.s.state()["plan"]
        self.assertNotEqual(next_plan["id"], first["id"])
        self.assertEqual(next_plan["setupSource"], first["id"])
        self.assertEqual(next_plan["linkedCount"], 0)
        for key in ["images", "grade", "entry_emotions", "entry_confidence"]:
            self.assertEqual(first[key], next_plan[key])
        for key in ["ticket", "initialStop", "snapshot", "entry_qty", "opened", "target_r"]:
            self.assertNotIn(key, next_plan)
        for key in ["events", "parents", "pairs"]:
            self.assertFalse(next_plan[key])
        edited = self.s.save_plan(dict(next_plan, ticket={"stop": 96}))
        self.assertEqual(edited["version"], next_plan["version"])
        self.s.execute(self.request("open", side=1, stop=96, target=108, budget=40, fraction=1))
        pos = self.s.state()["position"]
        self.assertEqual(pos["journalId"], next_plan["id"])
        self.assertEqual(pos["entrySnapshot"]["reason"], "回踩后入场")
        self.assertEqual(len(self.s.journal(first["id"])["broker_links"]), 1)
        self.close_trade(price=96)
        state = self.s.state()
        self.assertEqual(state["plan"]["linkedCount"], 0)
        self.assertEqual(len(state["trades"]), 2)
        self.assertTrue(all(t["journalId"] == t["id"] for t in state["trades"]))
        self.assertEqual({t["id"] for t in state["trades"]}, {first["id"], next_plan["id"]})
        self.assertEqual(len(d.records()), 2)
        review = d.trade_journal.snapshot()["entries"]
        self.assertEqual(len(review), 2)
        rows = {r["id"]: r for r in review}
        for ident, stop, risk in [(first["id"], 95, 31.5), (next_plan["id"], 96, 8.5 * pos["qty"])]:
            row = rows[ident]
            self.assertEqual([t["id"] for t in row["broker_links"]], ["topstep:" + ident])
            self.assertEqual(row["initial_stop"], stop)
            self.assertEqual(row["initial_risk"], risk)
            self.assertEqual(row["realized_r"], round(row["broker"]["pnl"] / 40, 4))
            self.assertEqual(
                [e["kind"] for e in row["execution"]["events"] if e["kind"] in ("开仓", "平仓")],
                ["开仓", "平仓"],
            )
        row = rows[first["id"]]
        with self.s.db() as c:
            closed = d.read(c, "plans", next_plan["id"])
        self.s.sync_journal(closed)
        self.s.execute(self.request("scratch"))
        fresh = self.s.state()["plan"]
        self.assertFalse(fresh.get("journalId"))
        self.assertEqual(fresh["images"], [])
        self.assertEqual(self.s.journal(first["id"])["version"], row["version"])
        with self.assertRaises(BrokerError):
            self.open()

    def test_reentry_separate_notes_and_peaks_with_legacy_draft(self):
        first = self.save_setup()
        self.open()
        self.close_trade(99)
        row = self.s.journal(first["id"])
        # Simulate a plan created before the upgrade, with a reference to the first review.
        second = self.s.new_plan()
        second["journalId"] = first["id"]
        self.s.save(second)
        draft = self.s.state()["plan"]
        self.assertEqual(draft["setupSource"], first["id"])
        draft["images"][0]["caption"] = "第二次回踩"
        self.s.save_plan(dict(draft, grade="A", notes="第二笔"))
        self.assertEqual(self.s.journal(first["id"]), row)
        self.s.execute(self.request("open", side=1, stop=96, target=110, budget=40, fraction=1))
        self.close_trade(102)
        records = d.records()
        for r in records:
            r["mfe"] = dict(amount=12 if r["id"] == "topstep:" + first["id"] else 28)
        with patch("journal_broker.records", return_value=records):
            reviews = {e["id"]: e for e in d.trade_journal.snapshot()["entries"]}
        self.assertEqual(len(reviews), 2)
        self.assertEqual(reviews[first["id"]]["max_profit_r"], 0.3)
        self.assertEqual(reviews[second["id"]]["max_profit_r"], 0.7)
        self.assertEqual(reviews[first["id"]]["images"][0]["caption"], "回踩后入场")
        self.assertEqual(reviews[second["id"]]["images"][0]["caption"], "第二次回踩")
        self.assertEqual(reviews[second["id"]]["notes"], "第二笔")
        self.assertEqual(reviews[first["id"]]["initial_stop"], 95)
        self.assertEqual(reviews[second["id"]]["initial_stop"], 96)

    def test_reentry_link_retry_never_resubmits_orders(self):
        self.s.error = ""
        self.save_setup()
        self.open()
        self.close_trade()
        self.open()
        with patch.object(d.trade_journal, "save", side_effect=d.sqlite3.OperationalError("busy")):
            self.close_trade()
        self.assertEqual(self.s.current()["status"], "plan")
        self.assertIn("重试", self.s.state()["error"])
        self.s.reconcile()
        self.s.reconcile()
        self.assertEqual(self.s.state()["plan"]["linkedCount"], 0)
        self.assertEqual(d.trade_journal.snapshot()["total"], 2)
        self.assertEqual(sum(x[0] == "Order/place" for x in self.client.calls), 2)
        self.assertFalse(self.s.state()["error"])

    def test_background_close_and_new_day(self):
        first = self.save_setup()
        self.open()
        self.s.background = True
        self.close_trade()
        self.s.background = False
        with patch.object(self.s, "start_market"):
            self.s.activate_contract(self.s.contract)
        plan = self.s.state()["plan"]
        self.assertEqual(plan["setupSource"], first["id"])
        prior = self.s.journal(first["id"])
        with patch.object(d, "journal_day", return_value="2032-01-06"):
            today = self.s.save_plan(dict(plan, grade="A+"))
        self.assertEqual(self.s.journal(first["id"]), prior)
        self.assertEqual(today["images"], first["images"])
        self.assertEqual(today["grade"], "A+")
        self.assertNotIn("journalId", today)
        self.assertEqual(self.s.journal(today["id"])["broker_links"], [])
        self.assertEqual(self.s.journal(today["id"])["day"], "2032-01-06")

    def test_external_repeat_and_scratch_keep_separate_reviews(self):
        first = self.save_setup()
        for _ in range(2):
            ident = self.s.current()["id"]
            result = self.s.execute(
                self.request("record_external", version=self.s.state()["plan"]["version"])
            )
            self.assertEqual(result["journalId"], ident)
            self.assertEqual(self.s.state()["plan"]["images"], first["images"])
        self.s.execute(self.request("scratch"))
        self.assertEqual(d.trade_journal.snapshot()["total"], 2)
        self.assertFalse(d.records())

    # This class exercises the integration test only; risk tests use a synthetic journal.


if __name__ == "__main__":
    unittest.main()
