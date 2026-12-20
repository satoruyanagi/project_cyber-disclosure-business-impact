#!/bin/sh
# 付録用の統計出力を1つのテキストにまとめる（端末にも出す）。使い方: sh pipelines/08_incident_extension/make_appendix_output.sh
cd "$(dirname "$0")/../.." || exit 1
PY=~/.local/venvs/css2026/bin/python
OUT=results/appendix/appendix_output_$(date +%Y%m%d).txt
{
  echo "付録 統計出力  生成: $(date '+%F %T')"
  echo "##### A. インシデント前後の差の差（Florackis直接記述）"
  $PY pipelines/08_incident_extension/report_incident_tables.py
  echo
  echo "##### B. インシデント前後のLLM関係抽出（処理企業162社のうち前後とも処理完了の159社、対照企業なし）"
  $PY pipelines/08_incident_extension/report_llm_relation.py --run-name relation_v1_incident_treated
  echo
  echo "##### C. 辞書とLLM（事業影響）の比較（米国・アサヒ）"
  $PY pipelines/08_incident_extension/report_dict_vs_llm.py
  echo
  echo "##### D. Item 1A 本文全体のテキスト特性（AYの考え方を引き継いだ指標）"
  $PY pipelines/08_incident_extension/report_ay_metrics.py
} 2>&1 | tee "$OUT"
echo "保存: $OUT"
