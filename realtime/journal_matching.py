"""Conservative one-to-one linking of entry-time journals to imported closed positions."""

from datetime import datetime
from zoneinfo import ZoneInfo
import journal_app as app
import trade_journal as journal
import journal_broker as broker


def auto_link(days):
    days = sorted(set(days))
    if not days:
        return dict(linked=0, pending=0)
    brokers = broker.records()
    with app.db() as c:
        journal.setup(c)
        occupied = broker.owners(c, brokers)
        entries = [
            journal.unpack(r) for r in c.execute("SELECT * FROM trade_journal WHERE deleted_at IS NULL")
        ]
    desk = journal.desk_visibility(entries)
    pending = [
        e
        for e in entries
        if desk.get(e["id"], True)
        and e["day"] in days
        and e["profitable"] is None
        and not e.get("broker_links")
    ]
    free = [
        b
        for b in brokers
        if b["day"] in days
        and b["state"] == "closed"
        and b.get("gross") is not None
        and not occupied.get(b["id"])
    ]
    candidates = {}
    reverse = {}
    for e in pending:
        if not e.get("time"):
            continue

        # The broker timestamp has the real calendar date. Sunday evening is filed on Monday.
        def close_in_time(b):
            local = datetime.fromtimestamp(b["entry_ms"] / 1000, ZoneInfo("America/New_York"))
            stamp = datetime.fromisoformat(local.date().isoformat() + "T" + e["time"]).replace(
                tzinfo=local.tzinfo
            )
            return abs((local - stamp).total_seconds()) <= 120

        family = broker.FAMILIES.get(e["symbol"], e["symbol"])
        found = [
            b
            for b in free
            if b["day"] == e["day"]
            and broker.FAMILIES.get(b["product"], b["product"]) == family
            and close_in_time(b)
        ]
        candidates[e["id"]] = found
        for b in found:
            reverse.setdefault(b["id"], []).append(e["id"])
    linked = 0
    for e in pending:
        found = candidates.get(e["id"], [])
        if len(found) != 1 or len(reverse.get(found[0]["id"], [])) != 1:
            continue
        try:
            # save revalidates current ownership and journal version atomically.
            journal.save(dict(e, broker_links=[dict(id=found[0]["id"])]))
            linked += 1
        except ValueError:
            continue  # Concurrent edits or unresolved risk fields stay available for manual linking.
    return dict(linked=linked, pending=len(pending) - linked)
