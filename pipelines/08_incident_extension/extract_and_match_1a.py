"""FY2017-2021 の Item 1A を原本HTMLから v3 抽出器で再抽出し、Florackis 直接記述 D01-D06 で照合する。

目的: インシデント前後比較（拡張分析）の前期間データ。FY2022-2025 の本線と同じ抽出器(v3)・同じ照合規則を使う。
入力:  data/00_raw_10k/{fy}/{cik}/10k.html.gz     （Drive raw_10k のダウンロード）
       reference/us_panel.csv                      （filing_date の参照のみ。文数などの値は使わない）
出力:  data/01_sections/fy2017_2021/item1a/{fy}.jsonl.gz  と index_{fy}.csv
       results/florackis_direct/ext_fy2017_2021/{summary,matches}_{fy}.csv
本線との違い（本文の限界に書くこと）:
  - 提出番号が不明のため accession_no は "ext-{fy}-{cik}" の仮キー。filing_date は us_panel から。
  - boundary_overrides / flag_overrides（提出番号単位の目視補正）は適用していない。
  - item_status は list の旗(incorp_ref / not_applicable)なしで、本文の語数・手掛かり語のみで判定。
使い方: python extract_and_match_1a.py --fy 2017 [--procs 8] [--limit N]
"""
from __future__ import annotations

import argparse
import csv
import gzip
import importlib.util
import json
import pathlib
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor

PKG = pathlib.Path(__file__).resolve().parents[2]            # form10k_sections/
sys.path.insert(0, str(PKG / "pipelines" / "01_sections"))
from extractor import EXTRACTOR_VERSION, extract_all          # noqa: E402

RAW = PKG / "data" / "00_raw_10k"
OUT_SEC = PKG / "data" / "01_sections" / "fy2017_2021"
OUT_RES = PKG / "results" / "florackis_direct" / "ext_fy2017_2021"
RULES = PKG / "reference" / "taxonomies" / "florackis" / "florackis_direct_v1.csv"
MATCHER = PKG / "pipelines" / "02_evidence" / "match_florackis_direct.py"
PANEL = PKG / "reference" / "us_panel.csv"

# 本線 run_florackis_direct_full.py と同じ閾値・手掛かり語
CUE = re.compile(r"\b(?:refer(?:red)?\s+to|see|incorporated|found\s+in|set\s+forth|included\s+in|provided\s+(?:in|under)"
                 r"|contained\s+in|discussed\s+in|appears?\s+(?:in|under))\b", re.I)
NEG = re.compile(r"none|omitted|not|n/a|applicable", re.I)
HEADING_ONLY_MAX, REFERENCE_ONLY_MAX = 5, 60
SHORT_CHARS = 2000   # Aikawa 指標の算出対象と同じ基準（抽出本文2,000文字未満は短文）

_M = None
_RULES = None


def _load_matcher():
    spec = importlib.util.spec_from_file_location("match_florackis_direct", MATCHER)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _init():
    global _M, _RULES
    _M = _load_matcher()
    _RULES = _M.load_rules(RULES)


def item_status(status: str, text: str) -> str:
    if status != "success":
        return "unmeasured_extraction_failed"
    words = len(_M.WORD.findall(text))
    body = " ".join(x for x in text.split("\n")[1:] if x.strip())
    if words <= HEADING_ONLY_MAX and not NEG.search(text):
        return "heading_only"
    nsent = sum(1 for _ in _M.iter_sentences(text))
    if words <= REFERENCE_ONLY_MAX and CUE.search(body) and nsent <= 3:
        return "reference_only"
    return "body_present"


def work(job):
    fy, cik, path = job
    base = {"cik": cik, "fiscal_year": fy}
    try:
        res = extract_all(gzip.open(path).read(), ("1A",))["1A"]
    except Exception as e:  # noqa: BLE001
        return {**base, "status": "error", "error": repr(e)[:300]}, [], None
    status = res["status"]
    text = res.get("text") or ""
    rec = {**base, "section": "1A", "extractor_version": EXTRACTOR_VERSION, **res}
    ist = item_status(status, text)
    n = mc = mw = 0
    ev = []
    if ist in ("body_present", "reference_only"):
        for n, s in enumerate(_M.iter_sentences(text, False), 1):
            hits = [r.rule_id for r in _RULES if r.matches(s.translate(_M.DASHES))]
            if hits:
                w = len(_M.WORD.findall(s))
                mc += 1
                mw += w
                ev.append([f"ext-{fy}-{cik}", cik, fy, n, "|".join(hits), w, s])
    summ = {"key": f"ext-{fy}-{cik}", "cik": cik, "fiscal_year": fy, "item": "1A", "item_status": ist,
            "extract_status": status, "char_count": rec.get("char_count") or len(text),
            "short_lt2000": int((rec.get("char_count") or len(text)) < SHORT_CHARS),
            "sentence_count": n, "has_direct_disclosure": int(mc > 0), "matched_sentence_count": mc,
            "matched_word_count": mw, "word_count": len(_M.WORD.findall(text))}
    return rec, ev, summ


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fy", type=int, required=True)
    ap.add_argument("--procs", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    fy = str(a.fy)
    d = RAW / fy
    if not d.is_dir():
        sys.exit(f"{d} がありません（zip を解凍してください）")
    done = OUT_SEC / f".done_{fy}"
    if done.exists() and not a.force and not a.limit:
        print(f"{fy}: done, skip（--force で作り直し）")
        return
    jobs = [(fy, c, str(d / c / "10k.html.gz")) for c in sorted(p.name for p in d.iterdir())
            if (d / c / "10k.html.gz").exists()]
    if a.limit:
        jobs = jobs[: a.limit]
    fdate = {}
    with open(PANEL, newline="") as f:
        for r in csv.DictReader(f):
            if r["fiscal_year"] == fy:
                fdate[r["cik"].zfill(10)] = r["filing_date"]
    out_sec = OUT_SEC / "item1a"
    out_sec.mkdir(parents=True, exist_ok=True)
    OUT_RES.mkdir(parents=True, exist_ok=True)
    tag = f"{fy}" + (f"_limit{a.limit}" if a.limit else "")
    t = time.time()
    index, summaries, matches = [], [], []
    with gzip.open(out_sec / f"{tag}.jsonl.gz", "wt", encoding="utf-8") as fh, \
            ProcessPoolExecutor(a.procs, initializer=_init) as ex:
        for i, (rec, ev, summ) in enumerate(ex.map(work, jobs, chunksize=8)):
            rec["accession_no"] = f"ext-{fy}-{rec['cik']}"
            rec["filing_date"] = fdate.get(rec["cik"].zfill(10), "")
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            index.append({k: v for k, v in rec.items() if k != "text"})
            if summ:
                summ["filing_date"] = rec["filing_date"]
                summaries.append(summ)
                matches.extend(ev)
            if i % 500 == 0:
                print(f"  {fy}: {i}/{len(jobs)}", flush=True)

    def dump(path, rows, cols):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows(rows)

    cols_i = sorted({k for r in index for k in r})
    dump(OUT_SEC / f"index_{tag}.csv", [[(";".join(v) if isinstance(v := r.get(c), list) else v) for c in cols_i] for r in index], cols_i)
    cols_s = list(summaries[0].keys()) if summaries else []
    dump(OUT_RES / f"summary_{tag}.csv", [[r[c] for c in cols_s] for r in summaries], cols_s)
    dump(OUT_RES / f"matches_{tag}.csv", matches, ["key", "cik", "fiscal_year", "sentence_number", "rule_ids", "word_count", "sentence"])
    n_err = sum(1 for r in index if r.get("status") == "error")
    if not a.limit:
        done.write_text(f"{len(jobs)} files, {n_err} errors, {EXTRACTOR_VERSION}")
    print(f"{fy}: {len(jobs)} files, {n_err} errors, {time.time()-t:.0f}s")


if __name__ == "__main__":
    main()
