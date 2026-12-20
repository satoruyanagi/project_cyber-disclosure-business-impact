"""期末日が規則適用日より前の title 方式 1C を not_found にする（再抽出なし・再実行しても同じ）。
extract_sections.section_record と同じ規則を、抽出済みの {outputs}/item1c/{fy}.jsonl.gz・index_{fy}.csv・derived/words_{fy}.csv に当てる。
原本は {outputs}/derived/backup_pre_rule_title/ に初回だけ退避する。"""
from __future__ import annotations

import gzip, json, shutil, sys, pathlib
import pandas as pd

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import iter_section_lines, load_cfg, report_date_map, resolve, section_path, years
from extract_sections import section_record


def main() -> None:
    cfg = load_cfg()
    out = resolve(cfg, cfg["outputs"])
    rule_date = str(cfg["sample"]["applicability_1c"])
    rd = report_date_map(cfg)
    bak = out / "derived" / "backup_pre_rule_title"
    bak.mkdir(parents=True, exist_ok=True)
    log = []
    for fy in years(cfg):
        sp, ip, wp = section_path(cfg, "1C", fy), out / f"index_{fy}.csv", out / "derived" / f"words_{fy}.csv"
        recs, hit = [], []
        for line in iter_section_lines(cfg, "1C", fy):
            r = json.loads(line)
            if r["status"] == "success" and r["method"] == "title" and rd.get(r["accession_no"], "9") < rule_date:
                r = section_record("1C", r, True)
                hit.append((r["cik"], r["accession_no"]))
            recs.append(r)
        if not hit:
            continue
        for p in (sp, ip, wp):
            if not (bak / f"{fy}_{p.name}").exists():
                shutil.copy2(p, bak / f"{fy}_{p.name}")
        tmp = sp.with_name(sp.name + ".part")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            for r in recs:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp.replace(sp)
        ix, wd = pd.read_csv(ip, dtype=str), pd.read_csv(wp, dtype=str)
        for cik, acc in hit:
            m = (ix.section == "1C") & (ix.cik == cik) & (ix.accession_no == acc)
            assert m.sum() == 1
            ix.loc[m, ["status", "method", "heading", "start", "end", "char_count"]] = ["not_found", "", "", "", "", "0"]
            ix.loc[m, "flags"] = "pre_rule_title_only"
            wd.loc[wd.cik == cik, "item1c_words"] = ""
            log.append((fy, cik, acc))
        ix.to_csv(ip, index=False); wd.to_csv(wp, index=False)
        print(f"{fy}: {len(hit)} records", flush=True)
    if log:
        pd.DataFrame(log, columns=["fiscal_year", "cik", "accession_no"]).to_csv(bak / "log.csv", index=False)


if __name__ == "__main__":
    main()
