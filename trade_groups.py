"""Shared, deterministic grouping of uninterrupted same-direction positions."""

from collections import defaultdict
from decimal import Decimal
import hashlib, json, sqlite3
from bisect import bisect_right
from pathlib import Path
from datetime import timedelta
from zoneinfo import ZoneInfo


def journal_day(stamp):
    """Include Sunday evening futures sessions in Monday's journal. Keep fill instants intact."""
    local = stamp.astimezone(ZoneInfo("America/New_York"))
    day = local.date()
    if local.weekday() == 6 and local.hour >= 18:
        day += timedelta(days=1)
    return day.isoformat()


def read_boundaries(path):
    """User-confirmed independent entries override inferred overlap, never broker fills."""
    path = Path(path)
    if not path.exists():
        return {}
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if not c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trade_group_boundaries'"
        ).fetchone():
            return {}
        result = defaultdict(list)
        for account, day, symbol, side, stamp in c.execute(
            "SELECT account,day,symbol,side,entry_ms FROM trade_group_boundaries ORDER BY entry_ms"
        ):
            result[(account, day, symbol, side)].append(stamp)
        return dict(result)
    finally:
        c.close()


def group_trades(rows, boundaries=None):
    buckets = defaultdict(list)
    boundaries = boundaries or {}
    for r in rows:
        key = (r["account"], r["day"], r["symbol"], r["side"])
        partition = bisect_right(sorted(boundaries.get(key, [])), r["entry_ms"])
        buckets[(*key, partition)].append(r)
    result = []
    for partitioned, items in sorted(buckets.items()):
        bucket = partitioned[:4]
        # First collect partial exits from the exact same entry fill.
        fills = defaultdict(list)
        for r in items:
            fills[(r["entry_ms"], Decimal(str(r["entry"])))].append(r)
        clusters = []
        for (stamp, price), fill_rows in sorted(fills.items()):
            if clusters:
                previous = clusters[-1]
                fits = stamp < previous["last_exit"]
            else:
                fits = False
            if fits:
                previous["rows"].extend(fill_rows)
                previous["last_exit"] = max(previous["last_exit"], max(r["exit_ms"] for r in fill_rows))
            else:
                clusters.append(
                    dict(start=stamp, last_exit=max(r["exit_ms"] for r in fill_rows), rows=list(fill_rows))
                )
        for cluster in clusters:
            members = sorted(cluster["rows"], key=lambda r: (r["exit_ms"], str(r["id"])))
            first = min(members, key=lambda r: (r["entry_ms"], Decimal(str(r["entry"])), str(r["id"])))
            entry_keys = {(r["entry_ms"], Decimal(str(r["entry"]))) for r in members}
            qty = sum(r["qty"] for r in members)
            entry = sum(Decimal(str(r["entry"])) * r["qty"] for r in members) / qty
            # Retain existing IDs when membership is unchanged; regrouping invalidates stale commentary.
            old_key = (bucket[0], bucket[1], bucket[2], bucket[3], first["entry_ms"], float(first["entry"]))
            review_key = (bucket[0], bucket[2], first["entry_ms"], first["entry"], bucket[3])
            if len(entry_keys) > 1:
                membership = sorted(str(r["id"]) for r in members)
                key = ("rapid-entry-v1", bucket, membership)
                review_key = key
            else:
                key = old_key
            result.append(
                dict(
                    id=hashlib.sha256(json.dumps(key).encode()).hexdigest()[:24],
                    review_id=hashlib.sha256(json.dumps(review_key).encode()).hexdigest()[:16],
                    account=bucket[0],
                    day=bucket[1],
                    symbol=bucket[2],
                    side=bucket[3],
                    direction=1 if bucket[3] == "Long" else -1,
                    entry_ms=cluster["start"],
                    entry=float(entry),
                    quantity=qty,
                    entry_count=len(entry_keys),
                    rows=members,
                )
            )
    return sorted(result, key=lambda g: (g["entry_ms"], g["id"]))
