# 輪講（2026-12-16）使用物マニフェスト

発表「開示文書におけるサイバーリスク記述と事業影響の探索的分析」（スライド・予稿 `5557501-261216.pdf`）で
使った **実行スクリプト／指示書（プロンプト）／結果** の対応表。整理日 2026-12-20。
ここに載っていないものは `../old/form10k_sections/`（同じ相対パス）へ移動済み（→ `../old/README.md`）。

実行環境: `~/.local/venvs/css2026/bin/python`（08の報告系）、プロジェクト内 `.venv`（抽出・AY指標）。
共通設定: `config.yaml`、共通関数: `pipelines/common/common.py`。

## 0. 流れ（上流 → 発表の数値）

```
data/00_raw_10k (原本HTML) → 01_sections (Item 1/1A/1C 抽出) ─┬→ 02_evidence (Florackis辞書)  ─→ RQ1・RQ2(辞書)
                                                              ├→ 07_ay_metrics (文章特性)      ─→ RQ1(文章特性)・付録B
                                                              └→ 05_risk_impact/relation_extract (LLM) ─→ RQ1(1C)・RQ2(LLM)
8-K取得 (05_risk_impact/fetch_8k_*) → 08_incident_extension → RQ2・RQ3・付録C
```

## 1. 発表の項目 → 結果 → スクリプト → 指示書

| 発表（スライド） | 結果（場所） | 実行スクリプト | 指示書・設定 |
|---|---|---|---|
| RQ1 Item 1A/1C のサイバー関連文（S18, 3,922社 9.89→13.05文, 66.4%, 96.3%） | `results/florackis_direct/full_fy2022_2025/`（`florackis_direct_summary.csv` `report_by_fy_item.csv` ほか）、Sheet `project_disclosure_result` | `pipelines/02_evidence/run_florackis_direct_full.py`、`match_florackis_direct.py`、`append_florackis_matches_1a.py`、`write_florackis_direct_sheet.py` | 辞書 `reference/taxonomies/florackis/florackis_direct_v1.csv`（D01〜D06、付録A） |
| RQ1 文章特性（S18, 付録S28。開示量9.433→9.485 等） | `results/ay_metrics/fy2023_2025_v3/full/`（バランスパネル3,926社。スライドの数値）、`results/ay_metrics/ay_metrics.xlsx`（付録Bの図）。予稿本文の一部（定型性30.5%など）は `fy2023_2025_v2/full/` | `pipelines/07_ay_metrics/ay_metrics.py`（v3は `--panel --full`）、`ay_core.py`、`ay_text.py`、`summarize_by_year.py`。表示は `pipelines/08_incident_extension/report_ay_metrics.py`（v2を読む） | `pipelines/07_ay_metrics/ay_config.yaml`、`Codex_AY_Form10K_prompt.md`、`docs/ay_metrics_design_ja.md`、テスト `tests/test_ay_metrics_v2.py` |
| RQ1 Item 1C のLLM関係抽出（S19, 12,980書類・730件・5.62%） | `experiments/runs/risk_impact/relation_v1_full_1c/`（`results_for_paper.md` `paper_tables.csv` `filing_item.csv` `evidence.jsonl`） | `pipelines/05_risk_impact/relation_extract.py`（`relation_extract.yaml`） | **`prompts/05_risk_impact/system_prompt_relation_annotator_v1.md`**（run内 `system_prompt.txt` と sha256 一致）。モデル: `claude -p` / claude-sonnet-5-5 / effort medium |
| RQ2 インシデント企業162社の特定 | `results/incident_extension/incident_firm_linkage.csv`、`data/05_risk_impact/8k_*`（`8k_document_audit_sheet_20261203.csv` ほか） | `pipelines/05_risk_impact/fetch_8k_filings.py`、`fetch_8k_candidate_documents.py`（+ `test_fetch_8k_*.py`） | 8-K判定の目視監査（Sheet `8k_document_audit`） |
| RQ2 FY2017〜2021 の Item 1A 抽出・辞書照合 | `data/01_sections/fy2017_2021/`、`results/florackis_direct/ext_fy2017_2021/` | `pipelines/08_incident_extension/extract_and_match_1a.py`（原本は `data/00_raw_10k/`、抽出器は `pipelines/01_sections/extractor.py`） | 同上の辞書 |
| RQ2 差の差（S20, +0.79pt, 95%CI, プラセボ −0.04pt） | `results/incident_extension/did_units.csv` `did_summary.csv`、`results/appendix/appendix_output_2026120*.txt` のA | `pipelines/08_incident_extension/incident_did.py`、表示 `report_incident_tables.py`。対照企業の属性は `reference/us_panel.csv`（参照のみ） | `results/incident_extension/README.md`（定義・限界） |
| RQ2 LLM前後比較（S21, 159社, 発生済み +0.34件） | `experiments/runs/risk_impact/relation_v1_incident_treated/`、台帳 `results/incident_extension/llm_ledger_relation_v1_incident_treated.csv` | `pipelines/08_incident_extension/relation_ext.py`（`relation_extract.py` のラッパー）、表示 `report_llm_relation.py` | 同じ `system_prompt_relation_annotator_v1.md` |
| RQ3 重なり（S22, 43/97, McNemar, ρ=0.13） | `results/appendix/appendix_output_20261207.txt` のC、`results/appendix/incident_llm_rq3_per100sent_20261207.csv` | `pipelines/08_incident_extension/report_dict_vs_llm.py`、まとめ実行 `make_appendix_output.sh` | — |
| 事例（S23 Mueller Water / Tecogen） | 上記 `relation_v1_incident_treated/evidence.jsonl` の該当企業 | — | — |
| 抽出品質（分母の定義・除外） | `results/extraction_qa/fy2023_2025/project_disclosure_row.xlsx`、`data/01_sections/`（`index_*.csv`） | `pipelines/01_sections/`（`extract_sections.py` `extractor.py` `overrides.py` `apply_*` `build_firm_list.py` ほか）、`pipelines/validation/compare_old.py` `verify_overrides_vs_sec.py` | `pipelines/01_sections/boundary_overrides.yaml` `flag_overrides.yaml` `auditor_names.yaml` |
| 予稿本文・集計Sheet | `results/輪行：…261216.docx`、`results/project_disclosure_result.xlsx` | — | `DATA_MAP.md`（数値の正本ルール） |
| 参考資料 | `reference/securities2024_4q.pdf`（予稿[4]で引用したアサヒ有報） | — | — |

## 2. 発表で使わなかったもの

`../old/README.md` を参照（IT依存・事業プロセス(APQC)・Asahi分析・Codex試行・パイロット・旧版指標 ほか）。

## 3. 注意

- `report_dict_vs_llm.py` の表M2（アサヒ）は結果を `old/` へ移したため、結果が無い場合は省略して正常終了するようにした（12/20に3行追加）。RQ3の表（M1・M1b）は影響なし。アサヒ表も出したいときは `old/README.md` の「戻し方」。
- `ay_config.yaml` の `legacy_out_dir`（`results/ay_metrics/fy2023_2025`）と `report_ay_metrics.py` 以外の旧版参照は旧版CSVが `old/` にあるため、旧版との比較は動かない。v2/v3 の再計算には影響しない。
- 本文（予稿）は文章特性の一部がv2、スライドはv3の数値（定型性 30.5% / 31.0%）。差は DATA_MAP §3b を参照。
