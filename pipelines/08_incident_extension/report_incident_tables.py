"""インシデント前後の Item 1A サイバー記述の変化: 論文付録用の統計表を端末へ出力する（コピー&ペースト用）。

使い方:
  ~/.local/venvs/css2026/bin/python pipelines/08_incident_extension/report_incident_tables.py            # 固定幅の表（既定）
  ~/.local/venvs/css2026/bin/python pipelines/08_incident_extension/report_incident_tables.py --tsv      # タブ区切り（Excel/スプレッドシート貼付用）
  ~/.local/venvs/css2026/bin/python pipelines/08_incident_extension/report_incident_tables.py --md       # Markdown表
  ~/.local/venvs/css2026/bin/python pipelines/08_incident_extension/report_incident_tables.py --latex    # LaTeX tabular

事前に incident_did.py（did_units.csv を作る）を実行しておくこと。数値はすべてこのスクリプトが計算する（チャットの数値は使わない）。
乱数: ブートストラップは seed=20261203、反復 5,000 回（企業単位の再標本）。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import math
import random
import statistics as st
import sys
from pathlib import Path

import numpy as np
from scipy import stats

HERE = Path(__file__).resolve().parent
PKG = HERE.parents[1]
sys.path.insert(0, str(HERE))
import incident_did as D  # noqa: E402  データ読込関数を再利用

SEED, NBOOT = 20261203, 5000
FMT = "text"


# ---------------------------------------------------------------- 表の出力
def table(title, header, rows, note=None):
    print()
    if FMT == "text":
        w = [max(len(str(x)) for x in col) for col in zip(header, *rows)]
        line = "-" * (sum(w) + 2 * (len(w) - 1))
        print(title)
        print(line)
        print("  ".join(str(h).ljust(w[i]) if i == 0 else str(h).rjust(w[i]) for i, h in enumerate(header)))
        print(line)
        for r in rows:
            print("  ".join(str(x).ljust(w[i]) if i == 0 else str(x).rjust(w[i]) for i, x in enumerate(r)))
        print(line)
    elif FMT == "tsv":
        print(title)
        print("\t".join(map(str, header)))
        for r in rows:
            print("\t".join(map(str, r)))
    elif FMT == "md":
        print(f"**{title}**\n")
        print("| " + " | ".join(map(str, header)) + " |")
        print("|" + "|".join(["---"] + ["---:"] * (len(header) - 1)) + "|")
        for r in rows:
            print("| " + " | ".join(map(str, r)) + " |")
    elif FMT == "latex":
        print(f"% {title}")
        print("\\begin{tabular}{l" + "r" * (len(header) - 1) + "}\n\\hline")
        print(" & ".join(map(str, header)) + " \\\\\n\\hline")
        for r in rows:
            print(" & ".join(str(x).replace("%", "\\%").replace("_", "\\_") for x in r) + " \\\\")
        print("\\hline\n\\end{tabular}")
    if note:
        print(note)


def f(x, d=2):
    return "" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.{d}f}"


def pfmt(p):
    return "<.001" if p < 0.001 else f"{p:.3f}"


def boot_mean_ci(x, rng):
    x = np.asarray(x, float)
    idx = rng.integers(0, len(x), size=(NBOOT, len(x)))
    m = x[idx].mean(axis=1)
    return np.percentile(m, 2.5), np.percentile(m, 97.5)


def describe_effect(e, rng):
    e = np.asarray(e, float)
    n = len(e)
    m, sd = e.mean(), e.std(ddof=1)
    se = sd / math.sqrt(n)
    t, p = stats.ttest_1samp(e, 0.0)
    lo, hi = boot_mean_ci(e, rng)
    tcrit = stats.t.ppf(0.975, n - 1)
    try:
        wp = stats.wilcoxon(e).pvalue
    except ValueError:
        wp = float("nan")
    return dict(n=n, mean=m, sd=sd, se=se, t=t, df=n - 1, p=p, ci_t=(m - tcrit * se, m + tcrit * se), ci_b=(lo, hi),
                dz=m / sd if sd > 0 else float("nan"), wp=wp, pos=float(np.mean(e > 0)))


def main():
    global FMT
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--tsv", action="store_true")
    g.add_argument("--md", action="store_true")
    g.add_argument("--latex", action="store_true")
    a = ap.parse_args()
    FMT = "tsv" if a.tsv else "md" if a.md else "latex" if a.latex else "text"
    rng = np.random.default_rng(SEED)

    U = list(csv.DictReader(open(PKG / "results/incident_extension/did_units.csv")))
    for u in U:
        for k in ("pre_share", "post_share", "ctrl_pre", "ctrl_post", "d_treated", "d_ctrl", "effect_pp", "effect_count", "ln_assets_t", "ln_assets_c"):
            u[k] = float(u[k])
        u["p"], u["q"] = int(u["p"]), int(u["q"])
    link = {r["cik"]: r for r in csv.DictReader(open(PKG / "results/incident_extension/incident_firm_linkage.csv"))}
    fy, (pan, attacked) = D.load_firm_year(), D.load_panel()

    print("=" * 78)
    print("インシデント前後の Item 1A サイバー関連記述（Florackis 直接記述 D01-D06）の割合")
    print(f"生成: {dt.datetime.now():%Y-%m-%d %H:%M}  seed={SEED}  bootstrap={NBOOT}  対照企業 K={D.K}")
    print("=" * 78)

    # ---- Table A: 標本構成
    aud = list(csv.DictReader(open(PKG / "data/05_risk_impact/8k_document_audit_sheet_20261203.csv")))
    conf = [r for r in aud if r["judgment"] == "発生確認"]
    n_link = len(link)
    n_pair = sum(1 for r in link.values() if r["pre_post_available"] == "1")
    ctrl_n = int(sum(u["n_ctrl"] if isinstance(u["n_ctrl"], (int, float)) else int(u["n_ctrl"]) for u in U))
    table("Table A. 標本の構成",
          ["段階", "n"],
          [["8-K判定「発生確認」の書類（audit）", len(conf)],
           ["  企業数", len({r["cik"] for r in conf})],
           ["  一般論型の判定を除外した後の企業数", n_link],
           ["  直前・直後の10-K（FY2017-2025）がある企業", n_pair],
           ["  両方とも本文あり（2,000字以上）で分析対象", len(U)],
           ["対応づけた対照企業の延べ数（K=3）", ctrl_n]],
          "注: 基準日は最初の「発生確認」8-Kの提出日。直前=基準日前に提出された最後の10-K、直後=基準日後に提出された最初の10-K。")

    # ---- Table B: 記述統計
    def mu_sd(x):
        return f"{np.mean(x):.2f} ({np.std(x, ddof=1):.2f})"
    table("Table B. サイバー関連文の割合（%）の平均（標準偏差）",
          ["群", "n", "前", "後", "変化(後-前)"],
          [["インシデント企業", len(U), mu_sd([u["pre_share"] for u in U]), mu_sd([u["post_share"] for u in U]), mu_sd([u["d_treated"] for u in U])],
           ["対照企業（対応づけ平均）", len(U), mu_sd([u["ctrl_pre"] for u in U]), mu_sd([u["ctrl_post"] for u in U]), mu_sd([u["d_ctrl"] for u in U])]],
          "注: サイバー関連文の割合 = Item 1A のうち直接記述規則に該当する文数 / Item 1A の文数 × 100。")

    # ---- Table C: 主推定
    groups = [("全体", U),
              ("任意開示期（基準日 〜2023-12-17）", [u for u in U if u["regime"] == "任意開示期"]),
              ("義務化後（基準日 2023-12-18〜）", [u for u in U if u["regime"] != "任意開示期"])]
    rows = []
    for name, us in groups:
        d = describe_effect([u["effect_pp"] for u in us], rng)
        rows.append([name, d["n"], f(d["mean"], 3), f(d["se"], 3), f(d["t"], 2), d["df"], pfmt(d["p"]),
                     f"[{f(d['ci_t'][0], 3)}, {f(d['ci_t'][1], 3)}]", f"[{f(d['ci_b'][0], 3)}, {f(d['ci_b'][1], 3)}]",
                     f(d["dz"], 2), pfmt(d["wp"]), f"{100 * d['pos']:.1f}%"])
    table("Table C. 差の差（効果 = インシデント企業の変化 − 対照企業の変化、百分率ポイント）",
          ["群", "n", "効果", "SE", "t", "df", "p", "95%CI(t)", "95%CI(boot)", "Cohen's dz", "Wilcoxon p", "効果>0の割合"],
          rows,
          "注: 検定は企業単位の効果が 0 かの1標本t検定（両側）。Wilcoxon は符号付き順位検定。多重検定の補正なし。探索的分析。")

    # ---- Table D: 基準日の年別
    rows = []
    for lab, lo_y, hi_y in (("2018-2019", 2018, 2019), ("2020-2021", 2020, 2021), ("2022", 2022, 2022), ("2023", 2023, 2023), ("2024-2025", 2024, 2025)):
        us = [u for u in U if lo_y <= int(u["event"][:4]) <= hi_y]
        if len(us) >= 3:
            d = describe_effect([u["effect_pp"] for u in us], rng)
            rows.append([lab, d["n"], f(d["mean"], 3), f(d["se"], 3), f"[{f(d['ci_b'][0], 3)}, {f(d['ci_b'][1], 3)}]", pfmt(d["p"]), f"{100 * d['pos']:.1f}%"])
    table("Table D. 基準日の年別の効果（百分率ポイント）", ["基準日の年", "n", "効果", "SE", "95%CI(boot)", "p", "効果>0の割合"], rows)

    # ---- Table E: 頑健性
    e = np.array([u["effect_pp"] for u in U])
    lag = np.array([(dt.date.fromisoformat(link[u["cik"]]["post_10k_filing"]) - dt.date.fromisoformat(u["event"])).days for u in U])
    bal = np.array([abs(u["pre_share"] - u["ctrl_pre"]) < 1.0 for u in U])
    touched = {r["cik"].zfill(10) for r in aud if r["judgment"] in ("発生確認", "確認不能")}
    cache = {}

    def ctrl_mean(p0, p1, ind):
        key = (p0, p1, ind)
        if key not in cache:
            ds = [D.share(fy[(c, p1)]) - D.share(fy[(c, p0)]) for (c, y) in fy
                  if y == p0 and (c, p1) in fy and c not in touched and (ind is None or pan.get((c, p0), (None,))[0] == ind)]
            cache[key] = float(np.mean(ds)) if len(ds) >= 20 else None
        return cache[key]
    placebo = []
    for u in U:
        c, p = u["cik"], u["p"]
        if (c, p - 1) in fy and (c, p) in fy:
            cm = ctrl_mean(p - 1, p, pan.get((c, p), (None,))[0])
            if cm is not None:
                placebo.append((D.share(fy[(c, p)]) - D.share(fy[(c, p - 1)])) - cm)
    # 単純な処理企業のみ（対照なし）
    dt_only = np.array([u["d_treated"] for u in U])
    # 文数（件）
    cnt = np.array([u["effect_count"] for u in U])
    spec = [("主推定（割合, pp）", e), ("事前トレンドのプラセボ（直前年の変化）", np.array(placebo)),
            ("直後の10-Kが8-Kから180日未満", e[lag < 180]), ("直後の10-Kが8-Kから180日以上", e[lag >= 180]),
            ("事前の割合が対照と1pp未満の差", e[bal]), ("参考: 対照なしの処理企業の変化（pp）", dt_only),
            ("参考: 該当文数の効果（件）", cnt)]
    rows = []
    for name, x in spec:
        d = describe_effect(x, rng)
        rows.append([name, d["n"], f(d["mean"], 3), f(d["se"], 3), f"[{f(d['ci_b'][0], 3)}, {f(d['ci_b'][1], 3)}]", pfmt(d["p"]), f(d["dz"], 2)])
    table("Table E. 頑健性の確認", ["仕様", "n", "平均", "SE", "95%CI(boot)", "p", "Cohen's dz"], rows,
          "注: プラセボは、インシデント前の1年間（直前FYの前年→直前FY）に、同業種・同年の（インシデントのない）企業の平均との差が無いかの確認。")

    # ---- 注記（限界）
    print()
    print("限界: 基準日は8-Kの提出日で、実際の発生日ではない。8-Kを出さなかった被害企業は対照側に混ざり得る（効果は過小方向）。")
    print("      指標は直接語の該当文の割合で、事業影響・対応能力の具体性は測っていない。探索的分析であり、因果効果とは解釈しない。")


if __name__ == "__main__":
    main()
