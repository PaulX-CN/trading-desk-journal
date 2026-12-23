import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import journal_app as app
import journal_coach as coach
import trade_journal as journal
import review_calendar as calendar

RESULT = dict(
    reflection="你在盘前已经写下焦虑，后续几次追单似乎在短暂缓解这种不安。\n\n这值得对照你愿意等待的交易来理解。"
)


class JournalCoachTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (
            patch.object(app, "DATA", Path(self.tmp.name)),
            patch.object(coach.model, "ready", return_value=True),
            patch.object(coach.model, "settings", return_value={"max_input_chars": 60000}),
            patch.object(journal.journal_broker, "records", return_value=[]),
        ):
            p.start()
            self.addCleanup(p.stop)

    def entry(self, ident="a" * 24, **kw):
        return journal.save(
            dict(
                dict(
                    id=ident,
                    day="2026-12-15",
                    version=0,
                    time="10:00",
                    symbol="NQ",
                    grade="A",
                    in_system=True,
                    profitable=True,
                    notes="等待回踩后执行",
                    entry_emotions=["平静"],
                    entry_confidence="有信心",
                    images=[],
                    realized_r=2,
                ),
                **kw,
            )
        )["entry"]

    def test_evidence_excludes_images_coach_and_other_days(self):
        e = self.entry()
        self.entry("b" * 24, day="2026-12-14", notes="昨天的完整流水")
        calendar.save(
            dict(day="2026-12-15", version=0, summary="今天总结", lesson="不追单", body_notes="睡眠不足")
        )
        calendar.save(dict(day="2026-12-14", version=0, summary="", lesson="旧教训"))
        with app.db() as c:
            raw = json.loads(c.execute("SELECT body FROM trade_journal WHERE id=?", (e["id"],)).fetchone()[0])
            raw["images"] = [dict(name="SECRET_IMAGE", caption="支撑回踩", data="SECRET_BYTES")]
            raw["coach"] = "旧教练内容"
            c.execute("UPDATE trade_journal SET body=? WHERE id=?", (json.dumps(raw), e["id"]))
        p = coach.evidence("2026-12-15")
        self.assertEqual(len(p["trades"]), 1)
        self.assertEqual(p["trades"][0]["image_captions"], ["支撑回踩"])
        self.assertEqual(p["daily"]["body_notes"], "睡眠不足")
        self.assertEqual(p["history"]["days"][0]["daily"]["lesson"], "旧教训")
        for value in ("SECRET", "旧教练内容"):
            self.assertNotIn(value, coach.dump(p))
        self.assertIn("昨天的完整流水", coach.dump(p["history"]))

    def test_queue_dedup_completion_stale_and_regenerate(self):
        e = self.entry()
        first = coach.request({"day": e["day"]})
        second = coach.request({"day": e["day"]})
        self.assertEqual(first["job"]["id"], second["job"]["id"])
        with patch.object(coach.model, "call", return_value=RESULT) as call:
            coach.run_pending()
            coach.run_pending()
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.args[0], coach.TASK)
        status = coach.status(e["day"])
        self.assertEqual(status["review"]["result"], RESULT)
        self.assertFalse(status["stale"])
        journal.save(dict(e, notes="更新总结"))
        self.assertTrue(coach.status(e["day"])["stale"])
        again = coach.request({"day": e["day"]})
        self.assertNotEqual(again["job"]["id"], first["job"]["id"])
        self.assertEqual(again["review"]["result"], RESULT)
        with patch.object(coach.model, "call", side_effect=RuntimeError("测试失败")):
            coach.run_pending()
        failed = coach.status(e["day"])
        self.assertEqual(failed["job"]["state"], "error")
        self.assertEqual(failed["review"]["result"], RESULT)
        retry = coach.request({"day": e["day"]})
        self.assertEqual(retry["job"]["state"], "pending")

    def test_empty_invalid_and_unconfigured(self):
        with self.assertRaises(ValueError):
            coach.request({"day": "wrong"})
        with self.assertRaisesRegex(ValueError, "先记录"):
            coach.request({"day": "2026-12-15"})
        self.entry()
        with (
            patch.object(coach.model, "ready", return_value=False),
            self.assertRaisesRegex(ValueError, "尚未连接"),
        ):
            coach.request({"day": "2026-12-15"})

    def test_all_pages_and_compaction_keep_structured_facts(self):
        for i in range(35):
            self.entry(f"{i:024x}", notes="详细笔记" * 1800)
        data = coach.evidence("2026-12-15")
        p = coach.compact(data)
        self.assertEqual(len(p["trades"]), 35)
        self.assertLess(len(coach.dump(p)), 50000)
        self.assertEqual(p["trades"][-1]["realized_r"], 2)
        self.assertTrue(p["trades"][0]["notes"].endswith("…"))

    def test_history_is_bounded_and_never_sees_future_or_deleted(self):
        self.entry()
        self.entry("b" * 24, day="2026-12-16", notes="未来内容")
        old = self.entry("c" * 24, day="2026-12-14", notes="删除内容")
        journal.save(dict(old, action="delete"))
        for i in range(40):
            self.entry(f"{100 + i:024x}", day="2026-12-13", notes="长篇反思" * 1800)
        history = coach.evidence("2026-12-15")["history"]
        raw = coach.dump(history)
        self.assertLessEqual(len(raw), 12100)
        self.assertGreater(history["omitted_trades"], 0)
        self.assertNotIn("未来内容", raw)
        self.assertNotIn("删除内容", raw)
        self.assertEqual(history["total_trades"], 40)

    def test_interrupted_job_requires_explicit_retry(self):
        self.entry()
        job = coach.request({"day": "2026-12-15"})["job"]
        with app.db() as c:
            c.execute("UPDATE journal_coach_jobs SET state='running' WHERE id=?", (job["id"],))
        with patch.object(coach.model, "call") as call:
            coach.run_pending()
            call.assert_not_called()
        self.assertEqual(coach.status("2026-12-15")["job"]["state"], "error")


if __name__ == "__main__":
    unittest.main()
