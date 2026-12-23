from contextlib import contextmanager, closing
import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import re
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
from trade_groups import group_trades, read_boundaries

DATA = ROOT / "data" / "imports"
NY = ZoneInfo("America/New_York")
REQUIRED = {
    "Id",
    "ContractName",
    "EnteredAt",
    "ExitedAt",
    "EntryPrice",
    "ExitPrice",
    "Fees",
    "PnL",
    "Size",
    "Type",
    "TradeDay",
    "TradeDuration",
    "Commissions",
}


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def money(value):
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError("Invalid numeric field") from None
    if not d.is_finite():
        raise ValueError("Non-finite numeric field")
    return d


def timestamp(value):
    try:
        result = datetime.strptime(value.strip(), "%m/%d/%Y %H:%M:%S %z")
    except ValueError:
        result = datetime.fromisoformat(value.strip())
    if result.utcoffset() is None:
        raise ValueError("Timestamp must contain an explicit UTC offset")
    return int(result.timestamp() * 1000)


def normalize_pnl(trade):
    """Recompute derived verification only; broker source amounts remain immutable."""
    t = dict(trade)
    if t.get("source_format") == "account_statement_v1":
        if abs(
            money(t["reported_pnl"]) - money(t["fees"]) - money(t["commissions"]) - money(t["reported_net"])
        ) > Decimal("0.005"):
            raise ValueError("Broker PnL and costs do not reconcile")
        t["pnl_basis"] = "broker_reported"
        t["net"] = str(money(t["reported_net"]))
        return t
    match = re.fullmatch(r"(MNQ|NQ|MES|ES|MGC|MCL|MYM)(?:[FGHJKMNQUVXZ]\d{1,4})?", t["symbol"].upper())
    # CME Micro Gold: 10 troy ounces, USD per ounce.
    multiplier = (
        {"MNQ": 2, "NQ": 20, "MES": 5, "ES": 50, "MGC": 10, "MCL": 100, "MYM": Decimal("0.5")}.get(match[1])
        if match
        else None
    )
    expected = (
        (money(t["exit"]) - money(t["entry"]))
        * (1 if t["side"] == "Long" else -1)
        * money(t["qty"])
        * multiplier
        if multiplier
        else None
    )
    verified = expected is not None and abs(expected - money(t["reported_pnl"])) <= Decimal("0.005")
    t["pnl_basis"] = "gross_verified" if verified else "unverified"
    t["net"] = (
        str(money(t["reported_pnl"]) - money(t["fees"]) - money(t["commissions"]))
        if verified and t.get("costs_known", True)
        else None
    )
    return t


def fill_key(account, ident):
    # Same stable account-scoped identity as a broker link in the Journal.
    return hashlib.sha256(json.dumps([account, str(ident)], ensure_ascii=False).encode()).hexdigest()


def resolve_topstep_account(rows, folder=DATA):
    """Account-less exports must overlap one existing ledger, never silently default."""
    accounts = set()
    owners = set()
    ids = {r["id"] for r in rows}
    path = Path(folder) / "trades.sqlite"
    if not path.exists():
        return "topstepx-primary"
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for table in ("trades", "excluded_trades"):
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                continue
            for account, ident, payload in db.execute(f"SELECT account,id,payload FROM {table}"):
                # Only Topstep Trades rows provide evidence for this format.
                trade = json.loads(payload)
                if trade.get("source_format") or not REQUIRED.issubset(trade.get("raw", {})):
                    continue
                accounts.add(account)
                if ident in ids:
                    owners.add(account)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='deleted_fills'").fetchone():
            # A re-export may overlap only previously deleted Topstep fills.
            for (account,) in db.execute(
                "SELECT DISTINCT topstep_account FROM deleted_fills WHERE topstep_account IS NOT NULL"
            ):
                accounts.add(account)
                deleted = {
                    x[0]
                    for x in db.execute(
                        "SELECT fill_key FROM deleted_fills WHERE topstep_account=?", (account,)
                    )
                }
                if any(fill_key(account, i) in deleted for i in ids):
                    owners.add(account)
    if len(owners) == 1:
        return next(iter(owners))
    if len(owners) > 1:
        raise ValueError("成交 ID 对应多个账户，请先核对账户归属；本次未导入")
    if not accounts:
        return "topstepx-primary"
    raise ValueError(
        "这份 Topstep CSV 没有账号字段，且成交 ID 与历史记录没有重合，无法自动确认账户。请导出包含该账户已导入历史成交的文件，再上传。"
    )


def parse_csv(raw, account, folder=DATA):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if not REQUIRED.issubset(reader.fieldnames or []):
        from imports import execution_csv

        if execution_csv.REQUIRED.issubset(reader.fieldnames or []):
            return [normalize_pnl(t) for t in execution_csv.parse(raw)]
        from imports import tradovate_orders

        if tradovate_orders.REQUIRED.issubset(reader.fieldnames or []):
            return [normalize_pnl(t) for t in tradovate_orders.parse(raw)]
        if "OrderId" in (reader.fieldnames or []):
            raise ValueError("Requires closed Trades export, not Orders")
        from imports.account_statement import parse

        return [normalize_pnl(t) for t in parse(raw)]
    trades, seen = [], set()
    for line, r in enumerate(reader, 2):
        try:
            trade_id = r["Id"].strip()
            if not trade_id or trade_id in seen:
                raise ValueError("Missing or repeated trade ID")
            seen.add(trade_id)
            side = r["Type"].strip()
            if side not in ("Long", "Short"):
                raise ValueError("Unrecognized trade direction")
            qty = money(r["Size"])
            if qty <= 0 or qty != qty.to_integral_value():
                raise ValueError("Size must be positive whole contracts")
            entry, exit_ = timestamp(r["EnteredAt"]), timestamp(r["ExitedAt"])
            if exit_ < entry:
                raise ValueError("Exit precedes entry")
            # Preserve the broker's calendar TradeDay label. Do NOT shift its -05:00 to NY.
            day = datetime.strptime(r["TradeDay"].split()[0], "%m/%d/%Y").date().isoformat()
            values = {k: money(r[k]) for k in ("EntryPrice", "ExitPrice", "Fees", "PnL", "Commissions")}
            if min(values["EntryPrice"], values["ExitPrice"]) <= 0:
                raise ValueError("Invalid price")
            if values["Fees"] < 0 or values["Commissions"] < 0:
                raise ValueError("Negative cost requires explicit correction handling")
            symbol = r["ContractName"].strip()
            if not symbol:
                raise ValueError("Missing contract")
            trades.append(
                normalize_pnl(
                    dict(
                        id=trade_id,
                        account=account,
                        symbol=symbol,
                        day=day,
                        entry_ms=entry,
                        exit_ms=exit_,
                        entry=str(values["EntryPrice"]),
                        exit=str(values["ExitPrice"]),
                        qty=int(qty),
                        side=side,
                        reported_pnl=str(values["PnL"]),
                        fees=str(values["Fees"]),
                        commissions=str(values["Commissions"]),
                        source_line=line,
                        raw=r,
                    )
                )
            )
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f"CSV row {line}: {exc}") from None
    if not trades:
        raise ValueError("Empty trade file")
    if account is None:
        resolved = resolve_topstep_account(trades, folder)
        for trade in trades:
            trade["account"] = resolved
    return trades


@contextmanager
def connect(folder=DATA):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(folder / "trades.sqlite")
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""CREATE TABLE IF NOT EXISTS imports (hash TEXT PRIMARY KEY, imported_at TEXT, source_name TEXT);
    CREATE TABLE IF NOT EXISTS trades (account TEXT, id TEXT, day TEXT, payload TEXT, source_hash TEXT, PRIMARY KEY(account,id));
    CREATE TABLE IF NOT EXISTS deleted_fills (fill_key TEXT PRIMARY KEY, trade_key TEXT NOT NULL, topstep_account TEXT);
    CREATE TABLE IF NOT EXISTS excluded_trades (account TEXT, id TEXT, day TEXT, payload TEXT, source_hash TEXT, excluded_at TEXT, reason TEXT, PRIMARY KEY(account,id));""")
    try:
        with db:
            yield db
    finally:
        db.close()


def import_file(path, account, folder=DATA):
    return import_files([path], account, folder)


def import_files(paths, account="topstepx-primary", folder=DATA):
    batches = []
    for path in paths:
        raw = Path(path).read_bytes()
        records = parse_csv(raw, account, folder)
        digest = hashlib.sha256(raw).hexdigest()
        archive = folder / "sources" / f"{digest}.csv"
        archive.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not archive.exists():
            archive.write_bytes(raw)
        from imports import execution_csv

        headers = next(csv.reader(io.StringIO(raw.decode("utf-8-sig"))), [])
        ignored_simulation = execution_csv.sources(raw)[1] if execution_csv.REQUIRED.issubset(headers) else 0
        batches.append((path, records, digest, ignored_simulation))
    results = []
    with connect(folder) as db:
        for path, records, digest, ignored_simulation in batches:
            inserted = excluded = 0
            for r in records:
                if (
                    db.execute(
                        "SELECT 1 FROM deleted_fills WHERE fill_key=?", (fill_key(r["account"], r["id"]),)
                    ).fetchone()
                    or db.execute(
                        "SELECT 1 FROM excluded_trades WHERE account=? AND id=?", (r["account"], r["id"])
                    ).fetchone()
                ):
                    excluded += 1
                    continue
                old = db.execute(
                    "SELECT payload FROM trades WHERE account=? AND id=?", (r["account"], r["id"])
                ).fetchone()
                if old:
                    ignored = {"source_line"} | (
                        {"raw"}
                        if r.get("source_format")
                        in ("account_statement_v1", "executions_v1", "tradovate_orders_v1")
                        else set()
                    )
                    comparable = {k: v for k, v in r.items() if k not in ignored}
                    previous = {
                        k: v for k, v in normalize_pnl(json.loads(old[0])).items() if k not in ignored
                    }
                    if previous != comparable:
                        raise ValueError(f"Conflicting revision of trade {r['id']}; import rolled back")
                    if json.loads(old[0]) != normalize_pnl(json.loads(old[0])):
                        db.execute(
                            "UPDATE trades SET payload=? WHERE account=? AND id=?",
                            (json.dumps(normalize_pnl(json.loads(old[0]))), r["account"], r["id"]),
                        )
                    continue
                db.execute(
                    "INSERT INTO trades VALUES (?,?,?,?,?)",
                    (r["account"], r["id"], r["day"], json.dumps(r), digest),
                )
                inserted += 1
            db.execute(
                "INSERT OR IGNORE INTO imports VALUES (?,?,?)",
                (digest, datetime.now(NY).isoformat(), Path(path).name),
            )
            results.append(
                dict(
                    name=Path(path).name,
                    imported=inserted,
                    duplicate=len(records) - inserted - excluded,
                    excluded=excluded,
                    ignored_simulation_executions=ignored_simulation,
                    source_sha256=digest,
                    accounts=sorted({r["account"] for r in records}),
                    days=sorted({r["day"] for r in records}),
                )
            )
    accounts = sorted({a for r in results for a in r["accounts"]})
    result = dict(
        imported=sum(r["imported"] for r in results),
        duplicate=sum(r["duplicate"] for r in results),
        excluded=sum(r["excluded"] for r in results),
        accounts=accounts,
        account=accounts[0] if len(accounts) == 1 else None,
        days=sorted({d for r in results for d in r["days"]}),
        files=results,
    )
    if len(results) == 1:
        result["source_sha256"] = results[0]["source_sha256"]
    result["ignored_simulation_executions"] = sum(r["ignored_simulation_executions"] for r in results)
    dump(folder / "last_import.json", result)
    return result


def day_summary(rows, folder=DATA):
    total = lambda k: str(sum((money(r[k]) for r in rows), Decimal(0)))
    groups = group_trades(rows, read_boundaries(folder / "trades.sqlite"))
    return dict(
        closed_rows=len(rows),
        matched_contracts=sum(r["qty"] for r in rows),
        entry_groups=len(groups),
        reported_pnl=total("reported_pnl"),
        fees=total("fees"),
        commissions=total("commissions"),
        costs_known=all(r.get("costs_known", True) for r in rows),
        net=total("net") if all(r["net"] is not None for r in rows) else None,
        net_winning_rows=sum(money(r["net"]) > 0 for r in rows if r["net"] is not None),
        pnl_verified=all(r["pnl_basis"] == "gross_verified" for r in rows),
    )
