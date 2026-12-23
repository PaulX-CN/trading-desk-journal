import csv
import io

HEADER = [
    "Id",
    "ContractName",
    "EnteredAt",
    "ExitedAt",
    "EntryPrice",
    "ExitPrice",
    "Fees",
    "PnL",
    "Size",
    "Type",
    "TradeDay",
    "TradeDuration",
    "Commissions",
]
BASE = [
    "1",
    "MNQU6",
    "09/11/2026 09:30:05 -04:00",
    "09/11/2026 09:31:05 -04:00",
    "100",
    "102",
    "0.72",
    "4",
    "1",
    "Long",
    "09/11/2026 00:00:00 -05:00",
    "00:01:00",
    "0.5",
]


def data(rows=None):
    text = io.StringIO()
    w = csv.writer(text)
    w.writerow(HEADER)
    w.writerows(rows or [BASE])
    return text.getvalue().encode()
