# -*- coding: utf-8 -*-
"""月底單位價格：解析積金局「每月基金價格」表，併入歷史檔。

積金局每月刊載過去 12 個月的月底價。下載由 scripts/fetch_unit_prices.py 負責，
本模組不碰網路。

支援的排法（依表頭判斷，不寫死欄位位置）：
  * 積金局的每月檔（.xls）：一個檔案一個月，每隻基金佔兩列，上列英文名稱
    連同價格，下列中文名稱；日期寫在標題
  * 寬表：每隻基金一列，每個月份一欄
  * 長表：每列一個（基金, 日期, 價格）
  * 單月表：只有一欄價格，日期寫在表格上方的標題

原則與基金資訊表一致：n.a. 是空值而不是 0；名稱對不上就回報，不猜。
"""

from __future__ import annotations

import calendar
import csv
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from bs4 import BeautifulSoup

from .normalize import is_na, parse_date, resolve_header
from .parse import _sniff_text, tables_from_bytes

# 計劃改名：舊月份的價格檔仍用舊名，基金名稱不變。日後再有改名，在此補上即可。
SCHEME_RENAMES = {
    "信安強積金計劃800系列": "BCT強積金計劃800系列",
    "信安強積金 – 明智之選": "BCT強積金—明智之選",
    "信安強積金 – 易富之選": "BCT強積金—易富之選",
}

HISTORY_COLUMNS = ["scheme_name", "fund_name", "month", "unit_price"]
# 月底價的日期可能是當月最後一個營業日，長假期時會早幾天
EARLIEST_MONTH_END_DAY = 20
# 單月變動超過此幅度多半是對錯列或單位拆細，列出供人工核對
JUMP_LIMIT = 0.35

_CJK = re.compile("[\u4e00-\u9fff]")
_EN_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}


class PriceTableError(RuntimeError):
    """檔案內容不符合預期。寧可失敗，也不寫入錯位的價格。"""


# ------------------------------------------------------------ 單格

def name_key(text) -> str:
    """名稱比對用的鍵：忽略空白、標點、全形半形與「滙／匯」「恆／恒」異體字差異，其餘必須完全相同。"""
    s = unicodedata.normalize("NFKC", str(text or "")).casefold()
    # 積金局兩份資料用字不一：平台寫「滙豐」「恒指」，每月價格表寫「匯豐」「恆指」
    s = s.replace("滙", "匯").replace("恆", "恒")
    return "".join(ch for ch in s if ch.isalnum() or ch in "%+&")


def parse_month(value) -> str | None:
    """日期或月份 -> 'YYYY-MM'。有日子但不在月底附近的，視為不是月底價。"""
    if isinstance(value, (int, float)):
        return None
    iso = parse_date(value)
    if iso:
        return iso[:7] if int(iso[8:10]) >= EARLIEST_MONTH_END_DAY else None
    s = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    for pat in (r"(\d{4})\s*年\s*(\d{1,2})\s*月(?:底|末)?", r"(\d{4})[-/](\d{1,2})"):
        m = re.fullmatch(pat, s)
        if m:
            return _month(m[1], int(m[2]))
    m = re.fullmatch(r"(\d{1,2})[-/](\d{4})", s)  # 不收「.」：10.2025 是價格
    if m:
        return _month(m[2], int(m[1]))
    m = re.fullmatch(r"(?:(\d{1,2})[\s-])?([a-z]{3})[a-z]*\.?[\s\-,']*(\d{4}|\d{2})", s)
    if m and m[2] in _EN_MONTHS:
        if m[1] and int(m[1]) < EARLIEST_MONTH_END_DAY:
            return None
        return _month(m[3] if len(m[3]) == 4 else "20" + m[3], _EN_MONTHS[m[2]])
    return None


def _month(year, month: int) -> str | None:
    return f"{int(year):04d}-{month:02d}" if 1 <= month <= 12 and 1998 <= int(year) <= 2100 else None


def parse_price(value) -> str | None:
    """價格 -> 十進位字串（保留原文小數位）；n.a. 為 None。"""
    if is_na(value):
        return None
    s = unicodedata.normalize("NFKC", str(value)).strip()
    s = re.sub(r"^(?:hk\$|hkd|\$)\s*", "", s, flags=re.I).replace(",", "")
    try:
        d = Decimal(s)
    except InvalidOperation as e:
        raise PriceTableError(f"看不懂的價格寫法：{value!r}") from e
    if not d.is_finite() or d <= 0:
        raise PriceTableError(f"價格必須大於 0：{value!r}")
    return format(d, "f")


# ------------------------------------------------------------ 表格

def html_grids(text: str) -> list[list[list[str]]]:
    """HTML 表格 -> 矩形網格，展開 rowspan / colspan（計劃名稱常跨多列）。"""
    grids = []
    for table in BeautifulSoup(text, "lxml").find_all("table"):
        if table.find("table"):
            continue  # 排版用的外層表格
        grid: list[list[str]] = []
        spans: dict[int, tuple[int, str]] = {}
        for tr in table.find_all("tr"):
            row: list[str] = []

            def carry() -> None:
                while len(row) in spans:
                    left, txt = spans.pop(len(row))
                    if left > 1:
                        pending[len(row)] = (left - 1, txt)
                    row.append(txt)

            pending: dict[int, tuple[int, str]] = {}
            for cell in tr.find_all(["th", "td"]):
                carry()
                txt = cell.get_text(" ", strip=True)
                rows_n = _span(cell.get("rowspan"))
                for _ in range(_span(cell.get("colspan"))):
                    if rows_n > 1:
                        pending[len(row)] = (rows_n - 1, txt)
                    row.append(txt)
            carry()
            spans = pending
            grid.append(row)
        if grid:
            grids.append(grid)
    return grids


def _span(value) -> int:
    return int(value) if str(value or "").isdigit() and 1 <= int(value) <= 500 else 1


def records_from_grid(rows: list[list], schemes: set[str] = frozenset()) -> list[dict]:
    """一張表 -> [{scheme_name, fund_name, month, unit_price}]；不是價格表則回傳空。

    `schemes` 是已知計劃名稱的 name_key，用來辨識「計劃名稱自成一列」的排法。
    """
    for i, row in enumerate(rows[:20]):
        if len({str(c).strip() for c in row if str(c or "").strip()}) < 2:
            continue  # 整列只有一段文字的是表名，不是表頭
        names: dict[str, int] = {}
        for j, cell in enumerate(row):
            if parse_month(cell):
                continue
            en = resolve_header(str(cell or ""))
            if en in ("scheme_name", "fund_name", "price_date", "unit_price"):
                names.setdefault(en, j)
        if "fund_name" not in names or len(set(names.values())) != len(names):
            continue
        if "price_date" in names and "unit_price" in names:
            return _long(rows[i + 1:], names, None, schemes)
        # 月份可能與名稱同列，或在表頭的上一列／下一列
        for k in (i, i + 1, i - 1):
            if not 0 <= k < len(rows):
                continue
            months = {j: m for j, c in enumerate(rows[k])
                      if j not in (names["fund_name"], names.get("scheme_name")) and (m := parse_month(c))}
            if months:
                return _wide(rows[max(i, k) + 1:], names, months, schemes)
        if "unit_price" in names:
            title = _title_month(rows[:i])
            if not title:
                raise PriceTableError("價格表沒有日期欄，標題也找不到月份")
            body = _fold_bilingual(_skip_header_tail(rows[i + 1:], names["unit_price"]), names)
            return _long(body, names, title, schemes)
    return []


def _cell(row: list, j: int | None) -> str:
    return str(row[j]).strip() if j is not None and j < len(row) and row[j] is not None else ""


def _is_price(text: str) -> bool:
    try:
        return bool(text) and parse_price(text) is not None
    except PriceTableError:
        return False


def _skip_header_tail(rows: list[list], price_col: int) -> list[list]:
    """去掉表頭的其餘列（中文標題、「as at 30.11.2026」等），到第一個價格為止。"""
    first = next((i for i, r in enumerate(rows) if _is_price(_cell(r, price_col))), 0)
    cut = 0
    for i, row in enumerate(rows[:first]):
        text = _cell(row, price_col)
        if text and not is_na(text) and len({str(c).strip() for c in row if str(c or "").strip()}) > 1:
            cut = i + 1
    return rows[cut:]


def _fold_bilingual(rows: list[list], names: dict[str, int]) -> list[list]:
    """英文列（有價格）+ 中文列（無價格）合成一列，名稱取中文。不是這種排法則原樣返回。"""
    f_col, s_col, p_col = names["fund_name"], names.get("scheme_name"), names["unit_price"]

    def is_pair(i: int) -> bool:
        return (i + 1 < len(rows) and bool(_cell(rows[i], p_col)) and not _cell(rows[i + 1], p_col)
                and bool(_cell(rows[i], f_col)) and not _CJK.search(_cell(rows[i], f_col))
                and bool(_CJK.search(_cell(rows[i + 1], f_col))))

    priced = [i for i, r in enumerate(rows) if _is_price(_cell(r, p_col))]
    pairs = [i for i in priced if is_pair(i)]
    if not pairs:
        return rows
    if len(pairs) != len(priced):
        bad = next(i for i in priced if i not in set(pairs))
        raise PriceTableError(f"中英雙列排法中有不成對的列：{_cell(rows[bad], f_col)!r}")
    out = []
    for i, row in enumerate(rows):
        if is_pair(i):
            merged = list(row)
            merged[f_col] = rows[i + 1][f_col]
            if s_col is not None:
                if _cell(row, s_col) and not _cell(rows[i + 1], s_col):
                    raise PriceTableError(f"計劃缺少中文名稱：{_cell(row, s_col)!r}")
                merged[s_col] = rows[i + 1][s_col]
            out.append(merged)
    return out


def _title_month(rows: list[list]) -> str | None:
    text = " ".join(str(c) for r in rows for c in r if c not in (None, ""))
    for pat in (r"\d{4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?",
                r"\d{1,2}[-/]\d{1,2}[-/]\d{4}", r"\d{4}-\d{2}-\d{2}",
                r"(?:\d{1,2}\s+)?[A-Z][a-z]{2,8}\s+\d{4}"):
        for m in re.finditer(pat, text):
            found = parse_month(re.sub(r"(?<=[\d年月日])\s+(?=[\d年月日])", "", m[0])) or parse_month(m[0])
            if found:
                return found
    return None


def _named_rows(rows, names, schemes, value_cols):
    """逐列產生 (計劃, 基金, 列)，補上合併儲存格留下的空白計劃名。"""
    scheme = None
    s_col, f_col = names.get("scheme_name"), names["fund_name"]

    for row in rows:
        fund = _cell(row, f_col)
        if _cell(row, s_col):
            scheme = _cell(row, s_col)
        has_value = any(_cell(row, j) for j in value_cols)
        texts = {str(c).strip() for c in row if str(c or "").strip()}
        if len(texts) <= 1:  # 計劃名稱自成一列，或橫跨整表的註腳
            if texts and name_key(next(iter(texts))) in schemes:
                scheme = next(iter(texts))
            continue
        if fund and scheme and has_value:
            yield scheme, fund, row


def _wide(rows, names, months, schemes) -> list[dict]:
    out = []
    for scheme, fund, row in _named_rows(rows, names, schemes, months):
        for j, month in months.items():
            price = parse_price(row[j]) if j < len(row) else None
            if price:
                out.append(dict(zip(HISTORY_COLUMNS, (scheme, fund, month, price))))
    return out


def _long(rows, names, title_month, schemes) -> list[dict]:
    out = []
    for scheme, fund, row in _named_rows(rows, names, schemes, [names["unit_price"]]):
        price = parse_price(row[names["unit_price"]])
        month = title_month
        if month is None:
            raw = row[names["price_date"]]
            month = parse_month(raw)
            if month is None:
                raise PriceTableError(f"不是月底日期：{raw!r}（{fund}）")
        if price:
            out.append(dict(zip(HISTORY_COLUMNS, (scheme, fund, month, price))))
    return out


def parse_price_file(data: bytes, filename: str, schemes: set[str] = frozenset()) -> list[dict]:
    head = data[:4096].lower()
    if b"<html" in head or b"<table" in head:  # 副檔名 .xls 但內容是 HTML 也走這裡
        tables = html_grids(_sniff_text(data))
    else:
        tables = tables_from_bytes(data, filename=filename)
    records = [r for t in tables for r in records_from_grid(t, schemes)]
    if not records:
        raise PriceTableError(f"{filename}：找不到月底價格表（需要成分基金欄與月份或價格欄）")
    return records


# ------------------------------------------------------------ 歷史檔

@dataclass
class ImportReport:
    matched_funds: int = 0
    added: int = 0
    revised: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    jumps: list[str] = field(default_factory=list)
    return_mismatch: list[str] = field(default_factory=list)
    return_checked: int = 0


History = dict[tuple[str, str], dict[str, str]]


def load_history(path: Path) -> History:
    history: History = {}
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                history.setdefault((r["scheme_name"], r["fund_name"]), {})[r["month"]] = r["unit_price"]
    return history


def save_history(history: History, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(HISTORY_COLUMNS)
        for (scheme, fund), prices in sorted(history.items()):
            for month, price in sorted(prices.items()):
                w.writerow([scheme, fund, month, price])


def merge(history: History, records: list[dict], funds: list[dict]) -> ImportReport:
    """把解析結果併入 history（就地修改）。只收錄能對上基金資訊表的基金。"""
    rep = ImportReport()
    index = {(name_key(f["scheme_name"]), name_key(f["fund_name"])): (f["scheme_name"], f["fund_name"])
             for f in funds}
    renamed = {name_key(old): name_key(new) for old, new in SCHEME_RENAMES.items()}
    incoming: History = {}
    unmatched: dict[str, None] = {}
    for r in records:
        scheme = name_key(r["scheme_name"])
        fund = index.get((renamed.get(scheme, scheme), name_key(r["fund_name"])))
        if fund is None:
            unmatched[f"{r['scheme_name']} / {r['fund_name']}"] = None
            continue
        prices = incoming.setdefault(fund, {})
        old = prices.get(r["month"])
        if old is not None and Decimal(old) != Decimal(r["unit_price"]):
            raise PriceTableError(f"同一批檔案有兩個不同價格：{fund} {r['month']} {old} / {r['unit_price']}")
        prices[r["month"]] = r["unit_price"]

    rep.unmatched = list(unmatched)
    rep.matched_funds = len(incoming)
    rep.missing = [f"{s} / {n}" for s, n in index.values() if (s, n) not in incoming]
    for fund, prices in incoming.items():
        kept = history.setdefault(fund, {})
        for month, price in prices.items():
            if month not in kept:
                rep.added += 1
            elif Decimal(kept[month]) != Decimal(price):
                rep.revised.append(f"{' / '.join(fund)} {month}：{kept[month]} -> {price}")
            kept[month] = price
        months = sorted(kept)
        for a, b in zip(months, months[1:]):
            change = float(Decimal(kept[b]) / Decimal(kept[a])) - 1
            if month_index(b) - month_index(a) == 1 and abs(change) > JUMP_LIMIT:
                rep.jumps.append(f"{' / '.join(fund)} {a} -> {b}：{change:+.1%}")
    return rep


def check_returns(history: History, funds: list[dict], as_of: str | None, rep: ImportReport,
                  tolerance: float = 1.0) -> None:
    """用平台公佈的一年期回報反向核對：價格若對錯基金，這裡會大面積不符。"""
    if not as_of or parse_month(as_of) is None:
        return
    end = as_of[:7]
    start = f"{int(end[:4]) - 1}{end[4:]}"
    for f in funds:
        prices = history.get((f["scheme_name"], f["fund_name"]), {})
        official = f.get("return_1y_annualised")
        if official is None or start not in prices or end not in prices:
            continue
        rep.return_checked += 1
        actual = (float(Decimal(prices[end]) / Decimal(prices[start])) - 1) * 100
        if abs(actual - official) > tolerance:
            rep.return_mismatch.append(
                f"{f['scheme_name']} / {f['fund_name']}：價格算出 {actual:+.2f}%，平台公佈 {official:+.2f}%")


def month_index(month: str) -> int:
    return int(month[:4]) * 12 + int(month[5:7]) - 1
