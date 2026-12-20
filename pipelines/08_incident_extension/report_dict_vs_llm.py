"""辞書（Florackis直接記述）の増加と、LLM（事業影響の記述）の増加が一致するかを、企業単位・文単位で検定して端末に出す。
使い方: ~/.local/venvs/css2026/bin/python pipelines/08_incident_extension/report_dict_vs_llm.py
A. 米国162社（LLM完了159社）: 同じ企業の前後で、辞書の割合の増加と、LLMの事業影響件数の増加を比べる（対応あり）。
B. アサヒ: 文単位のFisher正確検定（FY2024 vs FY2025）。辞書とLLMのそれぞれ。
"""
import csv, sys
from collections import defaultdict
from pathlib import Path
import numpy as np
from scipy import stats
PKG = Path(__file__).resolve().parents[2]
run = PKG / "experiments/runs/risk_impact/relation_v1_incident_treated"
led = {r["accession_no"]: r for r in csv.DictReader(open(PKG / "results/incident_extension/llm_ledger_relation_v1_incident_treated.csv"))}
words = defaultdict(int)
for r in csv.DictReader(open(run / "chunk_index.csv")): words[r["accession_no"]] += int(r["target_words"])
llm = defaultdict(dict)
for r in csv.DictReader(open(run / "filing_item.csv")):
    if r["processing_state"] != "complete": continue
    role = led[r["accession_no"]]["status_reason"].split("_")[-1]
    llm[led[r["accession_no"]]["ciks"]][role] = int(r["n_bi"] or 0)
rows = []
for r in csv.DictReader(open(PKG / "results/incident_extension/did_units.csv")):
    f = llm.get(r["cik"])
    if f and "pre" in f and "post" in f:
        rows.append((float(r["post_share"]) - float(r["pre_share"]), f["post"] - f["pre"]))
dd = np.array([a for a, _ in rows]); dl = np.array([b for _, b in rows], float)
n = len(rows)
up_d, up_l = dd > 0, dl > 0
b = int((up_d & ~up_l).sum()); c = int((~up_d & up_l).sum())
pm = stats.binomtest(b, b + c, .5).pvalue
rho, prho = stats.spearmanr(dd, dl)
print("=" * 78); print("辞書の増加とLLM事業影響の増加の比較"); print("=" * 78)
print(f"\nTable M1. 米国: 同じ企業の前後で『増えた』企業の割合（n={n}社）")
print("-" * 70)
print(f"{'指標':<34}{'増加した企業':>12}{'割合':>8}")
print(f"{'辞書: サイバー関連文の割合':<30}{int(up_d.sum()):>12}{100*up_d.mean():>7.1f}%")
print(f"{'LLM: 事業影響の件数':<30}{int(up_l.sum()):>12}{100*up_l.mean():>7.1f}%")
print("-" * 70)
print(f"McNemar正確検定（辞書のみ増 {b}社 / LLMのみ増 {c}社）: p = {pm:.4g}")
print(f"Spearman相関（辞書の増分 × LLM事業影響の増分）: rho = {rho:.2f}, p = {prho:.3g}")
print("注: 辞書が増えても、事業影響まで書き込んだ企業は少ないことを示す。")

# --- 感度分析: 事業影響の件数を分母で割った場合（辞書側は元から割合） ---
import glob
sent = {}
for f in glob.glob(str(PKG / "results/florackis_direct/ext_fy2017_2021/summary_*.csv")):
    for r in csv.DictReader(open(f)):
        if r["item"] == "1A": sent[r["key"]] = int(r["sentence_count"] or 0)
for r in csv.DictReader(open(PKG / "results/florackis_direct/full_fy2022_2025/florackis_direct_summary.csv")):
    if r["item"] == "1A": sent[r["accession_no"]] = int(r["sentence_count"] or 0)
llm2 = defaultdict(dict)
for r in csv.DictReader(open(run / "filing_item.csv")):
    if r["processing_state"] != "complete": continue
    a = r["accession_no"]; role = led[a]["status_reason"].split("_")[-1]
    llm2[led[a]["ciks"]][role] = dict(bi=int(r["n_bi"] or 0), w=words[a], s=sent.get(a, 0))
rows2 = []
for r in csv.DictReader(open(PKG / "results/incident_extension/did_units.csv")):
    f = llm2.get(r["cik"])
    if f and "pre" in f and "post" in f and f["pre"]["s"] and f["post"]["s"]:
        rows2.append((float(r["post_share"]) - float(r["pre_share"]), f["pre"], f["post"]))
dd2 = np.array([a for a, _, _ in rows2])
print(f"\nTable M1b. 感度分析: 事業影響の件数を分母で割る（n={len(rows2)}社、辞書側は同じ）")
print("-" * 92)
print(f"{'LLM事業影響の測り方':<30}{'辞書↑':>6}{'LLM↑':>6}{'両方↑':>6}{'両方↑/辞書↑':>13}{'rho':>7}{'p(rho)':>9}{'McNemar p':>12}")
print("-" * 92)
for lab, fn in [("生の件数（M1と同じ）", lambda x: x["bi"]),
                ("100文当たり（Item 1A総文数）", lambda x: x["bi"] / x["s"] * 100),
                ("1万語当たり（LLM対象語数）", lambda x: x["bi"] / x["w"] * 1e4)]:
    dl2 = np.array([fn(q) - fn(p) for _, p, q in rows2])
    ud, ul = dd2 > 0, dl2 > 1e-12
    both = int((ud & ul).sum()); b2 = int((ud & ~ul).sum()); c2 = int((~ud & ul).sum())
    pm2 = stats.binomtest(b2, b2 + c2, .5).pvalue
    rho2, pr2 = stats.spearmanr(dd2, dl2)
    print(f"{lab:<28}{int(ud.sum()):>6}{int(ul.sum()):>6}{both:>6}{100*both/ud.sum():>12.1f}%{rho2:>7.2f}{pr2:>9.3f}{pm2:>12.2g}")
print("-" * 92)
print("注: 辞書側は元から割合、LLM側は件数だったため、分母を揃えた比較を加えた。結果を見たうえで追加した感度分析で、主指標の選択は本文に明記すること。")
print("注: 総文数と対象語数の相関は0.99で、文基準と語基準の結果はほぼ同じ。LLM変化なしの企業が多く（件数96社、割合60社）、『増えず』には減少と変化なしを含む。")
# B. アサヒ 文単位
# LLM側: 件数は asahi_relation_findings.csv、分母（LLMが読んだ対象文数）は chunks.jsonl から読む。
# 辞書側: 件数・文数は結果Sheet `asahi_section_metrics`（機械集計）の値。下の表に転記（出典を明記）。
import json
from collections import Counter
AS = PKG / "experiments/runs/risk_impact/relation_v1_asahi_fy2024_2025"
if not AS.exists():   # 2026-12-20: アサヒ分析は輪講で未使用のため old/ へ移動。以降の表M2は省略する
    print("\n（表M2 アサヒは省略: 結果が ../old/ にあります。old/README.md 参照）")
    sys.exit(0)
nsent = Counter()
for l in open(AS / "chunks.jsonl", encoding="utf-8"):
    r = json.loads(l)
    nsent[(r["fy"], r["item"])] += sum(1 for u in r["units"] if u["role"] == "target")
nllm = Counter()
for r in csv.DictReader(open(PKG / "results/asahi_extension/asahi_relation_findings.csv", encoding="utf-8")):
    nllm[(int(r["fy"]), r["section"])] += 1
BODY = ["POLICY", "SUSTAIN", "RISK", "MDA", "GOV"]       # LLMが読んだ本体の章
SEP = ["ICR", "AUDIT"]                                    # 同じPDFに含まれる別書類（本体に加算しない）
def tot(d, fy, secs): return sum(d[(fy, s)] for s in secs)
# 辞書（Sheet asahi_section_metrics）: (関連文数, 総文数)
D = {"body": ((5, 1977), (9, 1977)),
     "risk": ((5, 190), (1, 136)),
     "sep": ((0, 148 + 16), (13 + 9, 166 + 33))}
def fisher(lab, a, b):
    (k1, n1), (k2, n2) = a, b
    o, p = stats.fisher_exact([[k1, n1 - k1], [k2, n2 - k2]])
    print(f"{lab:<46}{k1:>3}/{n1:<6}{k2:>3}/{n2:<7}{'<.001' if p < 0.001 else format(p, '.3f'):>8}")
print("\nTable M2. アサヒ: 文単位のFisher正確検定（FY2024 対 FY2025、両側）")
print("-" * 80); print(f"{'対象':<44}{'FY2024':>10}{'FY2025':>11}{'p':>8}"); print("-" * 80)
fisher("辞書: 有報本体の関連文（全章）", *D["body"])
fisher("LLM: 本体5章の事業影響・依存経路", (tot(nllm, 2024, BODY), tot(nsent, 2024, BODY)), (tot(nllm, 2025, BODY), tot(nsent, 2025, BODY)))
fisher("辞書: リスクの項の関連文", *D["risk"])
fisher("LLM: リスクの項", (nllm[(2024, "RISK")], nsent[(2024, "RISK")]), (nllm[(2025, "RISK")], nsent[(2025, "RISK")]))
fisher("辞書: 別書類（内部統制報告書＋監査報告書）", *D["sep"])
fisher("LLM: 別書類（内部統制報告書＋監査報告書）", (tot(nllm, 2024, SEP), tot(nsent, 2024, SEP)), (tot(nllm, 2025, SEP), tot(nsent, 2025, SEP)))
print("-" * 80)
print("注: 件数が小さく、検出力は低い。1社のため一般化はしない。別書類は同じ有報PDFに含まれる内部統制報告書・監査報告書で、本体には加算しない。")
print("注: 分子の単位が違う（辞書=関連文、LLM=抽出された関係の件数）。分母は辞書=Sheetの総文数、LLM=LLMが読んだ対象文数（章の範囲は±1ページ、文分割も異なるため辞書とLLMの分母は一致しない）。")
