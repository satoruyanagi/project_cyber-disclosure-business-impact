"""florackis_direct_matches タブの末尾に Item 1A の明細を追記する（再開可能）。

先に容量を確認する。タブの現在の行数から、どこまで書いたかを判定して続きから書く（何度実行しても同じ結果）。
実行: python3 append_florackis_matches_1a.py [--check-only]
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import pathlib

import pandas as pd

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[0] / "common"), str(HERE.parents[0] / "01_sections")]
from common import ROOT, load_cfg  # noqa: E402
from write_sheet import client  # noqa: E402
from write_florackis_direct_sheet import val, LIMIT  # noqa: E402

TAB = "florackis_direct_matches"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check-only", action="store_true")
    a = ap.parse_args()
    cfg = load_cfg()
    R = ROOT / cfg["florackis_direct"]["out"]
    mat = pd.read_csv(R / "florackis_direct_matches.csv", dtype=str, keep_default_na=False)
    m1c, m1a = mat[mat.item == "1C"].reset_index(drop=True), mat[mat.item == "1A"].reset_index(drop=True)
    full = pd.concat([m1c, m1a], ignore_index=True)           # シートの並び: 1C 全件 → 1A 全件
    sh = client(os.path.expanduser(cfg["export"]["gspread_token"]), False).open_by_key(cfg["export"]["spreadsheetId" if False else "spreadsheet_id"])
    ws = sh.worksheet(TAB)
    cur = {w.title: w.row_count * w.col_count for w in sh.worksheets()}
    final_rows = len(full) + 1
    total_after = sum(v for k, v in cur.items() if k != TAB) + final_rows * len(full.columns)
    print(f"現在 {sum(cur.values()):,} → 追記後 {total_after:,} / {LIMIT:,}（余裕 {LIMIT - total_after:,}）", flush=True)
    if total_after > LIMIT:
        raise SystemExit("容量超過")
    if a.check_only:
        return
    # 書き込み済みの行数（A列の最後の値の位置）で再開位置を決める
    done = len(ws.col_values(1)) - 1                         # 見出し行を除くデータ行数
    if done < len(m1c):
        raise SystemExit(f"1C の明細が {done}/{len(m1c)} 行しか無い。先に書き込みを確認すること")
    if done > len(full):
        raise SystemExit("行数が想定を超えている")
    print(f"書き込み済み {done:,} / {len(full):,} 行", flush=True)
    if ws.row_count < final_rows:
        ws.resize(rows=final_rows, cols=len(full.columns))
    rows = [[val(v, c) for v, c in zip(r, full.columns)] for r in full.iloc[done:].itertuples(index=False)]
    chunk = 4000
    for i in range(0, len(rows), chunk):
        start = done + i + 2                                  # シート上の行番号（1 行目は見出し）
        for attempt in range(8):
            try:
                ws.update(rows[i:i + chunk], f"A{start}", value_input_option="RAW")
                break
            except Exception:  # noqa: BLE001
                if attempt == 7:
                    raise
                time.sleep(20 * (attempt + 1))
        time.sleep(1.2)
        print(f"  A{start} から {len(rows[i:i + chunk])} 行", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
