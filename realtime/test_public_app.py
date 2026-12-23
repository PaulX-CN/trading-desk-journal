"""Exercise the distributable app with no credentials or existing journal."""

import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from test_review import data

ROOT = Path(__file__).resolve().parents[1]


class PublicAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        for folder in ("web", "realtime", "imports"):
            shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__"))
        for module in ("journal_app.py", "trade_groups.py"):
            shutil.copy(ROOT / module, root)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        env = dict(
            os.environ,
            JOURNAL_PORT=str(cls.port),
            ENABLE_TRADING="0",
            AUTO_OCO_CONFIRMED="0",
            JOURNAL_COACH_KEY="",
            PYTHONPATH="",
        )
        proc = subprocess.Popen(
            [sys.executable, "web/server.py"], cwd=root, env=env, stdout=subprocess.DEVNULL
        )
        cls.addClassCleanup(proc.wait, timeout=5)
        cls.addClassCleanup(proc.terminate)
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError("Test server failed to start")
            try:
                page = cls.get("/review-calendar").decode()
                cls.token = re.search('name="coach-token" content="([^"]+)"', page)[1]
                break
            except ConnectionRefusedError:
                time.sleep(0.05)
        else:
            raise RuntimeError("Server startup timeout")

    @classmethod
    def get(cls, path, body=None, status=200):
        connection = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=8)
        try:
            if body is None:
                connection.request("GET", path)
            else:
                connection.request(
                    "POST",
                    path,
                    json.dumps(body),
                    {"Content-Type": "application/json", "X-Coach-Token": cls.token},
                )
            response = connection.getresponse()
            value = response.read()
            if response.status != status:
                raise AssertionError((path, response.status, value[:120]))
            return value
        finally:
            connection.close()

    def test_pages_assets_and_offline_defaults(self):
        for url in ("/trading-desk", "/review-calendar", "/review-calendar/trades", "/review-calendar/stats"):
            page = self.get(url).decode()
            self.assertNotIn("回放练习", page)
            self.assertNotIn("__TOKEN__", page)
            for link in re.findall(r'(?:src|href)="(/[^"]+\.(?:css|js))"', page):
                self.assertTrue(self.get(link))
        for path in [
            "/review-calendar/practice",
            "/api/training",
            "/.secrets/topstepx.json",
            "/data/app/journal.sqlite",
            "/live",
            "/live-data",
        ]:
            self.get(path, status=404)
        self.assertTrue(json.loads(self.get("/api/desk/state"))["offline"])
        self.get("/api/desk/action", dict(action="open"), 403)
        self.assertFalse(json.loads(self.get("/api/journal-coach?day=2026-09-11"))["available"])

    def test_import_duplicate_and_link(self):
        body = {"files": [{"name": "sample.csv", "content": data().decode()}]}
        self.assertEqual(json.loads(self.get("/api/preview", body))["rows"], 1)
        for field in ("imported", "duplicate"):
            self.assertEqual(json.loads(self.get("/api/import", body))["result"][field], 1)
        day = "2026-09-11"
        record = json.loads(self.get("/api/journal-broker?day=" + day))["trades"][0]
        entry = dict(
            id="f" * 24,
            day=day,
            time="09:30",
            version=0,
            grade="A",
            notes="Test",
            images=[],
            symbol="MNQ",
            broker_links=[dict(id=record["id"])],
        )
        saved = json.loads(self.get("/api/trade-journal", entry))["entry"]
        self.assertEqual(saved["version"], 1)
        self.assertEqual(json.loads(self.get("/api/review-dashboard?month=2026-09"))["summary"]["count"], 1)
        self.get("/api/review-calendar", dict(day=day, version=0, summary="Daily summary", lesson="Private"))
        self.assertEqual(
            json.loads(self.get("/api/review-calendar?day=" + day))["entry"]["summary"], "Daily summary"
        )
        if os.getenv("JOURNAL_FONT") or Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf").exists():
            for url in ("/api/trade-journal/" + entry["id"] + "/pdf", "/api/review-calendar/" + day + "/pdf"):
                self.assertTrue(self.get(url).startswith(b"%PDF-"))
