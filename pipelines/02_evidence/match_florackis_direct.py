"""Match direct cybersecurity statements in extracted Form 10-K item text.

Based on Florackis et al. (2023), Appendix A, p. 392,
https://doi.org/10.1093/rfs/hhac024. This implementation uses the rules in the
companion CSV. It applies case-insensitive word-start matching to all three
word groups (trigger, required context, excluded context). A multiword term
must occur in order with only whitespace between its words. Unicode dash
variants are normalized for matching. The original wording is kept in evidence.

Inputs are already extracted Item 1A or Item 1C body text files, one per item.
The default splitter uses punctuation and paragraph boundaries with limited
abbreviation handling. Use --sentence-lines to supply presegmented input and
keep the sentence boundaries from an existing reproducible workflow.
"""
import argparse
import csv
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional, Pattern


SCRIPT_PATH = Path(__file__).resolve()
RULES_FILENAME = "florackis_direct_v1.csv"
REPO_RULES = (
    SCRIPT_PATH.parent.parent.parent
    / "reference" / "taxonomies" / "florackis" / RULES_FILENAME
)
DEFAULT_RULES = REPO_RULES if REPO_RULES.is_file() else SCRIPT_PATH.with_name(RULES_FILENAME)
DASHES = str.maketrans({dash: "-" for dash in "‐‑‒–—―−"})
ITEM_HEADING = re.compile(
    r"(?:item\s*1[ac]\.?\s*[:.\-–—]?\s*)?"
    r"(?:risk factors|cyber[\s\-‐‑–—]*security)[.:]?|item\s*1[ac][.:]?",
    re.IGNORECASE,
)
TOC_ENTRY = re.compile(r"item\s+\d[\da-z]*\b.*\.{2,}\s*\d+", re.IGNORECASE)
SENTENCE_END = re.compile(r'([.!?]+["”’\')\]]*)\s+')
NON_FINAL_ABBREVIATION = re.compile(
    r"\b(?:e\.g|i\.e|mr|mrs|ms|dr|no|fig|vs)\.$|\b(?:[A-Za-z]\.){2,}$",
    re.IGNORECASE,
)
WORD = re.compile(r"[^\W_]+(?:[’'\-‐‑][^\W_]+)*", re.UNICODE)


@dataclass(frozen=True)
class Rule:
    rule_id: str
    trigger: Pattern[str]
    required: Optional[Pattern[str]]
    excluded: Optional[Pattern[str]]

    def matches(self, sentence: str) -> bool:
        return (
            bool(self.trigger.search(sentence))
            and (self.required is None or bool(self.required.search(sentence)))
            and (self.excluded is None or not self.excluded.search(sentence))
        )


def compile_group(group: str) -> Optional[Pattern[str]]:
    """Apply the same word-start prefix matching to each pipe-separated term."""
    if not group.strip():
        return None
    alternatives = []
    for term in group.split("|"):
        tokens = term.translate(DASHES).split()
        if not tokens:
            raise ValueError("Empty term in a pipe-separated rule group")
        alternatives.append(r"\s+".join(re.escape(token) for token in tokens))
    return re.compile(r"\b(?:" + "|".join(alternatives) + ")", re.IGNORECASE)


def load_rules(path: Path) -> list[Rule]:
    rules = []
    rule_ids = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required_fields = {
            "rule_id", "triggers_any", "require_any_same_sentence",
            "exclude_any_same_sentence",
        }
        if not required_fields.issubset(reader.fieldnames or ()):
            raise ValueError("Rule CSV is missing required column names")
        for row in reader:
            if None in row or any(row[field] is None for field in required_fields):
                raise ValueError(f"Invalid rule CSV row {reader.line_num}")
            rule_id = row["rule_id"].strip()
            trigger = compile_group(row["triggers_any"])
            if not rule_id or rule_id in rule_ids or trigger is None:
                raise ValueError(f"Missing or duplicate rule ID, or missing trigger at row {reader.line_num}")
            rules.append(Rule(
                rule_id,
                trigger,
                compile_group(row["require_any_same_sentence"]),
                compile_group(row["exclude_any_same_sentence"]),
            ))
            rule_ids.add(rule_id)
    if not rules:
        raise ValueError("Rule CSV contains no rules")
    return rules


def iter_sentences(text: str, sentence_lines: bool = False) -> Iterator[str]:
    # Drop common standalone Item headings and dot-leader table-of-contents
    # entries. Remove any remaining non-body material when extracting Items.
    lines = [
        line for line in text.splitlines()
        if not ITEM_HEADING.fullmatch(line.strip()) and not TOC_ENTRY.fullmatch(line.strip())
    ]
    if sentence_lines:
        yield from (line.strip() for line in lines if line.strip())
        return

    for block in re.split(r"\n[ \t]*\n", "\n".join(lines)):
        paragraph = " ".join(block.split())
        start = 0
        for boundary in SENTENCE_END.finditer(paragraph):
            end = boundary.end(1)
            if NON_FINAL_ABBREVIATION.search(paragraph[start:end]):
                continue
            yield paragraph[start:end]
            start = boundary.end()
        if paragraph[start:]:
            yield paragraph[start:]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("inputs", type=Path, nargs="+", help="UTF-8 Item body text files")
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES, help="Rule CSV")
    parser.add_argument("--summary", type=Path, help="Summary CSV path (default: stdout)")
    parser.add_argument("--matches", type=Path, help="Optional CSV with matched sentences and rule IDs")
    parser.add_argument("--sentence-lines", action="store_true", help="Use each nonempty input line as a sentence")
    args = parser.parse_args()

    outputs = [path.resolve() for path in (args.summary, args.matches) if path is not None]
    sources = {path.resolve() for path in [args.rules, *args.inputs]}
    if sources.intersection(outputs) or len(outputs) != len(set(outputs)):
        parser.error("Output paths must be distinct and must not overwrite input files")

    try:
        rules = load_rules(args.rules)
        summaries = []
        evidence = []
        for path in args.inputs:
            text = path.read_text(encoding="utf-8-sig")
            if not text.strip():
                raise ValueError(f"Empty input file: {path}")
            sentence_count = matched_count = matched_words = 0
            for sentence_count, sentence in enumerate(iter_sentences(text, args.sentence_lines), 1):
                normalized = sentence.translate(DASHES)
                matches = [rule.rule_id for rule in rules if rule.matches(normalized)]
                if matches:
                    words = len(WORD.findall(sentence))
                    matched_count += 1
                    matched_words += words
                    if args.matches:
                        evidence.append((str(path), sentence_count, "|".join(matches), words, sentence))
            summaries.append((str(path), sentence_count, int(bool(matched_count)), matched_count, matched_words))

        header = ("source_file", "sentence_count", "has_direct_disclosure", "matched_sentence_count", "matched_word_count")
        if args.summary:
            with args.summary.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(header)
                writer.writerows(summaries)
        else:
            writer = csv.writer(sys.stdout)
            writer.writerow(header)
            writer.writerows(summaries)
        if args.matches:
            with args.matches.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("source_file", "sentence_number", "rule_ids", "word_count", "sentence"))
                writer.writerows(evidence)
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    main()
