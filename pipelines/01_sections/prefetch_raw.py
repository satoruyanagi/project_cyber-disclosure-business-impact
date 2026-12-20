"""原本 10-K HTML（10k.html.gz）を Drive から並列で読み、ローカルキャッシュへ複製する（再開可能）。

出力: {local_cache}/raw_html/{fy}/{cik}.html.gz（バイト列は無加工）
既に同サイズの複製があればスキップ。Drive の空読み対策として stat サイズと照合し、不一致は再読込（最大5回）。
"""
from __future__ import annotations

import argparse
import os
import time
from concurrent.futures import ThreadPoolExecutor

import sys, pathlib  # noqa: E401  pipelines/common と pipelines/01_sections を import 先に加える
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("common", "01_sections")]
from common import inp, load_cfg, resolve, years


def copy(args):
    src, dst = args
    want = os.stat(src).st_size
    if dst.exists() and dst.stat().st_size == want:
        return "skip"
    for k in range(5):
        b = src.read_bytes()
        if len(b) == want:
            tmp = dst.with_suffix(".part")
            tmp.write_bytes(b)
            tmp.rename(dst)
            return "ok"
        time.sleep(1 + k)
    return f"error {src}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", type=int, default=64)
    a = ap.parse_args()
    cfg = load_cfg()
    raw = inp(cfg, "raw_10k")
    cache = resolve(cfg, cfg["local_cache"]) / "raw_html"
    for y in years(cfg):
        out = cache / str(y)
        out.mkdir(parents=True, exist_ok=True)
        jobs = [(d / "10k.html.gz", out / f"{d.name}.html.gz")
                for d in sorted((raw / str(y)).iterdir()) if (d / "10k.html.gz").exists()]
        t, n = time.time(), {"ok": 0, "skip": 0, "error": 0}
        with ThreadPoolExecutor(a.threads) as ex:
            for i, r in enumerate(ex.map(copy, jobs)):
                key = r.split()[0]
                n[key] += 1
                if key == "error":
                    print(r, flush=True)
                if i % 1000 == 0:
                    print(f"  {y}: {i}/{len(jobs)}", flush=True)
        print(f"raw {y}: {len(jobs)} files {n} {time.time()-t:.0f}s", flush=True)


if __name__ == "__main__":
    main()
