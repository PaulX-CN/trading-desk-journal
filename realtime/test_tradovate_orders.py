import csv
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from imports import review
from web import live_analytics
import journal_app
import trading_desk


def data(rows):
    result = io.StringIO()
    writer = csv.writer(result)
    writer.writerow(
        [
            "Account",
            "Order ID",
            "Contract",
            "B/S",
            "Fill Time",
            "Type",
            "Status",
            "Quantity",
            "Filled Qty",
            "Avg Fill Price",
            "decimalFillAvg",
            "Timestamp",
        ]
    )
    writer.writerows(rows)
    return result.getvalue().encode("utf-8-sig")


def row(ident, side, minute, price, qty=1):
    return [
        "TEST",
        str(ident),
        "MNQH7",
        " " + side,
        "12/01/2026 11:%02d:00" % minute,
        " Market",
        " Filled",
        qty,
        qty,
        price,
        price,
        "12/01/2026 10:00:00",
    ]


class TradovateTests(unittest.TestCase):
    def test_flat_add_partial_stop_and_repeat(self):
        a, b = row(1, "Sell", 6, 125), row(2, "Sell", 8, 130)
        c, d = row(3, "Buy", 14, 115), row(4, "Buy", 23, 110)
        d[5] = " Stop"
        void = row(5, "Buy", 9, 0)
        void[4] = ""
        void[6] = " Canceled"
        void[8:11] = ["", "", ""]
        rows = [b, c, void, a, d, b]
        trades = review.parse_csv(data(rows), None)
        self.assertEqual(len(trades), 2)
        self.assertEqual(trades[0]["entry_ms"], review.timestamp("2026-12-01T16:06:00Z"))
        self.assertEqual(review.day_summary(trades)["entry_groups"], 1)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / "Orders.csv"
            folder = root / "data/imports"
            file.write_bytes(data(rows))
            self.assertEqual(review.import_file(file, None, folder)["imported"], 2)
            file.write_bytes(data(reversed(rows)))
            self.assertEqual(review.import_file(file, None, folder)["duplicate"], 2)
            with (
                patch.object(live_analytics, "ROOT", root),
                patch.object(journal_app, "DATA", root / "data/app"),
                patch.object(trading_desk, "PATH", root / "desk.sqlite"),
            ):
                (r,) = live_analytics.records(include_members=True)
                self.assertEqual((r["gross"], r["quantity"], r["side"]), (60, 2, "Short"))
                self.assertTrue(r["stopped"])
                self.assertIsNone(r["net"])
                self.assertIsNone(r["fees"])
            d[10] = 111
            file.write_bytes(data(rows))
            with self.assertRaisesRegex(ValueError, "Conflicting revision"):
                review.import_file(file, None, folder)

    def test_partially_filled_cancel_and_two_accounts(self):
        a, b = row(1, "Buy", 10, 100), row(2, "Sell", 12, 105)
        a[6] = " Canceled"
        a[7] = 2
        rows = review.parse_csv(data([a, b, ["OTHER", *a[1:]], ["OTHER", *b[1:]]]), None)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["account"] for r in rows}, {"tradovate:TEST", "tradovate:OTHER"})
        self.assertTrue(all(r["qty"] == 1 for r in rows))

    def test_missing_ambiguous_and_open(self):
        a, b = row(1, "Buy", 10, 100), row(2, "Sell", 12, 105)
        with self.assertRaisesRegex(ValueError, "未配平"):
            review.parse_csv(data([a]), None)
        with self.assertRaisesRegex(ValueError, "不同的成交"):
            review.parse_csv(data([a, b, row(1, "Buy", 10, 102)]), None)
        b[4] = ""
        with self.assertRaisesRegex(ValueError, "Tradovate"):
            review.parse_csv(data([a, b]), None)
