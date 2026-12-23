"""Local, deterministic PDF export of a saved journal trade."""

from io import BytesIO
from pathlib import Path
import threading
import os
from xml.sax.saxutils import escape

from PIL import Image as PILImage, ImageOps
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image, HRFlowable

import journal_app as app
import trade_journal
import review_calendar

_FONT_LOCK = threading.Lock()


def font_name():
    with _FONT_LOCK:
        if "JournalCJK" not in pdfmetrics.getRegisteredFontNames():
            paths = (
                os.getenv("JOURNAL_FONT", ""),
                "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
                "/Library/Fonts/Arial Unicode.ttf",
            )
            path = next((p for p in paths if Path(p).is_file()), None)
            if not path:
                raise ValueError("缺少中文 PDF 字体，暂时无法导出")
            pdfmetrics.registerFont(TTFont("JournalCJK", path))
    return "JournalCJK"


def export(ident):
    ident = app.valid_id(ident)
    with app.db() as c:
        trade_journal.setup(c)
        row = c.execute("SELECT * FROM trade_journal WHERE id=? AND deleted_at IS NULL", (ident,)).fetchone()
        if not row:
            raise LookupError("交易记录不存在或已删除")
        entry = trade_journal.unpack(row)
    entry = trade_journal.journal_broker.enrich([entry])[0]
    return render(entry), f"trade-{entry['day']}-{entry['time'].replace(':', '') or ident[:6]}.pdf"


def export_day(day, sort="time"):
    day = review_calendar.valid_day(day)
    if sort not in ("time", "grade"):
        raise ValueError("无效排序方式")
    with app.db() as c:
        trade_journal.setup(c)
        review_calendar.setup(c)
        entries = [
            trade_journal.unpack(r)
            for r in c.execute("SELECT * FROM trade_journal WHERE day=? AND deleted_at IS NULL", (day,))
        ]
        notes = review_calendar.unpack(
            c.execute("SELECT * FROM review_calendar WHERE day=?", (day,)).fetchone(), day
        )
    entries = trade_journal.review_entries(trade_journal.journal_broker.enrich(entries))
    entries.sort(
        key=lambda r: (
            ((trade_journal.grade_rank(r["grade"]),) if sort == "grade" else ())
            + (not bool(r["time"]), r["time"], r["created"], r["id"])
        )
    )
    if not entries and not notes.get("summary"):
        raise LookupError("当天还没有可导出的交易或总结")
    return render_document(entries, day, notes), f"journal-{day}.pdf"


def render(entry):
    return render_document([entry], entry["day"])


def render_document(entries, day, notes=None):
    font = font_name()
    output = BytesIO()
    width, height = A4
    doc = SimpleDocTemplate(
        output,
        pagesize=A4,
        rightMargin=30,
        leftMargin=30,
        topMargin=36,
        bottomMargin=32,
        title=f"{day} 交易 Journal",
        author="交易日志",
    )
    body = ParagraphStyle(
        "body",
        fontName=font,
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#263449"),
        wordWrap="CJK",
        alignment=TA_LEFT,
        spaceAfter=6,
    )
    title = ParagraphStyle("title", parent=body, fontSize=17, leading=23, spaceAfter=8, keepWithNext=True)
    section = ParagraphStyle(
        "section", parent=body, fontSize=12, leading=17, spaceBefore=6, spaceAfter=5, keepWithNext=True
    )
    caption = ParagraphStyle("caption", parent=body, fontSize=9, leading=13, spaceAfter=8)
    caption_heading = ParagraphStyle("image-heading", parent=caption, spaceAfter=3, keepWithNext=True)

    def para(text, style=body):
        return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)

    journal_title = "交易 Journal"
    story = [para(f"{day} · {journal_title}", title)]
    if notes is not None:
        story.append(para(f"{len(entries)} 笔记录 · 纽约时间"))
        if entries:
            story.append(para("每笔交易", section))
    for number, entry in enumerate(entries, 1):
        if number > 1 or notes is not None:
            story.extend(
                [
                    Spacer(1, 6),
                    HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#cbd5e1")),
                    Spacer(1, 6),
                ]
            )
        result = {None: "待补成交", "not_taken": "没做", "breakeven": "保本损"}.get(
            entry["profitable"], "盈利" if entry["profitable"] is True else "未盈利"
        )
        heading = " · ".join(
            x for x in [f"第 {number} 笔" if notes is not None else "", entry["time"], entry["symbol"]] if x
        )
        result_suffix = "　 |　 " + result
        story.extend(
            [
                para(heading or "交易记录", section),
                para(
                    f"评级 {entry['grade'] or '待评级'}　 |　 {'未评估' if entry['in_system'] is None else '符合系统' if entry['in_system'] else '不符合系统'}{result_suffix}"
                ),
            ]
        )
        profit = trade_journal.profit_labels(entry)
        if profit:
            story.append(para("　 |　 ".join(profit)))
        # Sharing exports deliberately exclude private physical and emotional state.
        if entry["notes"]:
            story.append(para(entry["notes"]))
        images_root = (app.DATA / "images").resolve()
        for i, item in enumerate(entry["images"], 1):
            path = (images_root / item["name"]).resolve()
            if path.parent != images_root or not path.is_file():
                raise ValueError(f"图片 {i} 不存在，无法完整导出")
            try:
                with PILImage.open(path) as original:
                    img = ImageOps.exif_transpose(original).convert("RGBA")
                    background = PILImage.new("RGB", img.size, "white")
                    background.paste(img, mask=img.getchannel("A"))
                    data = BytesIO()
                    background.save(data, format="PNG")
                    iw, ih = img.size
            except (OSError, ValueError) as exc:
                raise ValueError(f"图片 {i} 读取失败，无法完整导出") from exc
            data.seek(0)
            scale = min((doc.width - 12) / iw, 300 / ih, 1)
            picture = Image(data, width=iw * scale, height=ih * scale)
            picture.hAlign = "LEFT"
            story.extend([para(f"图片 {i} / {len(entry['images'])}", caption_heading), picture, Spacer(1, 4)])
            if item["caption"]:
                story.append(para(item["caption"], caption))
    # Personal lessons remain in the app and never enter sharing exports.
    if notes is not None and notes.get("summary"):
        story.extend(
            [
                Spacer(1, 8),
                para("盘后 · 回顾与收获", section),
                para("当日行情总结", section),
                para(notes["summary"]),
            ]
        )

    def page(canvas, document):
        canvas.saveState()
        canvas.setFont(font, 8)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(30, height - 20, f"{day} · 复盘日志 · 纽约时间")
        canvas.drawRightString(width - 30, 17, f"第 {document.page} 页")
        canvas.restoreState()

    doc.build(story, onFirstPage=page, onLaterPages=page)
    return output.getvalue()
