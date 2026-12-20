"""Shared English text normalization, sentence splitting, and word rules."""

from __future__ import annotations

from dataclasses import dataclass
import re


WORD_PATTERN = r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*"
WORD_RE = re.compile(WORD_PATTERN)
URL_EMAIL_RE = re.compile(
    r"(?:https?://|www\.)\S+|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b",
    re.IGNORECASE,
)
BULLET_RE = re.compile(r"^\s*(?:[•●▪◦*-]|\(?[a-zA-Z0-9]{1,3}[.)])\s+")
ITEM_HEADING_RE = re.compile(r"^\s*item\s+1a\.?\s+risk\s+factors\s*$", re.IGNORECASE)
ABBREVIATIONS = (
    "U.S.", "U.K.", "Inc.", "Corp.", "Co.", "Ltd.", "No.", "Nos.",
    "e.g.", "i.e.", "Mr.", "Mrs.", "Ms.", "Dr.", "vs.", "etc.",
    "a.m.", "p.m.", "L.P.",
)


@dataclass(frozen=True)
class SentenceUnit:
    text: str
    is_heading: bool = False


def _looks_like_heading(line: str) -> bool:
    stripped = line.strip()
    words = WORD_RE.findall(stripped)
    if not words or len(words) > 14:
        return False
    if ITEM_HEADING_RE.match(stripped):
        return True
    letters = [char for char in stripped if char.isalpha()]
    if letters and all(char.isupper() for char in letters):
        return True
    no_item_period = re.sub(r"(?i)^item\s+\w+\.", "", stripped)
    if re.search(r"[.!?][\"”’')\]]*$", no_item_period):
        return False
    significant = [word for word in words if len(word) > 1]
    return bool(significant) and all(word[0].isupper() for word in significant)


def normalize_layout(text: str) -> list[tuple[str, bool]]:
    """Join hard wraps while retaining paragraph, heading, and bullet boundaries."""
    clean = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    clean = re.sub(r"(?<=[A-Za-z])-\n(?=[a-z])", "", clean)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in clean.split("\n")]
    blocks: list[tuple[str, bool]] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            joined = " ".join(paragraph).strip()
            blocks.append((joined, _looks_like_heading(joined)))
            paragraph.clear()

    for line in lines:
        if not line:
            flush()
            continue
        if BULLET_RE.match(line) or _looks_like_heading(line):
            flush()
            blocks.append((line, _looks_like_heading(line)))
            continue
        paragraph.append(line)
    flush()
    return blocks


def _sentencizer():
    import spacy
    from spacy.symbols import ORTH

    nlp = spacy.blank("en")
    for abbreviation in ABBREVIATIONS:
        nlp.tokenizer.add_special_case(abbreviation, [{ORTH: abbreviation}])
    nlp.tokenizer.add_special_case("1A.", [{ORTH: "1A."}])
    nlp.add_pipe("sentencizer")
    return nlp


_SENTENCIZER = None


def split_sentences(text: str) -> list[SentenceUnit]:
    """Apply one shared SEC-aware sentence segmentation to normalized blocks."""
    global _SENTENCIZER
    if _SENTENCIZER is None:
        _SENTENCIZER = _sentencizer()
    output: list[SentenceUnit] = []
    for block, is_heading in normalize_layout(text):
        if is_heading:
            output.append(SentenceUnit(block, True))
            continue
        for sentence in _SENTENCIZER(block).sents:
            value = re.sub(r"\s+", " ", sentence.text).strip()
            if value:
                output.append(SentenceUnit(value, False))
    return output


def words(text: str) -> list[str]:
    return WORD_RE.findall(URL_EMAIL_RE.sub(" ", text))

