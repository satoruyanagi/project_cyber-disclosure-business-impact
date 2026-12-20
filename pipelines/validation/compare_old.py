"""新しい抽出（extract_sections.py の出力）を検証し、既存抽出と突き合わせる。

入力: {outputs}/index_{fy}.csv, {outputs}/{section_dirs[s]}/{fy}.jsonl.gz,
      既存の在庫・1C 判定（Florackis_reproduction/item1c_study/results/audit/）、report_dates.jsonl
出力: {results}/
  coverage.csv        FY×セクション×状態×方式の件数
  cyd_validation.csv  1C の iXBRL 照合（cyd_coverage と長さ比の分布）
  compare_old.csv     1A・1C の新旧比較（件ごと）
  compare_summary.csv 新旧比較の区分×FY の件数
  review_sample.csv   目視確認用の層別サンプル（新の冒頭・末尾、EDGAR URL）
"""
from __future__ import annotations

import gzip
import json

import numpy as np
import pandas as pd

import sys, pathlib  # noqa: E401  pipelines/common と pipelines/01_sections を import 先に加える
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import ROOT, load_cfg, report_date_map, resolve, section_path, years

AUDIT = ROOT / "Florackis_reproduction/item1c_study/results/audit"
AGREE = (0.85, 1.15)          # 新旧の文字数比がこの範囲なら一致とみなす（旧は stat のバイト数で近似）


def load_index(cfg) -> pd.DataFrame:
    out = resolve(cfg, cfg["outputs"])
    return pd.concat([pd.read_csv(out / f"index_{y}.csv", dtype={"cik": str}) for y in years(cfg)],
                     ignore_index=True)


def load_report_dates(cfg) -> pd.DataFrame:
    rd = report_date_map(cfg)  # FY2023–2025（item1c_study）＋それ以外の年度（fetch_report_dates.py）
    return pd.DataFrame({"accession_no": list(rd), "report_date": list(rd.values())})


def text_lookup(cfg, keys: set) -> dict:
    out, res = resolve(cfg, cfg["outputs"]), {}
    for s in cfg["sample"]["sections"]:
        for y in years(cfg):
            with gzip.open(section_path(cfg, s, y), "rt") as fh:
                for line in fh:
                    r = json.loads(line)
                    k = (r["cik"], r["fiscal_year"], s)
                    if k in keys:
                        res[k] = r["text"]
    return res


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--index-only", action="store_true",
                    help="coverage.csv と cyd_validation.csv だけ作り直す（新旧比較と目視サンプルは触らない）。"
                         "既存抽出の無い年度（FY2022）を加えるときに使う")
    a = ap.parse_args()
    cfg = load_cfg()
    res = resolve(cfg, cfg["results"])
    res.mkdir(parents=True, exist_ok=True)
    ix = load_index(cfg).merge(load_report_dates(cfg), on="accession_no", how="left")
    ix["required_1c"] = ix.report_date >= cfg["sample"]["applicability_1c"]
    ix["edgar_url"] = ("https://www.sec.gov/Archives/edgar/data/" + ix.cik.str.lstrip("0") + "/"
                       + ix.accession_no.fillna("").str.replace("-", "") + "/")

    # 1) 抽出の網羅（1C は義務対象だけでも集計）
    cov = ix.assign(method=ix.method.fillna("")).groupby(["section", "fiscal_year", "status", "method"]).size()
    cov.rename("n").reset_index().to_csv(res / "coverage.csv", index=False)
    req = ix[(ix.section == "1C") & ix.required_1c]
    print("1C 義務対象の検出率:\n", req.groupby("fiscal_year").status.apply(lambda s: (s == "success").mean()).round(4))
    for s in cfg["sample"]["sections"]:
        g = ix[ix.section == s]
        print(f"{s} 検出率:", g.groupby("fiscal_year").status.apply(lambda x: (x == "success").mean()).round(4).to_dict())

    # 2) 1C の iXBRL 照合
    # cyd_coverage が空の行（boundary_overrides の raw_span で本文を取り直した書類。cyd_chars は別の塊の値）は照合できないので除く
    c = ix[(ix.section == "1C") & (ix.cyd_chars > 0) & ix.cyd_coverage.notna()].copy()
    c["len_ratio"] = c.char_count / c.cyd_chars
    v = c.groupby(["fiscal_year", "method"]).agg(
        n=("cik", "size"), cov_ge_099=("cyd_coverage", lambda x: (x >= 0.99).mean()),
        cov_median=("cyd_coverage", "median"), len_ratio_median=("len_ratio", "median"),
        len_ratio_p95=("len_ratio", lambda x: x.quantile(0.95)))
    v.to_csv(res / "cyd_validation.csv")
    print("\n1C iXBRL 照合:\n", v.round(3))
    print("cyd 付き 10-K の割合（義務対象）:", req.assign(t=req.cyd_chars > 0).groupby("fiscal_year").t.mean().round(3).to_dict())

    if a.index_only:
        return

    # 3) 新旧比較（1A, 1C）
    inv = pd.read_csv(AUDIT / "inventory.csv", dtype={"cik": str})
    old1c = pd.read_csv(AUDIT / "firm_year_1c.csv", dtype={"cik": str})[["cik", "fiscal_year", "category"]]
    rows = []
    for s, col in [("1A", "sec1a_bytes"), ("1C", "sec1c_bytes")]:
        g = ix[ix.section == s][["cik", "fiscal_year", "status", "method", "char_count", "flags",
                                 "required_1c", "company_name", "accession_no"]]
        g = g.merge(inv[["cik", "fiscal_year", col]].rename(columns={col: "old_bytes"}),
                    on=["cik", "fiscal_year"], how="left").assign(section=s)
        if s == "1C":
            g = g.merge(old1c.rename(columns={"category": "old_1c_category"}), on=["cik", "fiscal_year"], how="left")
        rows.append(g)
    cmp_ = pd.concat(rows, ignore_index=True)
    new_ok = cmp_.status == "success"
    old_ok = cmp_.old_bytes > 0
    ratio = cmp_.char_count / cmp_.old_bytes.where(old_ok)
    cmp_["ratio"] = ratio.round(3)
    cmp_["compare"] = np.select(
        [~new_ok & ~old_ok, new_ok & ~old_ok, ~new_ok & old_ok,
         ratio.between(*AGREE), ratio < AGREE[0], ratio > AGREE[1]],
        ["both_missing", "new_only", "old_only", "agree", "old_longer", "old_shorter"], "other")
    cmp_.loc[(cmp_.section == "1C") & ~cmp_.required_1c.fillna(False).astype(bool)
             & cmp_["compare"].eq("both_missing"), "compare"] = "both_missing_not_required"
    cmp_["edgar_url"] = ("https://www.sec.gov/Archives/edgar/data/" + cmp_.cik.str.lstrip("0") + "/"
                         + cmp_.accession_no.fillna("").str.replace("-", "") + "/")
    cmp_.to_csv(res / "compare_old.csv", index=False)
    summ = cmp_.pivot_table(index=["section", "compare"], columns="fiscal_year", values="cik",
                            aggfunc="count", fill_value=0)
    summ.to_csv(res / "compare_summary.csv")
    print("\n新旧比較:\n", summ)

    # 4) 目視用サンプル（Item 1 は新のみ。1A・1C は比較区分ごと）
    rng = np.random.default_rng(20261110)
    picks = []
    it1 = ix[(ix.section == "1") & (ix.status == "success")]
    for m, n in [("heading", 15), ("title", 5)]:
        g = it1[it1.method == m]
        picks.append(g.iloc[rng.choice(len(g), min(n, len(g)), replace=False)].assign(stratum=f"1:{m}"))
    for (s, k), g in cmp_[cmp_["compare"].isin(["agree", "new_only", "old_longer", "old_shorter", "old_only"])] \
            .groupby(["section", "compare"]):
        n = 5 if k == "agree" else 8
        picks.append(g.iloc[rng.choice(len(g), min(n, len(g)), replace=False)].assign(stratum=f"{s}:{k}"))
    smp = pd.concat(picks, ignore_index=True)
    smp["section"] = smp["section"].astype(str)
    txt = text_lookup(cfg, set(zip(smp.cik, smp.fiscal_year, smp.section)))
    smp["new_head"] = [txt.get(k, "")[:300].replace("\n", " ⏎ ") for k in zip(smp.cik, smp.fiscal_year, smp.section)]
    smp["new_tail"] = [txt.get(k, "")[-300:].replace("\n", " ⏎ ") for k in zip(smp.cik, smp.fiscal_year, smp.section)]
    keep = ["stratum", "section", "cik", "fiscal_year", "company_name", "method", "char_count", "old_bytes",
            "ratio", "flags", "new_head", "new_tail", "edgar_url"]
    smp[[k for k in keep if k in smp.columns]].to_csv(res / "review_sample.csv", index=False)
    print(f"\nreview sample: {len(smp)} rows")


if __name__ == "__main__":
    main()
