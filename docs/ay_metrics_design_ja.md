# Aikawa & Yoshida（2026）英語Form 10-K指標 v2

実装の正本は `pipelines/07_ay_metrics/Codex_AY_Form10K_prompt.md`、設定は
`pipelines/07_ay_metrics/ay_config.yaml` である。旧版のCSVとNERキャッシュは変更せず、
v2を `results/ay_metrics/fy2023_2025_v2/` に出力する。

## 指標

| 列 | 定義 | 解釈 |
|---|---|---|
| `volume_log_words` | `ln(1 + Item 1Aの語数)` | 高いほど長い |
| `specificity` | 採用NERラベルの延べトークン数 ÷ 内容語数 | 高いほど具体的 |
| `flesch_reading_ease` | 標準Flesch式 | 高いほど読みやすい |
| `boilerplate_4gram_75pct` | 同年度の適格企業75%以上に出る4-gramを含む文の語数比率 | 高いほど定型的 |
| `stickiness` | 前年との文対応の最小編集費用を両年文字数で正規化 | 高いほど前年に類似 |
| `relevance_item1_business_global_tfidf` | Item 1AとItem 1の共通TF-IDF空間でのコサイン類似度 | 高いほど語彙的に関連 |

RelevanceはItem 7ではなく、Astra確定仕様に従いItem 1（Business）との英語調整値である。
TF-IDFは選択された全年度のItem 1AとItem 1を合わせて一度だけfitする。

## 共通前処理

1. CRLFとCRをLFへ統一する。
2. 英単語を分断する行末ハイフンを復元する。
3. 通常のハードラップを空白で結合する。
4. 空行、見出し、箇条書きの境界を維持する。
5. `U.S.`、`Inc.`、`No.`、`e.g.`、`i.e.`等を保護してspaCy sentencizerを適用する。

見出しは文対応とBoilerplateには残すが、Flesch Reading Easeから除外する。URLとメールは
可読性の語数から除外する。数字と大文字略語は1語1音節、ハイフン複合語は1語として各要素の
音節を合算する。通常語はtextstat 0.7.13とCMU Pronouncing Dictionaryで数え、辞書未登録語だけ
textstat内のPyphen規則へフォールバックする。manifestにはCMUdict本体のSHA-256も記録する。

## Specificity

内容語は `NOUN`、`PROPN`、`VERB`、`ADJ`、`ADV`。採用ラベルは設定ファイルに固定する。
分子には内容語でないDATEやMONEY等も含むため、`specificity`は理論上1を超え得る。値は
クリップしない。分子、分母、内容語に属する固有表現数、カテゴリー別件数も保存する。

キャッシュは以下がすべて一致するときだけ再利用する。

- accession番号
- 本文SHA-256
- Specificity設定SHA-256
- spaCyモデル名
- spaCyバージョン
- スクリプトバージョン

破損JSONL行は警告して無視し、それ以前の有効行を回収する。

## Stickiness

当年文と前年文に加えて、追加・削除を表すダミー行列を作り、Hungarian法で全体の最小費用を
求める。編集は文字単位Levenshtein距離、追加・削除は該当文の文字数を費用とする。文順だけの
変更は完全一致対応になるため1である。監査用に完全一致数、編集対応数、追加・削除数と各費用を
同じCSVへ保存する。

## 欠測

- 抽出失敗、本文欠落、正規化後の空白除外文字数が2,000未満、解決不能な重複は`eligible=0`。
- 前年欠測はStickinessだけ欠測。
- Item 1欠測またはTF-IDFゼロベクトルはRelevanceだけ欠測。
- 除外行も企業年度CSVに残し、`exclusion_reason`を保存する。

## 実行

```bash
source .venv/bin/activate
python -m nltk.downloader -d .venv/nltk_data cmudict
python -m pytest -q -p no:cacheprovider tests/test_ay_metrics_v2.py
PYTHONPYCACHEPREFIX=/tmp/ay_pycache python -m py_compile \
  pipelines/07_ay_metrics/ay_metrics.py \
  pipelines/07_ay_metrics/ay_core.py \
  pipelines/07_ay_metrics/ay_text.py
python pipelines/07_ay_metrics/ay_metrics.py --pilot --force
```

`--pilot`は設定済み5社・FY2023～FY2025だけを処理する。Boilerplate辞書とTF-IDFは試験企業だけで
学習されるため、manifestの`research_usable`はfalseである。全件実行は試験結果に対するユーザーの
了承後に限り、次を使用する。

```bash
python pipelines/07_ay_metrics/ay_metrics.py --full
```

`--force`はv2最終成果物を再生成し、有効なNERキャッシュを再利用する。`--force-specificity`はNERを
再計算し、`--no-cache`はNERキャッシュを読み書きしない。
