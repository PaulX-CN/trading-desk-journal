"""Execution exports: pair complete trading days FIFO, preserving source fills."""

import csv
from trade_groups import journal_day
import hashlib
import io
import json
import re
from collections import defaultdict, deque
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

REQUIRED = {"Account", "Order ID", "Symbol", "Time", "Action", "Quantity", "Price", "Fill Id"}
VALUES = {"MNQ": 2, "NQ": 20, "MES": 5, "ES": 50, "MGC": 10, "MCL": 100, "MYM": Decimal("0.5")}
NY = ZoneInfo("America/New_York")


def number(value):
    try:
        result = Decimal(value.strip())
        if not result.is_finite():
            raise ValueError()
        return result
    except Exception:
        raise ValueError("无效数字") from None


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def sources(raw):
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
    header = next(reader, [])
    if not REQUIRED.issubset(header):
        raise ValueError("缺少执行流水字段")
    records, ignored = [], 0
    for line, cells in enumerate(reader, 2):
        if not cells or not any(cells):
            continue
        # MotiveWave omits the Account cell for its local SIM orders.
        # Recognize only this explicit form; other malformed rows remain errors.
        if (
            header[0] == "Account"
            and len(cells) == len(header) - 1
            and header[1] == "Order ID"
            and re.fullmatch(r"SIM-\d+", cells[0])
        ):
            candidate = dict(zip(header[1:], cells))
            if candidate.get("Action") in ("BOT", "SLD"):
                ignored += 1
                continue
        if len(cells) != len(header):
            raise ValueError(f"执行流水第 {line} 行：字段数量与表头不一致")
        records.append((line, dict(zip(header, cells))))
    return records, ignored


def parse(raw):
    records, _ = sources(raw)
    days = defaultdict(list)
    seen = set()
    for line, source in records:
        try:
            account = source["Account"].strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", account):
                raise ValueError("账户标识不正确")
            symbol = source["Symbol"].strip().upper()
            match = re.fullmatch(r"(MNQ|NQ|MES|ES|MGC|MCL|MYM)[FGHJKMNQUVXZ]\d{1,4}", symbol)
            if not match:
                raise ValueError("暂不支持该合约的盈亏计算")
            stamp = datetime.strptime(source["Time"].strip(), "%m/%d/%Y %H:%M:%S.%f%z")
            qty, price = number(source["Quantity"]), number(source["Price"])
            if qty <= 0 or qty != int(qty) or price <= 0:
                raise ValueError("数量或成交价不正确")
            action = source["Action"].strip()
            if action not in ("BOT", "SLD"):
                raise ValueError("买卖方向必须为 BOT / SLD")
            commission_text = source.get("Commission", "").strip()
            commission = number(commission_text) if commission_text else Decimal(0)
            if commission < 0:
                raise ValueError("负佣金需单独核对")
            ticket = source.get("Ticket", "").strip() or source["Order ID"].strip()
            fill = source["Fill Id"].strip()
            if not ticket and not fill:
                raise ValueError("缺少执行标识")
            identity = (
                [account, symbol, "fill", fill]
                if fill
                else [account, symbol, "ticket-time", ticket, stamp.isoformat(), action]
            )
            key = digest(identity)
            if key in seen:
                raise ValueError("重复或不明确的执行标识，请提供逐笔唯一 Fill Id")
            seen.add(key)
            day = journal_day(stamp)
            days[(account, symbol, day)].append(
                dict(
                    key=key,
                    stamp=stamp,
                    ms=int(stamp.timestamp() * 1000),
                    qty=int(qty),
                    price=price,
                    commission=commission,
                    direction=1 if action == "BOT" else -1,
                    raw=source,
                    line=line,
                    multiplier=VALUES[match[1]],
                )
            )
        except (ValueError, KeyError) as exc:
            raise ValueError(f"执行流水第 {line} 行：{exc}") from None
    return pair_fills(days)


def pair_fills(days, account_prefix="executions:", source_format="executions_v1"):
    if not days:
        raise ValueError("文件没有执行记录")
    result = []
    for (account, symbol, day), fills in sorted(days.items()):
        if sum(f["direction"] * f["qty"] for f in fills):
            raise ValueError(f"{account} / {day} / {symbol} 未配平，请导出当天完整开平仓执行记录")
        opened = deque()
        for fill in sorted(fills, key=lambda f: (f["stamp"], f.get("order", f["key"]))):
            remaining = fill["qty"]
            while remaining and opened and opened[0]["fill"]["direction"] != fill["direction"]:
                lot = opened[0]
                entry = lot["fill"]
                qty = min(remaining, lot["remaining"])
                gross = (fill["price"] - entry["price"]) * entry["direction"] * qty * fill["multiplier"]
                commission = (entry["commission"] / entry["qty"] + fill["commission"] / fill["qty"]) * qty
                identity = [
                    entry["key"],
                    fill["key"],
                    entry["qty"] - lot["remaining"],
                    fill["qty"] - remaining,
                ]
                result.append(
                    dict(
                        id="execution-" + digest(identity)[:40],
                        account=account_prefix + account,
                        symbol=symbol,
                        day=day,
                        entry_ms=entry["ms"],
                        exit_ms=fill["ms"],
                        entry=str(entry["price"]),
                        exit=str(fill["price"]),
                        qty=qty,
                        side="Long" if entry["direction"] == 1 else "Short",
                        reported_pnl=str(gross),
                        fees="0",
                        commissions=str(commission),
                        costs_known=False,
                        pnl_origin="fifo_from_exported_prices",
                        price_precision="exported_average",
                        source_format=source_format,
                        source_line=fill["line"],
                        raw=dict(entry=entry["raw"], exit=fill["raw"]),
                    )
                )
                lot["remaining"] -= qty
                remaining -= qty
                if not lot["remaining"]:
                    opened.popleft()
            if remaining:
                opened.append(dict(fill=fill, remaining=remaining))
        if opened:
            raise ValueError("执行记录未完整配对")
    return result
