# QLifePro 薬剤画像ダウンローダ

[医薬情報QLifePro](https://meds.qlifepro.com/) から、指定した医薬品の薬剤（製剤・識別）画像を
一括で取得・保存するツールです。`meds_list.txt` の医薬品名を1件ずつ検索し、詳細ページの
薬剤画像を `images/` に保存します。

## なぜ手元での実行が必要か

この一括取得は **サイトへ実際にアクセスできる環境で実行する必要があります。**
本リポジトリを生成した Claude Code の実行環境では、組織のネットワークポリシーにより
`meds.qlifepro.com`（および画像配信ホスト）への外部通信が遮断されており、画像を直接
ダウンロードできませんでした。そのため「実行可能なスクリプト一式」として用意しています。
ネットワーク制限のないご自身のPC等で下記手順を実行してください。

## セットアップ

```bash
pip install -r requirements.txt
playwright install chromium      # engine=playwright（既定）を使う場合
```

## 実行

```bash
# 既定: 実ブラウザ(Playwright)で取得。ボット対策サイトに強く、推奨。
python download_qlife_images.py

# まず数件だけ動作確認したいとき
python download_qlife_images.py --limit 3 --headful

# requests だけで弾かれない環境なら軽量版でも可
python download_qlife_images.py --engine requests
```

### 主なオプション

| オプション | 説明 | 既定 |
|---|---|---|
| `--list FILE` | 医薬品名リスト（1行1件） | `meds_list.txt` |
| `--out DIR` | 画像の保存先 | `images` |
| `--engine {playwright,requests}` | 取得エンジン | `playwright` |
| `--headful` | ブラウザ画面を表示（デバッグ用、playwrightのみ） | 非表示 |
| `--delay SEC` | 各アクセス間の待機秒（サイトに配慮） | `2.0` |
| `--limit N` | 先頭 N 件だけ処理 | 0（全件） |
| `--overwrite` | 既存ファイルを上書き | しない |

## 出力

- `images/<連番>_<医薬品名>.<拡張子>` … 取得できた薬剤画像
- `download_report.csv` … 入力名 / 一致した薬剤名 / 詳細ページURL / 画像URL / 状態のログ

`status` 列の意味:

| status | 意味 |
|---|---|
| `ok` | 保存成功 |
| `not_found` | 検索で詳細ページが見つからない |
| `no_image` | 詳細ページに薬剤画像を検出できない |
| `skip_exists` | 既存ファイルがあるためスキップ |
| `img_http_xxx` / `detail_http_xxx` | HTTPエラー |
| `error: ...` | 例外発生 |

実行後は `download_report.csv` を開き、`ok` 以外の行（特に `not_found` /
`no_image`）を確認してください。ジェネリックは同名の別規格が多いため、
`matched_name` が意図した製品と一致しているかの目視確認を推奨します。

## 仕組み

各医薬品名について:

1. サイト内検索でヒットした `/detail/<コード>/...` へのリンクを収集
2. 名前を NFKC 正規化（全角/半角のゆらぎを吸収）して最も一致するものを選択
3. 詳細ページへ移動し、`og:image` もしくは本文中で最も大きい画像を薬剤画像として抽出
4. 画像を保存し、結果を CSV に記録

## サイト構造が変わったら

`download_qlife_images.py` の次の2箇所を調整してください（コードに目印コメントあり）:

- `SEARCH_URL_TEMPLATES` … 検索エンドポイントの組み立て方
- `extract_image_url_pw` / `extract_image_url_soup` … 詳細ページからの画像抽出ロジック

## 注意

- サイトへの負荷を避けるため `--delay` は 2 秒以上を推奨します。
- 取得した画像の利用は QLifePro および各権利者の利用規約に従ってください。
