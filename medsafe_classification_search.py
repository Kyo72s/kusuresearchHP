#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Medsafe（ニュージーランド医薬品当局）医薬品分類データベース検索スクリプト
=====================================================================

目的:
    日本の薬局が扱う医薬品成分が、NZで「Prescription（処方薬）」に分類されるか、
    それ以外（Restricted / Pharmacy Only / General Sale）か、未収載かを調べ、
    medsafe_results.csv と端末表示にまとめる。

設計方針（タスク仕様に忠実）:
  1. まず classintro.asp を取得し、検索フォームの action / method / パラメータ名を
     「実ページの <form> 要素から読み取る」。パラメータ名は一切ハードコードしない
     （このスクリプトは実行時にフォームを解析して送信先を決定する）。
  2. 成分名（英名）で1件ずつ検索。塩の形でヒットしなければ基本名で再検索。
     - リクエスト間隔は 3 秒以上（DELAY_SECONDS）
     - ブラウザ相当の User-Agent
     - 直列実行（並列禁止）
  3. 結果ページから「成分名・分類・条件」を抽出。ヒットなしは「未収載」。
  4. medsafe_results.csv に保存し、端末に要約表を表示。
     判定メモ:
       分類に Prescription を含む            -> 「NZ医師の承認必要」
       Restricted / Pharmacy / General を含む -> 「制限なく輸入可」
       未収載                                -> 「未収載（当局照会対象）」

依存: Python 3 標準ライブラリのみ（urllib, html.parser, csv）。
     追加インストール不要。requests 等は使わない。

注意:
     生成した各検索の生 HTML は raw_html/ に保存する（手動確認・抽出ロジック検証用）。
     フォーム構造が想定と違う場合はスクリプトが警告を出して止まる箇所を明示する。
"""

import csv
import gzip
import io
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser

# --------------------------------------------------------------------------
# 設定
# --------------------------------------------------------------------------
INTRO_URL = "https://www.medsafe.govt.nz/profs/class/classintro.asp"
DELAY_SECONDS = 3.5  # 政府サイトへの礼儀。3秒以上。
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
OUTPUT_CSV = "medsafe_results.csv"
RAW_DIR = "raw_html"
REQUEST_TIMEOUT = 30

# 塩の形として基本名へ落とすときに除去する語（末尾）。
SALT_SUFFIXES = [
    "hydrochloride", "hydrobromide", "hydroiodide",
    "sodium", "potassium", "calcium", "magnesium",
    "citrate", "besilate", "besylate", "phosphate", "chloride",
    "carbamate", "sulfate", "sulphate", "maleate", "tartrate",
    "mesilate", "mesylate", "acetate", "succinate", "fumarate",
    "nitrate", "bromide", "iodide", "lactate", "gluconate",
    "dihydrate", "monohydrate", "anhydrous",
]

# 検索対象の成分リスト（検索語）。
INGREDIENTS = [
    "Loxoprofen sodium",
    "Ambroxol hydrochloride",
    "Carbocisteine",
    "Rebamipide",
    "Mosapride citrate",
    "Polaprezinc",
    "Bepotastine besilate",
    "Epinastine hydrochloride",
    "Olopatadine hydrochloride",
    "Dimemorfan phosphate",
    "Difenidol hydrochloride",
    "Chlorphenesin carbamate",
    "Lornoxicam",
    "Carpronium chloride",
    "Cepharanthine",
    "Luliconazole",
    "Vidarabine",
    "Pirenoxine",
    "Esflurbiprofen",
    "Isopropylantipyrine",
    "Allylisopropylacetylurea",
    "Ramelteon",
]

# 「未収載なら別名でも検索」ルール（同一/親物質の別名）。
# key が未収載なら value の各語で追加検索し、結果を併記する。
ALIAS_FALLBACKS = {
    "Esflurbiprofen": ["Flurbiprofen"],       # 異性体の親物質
    "Isopropylantipyrine": ["Propyphenazone"],  # 同一物質の別名
    "Allylisopropylacetylurea": ["Apronal"],    # 同一物質の別名
}

# 参考検索（判定メモに参考情報として付記する対象）。
# key の行のメモに、value を検索した結果を参考として書き添える。
REFERENCE_FOR = {
    "Ramelteon": "Melatonin",
}


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
def http_get(url):
    return _http(url, data=None)


def http_post(url, data_bytes):
    return _http(url, data=data_bytes)


def _http(url, data):
    req = urllib.request.Request(url, data=data)
    req.add_header("User-Agent", USER_AGENT)
    req.add_header("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
    req.add_header("Accept-Language", "en-US,en;q=0.9")
    req.add_header("Accept-Encoding", "gzip, identity")
    if data is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            return raw.decode(charset, errors="replace")
        except LookupError:
            return raw.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------
# フォーム解析（パラメータ名は実ページから読み取る）
# --------------------------------------------------------------------------
class FormParser(HTMLParser):
    """最初に見つかった <form> の action / method / 入力フィールドを収集する。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_form = False
        self.done = False
        self.method = "get"
        self.action = ""
        # fields: list of dict(name, type, value)
        self.fields = []
        self._cur_select = None  # (name) while inside a <select>

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        a = dict(attrs)
        if tag == "form" and not self.in_form:
            self.in_form = True
            self.method = (a.get("method") or "get").lower()
            self.action = a.get("action") or ""
        elif self.in_form and tag == "input":
            name = a.get("name")
            if name:
                self.fields.append({
                    "name": name,
                    "type": (a.get("type") or "text").lower(),
                    "value": a.get("value", ""),
                })
        elif self.in_form and tag == "select":
            name = a.get("name")
            if name:
                self._cur_select = name
                self.fields.append({"name": name, "type": "select", "value": ""})
        elif self.in_form and tag == "option" and self._cur_select:
            # 最初の option を既定値として採用（selected があればそれを優先）
            for f in self.fields:
                if f["name"] == self._cur_select and f["type"] == "select":
                    if "selected" in a and not f.get("_locked"):
                        f["value"] = a.get("value", "")
                        f["_locked"] = True
                    elif not f["value"] and not f.get("_locked"):
                        f["value"] = a.get("value", "")

    def handle_endtag(self, tag):
        if self.done:
            return
        if tag == "select":
            self._cur_select = None
        elif tag == "form" and self.in_form:
            self.in_form = False
            self.done = True


def discover_form(intro_html, base_url):
    p = FormParser()
    p.feed(intro_html)
    if not p.fields:
        raise RuntimeError(
            "検索フォームの入力フィールドを classintro.asp から検出できませんでした。"
            "サイト構造が変わった可能性があります。手動確認が必要です。"
        )
    action_url = urllib.parse.urljoin(base_url, p.action) if p.action else base_url

    # 検索語を入れるテキスト入力を推定（type=text/search の最初のもの）。
    text_fields = [f for f in p.fields
                   if f["type"] in ("text", "search") and not f["name"].lower().startswith("__")]
    search_field = text_fields[0]["name"] if text_fields else None

    return {
        "method": p.method,
        "action": action_url,
        "fields": p.fields,
        "search_field": search_field,
    }


# --------------------------------------------------------------------------
# 結果ページ解析
# --------------------------------------------------------------------------
class TableParser(HTMLParser):
    """ページ内の全 <table> を行×セルの2次元配列として抽出する。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self._table = None
        self._row = None
        self._cell = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            text = re.sub(r"\s+", " ", "".join(self._cell)).strip()
            self._row.append(text)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(c for c in self._row):
                self._table.append(self._row)
            self._row = None
        elif tag == "table":
            if self._depth == 1 and self._table is not None:
                self.tables.append(self._table)
                self._table = None
            self._depth = max(0, self._depth - 1)


def parse_results(html):
    """
    結果ページから (ingredient, classification, conditions) の行リストを返す。
    抽出できなければ空リスト（=未収載）。
    列の見出しから Classification / Conditions 列を特定する。特定できない場合は
    位置ベースにフォールバック。
    """
    tp = TableParser()
    tp.feed(html)

    rows_out = []
    for table in tp.tables:
        if len(table) < 2:
            continue
        header = [h.lower() for h in table[0]]

        def find_col(*keys):
            for i, h in enumerate(header):
                if any(k in h for k in keys):
                    return i
            return None

        ci_ing = find_col("ingredient", "medicine", "name", "substance")
        ci_cls = find_col("classification", "class", "schedule")
        ci_cond = find_col("condition", "note", "detail")

        # 分類列が見つかる表だけを結果表とみなす。
        if ci_cls is None:
            continue

        for row in table[1:]:
            if len(row) <= ci_cls:
                continue
            ingredient = row[ci_ing] if ci_ing is not None and ci_ing < len(row) else row[0]
            classification = row[ci_cls]
            conditions = ""
            if ci_cond is not None and ci_cond < len(row):
                conditions = row[ci_cond]
            else:
                # 条件列見出しが無い場合、分類列より後ろを条件として連結。
                extra = row[ci_cls + 1:]
                conditions = " | ".join(x for x in extra if x)
            if classification.strip():
                rows_out.append({
                    "ingredient": ingredient.strip(),
                    "classification": classification.strip(),
                    "conditions": conditions.strip(),
                })
    return rows_out


# --------------------------------------------------------------------------
# 検索実行
# --------------------------------------------------------------------------
def base_name(term):
    """塩の形から基本名を作る。末尾の塩語を除去。変化なければ None。"""
    words = term.split()
    changed = False
    while words and words[-1].lower() in SALT_SUFFIXES:
        words.pop()
        changed = True
    base = " ".join(words)
    if changed and base and base.lower() != term.lower():
        return base
    return None


def build_request(form, term):
    """discover_form の結果と検索語から、送信URL/メソッド/ボディを組む。"""
    data = {}
    for f in form["fields"]:
        t = f["type"]
        if t in ("submit", "button", "image", "reset"):
            # submit ボタンも name があれば送る（ASP は往々にして必要）。
            if f["name"]:
                data[f["name"]] = f["value"] or "Search"
            continue
        if t in ("checkbox", "radio"):
            # 既定では送らない（チェックされている値だけ value にある想定は難しいので保留）。
            if f.get("value"):
                data[f["name"]] = f["value"]
            continue
        data[f["name"]] = f["value"]

    # 検索語をテキストフィールドに設定。
    if form["search_field"]:
        data[form["search_field"]] = term
    else:
        # テキスト入力が特定できない場合、名前に 'name'/'ingredient'/'search' を含む最初のフィールドへ。
        for f in form["fields"]:
            if re.search(r"name|ingredient|search|substance|medicine", f["name"], re.I):
                data[f["name"]] = term
                break

    return data


def do_search(form, term, tag):
    """1回の検索を実行し、結果行リストと生HTMLを返す。"""
    data = build_request(form, term)
    encoded = urllib.parse.urlencode(data)
    if form["method"] == "post":
        html = http_post(form["action"], encoded.encode("utf-8"))
    else:
        sep = "&" if ("?" in form["action"]) else "?"
        html = http_get(form["action"] + sep + encoded)

    # 生HTMLを保存（手動確認用）。
    os.makedirs(RAW_DIR, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9]+", "_", f"{tag}_{term}").strip("_")
    with open(os.path.join(RAW_DIR, safe + ".html"), "w", encoding="utf-8") as fh:
        fh.write(html)

    return parse_results(html)


def classify_memo(classification):
    c = classification.lower()
    if "prescription" in c:
        return "NZ医師の承認必要"
    if any(k in c for k in ("restricted", "pharmacy", "general")):
        return "制限なく輸入可"
    return ""  # 判定不能（呼び出し側で扱う）


def search_with_fallback(form, search_term):
    """
    塩形 -> 基本名 の順で検索。最初にヒットした結果を返す。
    戻り値: (hit_rows, used_term)  ヒットなしなら ([], search_term)
    """
    tried = [search_term]
    bn = base_name(search_term)
    if bn:
        tried.append(bn)

    for i, term in enumerate(tried):
        rows = do_search(form, term, tag=f"q{i}")
        polite_sleep()
        if rows:
            return rows, term
    return [], search_term


_last_request_time = [0.0]


def polite_sleep():
    time.sleep(DELAY_SECONDS)


# --------------------------------------------------------------------------
# メイン
# --------------------------------------------------------------------------
def main():
    print("Medsafe 分類データベース検索を開始します。")
    print(f"1) フォーム解析: {INTRO_URL}")
    try:
        intro_html = http_get(INTRO_URL)
    except Exception as e:
        print(f"[致命的] classintro.asp を取得できません: {e}", file=sys.stderr)
        print("  ネットワーク到達性を確認してください。手動検索手順はREADME参照。", file=sys.stderr)
        sys.exit(2)

    form = discover_form(intro_html, INTRO_URL)
    print(f"   method = {form['method'].upper()}")
    print(f"   action = {form['action']}")
    print(f"   検索フィールド名 = {form['search_field']}")
    print(f"   全フィールド = {[f['name'] for f in form['fields']]}")
    if not form["search_field"]:
        print("[警告] テキスト検索フィールドを自動特定できませんでした。"
              "上記フィールド一覧を確認し、build_request() の分岐で対応してください。",
              file=sys.stderr)
    polite_sleep()

    results = []  # CSV 行

    def record(search_term, rows, note_extra=""):
        if rows:
            for r in rows:
                memo = classify_memo(r["classification"])
                if not memo:
                    memo = f"分類要確認（{r['classification']}）"
                if note_extra:
                    memo = f"{memo} / {note_extra}"
                results.append({
                    "検索語": search_term,
                    "実際にヒットした名称": r["ingredient"],
                    "分類": r["classification"],
                    "条件全文": r["conditions"],
                    "判定メモ": memo,
                })
        else:
            memo = "未収載（当局照会対象）"
            if note_extra:
                memo = f"{memo} / {note_extra}"
            results.append({
                "検索語": search_term,
                "実際にヒットした名称": "",
                "分類": "未収載",
                "条件全文": "",
                "判定メモ": memo,
            })

    print("\n2) 成分検索を開始（直列・3.5秒間隔）")
    for idx, ingredient in enumerate(INGREDIENTS, 1):
        print(f"  [{idx}/{len(INGREDIENTS)}] {ingredient} を検索中...")
        rows, used_term = search_with_fallback(form, ingredient)

        note_extra = ""
        if used_term.lower() != ingredient.lower() and rows:
            note_extra = f"基本名『{used_term}』でヒット"

        # 参考検索（例: Ramelteon に対する Melatonin）
        if ingredient in REFERENCE_FOR:
            ref_term = REFERENCE_FOR[ingredient]
            print(f"      参考検索: {ref_term}")
            ref_rows, _ = search_with_fallback(form, ref_term)
            if ref_rows:
                ref_cls = "; ".join(sorted({r["classification"] for r in ref_rows}))
                note_extra = (note_extra + " / " if note_extra else "") + \
                    f"参考:{ref_term}={ref_cls}"
            else:
                note_extra = (note_extra + " / " if note_extra else "") + \
                    f"参考:{ref_term}=未収載"

        # 未収載なら別名フォールバック検索
        if not rows and ingredient in ALIAS_FALLBACKS:
            for alias in ALIAS_FALLBACKS[ingredient]:
                print(f"      未収載のため別名検索: {alias}")
                a_rows, a_used = search_with_fallback(form, alias)
                if a_rows:
                    # 別名でヒット -> 別名の行として併記
                    record(f"{ingredient} → {alias}", a_rows,
                           note_extra=f"別名『{alias}』で判定")
                    rows = a_rows  # 元行は未収載として下でも記録
                    record(ingredient, [], note_extra=f"別名『{alias}』参照")
                    break
            else:
                record(ingredient, [], note_extra=note_extra)
            continue

        record(ingredient, rows, note_extra=note_extra)

    # ----------------------------------------------------------------------
    # CSV 出力
    # ----------------------------------------------------------------------
    fieldnames = ["検索語", "実際にヒットした名称", "分類", "条件全文", "判定メモ"]
    with open(OUTPUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        for row in results:
            w.writerow(row)
    print(f"\n3) 結果を {OUTPUT_CSV} に保存しました（{len(results)}行）。")
    print(f"   生HTMLは {RAW_DIR}/ に保存済み（抽出確認用）。")

    # ----------------------------------------------------------------------
    # 端末要約表
    # ----------------------------------------------------------------------
    print("\n===== 要約 =====")
    _print_table(results, fieldnames)


def _print_table(rows, fieldnames):
    # 列幅を計算（全角を2幅で概算）
    def width(s):
        return sum(2 if ord(ch) > 0x2E7F else 1 for ch in s)

    def pad(s, w):
        return s + " " * max(0, w - width(s))

    # 表示は主要3列に絞る（成分/分類/判定メモ）+ 検索語
    cols = ["検索語", "実際にヒットした名称", "分類", "判定メモ"]
    widths = {c: width(c) for c in cols}
    for r in rows:
        for c in cols:
            v = str(r.get(c, ""))
            v = v if len(v) <= 40 else v[:37] + "..."
            widths[c] = max(widths[c], width(v))

    line = " | ".join(pad(c, widths[c]) for c in cols)
    print(line)
    print("-" * width(line))
    for r in rows:
        cells = []
        for c in cols:
            v = str(r.get(c, ""))
            v = v if len(v) <= 40 else v[:37] + "..."
            cells.append(pad(v, widths[c]))
        print(" | ".join(cells))


if __name__ == "__main__":
    main()
