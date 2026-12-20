"""インシデント前後の Item 1A の関係抽出（LLM）の結果を、前後の対応あり比較として端末に出力する（コピー用）。

使い方:
  ~/.local/venvs/css2026/bin/python pipelines/08_incident_extension/report_llm_relation.py --run-name relation_v1_incident_trial40 [--tsv|--md|--latex]
入力: experiments/runs/risk_impact/{run}/filing_item.csv, chunk_index.csv と results/incident_extension/llm_ledger_{run}.csv
単位: 企業（直前の1A と 直後の1A の対）。両方が処理完了（complete）の企業だけを分析する。
指標: 関係の件数、事業影響の件数、デジタル依存経路の件数、発生済み(realized)の件数、何らかの関係の有無、1万語あたり件数。
注意: LLM判定の意味上の妥当性（適合率・再現率）は未検証。「固定プロンプトで検出された件数」として読む。対照企業なし。
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy import stats

HERE = Path(__file__).resolve().parent
PKG = HERE.parents[1]
sys.path.insert(0, str(HERE))
import report_incident_tables as T  # noqa: E402  表の出力関数を再利用

SEED, NBOOT = 20261203, 5000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-name", required=True)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--tsv", action="store_true")
    g.add_argument("--md", action="store_true")
    g.add_argument("--latex", action="store_true")
    a = ap.parse_args()
    T.FMT = "tsv" if a.tsv else "md" if a.md else "latex" if a.latex else "text"
    T.NBOOT = NBOOT
    rng = np.random.default_rng(SEED)
    run = PKG / "experiments/runs/risk_impact" / a.run_name
    led = {r["accession_no"]: r for r in csv.DictReader(open(PKG / f"results/incident_extension/llm_ledger_{a.run_name}.csv"))}
    words = defaultdict(int)
    for r in csv.DictReader(open(run / "chunk_index.csv")):
        words[r["accession_no"]] += int(r["target_words"])
    firms = defaultdict(dict)
    n_incomplete = 0
    for r in csv.DictReader(open(run / "filing_item.csv")):
        role = led[r["accession_no"]]["status_reason"].split("_")[-1]       # pre / post
        if r["processing_state"] != "complete":
            n_incomplete += 1
            firms[led[r["accession_no"]]["ciks"]][role + "_bad"] = True
            continue
        n = {k: int(r[k] or 0) for k in ("n_findings", "n_bi", "n_ddp", "n_realized", "n_hypothetical", "n_unclear")}
        n["words"] = words[r["accession_no"]]
        n["any"] = int(n["n_findings"] > 0)
        firms[led[r["accession_no"]]["ciks"]][role] = n
    pairs = [(f["pre"], f["post"]) for f in firms.values() if "pre" in f and "post" in f]
    print("=" * 78)
    print("インシデント前後の Item 1A: LLMによる『サイバー事象と事業活動の関係』の抽出（relation_v1）")
    print(f"run={a.run_name}  seed={SEED}  bootstrap={NBOOT}")
    print("=" * 78)
    T.table("Table L1. 標本",
            ["項目", "n"],
            [["処理企業（前後の2書類）", len(firms)], ["前後とも処理完了で分析対象の企業", len(pairs)], ["未完了の書類（除外）", n_incomplete]],
            "注: 未完了=一部のチャンクの検証に失敗した書類。同じ run-name で run を再実行すると再試行される。")

    metrics = [("関係の件数", "n_findings"), ("事業影響（business_impact）", "n_bi"), ("デジタル依存経路", "n_ddp"),
               ("発生済み（realized）", "n_realized"), ("仮定（hypothetical）", "n_hypothetical")]
    rows = []
    for lab, k in metrics:
        pre = np.array([p[k] for p, _ in pairs], float)
        post = np.array([q[k] for _, q in pairs], float)
        d = post - pre
        s = T.describe_effect(d, rng)
        rows.append([lab, f"{pre.mean():.2f}", f"{post.mean():.2f}", T.f(s["mean"], 2), T.f(s["se"], 2), f"[{T.f(s['ci_b'][0], 2)}, {T.f(s['ci_b'][1], 2)}]",
                     T.f(s["t"], 2), T.pfmt(s["p"]), T.pfmt(s["wp"]), f"{int((d > 0).sum())}/{int((d < 0).sum())}/{int((d == 0).sum())}"])
    T.table("Table L2. 前後の件数（1書類あたり）と対応ありの検定",
            ["指標", "前", "後", "差", "SE", "95%CI(boot)", "t", "p(t)", "p(Wilcoxon)", "増/減/同"], rows,
            "注: 差=後−前。t は対応あり1標本t検定、Wilcoxon は符号付き順位検定（差が0の企業は除く）。『増/減/同』は企業数。")

    # 長さの違いを補正（1万語あたり）
    pw = np.array([p["words"] for p, _ in pairs], float)
    qw = np.array([q["words"] for _, q in pairs], float)
    rate_pre = np.array([p["n_findings"] for p, _ in pairs]) / pw * 1e4
    rate_post = np.array([q["n_findings"] for _, q in pairs]) / qw * 1e4
    s = T.describe_effect(rate_post - rate_pre, rng)
    # 何らかの関係の有無: McNemar 正確検定
    b = sum(1 for p, q in pairs if p["any"] == 0 and q["any"] == 1)
    c = sum(1 for p, q in pairs if p["any"] == 1 and q["any"] == 0)
    pm = stats.binomtest(b, b + c, 0.5).pvalue if b + c > 0 else float("nan")
    T.table("Table L3. 長さの補正と関係の有無",
            ["項目", "前", "後", "差", "検定"],
            [["書類の語数の平均", f"{pw.mean():.0f}", f"{qw.mean():.0f}", f"{(qw - pw).mean():.0f}", ""],
             ["関係の件数/1万語", f"{rate_pre.mean():.2f}", f"{rate_post.mean():.2f}", f"{s['mean']:.2f}", f"p(t)={T.pfmt(s['p'])}, p(W)={T.pfmt(s['wp'])}"],
             ["関係が1件以上ある企業の割合", f"{100 * np.mean([p['any'] for p, _ in pairs]):.1f}%", f"{100 * np.mean([q['any'] for _, q in pairs]):.1f}%", "",
              f"McNemar正確検定 0→1: {b}社, 1→0: {c}社, p={T.pfmt(pm)}"]])
    # 内部対照: 文章が全般に詳しくなっただけなら「発生済み」も「仮定」も同じように増えるはず。差の差ではなく、種類間の対比。
    dr = np.array([q["n_realized"] - p["n_realized"] for p, q in pairs], float)
    dh = np.array([q["n_hypothetical"] - p["n_hypothetical"] for p, q in pairs], float)
    s = T.describe_effect(dr - dh, rng)
    T.table("Table L4. 内部対照: 発生済みの増加 − 仮定の増加（企業ごとの差）",
            ["項目", "平均", "SE", "95%CI(boot)", "t", "p(t)", "p(Wilcoxon)"],
            [["Δ発生済み − Δ仮定", T.f(s["mean"], 2), T.f(s["se"], 2), f"[{T.f(s['ci_b'][0], 2)}, {T.f(s['ci_b'][1], 2)}]",
              T.f(s["t"], 2), T.pfmt(s["p"]), T.pfmt(s["wp"])]],
            "注: 記述が全般に増えただけなら0に近い。対照企業の代わりではなく、種類による増え方の違いを見る。")
    # 事前に事業影響を持っていたか（RQ3）
    def share(key, who):
        return sum(1 for p, q in pairs if (p if who == "pre" else q)[key] > 0)
    nn = len(pairs)
    T.table("Table L5. 事前・事後に記述がある企業（RQ3）",
            ["項目", "事前", "事後", "事前の割合", "事後の割合"],
            [[lab, share(k, "pre"), share(k, "post"), f"{100 * share(k, 'pre') / nn:.1f}%", f"{100 * share(k, 'post') / nn:.1f}%"]
             for lab, k in [("事業影響の記述（n_bi>0）", "n_bi"), ("発生済み（n_realized>0）", "n_realized"), ("仮定（n_hypothetical>0）", "n_hypothetical"), ("何らかの関係（n_findings>0）", "n_findings")]],
            f"注: 分母は前後とも処理完了の {nn} 社。記述がある=その書類で1件以上抽出。")
    print()
    print("限界: LLM判定の意味上の妥当性は未検証（適合率・再現率なし）。対照企業なし。探索的。標本が小さい場合は方向のみを読むこと。")


if __name__ == "__main__":
    main()
