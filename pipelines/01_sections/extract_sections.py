"""原本 HTML のローカル複製から Item 1 / 1A / 1C を一括抽出する（年単位で再開可能）。

入力: {local_cache}/raw_html/{fy}/{cik}.html.gz（prefetch_raw.py が作成）
出力: {outputs}/{section_dirs[section]}/{fy}.jsonl.gz と {outputs}/index_{fy}.csv、完了印 {outputs}/.done_{fy}
年の原本がすべてローカルにそろっていない年は飛ばす（--allow-partial で強制実行）。
"""
from __future__ import annotations

import argparse
import gzip
import json
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

import sys, pathlib  # noqa: E401  pipelines/common と pipelines/01_sections を import 先に加える
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import inp, load_cfg, report_date_map, resolve, section_path, years
from extractor import EXTRACTOR_VERSION, extract_all
from overrides import apply_flags, apply_override, apply_raw  # 書類単位の終端補正（boundary_overrides.yaml）

SECTIONS: tuple[str, ...] = ()


def work(path: str) -> dict:
    p = Path(path)
    try:
        return {"cik": p.name.split(".")[0], "res": extract_all(gzip.open(p).read(), SECTIONS)}
    except Exception as e:  # noqa: BLE001
        return {"cik": p.name.split(".")[0], "error": repr(e)[:300]}


def init(secs):
    global SECTIONS
    SECTIONS = tuple(secs)


def section_record(section: str, result: dict, before_rule_year: bool) -> dict:
    # before_rule_year: 期末日（不明なら会計年度）が規則の適用日より前。
    # Before the rule, an unnumbered Cybersecurity title can be inside Item 1A.
    if section == "1C" and before_rule_year and result["method"] == "title":
        return {
            **result, "status": "not_found", "method": "", "heading": "",
            "start": None, "end": None, "text": "", "char_count": 0,
            "flags": ["pre_rule_title_only"],
        }
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--procs", type=int, default=8)
    ap.add_argument("--allow-partial", action="store_true")
    ap.add_argument("--force", action="store_true", help="完了済みの年も作り直す")
    a = ap.parse_args()
    cfg = load_cfg()
    secs = cfg["sample"]["sections"]
    rule_year = int(str(cfg["sample"]["applicability_1c"])[:4])
    rule_date = str(cfg["sample"]["applicability_1c"])
    rdates = report_date_map(cfg)      # accession -> 期末日。期末日で判定する（会計年度では FY2023 の期末が規則前の書類を取りこぼす）
    cache = resolve(cfg, cfg["local_cache"]) / "raw_html"
    out = resolve(cfg, cfg["outputs"])
    idx = pd.read_csv(inp(cfg, "raw_index"), dtype=str)
    raw = inp(cfg, "raw_10k")
    for y in years(cfg):
        done = out / f".done_{y}"
        if done.exists() and not a.force:
            print(f"{y}: done, skip", flush=True)
            continue
        expected = sum(1 for d in (raw / str(y)).iterdir() if (d / "10k.html.gz").exists())
        files = sorted(str(p) for p in (cache / str(y)).glob("*.html.gz"))
        if len(files) < expected and not a.allow_partial:
            print(f"{y}: local {len(files)}/{expected}, skip (prefetch 未完了)", flush=True)
            continue
        meta = idx[idx.fiscal_year == str(y)].set_index("cik")[["accession_no", "filing_date", "company_name"]]
        meta = meta[~meta.index.duplicated(keep="last")].to_dict("index")
        t = time.time()
        for s in secs:
            section_path(cfg, s, y).parent.mkdir(parents=True, exist_ok=True)
        fhs = {s: gzip.open(f"{section_path(cfg, s, y)}.part", "wt", encoding="utf-8") for s in secs}
        rows, n_err = [], 0
        with ProcessPoolExecutor(a.procs, initializer=init, initargs=(secs,)) as ex:
            for i, r in enumerate(ex.map(work, files, chunksize=8)):
                m = meta.get(r["cik"], {})
                base = {"cik": r["cik"], "fiscal_year": y, "accession_no": m.get("accession_no"),
                        "filing_date": m.get("filing_date"), "company_name": m.get("company_name"),
                        "extractor_version": EXTRACTOR_VERSION}
                if "error" in r:
                    n_err += 1
                    for s in secs:
                        rows.append({**base, "section": s, "status": "error", "error": r["error"]})
                    continue
                for s in secs:
                    pre = (rdates[base["accession_no"]] < rule_date) if base["accession_no"] in rdates else y < rule_year
                    result = section_record(s, r["res"][s], pre)
                    rec, st = apply_override(s, {**base, "section": s, **result})
                    if st == "needs_raw":
                        rec = apply_raw(rec, gzip.open(cache / str(y) / f"{r['cik']}.html.gz").read())
                    rec = apply_flags(s, rec)
                    fhs[s].write(json.dumps(rec, ensure_ascii=False) + "\n")
                    rows.append({k: (";".join(v) if isinstance(v, list) else v)
                                 for k, v in rec.items() if k != "text"})
                if i % 1000 == 0:
                    print(f"  {y}: {i}/{len(files)}", flush=True)
        for s, fh in fhs.items():
            fh.close()
            Path(f"{section_path(cfg, s, y)}.part").rename(section_path(cfg, s, y))
        index = pd.DataFrame(rows)
        if "1C" in secs and "cyd_coverage" not in index:
            index["cyd_coverage"] = None
        index.to_csv(out / f"index_{y}.csv", index=False)
        done.write_text(f"{len(files)} files, {n_err} errors, {EXTRACTOR_VERSION}")
        print(f"{y}: {len(files)} files, {n_err} errors, {time.time()-t:.0f}s", flush=True)


if __name__ == "__main__":
    main()
