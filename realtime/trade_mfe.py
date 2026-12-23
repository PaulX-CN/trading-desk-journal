"""Gross trade-equity excursions. Never submit orders or rewrite Journal inputs."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time

wake = threading.Event()
closed_peaks = {}
log = logging.getLogger(__name__)


def milliseconds(iso):
    return round(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


def events_from_fills(fills, side):
    return sorted(
        (
            milliseconds(f["creationTimestamp"]),
            int(f["size"]) * (1 if f["side"] == (0 if side == 1 else 1) else -1),
            float(f["price"]),
        )
        for f in fills
    )


def events_from_rows(rows):
    return sorted(
        (r[when], sign * int(r["qty"]), float(r[key]))
        for r in rows
        for when, key, sign in [("entry_ms", "entry", 1), ("exit_ms", "exit", -1)]
    )


def peak(events, side, point, bars, closed=True):
    """Minutes are never used. Attribute extremes only to known exposure.
    Events use milliseconds. Bars map epoch seconds to (high,low).
    """
    if not events or side not in (1, -1) or not math.isfinite(point) or point <= 0:
        raise ValueError("缺少成交或点值")
    grouped = defaultdict(list)
    for ms, q, price in sorted(events, key=lambda e: (e[0], -e[1])):
        if not q or not math.isfinite(price) or price <= 0:
            raise ValueError("成交数据无效")
        grouped[ms // 1000].append((ms, q, price))
    first, last = min(grouped), max(grouped)
    qty = cash = best = upper = 0
    at = price_at = None

    def mark(price, ms, uncertain=False):
        nonlocal best, upper, at, price_at
        amount = (cash + qty * price) * point * side
        upper = max(upper, amount)
        if not uncertain and amount > best + 1e-7:
            best, at, price_at = amount, ms, price

    observed = 0
    for t in sorted(set(grouped) | set(bars)):
        if t < first or closed and t > last:
            continue
        b = bars.get(t)
        if b:
            observed += 1
        if b and qty:
            mark(b[0 if side == 1 else 1], t * 1000, t in grouped)
        for ms, q, price in grouped.get(t, ()):
            cash -= q * price
            qty += q
            if qty < 0:
                raise ValueError("成交数量无法核对")
            mark(price, ms)
            if b and qty:
                mark(b[0 if side == 1 else 1], t * 1000, True)
    if closed and qty:
        raise ValueError("成交尚未完整平仓")
    if not observed:
        return None
    return dict(
        amount=round(best, 4),
        upper=round(upper, 4),
        peak_ms=at,
        price=price_at,
        missing=max(0, last - first + 1 - observed) if closed else None,
        source="history" if closed else "live",
    )


class Tracker:
    """Small in-memory quote window. Reprice it against actual fills on reconciliation."""

    def __init__(self):
        self.samples = defaultdict(dict)

    def observe(self, contract, ms, price):
        data = self.samples[contract]
        t = ms // 1000
        hi, lo = data.get(t, (price, price))
        data[t] = (max(hi, price), min(lo, price))
        if len(data) > 300:
            data.pop(next(iter(data)))

    def update(self, p, fills):
        if not fills or p.get("external_change"):
            return
        try:
            result = peak(
                events_from_fills(fills, p["side"]),
                p["side"],
                p["point"],
                self.samples.get(p["contractId"], {}),
                False,
            )
        except (KeyError, TypeError, ValueError):
            return
        if result and (not p.get("observedMfe") or result["amount"] > p["observedMfe"]["amount"]):
            p["observedMfe"] = result


def path():
    import trading_desk

    return trading_desk.PATH.with_name("mfe.sqlite")


def fingerprint(row, events):
    signature = [
        row["id"],
        row["symbol"],
        row["side"],
        row["entry_ms"],
        row["exit_ms"],
        row["quantity"],
        events,
    ]
    return hashlib.sha256(json.dumps(signature, separators=(",", ":")).encode()).hexdigest()


def cache():
    file = path()
    if not file.exists():
        return {}
    with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as c:
        return {key: json.loads(data) for key, data in c.execute("SELECT k,body FROM excursions")}


def store(values):
    if not values:
        return
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(file, timeout=5)) as c, c:
        c.execute("CREATE TABLE IF NOT EXISTS excursions(k TEXT PRIMARY KEY,body TEXT NOT NULL)")
        c.executemany(
            "INSERT OR REPLACE INTO excursions VALUES(?,?)",
            [(key, json.dumps(value, allow_nan=False)) for key, value in values.items()],
        )


def planned_target(plan):
    # Require all exits to be native target fills, including scaled-in positions.
    closed = set(plan.get("close_ids", []))
    targets = {pair["tp"] for pair in plan.get("pairs", [])}
    if not closed or not closed <= targets or (plan.get("gross") or 0) <= 0:
        return False
    if any(e.get("kind") == "移动 TP" for e in plan.get("events", [])):
        return False
    target = (
        plan.get("addition", {}).get("target")
        or plan.get("entry_bracket", {}).get("target")
        or plan.get("plannedTarget")
    )
    return target is None or (plan["exit"] - target) * plan["side"] >= -1e-7


def desk_fills(plans, c):
    by_order = defaultdict(list)
    for (body,) in c.execute("SELECT body FROM fills"):
        f = json.loads(body)
        if not f.get("voided"):
            by_order[f["accountId"], f["contractId"], f["orderId"]].append(f)
    for p in plans:
        stops = {pair["sl"] for pair in p["pairs"]}
        ids = (
            stops
            | {pair["tp"] for pair in p["pairs"]}
            | {x["id"] for x in p["parents"] if x.get("id")}
            | set(p.get("close_ids", []))
        )
        fills = [f for oid in ids for f in by_order[p["accountId"], p["contractId"], oid]]
        if not fills:
            continue
        last = max(fills, key=lambda f: (milliseconds(f["creationTimestamp"]), f["id"]))
        p["_stopped"] = last["orderId"] in stops
        p["_events"] = events_from_fills(fills, p["side"])


def attach(rows, worker=False):
    try:
        saved = cache()
    except (sqlite3.Error, OSError, ValueError):
        log.exception("MFE cache unavailable")
        saved = {}
    for row in rows:
        events = row.pop("_events", [])
        if row.get("planned_tp"):
            row.pop("mfe", None)
            continue
        key = fingerprint(row, events)
        found = saved.get(key)
        if found and found.get("amount") is not None:
            row["mfe"] = found
        elif found:
            row["mfe_unavailable"] = True
        if worker:
            row.update(_events=events, _key=key, _retry=(found or {}).get("retry", 0))


def contract_for(row, contracts):
    """Use the execution product and month, never the chart proxy/front month."""
    from trading_desk import product

    symbol = row["symbol"]
    if row.get("desk_contract"):
        return row["desk_contract"]
    m = re.fullmatch(r"([A-Z]+)([FGHJKMNQUVXZ])(\d{1,4})", symbol)
    if not m:
        return None
    root, month, yr = m.groups()
    year = int(row["day"][:4])
    possible = [n for n in range(year - 1, year + 4) if str(n).endswith(yr)]
    if len(possible) != 1:
        return None
    for c in contracts:
        if product(c["name"]) != root:
            continue
        prefix, sep, suffix = c["id"].rpartition(".")
        if sep and re.fullmatch(r"[FGHJKMNQUVXZ]\d{2}", suffix):
            return prefix + "." + month + str(possible[0])[-2:]
    return None


def batches(rows, contracts):
    from journal_broker import POINT_VALUES

    groups = defaultdict(list)
    for r in rows:
        if r.get("planned_tp"):
            continue
        if r.get("mfe", {}).get("source") == "history" or r["_retry"] > time.time():
            continue
        cid = contract_for(r, contracts)
        if not cid or not r["_events"] or r["product"] not in POINT_VALUES:
            continue
        groups[cid].append(r)
    jobs = []
    for cid, group in groups.items():
        current = []
        start = end = 0
        for r in sorted(group, key=lambda x: x["exit_ms"], reverse=True):
            first, last = r["entry_ms"] // 1000, r["exit_ms"] // 1000
            if current and (end - first > 14400 or start - last > 1200 or last - first > 14400):
                jobs.append((cid, start, end, current))
                current = []
            if not current:
                start, end = first, last
            start = min(start, first)
            current.append(r)
        if current:
            jobs.append((cid, start, end, current))
    return sorted(jobs, key=lambda j: j[2], reverse=True)


def reconstruct(service, job, throttle):
    from journal_broker import POINT_VALUES

    cid, start, end, rows = job
    bars = {}
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()
    for a in range(start, end + 1, 15000):
        throttle()
        if service.busy or not service.account:
            return
        response = service.client.call(
            "History/retrieveBars",
            dict(
                contractId=cid,
                live=not service.account["simulated"],
                startTime=iso(a),
                endTime=iso(min(a + 15000, end + 1)),
                unit=1,
                unitNumber=1,
                limit=16000,
                includePartialBar=False,
            ),
        )
        for b in response["bars"]:
            if b["h"] >= b["l"] > 0:
                bars[milliseconds(b["t"]) // 1000] = (b["h"], b["l"])
    values = {}
    for r in rows:
        try:
            result = peak(r["_events"], 1 if r["side"] == "Long" else -1, POINT_VALUES[r["product"]], bars)
        except ValueError:
            result = None
        # Long-expired contracts often have no archived seconds. Avoid repeatedly
        # requesting their same empty windows on every import or service restart.
        delay = 3600 if time.time() - r["exit_ms"] / 1000 < 86400 else 30 * 86400
        values[r["_key"]] = result or {"retry": time.time() + delay}
    store(values)
    for r in rows:
        if r["id"].startswith("topstep:") and values[r["_key"]].get("amount") is not None:
            closed_peaks[r["id"]] = values[r["_key"]]


def worker(service):
    from web.live_analytics import records
    from topstep_client import BrokerError

    next_call = 0

    def throttle():
        nonlocal next_call
        time.sleep(max(0, next_call - time.monotonic()))
        next_call = time.monotonic() + 1.25

    while True:
        wake.clear()
        try:
            if not service.account or not service.contracts or service.busy:
                wake.wait(5)
                continue
            rows = records(for_mfe=True)
            closed_peaks.update(
                {r["id"]: r["mfe"] for r in rows if r["id"].startswith("topstep:") and r.get("mfe")}
            )
            jobs = batches(rows, list(service.contracts))
            for job in jobs:
                if service.busy or wake.is_set():
                    break
                if job[2] >= time.time() - 2:
                    time.sleep(3)
                reconstruct(service, job, throttle)
            wake.wait(10 if service.busy else 300)
        except BrokerError:
            log.warning("MFE history unavailable; will retry")
            wake.wait(60)
        except Exception:
            log.exception("MFE reconstruction failed")
            wake.wait(60)


def start(service):
    threading.Thread(target=worker, args=(service,), daemon=True, name="journal-mfe").start()


def summary(entries, extra=(), fallback=None):
    """Keep inferred SL counts explicit. A losing P&L alone is not proof of a stop."""
    levels = [
        dict(r=r, reached=0, be=0, sl=0, estimated_sl=0, other_loss=0, uncertain=0) for r in (0.5, 1, 2)
    ]
    measured = unscaled = using_default = missing = estimated_stops = 0
    for e in [*entries, *extra]:
        if e.get("exit_tag") == "tp" or e.get("planned_tp"):
            continue
        broker = e.get("broker") or {}
        if broker and broker.get("status") != "linked":
            continue
        if not broker and type(e.get("profitable")) is not bool and e.get("profitable") != "breakeven":
            continue
        peak_r = e.get("max_profit_r")
        mfe = e.get("mfe") or {}
        unit = e.get("r_basis_amount")
        auto = bool(e.get("mfe_auto"))
        if auto:
            if not unit and fallback and not broker.get("risk_error"):
                unit = fallback
                using_default += 1
            if not unit:
                unscaled += 1
                continue
            peak_r = mfe["amount"] / unit
        if peak_r is None:
            missing += 1
            continue
        measured += 1
        tag = e.get("exit_tag") or e.get("exit_kind") or ""
        pnl = broker.get("pnl")
        if pnl is None:
            pnl = e.get("realized_r")
        loss = pnl < 0 if pnl is not None else e.get("profitable") is False
        be = tag == "be" or (
            not tag and (e.get("be_return") == "whole" or e.get("profitable") == "breakeven")
        )
        stopped = tag in ("sl", "likely_sl") or (not tag and mfe.get("stopped") and loss)
        if tag == "likely_sl":
            estimated_stops += 1
        for level in levels:
            if peak_r + 1e-9 < level["r"]:
                if auto and mfe["upper"] / unit >= level["r"]:
                    level["uncertain"] += 1
                continue
            level["reached"] += 1
            if be:
                level["be"] += 1
            elif stopped:
                level["sl"] += 1
                if tag == "likely_sl":
                    level["estimated_sl"] += 1
            elif loss:
                level["other_loss"] += 1
    return dict(
        levels=levels,
        estimated_stops=estimated_stops,
        measured=measured,
        unscaled=unscaled,
        using_default=using_default,
        missing=missing,
    )


def apply_peak(e, matched):
    # Independent trades cannot be combined by summing their separate peaks.
    if len(matched) != 1 or not matched[0].get("mfe"):
        return
    r = matched[0]
    e["mfe"] = dict(r["mfe"], stopped=r.get("stopped", False))
    if e.get("max_profit_price") is not None or e.get("max_profit_r") is not None:
        return
    e["mfe_auto"] = True
    unit = e.get("r_basis_amount")
    if unit:
        e["max_profit_r"] = round(e["mfe"]["amount"] / unit, 4)


def unlinked(brokers, occupied, filters):
    from journal_broker import automatic_exit

    if any(filters[k] for k in ("q", "grade", "in_system", "profitable")):
        return
    for r in brokers:
        if r.get("planned_tp"):
            continue
        if r["id"] in occupied or r.get("gross") is None or r.get("state") != "closed":
            continue
        if filters["start"] and r["day"] < filters["start"] or filters["end"] and r["day"] > filters["end"]:
            continue
        entry = dict(
            exit_kind=automatic_exit(r),
            broker=dict(status="linked", pnl=r["gross"]),
            r_basis_amount=r.get("risk_budget"),
            profitable="breakeven" if r["gross"] == 0 else r["gross"] > 0,
        )
        apply_peak(entry, [r])
        yield entry
