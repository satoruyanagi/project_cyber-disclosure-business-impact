"""決算期末（reportDate）を SEC submissions API から取得する（再開可能）。

対象: data/{run_name}/index_*.csv の accession のうち、既存の report_dates（inputs.report_dates,
      item1c_study が FY2023–2025 分を取得済み）に無いもの。FY2022 の追加に伴い作成。
出力: inputs.report_dates_extra（既定 {local_cache}/sec/report_dates.jsonl）に CIK 単位で追記。
      形式は既存と同じ {"cik", "acc": {accession: [form, reportDate, filingDate]}, "missing": [...]}。
      取得済み CIK はスキップするので、中断しても再実行で続きから取る。
User-Agent は config の edgar_config から読む（出力・ログには書かない）。
"""
from __future__ import annotations

import argparse
import glob
import json
import threading
import time

import pandas as pd
import yaml

import sys, pathlib  # noqa: E401  pipelines/common と pipelines/01_sections を import 先に加える
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import ROOT, inp, load_cfg, report_date_map, resolve
from fetch_sec_meta import get_json
from concurrent.futures import ThreadPoolExecutor


def table(block: dict) -> dict:
    return {a: (f, rd, fd) for a, f, rd, fd in zip(
        block.get("accessionNumber", []), block.get("form", []),
        block.get("reportDate", []), block.get("filingDate", []))}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--rate", type=float, default=0.5, help="各スレッドのリクエスト間隔（秒）。4並列で 10 req/s 未満")
    a = ap.parse_args()
    cfg = load_cfg()
    ua = yaml.safe_load(open(ROOT / cfg["edgar_config"]))["edgar"]["user_agent"]
    data = resolve(cfg, cfg["outputs"])
    ix = pd.concat([pd.read_csv(f, dtype=str, usecols=["cik", "accession_no", "filing_date"])
                    for f in glob.glob(str(data / "index_*.csv"))]).dropna().drop_duplicates()
    have = report_date_map(cfg)
    ix = ix[~ix.accession_no.isin(have)]
    need = ix.groupby("cik").accession_no.apply(set).to_dict()
    oldest = ix.groupby("cik").filing_date.min().to_dict()

    out = inp(cfg, "report_dates_extra")
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists():
        done = {json.loads(l)["cik"] for l in out.read_text().splitlines() if l.strip()}
    todo = [c for c in sorted(need) if c not in done]
    print(f"report dates: {len(ix)} accessions missing, {len(done)} CIK cached, {len(todo)} CIK to fetch", flush=True)

    def one(cik: str) -> dict:
        time.sleep(a.rate)
        js = get_json(f"https://data.sec.gov/submissions/CIK{cik.zfill(10)}.json", ua)
        rec = {"cik": cik, "acc": {}, "missing": []}
        if not js:
            rec["missing"] = sorted(need[cik])
            return rec
        t = table(js.get("filings", {}).get("recent", {}))
        for f in js.get("filings", {}).get("files", []):
            if need[cik] <= t.keys():
                break
            if f.get("filingTo", "9999") < oldest[cik]:
                continue
            time.sleep(a.rate)
            t.update(table(get_json(f"https://data.sec.gov/submissions/{f['name']}", ua) or {}))
        for acc in need[cik]:
            if acc in t:
                rec["acc"][acc] = t[acc]
            else:
                rec["missing"].append(acc)
        return rec

    lock = threading.Lock()
    with open(out, "a") as fh, ThreadPoolExecutor(max_workers=a.threads) as ex:
        for i, rec in enumerate(ex.map(one, todo)):
            with lock:
                fh.write(json.dumps(rec) + "\n")
                fh.flush()
            if i % 500 == 0:
                print(f"  {i}/{len(todo)}", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
