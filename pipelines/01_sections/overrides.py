"""書類単位の本文終端補正（boundary_overrides.yaml）を抽出レコードに適用する。

extractor の共通規則は変更しない。確認済みの書類だけ、本文の終端を直前の行で打ち切る。
extract_sections.section_record と apply_boundary_overrides.py の両方から使う。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

PATH = Path(__file__).with_name("boundary_overrides.yaml")


@lru_cache(maxsize=1)
def load() -> list[dict]:
    with open(PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)["overrides"]


def find(section: str, accession: str, cik: str) -> dict | None:
    for o in load():
        if o["section"] == section and o["accession_no"] == accession and o["cik"] in (cik, "*"):
            return o
    return None


def cut(text: str, o: dict) -> str | None:
    """補正後の本文。マーカー行が見つからなければ None。"""
    lines = text.split("\n")
    key = o["end_before_line"].strip().lower()
    i = next((i for i, x in enumerate(lines) if i >= 1 and x.strip().lower() == key), None)
    if i is None:
        return None
    kept = lines[: max(1, i - int(o.get("drop_trailing_lines", 0)))]
    return "\n".join(kept).strip()


def raw_span(o: dict, text: str) -> str:
    """type=raw_span: linearize 後の text から start_pos〜end_pos を切り出す（行頭がそれぞれ start_line/end_line であることを検証）。"""
    a, b = int(o["start_pos"]), int(o["end_pos"])
    if text[a:].split("\n", 1)[0].strip() != o["start_line"] or text[b:].split("\n", 1)[0].strip() != o["end_line"]:
        raise ValueError(f"raw_span の位置が行頭と一致しない: {o['accession_no']} {o['cik']}")
    return text[a:b].strip()


def apply_override(section: str, rec: dict) -> tuple[dict, str]:
    """rec（section_record の結果＋cik/accession_no を含む）に補正を当てる。
    戻り値: (新 rec, 状態) 状態は none / applied / already / guard_mismatch / marker_missing"""
    o = find(section, rec.get("accession_no"), rec.get("cik"))
    if not o or rec.get("status") != "success":
        return rec, "none"
    text = rec.get("text") or ""
    words = len(text.split())
    if o.get("type") == "raw_span":      # 原本からの切り出しは apply_boundary_overrides.py が行う
        return rec, "needs_raw" if words == o["expected_words_before"] else "none"
    new = cut(text, o)
    if new is None:
        return rec, "marker_missing"
    if words != o["expected_words_before"]:
        return rec, "already" if len(new.split()) == words else "guard_mismatch"
    start = rec["start"]
    return {**rec, "text": new, "char_count": len(new), "end": start + len(new),
            "end_override": o["end_before_line"]}, "applied"


def apply_raw(rec: dict, html_bytes: bytes) -> dict:
    """type=raw_span の補正を原本 HTML から当てる。method は heading、flags は extractor と同じ規則で付け直し、
    cyd_coverage は別の領域に対する値なので空にする。"""
    import extractor as X          # 遅延 import（lxml が要るため）
    o = find("1C", rec["accession_no"], rec["cik"])
    text, _ = X.linearize(html_bytes)
    body = raw_span(o, text)
    flags = []
    if X.INCORP_RE.search(body[:1000]):
        flags.append("incorp_ref")
    if len(body) < 1500 and X.NA_RE.search(body):
        flags.append("not_applicable")
    if (rec.get("n_candidates") or 0) > 1:
        flags.append("multi_candidate")
    return {**rec, "status": "success", "method": "heading", "heading": o["start_line"], "start": o["start_pos"],
            "end": o["end_pos"], "text": body, "char_count": len(body), "flags": flags,
            "cyd_coverage": None, "end_override": o["end_line"]}


# ---- 旗の追加（flag_overrides.yaml）。語数・文字数・状態は変えない ----
FLAG_PATH = Path(__file__).with_name("flag_overrides.yaml")


@lru_cache(maxsize=1)
def load_flags() -> list[dict]:
    with open(FLAG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)["flags"]


def apply_flags(section: str, rec: dict) -> dict:
    for o in load_flags():
        if (o["section"] == section and o["accession_no"] == rec.get("accession_no") and o["cik"] == rec.get("cik")
                and rec.get("status") == "success"):
            fl = list(rec.get("flags") or [])
            return {**rec, "flags": fl + [x for x in o["add_flags"] if x not in fl]}
    return rec
