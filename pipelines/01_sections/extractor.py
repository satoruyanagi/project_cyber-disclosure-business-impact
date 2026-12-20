"""10-K HTML から Item 1 / 1A / 1C を抽出する（設計: docs/design.md）。

公開関数: extract_all(html_bytes, sections) -> dict[section, dict]
入出力はメモリ上のみ（ファイル I/O は呼び出し側）。
"""
from __future__ import annotations

import re
import sys

from lxml import etree
from lxml import html as LH

EXTRACTOR_VERSION = "v3"
sys.setrecursionlimit(20000)

BLOCK = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table", "br", "hr",
         "section", "article", "blockquote", "pre", "center", "dl", "dt", "dd", "body", "tbody", "thead"}
CELL = {"td", "th"}
SKIP = {"script", "style", "head", "title", "noscript", "ix:header"}
_HIDDEN_RE = re.compile(r"display\s*:\s*none", re.I)
_SGML_TEXT_RE = re.compile(rb"<TEXT>(.*?)</TEXT>", re.S | re.I)
_PARSER = LH.HTMLParser(encoding="utf-8", huge_tree=True, remove_comments=True)

# 位置マーカー（私用領域の文字）: 行変換・整形の後で位置に置き換えて取り除く
M_OPEN, M_CLOSE, M_SEP = "", "", ""
_MARK_RE = re.compile(f"{M_OPEN}([se])(\\d+){M_CLOSE}")

ITEM_RE = re.compile(
    r"^(?:part\s+(?:iv|i{1,3})\s*[,.:\-–—]?\s*)?items?\s*(\d{1,2})\.?\s*(?:\(([a-d])\)|([a-d]))?(?![0-9a-z])"
    r"(?:\s*(?:and|&|through|to|,|-|–)\s*(?:items?\s*)?(\d{1,2})\.?\s*(?:\(([a-d])\)|([a-d]))?(?![0-9a-z]))?", re.I)
PART_RE = re.compile(r"^part\s+(iv|i{1,3})(?![a-z])", re.I)
PART_RANK = {"i": 5, "ii": 45, "iii": 95, "iv": 145}
TOC_PAGE_RE = re.compile(r"\s(?:\d{1,3}|[ivxlc]{1,6})\s*$", re.I)
XREF_RE = re.compile(r"^\s*[;(]|^\s*(?:of|in|for|and|on|to|as|is|are)\b|(?:of|in) this\b|for (?:a )?(?:further|more|additional)"
                     r"|beginning on page|\bherein\b|\babove\b|\bbelow\b", re.I)
# 見出しの後ろ（タイトルの後）に現れたら相互参照とみなす句
XREF_TAIL_RE = re.compile(r"for (?:a )?(?:more|further|additional) (?:information|discussion|detail)"
                          r"|of this (?:annual )?(?:report|form)|in this (?:annual )?(?:report|form)", re.I)
# 直前の行がこれらの語で終わる = 段落の途中で改行された相互参照（「See」+「Item 7. ...」）
PREV_CONT_RE = re.compile(r"\b(?:see|in|to|under|of|and|the|our|refer|described|discussed|within|caption)\s*[\"“]?$", re.I)
SECTION_RANK = {"1": 10, "1A": 11, "1B": 12, "1C": 13}
# 見出しに題名がある場合に含むべき語（含まなければ別の Item の流用とみなす）
TITLE_KEY = {11: "risk", 13: "cyber"}
# 「ITEM 1ARISK FACTORS」のように番号と題名が詰まった見出し
GLUE_RE = re.compile(r"(?i)^((?:part\s+\S+\s*)?items?\s*(?:1\s*[abc](?=risk|unresolved|cyber)"
                     r"|\d{1,2}(?=business|properties|legal|mine)))")
# 「ITEM I. BUSINESS」「Item l. Business」（ローマ数字の I・小文字の l）を 1 に直す
ONE_FIX_RE = re.compile(r"(?i)^((?:part\s+\S+\s*)?items?\s*)[il](?=[abc]?\s*[\s.:\-–—])")
# Word の自動番号が前に付いた見出し（「Article I. ITEM 1A. RISK FACTORS」）
PREFIX_RE = re.compile(r"(?i)^(?:article|section)\s+[ivxl\d]+\.?\s*(?=items?\b)")
# 「Item」の語が無く番号と題名だけの見出し（「1A. Risk Factors」）。番号ごとの正しい題名で始まるものに限る
NUMONLY_RE = re.compile(r"^(\d{1,2})\s*([A-Da-d])?\s*\.\s+(\S.*)$")
NUMONLY_TITLE = {"1": "business", "1a": "risk factors", "1b": "unresolved", "1c": "cybersecurity", "2": "propert",
                 "3": "legal proceedings", "4": "mine safety", "5": "market for", "7": "management",
                 "7a": "quantitative", "8": "financial statements", "9": "changes in", "9a": "controls"}
# 見出しと本文が同じ行に続く書式（「ITEM 1. Business. Parker-Hannifin is ...」）で、行が長くても見出しとみなす題名
RUNIN_TITLE_RE = re.compile(r"^\W*(?:business|risk factors|unresolved staff|cybersecurity|properties|legal proceedings"
                            r"|mine safety|market for|\[?reserved|management|quantitative|financial statements"
                            r"|changes in and disagreements|controls and procedures|other information|directors"
                            r"|executive compensation|security ownership|certain relationships|principal account"
                            r"|exhibits|form 10-k summary)", re.I)
# Item 番号の無い題名だけの見出し（番号付き見出しが見つからない場合の代替）
TITLE_LINE_RE = re.compile(r"^(business|risk factors|unresolved staff comments|cybersecurity|properties"
                           r"|legal proceedings|mine safety disclosures)\.?$", re.I)
TITLE_RANK = {"business": 10, "risk factors": 11, "unresolved staff comments": 12, "cybersecurity": 13,
              "properties": 20, "legal proceedings": 30, "mine safety disclosures": 40}
INCORP_RE = re.compile(r"incorporated\s+(?:herein\s+)?by\s+reference", re.I)
NA_RE = re.compile(r"not\s+applicable|smaller\s+reporting\s+compan|not\s+required", re.I)
_TOC_LINE_RE = re.compile(r"^(?:table of contents|index|back to (?:table of )?contents?)$", re.I)
_PAGE_LINE_RE = re.compile(r"^(?:page\s+)?(?:\d{1,3}|[ivxlc]{1,6}|[a-z]?-?\d{1,3})$", re.I)
HEAD_MAX = 200


def rank(num: str, letter: str | None) -> int:
    return int(num) * 10 + (" abcd".index(letter.lower()) if letter else 0)


# ------------------------------------------------------------------ 行への変換

def linearize(html_bytes: bytes) -> tuple[str, list[dict]]:
    """HTML を行テキストへ変換する。cyd TextBlock の範囲はマーカーで埋め込み、整形後に位置へ戻す。"""
    m = _SGML_TEXT_RE.search(html_bytes)
    raw = m.group(1) if m else html_bytes
    root = LH.document_fromstring(raw, parser=_PARSER)
    out: list[str] = []
    tags: list[dict] = []           # {"name", "id", "cont"}
    conts: dict[str, dict] = {}     # continuation id -> {"idx", "cont"}

    def walk(el):
        tag = el.tag if isinstance(el.tag, str) else ""
        tag = tag.lower()
        if tag in SKIP or (tag and _HIDDEN_RE.search(el.get("style", "") or "")):
            return
        if isinstance(el, (etree._Comment, etree._ProcessingInstruction)):
            return
        idx = None
        if tag == "ix:nonnumeric" and (el.get("name") or "").startswith("cyd:") \
                and el.get("name").endswith("TextBlock"):
            idx = len(tags)
            tags.append({"name": el.get("name"), "cont": el.get("continuedat")})
        elif tag == "ix:continuation":
            idx = len(tags)
            tags.append({"name": None, "id": el.get("id"), "cont": el.get("continuedat")})
            conts[el.get("id")] = tags[idx]
        block, cell = tag in BLOCK, tag in CELL
        if block:
            out.append("\n")
        elif cell:
            out.append(" ")
        if idx is not None:
            out.append(f"{M_OPEN}s{idx}{M_CLOSE}")
        if el.text:
            out.append(el.text)
        for ch in el:
            walk(ch)
            if ch.tail:
                out.append(ch.tail)
        if idx is not None:
            out.append(f"{M_OPEN}e{idx}{M_CLOSE}")
        if block:
            out.append("\n")
        elif cell:
            out.append(" ")

    walk(root)
    text = clean("".join(out))
    # マーカーを位置に置き換え
    pos, parts, last = {}, [], 0
    n = 0
    for mm in _MARK_RE.finditer(text):
        parts.append(text[last:mm.start()])
        n += mm.start() - last
        pos[(mm.group(1), int(mm.group(2)))] = n
        last = mm.end()
    parts.append(text[last:])
    text = "".join(parts)
    spans = []
    for i, t in enumerate(tags):
        if ("s", i) in pos and ("e", i) in pos:
            t["span"] = (pos[("s", i)], pos[("e", i)])
    # 連鎖（continuedAt）をたどって、TextBlock ごとの範囲リストにする
    for t in tags:
        if t["name"] is None or "span" not in t:
            continue
        segs, c, seen = [t["span"]], t.get("cont"), set()
        while c and c in conts and c not in seen:
            seen.add(c)
            if "span" in conts[c]:
                segs.append(conts[c]["span"])
            c = conts[c].get("cont")
        spans.append({"name": t["name"], "segs": segs})
    return text, spans


def clean(s: str) -> str:
    s = s.replace("\xa0", " ").replace("​", "").replace("\r", "")
    lines = [ln for ln in (re.sub(r"[ \t\f\v]+", " ", x).strip() for x in s.split("\n")) if ln]
    # 見出しの断片（「PART」「Item」だけの行）は次の行とつなぐ（「PART」+「I」→「PART I」の後は止める）
    merged: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        while _MARK_RE.sub("", ln).strip().lower() in ("item", "items", "part") and i + 1 < len(lines):
            i += 1
            ln = ln + " " + lines[i]
        merged.append(ln)
        i += 1
    out = []
    for ln in merged:
        bare = _MARK_RE.sub("", ln).strip()
        if bare and (_TOC_LINE_RE.match(bare) or _PAGE_LINE_RE.match(bare)):
            # ページ番号・「Table of Contents」行は捨てる（タグ位置のマーカーだけ残す）
            ln = "".join(x.group(0) for x in _MARK_RE.finditer(ln))
            if not ln:
                continue
        out.append(ln)
    return "\n".join(out)


# ------------------------------------------------------------------ 見出し候補

def headings(text: str) -> list[dict]:
    """行頭の Item/PART 見出し候補を返す（位置・番号の範囲・除外理由つき）。"""
    res, pos, prev = [], 0, ""
    for ln in text.split("\n"):
        s = GLUE_RE.sub(r"\1 ", ONE_FIX_RE.sub(r"\g<1>1", PREFIX_RE.sub("", ln.strip())))
        nm = NUMONLY_RE.match(s)
        # 段落中の相互参照の断片（前の行が「“Item」で終わる、引用符や「—」付きの小見出し参照）は除く
        if nm and len(s) <= 80 and not re.search(r"items?\W*$", prev, re.I) and not re.search(r"[\"”—–]", s) \
                and nm.group(3).lower().startswith(NUMONLY_TITLE.get((nm.group(1) + (nm.group(2) or "")).lower(), "\0")):
            s = f"Item {nm.group(1)}{nm.group(2) or ''}. {nm.group(3)}"
        m = ITEM_RE.match(s)
        if m and len(s) > HEAD_MAX and not RUNIN_TITLE_RE.match(s[m.end():]):
            m = None
        if len(s) <= HEAD_MAX or m:
            if m and 1 <= int(m.group(1)) <= 16:
                r0 = rank(m.group(1), m.group(2) or m.group(3))
                r1 = rank(m.group(4), m.group(5) or m.group(6)) if m.group(4) else r0
                rest = s[m.end():]
                title = re.sub(r"[^a-z ]", " ", rest.lower()).split()
                why = ""
                if TOC_PAGE_RE.search(s) and not re.search(r"(?:item|part)\s*\S*\s*$", s, re.I):
                    why = "toc_page"
                elif XREF_RE.search(rest[:80].lstrip(" .:-–—\"“”")) or XREF_TAIL_RE.search(rest[:150]) \
                        or PREV_CONT_RE.search(prev):
                    why = "xref"
                elif r0 in TITLE_KEY and len(title) >= 2 and not any(TITLE_KEY[r0] in w for w in title):
                    why = "other_title"     # 例: 旧来の「Item 1C. Information about our Executive Officers」
                res.append({"pos": pos, "r0": r0, "r1": max(r0, r1), "line": s[:120], "why": why})
            else:
                p = PART_RE.match(s)
                if p and len(s) <= 80:
                    res.append({"pos": pos, "r0": PART_RANK[p.group(1).lower()],
                                "r1": PART_RANK[p.group(1).lower()], "line": s[:120], "why": ""})
        pos += len(ln) + 1
        if s:
            prev = s
    # 目次の塊: 300 字未満の間隔で 10 個以上続く候補。塊の最後（直後に本文が続く）は本文の見出しとして残す
    ok = [h for h in res if not h["why"]]
    run = [0]
    for i in range(1, len(ok) + 1):
        if i < len(ok) and ok[i]["pos"] - ok[i - 1]["pos"] < 300:
            run.append(i)
            continue
        if len(run) >= 10:
            for j in run[:-1]:
                ok[j]["why"] = "toc_run"
        run = [i]
    # ページ上部の繰り返し見出し（例: 各ページの「Part I Item 1」）: 同じ行が 3 回以上なら最初の 1 回だけ残す
    seen: dict[str, int] = {}
    for h in res:
        if h["why"]:
            continue
        k = h["line"].lower()
        seen[k] = seen.get(k, 0) + 1
    first: set[str] = set()
    for h in res:
        k = h["line"].lower()
        if not h["why"] and seen.get(k, 0) >= 3:
            if k in first:
                h["why"] = "running_header"
            first.add(k)
    return res


def titles(text: str) -> list[dict]:
    """番号の無い題名だけの行（「RISK FACTORS」など）を返す。"""
    res, pos = [], 0
    for ln in text.split("\n"):
        m = TITLE_LINE_RE.match(ln.strip())
        if m:
            res.append({"pos": pos, "r0": TITLE_RANK[m.group(1).lower()], "line": ln.strip()})
        pos += len(ln) + 1
    return res


def span_for(hs: list[dict], target: int, text_len: int, tl: list[dict] | None = None):
    """対象番号の候補ごとに区間を作り、最長のものを返す。番号付きが無ければ題名だけの見出しで代替する。"""
    valid = [h for h in hs if not h["why"]]
    cands = [h for h in valid if h["r0"] == target]
    best, method = None, "heading"
    for c in cands:
        end = next_end(valid, c["pos"], c["r0"], c["r1"], text_len)
        if best is None or end - c["pos"] > best[1] - best[0]:
            best = (c["pos"], end, c["line"])
    if best is None and tl:
        # 後ろの Item の本文見出しより前にある題名行に限る（MD&A などの同名小見出しを避ける）
        nxt = next((h["pos"] for h in valid if target < h["r0"] < 45), text_len)
        marks = sorted(valid + tl, key=lambda h: h["pos"])
        for c in (t for t in tl if t["r0"] == target and t["pos"] < nxt):
            end = next_end(marks, c["pos"], target, target, text_len)
            if end - c["pos"] < len(c["line"]) + 200:       # 目次の題名行（直後に次の題名）を除く
                continue
            if best is None or end - c["pos"] > best[1] - best[0]:
                best = (c["pos"], end, c["line"])
        method = "title"
    return best, len(cands), method


def next_end(marks: list[dict], pos: int, r0: int, r1: int, text_len: int) -> int:
    """pos の後で最初の「別の Item の見出し」の位置。後ろの番号に加え、前の番号が後から来る並び
    （1C を 1B より前に置く書式など）も終端とみなす。PART I（rank 5）は終端にしない。"""
    return next((h["pos"] for h in marks if h["pos"] > pos and (h["r0"] > r1 or 10 <= h["r0"] < r0)), text_len)


def union_len(segs) -> int:
    tot, cur = 0, None
    for a, b in sorted(segs):
        if cur is None or a > cur[1]:
            if cur:
                tot += cur[1] - cur[0]
            cur = [a, b]
        else:
            cur[1] = max(cur[1], b)
    return tot + (cur[1] - cur[0] if cur else 0)


def covered(segs, s: int, e: int) -> int:
    return union_len([(max(a, s), min(b, e)) for a, b in segs if min(b, e) > max(a, s)])


# ------------------------------------------------------------------ 公開関数

def extract_all(html_bytes: bytes, sections=("1", "1A", "1C")) -> dict:
    text, spans = linearize(html_bytes)
    hs = headings(text)
    tl = titles(text)
    out = {}
    for sec in sections:
        tgt = SECTION_RANK[sec]
        best, ncand, how = span_for(hs, tgt, len(text), tl)
        rec = {"status": "not_found", "method": "", "heading": "", "n_candidates": ncand,
               "start": None, "end": None}
        if best:
            rec.update(status="success", method=how, start=best[0], end=best[1], heading=best[2])
        if sec == "1C":
            allsegs = [sg for t in spans for sg in t["segs"]]
            rec["cyd_names"] = sorted({t["name"].split(":")[1] for t in spans})
            rec["cyd_chars_all"] = union_len(allsegs)
            # タグは本文の離れた場所（MD&A など）にも付くことがある。5,000 字以上離れたら別の塊とし、
            # 最も文字数の多い塊を 1C 本体とみなす
            clusters = []
            for sg in sorted(allsegs):
                if clusters and sg[0] - max(y for _, y in clusters[-1]) <= 5000:
                    clusters[-1].append(sg)
                else:
                    clusters.append([sg])
            segs = max(clusters, key=union_len) if clusters else []
            rec["cyd_clusters"] = len(clusters)
            rec["cyd_chars"] = union_len(segs)
            if segs:
                a, b = min(x for x, _ in segs), max(y for _, y in segs)
                cov = covered(segs, rec["start"], rec["end"]) / rec["cyd_chars"] if best and rec["cyd_chars"] else 0
                too_long = best and (rec["end"] - rec["start"]) > 3 * rec["cyd_chars"] + 5000
                if cov < 0.99 or too_long:
                    # 開始は塊の直前にある 1C 見出し（目次の行は除く）
                    starts = [h for h in hs if h["r0"] == tgt and h["pos"] <= a and a - h["pos"] < 20000
                              and h["why"] not in ("toc_run", "toc_page")]
                    s0 = starts[-1]["pos"] if starts else a
                    e0 = next((h["pos"] for h in hs if not h["why"] and h["pos"] >= b and h["r0"] > tgt), b)
                    if e0 - b > 5000:      # タグ範囲の後ろに見出しが近くに無ければタグ範囲で止める
                        e0 = b
                    rec.update(status="success", start=s0, end=e0,
                               method="cyd_anchor" if starts else "cyd_only",
                               heading=starts[-1]["line"] if starts else "")
                rec["cyd_coverage"] = round(covered(segs, rec["start"], rec["end"]) / rec["cyd_chars"], 4) \
                    if rec["cyd_chars"] else None
        body = text[rec["start"]:rec["end"]].strip() if rec["status"] == "success" else ""
        rec["text"] = body
        rec["char_count"] = len(body)
        flags = []
        if body and INCORP_RE.search(body[:1000]):
            flags.append("incorp_ref")
        if body and len(body) < 1500 and NA_RE.search(body):
            flags.append("not_applicable")
        if ncand > 1:
            flags.append("multi_candidate")
        rec["flags"] = flags
        out[sec] = rec
    return out
