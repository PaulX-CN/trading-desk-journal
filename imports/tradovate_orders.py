"""Tradovate Orders.csv. One aggregated fill per executed order, in New York time."""

import csv
from trade_groups import journal_day
import io
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from imports.execution_csv import NY, VALUES, digest, number, pair_fills

REQUIRED = {
    "Account",
    "Order ID",
    "Contract",
    "B/S",
    "Fill Time",
    "Type",
    "Status",
    "Quantity",
    "Filled Qty",
    "Avg Fill Price",
}


def parse(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    groups = defaultdict(list)
    seen = {}
    for line, row in enumerate(reader, 2):
        try:
            if None in row or None in row.values():
                raise ValueError("列数不匹配，请使用原始 CSV")
            src = {k: v.strip() for k, v in row.items()}
            status = src["Status"].lower()
            qty = number(src.get("filledQty") or src["Filled Qty"] or "0")
            if src["Filled Qty"] and qty != number(src["Filled Qty"]):
                raise ValueError("已成交手数不一致")
            if qty == 0 and status != "filled" and not src["Fill Time"]:
                continue
            if status not in ("filled", "canceled", "cancelled", "expired"):
                raise ValueError("存在尚未结束的成交订单，请在订单结束后重新导出")
            total = number(src["Quantity"])
            price = number(src.get("decimalFillAvg") or src.get("avgPrice") or src["Avg Fill Price"])
            if not 0 < qty <= total or int(qty) != qty or price <= 0 or (status == "filled" and qty != total):
                raise ValueError("成交手数或均价无效")
            account, ident = src["Account"], src["Order ID"]
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", account) or not re.fullmatch(r"\d{1,40}", ident):
                raise ValueError("账户或订单号无效")
            if src.get("orderId") and src["orderId"] != ident:
                raise ValueError("订单号不一致")
            symbol = src["Contract"].upper()
            contract = re.fullmatch(r"([A-Z]+)[FGHJKMNQUVXZ]\d{1,4}", symbol)
            if not contract or contract[1] not in VALUES or src.get("Currency", "USD") != "USD":
                raise ValueError("暂不支持该合约或结算货币")
            if src.get("Product") and src["Product"].upper() != contract[1]:
                raise ValueError("品种与合约不符")
            side = src["B/S"].lower()
            if side not in ("buy", "sell"):
                raise ValueError("未知买卖方向")
            stamp = datetime.strptime(src["Fill Time"], "%m/%d/%Y %H:%M:%S").replace(tzinfo=NY)
            if stamp.utcoffset() != stamp.replace(fold=1).utcoffset():
                raise ValueError("夏令时切换时段无法确定成交时刻")
            key = digest(["tradovate", account, ident])
            signature = (symbol, stamp, side, qty, price, src["Type"])
            if key in seen:
                if seen[key] != signature:
                    raise ValueError("同一订单出现不同的成交数据")
                continue
            seen[key] = signature
            groups[account, symbol, journal_day(stamp)].append(
                dict(
                    key=key,
                    order=int(ident),
                    stamp=stamp,
                    ms=int(stamp.timestamp() * 1000),
                    qty=int(qty),
                    price=Decimal(format(price.normalize(), "f")),
                    commission=Decimal(0),
                    direction=1 if side == "buy" else -1,
                    raw=src,
                    line=line,
                    multiplier=VALUES[contract[1]],
                )
            )
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Tradovate 第 {line} 行：{exc}") from None
    rows = pair_fills(groups, account_prefix="tradovate:", source_format="tradovate_orders_v1")
    for r in rows:
        r["source_timezone"] = NY.key
        r["exit_order_type"] = r["raw"]["exit"]["Type"].lower()
    return rows
