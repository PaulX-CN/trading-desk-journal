"""Shared review overview. Broker amounts and journal R are separate measures."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
import re
import journal_app as app
import trade_journal
from web import live_analytics


def total(values):
    return float(sum((Decimal(str(v)) for v in values), Decimal(0)))


def snapshot(month, unit="usd", basis="gross"):
    if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("请选择有效月份")
    date.fromisoformat(month + "-01")
    if unit not in ("r", "usd") or basis not in ("net", "gross"):
        raise ValueError("无效统计口径")
    with app.db() as c:
        trade_journal.setup(c)
        journals = [
            trade_journal.unpack(r)
            for r in c.execute(
                "SELECT * FROM trade_journal WHERE day LIKE ? AND deleted_at IS NULL", (month + "-%",)
            )
        ]
    journals = trade_journal.review_entries(trade_journal.journal_broker.enrich(journals))
    # Reuse the verified broker position grouping; never add manual journals to fills.
    brokers = (
        [r for r in live_analytics.records() if r["day"].startswith(month + "-") and r["state"] == "closed"]
        if unit == "usd"
        else []
    )
    groups = defaultdict(lambda: dict(values=[], count=0, grades={}, journal_count=0, missing=0))
    for r in journals:
        d = groups[r["day"]]
        d["journal_count"] += 1
        if r["grade"]:
            d["grades"][r["grade"]] = d["grades"].get(r["grade"], 0) + 1
        if unit == "r" and trade_journal.completed(r):
            d["count"] += 1
            value = r.get("realized_r")
            if value is None:
                d["missing"] += 1
            else:
                d["values"].append(value)
    for r in brokers:
        d = groups[r["day"]]
        d["count"] += 1
        value = live_analytics.number(r.get(basis))
        if value is None:
            d["missing"] += 1
        else:
            d["values"].append(value)
    daily = []
    values = []
    for day, d in sorted(groups.items()):
        values.extend(d["values"])
        daily.append(
            dict(
                day=day,
                value=total(d["values"]) if d["values"] else None,
                recorded=len(d["values"]),
                **{k: d[k] for k in ("count", "missing", "grades", "journal_count")},
            )
        )
    # BE classification changes the Journal win count, never the cash flow or R curve.
    outcomes = (
        [
            r["realized_r"]
            for r in journals
            if trade_journal.completed(r)
            and r.get("realized_r") is not None
            and r["profitable"] != "breakeven"
        ]
        if unit == "r"
        else values
    )
    wins = [v for v in outcomes if v > 0]
    losses = [v for v in outcomes if v < 0]
    gain = total(v for v in values if v > 0)
    loss = -total(v for v in values if v < 0)
    avg_win = total(wins) / len(wins) if wins else None
    avg_loss = -total(losses) / len(losses) if losses else None
    summary = dict(
        value=total(values) if values else None,
        count=sum(d["count"] for d in daily),
        recorded=len(values),
        missing=sum(d["missing"] for d in daily),
        journal_count=len(journals),
        wins=len(wins),
        losses=len(losses),
        flat=len(values) - len(wins) - len(losses),
        win_rate=len(wins) / len(values) * 100 if values else None,
        avg_win=avg_win,
        avg_loss=avg_loss,
        payoff=avg_win / avg_loss if avg_win is not None and avg_loss else None,
        profit_factor=gain / loss if loss else None,
        no_losses=bool(wins) and not losses,
        trading_days=sum(d["count"] > 0 for d in daily),
    )
    return dict(
        month=month,
        unit=unit,
        basis=basis,
        summary=summary,
        daily=daily,
        source="Journal · 已填写 R"
        if unit == "r"
        else "券商成交 · " + ("扣费后" if basis == "net" else "未扣费"),
    )
