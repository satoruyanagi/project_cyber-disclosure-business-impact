"""results/{run}/firm_list.csv を Google スプレッドシートへ書き出す（list シートは全置換）。

設定: config.yaml の export（spreadsheet_id, list_sheet, columns_sheet, gspread_token）。
認証: 既存の gspread 認証（authorized_user.json）を使う。期限切れなら --reauth でブラウザ同意をやり直す
      （同じファイルの client_id で InstalledAppFlow を起動し、新しいトークンで上書き）。資格情報は出力しない。
実行は system python3（gspread が入っている）: python3 write_sheet.py [--reauth]
"""
from __future__ import annotations

import argparse
import json
import math
import os

import pandas as pd

import sys, pathlib  # noqa: E401  pipelines/common と pipelines/01_sections を import 先に加える
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import load_cfg, resolve

SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
TEXT_COLS = {"cik", "accession_no", "sic", "ticker", "period_end", "filing_date"}  # 先頭ゼロ・日付を文字列のまま保つ


def client(token_path: str, reauth: bool):
    import gspread
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    info = json.load(open(token_path))
    creds = Credentials.from_authorized_user_info(info, SCOPES)
    if reauth:
        from google_auth_oauthlib.flow import InstalledAppFlow
        conf = {"installed": {"client_id": info["client_id"], "client_secret": info["client_secret"],
                              "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                              "token_uri": info.get("token_uri", "https://oauth2.googleapis.com/token"),
                              "redirect_uris": ["http://localhost"]}}
        creds = InstalledAppFlow.from_client_config(conf, SCOPES).run_local_server(port=0)
        tmp = token_path + ".part"
        with open(tmp, "w") as f:
            f.write(creds.to_json())
        os.chmod(tmp, 0o600)
        os.replace(tmp, token_path)
    elif not creds.valid:
        creds.refresh(Request())
    return gspread.authorize(creds)


def cell(v, col: str):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    if col in TEXT_COLS:
        return str(v)
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v.item() if hasattr(v, "item") else v


def put(sh, title: str, df: pd.DataFrame, chunk: int = 4000) -> None:
    import gspread
    try:
        ws = sh.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title, rows=len(df) + 1, cols=len(df.columns))
    ws.clear()
    ws.resize(rows=len(df) + 1, cols=len(df.columns))
    rows = [list(df.columns)] + [[cell(v, c) for v, c in zip(r, df.columns)] for r in df.itertuples(index=False)]
    for i in range(0, len(rows), chunk):
        ws.update(rows[i:i + chunk], f"A{i + 1}", value_input_option="RAW")
    ws.freeze(rows=1)
    ws.format("1:1", {"textFormat": {"bold": True}})
    print(f"  {title}: {len(df)} rows x {len(df.columns)} cols", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reauth", action="store_true", help="ブラウザで Google の同意をやり直す")
    a = ap.parse_args()
    cfg = load_cfg()
    ex = cfg["export"]
    res = resolve(cfg, cfg["results"])
    df = pd.read_csv(res / "firm_list.csv", dtype={c: str for c in TEXT_COLS})
    cols = pd.read_csv(res / "firm_list_columns.csv", dtype=str)
    sh = client(os.path.expanduser(ex["gspread_token"]), a.reauth).open_by_key(ex["spreadsheet_id"])
    put(sh, ex["list_sheet"], df)
    if ex.get("columns_sheet"):
        put(sh, ex["columns_sheet"], cols)
    print("done", flush=True)


if __name__ == "__main__":
    main()
