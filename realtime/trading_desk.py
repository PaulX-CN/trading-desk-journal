"""Durable TopstepX desk. Quotes are never fills; all execution follows broker records."""

import hashlib
import json
import math
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from topstep_client import Client, Hub, BrokerError, Uncertain
import journal_app
import trade_journal
import trade_mfe
from trade_groups import journal_day

ROOT = Path(__file__).resolve().parents[1]
# Capture at import time so an old process cannot report newly edited code.
DESK_BUILD = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]
PATH = ROOT / "data/desk/desk.sqlite"
NY = ZoneInfo("America/New_York")
ROOTS = {
    "MNQ": "NQ",
    "NQ": "NQ",
    "MES": "ES",
    "ES": "ES",
    "MGC": "GC",
    "GC": "GC",
    "MYM": "YM",
    "YM": "YM",
    "MCL": "CL",
    "CL": "CL",
}
FEES = {
    "MNQ": 1.5,
    "NQ": 4.5,
    "MES": 1.5,
    "ES": 4.5,
    "MGC": 1.5,
    "GC": 4.5,
    "MYM": 1.5,
    "YM": 4.5,
    "MCL": 1.5,
    "CL": 4.5,
}


def journal_id(plan):
    # Historical combined reviews retain their original links. New fills own their Journal.
    return plan.get("journalId") or plan["id"]


def entry_day(plan):
    return journal_day(datetime.fromtimestamp(plan["opened"] / 1000, NY))


def stamp():
    return datetime.now(timezone.utc).isoformat()


def milliseconds(s):
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)


def product(name):
    return re.sub(r"[FGHJKMNQUVXZ]\d{1,4}$", "", name)


def pack(x):
    return json.dumps(x, ensure_ascii=False, allow_nan=False)


def positive(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def setup(c):
    c.executescript("""CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, body TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY,body TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY,body TEXT NOT NULL,status TEXT NOT NULL,result TEXT);
    CREATE TABLE IF NOT EXISTS fills(account INTEGER,id INTEGER,body TEXT NOT NULL,PRIMARY KEY(account,id));
    CREATE TABLE IF NOT EXISTS bars(contract TEXT,t INTEGER,body TEXT NOT NULL,PRIMARY KEY(contract,t));""")


@contextmanager
def db(path=None):
    p = path or PATH
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    c = sqlite3.connect(p, timeout=20)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
        setup(c)
        yield c
        c.commit()
    finally:
        c.close()
    p.chmod(0o600)


def read(c, table, key, default=None):
    row = c.execute(
        "SELECT body FROM " + table + " WHERE " + ("k" if table == "state" else "id") + "=?", (key,)
    ).fetchone()
    return json.loads(row[0]) if row else default


def put(c, table, key, body):
    k = "k" if table == "state" else "id"
    c.execute(
        f"INSERT INTO {table}({k},body) VALUES(?,?) ON CONFLICT({k}) DO UPDATE SET body=excluded.body",
        (key, pack(body)),
    )


def sizing(contract, quote, side, stop, budget, fraction=1):
    if (
        side not in (1, -1)
        or fraction not in (1, 0.5)
        or not positive(stop)
        or not positive(budget)
        or budget > 100000
    ):
        raise BrokerError("止损或风险预算无效")
    entry = quote.get("bestAsk" if side == 1 else "bestBid")
    tick = contract["tickSize"]
    point = contract["tickValue"] / tick
    if not positive(entry):
        raise BrokerError("尚无买卖报价")
    if abs(round(stop / tick) * tick - stop) > 1e-6:
        raise BrokerError("止损价不符合最小跳动")
    distance = (entry - stop) * side
    if distance < tick - 1e-7:
        raise BrokerError("止损需位于入场价的亏损方向")
    # One tick is reserved for execution movement; actual fills remain authoritative.
    unit = (distance + tick) * point + FEES[product(contract["name"])]
    full = min(20, math.floor((budget + 1e-8) / unit))
    qty = full if fraction == 1 else full // 2
    if qty < 1:
        raise BrokerError("预算不足 1 手")
    return dict(qty=qty, entry=entry, unit=unit, point=point, tick=tick)


def bracket_orders(entry, stop, target, tick, side):
    """ProjectX brackets are signed price offsets from the entry fill, not distances."""
    if side not in (1, -1) or not all(positive(x) for x in (entry, stop, target, tick)):
        raise BrokerError("保护委托参数无效")
    sl = round((stop - entry) / tick)
    tp = round((target - entry) / tick)
    if sl * side >= 0 or tp * side <= 0:
        raise BrokerError("SL / TP 方向无效")
    return dict(stopLossBracket=dict(ticks=sl, type=4), takeProfitBracket=dict(ticks=tp, type=1))


def addition_target(position, entry, qty, multiple, tick):
    target = position["target"]
    if multiple:
        average = (position["entry"] * position["qty"] + entry * qty) / (position["qty"] + qty)
        target = r_target(average, position["stop"], position["side"], multiple, tick)
    if not positive(target) or (target - entry) * position["side"] < tick - 1e-7:
        raise BrokerError("加仓后的 TP 已越过当前价格，不能加仓")
    return target


def target_multiple(plan, position):
    multiple = plan.get("target_r", plan.get("entry_bracket", {}).get("multiple", 0))
    job = (
        plan.get("addition", {})
        if plan.get("addition", {}).get("phase") == "done"
        else plan.get("lastAddition", plan.get("entry_bracket", {}))
    )
    # Respect a TP edited outside this app as well as an explicit in-app price amendment.
    if (
        job.get("target") is not None
        and position.get("target") is not None
        and abs(job["target"] - position["target"]) > 1e-7
    ):
        return 0
    return multiple


def refill_basis(plan, position, fills):
    """Freeze capacity at the actual quantity before the first exit, never total buys."""
    held = 0
    cap = None
    fees = loss = 0.0
    opening = 0 if plan["side"] == 1 else 1
    if position["side"] != plan["side"]:
        raise BrokerError("持仓方向待核对")
    for fill in sorted(fills, key=lambda f: (datetime.fromisoformat(f["creationTimestamp"]), f["id"])):
        qty = fill["size"]
        if type(qty) is not int or qty <= 0 or fill.get("side") not in (0, 1):
            raise BrokerError("成交方向或数量待核对")
        fees += abs(fill.get("fees") or 0) + abs(fill.get("commissions") or 0)
        if fill["side"] == opening:
            held += qty
        else:
            if cap is None:
                cap = held
            if fill.get("profitAndLoss") is None or not math.isfinite(fill["profitAndLoss"]):
                raise BrokerError("减仓盈亏待核对")
            loss += max(0, -fill["profitAndLoss"])
            held -= qty
        if held <= 0 or (cap is not None and held > cap):
            raise BrokerError("本笔成交顺序待核对")
    if held != position["qty"]:
        raise BrokerError("成交与持仓数量待核对")
    if cap is None:
        return None, 0
    # Existing open lots already reserve their round-trip fees in addition_size.
    fee = FEES[plan["symbol"]]
    closed = plan["entry_qty"] - held
    spent = loss + max(closed * fee, fees - held * fee / 2)
    if not math.isfinite(fees) or not math.isfinite(spent):
        raise BrokerError("已用风险待核对")
    return cap, spent


def addition_size(contract, quote, position, multiple=0, *, cap=None, spent=0):
    """Use the original budget, without spending unrealized profits as new risk."""
    side = position["side"]
    stop = position["stop"]
    tick = contract["tickSize"]
    point = contract["tickValue"] / tick
    fee = FEES[product(contract["name"])]
    used = (max(0, (position["entry"] - stop) * side) * point + fee) * position["qty"]
    if cap is not None:
        used += spent
        if position["qty"] >= cap:
            raise BrokerError("已恢复原手数")
    available = (min(position["budget"], 250) if cap is not None else position["budget"]) - used
    if available <= 0:
        raise BrokerError("剩余风险预算不足 1 手")
    size = sizing(contract, quote, side, stop, available)
    size["qty"] = min(size["qty"], min(cap or 20, 20) - position["qty"])
    if size["qty"] < 1:
        raise BrokerError("已达到仓位上限")
    size["target"] = addition_target(position, size["entry"], size["qty"], multiple, tick)
    size["risk"] = used + size["unit"] * size["qty"]
    return size


def order_remaining(order):
    return max(0, order["size"] - (order.get("fillVolume") or 0))


def r_target(entry, stop, side, multiple, tick):
    distance = (entry - stop) * side
    if not all(positive(v) for v in (entry, stop, tick, multiple)) or distance <= 0:
        raise BrokerError("实际成交价已越过初始止损，无法计算 R 止盈")
    price = entry + side * distance * multiple
    # Weighted entry averages can fall between ticks. Round outward to retain at least the requested R.
    ticks = math.ceil(price / tick - 1e-8) if side == 1 else math.floor(price / tick + 1e-8)
    return round(ticks * tick, 10)


def risk_snapshot(plan, position, orders):
    if plan.get("status") == "closed":
        return dict(amount=0.0, qty=0, stops=[])
    if not position:
        return dict(amount=None, qty=0, stops=[])
    ids = {pair["sl"] for pair in plan.get("pairs", [])}
    stops = [
        o
        for o in orders
        if o["id"] in ids
        and o["contractId"] == plan.get("contractId")
        and o["type"] == 4
        and o["status"] == 1
        and o["side"] == (1 if plan.get("side") == 1 else 0)
    ]
    levels = sorted(
        [dict(price=o["stopPrice"], qty=order_remaining(o)) for o in stops],
        key=lambda x: (x["price"], x["qty"]),
    )
    covered = sum(x["qty"] for x in levels) == position["size"]
    amount = None
    if covered and not plan.get("external_change") and positive(plan.get("point")):
        amount = round(
            sum(
                max(0, (position["averagePrice"] - x["price"]) * plan["side"]) * plan["point"] * x["qty"]
                for x in levels
            ),
            2,
        )
    return dict(amount=amount, qty=position["size"], stops=levels)


def entry_gate(plan):
    if plan.get("status") != "plan" or not any(
        i.get("url") and i.get("caption", "").strip() for i in plan.get("images", [])
    ):
        raise BrokerError("先添加截图及说明")
    if plan.get("grade") not in ("A+", "A", "B"):
        raise BrokerError("B 级以下禁止开仓")
    if not plan.get("entry_emotions") and not plan.get("custom_emotion", "").strip():
        raise BrokerError("先记录开单情绪")
    if plan.get("entry_confidence") not in ("有信心", "一般", "没信心"):
        raise BrokerError("先选择开单信心")


class Service:
    def __init__(self, client=None, path=None, start=True):
        self.client = client or Client()
        self.path = path or PATH
        self.lock = threading.RLock()
        self.action_lock = threading.Lock()
        self.reconcile_lock = threading.RLock()
        self.account = None
        self.accounts = []
        self.accounts_at = 0
        self.market_generation = 0
        self.contracts = []
        self.contract = None
        self.chart_contract = None
        self.chart_quote = {}
        self.quote = {}
        self.quote_at = 0
        self.positions = []
        self.orders = []
        self.fills = []
        self.order_history = []
        self.user_hub = None
        self.market_hub = None
        self.synced = 0
        self.error = "正在连接 TopstepX"
        self.busy = False
        self.ready = threading.Event()
        self.dirty = threading.Event()
        self.bar_cache = []
        self.last_bars = 0
        self.mfe_tracker = trade_mfe.Tracker()
        self.background = False
        self.account_watchers = {}
        self.last_background_sync = 0
        if start:
            threading.Thread(target=self.run, daemon=True, name="topstep-desk").start()

    def db(self):
        return db(self.path)

    def workspace_key(self):
        return (
            "workspace:" + str(self.account["id"]) + ":" + self.contract["id"]
            if self.account and self.contract
            else None
        )

    def current(self):
        with self.db() as c:
            key = self.workspace_key()
            ident = read(c, "state", key) if key else None
            if not ident and self.account:
                ident = read(c, "state", "active:" + str(self.account["id"]))
            if not ident and not self.background:
                ident = read(c, "state", "active")
            p = read(c, "plans", ident) if ident else None
            if p and self.account and p.get("accountId") not in (None, self.account["id"]):
                return None
            if (
                p
                and self.contract
                and (
                    p.get("contractId")
                    and p["contractId"] != self.contract["id"]
                    or p["symbol"] != product(self.contract["name"])
                )
            ):
                return None
            return p

    def save(self, p):
        with self.db() as c:
            put(c, "plans", p["id"], p)

    def select_plan(self, p, *, previous=None):
        if self.account and p.get("accountId") is None:
            p["accountId"] = self.account["id"]
        if self.contract and p.get("contractId") is None:
            p["contractId"] = self.contract["id"]
        with self.db() as c:
            # The archived plan and the next active workspace must change together.
            if previous is not None:
                put(c, "plans", previous["id"], previous)
            put(c, "plans", p["id"], p)
            if self.workspace_key():
                put(c, "state", self.workspace_key(), p["id"])
            if not self.background:
                put(c, "state", "active", p["id"])
                if self.account:
                    put(c, "state", "active:" + str(self.account["id"]), p["id"])

    def new_plan(self, *, previous=None, reuse=None):
        p = dict(
            id=secrets.token_hex(12),
            status="plan",
            accountId=self.account["id"] if self.account else None,
            contractId=self.contract["id"] if self.contract else None,
            symbol=product(self.contract["name"]) if self.contract else "MNQ",
            images=[],
            grade="",
            in_system=True,
            entry_emotions=[],
            entry_confidence="",
            custom_emotion="",
            version=0,
            created=stamp(),
            parents=[],
            pairs=[],
            events=[],
        )
        if reuse and reuse.get("continuePlan"):
            p["setupSource"] = journal_id(reuse)
            # Snapshot annotations immediately, away from the next order's critical path.
            # If the Journal is busy, materialize the copy on the first edit or entry.
            try:
                source = self.journal(p["setupSource"])
                if source:
                    self.copy_setup(p, source, datetime.now(NY))
            except (ValueError, sqlite3.Error):
                pass
        self.select_plan(p, previous=previous)
        return p

    def record_external(self, b):
        # Journal-only handoff. Never claim ownership of an external position or
        # invent order IDs, quantities, prices or P&L for broker analytics.
        with self.lock:
            p = self.current()
            if not p or b.get("planId") != p["id"] or b.get("accountId") != p.get("accountId"):
                raise BrokerError("账户或计划已切换，请核对当前草稿")
            if p["status"] != "plan" or p.get("entry_qty") or p.get("parents") or self.has_uncertain_action():
                raise BrokerError("当前计划已有委托或成交待核对")
            entry = self.draft_entry(p)
            if not entry or entry["version"] != b.get("version"):
                raise BrokerError("草稿尚未保存或已更新，请核对后重试")
            recorded = stamp()
            when = datetime.fromisoformat(recorded).astimezone(NY)
            entry = self.ensure_review(p, entry, when)
            if entry["day"] != journal_day(when) and not entry.get("broker_links"):
                entry = trade_journal.save(dict(entry, day=journal_day(when), time=when.strftime("%H:%M")))[
                    "entry"
                ]
            p.update(status="external", recorded=recorded, continuePlan=True)
            self.new_plan(previous=p, reuse=p)
            return dict(day=entry["day"], journalId=journal_id(p))

    def switch_blocked(self):
        if self.has_uncertain_action():
            return True
        with self.db() as c:
            plans = [json.loads(r[0]) for r in c.execute("SELECT body FROM plans")]
        return any(
            p.get("accountId") == (self.account or {}).get("id")
            and (
                p["status"] in ("submitting", "uncertain")
                or p.get("reduction", {}).get("phase") in ("await_fill", "resize", "blocked")
                or p.get("addition", {}).get("phase") in ("await_fill", "protect", "blocked")
                or p.get("entry_bracket", {}).get("phase") in ("await_fill", "protect", "blocked")
            )
            for p in plans
        )

    def activate_contract(self, contract):
        old = self.current()
        if old:
            self.select_plan(old)
        self.contract = contract
        self.bar_cache = []
        self.last_bars = 0
        restored = self.current()
        if restored and restored["status"] not in ("scratch", "closed", "external"):
            self.select_plan(restored)
        else:
            self.new_plan(reuse=restored)
        with self.db() as c:
            put(c, "state", "contract", contract["id"])
            put(c, "state", "contract:" + str(self.account["id"]), contract["id"])
        self.start_market()

    def draft_entry(self, p):
        # Older unexecuted plans used journalId to point at the last trade.
        if p["status"] == "plan" and p.get("journalId"):
            p["setupSource"] = p.pop("journalId")
        own = self.journal(journal_id(p))
        if not own and p["status"] == "plan" and p.get("setupSource"):
            return self.journal(p["setupSource"])
        return own

    def copy_setup(self, p, entry, when):
        fields = {
            k: entry.get(k)
            for k in ("images", "grade", "entry_emotions", "entry_confidence", "custom_emotion")
        }
        values = dict(
            fields,
            id=p["id"],
            version=0,
            day=journal_day(when),
            time=when.strftime("%H:%M"),
            symbol=ROOTS.get(p["symbol"], p["symbol"]),
            in_system=True,
        )
        fresh = trade_journal.save(values, inherit_images=entry)["entry"]
        p.update(linkedCount=0, notes="", version=fresh["version"])
        return fresh

    def ensure_review(self, p, entry, when):
        if entry["id"] == p["id"]:
            return entry
        fresh = self.copy_setup(p, entry, when)
        self.save(p)
        return fresh

    def from_journal(self, p):
        j = self.draft_entry(p)
        if j:
            for key in (
                "grade",
                "entry_emotions",
                "entry_confidence",
                "custom_emotion",
                "in_system",
                "notes",
            ):
                p[key] = j.get(key)
            p["images"] = [
                dict(url="/images/" + i["name"], name=i["name"], caption=i.get("caption", ""))
                for i in j["images"]
            ]
            p["version"] = j["version"]
            if p["status"] == "plan" and j["id"] != p["id"]:
                p.update(notes="", linkedCount=0)
            else:
                p["linkedCount"] = len(j["broker_links"])
        elif p.get("journalId") or p.get("setupSource"):
            # A removed review cannot authorize a new order from an old snapshot.
            p.update(images=[], grade="", version=0, linkedCount=0)
        return p

    def save_plan(self, body):
        if self.busy:
            raise BrokerError("委托处理中，请稍后记录")
        with self.reconcile_lock, self.lock:
            p = self.current()
            if not p or body.get("id") != p["id"]:
                raise BrokerError("当前计划已变化，请刷新")
            if p["status"] not in ("plan", "execution"):
                raise BrokerError("正在核对成交，请稍后记录")
            old = self.draft_entry(p)
            if body.get("version") != (old["version"] if old else 0):
                raise BrokerError("Journal 已在其他页面修改，请刷新后继续")
            if body.get("status", p["status"]) != p["status"]:
                raise BrokerError("请刷新后使用 Scratch 按钮放弃计划")
            images = body.get("images", [])
            if len(images) > 12:
                raise BrokerError("每笔最多 12 张图片")
            cleaned = []
            for image in images:
                url = image.get("url", "")
                caption = image.get("caption", "")
                if url.startswith("data:image/"):
                    cleaned.append(dict(data=url.split(",", 1)[1], caption=caption))
                elif image.get("name"):
                    cleaned.append(dict(name=image["name"], caption=caption))
                else:
                    raise BrokerError("图片尚未保存，请重新添加")
            now = datetime.now(NY)
            if (p.get("journalId") or p.get("setupSource")) and not old:
                raise BrokerError("原复盘已删除，请 Scratch 后重新填写")
            if p["status"] == "plan" and old:
                original = old
                old = self.ensure_review(p, old, now)
                if old is not original and body.get("notes") == original.get("notes"):
                    body = dict(body, notes="")
            # Keep the first note time within a session, not a stale plan's creation date.
            fresh = not old or (
                p["status"] == "plan" and not old.get("broker_links") and old["day"] != journal_day(now)
            )
            values = dict(
                old or {},
                id=journal_id(p),
                version=old["version"] if old else body["version"],
                day=journal_day(now) if fresh else old["day"],
                time=now.strftime("%H:%M") if fresh else old["time"],
                symbol=ROOTS.get(p["symbol"], p["symbol"]),
                images=cleaned,
            )
            for key in ("grade", "entry_emotions", "entry_confidence", "custom_emotion", "in_system"):
                values[key] = body.get(key, values.get(key))
            if p["status"] == "plan" and not p.get("journalId"):
                values["in_system"] = True
            values["notes"] = body.get("notes", values.get("notes", ""))
            # Editing only the ticket does not change the Journal.
            fields = (
                "grade",
                "entry_emotions",
                "entry_confidence",
                "custom_emotion",
                "in_system",
                "notes",
                "day",
                "time",
            )
            if (
                not old
                or any(values[k] != old.get(k) for k in fields)
                or cleaned != [dict(name=i["name"], caption=i.get("caption", "")) for i in old["images"]]
            ):
                trade_journal.save(values)
            p["ticket"] = body.get("ticket", {})
            self.save(p)
            return self.from_journal(p)

    def journal(self, ident):
        with journal_app.db() as c:
            trade_journal.setup(c)
            row = c.execute(
                "SELECT * FROM trade_journal WHERE id=? AND deleted_at IS NULL", (ident,)
            ).fetchone()
            return trade_journal.unpack(row) if row else None

    def run(self):
        while True:
            try:
                if self.account is None:
                    self.connect()
                self.reconcile()
                if time.time() - self.accounts_at > 60:
                    self.refresh_accounts()
                if time.time() - self.last_background_sync >= 5:
                    self.sync_background_accounts()
                if time.time() - self.last_bars > 30:
                    self.fetch_bars()
                self.error = ""
            except Exception as exc:
                self.error = str(exc) if isinstance(exc, BrokerError) else "数据同步失败，正在重试"
            self.dirty.wait(5)
            self.dirty.clear()

    def sync_background_accounts(self):
        with self.reconcile_lock:
            self.last_background_sync = time.time()
            for account in self.accounts:
                if self.account and account["id"] == self.account["id"]:
                    continue
                watcher = self.account_watchers.get(account["id"])
                if watcher is None:
                    watcher = Service(self.client, self.path, start=False)
                    watcher.background = True
                    watcher.mfe_tracker = self.mfe_tracker
                    watcher.account = account
                    watcher.reconcile_lock = self.reconcile_lock
                    self.account_watchers[account["id"]] = watcher
                watcher.account = account
                try:
                    p = watcher.current()
                    if not watcher.contracts:
                        watcher.contracts = self.client.call(
                            "Contract/available", dict(live=not account["simulated"])
                        )["contracts"]
                    with self.db() as c:
                        chosen = read(c, "state", "contract:" + str(account["id"]))
                    cid = (p or {}).get("contractId") or chosen
                    watcher.contract = next((x for x in watcher.contracts if x["id"] == cid), None)
                    watcher.reconcile()
                    watcher.error = ""
                except Exception as exc:
                    watcher.error = str(exc) if isinstance(exc, BrokerError) else "账户同步失败，正在重试"

    def account_snapshots(self):
        result = []
        for a in self.accounts:
            source = (
                self if self.account and a["id"] == self.account["id"] else self.account_watchers.get(a["id"])
            )
            if source:
                result.append(
                    dict(
                        id=a["id"],
                        positions=[
                            {k: p.get(k) for k in ("contractId", "size", "type")} for p in source.positions
                        ],
                        orderCount=len(source.orders),
                        synced=source.synced,
                        error=source.error,
                    )
                )
        return result

    def choose_account(self, accounts):
        eligible = [a for a in accounts if a.get("canTrade") and a.get("isVisible", True)]
        with self.db() as c:
            preferred = read(c, "state", "account")
            if preferred is None:
                history = [json.loads(r[0]) for r in c.execute("SELECT body FROM plans")]
                history = sorted(
                    (p for p in history if p.get("accountId")),
                    key=lambda p: p.get("submitted", ""),
                    reverse=True,
                )
                if history:
                    preferred = history[0]["accountId"]
        if preferred is not None:
            selected = next((a for a in eligible if a["id"] == preferred), None)
            if not selected:
                raise BrokerError("原交易账户当前不可用，未切换到其他账户")
            return selected
        if len(eligible) != 1:
            raise BrokerError("需要在设置中指定交易账户")
        return eligible[0]

    def refresh_accounts(self):
        accounts = self.client.call("Account/search", dict(onlyActiveAccounts=True))["accounts"]
        with self.lock:
            self.accounts = [
                {k: a.get(k) for k in ("id", "name", "simulated", "balance", "canTrade")}
                for a in accounts
                if a.get("isVisible", True)
            ]
            self.accounts_at = time.time()
        return accounts

    def connect(self):
        accounts = self.refresh_accounts()
        with self.reconcile_lock:
            if self.account is not None:
                return
            a = self.choose_account(accounts)
            self.activate_account(a)

    def activate_account(self, a):
        contracts = self.client.call("Contract/available", dict(live=not a["simulated"]))["contracts"]
        contracts = [x for x in contracts if x.get("activeContract") and product(x["name"]) in ROOTS]
        if not contracts:
            raise BrokerError("账户没有可用合约")
        with self.lock:
            old = self.current()
            if old and self.account:
                self.select_plan(old)
            with self.db() as c:
                chosen = read(c, "state", "contract:" + str(a["id"]), read(c, "state", "contract"))
                put(c, "state", "account", a["id"])
            if self.user_hub:
                self.user_hub.stop.set()
            self.account = a
            self.contracts = contracts
            self.contract = None
            self.positions = []
            self.orders = []
            self.fills = []
            self.order_history = []
            self.synced = 0
            self.error = ""
            contract = next(
                (x for x in contracts if x["id"] == chosen),
                next((x for x in contracts if product(x["name"]) == "MNQ"), contracts[0]),
            )
            self.activate_contract(contract)
            self.user_hub = Hub(
                self.client,
                "user",
                [("SubscribeAccounts", [])]
                + [(t, [a["id"]]) for t in ("SubscribeOrders", "SubscribePositions", "SubscribeTrades")],
                self.user_event,
            )
            self.ready.set()

    def switch_account(self, b):
        with self.reconcile_lock:
            if self.account:
                self.reconcile()
            p = self.current()
            if b.get("planId") != (p["id"] if p else None):
                raise BrokerError("计划已变化，请刷新后切换账户")
            if self.switch_blocked():
                raise BrokerError("委托正在提交或核对，暂不能切换")
            accounts = self.refresh_accounts()
            selected = next(
                (
                    a
                    for a in accounts
                    if a["id"] == b.get("targetAccountId") and a.get("canTrade") and a.get("isVisible", True)
                ),
                None,
            )
            if not selected:
                raise BrokerError("该账户当前不可交易")
            if self.account and selected["id"] == self.account["id"]:
                return dict(ok=True)
            self.activate_account(selected)
            self.reconcile()
            self.fetch_bars()
            return dict(ok=True, plan=self.current())

    def has_uncertain_action(self):
        aid = self.account["id"] if self.account else None
        with self.db() as c:
            for row in c.execute("SELECT body FROM actions WHERE status='uncertain'"):
                b = json.loads(row[0])
                p = read(c, "plans", b.get("planId"))
                if b.get("accountId", (p or {}).get("accountId")) == aid:
                    return True
        return False

    def user_event(self, target, args):
        self.dirty.set()

    def start_market(self):
        if self.market_hub and hasattr(self.market_hub, "stop"):
            self.market_hub.stop.set()
        self.market_generation += 1
        generation = self.market_generation
        self.quote = {}
        self.quote_at = 0
        root = ROOTS[product(self.contract["name"])]
        re.sub(r"^[A-Z]+(?=[FGHJKMNQUVXZ]\d)", "", self.contract["name"])
        self.chart_contract = next(
            (
                c
                for c in self.contracts
                if product(c["name"]) == root
                and c["name"][len(root) :] == self.contract["name"][len(product(self.contract["name"])) :]
            ),
            self.contract,
        )
        self.chart_quote = {}
        ids = list(dict.fromkeys([self.contract["id"], self.chart_contract["id"]]))
        self.market_hub = Hub(
            self.client,
            "market",
            [("SubscribeContractQuotes", [i]) for i in ids],
            lambda t, a: self.market_event(t, a) if generation == self.market_generation else None,
        )

    def market_event(self, target, args):
        if target != "GatewayQuote" or len(args) < 2:
            return
        ident, data = args[0], args[-1]
        if not isinstance(data, dict):
            return
        with self.lock:
            if ident == self.contract["id"]:
                self.quote.update(data)
                self.quote_at = time.time()
                ts = data.get("timestamp") or data.get("lastUpdated")
                if positive(data.get("lastPrice")) and ts:
                    try:
                        self.mfe_tracker.observe(ident, milliseconds(ts), data["lastPrice"])
                    except (TypeError, ValueError, AttributeError):
                        pass
            if ident == self.chart_contract["id"]:
                self.chart_quote.update(data)
                price = data.get("lastPrice")
                ts = data.get("timestamp") or data.get("lastUpdated")
                if positive(price) and ts and self.bar_cache:
                    t = milliseconds(ts) // 60000 * 60
                    last = self.bar_cache[-1]
                    if t == last["time"]:
                        self.bar_cache[-1] = dict(
                            last, close=price, high=max(last["high"], price), low=min(last["low"], price)
                        )
                    elif t > last["time"] and t - last["time"] <= 120:
                        self.bar_cache.append(
                            dict(time=t, open=price, high=price, low=price, close=price, volume=0)
                        )

    def tradable(self):
        if not self.ready.is_set():
            return "正在连接账户"
        if not self.market_hub or not self.market_hub.connected or time.time() - self.quote_at > 5:
            return "等待实时买卖报价"
        if time.time() - self.synced > 15:
            return "等待持仓与委托同步"
        ts = self.quote.get("timestamp") or self.quote.get("lastUpdated")
        try:
            if not ts or abs(time.time() - milliseconds(ts) / 1000) > 10:
                return "行情已过期"
        except (ValueError, TypeError):
            return "行情时间无效"
        if (
            not positive(self.quote.get("bestBid"))
            or not positive(self.quote.get("bestAsk"))
            or self.quote["bestAsk"] < self.quote["bestBid"]
        ):
            return "买卖报价无效"
        return ""

    def fetch_bars(self):
        if not self.contract:
            return
        generation = self.market_generation
        ident = self.chart_contract["id"]
        end = datetime.now(timezone.utc)
        with self.db() as c:
            latest = c.execute("SELECT MAX(t) FROM bars WHERE contract=?", (ident,)).fetchone()[0]
        start = datetime.fromtimestamp(latest - 120, timezone.utc) if latest else end - timedelta(days=3)
        rows = self.client.call(
            "History/retrieveBars",
            dict(
                contractId=ident,
                live=not self.account["simulated"],
                startTime=start.isoformat(),
                endTime=end.isoformat(),
                unit=2,
                unitNumber=1,
                limit=10000,
                includePartialBar=True,
            ),
        )["bars"]
        with self.db() as c:
            for r in rows:
                b = dict(
                    time=milliseconds(r["t"]) // 1000,
                    open=r["o"],
                    high=r["h"],
                    low=r["l"],
                    close=r["c"],
                    volume=r["v"],
                )
                c.execute(
                    "INSERT INTO bars VALUES(?,?,?) ON CONFLICT(contract,t) DO UPDATE SET body=excluded.body",
                    (ident, b["time"], pack(b)),
                )
            allbars = [
                json.loads(r[0])
                for r in c.execute(
                    "SELECT body FROM bars WHERE contract=? ORDER BY t DESC LIMIT 20000", (ident,)
                )
            ][::-1]
        if self.market_generation == generation and self.chart_contract["id"] == ident:
            self.bar_cache = allbars
            self.last_bars = time.time()

    def reconcile(self, prepare_open=False):
        if not self.account:
            return
        with self.reconcile_lock:
            aid = self.account["id"]
            start = (
                datetime.now(NY).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
            )
            self.current()
            with self.db() as c:
                pending = [json.loads(r[0]) for r in c.execute("SELECT body FROM plans")]
            reviews = [
                p
                for p in pending
                if p.get("accountId") == aid and p.get("journalPending") and p["status"] == "closed"
            ]
            pending = [
                p
                for p in pending
                if p.get("accountId") == aid
                and p.get("submitted")
                and p["status"] in ("execution", "submitting", "uncertain", "rejected")
            ]
            for p in pending:
                start = min(start, datetime.fromisoformat(p["submitted"]) - timedelta(minutes=1))
            calls = [
                ("Position/searchOpen", dict(accountId=aid), "positions"),
                ("Order/searchOpen", dict(accountId=aid), "orders"),
                ("Trade/search", dict(accountId=aid, startTimestamp=start.isoformat()), "trades"),
            ]
            need_history = prepare_open or bool(pending)
            if need_history:
                calls.append(
                    ("Order/search", dict(accountId=aid, startTimestamp=start.isoformat()), "orders")
                )
            if prepare_open:
                calls.append(("Account/search", dict(onlyActiveAccounts=True), "accounts"))
            # Only independent read requests run together; broker mutations stay serialized.
            with ThreadPoolExecutor(max_workers=5, thread_name_prefix="desk-read") as pool:
                futures = [pool.submit(self.client.call, endpoint, body) for endpoint, body, _ in calls]
                results = [future.result()[key] for future, (_, _, key) in zip(futures, calls)]
            positions, orders, trades = results[:3]
            history = results[3] if need_history else []
            with self.db() as c:
                for row in trades:
                    c.execute(
                        "INSERT INTO fills VALUES(?,?,?) ON CONFLICT(account,id) DO UPDATE SET body=excluded.body",
                        (aid, row["id"], pack(row)),
                    )
                fills = [
                    json.loads(r[0]) for r in c.execute("SELECT body FROM fills WHERE account=?", (aid,))
                ]
            with self.lock:
                self.positions = positions
                self.orders = orders
                self.fills = [t for t in fills if not t.get("voided")]
                self.order_history = history
                self.synced = time.time()
                for p in pending:
                    self.settle(p)
                self.resolve_actions()
                if not self.busy and not prepare_open:
                    for closed in reviews:
                        self.finish_review(closed)
            return results[-1] if prepare_open else None

    def resolve_actions(self):
        with self.db() as c:
            rows = c.execute("SELECT * FROM actions WHERE status IN ('uncertain','pending')").fetchall()
            orders = {o["id"]: o for o in self.order_history + self.orders}
            for row in rows:
                b = json.loads(row["body"])
                p = read(c, "plans", b.get("planId"))
                intent = read(c, "state", "intent:" + row["id"], {})
                if b.get("accountId", (p or {}).get("accountId")) not in (None, self.account["id"]):
                    continue
                resolved = False
                if b.get("action") == "open" and p:
                    resolved = (
                        bool(p.get("parents"))
                        and all(x.get("id") and x.get("status") in (2, 3, 4, 5) for x in p["parents"])
                        and p.get("entry_bracket", {}).get("phase")
                        not in ("await_fill", "protect", "blocked")
                    )
                elif b.get("action") == "flatten" and p:
                    resolved = p.get("status") == "closed"
                elif (
                    b.get("action") == "reduce" and p and p.get("reduction", {}).get("requestId") == row["id"]
                ):
                    resolved = p["reduction"]["phase"] == "done"
                elif b.get("action") == "add" and p and p.get("addition", {}).get("requestId") == row["id"]:
                    resolved = p["addition"]["phase"] in ("done", "rejected")
                elif b.get("action") in ("amend", "reduce") and intent.get("orders"):
                    resolved = all(
                        oid in orders
                        and (
                            orders[oid]["status"] in (2, 3, 4, 5)
                            or abs((orders[oid].get(intent["field"]) or 0) - intent["price"]) < 1e-7
                        )
                        for oid in intent["orders"]
                    )
                if resolved and not self.busy:
                    c.execute(
                        "UPDATE actions SET status='done',result=? WHERE id=?",
                        (pack(dict(ok=True, message="已根据券商状态核对")), row["id"]),
                    )

    def settle(self, p):
        if p.get("accountId") != self.account["id"]:
            raise BrokerError("计划与当前账户不一致，已停止同步")
        if "entry_fraction" not in p:
            # Migrate from the submitted order, never from the now-editable ticket or remaining size.
            with self.db() as c:
                attempts = c.execute(
                    "SELECT body FROM actions WHERE status IN ('done','uncertain') ORDER BY rowid DESC"
                ).fetchall()
            opening = next(
                (
                    b
                    for r in attempts
                    if (b := json.loads(r[0])).get("action") == "open" and b.get("planId") == p["id"]
                ),
                None,
            )
            if opening:
                p["entry_fraction"] = opening.get("fraction", 1)
        # Recover parent IDs by their unique tags after a transport failure or process restart.
        tags = {x["tag"] for x in p.get("parents", [])}
        for order in self.order_history:
            if order.get("customTag") in tags:
                parent = next(x for x in p["parents"] if x["tag"] == order["customTag"])
                parent["id"] = order["id"]
                parent["status"] = order["status"]
                if order.get("fillVolume") is not None:
                    parent["filled_qty"] = order["fillVolume"]
        if p.get("closing_since"):
            known = {x.get("id") for x in p["parents"]} | {
                v for pair in p["pairs"] for v in (pair["sl"], pair["tp"])
            }
            candidates = [
                o
                for o in self.order_history
                if o["contractId"] == p["contractId"]
                and o["type"] == 2
                and o["side"] == (1 if p["side"] == 1 else 0)
                and o["id"] not in known
                and milliseconds(o["creationTimestamp"]) >= milliseconds(p["closing_since"]) - 1500
            ]
            if len(candidates) == 1:
                p["close_ids"] = list(set(p.get("close_ids", []) + [candidates[0]["id"]]))
        entries = [f for f in self.fills if f["orderId"] in {x.get("id") for x in p.get("parents", [])}]
        if (
            p["status"] == "rejected"
            and not self.busy
            and not self.positions
            and not self.orders
            and not entries
            and p.get("parents")
            and all(x.get("id") and x.get("status") == 5 for x in p["parents"])
        ):
            # Only a broker-confirmed rejection restores the same editable plan.
            # Keep the audit and use a new tag on the next explicit user submission.
            p.setdefault("rejected_attempts", []).append(
                dict(parents=p["parents"], submitted=p.get("submitted"))
            )
            p["parents"] = []
            p["pairs"] = []
            p["status"] = "plan"
            if "entry_bracket" in p:
                p["entry_bracket"]["phase"] = "rejected"
            p.pop("submitted", None)
            self.save(p)
            return
        if entries:
            # Account started flat and this plan owns all its opening orders. Broker-side
            # manual closes can be associated only until an unrelated opening fill appears.
            entry_ids = {x.get("id") for x in p["parents"]}
            first = min(milliseconds(x["creationTimestamp"]) for x in entries)
            remaining = 0
            extra = False
            closes = set(p.get("close_ids", []))
            sequence = sorted(
                (
                    f
                    for f in self.fills
                    if f["contractId"] == p["contractId"] and milliseconds(f["creationTimestamp"]) >= first
                ),
                key=lambda f: (milliseconds(f["creationTimestamp"]), f["id"]),
            )
            for f in sequence:
                if f["side"] == (0 if p["side"] == 1 else 1):
                    if f["orderId"] not in entry_ids:
                        extra = True
                        break
                    remaining += f["size"]
                elif 0 < f["size"] <= remaining:
                    closes.add(f["orderId"])
                    remaining -= f["size"]
                    if remaining == 0:
                        break
                else:
                    extra = True
                    break
            p["close_ids"] = list(closes)
            p["external_change"] = extra
            p["status"] = "execution"
            p["entry_qty"] = sum(f["size"] for f in entries)
            p["entry"] = sum(f["price"] * f["size"] for f in entries) / p["entry_qty"]
            p["opened"] = min(milliseconds(f["creationTimestamp"]) for f in entries)
        pos = next(
            (x for x in self.positions if x["contractId"] == p.get("contractId") and x.get("size", 0) > 0),
            None,
        )
        # Recover native child IDs after a submit timeout/restart without resending the entry.
        for parent in p.get("parents", []):
            if not any(f["orderId"] == parent.get("id") for f in entries) or any(
                pair["parent"] == parent.get("id") for pair in p.get("pairs", [])
            ):
                continue
            before = set(parent.get("bracket_before", p.get("bracket_before", [])))
            candidates = {o["id"]: o for o in self.order_history + self.orders}
            owned = {oid for pair in p.get("pairs", []) for oid in (pair["sl"], pair["tp"])}
            exits = [
                o
                for o in candidates.values()
                if o["id"] not in before | owned
                and o["contractId"] == p["contractId"]
                and o["side"] == (1 if p["side"] == 1 else 0)
            ]
            sl = [o for o in exits if o["type"] == 4]
            tp = [o for o in exits if o["type"] == 1]
            if len(sl) == len(tp) == 1:
                p["pairs"].append(dict(parent=parent["id"], sl=sl[0]["id"], tp=tp[0]["id"], group="target"))
        terminal = bool(p.get("parents")) and all(x.get("status") in (2, 3, 4, 5) for x in p["parents"])
        if not pos and terminal and not self.busy and entries and not p.get("external_change"):
            allfills = self.plan_fills(p)
            exits = [f for f in allfills if f["side"] != (0 if p["side"] == 1 else 1)]
            if sum(f["size"] for f in exits) == p["entry_qty"]:
                p.update(
                    status="closed",
                    closed=max(milliseconds(f["creationTimestamp"]) for f in exits),
                    continuePlan=bool(p.get("version")),
                    journalPending=True,
                )
                p["exit"] = sum(f["price"] * f["size"] for f in exits) / p["entry_qty"]
                p["gross"] = sum(f.get("profitAndLoss") or 0 for f in allfills)
                p["fees"] = sum(abs(f.get("fees") or 0) + abs(f.get("commissions") or 0) for f in allfills)
                p["net"] = p["gross"] - p["fees"]
                for key in ("entry_bracket", "addition"):
                    if p.get(key, {}).get("phase") in ("await_fill", "protect", "blocked"):
                        p[key].update(phase="done", completedBy="position_closed")
        if entries:
            if p["status"] == "closed" and trade_mfe.planned_target(p):
                p.pop("observedMfe", None)
            else:
                self.mfe_tracker.update(p, self.plan_fills(p))
            risk = risk_snapshot(p, pos, self.orders)
            history = p.setdefault("risk_history", [])
            if not history or any(history[-1].get(k) != v for k, v in risk.items()):
                history.append(dict(risk, time=int(time.time() * 1000)))
            p["actualRisk"] = risk["amount"]
            if risk["amount"] is not None:
                p["maxActualRisk"] = max(p.get("maxActualRisk", 0), risk["amount"])
        self.restore_reduction(p)
        self.save(p)
        if p.get("entry_bracket", {}).get("phase") in ("await_fill", "protect"):
            self.repair_entry_bracket(p)
        if p.get("addition", {}).get("phase") in ("await_fill", "protect"):
            self.repair_addition(p, pos)
        if p.get("reduction", {}).get("phase") in ("await_fill", "resize"):
            self.repair_reduction(p, pos)
        # Leave all protective orders intact until the broker confirms flat. Clean only known children.
        if p["status"] == "closed" and not pos:
            owned = {v for pair in p["pairs"] for v in (pair["sl"], pair["tp"])}
            for order in list(self.orders):
                if order["id"] in owned:
                    self.client.call(
                        "Order/cancel", dict(accountId=self.account["id"], orderId=order["id"]), mutation=True
                    )
            trade_mfe.wake.set()
            self.finish_review(p)
        elif entries:
            self.sync_journal(p)

    def finish_review(self, p):
        # Retrying a Journal write must never repeat a broker action.
        try:
            self.sync_journal(p)
        except (ValueError, sqlite3.Error):
            # The durable pending bit makes the next background sync retry this link.
            pass
        else:
            p.pop("journalPending", None)
            self.save(p)
        if not self.background and (self.current() or {}).get("id") == p["id"]:
            self.new_plan(reuse=p)

    def plan_fills(self, p):
        ids = (
            {x.get("id") for x in p.get("parents", [])}
            | {v for pair in p.get("pairs", []) for v in (pair["sl"], pair["tp"])}
            | set(p.get("close_ids", []))
        )
        return [f for f in self.fills if f["orderId"] in ids]

    def repair_entry_bracket(self, p):
        job = p["entry_bracket"]
        parent = next((x for x in p["parents"] if x["tag"] == job["tag"]), None)
        if not parent:
            return
        fills = [f for f in self.fills if f["orderId"] == parent.get("id")]
        if not fills:
            if parent.get("status") in (3, 4, 5):
                job["phase"] = "rejected"
                self.save(p)
            return
        exits = [f for f in self.plan_fills(p) if f["side"] != (0 if p["side"] == 1 else 1)]
        # Do not move or recreate protection after a protective/manual exit has already executed.
        if exits or p["status"] == "closed":
            job["phase"] = "done"
            self.save(p)
            return
        pair = next((pair for pair in p["pairs"] if pair["parent"] == parent.get("id")), None)
        if not pair:
            return
        qty = sum(f["size"] for f in fills)
        entry = sum(f["price"] * f["size"] for f in fills) / qty
        try:
            target = r_target(entry, p["initialStop"], p["side"], job["multiple"], job["tick"])
        except BrokerError:
            job["phase"] = "blocked"
            self.save(p)
            return
        job.update(phase="protect", entry=entry, target=target)
        orders = {o["id"]: o for o in self.orders}
        changed = False
        for key, field, price in (("sl", "stopPrice", p["initialStop"]), ("tp", "limitPrice", target)):
            order = orders.get(pair[key])
            if not order:
                return
            if abs(order[field] - price) > 1e-7:
                attempts = job.setdefault("amendAttempts", {})
                attempt_key = str(order["id"]) + ":" + str(price)
                if attempts.get(attempt_key, 0) >= 3:
                    job["phase"] = "blocked"
                    self.save(p)
                    return
                attempts[attempt_key] = attempts.get(attempt_key, 0) + 1
                self.save(p)
                # Amend the native children in place; their broker OCO linkage remains intact.
                self.client.call(
                    "Order/modify",
                    dict(accountId=p["accountId"], orderId=order["id"], **{field: price}),
                    mutation=True,
                )
                changed = True
        # Recalculate on later partial fills; finish only once the parent is terminal and prices verified.
        expected = parent.get("size") if parent.get("status") == 2 else parent.get("filled_qty")
        if not changed and parent.get("status") in (2, 3, 4, 5) and qty == expected:
            job["phase"] = "done"
        self.save(p)

    def addition_quote(self, p, pos):
        job = p.get("addition", {})
        if job.get("phase") in ("await_fill", "protect", "blocked") or p.get("closing_since"):
            raise BrokerError("加仓成交与保护委托待核对")
        if p.get("reduction", {}).get("phase") in ("await_fill", "resize", "blocked"):
            raise BrokerError("减仓成交与保护委托待核对")
        if not pos["managed"]:
            raise BrokerError("保护委托待核对")
        cap, spent = refill_basis(p, pos, self.plan_fills(p))
        if cap is None:
            if p.get("entry_fraction") != 0.5:
                raise BrokerError("满仓入场，减仓后可加回")
            if job.get("phase") == "done" or p.get("lastAddition"):
                raise BrokerError("本笔已补仓")
        pairs = self.active_pairs(p)
        if (
            len({sl["stopPrice"] for _, sl, _ in pairs}) != 1
            or len({tp["limitPrice"] for _, _, tp in pairs}) != 1
        ):
            raise BrokerError("请先统一当前 SL / TP")
        if not self.valid_brackets(p, pos["qty"], pairs):
            raise BrokerError("请先核对保护数量与其他挂单")
        reason = self.tradable()
        if reason:
            raise BrokerError(reason)
        multiple = target_multiple(p, pos)
        size = addition_size(self.contract, self.quote, pos, multiple, cap=cap, spent=spent)
        version = None
        if cap is not None:
            version = pack([pos["qty"], pos["entry"], pos["stop"], pos["targetVersion"], p["entry_qty"]])
        return dict(size, multiple=multiple, refillVersion=version, cap=cap)

    def addition_preview(self, p, pos):
        try:
            size = self.addition_quote(p, pos)
            return dict(
                qty=size["qty"],
                risk=size["risk"],
                reason="",
                refillVersion=size["refillVersion"],
                cap=size["cap"],
            )
        except BrokerError as e:
            return dict(qty=0, reason=str(e))

    def add(self, p, b, pos, accounts):
        if not any(a["id"] == self.account["id"] and a.get("canTrade") for a in accounts):
            raise BrokerError("当前账户不可交易")
        size = self.addition_quote(p, pos)
        if b.get("refillVersion") != size["refillVersion"]:
            raise BrokerError("持仓或保护单已变化，请核对后重新加仓")
        multiple = size["multiple"]
        # Never increase quantity above what the user saw when clicking; a fresh quote may reduce it.
        requested = b.get("maxQty")
        if type(requested) is not int or requested < 1:
            raise BrokerError("缺少加仓手数")
        qty = min(size["qty"], requested)
        target = addition_target(pos, size["entry"], qty, multiple, size["tick"])
        before = [o["id"] for o in self.orders + self.order_history]
        tag = "j" + p["id"] + "-add-" + b["requestId"][:12]
        parent = dict(tag=tag, status=6, size=qty, bracket_before=before)
        p["parents"].append(parent)
        if p.get("addition", {}).get("phase") == "done":
            p["lastAddition"] = {
                k: p["addition"].get(k) for k in ("phase", "target", "stop", "filledQty", "entry")
            }
        p["addition"] = dict(
            cap=size["cap"],
            requestId=b["requestId"],
            phase="await_fill",
            tag=tag,
            qty=qty,
            stop=pos["stop"],
            target=target,
            beforeQty=pos["qty"],
            beforeEntry=pos["entry"],
            multiple=multiple,
            tick=size["tick"],
            beforeFills=[f["id"] for f in self.plan_fills(p)],
        )
        self.save(p)
        try:
            result = self.client.call(
                "Order/place",
                dict(
                    accountId=self.account["id"],
                    contractId=p["contractId"],
                    type=2,
                    side=0 if p["side"] == 1 else 1,
                    size=qty,
                    customTag=tag,
                    **bracket_orders(size["entry"], pos["stop"], target, size["tick"], p["side"]),
                ),
                mutation=True,
            )
        except Uncertain:
            raise
        except BrokerError:
            p["parents"].remove(parent)
            p["addition"]["phase"] = "rejected"
            self.save(p)
            raise
        parent["id"] = result["orderId"]
        self.save(p)
        for i in range(12):
            if i:
                time.sleep(0.1)
            self.reconcile()
            fresh = self.current()
            if fresh["id"] != p["id"]:
                return dict(ok=True)
            phase = fresh.get("addition", {}).get("phase")
            if phase == "done":
                return dict(ok=True)
            if phase == "rejected":
                raise BrokerError("加仓未成交")
            if phase == "blocked":
                break
        raise Uncertain("加仓已提交，成交与保护委托待核对，请勿重复点击")

    def repair_addition(self, p, pos):
        job = p["addition"]
        parent = next(x for x in p["parents"] if x["tag"] == job["tag"])
        if parent.get("status") not in (2, 3, 4, 5):
            return
        fills = [f for f in self.fills if f["orderId"] == parent.get("id")]
        if not fills:
            if parent["status"] in (3, 4, 5):
                job["phase"] = "rejected"
                self.save(p)
            return
        qty = sum(f["size"] for f in fills)
        expected = parent.get("size") if parent["status"] == 2 else parent.get("filled_qty")
        if expected is not None and qty != expected:
            return
        # A fast protective fill can close the position before reconciliation finishes.
        if p["status"] == "closed":
            job["phase"] = "done"
            self.save(p)
            return
        pair = next((x for x in p["pairs"] if x["parent"] == parent.get("id")), None)
        if not pair:
            return
        if not pos or pos["type"] != (1 if p["side"] == 1 else 2) or p.get("external_change"):
            job["phase"] = "blocked"
            self.save(p)
            return
        selected = [pair]
        if job.get("multiple") or job.get("cap") is not None:
            new_exits = [
                f
                for f in self.plan_fills(p)
                if f["id"] not in job["beforeFills"] and f["side"] != (0 if p["side"] == 1 else 1)
            ]
            if new_exits:
                job["phase"] = "blocked"
                self.save(p)
                return
            average = (job["beforeEntry"] * job["beforeQty"] + sum(f["price"] * f["size"] for f in fills)) / (
                job["beforeQty"] + qty
            )
            if pos["size"] != job["beforeQty"] + qty or abs(pos["averagePrice"] - average) > 1e-6:
                return
            if job.get("multiple"):
                try:
                    job["target"] = r_target(
                        pos["averagePrice"], job["stop"], p["side"], job["multiple"], job["tick"]
                    )
                except BrokerError:
                    job["phase"] = "blocked"
                    self.save(p)
                    return
            job["entry"] = pos["averagePrice"]
            active = self.active_pairs(p)
            if any(sum(order_remaining(x[i]) for x in active) != pos["size"] for i in (1, 2)):
                return
            selected = [x[0] for x in active]
        working = {o["id"]: o for o in self.orders}
        job["phase"] = "protect"
        amended = False
        changes = [(pair["sl"], "stopPrice", job["stop"])] + [
            (leg["tp"], "limitPrice", job["target"]) for leg in selected
        ]
        for oid, field, price in changes:
            order = working.get(oid)
            if not order:
                job["phase"] = "blocked"
                self.save(p)
                return
            if abs(order[field] - price) > 1e-7:
                key = str(oid) + ":" + str(price)
                attempts = job.setdefault("amendAttempts", {})
                count = attempts.get(key, 0)
                if count >= 3:
                    job["phase"] = "blocked"
                    self.save(p)
                    return
                attempts[key] = count + 1
                self.save(p)
                self.client.call(
                    "Order/modify",
                    dict(accountId=self.account["id"], orderId=order["id"], **{field: price}),
                    mutation=True,
                )
                amended = True
        self.save(p)
        if amended:
            return
        active = self.active_pairs(p)
        if any(sum(order_remaining(x[i]) for x in active) != pos["size"] for i in (1, 2)):
            return
        qty = sum(f["size"] for f in fills)
        job["phase"] = "done"
        job["filledQty"] = qty
        p["events"].append(
            dict(
                kind="加仓",
                qty=qty,
                price=sum(f["price"] * f["size"] for f in fills) / qty,
                time=max(milliseconds(f["creationTimestamp"]) for f in fills),
            )
        )
        self.save(p)

    def restore_reduction(self, p):
        with self.db() as c:
            row = c.execute(
                """SELECT id FROM actions WHERE status IN ('uncertain','pending')
                AND json_extract(body,'$.planId')=? AND json_extract(body,'$.action')='reduce'
                ORDER BY rowid DESC LIMIT 1""",
                (p["id"],),
            ).fetchone()
            if not row or p.get("reduction", {}).get("requestId") == row["id"]:
                return
            job = read(c, "state", "intent:" + row["id"], {}).get("reduction")
            if job and job["requestId"] == row["id"]:
                p["reduction"] = job

    def repair_reduction(self, p, pos):
        job = p["reduction"]
        remaining = pos["size"] if pos else 0
        exits = [
            f
            for f in self.plan_fills(p)
            if f["side"] != (0 if p["side"] == 1 else 1) and f["id"] not in job["beforeFills"]
        ]
        filled = sum(f["size"] for f in exits)
        if filled < job["size"]:
            return
        # Positions, orders and executions are independent snapshots. Never cancel
        # protection on a transient empty position or an older position snapshot.
        if not pos and (p["status"] != "closed" or filled != job["beforeQty"]):
            return
        if pos and remaining == job["beforeQty"] and filled == job["size"]:
            return
        native = {pair[key] for pair in p["pairs"] for key in ("sl", "tp")}
        if pos and any(f["orderId"] in native for f in exits):
            job["phase"] = "blocked"
            self.save(p)
            raise BrokerError("保护单已成交，请在 TopstepX 核对实际减仓")
        if (
            p.get("external_change")
            or pos
            and (
                pos["type"] != (1 if p["side"] == 1 else 2)
                or remaining != job["beforeQty"] - job["size"]
                or filled != job["size"]
            )
        ):
            job["phase"] = "blocked"
            self.save(p)
            raise BrokerError("减仓后持仓不一致，请在 TopstepX 核对")
        job["phase"] = "resize"
        self.save(p)
        working = {o["id"]: o for o in self.orders}
        amended = False
        legs = job.get("legs") or [dict(sl=job["sl"], tp=job["tp"], remaining=remaining)]
        desired = {
            oid: (leg["remaining"] if remaining else 0) for leg in legs for oid in (leg["sl"], leg["tp"])
        }
        for leg in legs:
            for key, typ in [("sl", 4), ("tp", 1)]:
                order = working.get(leg[key])
                if not order and desired[leg[key]]:
                    job["phase"] = "blocked"
                    self.save(p)
                    raise BrokerError("减仓后的保护委托缺失，请在 TopstepX 核对")
                if order and (
                    order["contractId"] != p["contractId"]
                    or order["type"] != typ
                    or order["side"] != (1 if p["side"] == 1 else 0)
                    or order["status"] != 1
                    or order_remaining(order) < desired[leg[key]]
                ):
                    job["phase"] = "blocked"
                    self.save(p)
                    raise BrokerError("保护委托已变化，请在 TopstepX 核对")
        for oid, quantity in desired.items():
            order = working.get(oid)
            if quantity == 0:
                if order:
                    self.client.call(
                        "Order/cancel", dict(accountId=self.account["id"], orderId=oid), mutation=True
                    )
                    amended = True
                continue
            if order_remaining(order) != quantity:
                # Re-read the broker on every reconciliation before retrying a size amendment.
                # The market partial-close itself is submitted exactly once.
                attempts = job.setdefault("amendAttempts", {})
                key = str(oid)
                if attempts.get(key, 0) >= 3:
                    job["phase"] = "blocked"
                    self.save(p)
                    raise BrokerError("减仓后的保护数量尚未修正，请在 TopstepX 核对")
                attempts[key] = attempts.get(key, 0) + 1
                self.save(p)
                self.client.call(
                    "Order/modify",
                    dict(
                        accountId=self.account["id"],
                        orderId=oid,
                        size=quantity + (order.get("fillVolume") or 0),
                    ),
                    mutation=True,
                )
                amended = True
        if amended:
            return
        job["phase"] = "done"
        job["remaining"] = remaining
        p["events"].append(
            dict(
                kind="减仓",
                price=sum(f["price"] * f["size"] for f in exits) / sum(f["size"] for f in exits),
                qty=sum(f["size"] for f in exits),
                time=max(milliseconds(f["creationTimestamp"]) for f in exits),
            )
        )
        self.save(p)

    def reduce_one(self, p, b, pos):
        reason = self.tradable()
        if reason:
            raise BrokerError(reason)
        pairs = self.active_pairs(p)
        size = b.get("size", 1)
        if type(size) is not int or not 0 < size < pos["qty"]:
            raise BrokerError("减仓手数必须小于当前持仓；全部离场请使用平仓")
        if not pairs or any(order_remaining(sl) != order_remaining(tp) for _, sl, tp in pairs):
            raise BrokerError("保护数量尚未完整核对")
        owned = {o["id"] for _, sl, tp in pairs for o in (sl, tp)}
        if any(o["contractId"] == p["contractId"] and o["id"] not in owned for o in self.orders):
            raise BrokerError("同一合约还有其他挂单，请先在 TopstepX 核对")
        left = size
        legs = []
        for pair, sl, tp in reversed(pairs):
            qty = order_remaining(sl)
            take = min(left, qty)
            left -= take
            legs.append(dict(sl=sl["id"], tp=tp["id"], remaining=qty - take))
        p["reduction"] = dict(
            requestId=b["requestId"],
            phase="await_fill",
            beforeQty=pos["qty"],
            size=size,
            legs=legs,
            beforeFills=[f["id"] for f in self.plan_fills(p)],
        )
        # The independent intent can recover a missing plan job without ever
        # resubmitting the market close. Commit both before contacting the broker.
        with self.db() as c:
            put(c, "plans", p["id"], p)
            put(c, "state", "intent:" + b["requestId"], dict(reduction=p["reduction"]))
        # Persist first: a timeout or restart must never repeat the market close.
        try:
            self.client.call(
                "Position/partialCloseContract",
                dict(accountId=self.account["id"], contractId=p["contractId"], size=size),
                mutation=True,
            )
        except Uncertain:
            raise
        except BrokerError:
            p["reduction"]["phase"] = "rejected"
            self.save(p)
            raise
        for i in range(12):
            if i:
                time.sleep(0.1)
            self.reconcile()
            fresh = self.current()
            if fresh["id"] != p["id"] or fresh.get("reduction", {}).get("phase") == "done":
                return dict(ok=True)
            if fresh.get("reduction", {}).get("phase") == "blocked":
                raise Uncertain("减仓保护待核对，请在 TopstepX 查看")
        raise Uncertain("减仓已提交，正在核对成交与保护数量，请勿重复点击")

    def sync_journal(self, p):
        # The editable Journal is the source of user annotations, never overwritten by entry snapshots.
        if p.get("journalId") and p["status"] != "closed":
            return
        for attempt in range(3):
            old = self.journal(journal_id(p))
            if not old:
                return
            changes = {}
            links = old["broker_links"]
            if p.get("opened") and not links:
                date = datetime.fromtimestamp(p["opened"] / 1000, NY)
                changes.update(day=journal_day(date), time=date.strftime("%H:%M"))
            if p["status"] == "closed":
                key = "topstep:" + p["id"]
                if any(x["id"] == key for x in links):
                    return
                if p.get("journalId"):
                    # Finish an execution started before the one-trade-per-review upgrade.
                    if not self.journal(p["id"]):
                        self.copy_setup(p, old, datetime.fromtimestamp(p["opened"] / 1000, NY))
                    p["setupSource"] = p.pop("journalId")
                    self.save(p)
                    continue
                if links:
                    raise ValueError("本笔复盘已有其他成交，请先核对关联")
                changes.update(
                    broker_links=[dict(id=key)], initial_stop=old.get("initial_stop") or p["initialStop"]
                )
            if not changes or all(old.get(k) == v for k, v in changes.items()):
                return
            try:
                trade_journal.save(dict(old, **changes))
                return
            except ValueError as exc:
                if attempt == 2 or "记录已在其他页面更新" not in str(exc):
                    raise

    def active_pairs(self, p):
        orders = {o["id"]: o for o in self.orders}
        return [
            (pair, orders[pair["sl"]], orders[pair["tp"]])
            for pair in p.get("pairs", [])
            if pair["sl"] in orders and pair["tp"] in orders
        ]

    def valid_brackets(self, p, qty, pairs):
        working = {o["id"] for o in self.orders if o["contractId"] == p["contractId"]}
        if len(working) != len(pairs) * 2 or working != {o["id"] for _, sl, tp in pairs for o in (sl, tp)}:
            return False
        if len({pair["parent"] for pair, _, _ in pairs}) != len(pairs):
            return False
        for _, sl, tp in pairs:
            if (
                sl["type"] != 4
                or tp["type"] != 1
                or not positive(tp["limitPrice"])
                or not positive(sl["stopPrice"])
            ):
                return False
            if any(
                o["status"] != 1
                or o["side"] != (1 if p["side"] == 1 else 0)
                or o.get("accountId", p["accountId"]) != p["accountId"]
                or o["contractId"] != p["contractId"]
                for o in (sl, tp)
            ):
                return False
            if not 0 < order_remaining(sl) == order_remaining(tp):
                return False
        return sum(order_remaining(tp) for _, _, tp in pairs) == qty

    def limit_choices(self, p, actual, pairs, main):
        # Multiple refills can create more than two groups. Reprice one native TP only.
        if len(pairs) < 2 or p.get("closing_since") or actual["type"] != (1 if p["side"] == 1 else 2):
            return []
        if not self.valid_brackets(p, actual["size"], pairs):
            return []
        if len({sl["stopPrice"] for _, sl, _ in pairs}) != 1:
            return []
        reduced = [tp for _, _, tp in pairs if tp["limitPrice"] != main]
        if len(reduced) > 1:
            return []
        choices = {}
        for tp in reduced or [tp for _, _, tp in pairs]:
            qty = order_remaining(tp)
            choices[qty] = dict(qty=qty, orderId=tp["id"])
        return [choices[n] for n in sorted(choices)]

    def position(self, p):
        actual = next(
            (x for x in self.positions if x["contractId"] == self.contract["id"] and x.get("size", 0) > 0),
            None,
        )
        if not actual:
            return None
        managed = (
            p
            and all(x.get("status") in (2, 3, 4, 5) for x in p.get("parents", []))
            and not p.get("external_change")
            and p.get("contractId") == actual["contractId"]
            and p.get("entry_qty")
            == sum(f["size"] for f in self.plan_fills(p) if f["side"] == (0 if p.get("side") == 1 else 1))
        )
        pairs = self.active_pairs(p) if managed else []
        # Derive the two lines from working orders, including after restarts,
        # partial executions and a completed first target.
        groups = {}
        for _, sl, tp in pairs:
            price = tp["limitPrice"]
            groups[price] = groups.get(price, 0) + order_remaining(tp)
        stops = [sl["stopPrice"] for _, sl, _ in pairs]
        prices = sorted(groups, reverse=actual["type"] == 1)
        targets = [
            dict(id="target" if not i else "target" + str(i + 1), price=price, qty=groups[price])
            for i, price in enumerate(prices)
        ]
        result = dict(
            id=p["id"] if managed else "external",
            symbol=product(self.contract["name"]),
            side=1 if actual["type"] == 1 else -1,
            qty=actual["size"],
            initialQty=(p.get("addition", {}).get("cap") or p.get("entry_qty", actual["size"]))
            if managed
            else actual["size"],
            entry=actual["averagePrice"],
            opened=milliseconds(actual["creationTimestamp"]),
            stop=stops[0] if stops else None,
            target=targets[0]["price"] if targets else None,
            targets=targets,
            budget=p.get("budget", 250) if managed else 250,
            entrySnapshot=p.get("snapshot") if managed else None,
            events=p.get("events", []) if managed else [],
            realized=sum(f.get("profitAndLoss") or 0 for f in self.plan_fills(p)) if managed else 0,
            managed=bool(
                managed
                and sum(order_remaining(sl) for _, sl, _ in pairs) == actual["size"]
                and sum(order_remaining(tp) for _, _, tp in pairs) == actual["size"]
            ),
            canSplit=False,
            reduceMax=actual["size"] - 1 if pairs else 0,
            canReduceOne=bool(
                pairs
                and actual["size"] > 1
                and p.get("reduction", {}).get("phase") not in ("await_fill", "resize", "blocked")
                and p.get("addition", {}).get("phase") not in ("await_fill", "protect", "blocked")
            ),
            actualRisk=p.get("actualRisk") if managed else None,
            journalId=journal_id(p) if managed else None,
            journalDay=entry_day(p) if managed and p.get("opened") else None,
        )
        if managed:
            working = {o["id"]: o for o in self.orders if o["contractId"] == actual["contractId"]}
            for key in ("sl", "tp"):
                result[key + "Qty"] = sum(
                    order_remaining(working[x[key]]) for x in p["pairs"] if x[key] in working
                )
            if result["slQty"] != result["qty"] or result["tpQty"] != result["qty"]:
                result.update(managed=False, canReduceOne=False, reduceMax=0)
        if result["managed"] and pairs:
            result["targetVersion"] = pack(
                sorted((tp["id"], order_remaining(tp), tp["limitPrice"]) for _, _, tp in pairs)
            )
            if result["canReduceOne"]:
                result["limitChoices"] = self.limit_choices(p, actual, pairs, result["target"])
            if len(targets) > 1:
                result["canReduceOne"] = False
        if managed:
            # Preview from the current quote window, without a broker call or a
            # database write on every client refresh.
            observed = dict(p)
            self.mfe_tracker.update(observed, self.plan_fills(p))
            result["mfe"] = observed.get("observedMfe")
        result["addition"] = (
            self.addition_preview(p, result) if managed else dict(qty=0, reason="保护委托待核对")
        )
        return result

    def state(self):
        with self.lock:
            p = self.current()
            if p:
                p = self.from_journal(p)
            position = self.position(p) if self.contract else None
            trades = []
            with self.db() as c:
                plans = [json.loads(r[0]) for r in c.execute("SELECT body FROM plans")]
                unresolved = self.has_uncertain_action()
            protection_fills = self.protection_fills(plans)
            today = datetime.now(NY).date()
            for x in plans:
                if (
                    self.account
                    and x.get("accountId") == self.account["id"]
                    and x.get("status") == "closed"
                    and datetime.fromtimestamp(x["closed"] / 1000, NY).date() == today
                ):
                    tp = trade_mfe.planned_target(x)
                    trades.append(
                        dict(
                            planned_tp=tp,
                            mfe=None
                            if tp
                            else trade_mfe.closed_peaks.get("topstep:" + x["id"], x.get("observedMfe")),
                            id=x["id"],
                            journalId=journal_id(x),
                            journalDay=entry_day(x),
                            symbol=x["symbol"],
                            side=x["side"],
                            qty=x["entry_qty"],
                            initialQty=x["entry_qty"],
                            entry=x["entry"],
                            exit=x["exit"],
                            net=x["net"],
                            opened=x["opened"],
                            closed=x["closed"],
                            events=x["events"],
                            entrySnapshot=x["snapshot"],
                        )
                    )
            fills = [
                dict(
                    id=f["id"],
                    contractId=f["contractId"],
                    leg="entry" if f.get("profitAndLoss") is None else "exit",
                    symbol=next(
                        (c["name"] for c in self.contracts if c["id"] == f["contractId"]), f["contractId"]
                    ),
                    side=1 if f["side"] == 0 else -1,
                    qty=f["size"],
                    price=f["price"],
                    time=milliseconds(f["creationTimestamp"]),
                    kind="买入" if f["side"] == 0 else "卖出",
                )
                for f in self.fills
                if datetime.fromtimestamp(milliseconds(f["creationTimestamp"]) / 1000, NY).date() == today
            ]
            blocked = self.tradable()
            if unresolved:
                blocked = "上次操作结果待核对，暂不能再次提交"
            if p and p.get("reduction", {}).get("phase") in ("await_fill", "resize", "blocked"):
                blocked = (
                    "减仓保护数量异常，请在 TopstepX 核对"
                    if p["reduction"]["phase"] == "blocked"
                    else "正在核对减仓成交与保护数量，请勿重复操作"
                )
            if p and p.get("addition", {}).get("phase") in ("await_fill", "protect", "blocked"):
                blocked = "加仓成交与保护委托待核对"
            if p and p.get("entry_bracket", {}).get("phase") in ("await_fill", "protect", "blocked"):
                blocked = (
                    "正在核对实际成交与 R 止盈"
                    if p["entry_bracket"]["phase"] != "blocked"
                    else "R 止盈调整未完成，请在 TopstepX 核对"
                )
            if p and p["status"] in ("submitting", "uncertain"):
                blocked = "入场结果待核对，禁止重复下单"
            day_realized = sum(
                (f.get("profitAndLoss") or 0) - abs(f.get("fees") or 0) - abs(f.get("commissions") or 0)
                for f in self.fills
                if datetime.fromtimestamp(milliseconds(f["creationTimestamp"]) / 1000, NY).date() == today
            )
            review_pending = any(
                x.get("journalPending") and x.get("accountId") == (self.account or {}).get("id")
                for x in plans
            )
            return dict(
                deskBuild=DESK_BUILD,
                protectionFills=protection_fills,
                dayRealized=day_realized,
                accounts=self.accounts,
                accountSwitchBlocked=bool(self.busy or self.switch_blocked()),
                accountSnapshots=self.account_snapshots(),
                account={k: self.account.get(k) for k in ("id", "name", "simulated", "balance")}
                if self.account
                else None,
                contract=self.contract,
                chartContract=self.chart_contract,
                chartQuote=self.chart_quote,
                contracts=self.contracts,
                quote=self.quote,
                quoteAge=time.time() - self.quote_at if self.quote_at else None,
                blocked=blocked,
                error=self.error or ("成交已保存，复盘关联重试中" if review_pending else ""),
                busy=self.busy,
                position=position,
                trades=sorted(trades, key=lambda x: -x["opened"]),
                fills=sorted(fills, key=lambda x: -x["time"]),
                plan=p,
                bars=self.bar_cache,
                barTail=self.bar_cache[-2:],
                openOrderCount=len(self.orders),
                openPositionCount=len(self.positions),
                barsStamp=self.last_bars,
                synced=self.synced,
            )

    def protection_fills(self, plans):
        owned = {
            (p.get("accountId"), pair[key]): dict(
                kind=key.upper(),
                symbol=p.get("contractName", p["symbol"]),
                accountName=p.get("accountName", ""),
            )
            for p in plans
            for pair in p.get("pairs", [])
            for key in ("sl", "tp")
        }
        result = {}
        for service in [self, *self.account_watchers.values()]:
            aid = (service.account or {}).get("id")
            for fill in service.fills:
                metadata = owned.get((aid, fill["orderId"]))
                if not metadata or fill.get("voided"):
                    continue
                ident = str(aid) + ":" + str(fill["id"])
                result[ident] = dict(
                    metadata,
                    id=ident,
                    accountId=aid,
                    orderId=fill["orderId"],
                    qty=fill["size"],
                    price=fill["price"],
                    time=milliseconds(fill["creationTimestamp"]),
                )
        return sorted(result.values(), key=lambda f: f["time"])[-200:]

    def execute(self, body):
        ident = body.get("requestId", "")
        if not re.fullmatch(r"[a-f0-9-]{24,40}", ident):
            raise BrokerError("缺少操作编号")
        if not self.action_lock.acquire(blocking=False):
            raise BrokerError("上一操作尚未完成")
        try:
            with self.db() as c:
                row = c.execute("SELECT * FROM actions WHERE id=?", (ident,)).fetchone()
                if row:
                    if row["body"] != pack(body):
                        raise BrokerError("操作编号冲突")
                    if row["status"] == "done":
                        return json.loads(row["result"])
                    raise BrokerError("该操作已提交，请核对当前成交后继续")
                c.execute("INSERT INTO actions VALUES(?,?,?,NULL)", (ident, pack(body), "pending"))
            self.busy = True
            try:
                # Reconciliation reads whole JSON plans before issuing several broker
                # reads. An overlapping poll could otherwise save an older plan after
                # partialCloseContract and erase the pending protective resize.
                # Nested reconciliations in action() use the same reentrant lock.
                with self.reconcile_lock:
                    result = self.action(body)
                with self.db() as c:
                    c.execute(
                        "UPDATE actions SET status=?,result=? WHERE id=?", ("done", pack(result), ident)
                    )
                return result
            except Exception as e:
                with self.db() as c:
                    c.execute(
                        "UPDATE actions SET status=?,result=? WHERE id=?",
                        (
                            "uncertain" if isinstance(e, Uncertain) else "failed",
                            pack({"error": str(e) if isinstance(e, ValueError) else "操作失败，请核对账户"}),
                            ident,
                        ),
                    )
                raise
            finally:
                self.busy = False
                self.dirty.set()
        finally:
            self.action_lock.release()

    def action(self, b):
        if b.get("accountId") != (self.account["id"] if self.account else None):
            raise BrokerError("账户已切换，请刷新后再操作")
        if b.get("action") == "select_account":
            return self.switch_account(b)
        if b.get("action") == "record_external":
            return self.record_external(b)
        if not self.account:
            raise BrokerError("账户尚未连接")
        kind = b.get("action")
        p = self.current()
        aid = self.account["id"]
        if kind == "new":
            raise BrokerError("请完成当前交易或 Scratch 当前计划")
        if kind == "select":
            with self.reconcile_lock:
                self.reconcile()
                if b.get("planId") != (self.current() or {}).get("id"):
                    raise BrokerError("计划已变化，请重试")
                if self.switch_blocked():
                    raise BrokerError("委托正在提交或核对，暂不能切换")
                contract = next((x for x in self.contracts if x["id"] == b.get("contractId")), None)
                if not contract:
                    raise BrokerError("无效合约")
                self.activate_contract(contract)
                self.fetch_bars()
                return dict(ok=True)
        if kind == "reconnect":
            self.start_market()
            return dict(ok=True)
        accounts = self.reconcile(prepare_open=kind in ("open", "add"))
        p = self.current()
        unresolved = self.has_uncertain_action()
        if (
            unresolved
            or p.get("reduction", {}).get("phase") in ("await_fill", "resize", "blocked")
            or p.get("addition", {}).get("phase") in ("await_fill", "protect", "blocked")
            or p.get("entry_bracket", {}).get("phase") in ("await_fill", "protect", "blocked")
        ) and kind != "flatten":
            raise BrokerError("上次操作结果尚未核对，请先在 TopstepX 核对后重新连接")
        if b.get("planId") != p["id"]:
            raise BrokerError("计划已变化，请刷新")
        if kind == "scratch":
            if (
                any(x["contractId"] == self.contract["id"] for x in self.positions + self.orders)
                or p["status"] != "plan"
                or p.get("entry_qty", 0)
            ):
                raise BrokerError("当前已有成交或委托，不能 Scratch")
            p.update(status="scratch", scratched=stamp())
            return dict(plan=self.new_plan(previous=p))
        if kind == "open":
            return self.open(p, b, accounts)
        pos = self.position(p)
        if not pos:
            raise BrokerError("当前没有持仓")
        if kind == "flatten":
            # Cancel any unfilled remainder before closing a partially filled market entry.
            parent_ids = {x.get("id") for x in p.get("parents", [])}
            pending = [o for o in self.orders if o["id"] in parent_ids]
            if pending:
                for order in pending:
                    self.client.call("Order/cancel", dict(accountId=aid, orderId=order["id"]), mutation=True)
                self.reconcile()
                p = self.current()
                if any(o["id"] in parent_ids for o in self.orders):
                    raise BrokerError("入场剩余委托正在撤销，请核对后平仓")
            # Broker close endpoint, never synthesize an opposite entry.
            p["closing_since"] = stamp()
            self.save(p)
            self.client.call(
                "Position/closeContract", dict(accountId=aid, contractId=self.contract["id"]), mutation=True
            )
            # Discover the new closing order through broker history on reconciliation.
            for _ in range(8):
                time.sleep(0.3)
                self.reconcile()
                h = self.order_history
                known = {x.get("id") for x in p["parents"]} | {
                    v for pair in p["pairs"] for v in (pair["sl"], pair["tp"])
                }
                candidates = [
                    o
                    for o in h
                    if o["contractId"] == p["contractId"]
                    and o["type"] == 2
                    and o["side"] == (1 if p["side"] == 1 else 0)
                    and o["id"] not in known
                    and milliseconds(o["creationTimestamp"]) >= milliseconds(p["closing_since"]) - 1500
                ]
                if len(candidates) == 1:
                    fresh = self.current()
                    fresh.setdefault("close_ids", []).append(candidates[0]["id"])
                    self.save(fresh)
                    break
            return dict(ok=True, message="平仓已提交，等待成交确认")
        if not pos["managed"]:
            raise BrokerError("保护委托尚未完整核对，请在 TopstepX 查看")
        pairs = self.active_pairs(p)
        if kind == "add":
            return self.add(p, b, pos, accounts)
        if kind == "reduce":
            if len(pos["targets"]) > 1:
                raise BrokerError("请先撤回限价减仓，再市价减仓")
            return self.reduce_one(p, b, pos)
        if kind == "amend":
            reason = self.tradable()
            if reason:
                raise BrokerError(reason)
            level = b.get("level")
            price = b.get("price")
            side = pos["side"]
            q = self.quote["bestBid" if side == 1 else "bestAsk"]
            tick = self.contract["tickSize"]
            if (
                level not in ("stop", "target", "target2")
                or not positive(price)
                or abs(round(price / tick) * tick - price) > 1e-6
            ):
                raise BrokerError("委托价无效")
            if ((q - price) * side if level == "stop" else (price - q) * side) < tick - 1e-7:
                raise BrokerError("委托价已越过当前行情，请改价或平仓")
            split = len(pos["targets"]) > 1
            if (
                level != "stop"
                and (split or level == "target2" or "targetVersion" in b)
                and b.get("targetVersion") != pos.get("targetVersion")
            ):
                raise BrokerError("止盈委托已变化，请核对手数和价格")
            if level == "stop":
                risk = (
                    max(0, (pos["entry"] - price) * side) * pos["qty"] * (self.contract["tickValue"] / tick)
                    + FEES[p["symbol"]] * pos["qty"]
                )
                budget = p["budget"]
                if p.get("addition", {}).get("cap") is not None and (pos["stop"] - price) * side > 0:
                    _, spent = refill_basis(p, pos, self.plan_fills(p))
                    budget = min(budget, 250) - spent
                if risk > budget + 1e-7:
                    raise BrokerError("移动后风险超过本笔限额")
                selected = pairs
                event = "移动 SL"
            elif level == "target2":
                choice = next(
                    (
                        x
                        for x in pos.get("limitChoices", [])
                        if x["qty"] == b.get("size") and x["orderId"] == b.get("orderId")
                    ),
                    None,
                )
                if not choice or type(b.get("size")) is not int:
                    raise BrokerError("限价减仓需要两组独立且数量匹配的止盈止损")
                restore = b.get("restore") is True
                if restore:
                    if not split or price != pos["target"]:
                        raise BrokerError("原止盈已变化，请重新核对")
                elif (pos["target"] - price) * side < tick - 1e-7:
                    raise BrokerError("减仓价须在当前行情与主止盈之间")
                selected = [x for x in pairs if x[2]["id"] == choice["orderId"]]
                event = "撤回限价减仓" if restore else "调整减仓价" if split else "设置限价减仓"
            else:
                if split and (
                    not pos.get("limitChoices") or (price - pos["targets"][1]["price"]) * side < tick - 1e-7
                ):
                    raise BrokerError("请先撤回限价减仓或将主止盈设在减仓价外侧")
                selected = [x for x in pairs if x[2]["limitPrice"] == pos["target"]]
                event = "移动 TP"
            if not selected:
                raise BrokerError("该委托已成交或撤销")
            orders = [sl if level == "stop" else tp for _, sl, tp in selected]
            field = "stopPrice" if level == "stop" else "limitPrice"
            with self.db() as c:
                put(
                    c,
                    "state",
                    "intent:" + b["requestId"],
                    dict(orders=[o["id"] for o in orders], field=field, price=price),
                )
            for order in orders:
                self.client.call(
                    "Order/modify", dict(accountId=aid, orderId=order["id"], **{field: price}), mutation=True
                )
            if level == "target":
                p["target_r"] = 0
            p["events"].append(
                dict(
                    kind=event,
                    price=price,
                    qty=sum(map(order_remaining, orders)),
                    time=int(time.time() * 1000),
                )
            )
            self.save(p)
            self.reconcile()
            if level == "target2":
                working = next((o for o in self.orders if o["id"] == choice["orderId"]), None)
                if not working or working.get("limitPrice") != price:
                    raise Uncertain("减仓委托状态已变化，正在核对成交，请勿重复操作")
            return dict(ok=True)
        raise BrokerError("无效操作")

    def open(self, p, b, accounts=None):
        if accounts is None:
            accounts = self.client.call("Account/search", dict(onlyActiveAccounts=True))["accounts"]
        account = next((a for a in accounts if a["id"] == self.account["id"] and a.get("canTrade")), None)
        if not account:
            raise BrokerError("当前账户不可交易")
        self.account = account
        p = self.from_journal(p)
        entry_gate(p)
        reason = self.tradable()
        if reason:
            raise BrokerError(reason)
        if any(x["contractId"] == self.contract["id"] for x in self.positions + self.orders):
            raise BrokerError("当前合约已有持仓或挂单，禁止重复开仓")
        if p["symbol"] != product(self.contract["name"]):
            raise BrokerError("计划品种与当前合约不一致")
        side = b.get("side")
        stop = b.get("stop")
        budget = b.get("budget")
        fraction = b.get("fraction", 1)
        target = b.get("target")
        size = sizing(self.contract, self.quote, side, stop, budget, fraction)
        target_r = b.get("targetR", 0)
        if type(target_r) not in (int, float) or target_r not in (0, 1, 2, 3):
            raise BrokerError("止盈 R 倍数无效")
        if target_r:
            target = r_target(size["entry"], stop, side, target_r, size["tick"])
        if (
            not positive(target)
            or (target - size["entry"]) * side < size["tick"] - 1e-7
            or abs(round(target / size["tick"]) * size["tick"] - target) > 1e-6
        ):
            raise BrokerError("止盈价无效")
        if p.get("setupSource"):
            entry = self.draft_entry(p)
            if not entry or entry["version"] != p["version"]:
                raise BrokerError("计划已更新，请核对后重试")
            self.ensure_review(p, entry, datetime.now(NY))
        p["in_system"] = True
        snapshot = {
            k: p.get(k)
            for k in ("images", "grade", "entry_emotions", "entry_confidence", "custom_emotion", "in_system")
        }
        snapshot["reason"] = "\n\n".join(i["caption"] for i in p["images"] if i.get("caption"))
        p["attempt"] = p.get("attempt", 0) + 1
        p.update(
            status="submitting",
            snapshot=snapshot,
            side=side,
            initialStop=stop,
            plannedTarget=target,
            budget=budget,
            submitted=stamp(),
            contractId=self.contract["id"],
            contractName=self.contract["name"],
            accountId=self.account["id"],
            accountName=self.account["name"],
            point=size["point"],
            planned_qty=size["qty"],
            entry_fraction=fraction,
            target_r=target_r,
        )
        self.save(p)
        # One market order for the entire quantity, with native broker-side protection.
        tag = "j" + p["id"] + "-" + str(p["attempt"]) + "-entry"
        parent = dict(tag=tag, status=6, size=size["qty"])
        p["parents"].append(parent)
        before = {o["id"] for o in self.orders + self.order_history}
        p["bracket_before"] = list(before)
        p["entry_bracket"] = (
            dict(phase="await_fill", multiple=target_r, tick=size["tick"], tag=tag)
            if target_r
            else dict(phase="manual")
        )
        self.save(p)
        try:
            response = self.client.call(
                "Order/place",
                dict(
                    accountId=self.account["id"],
                    contractId=p["contractId"],
                    type=2,
                    side=0 if side == 1 else 1,
                    size=size["qty"],
                    customTag=tag,
                    **bracket_orders(size["entry"], stop, target, size["tick"], side),
                ),
                mutation=True,
            )
        except Uncertain:
            p["status"] = "uncertain"
            self.save(p)
            raise
        except BrokerError:
            p["status"] = "rejected"
            p["entry_bracket"]["phase"] = "rejected"
            self.save(p)
            raise
        parent["id"] = response["orderId"]
        self.save(p)
        matched = False
        for attempt in range(10):
            if attempt:
                time.sleep(0.15)
            self.reconcile()
            p = self.current()
            if p["id"] != b["planId"]:
                break
            if target_r:
                phase = p.get("entry_bracket", {}).get("phase")
                if phase == "done":
                    matched = True
                    break
                if phase == "blocked":
                    raise Uncertain("R 止盈调整未完成，请在 TopstepX 核对")
                continue
            candidates = {o["id"]: o for o in self.order_history + self.orders}
            new = [
                o
                for o in candidates.values()
                if o["id"] not in before
                and o["contractId"] == p["contractId"]
                and o["side"] == (1 if side == 1 else 0)
            ]
            sl = [o for o in new if o["type"] == 4]
            tp = [o for o in new if o["type"] == 1]
            if len(sl) == len(tp) == 1 and p.get("entry_qty"):
                if not p["pairs"]:
                    p["pairs"].append(
                        dict(parent=response["orderId"], sl=sl[0]["id"], tp=tp[0]["id"], group="target")
                    )
                self.save(p)
                # Only amend working native brackets, never recreate them as unrelated exits.
                if sl[0]["status"] == 1 and abs(sl[0]["stopPrice"] - stop) > 1e-7:
                    self.client.call(
                        "Order/modify",
                        dict(accountId=self.account["id"], orderId=sl[0]["id"], stopPrice=stop),
                        mutation=True,
                    )
                if tp[0]["status"] == 1 and abs(tp[0]["limitPrice"] - target) > 1e-7:
                    self.client.call(
                        "Order/modify",
                        dict(accountId=self.account["id"], orderId=tp[0]["id"], limitPrice=target),
                        mutation=True,
                    )
                matched = True
                break
        self.reconcile()
        if (
            target_r
            and self.current()["id"] == p["id"]
            and self.current().get("entry_bracket", {}).get("phase") not in ("done", "rejected")
        ):
            raise Uncertain("已提交入场，正在核对成交后的 R 止盈，请勿重复下单")
        return dict(ok=True, message="入场已提交" if matched else "入场已提交，保护委托待核对；请勿重复下单")


_SINGLE = None
_SINGLE_LOCK = threading.Lock()


def service():
    global _SINGLE
    with _SINGLE_LOCK:
        if _SINGLE is None:
            _SINGLE = Service()
    return _SINGLE


def records(with_fills=False):
    """Closed, broker-confirmed desk executions exposed to the existing Journal analytics."""
    if not PATH.exists():
        return []
    result = []
    with db() as c:
        plans = [json.loads(r[0]) for r in c.execute("SELECT body FROM plans")]
        if with_fills:
            trade_mfe.desk_fills([p for p in plans if p.get("status") == "closed"], c)
    for p in plans:
        if p.get("status") != "closed":
            continue
        day = journal_day(datetime.fromtimestamp(p["opened"] / 1000, NY))
        result.append(
            dict(
                id="topstep:" + p["id"],
                account=p["accountName"],
                day=day,
                day_id=None,
                symbol=p.get("contractName", p["symbol"] + p["contractId"].split(".")[-1]),
                product=p["symbol"],
                side="Long" if p["side"] == 1 else "Short",
                quantity=p["entry_qty"],
                entry=p["entry"],
                exit=p["exit"],
                entry_ms=p["opened"],
                exit_ms=p["closed"],
                gross=p["gross"],
                net=p["net"],
                fees=p["fees"],
                risk_budget=p.get("budget"),
                r=None,
                state="closed",
                source="csv",
                entry_count=len(p["parents"]),
                exit_count=len(p["pairs"]),
                stop_moves=sum(e["kind"] == "移动 SL" for e in p["events"]),
                fill_keys=["topstep:" + p["id"]],
            )
        )
        if with_fills:
            result[-1].update(
                planned_tp=trade_mfe.planned_target(p),
                _events=p.get("_events", []),
                desk_contract=p["contractId"],
                stopped=p.get("_stopped", False),
            )
            if not result[-1]["planned_tp"] and p.get("observedMfe"):
                result[-1]["mfe"] = p["observedMfe"]
    return result


def journal_details(ids, linked=None):
    if not PATH.exists() or not ids:
        return {}
    wanted = set(ids)
    groups = {}
    with db() as c:
        for row in c.execute("SELECT body FROM plans"):
            plan = json.loads(row[0])
            ident = journal_id(plan)
            if ident not in wanted or not plan.get("opened"):
                continue
            if (
                linked is not None
                and plan.get("closed")
                and "topstep:" + plan["id"] not in linked.get(ident, set())
            ):
                continue
            groups.setdefault(ident, []).append(plan)
    result = {}
    for ident, plans in groups.items():
        plans.sort(key=lambda p: p["opened"])
        events = []
        risks = []
        for p in plans:
            events.append(dict(kind="开仓", price=p["entry"], qty=p["entry_qty"], time=p["opened"]))
            if len(plans) > 1 and p.get("initialStop") is not None:
                events.append(
                    dict(kind="初始止损", price=p["initialStop"], qty=p["entry_qty"], time=p["opened"])
                )
            events.extend(p.get("events", []))
            if p.get("closed"):
                events.append(dict(kind="平仓", price=p["exit"], qty=p["entry_qty"], time=p["closed"]))
            risks.extend(p.get("risk_history", []))
        first, last = plans[0], plans[-1]
        peak = max((p["maxActualRisk"] for p in plans if p.get("maxActualRisk") is not None), default=None)
        result[ident] = dict(
            entry_grade=(first.get("snapshot") or {}).get("grade"),
            contract=first.get("contractName", first["symbol"]),
            state=last["status"],
            side=last["side"],
            events=events,
            actual_risk=last.get("actualRisk"),
            max_actual_risk=peak,
            risk_history=risks,
        )
    return result
