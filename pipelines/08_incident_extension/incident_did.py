"""8-Kインシデント企業と対照企業の、Item 1A サイバー記述（Florackis直接記述）の前後変化を比べる（差の差、探索的）。

入力:
  results/incident_extension/incident_firm_linkage.csv      インシデント企業・直前直後の10-K（FY）
  data/05_risk_impact/8k_document_audit_sheet_20261203.csv  8-K判定（対照企業の除外に使う）
  results/florackis_direct/ext_fy2017_2021/summary_{FY}.csv FY2017-2021（拡張抽出）
  results/florackis_direct/full_fy2022_2025/florackis_direct_summary.csv + data/01_sections/.../index_{FY}.csv  FY2022-2025（本線）
  reference/us_panel.csv                                    規模(assets)・業種(ff12)・過去の攻撃ラベルの参照のみ（文数は使わない）
出力: results/incident_extension/{did_units.csv, did_summary.csv, did_controls_balance.csv}
指標: サイバー該当文割合(%) = 該当文数 / Item 1A 文数 × 100。補助: 該当文数。
デザイン: 各インシデント企業(直前FY=p, 直後FY=q)に、同じ(p,q)・同業種(ff12)・規模(ln_assets)が近い、
          インシデントのない企業を最大K社対応づける。効果 = 処理企業のΔ − 対照企業Δの平均。
注意: 探索的。基準日は8-K提出日で、発生日ではない。判定は「開示した企業」。因果効果とは解釈しない。
"""
from __future__ import annotations

import csv
import random
import statistics as st
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy import stats

PKG = Path(__file__).resolve().parents[2]
K = 3
MIN_CHARS = 2000        # 本文が短い書類（記載不要等）は前後比較から除く
rng = random.Random(20261203)


def load_firm_year():
    fy = {}
    for y in range(2017, 2022):
        p = PKG / f"results/florackis_direct/ext_fy2017_2021/summary_{y}.csv"
        if not p.exists():
            continue
        for r in csv.DictReader(open(p)):
            if r["item_status"] == "body_present" and int(r["short_lt2000"]) == 0:
                fy[(r["cik"].zfill(10), y)] = (int(r["sentence_count"]), int(r["matched_sentence_count"]))
    acc2 = {}
    for y in range(2022, 2026):
        for r in csv.DictReader(open(PKG / f"data/01_sections/fy2023_2025/index_{y}.csv")):
            if r["section"] == "1A" and r["status"] == "success" and float(r["char_count"] or 0) >= MIN_CHARS:
                acc2[r["accession_no"]] = (r["cik"].zfill(10), y)
    for r in csv.DictReader(open(PKG / "results/florackis_direct/full_fy2022_2025/florackis_direct_summary.csv")):
        if r["item"] == "1A" and r["item_status"] == "body_present" and r["accession_no"] in acc2:
            fy[acc2[r["accession_no"]]] = (int(r["sentence_count"]), int(r["matched_sentence_count"]))
    return fy


def load_panel():
    pan, attacked = {}, set()
    for r in csv.DictReader(open(PKG / "reference/us_panel.csv")):
        c, y = r["cik"].zfill(10), int(r["fiscal_year"])
        la = float(r["ln_assets"]) if r["ln_assets"] else None
        pan[(c, y)] = (r["ff12"], la)
        if r["prev_attack"] == "1.0" or r["y_fy"] == "1.0" or r["y_strict"] == "1.0":
            attacked.add((c, y))
    return pan, attacked


def share(v):
    return 100.0 * v[1] / v[0] if v and v[0] else None


def boot_ci(x, n=5000):
    x = np.asarray(x, float)
    m = [x[[rng.randrange(len(x)) for _ in range(len(x))]].mean() for _ in range(n)]
    return float(np.percentile(m, 2.5)), float(np.percentile(m, 97.5))


def main():
    fy = load_firm_year()
    pan, attacked = load_panel()
    aud = list(csv.DictReader(open(PKG / "data/05_risk_impact/8k_document_audit_sheet_20261203.csv")))
    touched = {r["cik"].zfill(10) for r in aud if r["judgment"] in ("発生確認", "確認不能")}   # 対照企業から除外
    attacked_cik_by_year = defaultdict(set)
    for c, y in attacked:
        attacked_cik_by_year[c].add(y)

    treated = []
    for r in csv.DictReader(open(PKG / "results/incident_extension/incident_firm_linkage.csv")):
        if r["pre_post_available"] != "1":
            continue
        c, p, q = r["cik"], int(r["pre_fy"]), int(r["post_fy"])
        if (c, p) in fy and (c, q) in fy:
            treated.append(dict(cik=c, company=r["company"], event=r["first_confirmed_8k_filing"], p=p, q=q, regime=r["regime"]))
    print(f"処理企業: 前後とも本文あり {len(treated)}社")

    ciks = {c for c, _ in fy}
    units, bal = [], []
    for t in treated:
        c, p, q = t["cik"], t["p"], t["q"]
        ind, la = pan.get((c, p), (None, None))
        cands = []
        for d in ciks:
            if d == c or d in touched:
                continue
            if (d, p) not in fy or (d, q) not in fy:
                continue
            if any(y <= q for y in attacked_cik_by_year.get(d, ())):    # 比較期間までに攻撃ラベルがある企業を除く
                continue
            di, dl = pan.get((d, p), (None, None))
            if ind and di and di != ind:
                continue
            if la is not None and dl is not None:
                cands.append((abs(dl - la), d))
            elif la is None:
                cands.append((rng.random(), d))
        cands.sort()
        ctrl = [d for _, d in cands[:K]]
        if not ctrl:
            continue
        dt = share(fy[(c, q)]) - share(fy[(c, p)])
        dc = st.mean(share(fy[(d, q)]) - share(fy[(d, p)]) for d in ctrl)
        dtn = fy[(c, q)][1] - fy[(c, p)][1]
        dcn = st.mean(fy[(d, q)][1] - fy[(d, p)][1] for d in ctrl)
        units.append(dict(t, n_ctrl=len(ctrl), pre_share=share(fy[(c, p)]), post_share=share(fy[(c, q)]),
                          ctrl_pre=st.mean(share(fy[(d, p)]) for d in ctrl), ctrl_post=st.mean(share(fy[(d, q)]) for d in ctrl),
                          d_treated=dt, d_ctrl=dc, effect_pp=dt - dc, effect_count=dtn - dcn,
                          ln_assets_t=la, ln_assets_c=st.mean([pan[(d, p)][1] for d in ctrl if pan.get((d, p), (0, None))[1] is not None] or [float("nan")])))
    print(f"対照を対応づけられた処理企業: {len(units)}社 (K={K})")

    out = PKG / "results/incident_extension"
    cols = list(units[0])
    with open(out / "did_units.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(units)

    def summarize(label, us):
        if len(us) < 5:
            return dict(group=label, n=len(us))
        e = [u["effect_pp"] for u in us]
        lo, hi = boot_ci(e)
        try:
            pw = stats.wilcoxon(e).pvalue
        except ValueError:
            pw = float("nan")
        return dict(group=label, n=len(us), pre_share_treated=round(st.mean(u["pre_share"] for u in us), 3),
                    pre_share_ctrl=round(st.mean(u["ctrl_pre"] for u in us), 3),
                    d_treated=round(st.mean(u["d_treated"] for u in us), 3), d_ctrl=round(st.mean(u["d_ctrl"] for u in us), 3),
                    effect_pp=round(st.mean(e), 3), ci95_lo=round(lo, 3), ci95_hi=round(hi, 3), wilcoxon_p=round(float(pw), 4),
                    effect_count=round(st.mean(u["effect_count"] for u in us), 2),
                    share_positive=round(float(np.mean(np.array(e) > 0)), 3))

    rows = [summarize("全体", units)]
    for reg in ("任意開示期", "義務化後"):
        rows.append(summarize(reg, [u for u in units if u["regime"] == reg]))
    for lab, lo_y, hi_y in (("イベント2018-2019", 2018, 2019), ("イベント2020-2021", 2020, 2021), ("イベント2022", 2022, 2022),
                            ("イベント2023", 2023, 2023), ("イベント2024-2025", 2024, 2025)):
        rows.append(summarize(lab, [u for u in units if lo_y <= int(u["event"][:4]) <= hi_y]))
    keys = sorted({k for r in rows for k in r})
    with open(out / "did_summary.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["group", "n"] + [k for k in keys if k not in ("group", "n")])
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print(r)


if __name__ == "__main__":
    main()
