#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""從積金局網站下載月底價格表，匯入 data/unit_price_history.csv。

    python scripts/fetch_unit_prices.py            # 只下載歷史檔還沒有的月份
    python scripts/fetch_unit_prices.py --all      # 重新下載頁面上全部 12 個月
    python scripts/fetch_unit_prices.py --list     # 只列出頁面上有哪些月份

下載走 mpfa/fetch.py（單執行緒、請求間延遲、4xx 不重試）。連結一律取「日期文字」
那個：頁面上 11 月那列的小圖示實際指向 10 月的檔案。下載後再核對檔案內的月份
與連結日期一致，才會匯入。

結束碼：0 已匯入新月份 / 1 失敗，未寫入 / 2 沒有新月份 / 3 網路被阻擋。
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import import_unit_prices  # noqa: E402
from mpfa import prices as P  # noqa: E402
from mpfa.fetch import BlockedError, PoliteSession  # noqa: E402

BASE = "https://www.mpfa.org.hk"
NOTICE_URL = BASE + "/info-centre/fund-information/monthly-fund-price"
INDEX_URL = NOTICE_URL + "/monthly-unit-prices-of-mpf-constituent-funds"
XLS_MAGIC = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", b"PK\x03\x04")


def month_links(html: str) -> dict[str, str]:
    """索引頁 -> {'YYYY-MM': 檔案網址}，只認連結文字是日期的那些。"""
    links: dict[str, str] = {}
    for a in BeautifulSoup(html, "lxml").find_all("a", href=True):
        month = P.parse_month(a.get_text("", strip=True))
        if month and ".xls" in a["href"].lower():
            url = urljoin(BASE, a["href"])
            if links.setdefault(month, url) != url:
                raise P.PriceTableError(f"{month} 有兩個不同的檔案連結")
    if not links:
        raise P.PriceTableError("索引頁找不到任何月份的檔案連結（可能是錯誤頁，或頁面改版）")
    return links


def check_file(data: bytes, month: str, schemes: set[str]) -> None:
    """確認下載到的是試算表，而且裡面就是這個月的價格。"""
    if not data.startswith(XLS_MAGIC):
        raise P.PriceTableError(f"{month}：下載到的不是試算表（可能是網站錯誤頁）")
    found = {r["month"] for r in P.parse_price_file(data, f"{month}.xls", schemes)}
    if found != {month}:
        raise P.PriceTableError(f"連結寫 {month}，檔案內卻是 {sorted(found)}")


def main(argv: list[str] | None = None, session=None) -> int:
    ap = argparse.ArgumentParser(description="下載並匯入積金局月底單位價格")
    ap.add_argument("--all", action="store_true", help="連已有的月份也重新下載（可補回新基金、取得修訂）")
    ap.add_argument("--list", action="store_true", help="只列出頁面上的月份，不下載")
    ap.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = ap.parse_args(argv)

    session = session or PoliteSession(base_url=BASE, delay=2.0)
    history = P.load_history(args.data_dir / "unit_price_history.csv")
    have = {m for prices in history.values() for m in prices}
    funds = json.loads((args.data_dir / "funds_latest.json").read_text(encoding="utf-8"))
    schemes = {P.name_key(f["scheme_name"]) for f in funds}
    try:
        session.get(NOTICE_URL)
        links = month_links(session.get_text(INDEX_URL, headers={"Referer": NOTICE_URL}))
        print(f"頁面上的月份：{min(links)} 至 {max(links)}（{len(links)} 個）；已有：{max(have, default='無')}")
        if args.list:
            for month, url in sorted(links.items()):
                print(f"  {month} {'已有' if month in have else '未有'}  {url}")
            return 0
        wanted = sorted(m for m in links if args.all or m not in have)
        if not wanted:
            print("沒有新月份")
            return 2
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for month in wanted:
                data = session.get(links[month], headers={"Referer": INDEX_URL}).content
                check_file(data, month, schemes)
                path = Path(tmp) / f"{month}.xls"
                path.write_bytes(data)
                files.append(str(path))
            return import_unit_prices.main([*files, "--data-dir", str(args.data_dir)])
    except BlockedError as e:
        print(f"網路被阻擋：{e}", file=sys.stderr)
        return 3
    except (P.PriceTableError, RuntimeError, OSError) as e:
        print(f"未寫入：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
