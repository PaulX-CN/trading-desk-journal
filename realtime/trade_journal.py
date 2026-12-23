"""Manual per-trade journal and classification statistics; independent of broker PnL."""

import json
import re
from decimal import Decimal, InvalidOperation
from datetime import datetime
from zoneinfo import ZoneInfo
import journal_app as app
import journal_broker
from review_calendar import valid_day

GRADES = ("A+", "A", "B", "C")
EMOTIONS = ("平静", "FOMO", "焦虑", "犹豫", "兴奋", "想扳回亏损")
CONFIDENCE = ("", "有信心", "一般", "没信心")
BE_RETURNS = {"": "未标记", "whole": "整单回到 BE", "runner": "runner 回到 BE"}


def setup(c):
    c.executescript("""CREATE TABLE IF NOT EXISTS trade_journal(
      id TEXT PRIMARY KEY, day TEXT NOT NULL, body TEXT NOT NULL, version INTEGER NOT NULL,
      created TEXT NOT NULL, updated TEXT NOT NULL, deleted_at TEXT);
      CREATE INDEX IF NOT EXISTS trade_journal_day ON trade_journal(day);
      CREATE TABLE IF NOT EXISTS trade_journal_versions(
      id TEXT, version INTEGER, body TEXT NOT NULL, updated TEXT NOT NULL,
      PRIMARY KEY(id,version));""")


def unpack(row):
    values = dict(
        entry_emotions=[],
        entry_confidence="",
        emotion_notes="",
        custom_emotion="",
        max_profit_r=None,
        realized_r=None,
        be_return="",
        be_target_hit=None,
        broker_links=[],
        broker_basis="gross",
        initial_risk=None,
        initial_stop=None,
        max_profit_price=None,
        max_profit_amount=None,
    )
    values.update(json.loads(row["body"]))
    return dict(
        values,
        id=row["id"],
        day=row["day"],
        version=row["version"],
        created=row["created"],
        updated=row["updated"],
    )


def grade_rank(value):
    return GRADES.index(value) if value in GRADES else len(GRADES)


def completed(row):
    return type(row.get("profitable")) is bool or row.get("profitable") == "breakeven"


def desk_visibility(rows):
    """Explicit external records share the original draft ID without a desk fill."""
    import sqlite3
    from contextlib import closing
    import trading_desk

    desk = {}
    if rows and trading_desk.PATH.exists():
        with closing(sqlite3.connect(trading_desk.PATH.as_uri() + "?mode=ro", uri=True)) as c:
            for ident, body in c.execute("SELECT id,body FROM plans"):
                plan = json.loads(body)
                desk[ident] = plan.get("status") == "external" or plan.get("entry_qty", 0) > 0
    return desk


def review_entries(rows):
    from web.broker_removals import visible_entries

    rows = visible_entries(rows)
    desk = desk_visibility(rows)
    return [
        r
        for r in rows
        if desk.get(
            r["id"],
            r.get("profitable") != "not_taken"
            and (completed(r) or bool(r.get("broker_links")) or r.get("realized_r") is not None),
        )
    ]


def text(body, key, limit):
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{key} 最多 {limit} 字")
    return value.strip()


def r_value(value, label, minimum=-100000):
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)) or len(str(value)) > 30:
        raise ValueError(f"{label}请填写有效的 R 倍数")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{label}请填写有效的 R 倍数") from None
    if not number.is_finite() or not minimum <= number <= 100000:
        raise ValueError(f"{label}超出有效范围")
    return float(round(number, 4))


def profit_summary(rows):
    actual = [r for r in rows if completed(r)]
    peaks = [r for r in actual if not r.get("planned_tp") and r.get("max_profit_r") is not None]
    pairs = [r for r in peaks if r.get("realized_r") is not None]
    followed = [
        r
        for r in actual
        if r.get("be_return") in ("whole", "runner") and type(r.get("be_target_hit")) is bool
    ]
    avg = lambda key: round(sum(r[key] for r in pairs) / len(pairs), 2) if pairs else None
    return dict(
        recorded=len(peaks),
        paired=len(pairs),
        average_peak=avg("max_profit_r"),
        average_realized=avg("realized_r"),
        average_giveback=round(sum(r["max_profit_r"] - r["realized_r"] for r in pairs) / len(pairs), 2)
        if pairs
        else None,
        whole_be=sum(r.get("be_return") == "whole" for r in actual),
        runner_be=sum(r.get("be_return") == "runner" for r in actual),
        be_followed=len(followed),
        be_target_hit=sum(r["be_target_hit"] for r in followed),
        be_followup=[
            dict(
                kind=kind,
                observed=sum(r["be_return"] == kind for r in followed),
                reached=sum(r["be_return"] == kind and r["be_target_hit"] for r in followed),
            )
            for kind in ("whole", "runner")
        ],
    )


def profit_labels(entry):
    if entry.get("profitable") == "not_taken":
        return []
    peak, final = entry.get("max_profit_r"), entry.get("realized_r")
    labels = []
    if entry.get("max_profit_price") is not None:
        labels.append(f"浮盈价 {entry['max_profit_price']:g} · 全仓折算")
    if entry.get("max_profit_amount") is not None:
        labels.append(f"浮盈折算 ${entry['max_profit_amount']:g}")
    if peak is not None:
        labels.append(f"最大浮盈 {peak:g}R")
    if final is not None:
        labels.append(f"最终落袋 {final:+g}R")
    if peak is not None and final is not None:
        labels.append(f"峰值回吐 {round(peak - final, 4):g}R")
    if entry.get("be_return") in ("whole", "runner"):
        labels.append(BE_RETURNS[entry["be_return"]])
    if entry.get("be_return") in ("whole", "runner") and type(entry.get("be_target_hit")) is bool:
        labels.append("BE 后到达原目标" if entry["be_target_hit"] else "BE 后未到原目标")
    return labels


def save(body, *, inherit_images=None, single_link=False):
    if not isinstance(body, dict):
        raise ValueError("无效记录")
    ident = app.valid_id(body.get("id"))
    action = body.get("action", "save")
    if action not in ("save", "delete", "restore"):
        raise ValueError("无效操作")
    if type(body.get("version")) is not int:
        raise ValueError("缺少记录版本")
    if action == "save":
        day = valid_day(body.get("day"))
        values = {
            k: text(body, k, n) for k, n in [("title", 120), ("symbol", 30), ("time", 5), ("notes", 10000)]
        }
        if values["time"] and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", values["time"]):
            raise ValueError("时间格式不正确")
        if body.get("in_system") is not None and type(body.get("in_system")) is not bool:
            raise ValueError("请选择是否符合系统")
        if body.get("grade") not in (None, "", *GRADES):
            raise ValueError("请选择 A+、A、B 或 C 评级")
        values.update(in_system=body.get("in_system"), grade=body.get("grade") or None)
        images = body.get("images", [])
        if not isinstance(images, list) or len(images) > 12:
            raise ValueError("每笔最多 12 张图片")
        total = 0
        for item in images:
            if not isinstance(item, dict):
                raise ValueError("无效图片")
            text(item, "caption", 2000)
            if "data" in item:
                if not isinstance(item["data"], str):
                    raise ValueError("无效图片数据")
                total += len(item["data"])
        if total > 11200000:
            raise ValueError("本次新增图片总计不超过 8 MB")
    with app.db() as c:
        setup(c)
        prior = c.execute("SELECT body FROM trade_journal WHERE id=?", (ident,)).fetchone()
    prior_body = json.loads(prior["body"]) if prior else {}
    if body.get("practice") or "setup_result" in body:
        raise ValueError("不支持此记录类型")
    needs_broker = body.get("broker_links") or prior_body.get("broker_links")
    broker_rows = journal_broker.records() if needs_broker else []
    with app.db() as c:
        setup(c)
        c.commit()
        c.execute("BEGIN IMMEDIATE")
        old = c.execute("SELECT * FROM trade_journal WHERE id=?", (ident,)).fetchone()
        if body["version"] != (old["version"] if old else 0):
            raise ValueError("记录已在其他页面更新，请保留草稿并刷新后重试")
        if action != "save" and not old:
            raise ValueError("记录不存在")
        if old and old["deleted_at"] and action != "restore":
            raise ValueError("记录已删除")
        version = body["version"] + 1
        stamp = app.now()
        if action == "save":
            previous = unpack(old) if old else {}
            values.update(journal_broker.validate(body, previous, day, c, broker_rows or []))
            if single_link and len(values["broker_links"]) > 1:
                # Older combined entries can still be edited or split, never extended.
                existing, _ = journal_broker.resolve(previous.get("broker_links", []), broker_rows)
                if not {t["id"] for t in values["broker_links"]} <= {t["id"] for t in existing}:
                    raise ValueError("一条复盘只能关联一笔成交，请为下一笔单独记录")
            tag = body.get("exit_tag", previous.get("exit_tag", ""))
            if tag not in ("", "be", "sl", "tp", "other"):
                raise ValueError("请选择有效的离场方式")
            values["exit_tag"] = tag
            emotions = body.get("entry_emotions", previous.get("entry_emotions", []))
            confidence = body.get("entry_confidence", previous.get("entry_confidence", ""))
            if (
                not isinstance(emotions, list)
                or len(emotions) > len(EMOTIONS)
                or any(not isinstance(e, str) or e not in EMOTIONS for e in emotions)
            ):
                raise ValueError("请选择有效的开单情绪")
            if not isinstance(confidence, str) or confidence not in CONFIDENCE:
                raise ValueError("请选择有效的开单信心")
            emotion_notes = text(
                {"emotion_notes": body.get("emotion_notes", previous.get("emotion_notes", ""))},
                "emotion_notes",
                3000,
            )
            custom_emotion = text(
                {"custom_emotion": body.get("custom_emotion", previous.get("custom_emotion", ""))},
                "custom_emotion",
                200,
            )
            values.update(
                entry_emotions=list(dict.fromkeys(emotions)),
                entry_confidence=confidence,
                emotion_notes=emotion_notes,
                custom_emotion=custom_emotion,
            )
            peak = (
                None
                if values["planned_tp"]
                else r_value(body.get("max_profit_r", previous.get("max_profit_r")), "最大浮盈", 0)
            )
            if (
                peak is not None
                and values.get("r_basis") == "budget"
                and body.get("r_basis", previous.get("r_basis")) != "budget"
                and values.get("max_profit_price") is None
                and values.get("initial_risk")
            ):
                peak = round(peak * values["initial_risk"] / values["r_basis_amount"], 4)
            final = r_value(body.get("realized_r", previous.get("realized_r")), "最终落袋")
            outcome = body.get("profitable")
            exit_kind = values.get("exit_tag", "")
            if values["broker_links"]:
                effective = journal_broker.enrich([dict(values, realized_r=final)], broker_rows, {})[0]
                if final is not None and effective.get("realized_r") is None:
                    raise ValueError("最终 R 与券商盈亏方向不一致，请修正 R 或填写初始风险")
                outcome = effective["profitable"]
                final = effective.get("realized_r")
                exit_kind = effective["exit_kind"]
                if values.get("max_profit_price") is not None:
                    peak = effective.get("max_profit_r")
            if not values["broker_links"] and outcome != "not_taken" and final is not None:
                outcome = "breakeven" if final == 0 else final > 0
            if (
                outcome is not None
                and type(outcome) is not bool
                and outcome not in ("not_taken", "breakeven")
            ):
                raise ValueError("请选择交易结果，或填写最终落袋 R")
            if not values["broker_links"] and exit_kind == "be" and outcome != "not_taken":
                outcome = "breakeven"
            values["profitable"] = outcome
            be_return = body.get("be_return", previous.get("be_return", ""))
            if not isinstance(be_return, str) or be_return not in BE_RETURNS:
                raise ValueError("请选择有效的保本回吐情况")
            target_hit = body.get("be_target_hit", previous.get("be_target_hit"))
            if target_hit is not None and type(target_hit) is not bool:
                raise ValueError("请选择 BE 后是否到达原目标")
            if outcome == "not_taken":
                peak, final, be_return = None, None, ""
                if values["planned_tp"]:
                    values.update(planned_tp=False, exit_tag="")
            elif values["planned_tp"]:
                be_return = ""
            elif exit_kind == "be":
                be_return = "whole"
            elif not values["broker_links"] and outcome == "breakeven":
                be_return = "whole"
            elif be_return == "whole":
                be_return = ""
            if not be_return:
                target_hit = None
            if peak is not None and final is not None and final > peak:
                raise ValueError("最终落袋不能高于最大浮盈；分批减仓时，峰值需包含已落袋收益")
            values.update(max_profit_r=peak, realized_r=final, be_return=be_return, be_target_hit=target_hit)
            # Legacy names are retained in storage, but no longer required by the UI.
            if old and "title" not in body:
                values["title"] = json.loads(old["body"]).get("title", "")
            allowed = {f["name"]: f for f in json.loads(old["body"])["images"]} if old else {}
            # Internal setup copying only. Never accept an image source from request JSON.
            if inherit_images and not old:
                allowed = {f["name"]: f for f in inherit_images["images"]}
            cleaned = []
            for item in images:
                if "data" in item:
                    file = app.attachments([dict(data=item["data"])])[0]
                else:
                    if item.get("name") not in allowed:
                        raise ValueError("图片不属于这笔交易")
                    file = {k: v for k, v in allowed[item["name"]].items() if k != "caption"}
                cleaned.append(dict(file, caption=text(item, "caption", 2000)))
            values["images"] = cleaned
            raw = json.dumps(values, ensure_ascii=False)
            c.execute(
                "INSERT INTO trade_journal VALUES(?,?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET day=excluded.day,body=excluded.body,version=excluded.version,updated=excluded.updated",
                (ident, day, raw, version, stamp, stamp),
            )
        else:
            raw = old["body"]
            day = old["day"]
            if action == "restore" and json.loads(raw).get("broker_links"):
                previous = unpack(old)
                brokers = broker_rows
                journal_broker.validate(dict(previous, id=ident), previous, day, c, brokers)
            c.execute(
                "UPDATE trade_journal SET version=?,updated=?,deleted_at=? WHERE id=?",
                (version, stamp, stamp if action == "delete" else None, ident),
            )
        c.execute(
            "INSERT INTO trade_journal_versions VALUES(?,?,?,?)",
            (
                ident,
                version,
                json.dumps(dict(day=day, action=action, body=json.loads(raw)), ensure_ascii=False),
                stamp,
            ),
        )
        record = unpack(c.execute("SELECT * FROM trade_journal WHERE id=?", (ident,)).fetchone())
    return dict(entry=journal_broker.enrich([record])[0], deleted=action == "delete")


def snapshot(args=None):
    args = args or {}
    filters = {k: str(args.get(k) or "") for k in ("start", "end", "in_system", "profitable", "grade", "q")}
    for k in ("start", "end"):
        if filters[k]:
            valid_day(filters[k])
    if filters["start"] and filters["end"] and filters["start"] > filters["end"]:
        raise ValueError("日期范围不正确")
    for k in ("in_system", "profitable"):
        allowed = ("", "yes", "no", "not_taken", "breakeven") if k == "profitable" else ("", "yes", "no")
        if filters[k] not in allowed:
            raise ValueError("无效分类")
    if filters["grade"] not in ("", *GRADES):
        raise ValueError("无效评级")
    if len(filters["q"]) > 120:
        raise ValueError("搜索内容过长")
    sort = args.get("sort") or "grade"
    if sort not in ("grade", "time"):
        raise ValueError("无效排序方式")
    try:
        page = max(1, int(args.get("page", 1)))
    except (ValueError, TypeError):
        raise ValueError("无效页码") from None
    with app.db() as c:
        setup(c)
        rows = [
            unpack(r)
            for r in c.execute(
                "SELECT * FROM trade_journal WHERE deleted_at IS NULL ORDER BY day DESC,created DESC,id DESC"
            )
        ]
    if args.get("mode") in (None, "live"):
        if args.get("mfe") == "1":
            brokers = journal_broker.records()
            with app.db() as c:
                occupied = journal_broker.owners(c, brokers)
            rows = review_entries(journal_broker.enrich(rows, brokers, occupied))
        else:
            rows = review_entries(journal_broker.enrich(rows))
    else:
        raise ValueError("无效记录类型")
    rows = [
        r
        for r in rows
        if (not filters["start"] or r["day"] >= filters["start"])
        and (not filters["end"] or r["day"] <= filters["end"])
        and all(
            not filters[k]
            or r[k] == (filters[k] if filters[k] in ("not_taken", "breakeven") else filters[k] == "yes")
            for k in ("in_system", "profitable")
        )
        and (not filters["grade"] or r["grade"] == filters["grade"])
        and (
            not filters["q"]
            or filters["q"].casefold()
            in " ".join(
                [
                    r["symbol"],
                    r["notes"],
                    r["emotion_notes"],
                    r["custom_emotion"],
                    r["entry_confidence"],
                    *r["entry_emotions"],
                    *[i["caption"] for i in r["images"]],
                ]
            ).casefold()
        )
    ]
    thresholds = None
    if args.get("mfe") == "1":
        import trade_mfe

        fallback = r_value(args.get("mfe_basis"), "参考风险", 0.01)
        thresholds = trade_mfe.summary(rows, trade_mfe.unlinked(brokers, occupied, filters), fallback)

    # Stable chronological tie-break within each rating, with newest days first.
    def chronology(r):
        return (r.get("entry_day", r["day"]), not bool(r["time"]), r["time"], r["created"], r["id"])

    rows.sort(key=chronology)
    if sort == "grade":
        rows.sort(key=lambda r: grade_rank(r["grade"]))
    rows.sort(key=lambda r: r["day"], reverse=True)
    total = len(rows)
    executed = sum(completed(r) for r in rows)
    wins = sum(r["profitable"] is True for r in rows)
    inside = sum(r["in_system"] is True for r in rows if completed(r))
    quadrants = [
        dict(in_system=s, profitable=p, count=sum(r["in_system"] == s and r["profitable"] == p for r in rows))
        for s, p in [
            (True, True),
            (True, False),
            (False, True),
            (False, False),
            (True, "not_taken"),
            (False, "not_taken"),
            (True, "breakeven"),
            (False, "breakeven"),
        ]
    ]
    grades = []
    for grade in GRADES:
        subset = [r for r in rows if r["grade"] == grade]
        n = len(subset)
        grades.append(
            dict(
                grade=grade,
                count=n,
                executed=sum(completed(r) for r in subset),
                not_taken=sum(r["profitable"] == "not_taken" for r in subset),
                breakeven=sum(r["profitable"] == "breakeven" for r in subset),
                wins=sum(r["profitable"] is True for r in subset),
                in_system=sum(r["in_system"] is True for r in subset if completed(r)),
                assessed=sum(type(r["in_system"]) is bool for r in subset if completed(r)),
            )
        )
    days = []
    for day in sorted({r["day"] for r in rows}, reverse=True):
        subset = [r for r in rows if r["day"] == day]
        days.append(
            dict(
                day=day,
                count=len(subset),
                executed=sum(completed(r) for r in subset),
                not_taken=sum(r["profitable"] == "not_taken" for r in subset),
                breakeven=sum(r["profitable"] == "breakeven" for r in subset),
                wins=sum(r["profitable"] is True for r in subset),
                in_system=sum(r["in_system"] is True for r in subset if completed(r)),
                assessed=sum(type(r["in_system"]) is bool for r in subset if completed(r)),
            )
        )
    pages = max(1, (total + 29) // 30)
    page = min(page, pages)
    return dict(
        today=datetime.now(ZoneInfo("America/New_York")).date().isoformat(),
        filters=filters,
        sort=sort,
        entries=rows[(page - 1) * 30 : page * 30],
        page=page,
        pages=pages,
        total=total,
        thresholds=thresholds,
        stats=dict(
            count=total,
            executed=executed,
            not_taken=sum(r["profitable"] == "not_taken" for r in rows),
            pending=sum(r["profitable"] is None for r in rows),
            assessed=sum(type(r["in_system"]) is bool for r in rows if completed(r)),
            breakeven=sum(r["profitable"] == "breakeven" for r in rows),
            wins=wins,
            in_system=inside,
            days=len(days),
            quadrants=quadrants,
            grades=grades,
            daily=days,
            profit=profit_summary(rows),
        ),
    )
