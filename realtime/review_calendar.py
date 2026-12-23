"""User-curated daily market atlas. Stored locally; no model calls."""

import json
import re
from decimal import Decimal
from datetime import date, datetime
from zoneinfo import ZoneInfo
import journal_app as app

FIELDS = ("summary", "lesson")
BODY_STATES = ("", "精力充沛", "正常", "疲劳", "不适")


def setup(c):
    c.execute(
        "CREATE TABLE IF NOT EXISTS review_calendar(day TEXT PRIMARY KEY,body TEXT NOT NULL,version INTEGER NOT NULL,updated TEXT NOT NULL)"
    )
    c.execute(
        "CREATE TABLE IF NOT EXISTS review_calendar_versions(day TEXT,version INTEGER,body TEXT NOT NULL,updated TEXT NOT NULL,PRIMARY KEY(day,version))"
    )


def valid_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期格式不正确")
    date.fromisoformat(value)
    return value


def unpack(row, day):
    values = dict(summary="", lesson="", body_state="", body_notes="", examples=[])
    if row:
        values.update(json.loads(row["body"]))
    return dict(
        values, day=day, version=row["version"] if row else 0, updated=row["updated"] if row else None
    )


def snapshot(month=None, day=None):
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    month = month or (day or today)[:7]
    if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("月份格式不正确")
    date.fromisoformat(month + "-01")
    if day:
        valid_day(day)
    with app.db() as c:
        setup(c)
        days = []
        atlas = []
        for r in c.execute("SELECT * FROM review_calendar WHERE day LIKE ? ORDER BY day", (month + "-%",)):
            entry = unpack(r, r["day"])
            examples = entry["examples"]
            images = [f for e in examples for f in e["files"]]
            atlas.extend(dict(day=r["day"], **e) for e in examples)
            days.append(
                dict(
                    day=r["day"],
                    summary=entry["summary"][:100],
                    lesson=bool(entry["lesson"]),
                    premarket=bool(entry["body_state"] or entry["body_notes"]),
                    count=len(examples),
                    cover=images[0]["name"] if images else None,
                )
            )
        # Journal records now supply the calendar's trades; old atlas data remains archived.
        import trade_journal

        trade_journal.setup(c)
        calendar_days = {
            d["day"]: dict(d, count=0, cover=None, grades={}, realized_r=None, r_count=0, executed=0)
            for d in days
        }
        trades = [
            trade_journal.unpack(r)
            for r in c.execute(
                "SELECT * FROM trade_journal WHERE day LIKE ? AND deleted_at IS NULL", (month + "-%",)
            )
        ]
        trades = trade_journal.review_entries(trade_journal.journal_broker.enrich(trades))
        trades.sort(key=lambda r: (trade_journal.grade_rank(r["grade"]), r["time"], r["created"]))
        for trade in trades:
            d = calendar_days.setdefault(
                trade["day"],
                dict(
                    day=trade["day"],
                    summary="",
                    lesson=False,
                    count=0,
                    cover=None,
                    grades={},
                    realized_r=None,
                    r_count=0,
                    executed=0,
                ),
            )
            d["count"] += 1
            if trade["grade"]:
                d["grades"][trade["grade"]] = d["grades"].get(trade["grade"], 0) + 1
            if not d["cover"] and trade["images"]:
                d["cover"] = trade["images"][0]["name"]
            if trade_journal.completed(trade):
                d["executed"] += 1
                if trade.get("realized_r") is not None:
                    d["r_count"] += 1
                    d["realized_r"] = float(
                        Decimal(str(d["realized_r"] or 0)) + Decimal(str(trade["realized_r"]))
                    )
        entry = unpack(
            c.execute("SELECT * FROM review_calendar WHERE day=?", (day or today,)).fetchone(), day or today
        )
    return dict(
        today=today,
        month=month,
        days=days,
        calendar_days=sorted(calendar_days.values(), key=lambda d: d["day"]),
        atlas=atlas,
        entry=entry,
    )


def save(body):
    if not isinstance(body, dict):
        raise ValueError("无效记录")
    day = valid_day(body.get("day"))
    values = {k: body.get(k, "") for k in FIELDS}
    if any(not isinstance(v, str) or len(v) > 6000 for v in values.values()):
        raise ValueError("总结与教训各不超过 6000 字")
    examples = body.get("examples", [])
    if not isinstance(examples, list) or len(examples) > 12:
        raise ValueError("每天最多收藏 12 个案例")
    with app.db() as c:
        setup(c)
        c.commit()
        c.execute("BEGIN IMMEDIATE")
        old = unpack(c.execute("SELECT * FROM review_calendar WHERE day=?", (day,)).fetchone(), day)
        if type(body.get("version")) is not int or body["version"] != old["version"]:
            raise ValueError("这天的记录已在其他页面更新，请保留草稿并刷新后重试")
        state = body.get("body_state", old["body_state"])
        notes = body.get("body_notes", old["body_notes"])
        if not isinstance(state, str) or state not in BODY_STATES:
            raise ValueError("请选择有效的身体状态")
        if not isinstance(notes, str) or len(notes) > 3000:
            raise ValueError("盘前状态备注最多 3000 字")
        values.update(body_state=state, body_notes=notes.strip())
        if "examples" not in body:
            examples = [dict(e, files=[f["name"] for f in e["files"]], images=[]) for e in old["examples"]]
        allowed = {f["name"]: f for e in old["examples"] for f in e["files"]}
        clean = []
        seen = set()
        total = 0
        for e in examples:
            if (
                not isinstance(e, dict)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", str(e.get("id", "")))
                or e["id"] in seen
            ):
                raise ValueError("案例标识不正确")
            seen.add(e["id"])
            if e.get("kind") not in ("entry", "exit"):
                raise ValueError("请选择入场或离场")
            title = e.get("title", "")
            reason = e.get("reason", "")
            if (
                not isinstance(title, str)
                or len(title) > 120
                or not isinstance(reason, str)
                or len(reason) > 4000
            ):
                raise ValueError("案例标题最多 120 字，理由最多 4000 字")
            keep = e.get("files", [])
            uploads = e.get("images", [])
            if not isinstance(keep, list) or not isinstance(uploads, list) or len(keep) + len(uploads) > 4:
                raise ValueError("每个案例最多 4 张图片")
            if any(not isinstance(n, str) or n not in allowed for n in keep):
                raise ValueError("图片不属于这天的记录")
            for image in uploads:
                if not isinstance(image, dict) or not isinstance(image.get("data"), str):
                    raise ValueError("无效图片")
                total += len(image["data"])
            if total > 11200000:
                raise ValueError("本次新增图片总计不超过 8 MB")
            files = [allowed[n] for n in keep] + app.attachments(uploads)
            if not title.strip() and not reason.strip() and not files:
                raise ValueError("请填写案例或上传图片；空案例可先移除")
            clean.append(
                dict(id=e["id"], kind=e["kind"], title=title.strip(), reason=reason.strip(), files=files)
            )
        values["examples"] = clean
        stamp = app.now()
        version = old["version"] + 1
        raw = json.dumps(values, ensure_ascii=False)
        c.execute(
            "INSERT INTO review_calendar VALUES(?,?,?,?) ON CONFLICT(day) DO UPDATE SET body=excluded.body,version=excluded.version,updated=excluded.updated",
            (day, raw, version, stamp),
        )
        c.execute("INSERT INTO review_calendar_versions VALUES(?,?,?,?)", (day, version, raw, stamp))
    return snapshot(day=day)
