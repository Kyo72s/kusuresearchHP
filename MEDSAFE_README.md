# Medsafe 医薬品分類検索スクリプト

`medsafe_classification_search.py` — Medsafe（NZ医薬品当局）の分類データベースを
検索し、指定成分がNZで Prescription / Restricted / Pharmacy Only / General Sale /
未収載 のどれに該当するかを `medsafe_results.csv` にまとめる。

## この環境で「実行」できなかった理由（重要）

このセッションの実行環境は**アウトバウンド通信が全面的にネットワークポリシーで遮断**
されている。egress プロキシが `www.medsafe.govt.nz` だけでなく `example.com` /
`google.com` を含む**全ホストへの CONNECT を 403（policy denial）で拒否**する。

確認結果:

```
www.medsafe.govt.nz:443  -> connect_rejected (gateway 403)
example.com:443          -> connect_rejected (gateway 403)
www.google.com:443       -> connect_rejected (gateway 403)
```

- `curl` / `urllib` 直接アクセス: すべて 403（プロキシのポリシー拒否）
- `WebFetch` ツール: 全URLで 403（`example.com` でも 403）
- `WebSearch` ツールのみ稼働するが、これは検索結果スニペットを返すだけで、
  分類DBのフォーム送信結果ページの取得はできない。

したがって**このセッション内では実データの検索を実行できない**。タスクの
「サイト構造が想定と違って自動化が難しい場合は無理にこじ開けない」方針に従い、
ポリシー遮断を迂回する試み（TLS検証無効化・別経路）は行っていない。
虚偽の分類結果を書いた CSV は生成していない（未検証データを事実として残さないため）。

**ネットワークが到達可能な環境（手元のPC等）で `python3 medsafe_classification_search.py`
を実行すれば、そのまま完結して `medsafe_results.csv` を生成する。**

## スクリプトの設計（タスク仕様への対応）

| 要件 | 対応 |
|---|---|
| フォームの送信先/パラメータ名を実ページから読む（推測禁止） | `discover_form()` が `classintro.asp` の `<form>` を `HTMLParser` で解析し、action / method / 全 input・select 名を実行時に取得。パラメータ名は一切ハードコードしない |
| 成分名（英名）で検索 | `INGREDIENTS` リスト |
| 塩の形でヒットしなければ基本名で再検索 | `base_name()` が末尾の塩語（sodium, hydrochloride, citrate 等）を除去。`search_with_fallback()` が塩形→基本名の順に試行 |
| リクエスト間隔3秒以上 | `DELAY_SECONDS = 3.5`、各リクエスト後に `polite_sleep()` |
| ブラウザ相当 User-Agent | Chrome 相当の UA |
| 直列実行・並列禁止 | 単一ループ、逐次 |
| 結果から 成分名/分類/条件 を抽出、ヒットなしは未収載 | `parse_results()` が見出し行から Classification / Conditions 列を特定して抽出 |
| CSV（検索語, ヒット名称, 分類, 条件全文, 判定メモ） | `medsafe_results.csv`（UTF-8 BOM付き=Excel対応） |
| 判定メモのルール | `classify_memo()`：Prescription→「NZ医師の承認必要」、Restricted/Pharmacy/General→「制限なく輸入可」、未収載→「未収載（当局照会対象）」 |
| Esflurbiprofen 未収載なら Flurbiprofen 併記 | `ALIAS_FALLBACKS` |
| Isopropylantipyrine 未収載なら Propyphenazone | `ALIAS_FALLBACKS` |
| Allylisopropylacetylurea 未収載なら Apronal | `ALIAS_FALLBACKS` |
| Melatonin を参考検索し Ramelteon 行のメモに付記 | `REFERENCE_FOR` |

各検索の生 HTML は `raw_html/` に保存され、抽出ロジックの妥当性を手動で確認できる。

### オフライン検証済みの部分

ネットワークに依存しないロジックは本環境で単体テスト済み（合格）:
- `base_name()` の塩語除去（Loxoprofen sodium→Loxoprofen 等）
- `discover_form()` がフォームから action/method/フィールド名を正しく抽出
- `parse_results()` が結果表から成分/分類/条件を抽出し、memo を正しく分類

未検証なのは**実際の Medsafe ページHTML構造に対する適合**のみ（ネットワーク遮断のため）。
実行時に `search_field` が特定できない、または結果表の列見出しが想定と異なる場合は、
標準エラーに警告を出し、`raw_html/` の保存HTMLを見て `parse_results()` /
`build_request()` の列・フィールド対応を微調整すれば良い。

## 手動検索の手順（自動化が使えない場合）

1. ブラウザで https://www.medsafe.govt.nz/profs/class/classintro.asp を開く。
2. 検索ボックスに**成分名（英名）**を入力して検索
   （商品名ではなく成分名で引くのがこのDBのルール）。
3. ヒットしなければ**塩を外した基本名**で再検索
   （例: `Loxoprofen sodium` → `Loxoprofen`）。
4. 結果表の **Classification** 列を読む:
   - `Prescription` を含む → NZでは処方薬（NZ医師の承認が必要）
   - `Restricted medicine` / `Pharmacy Only` / `General sale` → 処方箋不要
   - 表に出てこない → 未収載（当局照会対象）
5. 追加ルール:
   - `Esflurbiprofen` が未収載 → `Flurbiprofen`（親物質）でも検索
   - `Isopropylantipyrine` が未収載 → `Propyphenazone`（別名）でも検索
   - `Allylisopropylacetylurea` が未収載 → `Apronal`（別名）でも検索
   - `Melatonin` も引き、`Ramelteon` の参考として併記

## 実行方法

```bash
python3 medsafe_classification_search.py
```

標準ライブラリのみで動作（追加インストール不要）。
出力: `medsafe_results.csv` と端末の要約表、`raw_html/` に各検索の生HTML。
