"""抽出結果の企業×年度リスト（1 行 = 10-K 1 件）を作る。論文の基礎表・Appendix 用。

入力（すべて既存の成果物。再抽出はしない）
- data/{run}/index_*.csv               抽出の索引（文字数・状態・方式・フラグ・cyd 照合）
- data/01_sections/{run}/item1*/*.jsonl.gz    本文（語数の計算だけに使う）
- {local_cache}/raw_html/{fy}/{cik}.html.gz   原本（表紙の dei タグ = 提出時点の属性）
- report_dates.jsonl                   決算期末（SEC submissions）
- {local_cache}/sec/submissions_meta.jsonl    SIC など（fetch_sec_meta.py。取得時点の値）
- raw_index                            ticker（既存パイプラインの索引）
- results/{run}/compare_old.csv        既存抽出との突き合わせ区分・EDGAR URL

中間（再開用, data/{run}/derived/。既にあれば再計算しない。--force で作り直す）
- dei_{fy}.csv, words_{fy}.csv
出力: results/{run}/firm_list.csv, results/{run}/firm_list_columns.csv（列の定義）
"""
from __future__ import annotations

import argparse
import glob
import gzip
import html
import json
import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

import sys, pathlib  # noqa: E401  pipelines/common と pipelines/01_sections を import 先に加える
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import inp, load_cfg, report_date_map, resolve, iter_section_lines, years
from auditor_names import build_map as auditor_map

SECS = {"1": "item1", "1A": "item1a", "1C": "item1c"}
DEI_RE = re.compile(rb'<ix:(nonNumeric|nonFraction)\b([^>]*?\bname="dei:(\w+)"[^>]*)>(.*?)</ix:\1>', re.S)
TAG_RE = re.compile(rb"<[^>]+>")
DEI_FIRST = ["EntityRegistrantName", "EntityFilerCategory", "EntitySmallBusiness", "EntityEmergingGrowthCompany",
             "EntityShellCompany", "IcfrAuditorAttestationFlag", "EntityWellKnownSeasonedIssuer",
             "EntityIncorporationStateCountryCode", "EntityAddressCountry", "EntityAddressStateOrProvince",
             "AuditorName", "AuditorFirmId", "DocumentPeriodEndDate", "AmendmentFlag"]
DEI_MULTI = ["TradingSymbol", "SecurityExchangeName"]
BOOL = ["EntitySmallBusiness", "EntityEmergingGrowthCompany", "EntityShellCompany",
        "IcfrAuditorAttestationFlag", "EntityWellKnownSeasonedIssuer", "AmendmentFlag"]


def to_bool(fmt: str, txt: str):
    if "fixed-true" in fmt or "booleantrue" in fmt:      # 値が書式で固定（表示の ☒ は「No」側の場合がある）
        return True
    if "fixed-false" in fmt or "booleanfalse" in fmt:
        return False
    if any(c in txt for c in "☒☑✓✔■"):
        return True
    if "☐" in txt or "□" in txt:
        return False
    t = txt.strip().lower()
    if t in ("yes", "true", "x"):
        return True
    if t in ("no", "false", ""):
        return False
    return None


def parse_dei(path: str) -> dict:
    b = gzip.open(path).read()
    first: dict = {}
    multi: dict = {k: [] for k in DEI_MULTI}
    float_usd = float_disp = float_scale = None
    for m in DEI_RE.finditer(b):
        attrs, name = m.group(2).decode("utf-8", "replace"), m.group(3).decode()
        txt = html.unescape(TAG_RE.sub(b" ", m.group(4)).decode("utf-8", "replace"))
        txt = " ".join(txt.split())
        if name == "EntityPublicFloat" and float_usd is None:
            num = re.sub(r"[^0-9.]", "", txt)
            if num:
                sc = re.search(r'\bscale="(-?\d+)"', attrs)
                scale = int(sc.group(1) if sc else 0)
                v = float(num) * 10 ** scale
                float_usd = -v if re.search(r'\bsign="-"', attrs) else v
                float_disp, float_scale = float(num), scale
        elif name in DEI_MULTI:
            if txt and txt not in multi[name]:
                multi[name].append(txt)
        elif name in DEI_FIRST and name not in first:
            fmt = (re.search(r'\bformat="([^"]*)"', attrs) or [None, ""])[1]
            if name in BOOL:
                v = to_bool(fmt, txt)
                if v is not None:
                    first[name] = v
            elif txt:
                first[name] = txt
    rec = {k: first.get(k) for k in DEI_FIRST}
    rec.update({k: ";".join(v) or None for k, v in multi.items()})
    rec["EntityPublicFloat"] = float_usd
    rec["PublicFloatDisplayed"], rec["PublicFloatScale"] = float_disp, float_scale
    return rec


def dei_job(args):
    cik, path = args
    try:
        return {"cik": cik, **parse_dei(path)}
    except Exception as e:  # noqa: BLE001
        return {"cik": cik, "dei_error": repr(e)[:200]}


def atomic_csv(df: pd.DataFrame, p: Path) -> None:
    tmp = p.with_suffix(".part")
    df.to_csv(tmp, index=False)
    os.replace(tmp, p)


def build_dei(cfg, fy: int, procs: int, force: bool) -> pd.DataFrame:
    out = resolve(cfg, cfg["outputs"]) / "derived" / f"dei_{fy}.csv"
    if out.exists() and not force:
        return pd.read_csv(out, dtype=str)
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = resolve(cfg, cfg["local_cache"]) / "raw_html" / str(fy)
    jobs = [(Path(p).name.split(".")[0], p) for p in sorted(glob.glob(str(raw / "*.html.gz")))]
    with ProcessPoolExecutor(procs) as ex:
        df = pd.DataFrame(list(ex.map(dei_job, jobs, chunksize=20)))
    df.insert(1, "fiscal_year", fy)
    atomic_csv(df, out)
    print(f"  dei {fy}: {len(df)} (errors {df.get('dei_error', pd.Series(dtype=str)).notna().sum()})", flush=True)
    return pd.read_csv(out, dtype=str)


def build_words(cfg, fy: int, force: bool) -> pd.DataFrame:
    out = resolve(cfg, cfg["outputs"]) / "derived" / f"words_{fy}.csv"
    if out.exists() and not force:
        return pd.read_csv(out, dtype=str)
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for s, pre in SECS.items():
        for line in iter_section_lines(cfg, s, fy):
            r = json.loads(line)
            t = r.get("text") or ""
            rows.append({"cik": r["cik"], "section": s, "words": len(t.split()) if t else None})
    df = pd.DataFrame(rows).pivot(index="cik", columns="section", values="words")
    df.columns = [f"{SECS[c]}_words" for c in df.columns]
    df = df.reset_index()
    df.insert(1, "fiscal_year", fy)
    atomic_csv(df, out)
    print(f"  words {fy}: {len(df)}", flush=True)
    return pd.read_csv(out, dtype=str)


def filer_cat(v) -> str | None:
    if not isinstance(v, str):
        return None
    t = re.sub(r"[^a-z]", "", v.lower())
    if t.startswith("large"):
        return "large_accelerated"
    if t.startswith("non"):
        return "non_accelerated"
    if t.startswith("accelerated") or t.startswith("acceleratedfil"):
        return "accelerated"
    return None


def sic_division(sic) -> str | None:
    try:
        s = int(sic) // 100
    except (TypeError, ValueError):
        return None
    for lo, hi, lab in [(1, 9, "A Agriculture"), (10, 14, "B Mining"), (15, 17, "C Construction"),
                        (20, 39, "D Manufacturing"), (40, 49, "E Transportation & Utilities"),
                        (50, 51, "F Wholesale"), (52, 59, "G Retail"), (60, 67, "H Finance, Insurance & Real Estate"),
                        (70, 89, "I Services"), (91, 97, "J Public Administration"), (99, 99, "K Nonclassifiable")]:
        if lo <= s <= hi:
            return lab
    return None


COLUMNS = [  # (列名, 定義, 出所)
    ("seq", "通し番号（company_name・cik・fiscal_year の順に並べた行番号）。行を足すと番号が変わるので、行の特定には使わない", "作成"),
    ("company_name", "EDGAR 索引上の提出者名（提出時点）", "index_*.csv"),
    ("fiscal_year", "会計年度（FY）。決算期末（reportDate）の暦年", "index_*.csv / SEC submissions"),
    ("item1_chars", "抽出した Item 1 本文の文字数。未検出は空欄", "抽出器 v3"),
    ("item1a_chars", "抽出した Item 1A 本文の文字数。未検出は空欄", "抽出器 v3"),
    ("item1c_chars", "抽出した Item 1C 本文の文字数。未検出は空欄（1C 義務の無い 10-K は通常空欄）", "抽出器 v3"),
    ("cik", "SEC の企業コード（10 桁）。企業の同定キー。行の特定は cik＋accession_no（または cik＋fiscal_year）で行う", "EDGAR"),
    ("ticker", "ティッカー（既存パイプライン索引）", "raw_index"),
    ("accession_no", "提出書類の番号。10-K の同定キー。合同 10-K（n_coregistrants が 2 以上）では複数の企業が同じ番号を持つので、これだけでは行を特定できない", "EDGAR"),
    ("period_end", "決算期末日（reportDate）", "SEC submissions"),
    ("filing_date", "提出日", "EDGAR"),
    ("filing_lag_days", "期末から提出までの日数", "作成"),
    ("required_1c", "Item 1C の開示義務の対象か（期末 2023-12-15 以降）", "作成（規則の適用日）"),
    ("sic", "SIC コード（4 桁）", "SEC submissions（取得時点の値）"),
    ("sic_description", "SIC の名称", "SEC submissions（取得時点の値）"),
    ("sic_division", "SIC の大分類（A–K）", "作成（sic から）"),
    ("is_spac", "SIC 6770（blank checks = SPAC 等）か", "作成（sic から）"),
    ("filer_category", "提出者区分（large_accelerated / accelerated / non_accelerated。表記揺れを統一）", "10-K 表紙 dei:EntityFilerCategory"),
    ("smaller_reporting_company", "小規模報告会社のチェック", "10-K 表紙 dei:EntitySmallBusiness"),
    ("emerging_growth_company", "新興成長企業のチェック", "10-K 表紙 dei:EntityEmergingGrowthCompany"),
    ("shell_company", "シェル会社のチェック", "10-K 表紙 dei:EntityShellCompany"),
    ("well_known_seasoned_issuer", "WKSI のチェック", "10-K 表紙 dei:EntityWellKnownSeasonedIssuer"),
    ("icfr_auditor_attestation", "内部統制監査（SOX 404(b)）の監査人報告の有無", "10-K 表紙 dei:IcfrAuditorAttestationFlag"),
    ("public_float_usd", "非関係者保有株式の時価総額（米ドル）。規模の代理変数", "10-K 表紙 dei:EntityPublicFloat"),
    ("public_float_suspect", "public_float_usd が誤りの疑い（表示がドル全額なのに scale>0 でタグ付け＝1,000 倍等、または 4 兆ドル超）。値は補正していない", "作成"),
    ("exchange", "上場市場（複数は ; 区切り）", "10-K 表紙 dei:SecurityExchangeName"),
    ("state_of_incorporation", "設立州・国", "10-K 表紙 dei（無ければ SEC submissions）"),
    ("hq_country", "本社所在国（記載がある場合）", "10-K 表紙 dei:EntityAddressCountry"),
    ("hq_state", "本社所在州", "10-K 表紙 dei:EntityAddressStateOrProvince"),
    ("auditor_name", "監査法人", "10-K 表紙 dei:AuditorName"),
    ("auditor", "監査法人（auditor_name を名寄せした名前）。表記の揺れ・綴りの誤り・法人格の違いをまとめ、まとめた中で最も多い表記を使う。改称・合併は別の名前のまま。対応は auditor_map.csv、条件は pipelines/01_sections/auditor_names.yaml", "作成（auditor_name と dei:AuditorFirmId から）"),
    ("item1_words", "Item 1 の語数（空白区切り）", "抽出器 v3"),
    ("item1a_words", "Item 1A の語数", "抽出器 v3"),
    ("item1c_words", "Item 1C の語数", "抽出器 v3"),
    ("item1_status", "Item 1 の抽出状態（success / not_found）", "抽出器 v3"),
    ("item1a_status", "Item 1A の抽出状態", "抽出器 v3"),
    ("item1c_status", "Item 1C の抽出状態", "抽出器 v3"),
    ("item1_method", "検出方式（heading=番号付き見出し, title=題名だけの見出し）", "抽出器 v3"),
    ("item1a_method", "同上", "抽出器 v3"),
    ("item1c_method", "同上。cyd_anchor/cyd_only は iXBRL タグで区間を決めたもの", "抽出器 v3"),
    ("item1_flags", "注記（incorp_ref=参照による組込み, not_applicable=該当なし・省略, multi_candidate=見出し候補が複数）", "抽出器 v3"),
    ("item1a_flags", "同上", "抽出器 v3"),
    ("item1c_flags", "同上。pre_rule_title_only=期末が規則適用日（2023-12-15）より前で、番号の無い「Cybersecurity」小見出しだけが見つかったため not_found にした", "抽出器 v3"),
    ("cyd_tagged", "1C に iXBRL cyd タグがあるか", "抽出器 v3"),
    ("cyd_chars", "cyd タグ本文（最大の塊）の文字数", "抽出器 v3"),
    ("cyd_coverage", "cyd タグ本文のうち抽出区間が含む割合（≥0.99 で正しく抽出）", "抽出器 v3"),
    ("old_1a_compare", "既存抽出との比較区分（agree / old_shorter / old_longer / new_only / both_missing / old_only）。既存抽出の無い FY2022 は空欄", "compare_old.csv"),
    ("old_1c_compare", "同上（1C）", "compare_old.csv"),
    ("n_fy_in_sample", "同じ企業が本表に何年度あるか（1–4）。パネルの釣り合い確認用", "作成"),
    ("n_coregistrants", "同じ 10-K（accession_no）を共同で提出した企業数。2 以上は親子会社の合同 10-K で、本文が重複する（集計時は注意）", "作成"),
    ("extractor_version", "抽出器の版", "抽出器"),
    ("edgar_url", "EDGAR の提出書類フォルダ", "EDGAR"),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--procs", type=int, default=8)
    ap.add_argument("--force", action="store_true", help="中間（dei・語数）を作り直す")
    a = ap.parse_args()
    cfg = load_cfg()
    data = resolve(cfg, cfg["outputs"])
    res = resolve(cfg, cfg["results"])

    ix = pd.concat([pd.read_csv(p, dtype=str) for p in sorted(glob.glob(str(data / "index_*.csv")))])
    base = ix[ix.section == "1"][["cik", "fiscal_year", "accession_no", "filing_date", "company_name",
                                  "extractor_version"]].copy()
    for s, pre in SECS.items():
        sub = ix[ix.section == s].set_index(["cik", "fiscal_year"])
        cols = {"char_count": f"{pre}_chars", "status": f"{pre}_status", "method": f"{pre}_method",
                "flags": f"{pre}_flags"}
        if s == "1C":
            cols.update({"cyd_chars": "cyd_chars", "cyd_coverage": "cyd_coverage", "cyd_names": "cyd_names"})
        base = base.join(sub[list(cols)].rename(columns=cols), on=["cik", "fiscal_year"])
    for pre in SECS.values():
        nf = base[f"{pre}_status"] != "success"
        base.loc[nf, [f"{pre}_chars", f"{pre}_method"]] = None

    print("dei / words ...", flush=True)
    dei = pd.concat([build_dei(cfg, fy, a.procs, a.force) for fy in years(cfg)])
    words = pd.concat([build_words(cfg, fy, a.force) for fy in years(cfg)])
    base = base.merge(dei, on=["cik", "fiscal_year"], how="left").merge(words, on=["cik", "fiscal_year"], how="left")

    base["period_end"] = base.accession_no.map(report_date_map(cfg))

    meta_p = resolve(cfg, cfg["local_cache"]) / "sec" / "submissions_meta.jsonl"
    meta = pd.DataFrame([json.loads(l) for l in open(meta_p) if l.strip()]).drop_duplicates("cik", keep="last")
    base = base.merge(meta[["cik", "sic", "sicDescription", "stateOfIncorporation"]], on="cik", how="left")

    raw = pd.read_csv(inp(cfg, "raw_index"), dtype=str)[["accession_no", "ticker"]].drop_duplicates("accession_no")
    base = base.merge(raw, on="accession_no", how="left")

    cmp_ = pd.read_csv(res / "compare_old.csv", dtype=str)
    for s in ["1A", "1C"]:
        c = cmp_[cmp_.section == s][["accession_no", "compare"]].rename(columns={"compare": f"old_{s.lower()}_compare"})
        base = base.merge(c.drop_duplicates("accession_no"), on="accession_no", how="left")
    base = base.merge(cmp_[["accession_no", "edgar_url"]].drop_duplicates("accession_no"), on="accession_no", how="left")

    out = pd.DataFrame({
        "company_name": base.company_name, "fiscal_year": base.fiscal_year.astype(int),
        "item1_chars": base.item1_chars, "item1a_chars": base.item1a_chars, "item1c_chars": base.item1c_chars,
        "cik": base.cik, "ticker": base.ticker, "accession_no": base.accession_no,
        "period_end": base.period_end, "filing_date": base.filing_date,
    })
    out["filing_lag_days"] = (pd.to_datetime(out.filing_date) - pd.to_datetime(out.period_end)).dt.days.astype("Int64")  # 期末不明の行があっても整数のまま
    out["required_1c"] = out.period_end >= cfg["sample"]["applicability_1c"]
    out["sic"] = base.sic.replace("", None)
    out["sic_description"] = base.sicDescription.replace("", None)
    out["sic_division"] = out.sic.map(sic_division)
    out["is_spac"] = out.sic == "6770"
    out["filer_category"] = base.EntityFilerCategory.map(filer_cat)
    out["smaller_reporting_company"] = base.EntitySmallBusiness
    out["emerging_growth_company"] = base.EntityEmergingGrowthCompany
    out["shell_company"] = base.EntityShellCompany
    out["well_known_seasoned_issuer"] = base.EntityWellKnownSeasonedIssuer
    out["icfr_auditor_attestation"] = base.IcfrAuditorAttestationFlag
    out["public_float_usd"] = pd.to_numeric(base.EntityPublicFloat, errors="coerce").round(0)
    disp = pd.to_numeric(base.PublicFloatDisplayed, errors="coerce")
    scl = pd.to_numeric(base.PublicFloatScale, errors="coerce")
    out["public_float_suspect"] = ((scl > 0) & (disp >= 1e6)) | (out.public_float_usd > 4e12)
    out["exchange"] = base.SecurityExchangeName
    out["state_of_incorporation"] = base.EntityIncorporationStateCountryCode.fillna(base.stateOfIncorporation)
    out["hq_country"] = base.EntityAddressCountry
    out["hq_state"] = base.EntityAddressStateOrProvince
    out["auditor_name"] = base.AuditorName
    amap = auditor_map(dei)
    out["auditor"] = base.AuditorName.map(dict(zip(amap.auditor_name, amap.auditor)))
    for pre in SECS.values():
        out[f"{pre}_words"] = base[f"{pre}_words"].where(base[f"{pre}_status"] == "success")
    for k in ["status", "method", "flags"]:
        for pre in SECS.values():
            out[f"{pre}_{k}"] = base[f"{pre}_{k}"]
    out["cyd_tagged"] = base.cyd_names.fillna("").str.len().gt(2)
    out["cyd_chars"] = base.cyd_chars.where(out.cyd_tagged)
    out["cyd_coverage"] = base.cyd_coverage.where(out.cyd_tagged)
    out["old_1a_compare"] = base.old_1a_compare
    out["old_1c_compare"] = base.old_1c_compare
    out["n_fy_in_sample"] = out.groupby("cik").fiscal_year.transform("nunique")
    out["n_coregistrants"] = out.groupby("accession_no").cik.transform("size")
    out["extractor_version"] = base.extractor_version
    out["edgar_url"] = base.edgar_url.fillna(  # 新旧比較の無い年度（FY2022）は accession から作る
        "https://www.sec.gov/Archives/edgar/data/" + base.cik.str.lstrip("0") + "/"
        + base.accession_no.str.replace("-", "") + "/")

    out = out.sort_values(["company_name", "cik", "fiscal_year"], key=lambda s: s.str.upper() if s.dtype == object else s)
    out.insert(0, "seq", range(1, len(out) + 1))
    names = [c for c, _, _ in COLUMNS]
    assert list(out.columns) == names, set(out.columns) ^ set(names)
    res.mkdir(parents=True, exist_ok=True)
    atomic_csv(out, res / "firm_list.csv")
    atomic_csv(pd.DataFrame(COLUMNS, columns=["column", "definition", "source"]), res / "firm_list_columns.csv")
    atomic_csv(amap, res / "auditor_map.csv")
    print(f"firm_list: {len(out)} rows, {out.cik.nunique()} firms -> {res / 'firm_list.csv'}", flush=True)


if __name__ == "__main__":
    main()
