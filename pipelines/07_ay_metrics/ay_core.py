"""Pure metric calculations for the Aikawa-Yoshida Form 10-K adaptation."""

from __future__ import annotations

from collections import Counter
import math
import re
from typing import Any

import numpy as np

from ay_text import SentenceUnit, words


def volume_metrics(text: str) -> dict[str, float | int]:
    n_words = len(words(text))
    return {
        "n_words": n_words,
        "volume_log_words": math.log1p(n_words),
    }


def _syllable_total(tokens: list[str]) -> int:
    import textstat

    fixed_count = 0
    ordinary: list[str] = []
    for word in tokens:
        if word.isdigit() or re.fullmatch(r"[A-Z](?:[A-Z.]*)", word):
            fixed_count += 1
        elif "-" in word:
            ordinary.extend(part for part in word.split("-") if part)
        else:
            ordinary.append(word)
    estimated = textstat.syllable_count(" ".join(ordinary)) if ordinary else 0
    return fixed_count + estimated


def readability_metrics(sentences: list[SentenceUnit]) -> dict[str, float | int]:
    body = [sentence for sentence in sentences if not sentence.is_heading]
    body_words = [token for sentence in body for token in words(sentence.text)]
    n_sentences = sum(bool(words(sentence.text)) for sentence in body)
    n_words = len(body_words)
    if not n_sentences or not n_words:
        return {
            "readability_n_sentences": n_sentences,
            "readability_n_words": n_words,
            "readability_n_syllables": 0,
            "flesch_reading_ease": np.nan,
        }
    n_syllables = _syllable_total(body_words)
    score = 206.835 - 1.015 * n_words / n_sentences - 84.6 * n_syllables / n_words
    return {
        "readability_n_sentences": n_sentences,
        "readability_n_words": n_words,
        "readability_n_syllables": n_syllables,
        "flesch_reading_ease": score,
    }


def specificity_counts(text: str, nlp: Any, config: dict) -> dict[str, int | float]:
    return specificity_counts_doc(nlp(text), config)


def specificity_counts_doc(document: Any, config: dict) -> dict[str, int | float]:
    content_pos = set(config["content_pos"])
    labels = set(config["entity_labels"])
    n_content = 0
    n_entity_all = 0
    n_entity_content = 0
    category_counts = {name: 0 for name in config["entity_groups"]}
    label_to_category = {
        label: name
        for name, group_labels in config["entity_groups"].items()
        for label in group_labels
    }
    for token in document:
        if token.is_space or token.is_punct:
            continue
        is_content = token.pos_ in content_pos
        is_entity = token.ent_type_ in labels
        n_content += int(is_content)
        n_entity_all += int(is_entity)
        n_entity_content += int(is_entity and is_content)
        category = label_to_category.get(token.ent_type_)
        if category:
            category_counts[category] += 1
    specificity = n_entity_all / n_content if n_content else np.nan
    result: dict[str, int | float] = {
        "n_content": n_content,
        "n_entity_all": n_entity_all,
        "n_entity_content": n_entity_content,
        "n_entity_noncontent": n_entity_all - n_entity_content,
        "specificity": specificity,
    }
    result.update({f"ent_{name}": count for name, count in category_counts.items()})
    return result


def _document_frequent(arrays: list[np.ndarray], minimum: int) -> np.ndarray:
    unique = [np.unique(array[array >= 0]) for array in arrays]
    combined = np.concatenate(unique) if unique else np.array([], dtype=np.int64)
    keys, counts = np.unique(combined, return_counts=True)
    return keys[counts >= minimum]


def boilerplate_metrics(
    documents: dict[str, list[SentenceUnit]],
    ngram_size: int = 4,
    min_share: float = 0.75,
) -> tuple[dict[str, float], dict[str, int | float]]:
    """Count document frequency exactly using the memory-bounded 1→2→4 method."""
    if ngram_size != 4:
        raise ValueError("This implementation requires ngram_size=4")
    if not 0 < min_share <= 1:
        raise ValueError("min_share must be in (0, 1]")
    document_ids = sorted(documents)
    minimum = math.ceil(min_share * len(document_ids)) if document_ids else 0
    vocabulary: dict[str, int] = {}
    token_arrays: dict[str, np.ndarray] = {}
    sentence_arrays: dict[str, np.ndarray] = {}
    for document_id in document_ids:
        token_ids: list[int] = []
        sentence_ids: list[int] = []
        for sentence_id, sentence in enumerate(documents[document_id]):
            for token in words(sentence.text.lower()):
                token_ids.append(vocabulary.setdefault(token, len(vocabulary)))
                sentence_ids.append(sentence_id)
        token_arrays[document_id] = np.asarray(token_ids, dtype=np.int64)
        sentence_arrays[document_id] = np.asarray(sentence_ids, dtype=np.int32)
    current = token_arrays
    frequent = _document_frequent(list(current.values()), minimum) if minimum else np.array([])
    span = 1
    while span < ngram_size and len(frequent):
        remapped: dict[str, np.ndarray] = {}
        for document_id, array in current.items():
            indices = np.searchsorted(frequent, array)
            valid = (array >= 0) & (indices < len(frequent))
            safe = np.minimum(indices, len(frequent) - 1)
            remapped[document_id] = np.where(valid & (frequent[safe] == array), safe, -1)
        pairs: dict[str, np.ndarray] = {}
        multiplier = len(frequent) + 1
        for document_id, array in remapped.items():
            length = len(array)
            pair = np.full(length, -1, dtype=np.int64)
            if length > span:
                valid = (array[:-span] >= 0) & (array[span:] >= 0)
                sentence_ids = sentence_arrays[document_id]
                valid &= sentence_ids[:-span] == sentence_ids[span:]
                pair[:-span] = np.where(
                    valid,
                    array[:-span] * multiplier + array[span:],
                    -1,
                )
            pairs[document_id] = pair
        span *= 2
        frequent = _document_frequent(list(pairs.values()), minimum)
        current = pairs
    scores: dict[str, float] = {}
    for document_id, array in current.items():
        total_words = len(array)
        if not total_words or not len(frequent):
            scores[document_id] = np.nan if not total_words else 0.0
            continue
        indices = np.searchsorted(frequent, array)
        valid = (array >= 0) & (indices < len(frequent))
        safe = np.minimum(indices, len(frequent) - 1)
        starts = np.flatnonzero(valid & (frequent[safe] == array))
        flagged_sentences = set(sentence_arrays[document_id][starts].tolist())
        in_boilerplate = np.isin(sentence_arrays[document_id], list(flagged_sentences))
        scores[document_id] = float(in_boilerplate.sum() / total_words)
    metadata = {
        "reference_document_count": len(document_ids),
        "min_document_count": minimum,
        "ngram_size": ngram_size,
        "min_share": min_share,
        "boilerplate_ngram_count": int(len(frequent)),
    }
    return scores, metadata


def stickiness_metrics(
    current: list[SentenceUnit],
    previous: list[SentenceUnit],
) -> dict[str, float | int]:
    from rapidfuzz.distance import Levenshtein
    from rapidfuzz.process import cdist
    from scipy.optimize import linear_sum_assignment

    current_text = [sentence.text for sentence in current]
    previous_text = [sentence.text for sentence in previous]
    n_current = len(current_text)
    n_previous = len(previous_text)
    current_chars = sum(map(len, current_text))
    previous_chars = sum(map(len, previous_text))
    denominator = current_chars + previous_chars
    empty = {
        "matched_exact_count": 0,
        "matched_edited_count": 0,
        "added_sentence_count": n_current,
        "deleted_sentence_count": n_previous,
        "matched_edit_cost": 0,
        "added_cost": current_chars,
        "deleted_cost": previous_chars,
        "total_current_chars": current_chars,
        "total_previous_chars": previous_chars,
    }
    if not denominator:
        return {"stickiness": np.nan, **empty}
    size = n_current + n_previous
    infinity = denominator + 1
    costs = np.full((size, size), infinity, dtype=np.int64)
    if n_current and n_previous:
        costs[:n_current, :n_previous] = cdist(
            current_text,
            previous_text,
            scorer=Levenshtein.distance,
            dtype=np.int32,
            workers=1,
        )
    for index, text in enumerate(current_text):
        costs[index, n_previous + index] = len(text)
    for index, text in enumerate(previous_text):
        costs[n_current + index, index] = len(text)
    costs[n_current:, n_previous:] = 0
    rows, columns = linear_sum_assignment(costs)
    audit = Counter()
    for row, column in zip(rows.tolist(), columns.tolist()):
        cost = int(costs[row, column])
        if row < n_current and column < n_previous:
            audit["matched_exact_count" if cost == 0 else "matched_edited_count"] += 1
            audit["matched_edit_cost"] += cost
        elif row < n_current and column >= n_previous:
            audit["added_sentence_count"] += 1
            audit["added_cost"] += cost
        elif row >= n_current and column < n_previous:
            audit["deleted_sentence_count"] += 1
            audit["deleted_cost"] += cost
    total_cost = audit["matched_edit_cost"] + audit["added_cost"] + audit["deleted_cost"]
    return {
        "stickiness": 1.0 - total_cost / denominator,
        "matched_exact_count": audit["matched_exact_count"],
        "matched_edited_count": audit["matched_edited_count"],
        "added_sentence_count": audit["added_sentence_count"],
        "deleted_sentence_count": audit["deleted_sentence_count"],
        "matched_edit_cost": audit["matched_edit_cost"],
        "added_cost": audit["added_cost"],
        "deleted_cost": audit["deleted_cost"],
        "total_current_chars": current_chars,
        "total_previous_chars": previous_chars,
    }


def relevance_scores(
    risk_texts: dict[tuple[str, int], str],
    business_texts: dict[tuple[str, int], str],
    config: dict,
) -> tuple[dict[tuple[str, int], float], dict[str, Any]]:
    from sklearn.feature_extraction.text import TfidfVectorizer

    corpus = [text for text in [*risk_texts.values(), *business_texts.values()] if text.strip()]
    if not corpus:
        return {}, {"vocabulary_size": 0}
    vectorizer = TfidfVectorizer(
        lowercase=config["lowercase"],
        token_pattern=config["token_pattern"],
        stop_words=config["stop_words"],
        ngram_range=tuple(config["ngram_range"]),
        min_df=config["min_df"],
        max_df=config["max_df"],
        sublinear_tf=config["sublinear_tf"],
        norm="l2",
    )
    try:
        vectorizer.fit(corpus)
    except ValueError:
        return {}, {"vocabulary_size": 0}
    scores: dict[tuple[str, int], float] = {}
    for key, risk_text in risk_texts.items():
        business_text = business_texts.get(key)
        if not risk_text.strip() or not business_text or not business_text.strip():
            continue
        vectors = vectorizer.transform([risk_text, business_text])
        if vectors[0].nnz and vectors[1].nnz:
            scores[key] = float(vectors[0].multiply(vectors[1]).sum())
    metadata = {
        "vocabulary_size": len(vectorizer.vocabulary_),
        "fit_corpus_scope": "all_selected_years_item1a_plus_item1",
        "norm": "l2",
        **config,
    }
    return scores, metadata

