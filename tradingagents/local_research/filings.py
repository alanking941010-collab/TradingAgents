"""Read public PDF archives offline. No implicit HTTP requests or account data."""

import hashlib
import json
import os
import re
from pathlib import Path

from .securities import valid_date
from .store import _stamp

CODE = re.compile(r"\d{6}\.(?:SH|SZ|BJ)")
LINK = re.compile(
    r"https://(?:static\.cninfo\.com\.cn/finalpage/\d{4}-\d\d-\d\d/\d+\.PDF|pdf\.dfcfw\.com/pdf/H2_AN\d+_1\.pdf)",
    re.I,
)


def digest(b):
    return hashlib.sha256(b).hexdigest()


def check(m):
    if (
        not CODE.fullmatch(m["symbol"])
        or not LINK.fullmatch(m["url"])
        or not valid_date(m["ann_date"])
        or not m["title"]
        or _stamp(m["known_at"]) != m["known_at"]
    ):
        raise ValueError("INVALID_FILING_METADATA")
    if "cninfo.com.cn" in m["url"] and m["url"].split("/")[-2].replace("-", "") != m["ann_date"]:
        raise ValueError("FILING_DATE_MISMATCH")


def archive(root, symbol, day, title, url, pdf, pages, observed, *, ocr_pages=()):
    if not pdf.startswith(b"%PDF-") or not pages or not all(isinstance(p, str) for p in pages):
        raise ValueError("INVALID_PDF")
    body = json.dumps(pages, ensure_ascii=False).encode()
    m = dict(
        symbol=symbol,
        ann_date=day,
        title=title,
        url=url,
        pages=len(pages),
        known_at=_stamp(observed),
        pdf_sha256=digest(pdf),
        pages_sha256=digest(body),
        ocr_pages=list(ocr_pages),
        empty_pages=[i + 1 for i, p in enumerate(pages) if not p.strip()],
    )
    if not m["known_at"]:
        raise ValueError("MISSING_CAPTURE_TIME")
    check(m)
    meta = json.dumps(m, ensure_ascii=False, sort_keys=True).encode()
    dest = Path(root) / symbol / digest(meta)
    dest.mkdir(parents=True, exist_ok=False)
    for name, blob in [("document.pdf", pdf), ("pages.json", body), ("record.json", meta)]:
        with (dest / name).open("xb") as out:
            out.write(blob)
    return dest


def visible(r, start, full=False):
    root = os.environ.get("TRADINGAGENTS_FILINGS")
    symbol = r["symbol"]
    items = []
    invalid = 0
    seen = set()
    folder = Path(root) / symbol if root and CODE.fullmatch(symbol) else None
    for path in sorted(folder.glob("*/record.json")) if folder else ():
        try:
            meta = path.read_bytes()
            m = json.loads(meta)
            if (
                m["symbol"] != symbol
                or not start <= m["ann_date"] <= r["trade_date"]
                or m["known_at"] > r["as_of"]
            ):
                continue
            check(m)
            pdf = (path.parent / "document.pdf").read_bytes()
            raw = (path.parent / "pages.json").read_bytes()
            if (
                digest(meta) != path.parent.name
                or digest(pdf) != m["pdf_sha256"]
                or digest(raw) != m["pages_sha256"]
            ):
                raise ValueError("ARCHIVE_CHANGED")
            pages = json.loads(raw)
            if len(pages) != m["pages"] or not all(isinstance(p, str) for p in pages):
                raise ValueError("PAGES_MISMATCH")
            m["status"] = (
                "PARTIAL_NEEDS_OCR"
                if m["empty_pages"]
                else ("OCR_UNVERIFIED" if m.get("ocr_pages") else "TEXT_LAYER")
            )
            if full:
                m["text"] = "\n\f\n".join(pages)
            items.append(m)
        except (OSError, ValueError, KeyError, TypeError):
            invalid += 1
    out = []
    for item in sorted(items, key=lambda m: (m["ann_date"], m["known_at"]), reverse=True):
        key = item["pdf_sha256"]
        if key not in seen:
            out.append(item)
            seen.add(key)
    return dict(
        items=out,
        invalid=invalid,
        coverage="local_archive_only",
        status="PARTIAL"
        if invalid or any(x["empty_pages"] for x in out)
        else "AVAILABLE"
        if out
        else "NO_VISIBLE_PDF",
    )
