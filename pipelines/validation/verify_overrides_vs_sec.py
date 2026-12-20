"""boundary_overrides.yaml の対象書類について、SEC EDGAR の主提出HTMLとローカル原本が同一かを照合する。
SEC 側の末尾に配信用スクリプトが付くことがあるため、末尾の </body></html> 手前までを比較する。
出力: results/{run}/item1c_override_source_check.csv（原文URL・サイズ・一致）。"""
from __future__ import annotations

import gzip, os, sys, time, pathlib
import pandas as pd, requests, yaml

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import ROOT, load_cfg, resolve
from overrides import load

cfg = load_cfg()
ua = yaml.safe_load(open(ROOT / cfg["edgar_config"]))
def find(d):
    for k, v in d.items():
        if k == "user_agent": return v
        if isinstance(v, dict) and (r := find(v)): return r
H = {"User-Agent": find(ua)}
cache = resolve(cfg, cfg["local_cache"]) / "raw_html"
seen, rows = {}, []
for o in load():
    ciks = [o["cik"]] if o["cik"] != "*" else [o["accession_no"].split("-")[0].zfill(10)]
    cik, acc = ciks[0], o["accession_no"]
    if (acc, cik) in seen: continue
    nd = acc.replace("-", "")
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{nd}/"
    items = requests.get(base + "index.json", headers=H, timeout=60).json()["directory"]["item"]
    name = max([i for i in items if i["name"].endswith(".htm")], key=lambda i: int(i["size"] or 0))["name"]
    b = requests.get(base + name, headers=H, timeout=300).content
    loc = gzip.open(cache / str(o["fiscal_year"]) / f"{cik}.html.gz").read()
    tail = len(b"</body></html>\n")
    same = b[: len(loc) - tail] == loc[: len(loc) - tail]
    rows.append(dict(fiscal_year=o["fiscal_year"], accession_no=acc, cik=cik, source_url=base + name,
                     sec_bytes=len(b), local_bytes=len(loc), identical_to_body=same))
    seen[(acc, cik)] = 1
    time.sleep(0.3)
df = pd.DataFrame(rows)
out = resolve(cfg, cfg["results"]) / "item1c_override_source_check.csv"
df.to_csv(out, index=False)
print(df.identical_to_body.value_counts().to_dict(), len(df), out)
