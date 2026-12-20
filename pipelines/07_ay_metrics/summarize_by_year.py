"""Yearly mean/SD/SE/95% CI per metric from metrics_company_year.csv (eligible rows only)."""

from __future__ import annotations

import argparse
import pathlib

import numpy as np
import pandas as pd

METRICS = [
    "volume_log_words", "specificity", "flesch_reading_ease",
    "boilerplate_4gram_75pct", "stickiness", "relevance_item1_business_global_tfidf",
]


def summarize(frame: pd.DataFrame) -> pd.DataFrame:
    rows = []
    eligible = frame[frame["eligible"] == 1]
    for metric in METRICS:
        for year, group in eligible.groupby("fiscal_year"):
            values = group[metric].dropna()
            n = len(values)
            mean = values.mean() if n else np.nan
            sd = values.std(ddof=1) if n > 1 else np.nan
            se = sd / np.sqrt(n) if n > 1 else np.nan
            rows.append({
                "metric": metric, "fiscal_year": int(year), "n": n, "mean": mean,
                "sd": sd, "se": se,
                "ci_95_lower": mean - 1.96 * se, "ci_95_upper": mean + 1.96 * se,
            })
    return pd.DataFrame(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=pathlib.Path)
    directory = parser.parse_args().directory
    frame = pd.read_csv(directory / "metrics_company_year.csv", dtype={"cik": str})
    summarize(frame).to_csv(directory / "metrics_by_year.csv", index=False)
