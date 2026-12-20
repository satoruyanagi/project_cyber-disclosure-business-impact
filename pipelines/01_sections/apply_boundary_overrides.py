"""boundary_overrides.yaml の補正を、抽出済みの成果物へ当てる（再抽出なし・何度実行しても同じ結果）。

対象: {outputs}/item1c/{fy}.jsonl.gz の本文・終端、{outputs}/index_{fy}.csv の char_count/end/flags 付随列、
      {outputs}/derived/words_{fy}.csv の item1c_words。
原本は {outputs}/derived/backup_pre_override/ に初回だけ退避する。
このあと build_firm_list.py を実行すると firm_list.csv に反映される。
"""
from __future__ import annotations

import gzip
import json
import shutil
import sys
import pathlib

import pandas as pd

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import iter_section_lines, load_cfg, resolve, section_path, years
from overrides import apply_override, apply_raw, load

SEC = "1C"


def main() -> None:
    cfg = load_cfg()
    out = resolve(cfg, cfg["outputs"])
    cache = resolve(cfg, cfg["local_cache"]) / "raw_html"
    bak = out / "derived" / "backup_pre_override"
    bak.mkdir(parents=True, exist_ok=True)
    fys = sorted({o["fiscal_year"] for o in load() if o["section"] == SEC})
    log = []
    for fy in years(cfg):
        if fy not in fys:
            continue
        sp = section_path(cfg, SEC, fy)
        ip, wp = out / f"index_{fy}.csv", out / "derived" / f"words_{fy}.csv"
        for p in (sp, ip, wp):
            if not (bak / p.name).exists():
                shutil.copy2(p, bak / f"{p.name}" if p != sp else bak / f"item1c_{p.name}")
        recs, changed = [], {}
        for line in iter_section_lines(cfg, SEC, fy):
            r = json.loads(line)
            new, st = apply_override(SEC, r)
            if st == "needs_raw":
                new = apply_raw(r, gzip.open(cache / str(fy) / f"{r['cik']}.html.gz").read())
                st = "applied"
            if st in ("applied",):
                changed[(r["cik"], r["accession_no"])] = (len(r["text"]), len(new["text"]), len(r["text"].split()), len(new["text"].split()))
            if st in ("guard_mismatch", "marker_missing"):
                print(f"WARN {fy} {r['cik']} {r['accession_no']}: {st}", flush=True)
            recs.append(new)
        if changed:
            tmp = sp.with_name(sp.name + ".part")
            with gzip.open(tmp, "wt", encoding="utf-8") as fh:
                for r in recs:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            tmp.replace(sp)
            ix = pd.read_csv(ip, dtype=str)
            wd = pd.read_csv(wp, dtype=str)
            for (cik, acc), (c0, c1, w0, w1) in changed.items():
                m = (ix.section == SEC) & (ix.cik == cik) & (ix.accession_no == acc)
                assert m.sum() == 1, (fy, cik, acc, m.sum())
                ix.loc[m, "char_count"] = str(c1)
                new = next(r for r in recs if r["cik"] == cik and r["accession_no"] == acc)
                ix.loc[m, "end"] = str(float(new["end"]))
                ix.loc[m, "start"] = str(float(new["start"]))
                ix.loc[m, "method"] = new["method"]
                ix.loc[m, "flags"] = ";".join(new["flags"])
                ix.loc[m, "cyd_coverage"] = "" if new.get("cyd_coverage") is None else str(new["cyd_coverage"])
                wm = wd.cik == cik
                assert wm.sum() == 1
                wd.loc[wm, "item1c_words"] = str(w1)
                log.append((fy, cik, acc, c0, c1, w0, w1))
            ix.to_csv(ip, index=False)
            wd.to_csv(wp, index=False)
        print(f"{fy}: {len(changed)} records patched", flush=True)
    if log:   # 追記（再実行で何も変わらないときは上書きしない）
        lp = out / "derived" / "boundary_override_log.csv"
        new = pd.DataFrame(log, columns=["fiscal_year", "cik", "accession_no", "chars_before", "chars_after",
                                         "words_before", "words_after"])
        pd.concat([pd.read_csv(lp, dtype=str), new.astype(str)]) .to_csv(lp, index=False) if lp.exists() else new.to_csv(lp, index=False)


if __name__ == "__main__":
    main()
