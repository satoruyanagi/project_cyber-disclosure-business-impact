"""インシデント前後の Item 1A に、本線と同じ関係抽出（relation_extract.py, relation_v1）を適用するラッパー。

本線のコード・プロンプト・検証はそのまま使う。変えるのは入力だけ:
  - 台帳: did_units.csv の処理企業（必要なら対照企業）の直前・直後の 10-K（Item 1A）
  - 本文: FY2017-2021 は data/01_sections/fy2017_2021/item1a、FY2022-2025 は本線の data/01_sections/fy2023_2025/item1a
使い方（run-name を変えれば別の実行になる。再開は同じ run-name で run を再実行）:
  python relation_ext.py --run-name relation_v1_incident_sample10 --group treated --sample 5 --stage build
  python relation_ext.py --run-name relation_v1_incident_sample10 --stage run
  python relation_ext.py --run-name relation_v1_incident_sample10 --stage aggregate
  --group treated|controls|both  --sample N: 処理企業N社（直前・直後の2書類ずつ、seed固定）。省略で全件
"""
from __future__ import annotations

import argparse
import csv
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = HERE.parents[1]
sys.path.insert(0, str(PKG / "pipelines" / "05_risk_impact"))
import relation_extract as R  # noqa: E402

EXT_DIR = PKG / "data" / "01_sections" / "fy2017_2021" / "item1a"
MAIN_IDX = PKG / "data" / "01_sections" / "fy2023_2025"
OUT = PKG / "results" / "incident_extension"
LEDGER_COLS = ["accession_no", "item", "fiscal_year", "ciks", "tickers", "n_registrants", "required_1c", "list_status",
               "list_flags", "list_words", "item_status", "in_main_analysis", "measured", "run_scope", "source_url",
               "status_reason", "note", "exception"]

_orig_section_files = R.section_files


def section_files(item, fy):
    if fy <= 2021:
        return [EXT_DIR / f"{fy}.jsonl.gz"]
    return _orig_section_files(item, fy)


R.section_files = section_files


def accession(cik: str, fy: int, cache={}):
    if fy <= 2021:
        return f"ext-{fy}-{cik}"
    if fy not in cache:
        cache[fy] = {r["cik"].zfill(10): r["accession_no"] for r in csv.DictReader(open(MAIN_IDX / f"index_{fy}.csv"))
                     if r["section"] == "1A" and r["status"] == "success"}
    return cache[fy][cik]


def pick_units(group: str, sample: int | None, seed: int):
    units = list(csv.DictReader(open(OUT / "did_units.csv")))
    rnd = random.Random(seed)
    if sample:
        units = rnd.sample(units, sample)
    return units


def build_ledger(name: str, group: str, sample: int | None, seed: int) -> Path:
    units = pick_units(group, sample, seed)
    filings = {}
    for u in units:
        for fy, role in ((int(u["p"]), "pre"), (int(u["q"]), "post")):
            filings[(u["cik"], fy)] = ("treated", role)
    if group in ("controls", "both"):
        # 対照企業は did_units の対応づけを再現するため incident_did の関数を使う
        sys.path.insert(0, str(HERE))
        import incident_did as D
        fyd = D.load_firm_year()
        touched = set()
        raise SystemExit("controls は未実装（案C を承認された後に追加する）")
    rows = []
    for (cik, fy), (grp, role) in sorted(filings.items()):
        rows.append({**{c: "" for c in LEDGER_COLS}, "accession_no": accession(cik, fy), "item": "1A", "fiscal_year": str(fy),
                     "ciks": cik, "required_1c": "FALSE", "item_status": "body_present", "in_main_analysis": "TRUE",
                     "measured": "TRUE", "run_scope": name, "status_reason": f"incident_{grp}_{role}"})
    p = OUT / f"llm_ledger_{name}.csv"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, LEDGER_COLS)
        w.writeheader()
        w.writerows(rows)
    print(f"台帳 {p.name}: {len(rows)} 書類（処理企業 {len(units)} 社）")
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--stage", required=True, choices=["build", "run", "verify", "aggregate"])
    ap.add_argument("--group", default="treated", choices=["treated", "controls", "both"])
    ap.add_argument("--sample", type=int)
    ap.add_argument("--seed", type=int, default=20261203)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--only-item")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--wait-min", type=int, default=20)
    a = ap.parse_args()
    if a.stage == "build":
        ledger = build_ledger(a.run_name, a.group, a.sample, a.seed)
        R.CFG["ledger"]["processing_ledger"] = str(ledger)
    ns = argparse.Namespace(run_name=a.run_name, filter_file=None, years=list(range(2017, 2026)), items=["1A"],
                            only_item=a.only_item, limit=a.limit, work_root=None, loop=a.loop, wait_min=a.wait_min)
    R.WORK_ROOT = None
    {"build": R.stage_build, "run": R.stage_run, "verify": R.stage_verify, "aggregate": R.stage_aggregate}[a.stage](ns)


if __name__ == "__main__":
    main()
