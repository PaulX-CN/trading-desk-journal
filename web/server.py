#!/usr/bin/env python3
"""Private loopback dashboard. No external assets or model calls for rendering."""

import json
from functools import lru_cache
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import threading
import socketserver
from urllib.parse import urlsplit, parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "realtime"), str(ROOT)]
from imports import review
import journal_app
import review_calendar
import trade_journal
import trade_mfe
import journal_coach
import journal_broker
from web import live_analytics, review_dashboard

TOKEN = secrets.token_urlsafe(32)
PORT = int(os.getenv("JOURNAL_PORT", "8766"))
TRADING = os.getenv("ENABLE_TRADING") == "1" and os.getenv("AUTO_OCO_CONFIRMED") == "1"

LOCK = threading.Lock()
MAX_UPLOAD = 10 * 1024 * 1024


def desk():
    import trading_desk

    if TRADING:
        return trading_desk.service()
    return offline_desk()


@lru_cache(maxsize=1)
def offline_desk():
    import trading_desk

    service = trading_desk.Service(start=False)
    service.error = "离线模式 · 未启用交易"
    return service


class LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name = "localhost"
        self.server_port = self.server_address[1]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, body, kind="application/json; charset=utf-8", disposition=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def trusted(self):
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def do_GET(self):
        if not self.trusted():
            return self.send(403, {"error": "Invalid host"})
        if urlsplit(self.path).path == "/api/desk/measure":
            params = parse_qs(urlsplit(self.path).query)
            try:
                trades = live_analytics.chart_trades_for_measurement(
                    params["contract"][0], int(params["start"][0]), int(params["end"][0])
                )
                return self.send(200, dict(trades=trades))
            except (KeyError, ValueError, TypeError):
                return self.send(400, dict(error="无法读取对应合约的成交"))
        if urlsplit(self.path).path == "/api/desk/state":
            try:
                result = desk().state()
                result["offline"] = not TRADING
                if parse_qs(urlsplit(self.path).query).get("barsStamp", [""])[0] == str(result["barsStamp"]):
                    result.pop("bars", None)
                return self.send(200, result)
            except Exception:
                return self.send(503, {"error": "交易台同步失败，请稍后重试"})
        if urlsplit(self.path).path == "/trading-desk":
            return self.send(
                200,
                (ROOT / "web/trading-desk.html")
                .read_text()
                .replace("__TOKEN__", TOKEN)
                .replace("__WORKSPACE_NAV__", (ROOT / "web/workspace-nav.html").read_text())
                .replace("__JOURNAL_MINDSET__", (ROOT / "web/journal-mindset.html").read_text())
                .encode(),
                "text/html; charset=utf-8",
            )
        if self.path == "/workspace-nav.css":
            return self.send(200, (ROOT / "web/workspace-nav.css").read_bytes(), "text/css; charset=utf-8")
        if self.path in (
            "/trading-desk.css",
            "/trading-desk.js",
            "/trading-desk-model.js",
            "/trading-desk-sounds.js",
            "/trading-desk-measure.js",
        ):
            return self.send(
                200,
                (ROOT / "web" / self.path.lstrip("/")).read_bytes(),
                "text/css; charset=utf-8" if self.path.endswith(".css") else "text/javascript; charset=utf-8",
            )
        if self.path == "/api/journal/screenshot":
            from web import journal_capture

            return self.send(200, {"available": journal_capture.available(self)})
        if urlsplit(self.path).path in (
            "/review-calendar",
            "/review-calendar/stats",
            "/review-calendar/trades",
        ):
            return self.send(
                200,
                (ROOT / "web/trade-journal.html")
                .read_text()
                .replace("__TOKEN__", TOKEN)
                .replace("__WORKSPACE_NAV__", (ROOT / "web/workspace-nav.html").read_text())
                .replace("__JOURNAL_MINDSET__", (ROOT / "web/journal-mindset.html").read_text())
                .encode(),
                "text/html; charset=utf-8",
            )
        if self.path in (
            "/trade-journal.js",
            "/trade-journal.css",
            "/theme.css",
            "/csv-upload.js",
            "/review-dashboard.js",
            "/review-dashboard.css",
            "/journal-broker.js",
            "/journal-coach.js",
            "/journal-import.js",
            "/broker-removals.js",
        ):
            return self.send(
                200,
                (ROOT / "web" / self.path.lstrip("/")).read_bytes(),
                "text/css; charset=utf-8" if self.path.endswith(".css") else "text/javascript; charset=utf-8",
            )
        pdf_match = re.fullmatch(r"/api/trade-journal/([a-f0-9]{24})/pdf", urlsplit(self.path).path)
        day_pdf_match = re.fullmatch(
            r"/api/review-calendar/(\d{4}-\d{2}-\d{2})/pdf", urlsplit(self.path).path
        )
        if pdf_match or day_pdf_match:
            try:
                import journal_pdf

                data, filename = (
                    journal_pdf.export(pdf_match[1])
                    if pdf_match
                    else journal_pdf.export_day(
                        day_pdf_match[1], parse_qs(urlsplit(self.path).query).get("sort", ["time"])[0]
                    )
                )
                return self.send(200, data, "application/pdf", f'attachment; filename="{filename}"')
            except LookupError as e:
                return self.send(404, {"error": str(e)})
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            except Exception:
                return self.send(500, {"error": "PDF 导出失败，请稍后重试"})
        if urlsplit(self.path).path == "/api/journal-coach":
            try:
                return self.send(
                    200, journal_coach.status(parse_qs(urlsplit(self.path).query).get("day", [""])[0])
                )
            except (ValueError, TypeError) as e:
                return self.send(400, {"error": str(e)})
        if urlsplit(self.path).path == "/api/journal-broker":
            try:
                return self.send(
                    200, journal_broker.snapshot(parse_qs(urlsplit(self.path).query).get("day", [""])[0])
                )
            except (ValueError, TypeError) as e:
                return self.send(400, {"error": str(e)})
        if urlsplit(self.path).path == "/api/trade-journal":
            try:
                return self.send(
                    200,
                    trade_journal.snapshot({k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}),
                )
            except (ValueError, TypeError):
                return self.send(400, {"error": "筛选条件不正确"})
        if self.path == "/review-calendar.css":
            return self.send(
                200,
                (ROOT / "web" / self.path.lstrip("/")).read_bytes(),
                "text/css; charset=utf-8" if self.path.endswith(".css") else "text/javascript; charset=utf-8",
            )
        if urlsplit(self.path).path == "/api/review-dashboard":
            try:
                args = parse_qs(urlsplit(self.path).query)
                return self.send(
                    200,
                    review_dashboard.snapshot(
                        args.get("month", [""])[0],
                        args.get("unit", ["usd"])[0],
                        args.get("basis", ["gross"])[0],
                    ),
                )
            except (ValueError, TypeError) as e:
                return self.send(400, {"error": str(e)})
        if urlsplit(self.path).path == "/api/review-calendar":
            try:
                args = parse_qs(urlsplit(self.path).query)
                return self.send(
                    200, review_calendar.snapshot(args.get("month", [None])[0], args.get("day", [None])[0])
                )
            except (ValueError, TypeError) as e:
                return self.send(400, {"error": str(e)})
        if self.path == "/":
            self.send_response(302)
            self.send_header("Location", "/review-calendar")
            self.end_headers()
            return
        if self.path in (
            "/vendor/lightweight-charts/lightweight-charts.standalone.production.js",
            "/vendor/lightweight-charts/LICENSE",
            "/vendor/lightweight-charts/NOTICE",
        ):
            path = ROOT / "web" / self.path.lstrip("/")
            return self.send(
                200,
                path.read_bytes(),
                "text/javascript; charset=utf-8" if path.suffix == ".js" else "text/plain; charset=utf-8",
            )
        if re.fullmatch(r"/images/[a-f0-9]{64}\.(png|jpg|webp|gif)", self.path):
            path = journal_app.DATA / self.path.lstrip("/")
            if not path.exists():
                return self.send(404, {"error": "图片不存在"})
            return self.send(
                200, path.read_bytes(), "image/" + ("jpeg" if path.suffix == ".jpg" else path.suffix[1:])
            )
        return self.send(404, {"error": "Not found"})

    def do_POST(self):
        if (
            not self.trusted()
            or self.headers.get("X-Coach-Token") != TOKEN
            or self.headers.get("Origin")
            not in (
                None,
                *getattr(
                    self.server, "allowed_origins", (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")
                ),
            )
        ):
            return self.send(403, {"error": "请从本地应用页面操作"})
        if self.path == "/api/broker-review":
            from web import broker_removals

            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 2048:
                    raise ValueError("请求大小无效")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("请求无效")
                with LOCK:
                    result = broker_removals.change(body)
                return self.send(200, result)
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            except Exception:
                return self.send(500, {"error": "未能更新记录，请刷新后核对"})
        if self.path in ("/api/desk/plan", "/api/desk/action"):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size < 12 * 1024 * 1024:
                    raise ValueError("请求过大")
                self.connection.settimeout(90)
                body = json.loads(self.rfile.read(size))
                if not TRADING:
                    return self.send(403, {"error": "未启用 TopstepX 交易，请检查启动配置"})
                service = desk()
                result = service.save_plan(body) if self.path.endswith("/plan") else service.execute(body)
                return self.send(200, result)
            except (ValueError, TypeError, KeyError) as e:
                return self.send(400, {"error": str(e)})
            except Exception:
                return self.send(500, {"error": "操作结果待核对，请检查账户状态，勿重复下单"})
        if self.path == "/api/journal/screenshot":
            from web import journal_capture

            if not journal_capture.available(self):
                return self.send(
                    403, {"error": "截图仅支持在这台 Mac 上通过 localhost 或 127.0.0.1 打开 App 使用"}
                )
            try:
                return self.send(200, journal_capture.capture())
            except (ValueError, OSError) as e:
                return self.send(400, {"error": str(e)})
        if self.path == "/api/trade-journal":
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size < 12 * 1024 * 1024:
                    raise ValueError("新增图片总计不超过 8 MB")
                self.connection.settimeout(30)
                return self.send(200, trade_journal.save(json.loads(self.rfile.read(size)), single_link=True))
            except (ValueError, TypeError, KeyError, OSError) as e:
                return self.send(400, {"error": str(e)})
        if self.path == "/api/review-calendar":
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size < 12 * 1024 * 1024:
                    raise ValueError("请求过大，新增图片总计不超过 8 MB")
                self.connection.settimeout(30)
                return self.send(200, review_calendar.save(json.loads(self.rfile.read(size))))
            except Exception as e:
                return self.send(400, {"error": str(e)})
        if self.path == "/api/journal-link":
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size < 10000:
                    raise ValueError("请求大小不正确")
                self.connection.settimeout(30)
                body = json.loads(self.rfile.read(size))
                ident = journal_app.valid_id(body.get("id"))
                with journal_app.db() as c:
                    trade_journal.setup(c)
                    row = c.execute(
                        "SELECT * FROM trade_journal WHERE id=? AND deleted_at IS NULL", (ident,)
                    ).fetchone()
                if not row:
                    raise ValueError("日记已删除或不存在")
                entry = trade_journal.unpack(row)
                if entry["version"] != body.get("version"):
                    raise ValueError("日记已更新，请刷新后重新关联")
                if entry.get("broker_links"):
                    raise ValueError("日记已有成交关联，请在编辑中修改")
                return self.send(
                    200, trade_journal.save(dict(entry, broker_links=[dict(id=body.get("broker_id"))]))
                )
            except Exception as e:
                return self.send(400, {"error": str(e)})
        if self.path == "/api/journal-coach":
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size < 10000:
                    raise ValueError("请求大小不正确")
                self.connection.settimeout(30)
                return self.send(200, journal_coach.request(json.loads(self.rfile.read(size))))
            except Exception as e:
                return self.send(400, {"error": str(e)})
        if self.path not in ("/api/preview", "/api/import"):
            return self.send(404, {"error": "Not found"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 25 * 1024 * 1024:
                return self.send(413, {"error": "本次上传总计不能超过 25 MB"})
            self.connection.settimeout(30)
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("文件传输未完成")
            account = None  # Resolve account-less Topstep exports from existing trade IDs.
            if self.headers.get("Content-Type", "").startswith("application/json"):
                payload = json.loads(raw)
                uploads = payload.get("files") if isinstance(payload, dict) else None
                if not isinstance(uploads, list) or not 1 <= len(uploads) <= 10:
                    raise ValueError("每次请选择 1–10 个文件")
                uploads = [
                    (str(f.get("name", "trades.csv")), f.get("content"))
                    for f in uploads
                    if isinstance(f, dict)
                ]
                if len(uploads) != len(payload["files"]) or any(
                    not isinstance(content, str) for _, content in uploads
                ):
                    raise ValueError("无效文件内容")
                uploads = [(name, content.encode("utf-8")) for name, content in uploads]
            else:
                uploads = [("trades_export.csv", raw)]
            if any(not content or len(content) > MAX_UPLOAD for _, content in uploads):
                raise ValueError("每个文件需为 10 MB 以内的非空 CSV")
            parsed = [(name, content, review.parse_csv(content, account)) for name, content in uploads]
            rows = [r for _, _, records in parsed for r in records]
            if not rows:
                raise ValueError("CSV 没有成交记录")
            if self.path == "/api/preview":
                return self.send(
                    200,
                    dict(
                        rows=len(rows),
                        days=sorted({r["day"] for r in rows}),
                        summary=review.day_summary(rows),
                        accounts=sorted({r.get("account", account) for r in rows}),
                        files=[
                            dict(
                                name=name,
                                rows=len(records),
                                accounts=sorted({r.get("account", account) for r in records}),
                                days=sorted({r["day"] for r in records}),
                            )
                            for name, _, records in parsed
                        ],
                    ),
                )
            if not LOCK.acquire(blocking=False):
                return self.send(409, {"error": "正在导入，请稍候再试"})
            result = None
            try:
                with tempfile.TemporaryDirectory(prefix="coach-upload-") as folder:
                    paths = []
                    for index, (name, content, _) in enumerate(parsed):
                        path = Path(folder) / (str(index) + "-" + Path(name).name)
                        path.write_bytes(content)
                        paths.append(path)
                    result = (
                        review.import_file(paths[0], account)
                        if len(paths) == 1
                        else review.import_files(paths, account)
                    )
                trade_mfe.wake.set()
                import journal_matching

                result["journal_matching"] = journal_matching.auto_link(result.get("days", []))
                return self.send(200, dict(result=result))
            except Exception as e:
                if result is not None:
                    return self.send(
                        500,
                        dict(
                            error="成交已入库，但后续报告处理失败；可安全重导以重试。" + str(e), result=result
                        ),
                    )
                raise
            finally:
                LOCK.release()
        except (ValueError, KeyError, UnicodeError) as e:
            self.send(400, {"error": str(e)})
        except Exception as e:
            self.send(500, {"error": "处理失败：" + str(e)})


def main():
    os.umask(0o077)
    if not 1 <= PORT <= 65535:
        raise SystemExit("JOURNAL_PORT must be in 1..65535")
    if os.getenv("ENABLE_TRADING") == "1" and not TRADING:
        raise SystemExit("Configure Auto OCO brackets before enabling trading.")
    if TRADING and not (ROOT / ".secrets/topstepx.json").is_file():
        raise SystemExit("Missing .secrets/topstepx.json")
    with LocalServer(("127.0.0.1", PORT), Handler) as server:
        if TRADING:
            trade_mfe.start(desk())
        journal_coach.start_worker()
        mode = "TopstepX 下单已启用" if TRADING else "离线模式"
        print(f"http://127.0.0.1:{PORT}  {mode}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
