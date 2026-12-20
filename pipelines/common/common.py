"""form10k_sections 共通: 設定読込とパス解決。"""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path

import yaml

PKG = Path(__file__).resolve().parents[2]         # form10k_sections/（pipelines/common/ から3階層上）
ROOT = PKG.parent                                 # project_disclosure/


def load_cfg() -> dict:
    with open(PKG / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def resolve(cfg: dict, p: str) -> Path:
    p = p.format(run_name=cfg["run_name"])
    return Path(os.path.expanduser(p)) if p.startswith("~") else ROOT / p


def inp(cfg: dict, key: str) -> Path:
    return resolve(cfg, cfg["inputs"][key])


def section_path(cfg: dict, sec: str, fy, run_name: str | None = None) -> Path:
    """セクション本文 {outputs}/{section_dirs[sec]}/{fy}.jsonl.gz。run_name を渡すとその実行の出力を指す。"""
    c = cfg if run_name is None else {**cfg, "run_name": run_name}
    return resolve(c, c["outputs"]) / cfg["section_dirs"][sec] / f"{fy}.jsonl.gz"


def iter_section_lines(cfg: dict, sec: str, fy):
    """Read the annual gzip file or all configured parts in order."""
    path = section_path(cfg, sec, fy)
    count = cfg.get("section_shards", {}).get(sec, {}).get(int(fy), 0)
    paths = [path]
    if count and not path.is_file():
        prefix = path.name.removesuffix(".jsonl.gz")
        paths = [path.with_name(f"{prefix}.part{i:02d}.jsonl.gz")
                 for i in range(1, count + 1)]
        missing = next((part for part in paths if not part.is_file()), None)
        if missing is not None:
            raise FileNotFoundError(missing)
    for part in paths:
        with gzip.open(part, "rt", encoding="utf-8") as handle:
            yield from handle


def years(cfg: dict) -> list[int]:
    a, b = cfg["sample"]["years"]
    return list(range(a, b + 1))


def report_date_map(cfg: dict) -> dict:
    """accession → reportDate。inputs.report_dates（FY2023–2025, item1c_study）と
    inputs.report_dates_extra（それ以外の年度, fetch_report_dates.py）を合わせて読む。"""
    rd = {}
    for key in ("report_dates", "report_dates_extra"):
        if key not in cfg["inputs"]:
            continue
        p = inp(cfg, key)
        if not p.exists():
            continue
        with open(p) as fh:
            for line in fh:
                if line.strip():
                    for acc, (_f, rdate, _fd) in json.loads(line)["acc"].items():
                        rd.setdefault(acc, rdate)
    return rd
