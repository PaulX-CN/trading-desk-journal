"""12-column closed-trade statement. Row numbers are display order, not IDs."""

import csv, io, re, json, hashlib
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

COLUMNS = (
    "sequence",
    "account",
    "symbol",
    "side",
    "entered",
    "exited",
    "quantity",
    "entry",
    "exit",
    "gross",
    "fee_adjustment",
    "net",
)


def matches(row):
    return len(row) == 12 and row[0].strip().isdigit() and row[3].strip() in ("Long", "Short")


def money(value):
    text = value.strip().replace(",", "").replace("$", "").replace("−", "-")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        n = Decimal(text)
    except Exception:
        raise ValueError("金额格式不正确") from None
    if not n.is_finite():
        raise ValueError("金额必须为有限数字")
    return n


def stamp(value):
    local = datetime.strptime(value.strip(), "%m/%d/%Y, %I:%M:%S %p")
    tz = ZoneInfo("America/New_York")
    candidates = {
        int(d.timestamp() * 1000)
        for fold in (0, 1)
        if (d := local.replace(tzinfo=tz, fold=fold))
        .astimezone(timezone.utc)
        .astimezone(tz)
        .replace(tzinfo=None)
        == local
    }
    if len(candidates) != 1:
        raise ValueError("夏令时切换时段时间不明确，请提供带 UTC 偏移的原始成交导出")
    return candidates.pop()


def parse(raw):
    text = raw.decode("utf-8-sig")
    lines = list(csv.reader(io.StringIO(text), delimiter="\t" if "\t" in text.partition("\n")[0] else ","))
    lines = [r for r in lines if any(v.strip() for v in r)]
    if not lines:
        raise ValueError("文件没有成交记录")
    if not matches(lines[0]):
        if len(lines) < 2 or not matches(lines[1]):
            raise ValueError(
                "暂不支持此 CSV 格式，请提供包含列名的成交导出；支持 TopstepX Trades 或当前 12 列账户成交表"
            )
        lines = lines[1:]
    result = []
    counts = Counter()
    for number, row in enumerate(lines, 1):
        try:
            if not matches(row):
                raise ValueError("需要 12 列，且方向为 Long / Short")
            r = dict(zip(COLUMNS, row))
            account = r["account"].strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", account):
                raise ValueError("账户标识不正确")
            symbol = r["symbol"].strip().upper()
            match = re.fullmatch(r"/?([A-Z]+)([FGHJKMNQUVXZ])(\d{1,4})(?::[A-Z]+)?", symbol)
            if not match:
                raise ValueError("无法识别期货合约")
            symbol = match[1] + match[2] + match[3][-1]
            entry_ms, exit_ms = stamp(r["entered"]), stamp(r["exited"])
            if exit_ms < entry_ms:
                raise ValueError("离场早于入场")
            qty = money(r["quantity"])
            entry, exit_ = money(r["entry"]), money(r["exit"])
            gross, adjustment, net = (money(r[k]) for k in ("gross", "fee_adjustment", "net"))
            if qty <= 0 or qty != qty.to_integral_value() or min(entry, exit_) <= 0:
                raise ValueError("数量或成交价不正确")
            if adjustment > 0:
                raise ValueError("费用列应为扣款，正向返费需单独适配")
            if abs(gross + adjustment - net) > Decimal(".005"):
                raise ValueError("毛盈亏、费用与净盈亏不一致")
            canonical = lambda n: format(n.normalize(), "f")
            trade = dict(
                account="statement:" + account,
                symbol=symbol,
                day=datetime.fromtimestamp(exit_ms / 1000, ZoneInfo("America/New_York")).date().isoformat(),
                entry_ms=entry_ms,
                exit_ms=exit_ms,
                entry=canonical(entry),
                exit=canonical(exit_),
                qty=int(qty),
                side=r["side"].strip(),
                reported_pnl=canonical(gross),
                reported_net=canonical(net),
                fees=canonical(-adjustment),
                commissions="0",
                source_format="account_statement_v1",
                source_timezone="America/New_York",
                price_precision="displayed_1dp",
                id_method="content_multiplicity",
            )
            key = hashlib.sha256(json.dumps(trade, sort_keys=True).encode()).hexdigest()
            counts[key] += 1
            trade.update(
                id="statement-" + key[:32] + "-" + str(counts[key]),
                source_line=number,
                raw={k: v for k, v in r.items() if k != "sequence"},
            )
            result.append(trade)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"账户成交表第 {number} 行：{exc}") from None
    return result
