"""NSE Indices monthly reports. Index Mcap already includes index-specific caps."""

import io
import re
import subprocess
from datetime import date, datetime, timedelta
from zipfile import ZipFile

import requests

from backend.market.index_membership import EXPECTED_MEMBERS

TITLES = {"Nifty50": "NIFTY 50", "NiftyBank": "NIFTY Bank"}
REPORTS = "https://www.niftyindices.com/Indices_-_Market_Capitalisation_and_Weightage/"
MAX_SIZE = 8 * 1024 * 1024


def report_month(today: date) -> date:
    return today.replace(day=1) - timedelta(days=1)


def download(month: date) -> bytes:
    url = REPORTS + f"indices_data{month:%b%Y}.zip"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://www.niftyindices.com/reports/monthly-reports",
    }
    with requests.get(
        url, headers=headers, stream=True, timeout=(10, 35), allow_redirects=False
    ) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(65536):
            if len(data) + len(chunk) > MAX_SIZE:
                raise ValueError("Oversized index report archive")
            data.extend(chunk)
        return bytes(data)


def read_report(archive: bytes, name: str, month: date):
    filename = TITLES[name].replace(" ", "_") + f"_{month:%b%Y}.pdf"
    with ZipFile(io.BytesIO(archive)) as files:
        matches = [
            f for f in files.infolist() if f.filename.casefold() == filename.casefold()
        ]
        if len(matches) != 1 or matches[0].file_size > MAX_SIZE:
            raise ValueError(f"Missing, ambiguous or oversized report for {name}")
        pdf = files.read(matches[0])
    text = subprocess.run(
        ["pdftotext", "-layout", "-f", "1", "-l", "5", "-", "-"],
        input=pdf,
        capture_output=True,
        timeout=10,
        check=True,
    ).stdout.decode("utf-8")
    return parse_report(text, name, month)


def parse_report(text: str, name: str, month: date):
    header = re.compile(
        r"Constituents of\s+(.+?)\s*\n\s*([A-Za-z]+ \d{1,2}, \d{4})", re.I
    )
    headers = header.findall(text)
    if (
        not headers
        or len(set(headers)) != 1
        or headers[0][0].casefold() != TITLES[name].casefold()
    ):
        raise ValueError(f"Unexpected {name} report header")
    as_of = datetime.strptime(headers[0][1], "%B %d, %Y").date()
    if not timedelta() <= month - as_of <= timedelta(days=6):
        raise ValueError(f"Unexpected {name} report date")
    # Wrapped company names can put the weight above the other columns.
    # Read the right-hand column independently and verify every row against it.
    rows, weights = {}, []
    for line in text.split("Disclaimer:")[0].splitlines():
        weight = re.search(r"\s(\d+\.\d{2})\s*$", line)
        if weight:
            weights.append(float(weight[1]))
            line = line[: weight.start()]
        row = re.fullmatch(r"\s*([A-Z0-9&.-]+)\s+.+?\s+(\d+\.\d{2})\s+(\d+)\s*", line)
        if row:
            symbol, close, cap = row.groups()
            if symbol in rows or float(close) <= 0 or int(cap) <= 0:
                raise ValueError(f"Invalid {name} report row for {symbol}")
            rows[symbol] = dict(close=float(close), freefloat_marketcap=int(cap))
    if len(rows) != EXPECTED_MEMBERS[name] or len(weights) != len(rows):
        raise ValueError(f"Incomplete {name} monthly report")
    total = sum(row["freefloat_marketcap"] for row in rows.values())
    for row, printed in zip(rows.values(), weights):
        row["weight"] = row["freefloat_marketcap"] * 100 / total
        if printed <= 0 or abs(row["weight"] - printed) > 0.0051:
            raise ValueError(f"Inconsistent {name} index cap and weight")
    return as_of, rows
