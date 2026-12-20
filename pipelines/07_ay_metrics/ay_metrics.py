"""Compute Aikawa-Yoshida-inspired Form 10-K disclosure metrics (v2; v3 adds --panel)."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import pathlib
import platform
import re
import shutil
import sys
import time
import warnings
from typing import Any, Iterable

import numpy as np
import pandas as pd
import yaml

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / "common")]
from common import iter_section_lines, load_cfg, resolve  # noqa: E402

from ay_core import (  # noqa: E402
    boilerplate_metrics,
    readability_metrics,
    relevance_scores,
    specificity_counts_doc,
    stickiness_metrics,
    volume_metrics,
)
from ay_text import SentenceUnit, normalize_layout, split_sentences  # noqa: E402


HERE = pathlib.Path(__file__).resolve().parent
SCRIPT_VERSION = "3.0.0"
# Specificity counts do not depend on the panel option; keep the v2 value so that
# a verified v2 cache (same text, config, model, spaCy) stays reusable in v3.
SPECIFICITY_CACHE_VERSION = "2.1.2"


@dataclass(frozen=True)
class FilingRecord:
    cik: str
    fiscal_year: int
    accession_no: str
    company_name: str
    filing_date: str
    status: str
    text: str
    form: str


def sha256_text(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def stable_hash(value: Any) -> str:
    content = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return sha256_text(content)


def normalized_text(text: str) -> str:
    return "\n".join(block for block, _is_heading in normalize_layout(text))


def make_record(raw: dict, fiscal_year: int) -> FilingRecord:
    return FilingRecord(
        cik=str(raw.get("cik", "")),
        fiscal_year=int(raw.get("fiscal_year", fiscal_year)),
        accession_no=str(raw.get("accession_no", "")),
        company_name=str(raw.get("company_name", "")),
        filing_date=str(raw.get("filing_date", "")),
        status=str(raw.get("status", "missing")),
        text=str(raw.get("text") or ""),
        form=str(raw.get("form") or raw.get("form_type") or ""),
    )


def load_section_records(cfg: dict, section: str, years: Iterable[int]) -> list[FilingRecord]:
    records: list[FilingRecord] = []
    for fiscal_year in years:
        try:
            records.extend(
                make_record(json.loads(line), fiscal_year)
                for line in iter_section_lines(cfg, section, fiscal_year)
            )
        except FileNotFoundError:
            continue
    return records


def select_filing_records(
    records: list[FilingRecord],
) -> tuple[dict[tuple[str, int], FilingRecord], list[dict[str, Any]]]:
    """Select original 10-K deterministically; unresolved duplicates stay excluded."""
    grouped: dict[tuple[str, int], list[FilingRecord]] = {}
    for record in records:
        grouped.setdefault((record.cik, record.fiscal_year), []).append(record)
    selected: dict[tuple[str, int], FilingRecord] = {}
    duplicate_log: list[dict[str, Any]] = []
    for key, candidates in grouped.items():
        ordered = sorted(candidates, key=lambda item: (item.filing_date, item.accession_no))
        originals = [item for item in ordered if item.form.upper() == "10-K"]
        if len(ordered) == 1:
            selected[key] = ordered[0]
            continue
        if originals:
            chosen = originals[0]
            reason = "original_10-k_preferred"
        else:
            chosen = FilingRecord(
                **{**asdict(ordered[0]), "status": "duplicate_unresolved", "text": ""}
            )
            reason = "duplicate_without_form_metadata"
        selected[key] = chosen
        duplicate_log.append(
            {
                "cik": key[0],
                "fiscal_year": key[1],
                "selected_accession": chosen.accession_no,
                "candidate_accessions": [item.accession_no for item in ordered],
                "reason": reason,
            }
        )
    return selected, duplicate_log


def eligibility(record: FilingRecord, minimum_chars: int) -> dict[str, Any]:
    normalized = normalized_text(record.text) if record.text else ""
    n_chars = len(re.sub(r"\s+", "", normalized))
    if record.status == "duplicate_unresolved":
        reason = "duplicate_unresolved"
    elif record.status != "success":
        reason = f"extraction_{record.status}"
    elif not normalized:
        reason = "section_missing"
    elif n_chars < minimum_chars:
        reason = "short"
    else:
        reason = ""
    return {
        "eligible": int(not reason),
        "exclusion_reason": reason,
        "short": int(reason == "short"),
        "section_missing": int(reason == "section_missing"),
        "n_chars_no_space": n_chars,
        "normalized_text": normalized,
    }


def balanced_panel_ciks(
    risk_records: dict[tuple[str, int], FilingRecord],
    years: Iterable[int],
    minimum_chars: int,
) -> tuple[set[str], int]:
    """CIKs whose Item 1A is eligible in every year of ``years`` (balanced panel)."""
    required = set(years)
    eligible_years: dict[str, set[int]] = {}
    candidates: set[str] = set()
    for (cik, year), record in risk_records.items():
        candidates.add(cik)
        if eligibility(record, minimum_chars)["eligible"]:
            eligible_years.setdefault(cik, set()).add(year)
    panel = {cik for cik, got in eligible_years.items() if required <= got}
    return panel, len(candidates)


def paired_tests(frame: pd.DataFrame, panel_cfg: dict) -> pd.DataFrame:
    """Paired pre/post comparison on the balanced panel (per-firm period means)."""
    from scipy import stats

    pre_years = panel_cfg["pre_years"]
    post_years = panel_cfg["post_years"]
    metrics = [
        "volume_log_words", "specificity", "flesch_reading_ease",
        "boilerplate_4gram_75pct", "stickiness",
        "relevance_item1_business_global_tfidf",
    ]
    out: list[dict[str, Any]] = []
    for metric in metrics:
        if metric not in frame.columns:
            frame = frame.assign(**{metric: np.nan})
        wide = frame.pivot(index="cik", columns="fiscal_year", values=metric)
        row: dict[str, Any] = {
            "metric": metric,
            "pre_years": "|".join(map(str, pre_years)),
            "post_years": "|".join(map(str, post_years)),
            "excluded_years": "|".join(map(str, panel_cfg["excluded_years"])),
        }
        have = all(year in wide.columns for year in [*pre_years, *post_years])
        pairs = pd.DataFrame()
        if have:
            pre = wide[pre_years].mean(axis=1, skipna=False)
            post = wide[post_years].mean(axis=1, skipna=False)
            pairs = pd.concat([pre.rename("pre"), post.rename("post")], axis=1).dropna()
        n = len(pairs)
        if n < 2:
            out.append({**row, "n_firms": n, "note": "no_complete_pre_post_pairs"})
            continue
        diff = pairs["post"] - pairs["pre"]
        test = stats.ttest_rel(pairs["post"], pairs["pre"])
        sd_pre = float(pairs["pre"].std(ddof=1))
        out.append({
            **row,
            "n_firms": n,
            "pre_mean": float(pairs["pre"].mean()),
            "pre_sd": sd_pre,
            "post_mean": float(pairs["post"].mean()),
            "post_sd": float(pairs["post"].std(ddof=1)),
            "diff": float(diff.mean()),
            "t_stat": float(test.statistic),
            "p_value": float(test.pvalue),
            "glass_delta": float(diff.mean() / sd_pre) if sd_pre else np.nan,
            "note": "",
        })
    return pd.DataFrame(out)


def specificity_cache_key(record: FilingRecord, text_hash: str, context: dict) -> tuple:
    return (
        record.accession_no,
        text_hash,
        context["config_sha256"],
        context["model_name"],
        context["spacy_version"],
        context["script_version"],
    )


def load_specificity_cache(path: pathlib.Path) -> dict[tuple, dict]:
    rows: dict[tuple, dict] = {}
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            try:
                row = json.loads(line)
                key = (
                    row["accession_no"], row["text_sha256"], row["config_sha256"],
                    row["model_name"], row["spacy_version"], row["script_version"],
                )
                rows[key] = row
            except (json.JSONDecodeError, KeyError) as error:
                warnings.warn(f"Ignoring cache line {path}:{line_number}: {error}")
    return rows


def run_specificity(
    records: dict[tuple[str, int], FilingRecord],
    eligible_keys: set[tuple[str, int]],
    config: dict,
    cache_path: pathlib.Path,
    force: bool,
    no_cache: bool,
) -> dict[tuple[str, int], dict[str, Any]]:
    import spacy

    context = {
        "config_sha256": stable_hash(config),
        "model_name": config["model"],
        "spacy_version": spacy.__version__,
        "script_version": SPECIFICITY_CACHE_VERSION,
    }
    cached = {} if force or no_cache else load_specificity_cache(cache_path)
    nlp = spacy.load(config["model"], disable=["parser", "lemmatizer"])
    nlp.max_length = max(nlp.max_length, config.get("max_length", 2_000_000))
    output: dict[tuple[str, int], dict[str, Any]] = {}
    pending: list[tuple[tuple[str, int], FilingRecord, str, tuple]] = []
    for key in sorted(eligible_keys):
        record = records[key]
        text_hash = sha256_text(record.text)
        cache_key = specificity_cache_key(record, text_hash, context)
        row = cached.get(cache_key)
        if row is None:
            pending.append((key, record, text_hash, cache_key))
        else:
            output[key] = row
    process_count = config.get("workers", 1) if len(pending) >= 100 else 1
    texts = (record.text for _key, record, _hash, _cache_key in pending)
    documents = nlp.pipe(
        texts,
        batch_size=config.get("batch_size", 4),
        n_process=process_count,
    )
    cache_handle = None
    if pending and not no_cache:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_handle = cache_path.open("a", encoding="utf-8")
    try:
        for index, ((key, record, text_hash, _cache_key), document) in enumerate(
            zip(pending, documents),
            1,
        ):
            row = {
                "accession_no": record.accession_no,
                "cik": record.cik,
                "fiscal_year": record.fiscal_year,
                "text_sha256": text_hash,
                **context,
                "created_at": datetime.now(timezone.utc).isoformat(),
                **specificity_counts_doc(document, config),
            }
            output[key] = row
            if cache_handle:
                cache_handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                cache_handle.flush()
            if index % 100 == 0:
                print(f"specificity {index}/{len(pending)}", flush=True)
    finally:
        if cache_handle:
            cache_handle.close()
    return output


def base_rows(
    risk_records: dict[tuple[str, int], FilingRecord],
    minimum_chars: int,
) -> tuple[dict[tuple[str, int], dict], dict[tuple[str, int], list[SentenceUnit]]]:
    rows: dict[tuple[str, int], dict] = {}
    sentences: dict[tuple[str, int], list[SentenceUnit]] = {}
    started = time.monotonic()
    ordered_records = sorted(risk_records.items())
    for index, (key, record) in enumerate(ordered_records, 1):
        state = eligibility(record, minimum_chars)
        row = {
            "cik": record.cik,
            "fiscal_year": record.fiscal_year,
            "accession_no": record.accession_no,
            "company_name": record.company_name,
            **{name: value for name, value in state.items() if name != "normalized_text"},
            "previous_year_missing": 0,
            "business_section_missing": 0,
        }
        if state["eligible"]:
            units = split_sentences(state["normalized_text"])
            sentences[key] = units
            row["n_sentences"] = len(units)
            row.update(volume_metrics(state["normalized_text"]))
            row.update(readability_metrics(units))
        rows[key] = row
        if index % 500 == 0:
            elapsed = time.monotonic() - started
            print(f"preprocessing {index}/{len(ordered_records)} ({elapsed:.0f}s)", flush=True)
    return rows, sentences


def add_specificity(rows: dict, specificity: dict) -> None:
    fields = (
        "n_content", "n_entity_all", "n_entity_content", "n_entity_noncontent",
        "specificity", "ent_organization", "ent_location", "ent_quantity_time",
        "ent_business_environment",
    )
    for key, values in specificity.items():
        rows[key].update({field: values.get(field, np.nan) for field in fields})


def add_cross_document_metrics(
    rows: dict[tuple[str, int], dict],
    sentences: dict[tuple[str, int], list[SentenceUnit]],
    risk_records: dict[tuple[str, int], FilingRecord],
    business_records: dict[tuple[str, int], FilingRecord],
    config: dict,
) -> tuple[list[dict], dict[str, Any]]:
    eligible_keys = {key for key, row in rows.items() if row["eligible"]}
    boilerplate_models: list[dict] = []
    for year in sorted({key[1] for key in rows}):
        documents = {key[0]: sentences[key] for key in eligible_keys if key[1] == year}
        scores, metadata = boilerplate_metrics(
            documents,
            config["boilerplate"]["ngram"],
            config["boilerplate"]["min_share"],
        )
        boilerplate_models.append({"fiscal_year": year, **metadata})
        for key in eligible_keys:
            if key[1] == year:
                rows[key]["boilerplate_4gram_75pct"] = scores.get(key[0], np.nan)
    for key in eligible_keys:
        previous_key = (key[0], key[1] - 1)
        if previous_key not in sentences:
            rows[key]["previous_year_missing"] = 1
            rows[key]["stickiness"] = np.nan
        else:
            rows[key].update(stickiness_metrics(sentences[key], sentences[previous_key]))
    risk_texts = {key: normalized_text(risk_records[key].text) for key in eligible_keys}
    business_texts: dict[tuple[str, int], str] = {}
    for key in eligible_keys:
        record = business_records.get(key)
        if not record or record.status != "success" or not record.text.strip():
            rows[key]["business_section_missing"] = 1
            continue
        business_texts[key] = normalized_text(record.text)
    relevance, relevance_model = relevance_scores(
        risk_texts,
        business_texts,
        config["relevance"],
    )
    for key in eligible_keys:
        rows[key]["relevance_item1_business_global_tfidf"] = relevance.get(key, np.nan)
    return boilerplate_models, relevance_model


def pilot_comparison(frame: pd.DataFrame, legacy_dir: pathlib.Path) -> pd.DataFrame:
    mappings = {
        "volume": ("volume", "volume_log_words", "characters_v1_vs_words_v2"),
        "specificity": ("specificity", "specificity", "corrected_denominator"),
        "readability": ("fre", "flesch_reading_ease", "new_segmentation_and_syllables"),
        "boilerplate": ("boilerplate", "boilerplate_4gram_75pct", "8g30pct_vs_4g75pct"),
        "stickiness": ("stickiness", "stickiness", "new_segmentation_and_assignment"),
    }
    output: list[dict[str, Any]] = []
    for year in sorted(frame["fiscal_year"].unique()):
        path = legacy_dir / f"metrics_{year}.csv"
        if not path.exists():
            continue
        legacy = pd.read_csv(path, dtype={"cik": str})
        current = frame[frame["fiscal_year"] == year]
        joined = current.merge(legacy, on=["cik", "fiscal_year"], suffixes=("_v2", "_v1"))
        for metric, (old_column, new_column, reason) in mappings.items():
            old_name = old_column if old_column not in current else f"{old_column}_v1"
            new_name = new_column if new_column not in legacy else f"{new_column}_v2"
            for _, row in joined.iterrows():
                old_value = row.get(old_name, np.nan)
                new_value = row.get(new_name, np.nan)
                difference = np.nan
                if pd.notna(old_value) and pd.notna(new_value):
                    difference = new_value - old_value
                output.append(
                    {
                        "cik": row["cik"], "fiscal_year": year, "metric": metric,
                        "metric_v1": old_value, "metric_v2": new_value,
                        "difference": difference, "difference_reason": reason,
                    }
                )
    return pd.DataFrame(output)


def library_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def cmudict_metadata() -> dict[str, str | None]:
    import nltk

    try:
        corpus = pathlib.Path(str(nltk.data.find("corpora/cmudict"))) / "cmudict"
        return {"path": str(corpus), "sha256": hashlib.sha256(corpus.read_bytes()).hexdigest()}
    except LookupError:
        return {"path": None, "sha256": None}


def write_artifacts(
    frame: pd.DataFrame,
    output_dir: pathlib.Path,
    config_path: pathlib.Path,
    config: dict,
    boilerplate_models: list[dict],
    relevance_model: dict,
    duplicate_log: list[dict],
    mode: str,
    panel_info: dict | None = None,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    metrics_path = output_dir / "metrics_company_year.csv"
    frame.sort_values(["fiscal_year", "cik"]).to_csv(metrics_path, index=False)
    (output_dir / "boilerplate_models.json").write_text(
        json.dumps(boilerplate_models, indent=2), encoding="utf-8"
    )
    duplicate_columns = [
        "cik", "fiscal_year", "selected_accession", "candidate_accessions", "reason"
    ]
    pd.DataFrame(duplicate_log, columns=duplicate_columns).to_csv(
        output_dir / "duplicate_log.csv", index=False
    )
    metric_columns = [
        "volume_log_words", "specificity", "flesch_reading_ease",
        "boilerplate_4gram_75pct", "stickiness",
        "relevance_item1_business_global_tfidf",
    ]
    summary: list[dict[str, Any]] = []
    for year, group in frame.groupby("fiscal_year"):
        row = {
            "fiscal_year": int(year),
            "input_documents": len(group),
            "eligible_documents": int(group["eligible"].sum()),
            "short_documents": int(group["short"].sum()),
        }
        for name in metric_columns:
            row[f"valid_{name}"] = int(group[name].notna().sum())
        summary.append(row)
    pd.DataFrame(summary).to_csv(output_dir / "summary_by_year.csv", index=False)
    manifest = {
        "execution_datetime": datetime.now(timezone.utc).isoformat(),
        "script_version": SCRIPT_VERSION,
        "mode": mode,
        "research_usable": mode == "full",
        "git_commit": None,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "library_versions": {
            name: library_version(name)
            for name in (
                "numpy", "pandas", "scipy", "spacy", "scikit-learn",
                "textstat", "rapidfuzz", "nltk",
            )
        },
        "spacy_model": config["specificity"]["model"],
        "readability_syllable_method": "textstat_cmudict_with_pyphen_fallback",
        "cmudict": cmudict_metadata(),
        "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
        "fiscal_years": sorted(frame["fiscal_year"].unique().tolist()),
        "sample_ciks": config["pilot"]["ciks"] if mode == "pilot" else None,
        "boilerplate_fit_scope": (
            f"{mode}_balanced_panel_companies_by_year"
            if panel_info else f"{mode}_companies_by_year"
        ),
        "relevance_fit_scope": "balanced_panel_only" if panel_info else "all_selected",
        "balanced_panel": panel_info,
        "relevance_model": relevance_model,
        "output_files": [metrics_path.name, "summary_by_year.csv", "manifest.json"],
        "metric_directions": {
            "volume_log_words": "higher_is_longer",
            "specificity": "higher_is_more_specific",
            "flesch_reading_ease": "higher_is_easier",
            "boilerplate_4gram_75pct": "higher_is_more_boilerplate",
            "stickiness": "higher_is_more_similar_to_previous_year",
            "relevance_item1_business_global_tfidf": "higher_is_more_lexically_related",
        },
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    shutil.copy2(config_path, output_dir / "ay_config_used.yaml")


def run(args: argparse.Namespace) -> pathlib.Path:
    config_path = HERE / "ay_config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    cfg = load_cfg()
    mode = "pilot" if args.pilot else "full"
    panel_cfg = config.get("panel") if args.panel else None
    if args.panel and not panel_cfg:
        raise ValueError("--panel requires a 'panel' section in ay_config.yaml")
    low, high = config["years"]
    years = config["pilot"]["years"] if args.pilot else list(range(low, high + 1))
    risk_raw = load_section_records(cfg, config["risk_section"], years)
    business_raw = load_section_records(cfg, config["business_section"], years)
    if args.pilot:
        selected_ciks = set(config["pilot"]["ciks"])
        risk_raw = [record for record in risk_raw if record.cik in selected_ciks]
        business_raw = [record for record in business_raw if record.cik in selected_ciks]
    risk_records, risk_duplicates = select_filing_records(risk_raw)
    business_records, business_duplicates = select_filing_records(business_raw)
    panel_info: dict | None = None
    if panel_cfg:
        panel_ciks, candidate_count = balanced_panel_ciks(
            risk_records, years, config["min_chars_no_space"]
        )
        risk_records = {k: v for k, v in risk_records.items() if k[0] in panel_ciks}
        business_records = {k: v for k, v in business_records.items() if k[0] in panel_ciks}
        risk_duplicates = [d for d in risk_duplicates if d["cik"] in panel_ciks]
        business_duplicates = [d for d in business_duplicates if d["cik"] in panel_ciks]
        panel_info = {
            "required_years": sorted(years),
            "definition": "Item 1A eligible (not missing/short/duplicate-unresolved) in every required year",
            "candidate_ciks": candidate_count,
            "panel_ciks": len(panel_ciks),
            "pre_years": panel_cfg["pre_years"],
            "post_years": panel_cfg["post_years"],
            "excluded_years": panel_cfg["excluded_years"],
        }
        print(f"balanced panel: {len(panel_ciks)} of {candidate_count} CIKs", flush=True)
    rows, sentences = base_rows(risk_records, config["min_chars_no_space"])
    eligible_keys = {key for key, row in rows.items() if row["eligible"]}
    out_key = panel_cfg["out_dir"] if panel_cfg else config["out_dir"]
    output_dir = resolve(cfg, out_key) / mode
    metrics_path = output_dir / "metrics_company_year.csv"
    if metrics_path.exists() and not args.force:
        raise FileExistsError(f"{metrics_path} exists; use --force")
    seed = panel_cfg.get("specificity_cache_seed") if panel_cfg else None
    cache_path = output_dir / "cache" / "specificity.jsonl"
    if seed and not args.no_cache and not args.force_specificity and not cache_path.exists():
        seed_path = resolve(cfg, seed)
        if seed_path.exists():
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(seed_path, cache_path)  # reused only where all cache-key fields match
    specificity = run_specificity(
        risk_records,
        eligible_keys,
        config["specificity"],
        cache_path,
        args.force_specificity,
        args.no_cache,
    )
    add_specificity(rows, specificity)
    boilerplate_models, relevance_model = add_cross_document_metrics(
        rows, sentences, risk_records, business_records, config
    )
    frame = pd.DataFrame(rows.values())
    write_artifacts(
        frame,
        output_dir,
        config_path,
        config,
        boilerplate_models,
        relevance_model,
        risk_duplicates + business_duplicates,
        mode,
        panel_info,
    )
    if panel_cfg:
        pd.DataFrame({"cik": sorted(panel_ciks)}).to_csv(output_dir / "panel_ciks.csv", index=False)
        paired_tests(frame[frame["eligible"] == 1], panel_cfg).to_csv(
            output_dir / "paired_tests.csv", index=False
        )
    if args.pilot and not panel_cfg:
        comparison = pilot_comparison(frame, resolve(cfg, config["legacy_out_dir"]))
        comparison.to_csv(output_dir / "pilot_v1_v2_comparison.csv", index=False)
    return output_dir


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pilot", action="store_true")
    mode.add_argument("--full", action="store_true")
    parser.add_argument(
        "--panel", action="store_true",
        help="v3: restrict to a balanced panel and write paired pre/post tests",
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--force-specificity", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    return parser.parse_args()


def main() -> None:
    output_dir = run(parse_args())
    print(f"Completed {output_dir}")


if __name__ == "__main__":
    main()
