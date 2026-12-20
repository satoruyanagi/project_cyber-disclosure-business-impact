"""10-K 表紙の監査法人名（dei:AuditorName）を名寄せする。条件は auditor_names.yaml。

手順
1. 名前を正規化してキーを作る（大文字化、括弧内の削除、& と + を AND、記号を空白、末尾の法人格を除去）。
   キーが同じ名前は同じ監査法人。
   規則で拾えない略称・綴りの誤りは aliases でキーを付け替える。
2. キーごとに PCAOB 番号（dei:AuditorFirmId）の最頻値を取る。番号が同じキー同士のうち、
   先頭一致・包含・綴りの近さのどれかを満たすものをまとめる。番号が同じでも名前が別の法人
   （改称・合併・タグの誤り）はまとめない。
3. 監査法人名でない値（地名など, not_firm_keys）は、PCAOB 番号の主な監査法人に割り当てる。
4. まとめた中で最も多い元の表記を、その監査法人の名前（auditor）にする。

入力: DataFrame（列 AuditorName, AuditorFirmId）。出力: 元の名前→auditor の対応表（rule・件数つき）。
"""
from __future__ import annotations

import difflib
import html
import re
from pathlib import Path

import pandas as pd
import yaml

CONF = Path(__file__).with_name("auditor_names.yaml")
EMPTY = "(NO FIRM NAME)"


def load_conf() -> dict:
    return yaml.safe_load(open(CONF, encoding="utf-8"))


def make_key(name, suffixes: list[str]):
    if not isinstance(name, str):
        return None
    s = re.sub(r"\(.*?\)", " ", html.unescape(name).upper())
    s = s.replace("&", " AND ").replace("+", " AND ")
    s = " ".join(re.sub(r"[^A-Z0-9 ]", " ", s).split())
    suf = re.compile(r"(?:^|\s)(?:" + "|".join(sorted(map(re.escape, suffixes), key=len, reverse=True)) + r")$")
    prev = None
    while prev != s:
        prev, s = s, suf.sub("", s).strip()
    return s or None


def same_firm(a: str, b: str, m: dict) -> bool:
    x, y = a.replace(" ", ""), b.replace(" ", "")
    lo, hi = sorted((x, y), key=len)
    if len(lo) >= m["prefix_min_chars"] and hi.startswith(lo):
        return True
    if len(lo) >= m["contains_min_chars"] and lo in hi:
        return True
    return difflib.SequenceMatcher(None, x, y).ratio() >= m["similarity"]


def build_map(dei: pd.DataFrame) -> pd.DataFrame:
    c = load_conf()
    d = dei[["AuditorName", "AuditorFirmId"]].copy()
    alias = c.get("aliases") or {}
    d["key"] = d.AuditorName.map(lambda n: make_key(n, c["suffixes"])).map(lambda k: alias.get(k, k))
    d.loc[d.AuditorName.notna() & d.key.isna(), "key"] = EMPTY   # 法人格・肩書だけの値（例: "Chartered Professional Accountants"）
    d = d[d.key.notna()]
    n_key = d.key.value_counts()
    ids = d.dropna(subset=["AuditorFirmId"]).groupby("key").AuditorFirmId.agg(lambda s: s.value_counts().index[0])
    junk = set(c["not_firm_keys"]) | {EMPTY}

    parent = {k: k for k in n_key.index}                       # キーの union-find

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    firm_keys = [k for k in n_key.index if k not in junk]
    by_id: dict = {}
    for k in firm_keys:
        if k in ids:
            by_id.setdefault(ids[k], []).append(k)
    for ks in by_id.values():
        for i, a in enumerate(ks):
            for b in ks[i + 1:]:
                if same_firm(a, b, c["merge"]):
                    parent[find(b)] = find(a)

    # 各まとまりの名前 = 最も多い元の表記
    d["root"] = d.key.map(lambda k: find(k) if k not in junk else None)
    label = d.dropna(subset=["root"]).groupby("root").AuditorName.agg(lambda s: s.value_counts().index[0])
    # 監査法人名でない値 → その PCAOB 番号で件数最大のまとまり
    root_n = d.dropna(subset=["root"]).groupby("root").size()
    main_of_id = {i: max({find(k) for k in ks}, key=lambda r: root_n.get(r, 0)) for i, ks in by_id.items()}

    rows = []
    for (name, key), g in d.groupby(["AuditorName", "key"]):
        if key in junk:
            i = g.AuditorFirmId.dropna().value_counts()
            r = main_of_id.get(i.index[0]) if len(i) else None
            rows.append({"auditor_name": name, "key": key, "auditor": label.get(r) if r else None,
                         "rule": "not_firm_name→pcaob_id" if r else "not_firm_name", "n": len(g)})
        else:
            r = find(key)
            rows.append({"auditor_name": name, "key": key, "auditor": label[r],
                         "rule": "same_key" if r == key and (d[d.root == r].key.nunique() == 1) else "merged_by_pcaob_id",
                         "n": len(g)})
    out = pd.DataFrame(rows)
    out["pcaob_id"] = out.key.map(ids)
    return out.sort_values(["auditor", "n"], ascending=[True, False], na_position="last")
