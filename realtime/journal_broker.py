"""Explicit, durable journal links to broker positions. No fuzzy auto-matching."""

from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
from zoneinfo import ZoneInfo
import journal_app as app


# USD per whole price point (not per tick). Existing importer values plus full-size contracts.
# CME: https://www.cmegroup.com/education/courses/introduction-to-futures/about-contract-notional-value
# https://www.cmegroup.com/markets/equities/dow-jones/e-mini-dow/overview
POINT_VALUES = {
    "NQ": 20,
    "MNQ": 2,
    "ES": 50,
    "MES": 5,
    "GC": 100,
    "MGC": 10,
    "YM": 5,
    "MYM": 0.5,
    "CL": 1000,
    "MCL": 100,
}
FAMILIES = {"MNQ": "NQ", "MES": "ES", "MGC": "GC", "MYM": "YM", "MCL": "CL"}


# Use the execution contract's tick value, even when a full-size chart was used.
TICK_SIZES = {"ES": 0.25, "NQ": 0.25, "YM": 1, "GC": 0.1, "CL": 0.01}
BE_TICKS = 3


def automatic_exit(trade):
    """Classify the exit independently of the Journal's gross/net display choice."""
    if trade.get("planned_tp"):
        return "tp"
    product = trade.get("product")
    tick = TICK_SIZES.get(FAMILIES.get(product, product))
    quantity = trade.get("quantity")
    gross = trade.get("gross")
    if gross is None and trade.get("net") is not None and trade.get("fees") is not None:
        gross = Decimal(str(trade["net"])) + abs(Decimal(str(trade["fees"])))
    if gross is not None:
        gross = Decimal(str(gross))
        if gross == 0:
            return "be"
        if tick and quantity and quantity > 0:
            value = Decimal(str(tick)) * Decimal(str(POINT_VALUES[product])) * Decimal(str(quantity))
            if abs(gross) <= value * BE_TICKS:
                return "be"
    elif tick and trade.get("entry") and trade.get("exit"):
        move = Decimal(str(trade["exit"])) - Decimal(str(trade["entry"]))
        if abs(move) <= Decimal(str(tick)) * BE_TICKS:
            return "be"
    if trade.get("stopped"):
        return "sl" if gross is not None and gross < 0 else "protected"
    if trade.get("stopped") is None and gross is not None and gross < 0:
        return "likely_sl"
    return "other"


def combined_exit(trades):
    # A gain in one account and a loss in another can net to zero without either exiting at BE.
    kinds = {automatic_exit(t) for t in trades}
    if len(kinds) == 1:
        return kinds.pop()
    if kinds == {"sl", "likely_sl"}:
        return "likely_sl"
    return "mixed" if kinds else ""


def risk_budget(trades):
    """Only broker records backed by a desk plan carry an immutable budget."""
    if not trades:
        return None
    total = Decimal(0)
    for r in trades:
        value = r.get("risk_budget")
        if not r["id"].startswith("topstep:") or isinstance(value, bool) or value is None:
            return None
        try:
            value = Decimal(str(value))
            if not value.is_finite() or value <= 0:
                return None
        except Exception:
            return None
        total += value
    return float(total)


def stop_value(raw):
    if raw in ("", None):
        return None
    try:
        if isinstance(raw, bool):
            raise ValueError()
        value = Decimal(str(raw))
        if not value.is_finite() or not 0 < value <= 10000000:
            raise ValueError()
        return float(value)
    except Exception:
        raise ValueError("请填写有效的初始止损价") from None


def stop_risk(stop, trades):
    if not trades:
        raise ValueError("请先关联券商成交")
    contracts = {
        (FAMILIES.get(r["product"], r["product"]), r["symbol"][len(r["product"]) :], r["side"])
        for r in trades
    }
    if len(contracts) != 1:
        raise ValueError("不同品种、合约月份或方向不能共用止损价，请直接填写风险金额")
    total = Decimal(0)
    for r in trades:
        point = POINT_VALUES.get(r["product"])
        if point is None:
            raise ValueError("该合约暂不支持止损价换算，请直接填写风险金额")
        distance = (Decimal(str(r["entry"])) - Decimal(str(stop))) * (1 if r["side"] == "Long" else -1)
        if distance <= 0:
            raise ValueError("初始止损：多单需低于入场均价，空单需高于入场均价")
        total += distance * Decimal(str(r["quantity"])) * Decimal(str(point))
    total = total.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    if not 0 < total <= 100000000:
        raise ValueError("计算出的风险金额超出有效范围")
    return float(total)


def peak_profit(price, trades):
    """Full-position price excursion estimate, not reconstructed scale-out equity."""
    if not trades:
        raise ValueError("请先关联券商成交")
    contracts = {
        (FAMILIES.get(r["product"], r["product"]), r["symbol"][len(r["product"]) :], r["side"])
        for r in trades
    }
    if len(contracts) != 1:
        raise ValueError("不同品种、月份或方向不能共用浮盈价，请手填最大浮盈 R")
    total = Decimal(0)
    for r in trades:
        point = POINT_VALUES.get(r["product"])
        if point is None:
            raise ValueError("该合约暂不支持浮盈价换算，请手填最大浮盈 R")
        distance = (Decimal(str(price)) - Decimal(str(r["entry"]))) * (1 if r["side"] == "Long" else -1)
        total += distance * Decimal(str(r["quantity"])) * Decimal(str(point))
    if not 0 <= total <= 100000000:
        raise ValueError("浮盈价需位于盈利方向：多单向上、空单向下")
    return float(total.quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def peak_price_value(raw):
    try:
        return stop_value(raw)
    except ValueError:
        raise ValueError("请填写有效的最大浮盈价") from None


def records():
    from web.live_analytics import records as load

    return load(include_members=True)


def resolve(links, brokers):
    found = {}
    missing = False
    for link in links:
        keys = set(link.get("fills", []))
        matches = (
            [r for r in brokers if keys.intersection(r.get("fill_keys", []))]
            if keys
            else [r for r in brokers if r["id"] == link["id"]]
        )
        # A split or deletion needs explicit re-selection, never an arbitrary replacement.
        if len(matches) != 1 or keys and not keys.issubset(set(matches[0].get("fill_keys", []))):
            missing = True
        else:
            found[matches[0]["id"]] = matches[0]
    return list(found.values()), missing


def metadata(trades):
    """Journal identity follows the earliest entry, not the candidate-list order."""
    if not trades:
        return {}
    first = min(trades, key=lambda r: (r["entry_ms"], r["id"]))
    symbols = sorted({FAMILIES.get(r["product"], r["product"]) for r in trades})
    return dict(
        time=datetime.fromtimestamp(first["entry_ms"] / 1000, ZoneInfo("America/New_York")).strftime("%H:%M"),
        symbol=" / ".join(symbols),
    )


def owners(c, brokers, exclude=None):
    from trade_journal import unpack

    result = {}
    for row in c.execute("SELECT * FROM trade_journal WHERE deleted_at IS NULL"):
        if row["id"] == exclude:
            continue
        entry = unpack(row)
        matched, _ = resolve(entry.get("broker_links", []), brokers)
        for r in matched:
            result.setdefault(r["id"], []).append(entry["id"])
    return result


def planned_tp(tag, trades):
    if tag:
        return tag == "tp"
    return bool(trades) and all(t.get("planned_tp") for t in trades)


def validate(body, previous, day, c, brokers):
    links = body.get("broker_links", previous.get("broker_links", []))
    if not isinstance(links, list) or len(links) > 30:
        raise ValueError("最多关联 30 笔成交")
    occupied = owners(c, brokers, body["id"]) if links else {}
    lookup = {r["id"]: r for r in brokers}
    clean = []
    seen = set()
    for link in links:
        if not isinstance(link, dict) or not isinstance(link.get("id"), str):
            raise ValueError("无效成交关联")
        # New selections resolve only by server IDs; client-supplied fill references are ignored.
        r = lookup.get(link["id"])
        if r is None:
            old = next((x for x in previous.get("broker_links", []) if x["id"] == link["id"]), None)
            matches, missing = resolve([old], brokers) if old else ([], True)
            if missing or not matches:
                raise ValueError("关联成交已变化，请重新选择成交")
            r = matches[0]
        if r["day"] != day:
            raise ValueError("请选择同一天的券商成交")
        if r["id"] in occupied:
            raise ValueError("这笔成交已关联其他 Journal，请先解除原关联")
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        clean.append(dict(id=r["id"], fills=r.get("fill_keys", [])))
    basis = body.get("broker_basis", previous.get("broker_basis", "gross"))
    if basis not in ("gross", "net"):
        raise ValueError("无效盈亏口径")
    stop = stop_value(body.get("initial_stop", previous.get("initial_stop")))
    selected, _ = resolve(clean, brokers)
    risk = (
        stop_risk(stop, selected)
        if stop is not None
        else body.get("initial_risk", previous.get("initial_risk"))
    )
    if risk in ("", None):
        risk = None
    else:
        try:
            if isinstance(risk, bool):
                raise ValueError()
            risk = Decimal(str(risk))
            if not risk.is_finite() or not 0 < risk <= 100000000:
                raise ValueError()
            risk = float(risk)
        except Exception:
            raise ValueError("初始风险金额必须大于 0") from None
    if clean:
        selected, _ = resolve(clean, brokers)
        if body.get("profitable") == "not_taken":
            raise ValueError("没做的 setup 不能关联实际成交")
        if any(r.get(basis) is None for r in selected):
            raise ValueError("所选成交缺少该口径的盈亏，请改用毛盈亏或补齐费用")
    tp = planned_tp(body.get("exit_tag", previous.get("exit_tag")), selected)
    peak_price = (
        None if tp else peak_price_value(body.get("max_profit_price", previous.get("max_profit_price")))
    )
    peak_amount = peak_profit(peak_price, selected) if peak_price is not None else None
    budget = risk_budget(selected)
    return dict(
        planned_tp=tp,
        broker_links=clean,
        broker_basis=basis,
        initial_risk=risk,
        initial_stop=stop,
        max_profit_price=peak_price,
        max_profit_amount=peak_amount,
        r_basis="budget" if budget else "initial_risk",
        r_basis_amount=budget or risk,
        **metadata(selected),
    )


def enrich(entries, brokers=None, occupied=None):
    if not any(r.get("broker_links") for r in entries):
        return entries
    brokers = records() if brokers is None else brokers
    if occupied is None:
        with app.db() as c:
            occupied = owners(c, brokers)
    result = []
    for entry in entries:
        if not entry.get("broker_links"):
            result.append(entry)
            continue
        e = dict(entry)
        matched, missing = resolve(e["broker_links"], brokers)
        conflict = any(len(occupied.get(r["id"], [])) > 1 for r in matched)
        if not missing and not conflict:
            e.update(metadata(matched))
            first = min(t["entry_ms"] for t in matched)
            e["entry_day"] = (
                datetime.fromtimestamp(first / 1000, ZoneInfo("America/New_York")).date().isoformat()
            )
        basis = e.get("broker_basis", "gross")
        unavailable = missing or conflict or any(r.get(basis) is None for r in matched)
        pnl = None if unavailable else float(sum((Decimal(str(r[basis])) for r in matched), Decimal(0)))
        e["exit_kind"] = e.get("exit_tag") or (combined_exit(matched) if not unavailable else "")
        e["broker"] = dict(
            trades=[dict(t, auto_exit=automatic_exit(t)) for t in matched],
            pnl=pnl,
            basis=basis,
            status="conflict" if conflict else "missing" if unavailable else "linked",
        )
        risk_error = ""
        if e.get("initial_stop") is not None:
            try:
                if missing or conflict:
                    raise ValueError("关联成交待核对")
                e["initial_risk"] = stop_risk(e["initial_stop"], matched)
            except ValueError as exc:
                e["initial_risk"] = None
                risk_error = str(exc)
        e["broker"]["risk_error"] = risk_error
        e["broker"]["peak_error"] = ""
        e["planned_tp"] = planned_tp(e.get("exit_tag"), matched if not missing and not conflict else [])
        if e["planned_tp"]:
            e.update(
                max_profit_r=None,
                max_profit_price=None,
                max_profit_amount=None,
                be_return="",
                be_target_hit=None,
            )
            e.pop("mfe", None)
            e.pop("mfe_auto", None)
        budget = risk_budget(matched) if not missing and not conflict else None
        denominator = budget or e.get("initial_risk")
        e["r_basis"] = "budget" if budget else "initial_risk"
        e["r_basis_amount"] = denominator
        if (
            budget
            and entry.get("r_basis") != "budget"
            and e.get("max_profit_price") is None
            and e.get("max_profit_r") is not None
            and e.get("initial_risk")
        ):
            e["max_profit_r"] = round(e["max_profit_r"] * e["initial_risk"] / budget, 4)
        if e.get("max_profit_price") is not None:
            try:
                if missing or conflict:
                    raise ValueError("浮盈价关联成交待核对")
                e["max_profit_amount"] = peak_profit(e["max_profit_price"], matched)
                e["max_profit_r"] = round(e["max_profit_amount"] / denominator, 4) if denominator else None
            except ValueError as exc:
                e["max_profit_r"] = None
                e["max_profit_amount"] = None
                e["broker"]["peak_error"] = str(exc)
        if pnl is None:
            e["profitable"] = None
            e["realized_r"] = None
        else:
            e["profitable"] = "breakeven" if e["exit_kind"] == "be" or pnl == 0 else pnl > 0
            if risk_error and not budget:
                e["realized_r"] = None
            elif denominator:
                e["realized_r"] = round(pnl / denominator, 4)
            elif e.get("realized_r") is not None and ((e["realized_r"] > 0) - (e["realized_r"] < 0)) != (
                (pnl > 0) - (pnl < 0)
            ):
                e["realized_r"] = None
            if e["exit_kind"] == "be":
                e["be_return"] = "whole"
            elif e.get("be_return") == "whole":
                e["be_return"] = ""
                e["be_target_hit"] = None
        if not missing and not conflict and not e["planned_tp"]:
            from trade_mfe import apply_peak

            apply_peak(e, matched)
        result.append(e)
    from trading_desk import journal_details

    linked = {e["id"]: {link["id"] for link in e.get("broker_links", [])} for e in result if e.get("id")}
    details = journal_details(linked.keys(), linked)
    for e in result:
        if e.get("id") in details:
            e["execution"] = details[e["id"]]
    return result


def snapshot(day):
    from review_calendar import valid_day
    from trade_journal import setup, unpack, desk_visibility

    valid_day(day)
    brokers = records()
    with app.db() as c:
        setup(c)
        used = owners(c, brokers)
        journals = [
            unpack(r)
            for r in c.execute("SELECT * FROM trade_journal WHERE day=? AND deleted_at IS NULL", (day,))
        ]
    rows = []
    for r in sorted((r for r in brokers if r["day"] == day), key=lambda r: (r["entry_ms"], r["id"])):
        rows.append(
            dict(
                r,
                auto_exit=automatic_exit(r),
                point_value=POINT_VALUES.get(r["product"]),
                price_family=FAMILIES.get(r["product"], r["product"]) + r["symbol"][len(r["product"]) :],
                time=datetime.fromtimestamp(r["entry_ms"] / 1000, ZoneInfo("America/New_York")).strftime(
                    "%H:%M"
                ),
                journal_ids=used.get(r["id"], []),
            )
        )
    from web.broker_removals import visible_entries

    journals = visible_entries(journals)
    visible = desk_visibility(journals)
    return dict(
        day=day,
        trades=rows,
        journals=enrich([j for j in journals if visible.get(j["id"], True)], brokers, used),
    )
