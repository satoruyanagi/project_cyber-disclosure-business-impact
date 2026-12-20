#!/usr/bin/env python3
"""Item 1A / 1C 全文に対するサイバー事象―事業活動の関係抽出（再開可能）。条件は relation_extract.yaml。

段階:
  build      台帳・入力チャンクの作成（inputs.jsonl, chunk_index.csv, unit_map.csv.gz, filing_ledger.csv, run_manifest.json）
  run        claude -p で未完了チャンクだけを処理（responses_raw.jsonl, processing_log.csv に追記）
  verify     生の応答をコードで再検証（run 中にも同じ検証を行う）
  aggregate  evidence.jsonl, filing_item.csv, paper_tables.csv, report.md
実行例:  python3 relation_extract.py --run-name relation_v1_pilot --stage build --filter-file pilot.csv
再開:    同じ --run-name で --stage run を再実行（検証済みチャンクは飛ばす）。入力・プロンプトを変えるなら run-name を変える。
"""
from __future__ import annotations

import argparse, csv, gzip, hashlib, json, os, platform, re, subprocess, sys, tempfile, threading, time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
PKG = HERE.parents[1]
ROOT = PKG.parent
CFG = yaml.safe_load(open(HERE / "relation_extract.yaml", encoding="utf-8"))

ROLES = {"business_impact": {"cyber_to_business"},
         "digital_dependency_path": {"cyber_to_resource", "resource_to_business"}}
MODALITY = ["hypothetical", "realized", "unclear"]
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["accession_no", "item", "chunk_id", "processed_target_ids", "findings", "cross_references"],
    "properties": {
        "accession_no": {"type": "string"}, "item": {"type": "string"}, "chunk_id": {"type": "string"},
        "processed_target_ids": {"type": "array", "items": {"type": "string"}},
        "findings": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["type", "anchor_id", "cyber_event", "business_activity", "digital_resource", "modality", "evidence"],
            "properties": {
                "type": {"enum": list(ROLES)}, "anchor_id": {"type": "string"},
                "cyber_event": {"type": "string"}, "business_activity": {"type": "string"},
                "digital_resource": {"type": ["string", "null"]}, "modality": {"enum": MODALITY},
                "evidence": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["role", "unit_id", "quote"],
                    "properties": {"role": {"enum": ["cyber_to_business", "cyber_to_resource", "resource_to_business"]},
                                   "unit_id": {"type": "string"}, "quote": {"type": "string"}}}}}}},
        "cross_references": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["unit_id", "referenced_item", "quote"],
            "properties": {"unit_id": {"type": "string"}, "referenced_item": {"type": "string"}, "quote": {"type": "string"}}}},
    }}


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def rp(p: str) -> Path:
    return ROOT / p


# ---------------------------------------------------------------- プロンプト
def load_prompt() -> tuple[str, str]:
    raw = rp(CFG["prompt"]["file"]).read_text(encoding="utf-8")
    body = raw.split(CFG["prompt"]["body_marker"], 1)[1].strip("\n") + "\n"
    return body, sha(body.encode())


# ---------------------------------------------------------------- 本文の読み込みと分割
def section_files(item: str, fy: int) -> list[Path]:
    d = rp(CFG["ledger"]["sections_dir"]) / CFG["ledger"]["section_dirs"][item]
    one = d / f"{fy}.jsonl.gz"
    n = CFG["ledger"]["section_shards"].get(item, {}).get(fy, 0)
    if n and not one.is_file():
        return [d / f"{fy}.part{i:02d}.jsonl.gz" for i in range(1, n + 1)]
    return [one]


def load_texts(item: str, fy: int, accs: set[str]) -> dict[str, dict]:
    out = {}
    for p in section_files(item, fy):
        with gzip.open(p, "rt", encoding="utf-8") as h:
            for line in h:
                if '"status": "success"' not in line[:2000] and '"status":"success"' not in line[:2000]:
                    pass
                r = json.loads(line)
                a = r["accession_no"]
                if a in accs and r.get("status") == "success" and a not in out:
                    out[a] = r
    return out


def unwrap(lines, width):
    mx = max((len(l) for l in lines), default=0)
    med = sorted(len(l) for l in lines)[len(lines) // 2] if lines else 0
    if not (mx <= width and med >= 0.7 * mx):
        return lines, False
    out, cur, cur_end = [], "", False
    for l in lines:
        bullet = l[:1] in "•●▪-–·"
        if cur and (bullet or (cur_end and not l[:1].islower())):
            out.append(cur); cur = ""
        cur = (cur + " " + l).strip()
        cur_end = (l[-1:] in '.:;)”"' and len(l) < 0.85 * mx) or (len(l) < 0.6 * mx and l[-1:] not in ",")
    if cur:
        out.append(cur)
    return out, True


SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z“\"(•])")


def make_units(item: str, text: str) -> list[dict]:
    ch = CFG["chunking"]
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    lines, wrapped = unwrap(lines, ch["unwrap_max_width"])
    units, cur = [], 0
    for pi, para in enumerate(lines, 1):
        if len(para.split()) <= ch["max_unit_words"]:
            parts = [para]
        else:
            parts, buf = [], []
            for s in SENT.split(para):
                if buf and len(" ".join(buf + [s]).split()) > ch["max_unit_words"]:
                    parts.append(" ".join(buf)); buf = []
                buf.append(s)
            if buf:
                parts.append(" ".join(buf))
        for j, t in enumerate(parts, 1):
            uid = f"{item}-p{pi:04d}" + (f"-s{j:02d}" if len(parts) > 1 else "")
            pos = -1 if wrapped else text.find(t, cur)
            if pos >= 0:
                cur = pos + len(t)
            units.append(dict(id=uid, para_idx=pi, text=t, char_start=pos, char_end=pos + len(t) if pos >= 0 else -1))
    return units


def make_chunks(acc: str, item: str, units: list[dict]) -> list[dict]:
    ch = CFG["chunking"]
    groups, cur, w = [], [], 0
    for i, u in enumerate(units):
        uw = len(u["text"].split())
        if cur and w + uw > ch["max_target_words"]:
            groups.append(cur); cur, w = [], 0
        cur.append(i); w += uw
    if cur:
        groups.append(cur)
    chunks = []
    for k, g in enumerate(groups, 1):
        def ctx(rng):
            sel, n = [], 0
            for i in rng:
                sel.append(i); n += len(units[i]["text"].split())
                if n >= ch["context_words"]:
                    break
            return sel
        before = list(reversed(ctx(range(g[0] - 1, -1, -1))))
        after = ctx(range(g[-1] + 1, len(units)))
        rows = [dict(id=units[i]["id"], role="context", text=units[i]["text"]) for i in before]
        rows += [dict(id=units[i]["id"], role="target", text=units[i]["text"]) for i in g]
        rows += [dict(id=units[i]["id"], role="context", text=units[i]["text"]) for i in after]
        chunks.append(dict(accession_no=acc, item=item, chunk_id=f"{acc}-{item}-c{k:03d}", units=rows))
    return chunks


def canon(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- 出力先
WORK_ROOT = None   # --work-root: 作業はローカルで行い、Drive へは sync_out で複製（Drive の読込が不安定で空読み・タイムアウトが出るため）


def run_dir(name: str) -> Path:
    d = (Path(WORK_ROOT).expanduser() if WORK_ROOT else rp(CFG["out_root"])) / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def sync_out(name: str):
    """作業フォルダの成果物を run フォルダ（Drive）へ複製する。失敗しても処理は止めない。"""
    if not WORK_ROOT:
        return
    src, dst = run_dir(name), rp(CFG["out_root"]) / name
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file() and f.name != "inputs.jsonl" or f.name == "inputs.jsonl" and not (dst / f.name).exists():
            for _ in range(3):
                try:
                    subprocess.run(["cp", str(f), str(dst / f.name)], check=True, timeout=300); break
                except Exception:
                    time.sleep(5)


def chunk_key(c: dict, in_sha: str, p_sha: str) -> str:
    return f"{c['accession_no']}|{c['item']}|{c['chunk_id']}|{in_sha[:16]}|{p_sha[:16]}"


# ---------------------------------------------------------------- build
def stage_build(a):
    out = run_dir(a.run_name)
    body, p_sha = load_prompt()
    (out / "system_prompt.txt").write_text(body, encoding="utf-8")
    led = list(csv.DictReader(open(rp(CFG["ledger"]["processing_ledger"]), encoding="utf-8")))
    yrs = set(a.years or CFG["ledger"]["years"])
    items = set(a.items or ["1A", "1C"])
    filt = None
    if a.filter_file:
        filt = {(r["accession_no"], r.get("item") or "") for r in csv.DictReader(open(a.filter_file, encoding="utf-8"))}
        filt_acc = {x for x, _ in filt}
    rows = [r for r in led if int(r["fiscal_year"]) in yrs and r["item"] in items and (filt is None or r["accession_no"] in filt_acc)]
    todo = defaultdict(set)
    for r in rows:
        if r["item_status"] in CFG["ledger"]["run_status"]:
            todo[(r["item"], int(r["fiscal_year"]))].add(r["accession_no"])
    chunk_rows, filing_chunks = [], Counter()
    with open(out / "inputs.jsonl", "w", encoding="utf-8") as fin, \
         gzip.open(out / "unit_map.csv.gz", "wt", encoding="utf-8", newline="") as fmap:
        wm = csv.writer(fmap)
        wm.writerow(["accession_no", "item", "unit_id", "para_idx", "char_start", "char_end", "chunk_id", "role_in_chunk"])
        missing = set()
        for (item, fy), accs in sorted(todo.items()):
            texts = load_texts(item, fy, accs)
            for acc in sorted(accs):
                if acc not in texts:
                    missing.add((acc, item)); continue
                units = make_units(item, texts[acc]["text"])
                for c in make_chunks(acc, item, units):
                    s = canon(c)
                    fin.write(s + "\n")
                    h = sha(s.encode())
                    tg = [u for u in c["units"] if u["role"] == "target"]
                    chunk_rows.append([acc, item, c["chunk_id"], h, p_sha, len(tg), sum(len(u["text"].split()) for u in tg),
                                       sum(len(u["text"].split()) for u in c["units"]), len(s)])
                    filing_chunks[(acc, item)] += 1
                by = {u["id"]: u for u in units}
                tmap = {}
                for c in make_chunks(acc, item, units):
                    for u in c["units"]:
                        if u["role"] == "target":
                            tmap[u["id"]] = c["chunk_id"]
                for u in units:
                    wm.writerow([acc, item, u["id"], u["para_idx"], u["char_start"], u["char_end"], tmap.get(u["id"], ""), "target"])
    with open(out / "chunk_index.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["accession_no", "item", "chunk_id", "input_sha256", "prompt_sha256", "n_targets", "target_words", "input_words", "input_chars"])
        w.writerows(chunk_rows)
    cols = list(rows[0].keys()) + ["n_chunks", "input_missing"]
    with open(out / "filing_ledger.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, cols); w.writeheader()
        for r in rows:
            r = dict(r); r["n_chunks"] = filing_chunks.get((r["accession_no"], r["item"]), 0)
            r["input_missing"] = int(r["item_status"] in CFG["ledger"]["run_status"] and (r["accession_no"], r["item"]) in missing)
            w.writerow(r)
    manifest = dict(
        run_name=a.run_name, version=CFG["version"], built_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        scope=dict(years=sorted(yrs), items=sorted(items), filter_file=a.filter_file),
        model=CFG["model"], chunking=CFG["chunking"],
        prompt=dict(source=CFG["prompt"]["file"], saved_to="system_prompt.txt", sha256=p_sha),
        inputs=dict(processing_ledger=CFG["ledger"]["processing_ledger"], firm_list=CFG["ledger"]["firm_list"],
                    sections_dir=CFG["ledger"]["sections_dir"],
                    section_files={f"{it}:{fy}": [str(p.relative_to(ROOT)) for p in section_files(it, fy)]
                                   for it in ("1", "1A", "1C") for fy in CFG["ledger"]["years"]},
                    note_item1="Item 1 は所在の記録のみ。今回の関係判定には投入しない"),
        counts=dict(ledger_rows=len(rows), chunks=len(chunk_rows), filings_with_chunks=len(filing_chunks), input_missing=len(missing)),
        retry=dict(max_retries=CFG["model"]["max_retries"]), python=platform.python_version(),
        git_head=subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
        script_sha256=sha(Path(__file__).read_bytes()), config_sha256=sha((HERE / "relation_extract.yaml").read_bytes()))
    (out / "run_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(manifest["counts"], ensure_ascii=False))


# ---------------------------------------------------------------- 検証
WS = re.compile(r"\s+")


def locate(quote: str, text: str):
    """quote を text 内で探し、原文の該当区間を返す（無ければ None）。
    完全一致を優先する。一致しない場合に限り、空白文字の違い（U+2009・NBSP・連続空白・改行 → 半角空白）だけを同一視し、
    原文側の区間を返す。字句の差（語の欠落・言い換え）は許容しない。"""
    if not quote:
        return None
    if quote in text:
        return quote
    q = WS.sub(" ", quote).strip()
    if not q:
        return None
    norm, idx, prev_ws = [], [], False
    for i, ch in enumerate(text):
        if ch.isspace():
            if not prev_ws:
                norm.append(" "); idx.append(i)
            prev_ws = True
        else:
            norm.append(ch); idx.append(i); prev_ws = False
    ns = "".join(norm)
    k = ns.find(q)
    if k < 0:
        return None
    a, b = idx[k], idx[k + len(q) - 1] + 1
    return text[a:b]


def validate(inp: dict, res) -> list[str]:
    err = []
    if not isinstance(res, dict):
        return ["応答がJSONオブジェクトでない"]
    for k in SCHEMA["required"]:
        if k not in res:
            err.append(f"必須項目なし: {k}")
    if err:
        return err
    for k in ("accession_no", "item", "chunk_id"):
        if res[k] != inp[k]:
            err.append(f"{k} が入力と不一致")
    units = {u["id"]: u for u in inp["units"]}
    tids = [u["id"] for u in inp["units"] if u["role"] == "target"]
    pt = res["processed_target_ids"]
    if not isinstance(pt, list) or len(set(pt)) != len(pt) or set(pt) != set(tids):
        err.append(f"processed_target_ids が target 集合と一致しない（欠 {len(set(tids) - set(pt or []))}, 余 {len(set(pt or []) - set(tids))}）")
    for i, f in enumerate(res["findings"]):
        tag = f"findings[{i}]"
        t = f.get("type")
        if t not in ROLES:
            err.append(f"{tag}: type 不正"); continue
        if f.get("anchor_id") not in tids:
            err.append(f"{tag}: anchor_id が target でない")
        if f.get("modality") not in MODALITY:
            err.append(f"{tag}: modality 不正")
        for k in ("cyber_event", "business_activity"):
            if not isinstance(f.get(k), str) or not f[k].strip():
                err.append(f"{tag}: {k} が空")
        if t == "digital_dependency_path" and not (isinstance(f.get("digital_resource"), str) and f["digital_resource"].strip()):
            err.append(f"{tag}: digital_dependency_path に digital_resource がない")
        got = set()
        for j, e in enumerate(f.get("evidence") or []):
            got.add(e.get("role"))
            u = units.get(e.get("unit_id"))
            if u is None:
                err.append(f"{tag}.evidence[{j}]: unit_id が入力に無い")
            elif locate(e.get("quote"), u["text"]) is None:
                err.append(f"{tag}.evidence[{j}]: quote が原文と完全一致しない")
        if not ROLES[t] <= got:
            err.append(f"{tag}: 必要な根拠 role が不足（{sorted(ROLES[t] - got)}）")
    for j, x in enumerate(res["cross_references"]):
        u = units.get(x.get("unit_id"))
        if u is None:
            err.append(f"cross_references[{j}]: unit_id が入力に無い")
        elif locate(x.get("quote"), u["text"]) is None:
            err.append(f"cross_references[{j}]: quote が原文と完全一致しない")
    return err


def parse_stdout(stdout: str):
    """claude -p の JSON から (応答本文dict|None, 使用量dict, モデル識別子)。"""
    res = json.loads(stdout)
    so = res.get("structured_output")
    if so is None and isinstance(res.get("result"), str) and not res.get("is_error"):
        so = json.loads(res["result"])
    usage = {k: res.get(k) for k in ("total_cost_usd", "usage", "num_turns", "duration_ms", "is_error") if k in res}
    return so, usage, sorted((res.get("modelUsage") or {}).keys()), res


# ---------------------------------------------------------------- run
FATAL = ("authenticate", "oauth", "login", "credit", "rate limit", "usage limit", "limit reached", "hit your limit", "limit", "quota", "resets", "model", "not found", "overloaded")


def call_claude(system: str, user: str, tmp: str):
    M = CFG["model"]
    cmd = ["claude", "-p", "--model", M["id"], "--effort", M["effort"], "--tools", "", "--no-session-persistence",
           "--disable-slash-commands", "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
           "--system-prompt", system, "--max-budget-usd", str(M["max_budget_usd_per_call"])]
    return subprocess.run(cmd, input=user, capture_output=True, text=True, cwd=tmp, timeout=M["timeout_sec"])


def eff_ok(r: dict, chunks: dict) -> bool:
    """記録時に不合格でも、応答本文が現行の検証規則で合格すれば合格とする（検証規則の改訂後の再判定。API再呼出しなし）。"""
    if r.get("validation_ok"):
        return True
    c = chunks.get(r.get("key"))
    return c is not None and r.get("response") is not None and not validate(c, r["response"])


def load_done(out: Path, p_sha: str, chunks: dict) -> set[str]:
    done = set()
    f = out / "responses_raw.jsonl"
    if f.exists():
        for line in open(f, encoding="utf-8"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("prompt_sha256") == p_sha and eff_ok(r, chunks):
                done.add(r["key"])
    return done


def run_once(a):
    """未処理チャンクを1巡処理する。(未処理数, 致命的エラーで中断したか, 最終失敗数) を返す。"""
    out = run_dir(a.run_name)
    system, p_sha = load_prompt()
    if sha((out / "system_prompt.txt").read_bytes()) != p_sha:
        sys.exit("プロンプトが build 時と異なる。run-name を分けて build し直すこと。")
    todo = []
    n_expect = sum(1 for _ in open(out / "chunk_index.csv", encoding="utf-8")) - 1
    all_lines = open(out / "inputs.jsonl", encoding="utf-8").read().splitlines()
    if len(all_lines) != n_expect:
        sys.exit(f"inputs.jsonl の行数 {len(all_lines)} が chunk_index の {n_expect} と一致しない（読込失敗の疑い）。中止")
    chunks = {}
    for line in all_lines:
        c = json.loads(line)
        chunks[chunk_key(c, sha(line.encode()), p_sha)] = c
    done = load_done(out, p_sha, chunks)
    for line in all_lines:
        c = json.loads(line)
        if a.only_item and c["item"] != a.only_item:
            continue
        k = chunk_key(c, sha(line.encode()), p_sha)
        if k not in done:
            todo.append((k, line.rstrip("\n"), c))
    if a.limit:
        todo = todo[:a.limit]
    print(f"{time.strftime('%H:%M:%S')} 未処理 {len(todo)} 件（検証済み {len(done)} 件は飛ばす）", flush=True)
    if not todo:
        return 0, False, 0
    lock = threading.Lock()
    raw_f = open(out / "responses_raw.jsonl", "a", encoding="utf-8")
    log_new = not (out / "processing_log.csv").exists()
    log_f = open(out / "processing_log.csv", "a", encoding="utf-8", newline="")
    lw = csv.writer(log_f)
    if log_new:
        lw.writerow(["key", "accession_no", "item", "chunk_id", "status", "attempts", "validation_failures", "reason", "cost_usd", "sec", "input_tokens", "output_tokens"])
    stop = threading.Event()
    M = CFG["model"]

    def work(k, line, c):
        if stop.is_set():
            return None
        in_sha = sha(line.encode())
        tmp = tempfile.mkdtemp(prefix="rel_")
        status, reason, vfail, cost, sec, tin, tout = "failed", "", 0, 0.0, 0.0, 0, 0
        n = 0
        for n in range(1, M["max_retries"] + 2):
            t0 = time.time()
            rec = dict(key=k, accession_no=c["accession_no"], item=c["item"], chunk_id=c["chunk_id"], attempt=n,
                       input_sha256=in_sha, prompt_sha256=p_sha, requested_model=M["id"], effort=M["effort"],
                       at=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
            try:
                p = call_claude(system, line, tmp)
                rec.update(returncode=p.returncode, stdout=p.stdout, stderr=p.stderr[-500:])
                rec["sec"] = round(time.time() - t0, 1)
                so, usage, models, res = parse_stdout(p.stdout)
                rec.update(usage=usage, response_models=models)
                if res.get("is_error"):
                    msg = str(res.get("result"))
                    rec.update(validation_ok=False, errors=[f"実行エラー: {msg[:300]}"])
                    if any(w in msg.lower() for w in FATAL):
                        rec["fatal"] = True
                        stop.set()
                else:
                    errs = validate(c, so)
                    rec.update(validation_ok=not errs, errors=errs[:30], response=so)
            except subprocess.TimeoutExpired:
                rec.update(validation_ok=False, errors=["timeout"], sec=round(time.time() - t0, 1))
            except Exception as e:
                rec.update(validation_ok=False, errors=[f"{type(e).__name__}: {e}"], sec=round(time.time() - t0, 1))
            u = (rec.get("usage") or {}).get("usage") or {}
            cost += float((rec.get("usage") or {}).get("total_cost_usd") or 0)
            sec += rec.get("sec", 0)
            tin += int(u.get("input_tokens", 0) or 0) + int(u.get("cache_creation_input_tokens", 0) or 0) + int(u.get("cache_read_input_tokens", 0) or 0)
            tout += int(u.get("output_tokens", 0) or 0)
            with lock:
                raw_f.write(json.dumps(rec, ensure_ascii=False) + "\n"); raw_f.flush()
            if rec["validation_ok"]:
                status = "ok"; break
            vfail += 1
            reason = "; ".join(rec.get("errors", []))[:300]
            if rec.get("fatal"):
                break
        with lock:
            lw.writerow([k, c["accession_no"], c["item"], c["chunk_id"], status, n, vfail, "" if status == "ok" else reason,
                         round(cost, 4), round(sec, 1), tin, tout]); log_f.flush()
        return status

    ok = fail = 0
    t0 = time.time()
    with ThreadPoolExecutor(M["workers"]) as ex:
        futs = [ex.submit(work, *t) for t in todo]
        for i, f in enumerate(as_completed(futs), 1):
            r = f.result()
            ok += r == "ok"; fail += r == "failed"
            if i % 20 == 0 or i == len(futs):
                print(f"{i}/{len(futs)} ok={ok} failed={fail} {time.time() - t0:.0f}s", flush=True)
    raw_f.close(); log_f.close()
    if stop.is_set():
        print("認証・利用枠・モデル利用不可などの致命的エラーで中断。processing_log / responses_raw を確認。再開は同じコマンド。", flush=True)
    return len(todo), stop.is_set(), fail


def stage_run(a):
    """--loop: 利用枠切れ等で中断しても待って再開し、全チャンクが検証済みになるまで続ける。"""
    passes = 0
    while True:
        n, fatal, fail = run_once(a)
        sync_out(a.run_name)
        if n == 0 or not a.loop:
            break
        if fatal:
            print(f"{time.strftime('%H:%M:%S')} {a.wait_min} 分待って再開（利用枠・認証の回復待ち）", flush=True)
            time.sleep(a.wait_min * 60)
            continue
        passes += 1
        if fail == 0 or passes >= 3:   # 通信・検証失敗は最大3巡まで再試行し、残りは未完了として報告
            break


# ---------------------------------------------------------------- verify / aggregate
def best_responses(out: Path, p_sha: str, chunks: dict):
    """検証済み応答（鍵ごとに最初の ok）と、鍵ごとの失敗記録。"""
    ok, bad = {}, defaultdict(list)
    if not (out / "responses_raw.jsonl").exists():
        return ok, bad
    for line in open(out / "responses_raw.jsonl", encoding="utf-8"):
        r = json.loads(line)
        if r.get("prompt_sha256") != p_sha:
            continue
        if eff_ok(r, chunks):
            ok.setdefault(r["key"], r)
        else:
            bad[r["key"]].append(r)
    return ok, bad


def stage_verify(a):
    out = run_dir(a.run_name)
    _, p_sha = load_prompt()
    inputs = {}
    for line in open(out / "inputs.jsonl", encoding="utf-8"):
        c = json.loads(line); inputs[chunk_key(c, sha(line.rstrip("\n").encode()), p_sha)] = c
    ok, _ = best_responses(out, p_sha, inputs)
    n = bad = 0
    for k, r in ok.items():
        if k in inputs:
            n += 1
            e = validate(inputs[k], r["response"])
            if e:
                bad += 1; print(k, e[:2])
    print(f"再検証 {n} 件, 不合格 {bad} 件")


def item_ref(s: str) -> str:
    m = re.search(r"\b(?:item\s*)?(1\s*[ABC]|[2-9]\s*[AB]?|1)\b", s, re.I)
    return re.sub(r"\s+", "", m.group(1)).upper() if m else s.strip()


def stage_aggregate(a):
    out = run_dir(a.run_name)
    _, p_sha = load_prompt()
    inputs = {}
    for line in open(out / "inputs.jsonl", encoding="utf-8"):
        c = json.loads(line); inputs[chunk_key(c, sha(line.rstrip("\n").encode()), p_sha)] = c
    ok, bad = best_responses(out, p_sha, inputs)
    led = list(csv.DictReader(open(out / "filing_ledger.csv", encoding="utf-8")))
    idx = {(r["accession_no"], r["item"]): r for r in led}
    # 証拠: 同一（提出番号, Item, type, 根拠(role,unit,quote)の集合）を1件に。意味上の同一性は推測しない
    seen, evid, xrefs, xseen = {}, [], [], set()
    chunk_done = Counter()
    for k, r in ok.items():
        c = inputs.get(k)
        if c is None:
            continue
        chunk_done[(c["accession_no"], c["item"])] += 1
        res = r["response"]
        tgt = {u["id"] for u in c["units"] if u["role"] == "target"}
        utext = {u["id"]: u["text"] for u in c["units"]}
        res = json.loads(json.dumps(res))
        for f in res["findings"]:
            for e in f["evidence"]:
                q = locate(e["quote"], utext[e["unit_id"]])
                if q != e["quote"]:
                    e["quote_model"], e["quote"] = e["quote"], q      # 空白の差のみ。原文側の表記を採用
        for x in res["cross_references"]:
            q = locate(x["quote"], utext[x["unit_id"]])
            if q != x["quote"]:
                x["quote_model"], x["quote"] = x["quote"], q
        for f in res["findings"]:
            sig = (c["accession_no"], c["item"], f["type"], tuple(sorted((e["role"], e["unit_id"], e["quote"]) for e in f["evidence"])))
            if sig in seen:
                seen[sig]["n_duplicates_removed"] += 1; continue
            rec = dict(accession_no=c["accession_no"], item=c["item"], chunk_id=c["chunk_id"], **f,
                       evidence_in_context_only=all(e["unit_id"] not in tgt for e in f["evidence"]), n_duplicates_removed=0)
            seen[sig] = rec; evid.append(rec)
        for x in res["cross_references"]:
            s = (c["accession_no"], c["item"], x["unit_id"], x["quote"])
            if s in xseen:
                continue
            xseen.add(s)
            xrefs.append(dict(accession_no=c["accession_no"], item=c["item"], chunk_id=c["chunk_id"], referenced_item_norm=item_ref(x["referenced_item"]), **x))
    with open(out / "evidence.jsonl", "w", encoding="utf-8") as f:
        for r in evid:
            f.write(json.dumps(dict(record="finding", **r), ensure_ascii=False) + "\n")
        for r in xrefs:
            f.write(json.dumps(dict(record="cross_reference", **r), ensure_ascii=False) + "\n")
    by_f = defaultdict(list)
    for r in evid:
        by_f[(r["accession_no"], r["item"])].append(r)
    by_x = defaultdict(list)
    for r in xrefs:
        by_x[(r["accession_no"], r["item"])].append(r)
    cols = ["accession_no", "item", "fiscal_year", "ciks", "required_1c", "item_status", "body_state", "n_chunks", "n_chunks_done",
            "processing_state", "business_impact", "digital_dependency", "any_relation", "n_findings", "n_bi", "n_ddp",
            "n_realized", "n_hypothetical", "n_unclear", "has_cross_ref", "n_cross_ref", "xref_to_1a"]
    rows = []
    for r in led:
        key = (r["accession_no"], r["item"])
        body = r["item_status"] in CFG["ledger"]["run_status"]
        n_ch = int(r["n_chunks"]); nd = chunk_done.get(key, 0)
        complete = body and n_ch > 0 and nd == n_ch
        fs = by_f.get(key, [])
        bi = sum(f["type"] == "business_impact" for f in fs); dd = sum(f["type"] == "digital_dependency_path" for f in fs)
        meas = (lambda v: int(v)) if complete else (lambda v: "")
        xs = by_x.get(key, [])
        rows.append(dict(accession_no=r["accession_no"], item=r["item"], fiscal_year=r["fiscal_year"], ciks=r["ciks"], required_1c=r["required_1c"],
                         item_status=r["item_status"], body_state="body" if body else r["item_status"], n_chunks=n_ch, n_chunks_done=nd,
                         processing_state=("complete" if complete else "incomplete" if body else "no_body"),
                         business_impact=meas(bi + dd > 0), digital_dependency=meas(dd > 0), any_relation=meas(bi + dd > 0),
                         n_findings=len(fs), n_bi=bi, n_ddp=dd,
                         n_realized=sum(f["modality"] == "realized" for f in fs), n_hypothetical=sum(f["modality"] == "hypothetical" for f in fs),
                         n_unclear=sum(f["modality"] == "unclear" for f in fs),
                         has_cross_ref=int(bool(xs)) if body else "", n_cross_ref=len(xs), xref_to_1a=int(any(x["referenced_item_norm"] == "1A" for x in xs)) if body else ""))
    with open(out / "filing_item.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, cols); w.writeheader(); w.writerows(rows)
    paper_tables(out, rows)
    write_report(out, rows, ok, bad, inputs)
    sync_out(a.run_name)


def paper_tables(out: Path, rows: list[dict]):
    T = []
    yrs = sorted({int(r["fiscal_year"]) for r in rows})

    def add(table, fy, metric, cat, num, den, excl, note=""):
        T.append(dict(table=table, fiscal_year=fy, metric=metric, category=cat, numerator=num, denominator=den, excluded=excl, note=note))
    # 表1: Item 1C 本文の抽出結果（台帳の定義）。処理の成否には依存しない
    for fy in yrs:
        c = [r for r in rows if r["item"] == "1C" and int(r["fiscal_year"]) == fy]
        if not c:
            continue
        req = [r for r in c if r["required_1c"] == "True"]
        non = [r for r in c if r["required_1c"] != "True"]
        n = len(req)
        add("T1", fy, "1C_filings_total", "all", len(c), len(c), 0)
        add("T1", fy, "required_1c", "適用対象", n, len(c), len(non), "期末が2023-12-15以降")
        for st in ["body_present", "reference_only", "heading_only", "not_applicable", "unmeasured_extraction_failed", "quarantined", "unmeasured_input_missing"]:
            add("T1", fy, "required_1c_status", st, sum(r["item_status"] == st for r in req), n, 0)
        add("T1", fy, "not_required_1c_status", "適用対象外(全体)", len(non), len(c), 0, "うち本文あり=%d" % sum(r["item_status"] == "body_present" for r in non))
    # 表2: 1A と 1C の同一書類内比較
    for fy in yrs:
        pair = defaultdict(dict)
        for r in rows:
            if int(r["fiscal_year"]) == fy:
                pair[r["accession_no"]][r["item"]] = r
        elig = [p for p in pair.values() if "1A" in p and "1C" in p and p["1C"]["required_1c"] == "True"]
        den = [p for p in elig if p["1A"]["item_status"] == "body_present" and p["1C"]["item_status"] == "body_present"
               and p["1A"]["processing_state"] == "complete" and p["1C"]["processing_state"] == "complete"]
        if not elig:
            continue
        excl = len(elig) - len(den)
        for metric, col in (("business_impact_any", "any_relation"), ("digital_resource_path", "digital_dependency")):
            cnt = Counter()
            for p in den:
                a_, c_ = p["1A"][col] == 1, p["1C"][col] == 1
                cnt["両方" if a_ and c_ else "1Aのみ" if a_ else "1Cのみ" if c_ else "どちらも検出せず"] += 1
            for cat in ("1Aのみ", "1Cのみ", "両方", "どちらも検出せず"):
                add("T2", fy, metric, cat, cnt[cat], len(den), excl, "分母: 1C適用対象で両Itemの本文あり・処理完了")
        add("T2", fy, "1C_xref_to_1A", "1Cから1Aへの明示参照あり書類数", sum(p["1C"]["xref_to_1a"] == 1 for p in den), len(den), excl, "参照先の関係は1Cに加算しない")
        add("T2", fy, "1C_xref_to_1A", "参照件数(1C内, 1A宛)", sum(int(p["1C"]["n_cross_ref"]) for p in den), len(den), excl, "")
    # FY2022 の 1A は 1C 対応比較と別に示す（1Cが適用前のため）
    for fy in yrs:
        a1 = [r for r in rows if r["item"] == "1A" and int(r["fiscal_year"]) == fy]
        body = [r for r in a1 if r["item_status"] == "body_present"]
        done = [r for r in body if r["processing_state"] == "complete"]
        if not a1:
            continue
        for metric, col in (("business_impact_any", "any_relation"), ("digital_resource_path", "digital_dependency")):
            add("T2b_1A_only", fy, metric, "検出あり", sum(r[col] == 1 for r in done), len(done), len(a1) - len(done), "1A全体の単独集計。FY2022は1C対応比較の対象外")
    with open(out / "paper_tables.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, ["table", "fiscal_year", "metric", "category", "numerator", "denominator", "excluded", "note"])
        w.writeheader(); w.writerows(T)


def write_report(out, rows, ok, bad, inputs):
    c = Counter((r["item"], r["fiscal_year"], r["processing_state"]) for r in rows)
    lines = [f"# 集計報告 {out.name}", "", "| Item | FY | 台帳 | 本文あり | 処理完了 | 未完了 |", "|---|---|---|---|---|---|"]
    for it in ("1A", "1C"):
        for fy in sorted({r["fiscal_year"] for r in rows}):
            tot = sum(1 for r in rows if r["item"] == it and r["fiscal_year"] == fy)
            if not tot:
                continue
            lines.append(f"| {it} | {fy} | {tot} | {c[(it, fy, 'complete')] + c[(it, fy, 'incomplete')]} | {c[(it, fy, 'complete')]} | {c[(it, fy, 'incomplete')]} |")
    nfail = sum(1 for k in bad if k not in ok)
    lines += ["", f"- 検証済みチャンク {len(ok)} / 入力チャンク {len(inputs)}", f"- 最終失敗チャンク {nfail}（検証失敗の試行 {sum(len(v) for v in bad.values())}）",
              "- 結果は「固定したプロンプトで関係が検出された割合」。引用の原文一致はコードで確認済みだが、意味上の妥当性・適合率・再現率は未検証。"]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--stage", required=True, choices=["build", "run", "verify", "aggregate"])
    ap.add_argument("--filter-file", help="build: accession_no 列を持つCSV（試行用の絞り込み）")
    ap.add_argument("--years", type=int, nargs="*")
    ap.add_argument("--items", nargs="*")
    ap.add_argument("--only-item")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--work-root", help="作業フォルダ（ローカル）。指定時は成果物を run フォルダへ複製する")
    ap.add_argument("--loop", action="store_true", help="run: 致命的エラー時に待って再開を繰り返す")
    ap.add_argument("--wait-min", type=int, default=20)
    a = ap.parse_args()
    global WORK_ROOT
    WORK_ROOT = a.work_root
    {"build": stage_build, "run": stage_run, "verify": stage_verify, "aggregate": stage_aggregate}[a.stage](a)


if __name__ == "__main__":
    main()
