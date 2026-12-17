"""Explicit public CNINFO PDF capture for one listed security; run outside the research graph."""

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research.filings import CODE, LINK, archive
from tradingagents.local_research.request import CST


def main():
    import fitz
    from curl_cffi import requests

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("symbol")
    p.add_argument("--start", type=dt.date.fromisoformat, required=True)
    p.add_argument("--end", type=dt.date.fromisoformat, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--limit", type=int, default=5)
    p.add_argument(
        "--ocr-empty", action="store_true", help="Try local RapidOCR on image-only pages, retain original PDF"
    )
    engine = None
    a = p.parse_args()
    if (
        not CODE.fullmatch(a.symbol)
        or not 1 <= a.limit <= 30
        or a.start > a.end
        or a.out.resolve().is_relative_to(Path(__file__).resolve().parents[1])
    ):
        p.error("check symbol, interval, limit and external output root")
    code, venue = a.symbol.split(".")
    col = {"SH": "sse", "SZ": "szse", "BJ": "bj"}[venue]
    if (
        (venue == "SH" and not code.startswith("6"))
        or (venue == "SZ" and not code.startswith(("0", "3")))
        or (venue == "BJ" and not code.startswith(("4", "8", "9")))
    ):
        p.error("expected A-share ticker and matching exchange")
    s = requests.Session(impersonate="chrome")
    s.headers.update({"Referer": "https://www.cninfo.com.cn/"})

    def checked(response):
        response.raise_for_status()
        return response.json()

    listing = checked(s.get("https://www.cninfo.com.cn/new/data/szse_stock.json", timeout=12))["stockList"]
    (org,) = [x["orgId"] for x in listing if x["code"] == code]
    found = 0
    failed = 0
    total = None
    for page in range(1, 4):
        data = checked(
            s.post(
                "https://www.cninfo.com.cn/new/hisAnnouncement/query",
                data=dict(
                    pageNum=page,
                    pageSize=10,
                    column=col,
                    tabName="fulltext",
                    stock=f"{code},{org}",
                    seDate=f"{a.start}~{a.end}",
                    isHLtitle="false",
                ),
                timeout=15,
            )
        )
        total = data["totalAnnouncement"]
        for row in data.get("announcements") or []:
            if found + failed >= a.limit:
                break
            try:
                url = "https://static.cninfo.com.cn/" + row["adjunctUrl"]
                if (
                    not LINK.fullmatch(url)
                    or row["secCode"] != code
                    or row["orgId"] != org
                    or url.split("/")[-1].split(".")[0] != str(row["announcementId"])
                ):
                    raise ValueError("identity")
                day = dt.date.fromisoformat(url.split("/")[-2])
                release = dt.datetime.fromtimestamp(row["announcementTime"] / 1000, CST).date()
                if day != release or not a.start <= day <= a.end:
                    raise ValueError("date")
                res = s.get(url, timeout=18, allow_redirects=False)
                res.raise_for_status()
                pdf = res.content
                if len(pdf) > 40_000_000 or not pdf.startswith(b"%PDF-"):
                    raise ValueError("PDF bounds")
                with fitz.open(stream=pdf, filetype="pdf") as doc:
                    pages = [page.get_text() for page in doc]
                    ocr_pages = []
                    if a.ocr_empty:
                        for i, text in enumerate(pages):
                            if text.strip():
                                continue
                            if engine is None:
                                from rapidocr_onnxruntime import RapidOCR

                                engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
                            result, _ = engine(doc[i].get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes("png"))
                            if result:
                                pages[i] = "\n".join(row[1] for row in result)
                                ocr_pages.append(i + 1)
                stamp = dt.datetime.now(CST).isoformat(timespec="microseconds")
                path = archive(
                    a.out,
                    a.symbol,
                    day.strftime("%Y%m%d"),
                    re.sub("<[^>]+>", "", row["announcementTitle"]),
                    url,
                    pdf,
                    pages,
                    stamp,
                    ocr_pages=ocr_pages,
                )
                found += 1
                print(
                    json.dumps(
                        dict(
                            url=url,
                            pages=len(pages),
                            archive=path.name,
                            empty=sum(not x.strip() for x in pages),
                        )
                    )
                )
            except Exception as ex:
                failed += 1
                print(json.dumps(dict(id=row.get("announcementId"), error=type(ex).__name__)))
        if found + failed >= min(a.limit, total) or not data.get("announcements"):
            break
    print(json.dumps(dict(listed=total, saved=found, failed=failed, limit=a.limit)))
    return int(bool(failed) or found != min(a.limit, total))


if __name__ == "__main__":
    sys.exit(main())
