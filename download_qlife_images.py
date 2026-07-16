#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
医薬情報QLifePro (https://meds.qlifepro.com/) の薬剤画像ダウンローダ

meds_list.txt に列挙した医薬品名を1件ずつサイトで検索し、詳細ページに移動して
薬剤（製剤・識別）画像を取得・保存する。

サイトはボット対策 (User-Agent 等での 403) を行っているため、実ブラウザを
自動操作する Playwright 版を既定にしている。requests だけで弾かれない環境なら
--engine requests でも動く。

使い方:
    pip install -r requirements.txt
    playwright install chromium          # engine=playwright の場合のみ
    python download_qlife_images.py

主なオプション:
    --list FILE          医薬品名リスト (default: meds_list.txt)
    --out DIR            保存先ディレクトリ (default: images)
    --engine {playwright,requests}   取得エンジン (default: playwright)
    --headful            ブラウザを画面表示 (デバッグ用, playwright のみ)
    --delay SEC          各リクエスト間の待機秒 (default: 2.0)
    --limit N            先頭 N 件だけ処理 (動作確認用)
    --overwrite          既存ファイルを上書き

出力:
    images/<連番>_<医薬品名>.<拡張子>   … 取得した画像
    download_report.csv                  … 入力名/一致名/詳細URL/画像URL/状態のログ

注意:
    検索URLの組み立て方 (SEARCH_URL) と詳細ページの画像抽出ロジック
    (extract_image_url) は、サイト構造が変わると調整が必要になる可能性がある。
    その2箇所には目印コメントを付けてある。
"""

import argparse
import csv
import re
import sys
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, urljoin

BASE = "https://meds.qlifepro.com"

# --- ここは必要に応じて調整 (検索URLの組み立て) --------------------------------
# {q} に URL エンコード済みキーワードが入る。サイト側の検索エンドポイントが
# 変わった場合はここを直す。フォールバックも用意してある。
SEARCH_URL_TEMPLATES = [
    BASE + "/search/{q}",
]
# ------------------------------------------------------------------------------

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 画像候補から除外する UI 部品らしき URL 断片
IMG_EXCLUDE = re.compile(
    r"(logo|icon|sprite|banner|/ad[s_/]|/ads/|sns|share|blank|spacer|noimage|"
    r"favicon|button|btn_|arrow|/common/|/assets/img/|profile|avatar)",
    re.IGNORECASE,
)
IMG_EXT = re.compile(r"\.(jpe?g|png|gif|webp)(\?|$)", re.IGNORECASE)


def nfkc(s: str) -> str:
    """全角/半角ゆらぎを吸収するための正規化 + 空白除去 + 小文字化。"""
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"\s+", "", s)
    return s.lower()


def sanitize_filename(name: str) -> str:
    name = name.replace("/", "／").replace("\\", "＼")
    name = re.sub(r'[:*?"<>|\r\n\t]', "_", name)
    return name.strip()[:120]


def ext_from_url(url: str, default: str = ".jpg") -> str:
    m = IMG_EXT.search(url)
    if not m:
        return default
    e = "." + m.group(1).lower()
    return ".jpg" if e == ".jpeg" else e


def choose_detail(candidates, target: str):
    """
    candidates: [(text, href), ...] 詳細ページへのリンク一覧。
    正規化した薬剤名が完全一致するものを最優先、なければ前方一致、
    それも無ければ先頭を返す。
    """
    tnorm = nfkc(target)
    scored = []
    for text, href in candidates:
        c = nfkc(text)
        if not c:
            continue
        if c == tnorm:
            score = 3
        elif c.startswith(tnorm) or tnorm.startswith(c):
            score = 2
        elif tnorm[:8] and tnorm[:8] in c:
            score = 1
        else:
            score = 0
        scored.append((score, len(c), text, href))
    if not scored:
        return None
    # スコア高い順、次いで名前が短い(=近い)順
    scored.sort(key=lambda x: (-x[0], x[1]))
    best = scored[0]
    return {"text": best[2], "href": best[3], "score": best[0]}


# =============================== Playwright ===================================
def run_playwright(meds, out_dir, delay, headful, overwrite):
    from playwright.sync_api import sync_playwright

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headful)
        context = browser.new_context(
            user_agent=USER_AGENT,
            locale="ja-JP",
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()

        for idx, name in enumerate(meds, start=1):
            rec = {
                "index": idx, "input_name": name, "matched_name": "",
                "detail_url": "", "image_url": "", "saved_path": "", "status": "",
            }
            try:
                detail = search_detail_pw(page, name, delay)
                if not detail:
                    rec["status"] = "not_found"
                    print(f"[{idx:3}/{len(meds)}] × 見つからず: {name}")
                else:
                    rec["matched_name"] = detail["text"]
                    rec["detail_url"] = detail["href"]
                    page.goto(detail["href"], wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(int(delay * 1000))

                    img_url = extract_image_url_pw(page)
                    if not img_url:
                        rec["status"] = "no_image"
                        print(f"[{idx:3}/{len(meds)}] △ 画像なし: {name} -> {detail['text']}")
                    else:
                        rec["image_url"] = img_url
                        dest = out_dir / f"{idx:03d}_{sanitize_filename(name)}{ext_from_url(img_url)}"
                        if dest.exists() and not overwrite:
                            rec["saved_path"] = str(dest)
                            rec["status"] = "skip_exists"
                            print(f"[{idx:3}/{len(meds)}] = 既存: {dest.name}")
                        else:
                            resp = context.request.get(img_url, headers={"Referer": detail["href"]})
                            if not resp.ok:
                                rec["status"] = f"img_http_{resp.status}"
                                print(f"[{idx:3}/{len(meds)}] × 画像取得失敗 {resp.status}: {name}")
                            else:
                                dest.write_bytes(resp.body())
                                rec["saved_path"] = str(dest)
                                rec["status"] = "ok"
                                print(f"[{idx:3}/{len(meds)}] ○ 保存: {dest.name}")
            except Exception as e:  # noqa: BLE001
                rec["status"] = f"error: {type(e).__name__}: {e}"
                print(f"[{idx:3}/{len(meds)}] ! エラー: {name}: {e}")
            finally:
                results.append(rec)
                time.sleep(delay)

        context.close()
        browser.close()
    return results


def search_detail_pw(page, name, delay):
    from playwright.sync_api import TimeoutError as PWTimeout

    sidebar_pattern = re.compile(r'^(\d{1,2}/\d{1,2}\s|\d+\s)')

    for tmpl in SEARCH_URL_TEMPLATES:
        url = tmpl.format(q=quote(name))
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except PWTimeout:
            continue

        # 検索結果はAjaxで後から描画されるため、サイドバー固定枠以外の
        # detailリンクが現れるまで少し待つ（最大8秒）
        try:
            page.wait_for_function(
                """() => {
                    const anchors = Array.from(document.querySelectorAll('a[href*="/detail/"]'));
                    return anchors.some(a => {
                        const t = a.textContent.trim();
                        return t && !/^\\d{1,2}\\/\\d{1,2}\\s/.test(t) && !/^\\d+\\s/.test(t);
                    });
                }""",
                timeout=8000,
            )
        except PWTimeout:
            pass
        page.wait_for_timeout(int(delay * 1000))

        anchors = page.eval_on_selector_all(
            'a[href*="/detail/"]',
            "els => els.map(e => [e.textContent.trim(), e.href])",
        )
        candidates = []
        for t, h in anchors:
            if "/detail/" not in h:
                continue
            if sidebar_pattern.match(t):
                continue  # よく見られている薬剤・最近改定された添付文書を除外
            candidates.append((t, h))

        if candidates:
            chosen = choose_detail(candidates, name)
            if chosen and chosen["score"] >= 1:
                return chosen
    return None

def extract_image_url_pw(page):
    """
    詳細ページから薬剤画像URLを推定して返す。
    1) og:image が製剤画像を指していれば採用
    2) ページ内 <img> のうち、UI部品を除外し、実表示面積が最大のものを採用
    --- サイト構造変更時はこのロジックを調整 ---
    """
    # 1) og:image
    try:
        og = page.get_attribute('meta[property="og:image"]', "content")
    except Exception:  # noqa: BLE001
        og = None
    if og and IMG_EXT.search(og) and not IMG_EXCLUDE.search(og):
        return urljoin(page.url, og)

    # 2) 面積最大の本文画像
    imgs = page.eval_on_selector_all(
        "img",
        """els => els.map(e => ({
            src: e.currentSrc || e.src,
            w: e.naturalWidth || e.width || 0,
            h: e.naturalHeight || e.height || 0
        }))""",
    )
    best = None
    for im in imgs:
        src = im.get("src") or ""
        if not src or not IMG_EXT.search(src) or IMG_EXCLUDE.search(src):
            continue
        area = (im.get("w") or 0) * (im.get("h") or 0)
        # 極端に小さいアイコン類は除外
        if (im.get("w") or 0) < 60 or (im.get("h") or 0) < 60:
            continue
        if best is None or area > best[0]:
            best = (area, src)
    if best:
        return urljoin(page.url, best[1])
    return None


# =============================== requests =====================================
def run_requests(meds, out_dir, delay, overwrite):
    import requests
    from bs4 import BeautifulSoup

    sess = requests.Session()
    sess.headers.update({
        "User-Agent": USER_AGENT,
        "Accept-Language": "ja,en-US;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    results = []

    def get(url):
        return sess.get(url, timeout=30)

    for idx, name in enumerate(meds, start=1):
        rec = {
            "index": idx, "input_name": name, "matched_name": "",
            "detail_url": "", "image_url": "", "saved_path": "", "status": "",
        }
        try:
            detail = search_detail_requests(get, name)
            if not detail:
                rec["status"] = "not_found"
                print(f"[{idx:3}/{len(meds)}] × 見つからず: {name}")
            else:
                rec["matched_name"] = detail["text"]
                rec["detail_url"] = detail["href"]
                r = get(detail["href"])
                if r.status_code != 200:
                    rec["status"] = f"detail_http_{r.status_code}"
                    print(f"[{idx:3}/{len(meds)}] × 詳細取得失敗 {r.status_code}: {name}")
                else:
                    img_url = extract_image_url_soup(
                        BeautifulSoup(r.text, "html.parser"), detail["href"])
                    if not img_url:
                        rec["status"] = "no_image"
                        print(f"[{idx:3}/{len(meds)}] △ 画像なし: {name}")
                    else:
                        rec["image_url"] = img_url
                        dest = out_dir / f"{idx:03d}_{sanitize_filename(name)}{ext_from_url(img_url)}"
                        if dest.exists() and not overwrite:
                            rec["saved_path"] = str(dest); rec["status"] = "skip_exists"
                            print(f"[{idx:3}/{len(meds)}] = 既存: {dest.name}")
                        else:
                            ir = sess.get(img_url, timeout=30, headers={"Referer": detail["href"]})
                            if ir.status_code != 200:
                                rec["status"] = f"img_http_{ir.status_code}"
                                print(f"[{idx:3}/{len(meds)}] × 画像取得失敗 {ir.status_code}: {name}")
                            else:
                                dest.write_bytes(ir.content)
                                rec["saved_path"] = str(dest); rec["status"] = "ok"
                                print(f"[{idx:3}/{len(meds)}] ○ 保存: {dest.name}")
        except Exception as e:  # noqa: BLE001
            rec["status"] = f"error: {type(e).__name__}: {e}"
            print(f"[{idx:3}/{len(meds)}] ! エラー: {name}: {e}")
        results.append(rec)
        time.sleep(delay)
    return results


def search_detail_requests(get, name):
    from bs4 import BeautifulSoup

    for tmpl in SEARCH_URL_TEMPLATES:
        url = tmpl.format(q=quote(name))
        try:
            r = get(url)
        except Exception:  # noqa: BLE001
            continue
        if r.status_code != 200:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        candidates = []
        for a in soup.select('a[href*="/detail/"]'):
            candidates.append((a.get_text(strip=True), urljoin(url, a.get("href"))))
        if candidates:
            chosen = choose_detail(candidates, name)
            if chosen:
                return chosen
    return None


def extract_image_url_soup(soup, page_url):
    og = soup.find("meta", property="og:image")
    if og and og.get("content"):
        c = og["content"]
        if IMG_EXT.search(c) and not IMG_EXCLUDE.search(c):
            return urljoin(page_url, c)
    # width/height 属性から面積の大きい img を選ぶ (naturalWidth は取れないため属性ベース)
    best = None
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or ""
        if not src or not IMG_EXT.search(src) or IMG_EXCLUDE.search(src):
            continue
        try:
            w = int(re.sub(r"\D", "", str(img.get("width") or "0")) or 0)
            h = int(re.sub(r"\D", "", str(img.get("height") or "0")) or 0)
        except ValueError:
            w = h = 0
        area = w * h
        if best is None or area > best[0]:
            best = (area, src)
    if best:
        return urljoin(page_url, best[1])
    return None


# ================================= main =======================================
def main():
    ap = argparse.ArgumentParser(description="QLifePro 薬剤画像ダウンローダ")
    ap.add_argument("--list", default="meds_list.txt")
    ap.add_argument("--out", default="images")
    ap.add_argument("--engine", choices=["playwright", "requests"], default="playwright")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--delay", type=float, default=2.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args()

    list_path = Path(args.list)
    if not list_path.exists():
        print(f"リストが見つかりません: {list_path}", file=sys.stderr)
        sys.exit(1)

    meds = [ln.strip() for ln in list_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if args.limit:
        meds = meds[: args.limit]
    if not meds:
        print("医薬品名が空です。", file=sys.stderr)
        sys.exit(1)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"対象 {len(meds)} 件 / エンジン={args.engine} / 保存先={out_dir}")

    if args.engine == "playwright":
        results = run_playwright(meds, out_dir, args.delay, args.headful, args.overwrite)
    else:
        results = run_requests(meds, out_dir, args.delay, args.overwrite)

    report = Path("download_report.csv")
    with report.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["index", "input_name", "matched_name", "detail_url",
                        "image_url", "saved_path", "status"],
        )
        w.writeheader()
        for r in results:
            w.writerow(r)

    ok = sum(1 for r in results if r["status"] == "ok")
    print(f"\n完了: 保存成功 {ok} / {len(results)} 件。レポート: {report}")


if __name__ == "__main__":
    main()
