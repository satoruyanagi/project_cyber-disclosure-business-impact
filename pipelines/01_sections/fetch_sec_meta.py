"""企業属性（SIC 等）を SEC submissions API から取得する（再開可能）。

対象: data/{run_name}/index_*.csv に出てくる CIK。
キャッシュ: {local_cache}/sec/submissions_meta.jsonl（CIK 単位で追記。取得済みはスキップ）
注意: submissions API の属性は「取得時点」の値（SIC・州・社名など）。各 10-K 提出時点の値ではない。
      提出時点の属性（提出者区分・小規模会社など）は build_firm_list.py が各 10-K の dei タグから取る。
User-Agent は config の edgar_config から読む（出力・ログには書かない）。
"""
from __future__ import annotations

import argparse
import glob
import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import yaml

import sys, pathlib  # noqa: E401  pipelines/common と pipelines/01_sections を import 先に加える
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import ROOT, load_cfg, resolve

KEEP = ["name", "sic", "sicDescription", "ownerOrg", "category", "entityType", "stateOfIncorporation",
        "fiscalYearEnd", "tickers", "exchanges"]


def get_json(url: str, ua: str, retries: int = 5):
    for k in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(2 ** k)
        except Exception:  # noqa: BLE001
            time.sleep(2 ** k)
    raise RuntimeError(f"failed: {url}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--rate", type=float, default=0.5, help="各スレッドのリクエスト間隔（秒）。4並列で 10 req/s 未満")
    a = ap.parse_args()
    cfg = load_cfg()
    ua = yaml.safe_load(open(ROOT / cfg["edgar_config"]))["edgar"]["user_agent"]
    data = resolve(cfg, cfg["outputs"])
    ciks = sorted({c for f in glob.glob(str(data / "index_*.csv"))
                   for c in pd.read_csv(f, dtype=str, usecols=["cik"]).cik})
    out = resolve(cfg, cfg["local_cache"]) / "sec" / "submissions_meta.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists():
        done = {json.loads(l)["cik"] for l in out.read_text().splitlines() if l.strip()}
    todo = [c for c in ciks if c not in done]
    print(f"sec meta: {len(done)} cached, {len(todo)} to fetch", flush=True)
    lock = threading.Lock()
    n = [0]

    def one(cik: str) -> None:
        time.sleep(a.rate)
        js = get_json(f"https://data.sec.gov/submissions/CIK{cik.zfill(10)}.json", ua) or {}
        rec = {"cik": cik, **{k: js.get(k) for k in KEEP}, "fetched": time.strftime("%Y-%m-%d")}
        with lock:
            with open(out, "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n[0] += 1
            if n[0] % 500 == 0:
                print(f"  {n[0]}/{len(todo)}", flush=True)

    with ThreadPoolExecutor(a.threads) as ex:
        list(ex.map(one, todo))
    print("done", flush=True)


if __name__ == "__main__":
    main()
