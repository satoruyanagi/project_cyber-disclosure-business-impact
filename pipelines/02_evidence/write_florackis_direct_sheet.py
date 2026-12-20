"""全件照合の結果を結果スプレッドシートへ書き出す（florackis_direct_summary / _matches / _ledger / _report を全置換）。

認証と書き込みは pipelines/01_sections/write_sheet.py の既存処理（gspread）を使う。
容量: シート全体は 1,000 万セルまで。明細（matches）は 1C を全件載せ、1A は CSV のみ（results/.../florackis_direct_matches.csv）。
実行: python3 write_florackis_direct_sheet.py [--check-only]
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time
import pathlib

import pandas as pd

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[0] / "common"), str(HERE.parents[0] / "01_sections")]
from common import ROOT, load_cfg  # noqa: E402
from write_sheet import client  # noqa: E402

INT_COLS = {"sentence_count", "has_direct_disclosure", "matched_sentence_count", "matched_word_count",
            "sentence_number", "word_count", "fiscal_year", "n_registrants", "list_words"}
LIMIT = 10_000_000


def val(v, col):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    if col in INT_COLS:
        return int(v)
    if isinstance(v, (bool,)) or str(v) in ("True", "False") and col in ("in_main_analysis", "measured", "required_1c"):
        return str(v).upper()
    return v.item() if hasattr(v, "item") else v


def put(ws, df, chunk=4000):
    ws.clear()
    ws.resize(rows=len(df) + 1, cols=len(df.columns))
    rows = [list(df.columns)] + [[val(v, c) for v, c in zip(r, df.columns)] for r in df.itertuples(index=False)]
    for i in range(0, len(rows), chunk):
        for attempt in range(8):
            try:
                ws.update(rows[i:i + chunk], f"A{i + 1}", value_input_option="RAW")
                break
            except Exception as e:  # noqa: BLE001  レート制限などは待って再試行
                if attempt == 7:
                    raise
                time.sleep(20 * (attempt + 1))
        time.sleep(1.2)
    ws.freeze(rows=1)
    ws.format("1:1", {"textFormat": {"bold": True}})
    print(f"  {ws.title}: {len(df)} rows x {len(df.columns)} cols", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check-only", action="store_true")
    a = ap.parse_args()
    cfg = load_cfg()
    fd = cfg["florackis_direct"]
    R = ROOT / fd["out"]
    str_cols = lambda p: pd.read_csv(p, dtype=str, keep_default_na=False)
    summ = str_cols(R / "florackis_direct_summary.csv")
    mat = str_cols(R / "florackis_direct_matches.csv")
    led = str_cols(R / "processing_ledger.csv")
    rep = pd.read_csv(R / "report_by_fy_item.csv")
    mat1c = mat[mat.item == "1C"].reset_index(drop=True)
    tabs = {"florackis_direct_summary": summ, "florackis_direct_matches": mat1c,
            "florackis_direct_ledger": led, "florackis_direct_report": rep}
    sh = client(os.path.expanduser(cfg["export"]["gspread_token"]), False).open_by_key(cfg["export"]["spreadsheet_id"])
    cur = {w.title: w.row_count * w.col_count for w in sh.worksheets()}
    need = sum((len(d) + 1) * len(d.columns) for d in tabs.values())
    base = sum(v for k, v in cur.items() if k not in tabs)
    print(f"他タブ {base:,} + 本件 {need:,} = {base + need:,} / {LIMIT:,}", flush=True)
    if base + need > LIMIT:
        raise SystemExit("容量超過")
    if a.check_only:
        return
    for title, df in tabs.items():
        try:
            ws = sh.worksheet(title)
        except Exception:  # noqa: BLE001
            ws = sh.add_worksheet(title, rows=len(df) + 1, cols=len(df.columns))
        put(ws, df)
    print("done", flush=True)


if __name__ == "__main__":
    main()
