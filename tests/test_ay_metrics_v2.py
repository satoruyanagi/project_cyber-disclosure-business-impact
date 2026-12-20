from __future__ import annotations

import math
from pathlib import Path
import sys

import numpy as np
import pytest


METRICS_DIR = Path(__file__).resolve().parents[1] / "pipelines" / "07_ay_metrics"
sys.path.insert(0, str(METRICS_DIR))

from ay_core import (  # noqa: E402
    boilerplate_metrics,
    readability_metrics,
    relevance_scores,
    specificity_counts,
    stickiness_metrics,
    volume_metrics,
)
from ay_text import SentenceUnit, split_sentences  # noqa: E402
from ay_metrics import (  # noqa: E402
    FilingRecord,
    balanced_panel_ciks,
    load_specificity_cache,
    paired_tests,
)


def test_volume_uses_words() -> None:
    result = volume_metrics("Alpha beta, gamma-delta 2025.")
    assert result["n_words"] == 4
    assert result["volume_log_words"] == math.log1p(4)


def test_hard_wrap_does_not_change_sentences_or_readability() -> None:
    plain = "The company operates in the U.S. It manages several facilities."
    wrapped = "The company operates\nin the U.S. It manages\nseveral facilities."
    plain_sentences = split_sentences(plain)
    wrapped_sentences = split_sentences(wrapped)
    assert [unit.text for unit in plain_sentences] == [unit.text for unit in wrapped_sentences]
    assert readability_metrics(plain_sentences) == readability_metrics(wrapped_sentences)


def test_sec_abbreviations_and_item_heading() -> None:
    text = "Item 1A. Risk Factors\n\nAcme Inc. operates in the U.S. No. 2 is material."
    sentences = split_sentences(text)
    assert sentences[0].is_heading
    assert [unit.text for unit in sentences[1:]] == [
        "Acme Inc. operates in the U.S. No. 2 is material."
    ]


class FakeToken:
    def __init__(self, pos: str, entity: str = "") -> None:
        self.pos_ = pos
        self.ent_type_ = entity
        self.is_space = False
        self.is_punct = False


def test_specificity_uses_entity_tokens_over_content_words() -> None:
    tokens = [
        FakeToken("NOUN", "ORG"),
        FakeToken("VERB"),
        FakeToken("NUM", "DATE"),
        FakeToken("NUM", "MONEY"),
    ]
    config = {
        "content_pos": ["NOUN", "VERB", "ADJ", "ADV", "PROPN"],
        "entity_labels": ["ORG", "DATE", "MONEY"],
        "entity_groups": {
            "organization": ["ORG"],
            "location": [],
            "quantity_time": ["DATE", "MONEY"],
            "business_environment": [],
        },
    }
    result = specificity_counts("ignored", lambda _text: tokens, config)
    assert result["n_content"] == 2
    assert result["n_entity_all"] == 3
    assert result["n_entity_noncontent"] == 2
    assert result["specificity"] == 1.5


def _units(*sentences: str) -> list[SentenceUnit]:
    return [SentenceUnit(sentence) for sentence in sentences]


def test_boilerplate_counts_documents_not_repetitions() -> None:
    common = "common risk phrase here"
    documents = {
        "a": _units(common, common, "alpha only words now"),
        "b": _units(common, "bravo only words now"),
        "c": _units(common, "charlie only words now"),
        "d": _units("delta only words now"),
    }
    scores, metadata = boilerplate_metrics(documents, 4, 0.75)
    assert metadata["min_document_count"] == 3
    assert metadata["boilerplate_ngram_count"] == 1
    assert scores["a"] == 8 / 12
    assert scores["b"] == 4 / 8
    assert scores["d"] == 0


def test_stickiness_is_one_when_only_sentence_order_changes() -> None:
    current = _units("Second sentence.", "First sentence.")
    previous = _units("First sentence.", "Second sentence.")
    result = stickiness_metrics(current, previous)
    assert result["stickiness"] == 1
    assert result["matched_exact_count"] == 2


def test_stickiness_addition_uses_dummy_cost() -> None:
    previous = _units("Stable sentence.")
    current = _units("Stable sentence.", "Added.")
    result = stickiness_metrics(current, previous)
    expected = 1 - len("Added.") / (len("Stable sentence.") * 2 + len("Added."))
    assert result["stickiness"] == expected
    assert result["added_sentence_count"] == 1


def test_global_relevance_same_different_and_missing() -> None:
    risk = {
        ("a", 2024): "apple banana strategy",
        ("b", 2024): "orange pear market",
        ("c", 2024): "missing business text",
    }
    business = {
        ("a", 2024): "apple banana strategy",
        ("b", 2024): "galaxy rocket planet",
    }
    config = {
        "lowercase": True,
        "token_pattern": r"(?u)\b[A-Za-z][A-Za-z0-9'-]+\b",
        "stop_words": None,
        "ngram_range": [1, 1],
        "min_df": 1,
        "max_df": 1.0,
        "sublinear_tf": True,
    }
    scores, metadata = relevance_scores(risk, business, config)
    assert scores[("a", 2024)] == 1
    assert scores[("b", 2024)] == 0
    assert ("c", 2024) not in scores
    assert metadata["fit_corpus_scope"] == "all_selected_years_item1a_plus_item1"


def test_empty_readability_is_missing() -> None:
    result = readability_metrics([SentenceUnit("RISK FACTORS", is_heading=True)])
    assert np.isnan(result["flesch_reading_ease"])


def test_specificity_cache_recovers_valid_rows_before_damaged_tail(tmp_path: Path) -> None:
    path = tmp_path / "specificity.jsonl"
    path.write_text(
        '{"accession_no":"a","text_sha256":"t","config_sha256":"c",'
        '"model_name":"m","spacy_version":"s","script_version":"v"}\n'
        '{damaged',
        encoding="utf-8",
    )
    with pytest.warns(UserWarning, match="Ignoring cache line"):
        rows = load_specificity_cache(path)
    assert len(rows) == 1


def _record(cik: str, year: int, text: str, status: str = "success") -> FilingRecord:
    return FilingRecord(cik, year, f"{cik}-{year}", cik, "", status, text, "10-K")


def test_balanced_panel_requires_eligible_item_1a_every_year() -> None:
    long_text = "Risk sentence about operations. " * 200
    records = {}
    for year in (2022, 2023, 2024, 2025):
        records[("A", year)] = _record("A", year, long_text)          # all years
        if year != 2023:
            records[("B", year)] = _record("B", year, long_text)      # year missing
        records[("C", year)] = _record("C", year, "short" if year == 2024 else long_text)
        records[("D", year)] = _record("D", year, long_text, "failed" if year == 2025 else "success")
    panel, candidates = balanced_panel_ciks(records, [2022, 2023, 2024, 2025], 2000)
    assert panel == {"A"}
    assert candidates == 4


def test_paired_tests_use_pre_post_firm_means_and_skip_excluded_year() -> None:
    import pandas as pd

    rows = []
    for cik, (pre, post) in {"a": (1.0, 2.0), "b": (2.0, 4.0), "c": (3.0, 3.5)}.items():
        for year, value in ((2022, pre), (2023, 99.0), (2024, post), (2025, post + 1)):
            rows.append({"cik": cik, "fiscal_year": year, "volume_log_words": value,
                         "stickiness": np.nan if year == 2022 else 0.9})
    cfg = {"pre_years": [2022], "post_years": [2024, 2025], "excluded_years": [2023]}
    result = paired_tests(pd.DataFrame(rows), cfg).set_index("metric")
    volume = result.loc["volume_log_words"]
    assert volume["n_firms"] == 3
    assert math.isclose(volume["pre_mean"], 2.0)
    assert math.isclose(volume["post_mean"], np.mean([2.5, 4.5, 4.0]))   # FY2023 value 99 ignored
    assert math.isclose(volume["glass_delta"], volume["diff"] / volume["pre_sd"])
    assert result.loc["stickiness", "n_firms"] == 0                      # no pre-period value
    assert result.loc["stickiness", "note"] == "no_complete_pre_post_pairs"
