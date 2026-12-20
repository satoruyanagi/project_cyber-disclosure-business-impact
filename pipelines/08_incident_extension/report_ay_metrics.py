"""Item 1A 本文全体のテキスト特性（Aikawa & Yoshida の考え方を引き継いだ指標。原論文の完全な再現ではない）を端末に出力する（コピー用）。
使い方: ~/.local/venvs/css2026/bin/python pipelines/08_incident_extension/report_ay_metrics.py
入力: results/ay_metrics/fy2023_2025_v2/full/metrics_company_year.csv（script 2.1.2、FY2022-2025）
Table T1 年度別の有効件数と中央値・平均。Table T2 4年度すべて有効な同一企業のFY2022→FY2025の変化（継続性はFY2023→FY2025）。
Table T3 語数が増えた企業での、具体性・可読性の方向。
"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
HERE = Path(__file__).resolve().parent
PKG = HERE.parents[1]
sys.path.insert(0, str(HERE))
import report_incident_tables as T  # noqa: E402
SEED, NBOOT = 20261203, 5000
T.FMT = "text"; T.NBOOT = NBOOT
rng = np.random.default_rng(SEED)
df = pd.read_csv(PKG / "results/ay_metrics/fy2023_2025_v2/full/metrics_company_year.csv", dtype={"cik": str})
df["words"] = np.exp(df["volume_log_words"]) - 1
M = [("語数（volume）", "words", 0), ("具体性（固有表現の割合, %）", "specificity", 2), ("可読性（Flesch Reading Ease）", "flesch_reading_ease", 2),
     ("定型性（4-gram 75%）", "boilerplate_4gram_75pct", 3), ("継続性（前年との類似）", "stickiness", 3), ("Item 1との語彙関連（TF-IDF）", "relevance_item1_business_global_tfidf", 3)]
E = df[df["eligible"] == 1].copy(); E["specificity"] *= 100
print("=" * 78); print("Item 1A 本文全体のテキスト特性（AYの考え方を引き継いだ指標）"); print("results/ay_metrics/fy2023_2025_v2 script 2.1.2  seed=%d bootstrap=%d" % (SEED, NBOOT)); print("=" * 78)
rows = [[int(y), int((df.fiscal_year == y).sum()), int(len(g)), int((df[df.fiscal_year == y].short == 1).sum())] for y, g in E.groupby("fiscal_year")]
T.table("Table T1a. 標本（本文2,000字未満は除外）", ["FY", "入力書類", "対象書類", "短い本文"], rows, "注: 対象=eligible。企業・年度の単位。")
rows = []
for lab, k, d in M:
    r = [lab]
    for y in (2022, 2023, 2024, 2025):
        v = E.loc[E.fiscal_year == y, k].dropna()
        r.append(f"{v.median():.{d}f} / {v.mean():.{d}f} (n={len(v)})")
    rows.append(r)
T.table("Table T1b. 年度別の中央値 / 平均", ["指標", "FY2022", "FY2023", "FY2024", "FY2025"], rows, "注: 継続性はFY2022が欠測（前年データなし）。年度ごとに標本構成が異なる。")
P = E.pivot(index="cik", columns="fiscal_year", values=[k for _, k, _ in M])
ok = P["words"].notna().all(axis=1)
n = int(ok.sum()); rows = []
for lab, k, d in M:
    a, b = (2023, 2025) if k == "stickiness" else (2022, 2025)
    sub = P[k][[a, b]].loc[ok].dropna()
    x = sub[b] - sub[a]
    s = T.describe_effect(x.values, rng)
    rows.append([lab, f"{a}→{b}", len(sub), f"{sub[a].mean():.{d}f}", f"{sub[b].mean():.{d}f}", T.f(s['mean'], d if d else 0), T.f(s['se'], max(d, 1)),
                 f"[{T.f(s['ci_b'][0], max(d, 1))}, {T.f(s['ci_b'][1], max(d, 1))}]", T.pfmt(s['p']), T.pfmt(s['wp']), f"{100 * (x > 0).mean():.1f}%"])
T.table(f"Table T2. 同一企業の変化（FY2022〜2025の語数が有効な {n} 社。指標が欠測の企業は除く）",
        ["指標", "期間", "n", "前", "後", "差", "SE", "95%CI(boot)", "p(t)", "p(W)", "増えた割合"], rows,
        "注: 差=後−前、企業単位の対応あり。t検定とWilcoxon符号付き順位検定。多重検定の補正なし。探索的。")
sub = P.loc[ok]
inc = sub["words"][2025] > sub["words"][2022]
rows = []
for lab, k, _ in M[1:3]:
    x = (sub[k][2025] - sub[k][2022])[inc]
    rows.append([lab, int(inc.sum()), f"{100 * (x < 0).mean():.1f}%", f"{100 * (x > 0).mean():.1f}%"])
T.table("Table T3. 語数が増えた企業での、指標の方向", ["指標", "語数が増えた企業", "指標が低下した割合", "指標が上昇した割合"], rows, "注: 語数 FY2022→FY2025 で増加した企業に限る。")
print(); print("限界: AY論文の完全な再現ではなく考え方を引き継いだ指標。具体性は英語の固有表現（spaCy en_core_web_sm）の割合で、可読性・定型性の定義は付録Gに従う。")
