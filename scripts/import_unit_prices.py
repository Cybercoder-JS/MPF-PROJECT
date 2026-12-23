#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把積金局「每月基金價格」表併入 data/unit_price_history.csv。

  1. 瀏覽器開啟 https://www.mpfa.org.hk/info-centre/fund-information/monthly-fund-price
     按「接受」，下載價格表（XLSX / CSV），或用「另存網頁」存成 HTML
  2. python scripts/import_unit_prices.py 下載的檔案 [更多檔案 ...]
  3. python scripts/build_pages.py

舊月份會保留，因此每月匯入一次，歷史就會愈來愈長。
結束碼：0 成功 / 1 未寫入（解析失敗，或對上的基金太少）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mpfa import prices as P  # noqa: E402

MIN_MATCH_RATIO = 0.9


def show(title: str, items: list[str], limit: int = 15) -> None:
    if items:
        print(f"\n{title}（{len(items)}）")
        for x in items[:limit]:
            print(f"  - {x}")
        if len(items) > limit:
            print(f"  … 其餘 {len(items) - limit} 項")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="匯入積金局月底單位價格")
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--data-dir", type=Path, default=ROOT / "data")
    ap.add_argument("--allow-partial", action="store_true",
                    help=f"檔案中對得上的基金不足 {MIN_MATCH_RATIO:.0%} 時仍然寫入")
    ap.add_argument("--dry-run", action="store_true", help="只解析與核對，不寫入")
    args = ap.parse_args(argv)

    funds = json.loads((args.data_dir / "funds_latest.json").read_text(encoding="utf-8"))
    meta = json.loads((args.data_dir / "metadata.json").read_text(encoding="utf-8"))
    out = args.data_dir / "unit_price_history.csv"
    schemes = {P.name_key(f["scheme_name"]) for f in funds}

    try:
        records = []
        for path in args.files:
            got = P.parse_price_file(path.read_bytes(), path.name, schemes)
            print(f"{path.name}：{len(got)} 個價格")
            records += got
        history = P.load_history(out)
        rep = P.merge(history, records, funds)
    except (P.PriceTableError, OSError, RuntimeError) as e:
        print(f"未寫入：{e}", file=sys.stderr)
        return 1
    P.check_returns(history, funds, meta.get("data_as_of_date"), rep)

    months = sorted({r["month"] for r in records})
    print(f"月份：{months[0]} 至 {months[-1]}（{len(months)} 個月）")
    print(f"對上基金：{rep.matched_funds} / {len(funds)}　新增價格：{rep.added}")
    print(f"一年期回報核對：{rep.return_checked} 隻可核對，{len(rep.return_mismatch)} 隻不符")
    show("檔案中有、基金資訊表沒有的名稱（未匯入）", rep.unmatched)
    show("基金資訊表有、檔案中沒有的基金", rep.missing)
    show("與舊值不同、已採用新檔案的價格", rep.revised)
    show("單月變動過大，請人工核對", rep.jumps)
    show("與平台公佈回報不符，請人工核對", rep.return_mismatch)

    seen = rep.matched_funds + len(rep.unmatched)
    if rep.matched_funds < MIN_MATCH_RATIO * seen and not args.allow_partial:
        print(f"\n未寫入：檔案中只有 {rep.matched_funds} / {seen} 隻基金對得上名稱。"
              "確認無誤後可加 --allow-partial。", file=sys.stderr)
        return 1
    if args.dry_run:
        print("\n--dry-run：未寫入")
        return 0
    P.save_history(history, out)
    print(f"\n已寫入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
