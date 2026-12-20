"""指定した企業の抽出本文（Item 1 / 1A / 1C）を 10-K ごとに .txt へ書き出す（目視確認・共有用）。

使い方: python export_samples.py --name beverage --ciks 0000024545 0000016918 0000014693
出力: {samples}/{name}/{企業名}_{cik}_FY{fy}.txt（samples = experiments/sample_sets/{run_name}。同名は上書き）
各ファイルの先頭に、企業名・FY・accession・期末・各セクションの状態と文字数を書く。
"""
from __future__ import annotations

import argparse
import json
import re

import sys, pathlib  # noqa: E401  pipelines/common と pipelines/01_sections を import 先に加える
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import load_cfg, resolve, iter_section_lines, years

SECS = [("1", "Item 1. Business"), ("1A", "Item 1A. Risk Factors"), ("1C", "Item 1C. Cybersecurity")]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True, help="出力フォルダ名")
    ap.add_argument("--ciks", nargs="+", required=True)
    a = ap.parse_args()
    cfg = load_cfg()
    ciks = {c.zfill(10) for c in a.ciks}
    data = resolve(cfg, cfg["outputs"])
    recs: dict = {}
    for s, _ in SECS:
        for fy in years(cfg):
            for line in iter_section_lines(cfg, s, fy):
                m = re.match(r'\{"cik": "(\d+)"', line)          # 全行を JSON 解析しない（速度）
                if m and m.group(1) not in ciks:
                    continue
                r = json.loads(line)
                if r["cik"] in ciks:
                    recs.setdefault((r["cik"], r["fiscal_year"]), {})[s] = r
    out = resolve(cfg, cfg["samples"]) / a.name
    out.mkdir(parents=True, exist_ok=True)
    for (cik, fy), secs in sorted(recs.items()):
        r0 = next(iter(secs.values()))
        name = re.sub(r"[^A-Za-z0-9]+", "_", r0["company_name"]).strip("_")
        head = [f"company_name: {r0['company_name']}", f"cik: {cik}", f"fiscal_year: {fy}",
                f"accession_no: {r0['accession_no']}", f"filing_date: {r0.get('filing_date')}",
                f"extractor_version: {r0.get('extractor_version')}", ""]
        body = []
        for s, title in SECS:
            r = secs.get(s, {})
            st, n = r.get("status", "missing"), r.get("char_count")
            head.append(f"[{s}] status={st} method={r.get('method')} chars={n if st == 'success' else ''} "
                        f"heading={r.get('heading')!r} flags={';'.join(r.get('flags') or []) if isinstance(r.get('flags'), list) else r.get('flags')}")
            body += ["", "=" * 80, f"{title}  (status={st})", "=" * 80, "",
                     (r.get("text") or "") if st == "success" else "（抽出なし）"]
        p = out / f"{name}_{cik}_FY{fy}.txt"
        p.write_text("\n".join(head + body) + "\n", encoding="utf-8")
        print(p.name, {s: secs.get(s, {}).get("char_count") for s, _ in SECS})
    print(f"{len(recs)} files -> {out}")


if __name__ == "__main__":
    main()
