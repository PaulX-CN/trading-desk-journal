import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import io
from pathlib import Path
import re
import sqlite3

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data/app"


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def db():
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    c = sqlite3.connect(DATA / "journal.sqlite", timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    try:
        with c:
            yield c
    finally:
        c.close()


def valid_id(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{24}", value):
        raise ValueError("无效记录 ID")
    return value


def attachments(items):
    if not isinstance(items, list) or len(items) > 4:
        raise ValueError("每条最多 4 张图片")
    from PIL import Image

    result = []
    total = 0
    for item in items:
        raw = base64.b64decode(item["data"], validate=True)
        total += len(raw)
        if total > 8 * 1024 * 1024:
            raise ValueError("每条图片总计不超过 8 MB")
        with Image.open(io.BytesIO(raw)) as im:
            if im.width * im.height > 40000000:
                raise ValueError("图片尺寸过大")
            kind = im.format
            im.verify()
        ext = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp", "GIF": "gif"}.get(kind)
        if not ext:
            raise ValueError("只支持 PNG、JPEG、WebP、GIF")
        digest = hashlib.sha256(raw).hexdigest()
        name = digest + "." + ext
        path = DATA / "images" / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not path.exists():
            path.write_bytes(raw)
            path.chmod(0o600)
        result.append(
            dict(
                name=name,
                filename="chart-" + digest[:12] + "." + ext,
                size=len(raw),
                type="image/" + ("jpeg" if ext == "jpg" else ext),
            )
        )
    return result
