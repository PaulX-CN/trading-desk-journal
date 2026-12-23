"""Delete local review trades, retaining only identity keys for deduplication."""

from contextlib import closing
import json
import sqlite3


def deleted_keys():
    from web.live_analytics import ROOT

    path = ROOT / "data/imports/trades.sqlite"
    trades, fills = set(), set()
    if path.exists():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='deleted_fills'"
            ).fetchone():
                for trade, fill in db.execute("SELECT trade_key,fill_key FROM deleted_fills"):
                    trades.add(trade)
                    fills.add(fill)
    return trades, fills


def visible_entries(rows):
    trades, fills = deleted_keys()
    if not trades:
        return rows
    return [
        r
        for r in rows
        if "topstep:" + r["id"] not in trades
        and not any(
            (fills.intersection(x["fills"]) if x.get("fills") else x["id"] in trades)
            for x in r.get("broker_links", [])
        )
    ]


def forget_csv(db, trade, rows):
    from imports import review

    keys = [review.fill_key(r["account"], r["id"]) for r in rows]
    if not keys or sorted(keys) != sorted(trade["fill_keys"]):
        raise ValueError("成交分组已变化，请刷新后重试")
    for key, row in zip(keys, rows):
        owner = (
            row["account"]
            if not row.get("source_format") and review.REQUIRED.issubset(row.get("raw", {}))
            else None
        )
        db.execute("INSERT INTO deleted_fills VALUES(?,?,?)", (key, trade["id"], owner))


def change(body):
    from web import live_analytics as analytics
    from imports import review
    import journal_broker
    import journal_app as app, trade_journal
    from trade_groups import group_trades, read_boundaries
    import trade_mfe

    key = body.get("id")
    if not isinstance(key, str) or not key.startswith(("csv:", "topstep:")):
        raise ValueError("成交编号无效")
    # Old pages promised undo. Never accept their reversible action as consent to delete.
    if body.get("action") != "delete":
        raise ValueError("操作已变更，请刷新页面")
    folder = analytics.ROOT / "data/imports"
    trade = next((t for t in journal_broker.records() if t["id"] == key and t["state"] == "closed"), None)
    if not trade:
        raise ValueError("成交已变化，请刷新后重试")
    if body.get("revision") != revision(trade):
        raise ValueError("成交明细已变化，请刷新后核对")
    with app.db() as c:
        trade_journal.setup(c)
        for row in c.execute("SELECT body FROM trade_journal WHERE deleted_at IS NULL"):
            links = json.loads(row[0]).get("broker_links", [])
            if len(links) > 1 and any(
                x["id"] == key or set(x.get("fills", [])).intersection(trade["fill_keys"]) for x in links
            ):
                raise ValueError("此笔与其他成交共用一条复盘，请先编辑复盘并解除本笔关联")
    with review.connect(folder) as db:
        db.execute("BEGIN IMMEDIATE")
        if (
            key.startswith("topstep:")
            and db.execute("SELECT 1 FROM deleted_fills WHERE trade_key=?", (key,)).fetchone()
        ):
            raise ValueError("该笔已删除")
        if key.startswith("csv:"):
            raw = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM trades WHERE account=? AND day=?", (trade["account"], trade["day"])
                )
            ]
            grouped = group_trades(raw, read_boundaries(folder / "trades.sqlite"))
            group = next((g for g in grouped if "csv:" + g["id"] == key), None)
            if not group:
                raise ValueError("成交分组已变化，请刷新后重试")
            forget_csv(db, trade, group["rows"])
            for r in group["rows"]:
                if (
                    db.execute(
                        "DELETE FROM trades WHERE account=? AND id=?", (r["account"], r["id"])
                    ).rowcount
                    != 1
                ):
                    raise ValueError("成交明细已变化，请刷新后重试")
        else:
            # API trades are derived from the order ledger, which must remain intact.
            db.execute("INSERT INTO deleted_fills VALUES(?,?,NULL)", (key, key))
    trade_mfe.wake.set()
    return dict(id=key, day=trade["day"], deleted=True)


def revision(row):
    from web.live_analytics import digest

    return digest(
        [
            row[k]
            for k in (
                "id",
                "account",
                "entry_ms",
                "exit_ms",
                "symbol",
                "side",
                "entry",
                "exit",
                "quantity",
                "gross",
                "fill_keys",
            )
        ]
    )
