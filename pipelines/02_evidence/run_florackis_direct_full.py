"""Florackis et al. (2023) Appendix A の直接記述 D01〜D06 を Item 1A・1C の全件へ適用する（再開可能）。

照合の中身（文分割・前方一致・語数計数）は match_florackis_direct.py の関数をそのまま呼ぶ。このスクリプトは
入力台帳の作成・実行の管理・検証だけを行う。設定は config.yaml の florackis_direct。

段階:  ledger → run → assemble → verify （--stage all で順に実行。run は処理済みの塊を飛ばして再開する）
キー:  accession_no × item。合同 10-K の同じ本文は 1 回だけ照合し、登録者別の CIK は台帳に | 区切りで保持する。
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import importlib.util
import json
import platform
import re
import subprocess
import sys
import pathlib
from collections import defaultdict
from multiprocessing import Pool

import pandas as pd

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / "common")]
from common import ROOT, iter_section_lines, load_cfg, resolve  # noqa: E402

SEC_DIR = {"1A": "item1a", "1C": "item1c"}
STATUS_RUN = ("body_present", "reference_only")
CUE = re.compile(r"\b(?:refer(?:red)?\s+to|see|incorporated|found\s+in|set\s+forth|included\s+in|provided\s+(?:in|under)"
                 r"|contained\s+in|discussed\s+in|appears?\s+(?:in|under))\b", re.I)
NEG = re.compile(r"none|omitted|not|n/a|applicable", re.I)
SUMMARY_COLS = ["accession_no", "ticker", "item", "item_status", "sentence_count", "has_direct_disclosure",
                "matched_sentence_count", "matched_word_count", "run_scope", "source_url"]
MATCH_COLS = ["accession_no", "ticker", "item", "sentence_number", "rule_ids", "word_count", "sentence",
              "run_scope", "source_url"]
LEDGER_COLS = ["accession_no", "item", "fiscal_year", "ciks", "tickers", "n_registrants", "required_1c",
               "list_status", "list_flags", "list_words", "item_status", "in_main_analysis", "measured",
               "run_scope", "source_url", "status_reason", "note", "exception"]

_cfg = load_cfg()
FD = _cfg["florackis_direct"]
OUT = ROOT / FD["out"].format(run_name=_cfg["run_name"]) if not FD["out"].startswith("~") else None


def fmt(p: str) -> pathlib.Path:
    return ROOT / p.format(run_name=_cfg["run_name"])


def load_matcher():
    spec = importlib.util.spec_from_file_location("match_florackis_direct", fmt(FD["matcher"]))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ------------------------------------------------------------------ 入力台帳
def source_ref(item: str, fy: int, accession: str, cik: str) -> str:
    sd = SEC_DIR[item]
    return f"form10k_sections/data/01_sections/{_cfg['run_name']}/{sd}/{fy}.jsonl.gz#accession_no={accession}&cik={cik}"


def load_texts(item: str, fy: int) -> dict:
    out = {}
    for line in iter_section_lines(_cfg, item, fy):
        r = json.loads(line)
        out[r["cik"]] = r
    return out


def classify(item, status, flags, words, required, text, excluded_true, M):
    """(item_status, reason, note) を返す。"""
    if status != "success":
        if item == "1C" and not required:
            return "out_of_scope_regime", "Item 1C 開示義務の適用前（required_1c=FALSE）で見出しも見つからない", ""
        return "unmeasured_extraction_failed", "抽出状態が not_found（抽出不能）", ""
    if excluded_true:
        return "heading_only", "list_excluded の exclude=TRUE（監査で見出しのみと確認）", ""
    fl = set(filter(None, flags.split(";")))
    if "not_applicable" in fl:
        return "not_applicable", "list の item_flags に not_applicable（該当なし・省略）", ""
    lines = [x for x in text.split("\n")[1:] if x.strip()]
    body = " ".join(lines)
    if words <= int(FD["heading_only_max_words"]) and not NEG.search(text):
        return "heading_only", "本文が見出し相当の語数以下で、該当なし等の記載も無い", ""
    nsent = sum(1 for _ in M.iter_sentences(text))
    if "incorp_ref" in fl and words < int(FD["incorp_ref_reference_max_words"]):
        return "reference_only", "incorp_ref 旗付きで本文が参照案内のみ（語数が少ない）", ""
    if words <= int(FD["reference_only_max_words"]) and CUE.search(body) and nsent <= 3:
        return "reference_only", "短い本文で他節・他資料への参照案内のみ（手掛かり語と文数で判定）", ""
    note = ""
    if "incorp_ref" in fl:
        note = "incorp_ref 旗付きだが説明本文を伴う参照（本文あり）"
    return "body_present", "抽出本文あり", note


def stage_ledger() -> pd.DataFrame:
    M = load_matcher()
    OUT.mkdir(parents=True, exist_ok=True)
    f = pd.read_csv(fmt(FD["firm_list"]), dtype=str).fillna("")
    ex = pd.read_csv(fmt(FD["excluded"]), dtype=str).fillna("")
    ex_true = set(ex[ex.exclude == "TRUE"].accession_no)
    ex_false = set(ex[ex.exclude == "FALSE"].accession_no)
    rows, exceptions = [], []
    for item in FD["items"]:
        pre = {"1A": "item1a", "1C": "item1c"}[item]
        for fy, g in f.groupby("fiscal_year"):
            fy = int(fy)
            texts = load_texts(item, fy)
            for acc, grp in g.groupby("accession_no", sort=True):
                key = f"{acc}|{item}"
                attrs = {"fy": set(grp.fiscal_year), "status": set(grp[pre + "_status"]),
                         "flags": set(grp[pre + "_flags"]), "words": set(grp[pre + "_words"]),
                         "required": set(grp.required_1c)}
                exc = []
                for k, v in attrs.items():
                    if len(v) > 1:
                        exc.append(f"{k} が登録者行で食い違う: {sorted(v)}")
                if item == "1A" and len(attrs["required"]) > 1:
                    exc = [e for e in exc if not e.startswith("required")]
                ciks = sorted(grp.cik)
                first = grp.iloc[0]
                status, flags = first[pre + "_status"], first[pre + "_flags"]
                words = int(float(first[pre + "_words"])) if first[pre + "_words"] != "" else 0
                required = first.required_1c == "True"
                text = ""
                ref = ""
                if status == "success":
                    hs = set()
                    for c in ciks:
                        r = texts.get(c)
                        if r is None or r.get("status") != "success":
                            exc.append(f"cik {c} の抽出本文が入力に無い（入力ファイル欠損）")
                            continue
                        hs.add(hashlib.sha256(r["text"].encode()).hexdigest())
                        text = text or r["text"]
                        ref = ref or source_ref(item, fy, acc, c)
                    if len(hs) > 1:
                        exc.append("合同提出の登録者間で本文が一致しない")
                    if text and len(text.split()) != words:
                        exc.append(f"本文の語数 {len(text.split())} が list の {words} と一致しない（元の抽出器の計数 len(text.split())）")
                    if not text and not exc:
                        exc.append("入力ファイル欠損")
                if exc:
                    st = "unmeasured_input_missing" if any("欠損" in e or "入力に無い" in e for e in exc) else "quarantined"
                    rows.append(dict(accession_no=acc, item=item, fiscal_year=fy, ciks="|".join(ciks), tickers="|".join(dict.fromkeys(grp.ticker)),
                                     n_registrants=len(ciks), required_1c=first.required_1c, list_status=status, list_flags=flags,
                                     list_words=words, item_status=st, in_main_analysis=False, measured=False, run_scope=FD["run_scope"],
                                     source_url=ref, status_reason="例外のため集計から分離", note="", exception="; ".join(exc)))
                    exceptions.append((acc, item, fy, "; ".join(exc)))
                    continue
                st, reason, note = classify(item, status, flags, words, required, text,
                                            item == "1C" and acc in ex_true, M)
                if item == "1C" and acc in ex_false:
                    note = (note + "; " if note else "") + "list_excluded の保留記録（exclude=FALSE）。除外せず本文ありとして集計"
                if item == "1A" and acc in ex_true:
                    note = (note + "; " if note else "") + "同じ書類の Item 1C のみ除外。Item 1A は通常どおり"
                main = st == "body_present" and (item == "1A" or required)
                lead = first.ticker
                lead_row = grp[grp.cik == acc.split("-")[0].zfill(10)]
                if len(lead_row):
                    lead = lead_row.iloc[0].ticker
                rows.append(dict(accession_no=acc, item=item, fiscal_year=fy, ciks="|".join(ciks), tickers=lead,
                                 n_registrants=len(ciks), required_1c=first.required_1c, list_status=status, list_flags=flags,
                                 list_words=words, item_status=st, in_main_analysis=main, measured=st in STATUS_RUN,
                                 run_scope=FD["run_scope"], source_url=ref, status_reason=reason, note=note, exception=""))
    led = pd.DataFrame(rows, columns=LEDGER_COLS).sort_values(["fiscal_year", "item", "accession_no"])
    led.to_csv(OUT / "processing_ledger.csv", index=False)
    pd.DataFrame(exceptions, columns=["accession_no", "item", "fiscal_year", "exception"]).to_csv(OUT / "exceptions.csv", index=False)
    print(f"ledger: {len(led)} keys; exceptions {len(exceptions)}", flush=True)
    return led


# ------------------------------------------------------------------ 実行
_RULES = None
_M = None


def _init(rules_path):
    global _RULES, _M
    _M = load_matcher()
    _RULES = _M.load_rules(pathlib.Path(rules_path))


def _work(job):
    acc, item, ticker, status, url, text = job
    M, rules = _M, _RULES
    n = mc = mw = 0
    ev = []
    for n, s in enumerate(M.iter_sentences(text, False), 1):
        norm = s.translate(M.DASHES)
        hits = [r.rule_id for r in rules if r.matches(norm)]
        if hits:
            w = len(M.WORD.findall(s))
            mc += 1
            mw += w
            ev.append([acc, ticker, item, n, "|".join(hits), w, s, FD["run_scope"], url])
    return [acc, ticker, item, status, n, int(mc > 0), mc, mw, FD["run_scope"], url], ev


def stage_run(only_keys=None, procs=8):
    led = pd.read_csv(OUT / "processing_ledger.csv", dtype=str).fillna("")
    led = led[led.item_status.isin(STATUS_RUN)]
    if only_keys:
        led = led[led.accession_no.isin(only_keys)]
    parts = OUT / "parts"
    parts.mkdir(exist_ok=True)
    chunk = int(FD["chunk_size"])
    state = OUT / "processed_keys.csv"
    if not state.exists():
        state.write_text("accession_no,item,fiscal_year,chunk\n")
    for (fy, item), g in led.groupby(["fiscal_year", "item"]):
        texts = load_texts(item, int(fy))
        g = g.sort_values("accession_no")
        for ci, start in enumerate(range(0, len(g), chunk)):
            tag = f"{fy}_{item}_{ci:03d}"
            if (parts / f"{tag}.done").exists():
                continue
            sub = g.iloc[start:start + chunk]
            jobs = []
            for r in sub.itertuples():
                cik = r.ciks.split("|")[0]
                jobs.append((r.accession_no, item, r.tickers.split("|")[0], r.item_status, r.source_url, texts[cik]["text"]))
            with Pool(procs, initializer=_init, initargs=(str(fmt(FD["rules"])),)) as pool:
                res = pool.map(_work, jobs, chunksize=20)
            with open(parts / f"{tag}.summary.csv", "w", newline="", encoding="utf-8") as fh:
                csv.writer(fh).writerows(x[0] for x in res)
            with open(parts / f"{tag}.matches.csv", "w", newline="", encoding="utf-8") as fh:
                csv.writer(fh).writerows(e for x in res for e in x[1])
            (parts / f"{tag}.done").write_text(str(len(sub)))
            with open(state, "a", newline="") as fh:
                csv.writer(fh).writerows([[r.accession_no, item, fy, tag] for r in sub.itertuples()])
            print(f"{tag}: {len(sub)} keys", flush=True)


def stage_assemble(outdir: pathlib.Path | None = None):
    parts = OUT / "parts"
    sums, mats = [], []
    for p in sorted(parts.glob("*.summary.csv")):
        sums.append(pd.read_csv(p, header=None, names=SUMMARY_COLS, dtype=str, keep_default_na=False))
        m = p.with_name(p.name.replace(".summary.", ".matches."))
        if m.stat().st_size:
            mats.append(pd.read_csv(m, header=None, names=MATCH_COLS, dtype=str, keep_default_na=False))
    s = pd.concat(sums).sort_values(["accession_no", "item"])
    mm = pd.concat(mats) if mats else pd.DataFrame(columns=MATCH_COLS)
    mm["_n"] = mm.sentence_number.astype(int)
    mm = mm.sort_values(["accession_no", "item", "_n"]).drop(columns="_n")
    s.to_csv(OUT / "florackis_direct_summary.csv", index=False)
    mm.to_csv(OUT / "florackis_direct_matches.csv", index=False)
    print(f"assemble: summary {len(s)}, matches {len(mm)}", flush=True)


# ------------------------------------------------------------------ 検証
def stage_verify() -> bool:
    led = pd.read_csv(OUT / "processing_ledger.csv", dtype=str).fillna("")
    s = pd.read_csv(OUT / "florackis_direct_summary.csv", dtype=str).fillna("")
    m = pd.read_csv(OUT / "florackis_direct_matches.csv", dtype={"sentence_number": int, "word_count": int}).fillna("")
    ok = True

    def chk(name, cond, detail=""):
        nonlocal ok
        ok &= bool(cond)
        print(("OK  " if cond else "NG  ") + name + (f" {detail}" if detail else ""), flush=True)

    chk("集計が accession_no×item で一意", not s.duplicated(["accession_no", "item"]).any())
    chk("明細が accession_no×item×sentence_number で一意", not m.duplicated(["accession_no", "item", "sentence_number"]).any())
    chk("台帳が accession_no×item で一意", not led.duplicated(["accession_no", "item"]).any())
    run = led[led.item_status.isin(STATUS_RUN)]
    chk("照合対象の台帳キーと集計キーが一致", set(zip(run.accession_no, run.item)) == set(zip(s.accession_no, s.item)),
        f"ledger {len(run)} / summary {len(s)}")
    st = s.set_index(["accession_no", "item"])
    g = m.groupby(["accession_no", "item"]).agg(n=("sentence_number", "size"), w=("word_count", "sum"))
    j = st.join(g, how="left").fillna({"n": 0, "w": 0})
    chk("明細行数 = matched_sentence_count", (j.n.astype(int) == j.matched_sentence_count.astype(int)).all())
    chk("明細 word_count 合計 = matched_word_count", (j.w.astype(int) == j.matched_word_count.astype(int)).all())
    chk("has_direct_disclosure と該当文の有無が一致",
        ((j.matched_sentence_count.astype(int) > 0).astype(int) == j.has_direct_disclosure.astype(int)).all())
    chk("明細のキーがすべて集計に存在", set(zip(m.accession_no, m.item)) <= set(st.index))
    chk("集計の item_status が台帳と一致", (st.item_status == led.set_index(["accession_no", "item"]).loc[st.index].item_status).all())
    chk("run_scope が全行同一", set(s.run_scope) == {FD["run_scope"]} and set(m.run_scope) <= {FD["run_scope"]})
    chk("source_url が全行空でない", (s.source_url != "").all() and (m.source_url != "").all())
    chk("例外・未処理キーなし", (led.item_status == "quarantined").sum() == 0 and (led.item_status == "unmeasured_input_missing").sum() == 0,
        f"quarantined={(led.item_status=='quarantined').sum()} input_missing={(led.item_status=='unmeasured_input_missing').sum()}")
    # 登録者行数・提出書類数・照合済み/除外/未測定
    f = pd.read_csv(fmt(FD["firm_list"]), dtype=str).fillna("")
    rows = []
    for item in FD["items"]:
        for fy in sorted(set(led.fiscal_year)):
            sub = led[(led.item == item) & (led.fiscal_year == fy)]
            fr = f[f.fiscal_year == fy]
            rows.append(dict(item=item, fiscal_year=fy, registrant_rows=len(fr), ledger_keys=len(sub),
                             unique_accessions=fr.accession_no.nunique(),
                             **{k: int((sub.item_status == k).sum()) for k in
                                ["body_present", "reference_only", "not_applicable", "heading_only", "out_of_scope_regime",
                                 "unmeasured_extraction_failed", "unmeasured_input_missing", "quarantined"]}))
    t = pd.DataFrame(rows)
    t["ledger_total_check"] = t[["body_present", "reference_only", "not_applicable", "heading_only", "out_of_scope_regime",
                                 "unmeasured_extraction_failed", "unmeasured_input_missing", "quarantined"]].sum(axis=1)
    chk("年度・Item別に台帳キー数 = 台帳の状態別合計", (t.ledger_key_check if False else t.ledger_keys == t.ledger_total_check).all())
    chk("年度・Item別に台帳キー数 = list のユニーク提出書類数", (t.ledger_keys == t.unique_accessions).all())
    t.to_csv(OUT / "reconciliation_by_fy_item.csv", index=False)
    print(t.to_string(index=False))
    # list の登録者行数との照合（登録者行 = 台帳キーの n_registrants 合計）
    nreg = led.assign(n=led.n_registrants.astype(int)).groupby(["item", "fiscal_year"]).n.sum().reset_index()
    chk("台帳の登録者数合計 = list の登録者行数",
        all(int(nreg[(nreg.item == r.item) & (nreg.fiscal_year == r.fiscal_year)].n.iloc[0]) == r.registrant_rows for r in t.itertuples()))
    return ok


def stage_report():
    led = pd.read_csv(OUT / "processing_ledger.csv", dtype=str).fillna("")
    s = pd.read_csv(OUT / "florackis_direct_summary.csv", dtype={"matched_sentence_count": int, "matched_word_count": int,
                                                                   "has_direct_disclosure": int, "sentence_count": int})
    s = s.merge(led[["accession_no", "item", "fiscal_year", "required_1c", "in_main_analysis", "n_registrants"]],
                on=["accession_no", "item"])
    rows = []
    for item in FD["items"]:
        for fy in sorted(set(led.fiscal_year)):
            sub = led[(led.item == item) & (led.fiscal_year == fy)]
            if item == "1C":
                scope = sub[sub.required_1c == "True"]
            else:
                scope = sub
            d = s[(s.item == item) & (s.fiscal_year == fy) & (s.in_main_analysis.astype(str) == "True")]
            out = s[(s.item == item) & (s.fiscal_year == fy) & (s.in_main_analysis.astype(str) != "True") & (s.item_status == "body_present")]
            row = dict(item=item, fiscal_year=fy, target_docs=len(scope),
                       verified_docs=len(d), hit_docs=int(d.has_direct_disclosure.sum()),
                       hit_rate=(round(d.has_direct_disclosure.mean(), 4) if len(d) else None),
                       sent_mean=(round(d.matched_sentence_count.mean(), 2) if len(d) else None),
                       sent_median=(d.matched_sentence_count.median() if len(d) else None),
                       words_mean=(round(d.matched_word_count.mean(), 1) if len(d) else None),
                       words_median=(d.matched_word_count.median() if len(d) else None),
                       reference_only=int((scope.item_status == "reference_only").sum()),
                       not_applicable=int((scope.item_status == "not_applicable").sum()),
                       heading_only=int((scope.item_status == "heading_only").sum()),
                       unmeasured=int(scope.item_status.str.startswith("unmeasured").sum()),
                       outside_main_body_docs=len(out), outside_main_hit_docs=int(out.has_direct_disclosure.sum()),
                       out_of_scope_regime=int((sub.item_status == "out_of_scope_regime").sum()))
            rows.append(row)
    r = pd.DataFrame(rows)
    r.to_csv(OUT / "report_by_fy_item.csv", index=False)
    print(r.to_string(index=False))


def versions():
    sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
    try:
        git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except Exception:  # noqa: BLE001
        git = ""
    v = {"rules_csv_sha256": sha(fmt(FD["rules"])), "matcher_sha256": sha(fmt(FD["matcher"])),
         "runner_sha256": sha(__file__), "git_head": git, "python": platform.python_version(), "run_scope": FD["run_scope"]}
    (OUT / "versions.json").write_text(json.dumps(v, indent=2))
    print(json.dumps(v, indent=2))


def main():
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["ledger", "run", "assemble", "verify", "report", "all"])
    ap.add_argument("--keys", help="accession_no のカンマ区切り（試行の再現用。--out と併用）")
    ap.add_argument("--out", help="出力先を差し替える（試行再現用）")
    ap.add_argument("--procs", type=int, default=8)
    a = ap.parse_args()
    if a.out:
        OUT = ROOT / a.out
    OUT.mkdir(parents=True, exist_ok=True)
    keys = set(a.keys.split(",")) if a.keys else None
    if a.stage in ("ledger", "all"):
        stage_ledger()
    if a.stage in ("run", "all"):
        stage_run(keys, a.procs)
    if a.stage in ("assemble", "all"):
        stage_assemble()
    if a.stage in ("verify", "all") and not keys:
        stage_verify()
    if a.stage in ("report", "all") and not keys:
        stage_report()
    versions()


if __name__ == "__main__":
    main()
