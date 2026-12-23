from contextlib import closing
import hashlib
import json
import math
import sqlite3
from pathlib import Path
import journal_app as app

ROOT = Path(__file__).resolve().parents[1]


def product(symbol):
    import re

    return re.sub(r"[FGHJKMNQUVXZ]\d{1,4}$", "", symbol.upper().strip())


def number(v):
    try:
        n = float(v)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def records(include_members=False, for_mfe=False):
    import trade_mfe

    # Use the same entry grouping as journal reconciliation.
    raw = []
    path = ROOT / "data/imports/trades.sqlite"
    if path.exists():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as c:
            raw = [json.loads(r[0]) for r in c.execute("SELECT payload FROM trades ORDER BY day,id")]
    from trade_groups import group_trades, read_boundaries

    groups = group_trades(raw, read_boundaries(path))
    result = []
    for group in groups:
        rows = group["rows"]
        r = rows[0]
        qty = group["quantity"]
        entry = group["entry"]
        exit_ = sum(float(x["exit"]) * x["qty"] for x in rows) / qty
        gross = (
            sum(float(x["reported_pnl"]) for x in rows)
            if all(x.get("pnl_basis") in ("gross_verified", "broker_reported") for x in rows)
            else None
        )
        net = sum(float(x["net"]) for x in rows) if all(x.get("net") is not None for x in rows) else None
        result.append(
            dict(
                id="csv:" + group["id"],
                account=group["account"],
                day=r["day"],
                day_id=None,
                symbol=r["symbol"],
                product=product(r["symbol"]),
                side=r["side"],
                quantity=qty,
                entry=entry,
                exit=exit_,
                entry_ms=group["entry_ms"],
                entry_count=group["entry_count"],
                exit_ms=max(x["exit_ms"] for x in rows),
                gross=gross,
                net=net,
                fees=sum(float(x["fees"]) + float(x["commissions"]) for x in rows)
                if all(x.get("costs_known", True) for x in rows)
                else None,
                r=None,
                state="closed",
                source="csv",
                exit_count=len(rows),
                stop_moves=None,
            )
        )
        if include_members or for_mfe:
            result[-1]["_events"] = trade_mfe.events_from_rows(rows)
            if r.get("source_format") == "tradovate_orders_v1":
                result[-1]["stopped"] = all(
                    x.get("exit_order_type") in ("stop", "stop limit", "stoplimit")
                    for x in rows
                    if x["exit_ms"] == result[-1]["exit_ms"]
                )
        if include_members or for_mfe:
            result[-1]["fill_keys"] = [digest([x["account"], str(x["id"])]) for x in rows]
    # API executions and imported CSV may describe the same position. Prefer the
    # stable API identity so existing Journal links survive a later CSV import.
    from trading_desk import records as desk_records

    api_rows = desk_records(with_fills=True) if include_members or for_mfe else desk_records()

    def same_position(a, b):
        return (
            a["account"] == b["account"]
            and a["product"] == b["product"]
            and a["side"] == b["side"]
            and a["quantity"] == b["quantity"]
            and abs(a["entry_ms"] - b["entry_ms"]) <= 1000
            and abs(a["exit_ms"] - b["exit_ms"]) <= 1000
            and abs(a["entry"] - b["entry"]) < 0.001
            and abs(a["exit"] - b["exit"]) < 0.001
        )

    result = [r for r in result if not any(same_position(r, a) for a in api_rows)] + api_rows
    from web import broker_removals

    hidden, _ = broker_removals.deleted_keys()
    result = [r for r in result if r["id"].startswith("csv:") or r["id"] not in hidden]
    if include_members or for_mfe:
        if for_mfe:
            # Explicit TP labels also opt imported trades out of background history requests.
            import trade_journal, journal_broker

            with app.db() as c:
                trade_journal.setup(c)
                marked = [
                    json.loads(r[0])
                    for r in c.execute(
                        "SELECT body FROM trade_journal WHERE deleted_at IS NULL AND json_extract(body,'$.exit_tag')='tp'"
                    )
                ]
            for entry in marked:
                matched, missing = journal_broker.resolve(entry.get("broker_links", []), result)
                if not missing:
                    for trade in matched:
                        trade["planned_tp"] = True
        trade_mfe.attach(result, for_mfe)
        for r in result:
            r["revision"] = broker_removals.revision(r) if include_members else None
    return result


def chart_trades_for_measurement(contract, start, end):
    """Read-only CSV legs for the chart, with the same trade boundaries as Journal."""
    import re
    from trading_desk import ROOTS
    from trade_groups import group_trades, read_boundaries

    chart = product(contract)
    expiry = contract[len(chart) :]
    if chart not in ROOTS or not re.fullmatch(r"[FGHJKMNQUVXZ]\d{1,4}", expiry) or not 0 < start <= end:
        raise ValueError("图表合约或时间无效")
    path = ROOT / "data/imports/trades.sqlite"
    if not path.exists():
        return []
    symbols = {p + expiry for p, root in ROOTS.items() if root == ROOTS[chart]}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as c:
        rows = [
            r
            for (payload,) in c.execute("SELECT payload FROM trades ORDER BY day,id")
            if (r := json.loads(payload))["symbol"] in symbols
        ]
    result = []
    for group in group_trades(rows, read_boundaries(path)):
        fills = group["rows"]
        if group["entry_ms"] >= end * 1000 or max(r["exit_ms"] for r in fills) < start * 1000:
            continue
        result.append(
            dict(
                contract=group["symbol"],
                account=group["account"],
                side=group["direction"],
                legs=[
                    dict(
                        start=r["entry_ms"],
                        end=r["exit_ms"],
                        entry=float(r["entry"]),
                        exit=float(r["exit"]),
                        qty=r["qty"],
                    )
                    for r in fills
                ],
            )
        )
    return result[::-1]
