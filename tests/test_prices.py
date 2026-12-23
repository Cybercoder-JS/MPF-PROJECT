#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""月底單位價格：解析、名稱比對、併入歷史、走勢圖。不碰網路，價格皆為虛構。

執行： python tests/test_prices.py
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import openpyxl                                   # noqa: E402

import build_pages as B                           # noqa: E402
import fetch_unit_prices as F                      # noqa: E402
import import_unit_prices as I                    # noqa: E402
from mpfa import prices as P                      # noqa: E402

failures: list[str] = []


def check(label: str, cond: bool, extra: str = "") -> None:
    print(f"  [{'ok ' if cond else 'FAIL'}] {label}" + (f"  {extra}" if extra else ""))
    if not cond:
        failures.append(label)


def raises(fn) -> bool:
    try:
        fn()
    except P.PriceTableError:
        return True
    return False


FUNDS = [
    {"scheme_name": "甲強積金計劃", "fund_name": "環球股票基金－單位類別A", "return_1y_annualised": 10.0},
    {"scheme_name": "甲強積金計劃", "fund_name": "保守基金", "return_1y_annualised": 1.0},
    {"scheme_name": "乙強積金計劃", "fund_name": "保守基金", "return_1y_annualised": None},
]
SCHEMES = {P.name_key(f["scheme_name"]) for f in FUNDS}
A, A2, C = [(f["scheme_name"], f["fund_name"]) for f in FUNDS]


def as_history(records):
    h: P.History = {}
    rep = P.merge(h, records, FUNDS)
    return h, rep


print("== 1. 月份與價格 ==")
for raw, want in [("2026-11-30", "2026-11"), ("30/11/2026", "2026-11"), ("2026年11月", "2026-11"),
                  ("2026年11月30日", "2026-11"), ("11/2026", "2026-11"), ("2026-11", "2026-11"),
                  ("Nov 2026", "2026-11"), ("Nov-26", "2026-11"), ("30-Nov-2026", "2026-11"),
                  (dt.datetime(2026, 11, 30), "2026-11"), ("29/01/2026", "2026-01"),
                  ("15/11/2026", None), ("10.2025", None), (10.2025, None), ("13/2026", None),
                  ("成分基金", None), ("", None), (None, None)]:
    check(f"月份 {raw!r} -> {want}", P.parse_month(raw) == want, str(P.parse_month(raw)))
for raw, want in [("12.3400", "12.3400"), ("HK$ 1,234.5", "1234.5"), (10.5, "10.5"), ("n.a.", None), ("", None)]:
    check(f"價格 {raw!r} -> {want}", P.parse_price(raw) == want)
check("價格 0 拒收", raises(lambda: P.parse_price("0")))
check("看不懂的價格拒收", raises(lambda: P.parse_price("暫停")))

print("== 2. 三種排法 ==")
wide_html = """<html><table>
<tr><th rowspan=2>計劃</th><th rowspan=2>成分基金</th><th colspan=2>單位價格</th></tr>
<tr><th>31/10/2026</th><th>30/11/2026</th></tr>
<tr><td rowspan=2>甲強積金計劃</td><td>環球股票基金-單位類別A</td><td>10.2025</td><td>11.0000</td></tr>
<tr><td>保守基金</td><td>n.a.</td><td>1.2000</td></tr>
<tr><td>乙強積金計劃</td><td>保守基金</td><td>2.0000</td><td>2.0100</td></tr>
<tr><td colspan=4>註：價格由受託人提供。</td></tr></table></html>"""
h, rep = as_history(P.parse_price_file(wide_html.encode(), "x.html", SCHEMES))
check("HTML 寬表（合併儲存格、全形差異）", h.get(A) == {"2026-10": "10.2025", "2026-11": "11.0000"}, str(h.get(A)))
check("n.a. 不當成 0，直接沒有該月", h.get(A2) == {"2026-11": "1.2000"})
check("同名基金依計劃區分", h.get(C) == {"2026-10": "2.0000", "2026-11": "2.0100"})
check("註腳不當成基金", rep.unmatched == [] and rep.missing == [])

wb = openpyxl.Workbook()
ws = wb.active
for row in [["強積金成分基金月底價格"], ["計劃", "成分基金", dt.datetime(2026, 10, 31), dt.datetime(2026, 11, 30)],
            ["甲強積金計劃", "環球股票基金－單位類別A", 10.2025, 11], [None, "保守基金", None, 1.2],
            ["乙強積金計劃", "保守基金", 2, 2.01]]:
    ws.append(row)
buf = io.BytesIO()
wb.save(buf)
hx, _ = as_history(P.parse_price_file(buf.getvalue(), "x.xlsx", SCHEMES))
check("XLSX 寬表（計劃名稱留空沿用上一列）",
      hx == {A: {"2026-10": "10.2025", "2026-11": "11"}, A2: {"2026-11": "1.2"},
             C: {"2026-10": "2", "2026-11": "2.01"}}, str(hx))

long_csv = "計劃,成分基金,日期,單位價格\n甲強積金計劃,保守基金,30/11/2026,1.2000\n甲強積金計劃,保守基金,31/10/2026,1.1900\n"
hl, _ = as_history(P.parse_price_file(long_csv.encode(), "x.csv", SCHEMES))
check("CSV 長表", hl == {A2: {"2026-11": "1.2000", "2026-10": "1.1900"}}, str(hl))

single = """<table><tr><td colspan=2>截至 2026 年 11 月 30 日</td></tr><tr><th>成分基金</th><th>單位價格</th></tr>
<tr><td colspan=2>甲強積金計劃</td></tr><tr><td>保守基金</td><td>1.2000</td></tr>
<tr><td colspan=2>乙強積金計劃</td></tr><tr><td>保守基金</td><td>2.0100</td></tr></table>"""
hs, _ = as_history(P.parse_price_file(single.encode(), "x.html", SCHEMES))
check("單月表（計劃自成一列、日期在標題）", hs == {A2: {"2026-11": "1.2000"}, C: {"2026-11": "2.0100"}}, str(hs))
# 積金局每月檔的真實排法：英文列帶價格，中文列在下一列
official = [["Monthly Unit Prices (November 2026)", "", "", "", ""], ["每月單位價格 (2026 年 11 月份)", "", "", "", ""],
            ["Name of Approved Trustee", "Name of Registered Scheme", "Name of Constituent Fund", "Unit Price", "Notes"],
            ["核准受託人名稱", "註冊計劃名稱", "成分基金名稱", "as at 30.11.2026", "備註"],
            ["", "", "", "於2026年11月30日的單位價格", ""], ["", "", "", " (HK$)", ""],
            ["A Trustee", "A Scheme", "Global Equity Fund - Class A", 481.63, "3a"],
            ["甲信託", "甲強積金計劃", "環球股票基金 - 單位類別A", "", "4b"],
            ["", "", "Guaranteed Fund", "--", 1.0], ["", "", "保守基金", "", ""],
            ["", "B Scheme", "Conservative Fund", 1.2239, "3a"], ["", "乙強積金計劃", "保守基金", "", "4b"],
            ["備註:", "", "", "", ""], ["這是非單位化的保證基金。", "", "", "", ""]]
ho, ro = as_history(P.records_from_grid(official, SCHEMES))
check("積金局每月檔（中英雙列、一檔一月）",
      ho == {A: {"2026-11": "481.63"}, C: {"2026-11": "1.2239"}} and ro.unmatched == [], str(ho))
broken = [r for r in official if r[2] != "環球股票基金 - 單位類別A"]
check("中英不成對 -> 失敗", raises(lambda: P.records_from_grid(broken, SCHEMES)))
check("異體字視為相同", P.name_key("滙豐恒指") == P.name_key("匯豐 恆指"))
check("不是價格表 -> 失敗", raises(lambda: P.parse_price_file(b"<table><tr><td>x</td></tr></table>", "x.html")))
check("長表出現非月底日期 -> 失敗",
      raises(lambda: P.parse_price_file(long_csv.replace("30/11", "10/11").encode(), "x.csv", SCHEMES)))

print("== 3. 併入與核對 ==")
rec = lambda s, f, m, p: dict(zip(P.HISTORY_COLUMNS, (s, f, m, p)))  # noqa: E731
h = {A: {"2025-11": "10", "2026-10": "10.5"}}
rep = P.merge(h, [rec(*A, "2026-10", "10.6"), rec(*A, "2026-11", "20"), rec("甲強積金計劃", "不存在", "2026-11", "1")], FUNDS)
check("舊月份保留、新月份加入", h[A] == {"2025-11": "10", "2026-10": "10.6", "2026-11": "20"})
check("修訂會列出", len(rep.revised) == 1 and rep.added == 1)
check("對不上的名稱回報而不寫入", rep.unmatched == ["甲強積金計劃 / 不存在"] and len(h) == 1)
check("單月暴漲會列出", len(rep.jumps) == 1)
P.check_returns(h, FUNDS, "2026-11-30", rep)
check("與公佈回報不符會列出", rep.return_checked == 1 and len(rep.return_mismatch) == 1)
check("同批檔案價格互相矛盾 -> 失敗",
      raises(lambda: P.merge({}, [rec(*A, "2026-11", "1"), rec(*A, "2026-11", "2")], FUNDS)))

with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    (d / "funds_latest.json").write_text(json.dumps(FUNDS), encoding="utf-8")
    (d / "metadata.json").write_text('{"data_as_of_date":"2026-11-30"}', encoding="utf-8")
    src, out = d / "p.html", d / "unit_price_history.csv"
    src.write_text(wide_html, encoding="utf-8")

    def run(*a):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return I.main([*map(str, a), "--data-dir", str(d)])

    check("--dry-run 不寫檔", run(src, "--dry-run") == 0 and not out.exists())
    check("匯入成功", run(src) == 0 and len(P.load_history(out)) == 3)
    before = out.read_bytes()
    check("重複匯入結果不變", run(src) == 0 and out.read_bytes() == before)
    src.write_text(wide_html.replace("保守基金", "別的基金"), encoding="utf-8")
    check("多數名稱對不上 -> 不寫入", run(src) == 1 and out.read_bytes() == before)

renamed_fund = {"scheme_name": "BCT強積金—明智之選", "fund_name": "信安均衡基金"}
h = {}
P.merge(h, [rec("信安強積金 - 明智之選", "信安均衡基金", "2026-06", "27.69"),
            rec("BCT強積金 - 明智之選", "信安均衡基金", "2026-11", "28")], [renamed_fund])
check("計劃改名前後的價格接成一條", h == {("BCT強積金—明智之選", "信安均衡基金"): {"2026-06": "27.69", "2026-11": "28"}})

print("== 4. 自動下載 ==")
index_html = """<table><tr><td><a href="/f/nov_26.xls">2026年11月30日</a> <a href="/f/oct_26.xls"><img></a></td></tr>
<tr><td><a href="/f/oct_26.xls">2026年10月31日</a></td></tr><tr><td><a href="/x.pdf">2026年9月30日</a></td></tr></table>"""
links = F.month_links(index_html)
check("只取日期文字的連結，不理小圖示",
      links == {"2026-11": F.BASE + "/f/nov_26.xls", "2026-10": F.BASE + "/f/oct_26.xls"}, str(links))
check("錯誤頁 -> 失敗", raises(lambda: F.month_links("<html><title>Error</title></html>")))


def workbook(date: str) -> bytes:
    book = openpyxl.Workbook()
    for row in [[f"截至{date}"], ["計劃", "成分基金", "單位價格"], ["甲強積金計劃", "環球股票基金－單位類別A", 11],
                ["甲強積金計劃", "保守基金", 1.2], ["乙強積金計劃", "保守基金", 2.01]]:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


class FakeSession:
    """離線替身：回傳預設內容，並記錄請求過的網址。"""

    def __init__(self, files):
        self.files, self.seen = files, []

    def get(self, url, **kw):
        self.seen.append(url)
        return type("R", (), {"content": self.files.get(url, b"")})()

    def get_text(self, url, **kw):
        self.seen.append(url)
        return index_html


nov, octo = workbook("2026年11月30日"), workbook("2026年10月31日")
check("HTML 錯誤頁不當成試算表", raises(lambda: F.check_file(b"<html>Error</html>", "2026-11", SCHEMES)))
check("檔案月份與連結不符 -> 失敗", raises(lambda: F.check_file(octo, "2026-11", SCHEMES)))
with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    (d / "funds_latest.json").write_text(json.dumps(FUNDS), encoding="utf-8")
    (d / "metadata.json").write_text("{}", encoding="utf-8")
    out = d / "unit_price_history.csv"

    def fetch(session, *a):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return F.main([*a, "--data-dir", str(d)], session=session)

    bad = FakeSession({links["2026-10"]: octo, links["2026-11"]: octo})
    check("任何一個檔案有錯就全部不寫入", fetch(bad) == 1 and not out.exists())
    P.save_history({A: {"2026-10": "10"}}, out)
    good = FakeSession({links["2026-11"]: nov})
    check("只下載缺少的月份", fetch(good) == 0 and links["2026-10"] not in good.seen
          and P.load_history(out)[A] == {"2026-10": "10", "2026-11": "11"})
    check("沒有新月份 -> 結束碼 2", fetch(FakeSession({})) == 2)

print("== 5. 走勢圖 ==")
check("補齊被 Excel 去掉的尾零", "10.5000 港元" in B.price_section([("2026-10", "10.1234"), ("2026-11", "10.5")]))
check("沒有價格不出圖", B.price_section([]) == "" and B.price_section([("2026-11", "1")]) == "")
svg = B.price_section([("2026-07", "10"), ("2026-08", "10.5"), ("2026-10", "11"), ("2026-11", "10.8")])
d_attr = svg.split('class="nc-line" d="')[1].split('"')[0]
check("缺月處斷線", d_attr.count("M") == 2 and d_attr.count("L") == 2, d_attr)
check("缺月不計按月變動", svg.count('<td class="num">—</td>') == 2)
for lo, hi in [(1.234, 1.2345), (9.8, 31.2), (0.5, 0.9), (100, 100), (253.1, 260.9)]:
    t = B.nice_ticks(lo, hi)
    check(f"刻度涵蓋 {lo}–{hi}", t[0] <= lo and t[-1] >= hi and 3 <= len(t) <= 7, str(t))
t = B.nice_ticks(1.2340, 1.2345)
check("微小變動不被放大", (t[-1] - t[0]) / 1.234 >= 0.04)

if shutil.which("node"):
    js = subprocess.run(["node", "--check", "-"], input=B.APP_JS, text=True, capture_output=True)
    check("app.js 語法正確", js.returncode == 0, js.stderr[:200])

print("\n" + "=" * 60)
print("全部通過" if not failures else f"{len(failures)} 項失敗：{failures}")
raise SystemExit(1 if failures else 0)
