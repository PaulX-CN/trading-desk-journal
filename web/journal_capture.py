"""One user-initiated, interactive macOS screenshot; no background capture."""

import base64
import ipaddress
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from PIL import Image

CAPTURE = Path("/usr/sbin/screencapture")
LOCK = threading.Lock()
MAX_BYTES = 8 * 1024 * 1024


def available(handler):
    # LAN visitors must never capture the host computer's screen.
    try:
        local = all(
            ipaddress.ip_address(address).is_loopback
            for address in (handler.client_address[0], handler.server.server_address[0])
        )
    except ValueError:
        local = False
    return local and sys.platform == "darwin" and CAPTURE.is_file()


def capture():
    if not LOCK.acquire(blocking=False):
        raise ValueError("已有截图正在进行，请完成或按 Esc 取消后重试")
    try:
        with tempfile.TemporaryDirectory(prefix="journal-screenshot-") as folder:
            path = Path(folder) / "capture.png"
            try:
                result = subprocess.run(
                    [str(CAPTURE), "-i", "-s", "-x", "-t", "png", str(path)], capture_output=True, timeout=120
                )
            except subprocess.TimeoutExpired:
                raise ValueError("截图已超时，请点击“截图”重试") from None
            if result.returncode or not path.is_file():
                if result.stderr.strip():
                    raise ValueError(
                        "截图未完成。请检查系统设置 → 隐私与安全性 → 屏幕与系统音频录制，允许运行本地 App 的程序后重试；也可使用截图粘贴。"
                    )
                return {"cancelled": True}
            if path.stat().st_size > MAX_BYTES:
                raise ValueError("截图超过 8 MB，请缩小框选区域后重试")
            with Image.open(path) as img:
                if img.format != "PNG":
                    raise ValueError("截图格式不正确，请重试")
                img.verify()
            raw = path.read_bytes()
            return {
                "cancelled": False,
                "data": base64.b64encode(raw).decode(),
                "type": "image/png",
                "size": len(raw),
            }
    finally:
        LOCK.release()
