import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
import journal_app as app
import trade_journal as journal


class TradeJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patch = patch.object(app, "DATA", Path(self.temp.name))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def body(self, ident="a" * 24, **kwargs):
        return dict(
            dict(
                id=ident,
                version=0,
                day="2026-11-17",
                time="09:40",
                symbol="MNQ",
                title="CISD 入场",
                notes="等待支撑",
                in_system=True,
                profitable=True,
                grade="A+",
                images=[],
            ),
            **kwargs,
        )

    def image(self, color="red", caption="入场理由"):
        out = io.BytesIO()
        Image.new("RGB", (8, 8), color).save(out, format="PNG")
        return dict(data=base64.b64encode(out.getvalue()).decode(), caption=caption)

    def test_images_captions_order_and_version_protection(self):
        first = journal.save(self.body(images=[self.image(), self.image("blue", "离场理由")]))["entry"]
        self.assertEqual(first["version"], 1)
        for f in first["images"]:
            self.assertTrue((app.DATA / "images" / f["name"]).exists())
        second = journal.save(
            dict(
                first,
                images=[
                    dict(name=first["images"][1]["name"], caption="修改后的离场理由"),
                    dict(name=first["images"][0]["name"], caption="入场"),
                ],
            )
        )["entry"]
        self.assertEqual(second["images"][0]["caption"], "修改后的离场理由")
        with self.assertRaisesRegex(ValueError, "其他页面"):
            journal.save(first)
        self.assertEqual(journal.snapshot()["entries"][0]["version"], 2)
        with app.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM trade_journal_versions").fetchone()[0], 2)
            self.assertIsNone(c.execute("SELECT name FROM sqlite_master WHERE name='entries'").fetchone())

    def test_four_quadrants_ratings_and_filters(self):
        for i, (s, p, g) in enumerate(
            [(True, True, "A+"), (True, False, "A"), (False, True, "B"), (False, False, "C")]
        ):
            journal.save(
                self.body(
                    str(i) * 24,
                    in_system=s,
                    profitable=p,
                    grade=g,
                    day="2026-11-16" if i == 3 else "2026-11-17",
                )
            )
        snap = journal.snapshot()
        self.assertEqual(snap["total"], 4)
        self.assertEqual(snap["stats"]["wins"], 2)
        self.assertEqual(snap["stats"]["in_system"], 2)
        self.assertEqual([x["count"] for x in snap["stats"]["quadrants"]], [1, 1, 1, 1, 0, 0, 0, 0])
        self.assertEqual([x["count"] for x in snap["stats"]["grades"]], [1, 1, 1, 1])
        self.assertEqual(
            journal.snapshot({"in_system": "no", "profitable": "yes"})["entries"][0]["grade"], "B"
        )
        self.assertEqual(journal.snapshot({"start": "2026-11-17"})["total"], 3)
        self.assertEqual(journal.snapshot({"q": "不存在"})["total"], 0)
        self.assertEqual(journal.snapshot({"grade": "A+"})["stats"]["wins"], 1)

    def test_not_taken_is_separate_from_actual_results(self):
        journal.save(self.body("a" * 24, profitable=True))
        journal.save(self.body("b" * 24, profitable=False, in_system=False))
        r = journal.save(self.body("c" * 24, profitable="not_taken", images=[self.image()]))["entry"]
        self.assertEqual(journal.save(r)["entry"]["profitable"], "not_taken")
        stats = journal.snapshot()["stats"]
        self.assertEqual(
            (stats["count"], stats["executed"], stats["not_taken"], stats["wins"], stats["in_system"]),
            (2, 2, 0, 1, 1),
        )
        for group in (stats["grades"][0], stats["daily"][0]):
            self.assertEqual((group["executed"], group["wins"], group["in_system"]), (2, 1, 1))
        self.assertEqual(journal.snapshot({"profitable": "no"})["total"], 1)
        observation = journal.snapshot({"profitable": "not_taken"})
        self.assertEqual(observation["total"], 0)
        self.assertEqual(observation["stats"]["executed"], 0)
        self.assertEqual(observation["stats"]["quadrants"][4]["count"], 0)
        r = journal.save(dict(r, version=2, profitable=False))["entry"]
        self.assertEqual(journal.snapshot()["stats"]["executed"], 3)

    def test_breakeven_roundtrip_filters_and_statistics(self):
        for i, result in enumerate([True, False, "not_taken", "breakeven"]):
            entry = journal.save(self.body(str(i) * 24, profitable=result))["entry"]
        self.assertEqual(journal.save(entry)["entry"]["profitable"], "breakeven")
        stats = journal.snapshot()["stats"]
        self.assertEqual(
            (
                stats["count"],
                stats["executed"],
                stats["wins"],
                stats["breakeven"],
                stats["not_taken"],
                stats["in_system"],
            ),
            (3, 3, 1, 1, 0, 3),
        )
        for group in (stats["grades"][0], stats["daily"][0]):
            self.assertEqual((group["executed"], group["wins"], group["breakeven"]), (3, 1, 1))
        self.assertEqual(stats["quadrants"][6]["count"], 1)
        for result in ["yes", "no", "not_taken", "breakeven"]:
            self.assertEqual(
                journal.snapshot({"profitable": result})["total"], 0 if result == "not_taken" else 1
            )
        journal.save(dict(entry, version=2, profitable=False))
        self.assertEqual(journal.snapshot()["stats"]["breakeven"], 0)
        self.assertEqual(journal.snapshot({"profitable": "no"})["total"], 2)

    def test_sorting_happens_before_pagination_and_keeps_days_grouped(self):
        for i in range(32):
            journal.save(self.body(f"{i:024x}", time=f"10:{31 - i:02d}", grade="A+" if i == 0 else "B"))
        journal.save(self.body("f" * 24, day="2026-11-18", time="12:00", grade="C"))
        journal.save(self.body("e" * 24, time="", grade="C"))
        by_grade = journal.snapshot({"sort": "grade"})
        by_time = journal.snapshot({"sort": "time"})
        self.assertEqual(by_grade["entries"][0]["day"], "2026-11-18")
        self.assertEqual(by_grade["entries"][1]["grade"], "A+")
        self.assertEqual(by_time["entries"][1]["time"], "10:00")
        tail = journal.snapshot({"sort": "time", "page": 2})["entries"]
        self.assertEqual([r["time"] for r in tail], ["10:29", "10:30", "10:31", ""])
        self.assertEqual(by_time["stats"], by_grade["stats"])
        with self.assertRaises(ValueError):
            journal.snapshot({"sort": "invalid"})

    def test_delete_restore_and_stale_save(self):
        entry = journal.save(self.body())["entry"]
        removed = journal.save(dict(action="delete", id=entry["id"], version=entry["version"]))
        self.assertEqual(journal.snapshot()["total"], 0)
        with self.assertRaises(ValueError):
            journal.save(entry)
        journal.save(dict(action="restore", id=entry["id"], version=removed["entry"]["version"]))
        self.assertEqual(journal.snapshot()["total"], 1)

    def test_entry_without_result_or_rating_is_saved_and_excluded_from_performance(self):
        first = journal.save(self.body(in_system=None, profitable=None, grade=None, images=[self.image()]))[
            "entry"
        ]
        self.assertIsNone(first["profitable"])
        self.assertIsNone(first["grade"])
        stats = journal.snapshot()["stats"]
        self.assertEqual(
            (stats["pending"], stats["executed"], stats["not_taken"], stats["assessed"]), (0, 0, 0, 0)
        )
        self.assertEqual(stats["profit"]["recorded"], 0)
        updated = journal.save(dict(first, realized_r=1.2))["entry"]
        self.assertTrue(updated["profitable"])
        self.assertEqual(len(updated["images"]), 1)
        self.assertEqual(journal.snapshot()["stats"]["executed"], 1)

    def test_reject_invalid_entries_and_foreign_images(self):
        for changed in [
            dict(in_system="yes"),
            dict(profitable="unknown"),
            dict(grade="F"),
            dict(day="2026-02-30"),
            dict(time="25:30"),
            dict(title="x" * 121),
            dict(images=[{"name": "../secret", "caption": ""}]),
            dict(images=[self.image()] * 13),
            dict(images=[dict(data="invalid", caption="")]),
        ]:
            with self.subTest(changed=changed):
                with self.assertRaises((ValueError, KeyError)):
                    journal.save(self.body(**changed))
        first = journal.save(self.body(images=[self.image()]))["entry"]
        with self.assertRaisesRegex(ValueError, "不属于"):
            journal.save(self.body("b" * 24, images=[dict(name=first["images"][0]["name"], caption="")]))
        self.assertEqual(journal.snapshot()["total"], 1)

    def test_pagination_statistics_cover_all_filtered_rows(self):
        for i in range(31):
            journal.save(self.body(f"{i:024x}"))
        first = journal.snapshot()
        second = journal.snapshot({"page": 2})
        self.assertEqual(len(first["entries"]), 30)
        self.assertEqual(len(second["entries"]), 1)
        self.assertEqual(second["stats"]["count"], 31)
        self.assertFalse({r["id"] for r in first["entries"]} & {r["id"] for r in second["entries"]})

    def test_entry_mindset_roundtrip_and_legacy_update(self):
        record = journal.save(
            self.body(
                entry_emotions=["FOMO", "犹豫"],
                entry_confidence="没信心",
                emotion_notes="怕错过行情",
                custom_emotion="  不甘心又期待  ",
            )
        )["entry"]
        self.assertEqual(journal.snapshot({"q": "怕错过"})["total"], 1)
        legacy = self.body(version=1, notes="补充复盘")
        record = journal.save(legacy)["entry"]
        self.assertEqual(record["entry_emotions"], ["FOMO", "犹豫"])
        self.assertEqual(record["entry_confidence"], "没信心")
        self.assertEqual(record["custom_emotion"], "不甘心又期待")
        self.assertEqual(journal.snapshot({"q": "不甘心又期待"})["total"], 1)
        for change in [
            dict(entry_emotions="FOMO"),
            dict(entry_emotions=[{}]),
            dict(entry_confidence=True),
            dict(emotion_notes="x" * 3001),
            dict(custom_emotion="x" * 201),
            dict(custom_emotion=[]),
        ]:
            with self.assertRaises(ValueError):
                journal.save(dict(record, **change))
        record = journal.save(
            dict(record, entry_emotions=[], entry_confidence="", emotion_notes="", custom_emotion="")
        )["entry"]
        self.assertEqual(record["entry_emotions"], [])
        self.assertEqual(record["custom_emotion"], "")

    def test_profit_r_roundtrip_validation_and_legacy_preservation(self):
        record = journal.save(
            self.body(
                max_profit_r="3.5",
                realized_r="0",
                be_return="whole",
                be_target_hit=True,
                profitable="breakeven",
            )
        )["entry"]
        self.assertEqual(record["max_profit_r"], 3.5)
        self.assertEqual(record["realized_r"], 0)
        record = journal.save(self.body(version=1, profitable="breakeven"))["entry"]
        self.assertEqual(
            (record["max_profit_r"], record["realized_r"], record["be_return"]), (3.5, 0, "whole")
        )
        self.assertTrue(record["be_target_hit"])
        for fields in [
            dict(max_profit_r=-1),
            dict(max_profit_r=True),
            dict(max_profit_r="NaN"),
            dict(realized_r="Infinity"),
            dict(realized_r=4),
            dict(be_return="invalid"),
            dict(be_target_hit="yes"),
        ]:
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError):
                    journal.save(dict(record, **fields))
        record = journal.save(dict(record, max_profit_r="", realized_r=None, be_return="", profitable=True))[
            "entry"
        ]
        self.assertIsNone(record["max_profit_r"])
        self.assertIsNone(record["realized_r"])
        self.assertIsNone(record["be_target_hit"])

    def test_profit_statistics_pairing_zero_runner_and_exclusions(self):
        entries = [
            dict(max_profit_r=3, realized_r=0, be_return="whole", profitable="breakeven"),
            dict(max_profit_r=4, realized_r=1, be_return="runner"),
            dict(max_profit_r=0, realized_r=-1, profitable=False),
            dict(max_profit_r=9),
            {},
            dict(max_profit_r=100, realized_r=0, profitable="not_taken", be_return="whole"),
        ]
        for i, values in enumerate(entries):
            journal.save(self.body(f"{i:024x}", **values))
        stats = journal.snapshot()["stats"]["profit"]
        self.assertEqual(
            (stats["recorded"], stats["paired"], stats["whole_be"], stats["runner_be"]), (4, 3, 1, 1)
        )
        self.assertEqual(
            (stats["average_peak"], stats["average_realized"], stats["average_giveback"]), (2.33, 0, 2.33)
        )
        self.assertEqual(journal.snapshot({"profitable": "not_taken"})["entries"], [])
        with app.db() as c:
            observed = journal.unpack(
                c.execute("SELECT * FROM trade_journal WHERE id=?", (f"{5:024x}",)).fetchone()
            )
        self.assertIsNone(observed["max_profit_r"])
        self.assertEqual(observed["be_return"], "")
        self.assertEqual(
            journal.snapshot({"profitable": "breakeven"})["stats"]["profit"]["average_giveback"], 3
        )
        journal.save(dict(action="delete", id=f"{1:024x}", version=1))
        self.assertEqual(journal.snapshot()["stats"]["profit"]["runner_be"], 0)
        empty = journal.snapshot({"start": "2027-01-01"})["stats"]["profit"]
        self.assertIsNone(empty["average_peak"])
        self.assertEqual(empty["paired"], 0)

    def test_be_followup_does_not_treat_unknown_as_failure(self):
        for i, (kind, hit) in enumerate(
            [("whole", True), ("whole", None), ("runner", False), ("runner", True)]
        ):
            journal.save(
                self.body(
                    f"{i:024x}",
                    be_return=kind,
                    be_target_hit=hit,
                    profitable="breakeven" if kind == "whole" else True,
                )
            )
        stats = journal.snapshot()["stats"]["profit"]
        self.assertEqual((stats["be_followed"], stats["be_target_hit"]), (3, 2))
        self.assertEqual(
            stats["be_followup"],
            [dict(kind="whole", observed=1, reached=1), dict(kind="runner", observed=2, reached=1)],
        )
        record = journal.save(
            self.body("e" * 24, profitable="not_taken", be_return="runner", be_target_hit=True)
        )["entry"]
        self.assertIsNone(record["be_target_hit"])
        self.assertEqual(journal.snapshot()["stats"]["profit"]["be_followed"], 3)

    def test_final_r_determines_outcome_and_whole_be(self):
        for i, (final, expected) in enumerate([(2, True), (-1, False), (0, "breakeven")]):
            record = journal.save(self.body(f"{i:024x}", realized_r=final, profitable=None))["entry"]
            self.assertEqual(record["profitable"], expected)
            self.assertEqual(record["be_return"], "whole" if final == 0 else "")
        record = journal.save(
            self.body(
                "d" * 24, realized_r=1.2, profitable="breakeven", be_return="runner", be_target_hit=True
            )
        )["entry"]
        self.assertIs(record["profitable"], True)
        self.assertEqual(record["be_return"], "runner")
        self.assertTrue(record["be_target_hit"])
        stats = journal.snapshot()["stats"]
        self.assertEqual((stats["wins"], stats["breakeven"]), (2, 1))


if __name__ == "__main__":
    unittest.main()
