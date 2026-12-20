"""flag_overrides.yaml の旗を抽出済み成果物（item1c の jsonl.gz と index_{fy}.csv）へ追加する。何度実行しても同じ。
原本は {outputs}/derived/backup_flags/ に初回だけ退避する。このあと build_firm_list.py を実行する。"""
from __future__ import annotations
import gzip, json, shutil, sys, pathlib
import pandas as pd
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import iter_section_lines, load_cfg, resolve, section_path
from overrides import apply_flags, load_flags


def main() -> None:
    cfg = load_cfg(); out = resolve(cfg, cfg["outputs"]); bak = out / "derived" / "backup_flags"; bak.mkdir(parents=True, exist_ok=True)
    for fy in sorted({o["fiscal_year"] for o in load_flags()}):
        sp, ip = section_path(cfg, "1C", fy), out / f"index_{fy}.csv"
        recs, n = [], 0
        for line in iter_section_lines(cfg, "1C", fy):
            r = json.loads(line); new = apply_flags("1C", r)
            n += new["flags"] != r.get("flags"); recs.append(new)
        if not n:
            continue
        for p in (sp, ip):
            if not (bak / f"{fy}_{p.name}").exists():
                shutil.copy2(p, bak / f"{fy}_{p.name}")
        tmp = sp.with_name(sp.name + ".part")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            for r in recs: fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp.replace(sp)
        ix = pd.read_csv(ip, dtype=str).fillna("")
        for r in recs:
            if r["status"] == "success":
                m = (ix.section == "1C") & (ix.cik == r["cik"]) & (ix.accession_no == r["accession_no"])
                ix.loc[m, "flags"] = ";".join(r["flags"])
        ix.to_csv(ip, index=False); print(f"{fy}: {n} records", flush=True)

if __name__ == "__main__":
    main()
