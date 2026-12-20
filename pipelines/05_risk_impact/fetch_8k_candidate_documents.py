"""インシデント候補の Form 8-K 主文書を一度だけ取得してキャッシュする。

候補は次の和集合とする。

1. SEC Submissions の items に Item 1.05 を含む提出
2. EDGAR EFTS でサイバーインシデント関連語にヒットした提出

全 8-K をダウンロードせず、候補の主文書だけをローカルキャッシュへ保存する。
本文の属性抽出やインシデント判定は後続スクリプトの責務とする。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = ROOT.parent
DEFAULT_FILINGS = ROOT / "data/05_risk_impact/8k_filings_since_2014.csv"
DEFAULT_OUTPUT = ROOT / "data/05_risk_impact/8k_candidate_documents.csv"
DEFAULT_DISCOVERY = ROOT / "data/05_risk_impact/8k_candidate_discovery.json"
DEFAULT_DOCUMENT_DIR = Path(
    "~/.local/share/form10k_cache/sec/8k_incident_candidates"
).expanduser()
EFTS_URL = "https://efts.sec.gov/LATEST/search-index"

# 単語だけのクエリと引用句を併用し、表記揺れを拾う。最終判定語ではない。
DEFAULT_QUERIES = [
    "cyberattack",
    '"cyber attack"',
    '"cybersecurity incident"',
    '"cybersecurity event"',
    "ransomware",
    '"data breach"',
    '"security breach"',
    '"security incident"',
    '"unauthorized access"',
    '"network intrusion"',
    "malware",
    "phishing",
    '"denial of service"',
    '"information security incident"',
    '"systems were compromised"',
]

OUTPUT_COLUMNS = [
    "cik", "sec_company_name", "form", "filing_date", "report_date",
    "accession_no", "items", "primary_document", "sec_index_url",
    "sec_primary_document_url", "candidate_reasons", "download_status",
    "local_path", "byte_count", "sha256", "content_type", "fetched_at",
    "error",
]


@dataclass(frozen=True)
class DownloadResult:
    status: str
    local_path: str = ""
    byte_count: int = 0
    sha256: str = ""
    content_type: str = ""
    fetched_at: str = ""
    error: str = ""


class RateLimiter:
    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = self.next_at - now
            if delay > 0:
                time.sleep(delay)
            self.next_at = max(now, self.next_at) + self.interval


class SecClient:
    def __init__(self, user_agent: str, interval: float, retries: int = 5) -> None:
        self.user_agent = user_agent
        self.retries = retries
        self.limiter = RateLimiter(interval)

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> dict:
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        body, _ = self.get_bytes(url, max_bytes=50_000_000)
        return json.loads(body.decode("utf-8"))

    def get_bytes(self, url: str, max_bytes: int) -> tuple[bytes, str]:
        for attempt in range(self.retries):
            self.limiter.wait()
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept-Encoding": "identity",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    content_type = response.headers.get("Content-Type", "")
                    content_length = response.headers.get("Content-Length")
                    if content_length and int(content_length) > max_bytes:
                        raise ValueError(
                            f"document exceeds {max_bytes} bytes: {content_length}"
                        )
                    body = response.read(max_bytes + 1)
                    if len(body) > max_bytes:
                        raise ValueError(f"document exceeds {max_bytes} bytes")
                    return body, content_type
            except urllib.error.HTTPError as exc:
                if exc.code not in {429, 500, 502, 503, 504}:
                    raise
                retry_after = exc.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else 2**attempt
            except (urllib.error.URLError, TimeoutError):
                delay = 2**attempt
            if attempt + 1 < self.retries:
                time.sleep(delay)
        raise RuntimeError(f"SEC request failed after {self.retries} attempts: {url}")


def has_item(items: str, target: str) -> bool:
    return target in {part.strip() for part in (items or "").split(",")}


def scan_filing_universe(
    path: Path,
    metadata_items: set[str],
) -> tuple[set[str], dict[tuple[str, str], set[str]]]:
    ciks: set[str] = set()
    reasons: dict[tuple[str, str], set[str]] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            cik = row["cik"]
            ciks.add(cik)
            for item in metadata_items:
                if has_item(row.get("items", ""), item):
                    key = (cik, row["accession_no"])
                    reasons.setdefault(key, set()).add(f"item:{item}")
    return ciks, reasons


def year_ranges(start_date: str, end_date: str) -> Iterable[tuple[str, str]]:
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    for year in range(start.year, end.year + 1):
        lower = max(start, date(year, 1, 1))
        upper = min(end, date(year, 12, 31))
        yield lower.isoformat(), upper.isoformat()


def total_hits(hits: dict[str, Any]) -> int:
    total = hits.get("total", 0)
    return int(total.get("value", 0) if isinstance(total, dict) else total)


def parse_efts_hits(
    data: dict[str, Any],
    allowed_ciks: set[str],
    query: str,
) -> dict[tuple[str, str], set[str]]:
    found: dict[tuple[str, str], set[str]] = {}
    for hit in data.get("hits", {}).get("hits", []):
        source = hit.get("_source", {})
        accession = source.get("adsh") or str(hit.get("_id", "")).split(":")[0]
        if not accession:
            continue
        for cik in source.get("ciks", []):
            normalized = str(cik).zfill(10)
            if normalized in allowed_ciks:
                found.setdefault((normalized, accession), set()).add(
                    f"efts:{query.strip(chr(34))}"
                )
    return found


def search_efts(
    client: SecClient,
    allowed_ciks: set[str],
    queries: list[str],
    start_date: str,
    end_date: str,
    page_size: int = 100,
) -> dict[tuple[str, str], set[str]]:
    reasons: dict[tuple[str, str], set[str]] = {}
    ranges = list(year_ranges(start_date, end_date))
    for query_number, query in enumerate(queries, 1):
        before = len(reasons)
        for range_start, range_end in ranges:
            offset = 0
            while True:
                params = {
                    "q": query,
                    "forms": "8-K",
                    "dateRange": "custom",
                    "startdt": range_start,
                    "enddt": range_end,
                    "from": offset,
                    "size": page_size,
                }
                data = client.get_json(EFTS_URL, params)
                hits = data.get("hits", {})
                page = hits.get("hits", [])
                merge_reasons(
                    reasons, parse_efts_hits(data, allowed_ciks, query)
                )
                offset += len(page)
                if not page or offset >= total_hits(hits):
                    break
        print(
            f"  EFTS {query_number}/{len(queries)} {query}: "
            f"{len(reasons) - before} new filings",
            flush=True,
        )
    return reasons


def merge_reasons(
    target: dict[tuple[str, str], set[str]],
    incoming: dict[tuple[str, str], set[str]],
) -> None:
    for key, values in incoming.items():
        target.setdefault(key, set()).update(values)


def load_discovery(
    path: Path,
    queries: list[str],
    start_date: str,
    end_date: str,
) -> dict[tuple[str, str], set[str]] | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    expected = {"queries": queries, "start_date": start_date, "end_date": end_date}
    if any(data.get(key) != value for key, value in expected.items()):
        return None
    return {
        (row["cik"], row["accession_no"]): set(row["reasons"])
        for row in data.get("candidates", [])
    }


def save_discovery(
    path: Path,
    reasons: dict[tuple[str, str], set[str]],
    queries: list[str],
    start_date: str,
    end_date: str,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    candidates = [
        {"cik": cik, "accession_no": accession, "reasons": sorted(values)}
        for (cik, accession), values in sorted(reasons.items())
    ]
    data = {
        "queries": queries,
        "start_date": start_date,
        "end_date": end_date,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "candidates": candidates,
    }
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(temporary, path)


def select_candidate_rows(
    filings_path: Path,
    reasons: dict[tuple[str, str], set[str]],
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    with filings_path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            key = (row["cik"], row["accession_no"])
            if key in reasons:
                row["candidate_reasons"] = ";".join(sorted(reasons[key]))
                rows.append(row)
    return rows


def safe_document_name(row: dict[str, str]) -> str:
    name = Path(row.get("primary_document") or "primary-document.html").name
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def cached_result(path: Path) -> DownloadResult | None:
    if not path.is_file() or path.stat().st_size == 0:
        return None
    body = path.read_bytes()
    return DownloadResult(
        status="cached",
        local_path=str(path),
        byte_count=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
    )


def download_candidate(
    client: SecClient,
    row: dict[str, str],
    document_dir: Path,
    max_bytes: int,
) -> DownloadResult:
    accession = row["accession_no"]
    destination = document_dir / row["cik"] / accession / safe_document_name(row)
    existing = cached_result(destination)
    if existing:
        return existing
    url = row.get("sec_primary_document_url", "")
    if not url:
        return DownloadResult(status="error", error="missing primary document URL")
    try:
        body, content_type = client.get_bytes(url, max_bytes=max_bytes)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".part")
        temporary.write_bytes(body)
        os.replace(temporary, destination)
        return DownloadResult(
            status="downloaded",
            local_path=str(destination),
            byte_count=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
            content_type=content_type,
            fetched_at=datetime.now(timezone.utc).isoformat(),
        )
    except Exception as exc:  # failed rows remain retryable on the next run
        return DownloadResult(status="error", error=str(exc)[:500])


def manifest_row(row: dict[str, str], result: DownloadResult) -> dict[str, Any]:
    output = {key: row.get(key, "") for key in OUTPUT_COLUMNS}
    output.update({
        "download_status": result.status,
        "local_path": result.local_path,
        "byte_count": result.byte_count,
        "sha256": result.sha256,
        "content_type": result.content_type,
        "fetched_at": result.fetched_at,
        "error": result.error,
    })
    return output


def write_manifest(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)


def resolve_user_agent(cli_value: str | None) -> str:
    user_agent = cli_value or os.environ.get("SEC_USER_AGENT")
    if user_agent:
        return user_agent.strip()
    try:
        import yaml

        config = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        edgar_config = PROJECT_ROOT / config["edgar_config"]
        value = yaml.safe_load(edgar_config.read_text(encoding="utf-8"))
        return str(value["edgar"]["user_agent"]).strip()
    except (ImportError, KeyError, OSError, TypeError) as exc:
        raise SystemExit(
            "SEC User-Agent is required. Set SEC_USER_AGENT or pass --user-agent."
        ) from exc


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--filings-csv", type=Path, default=DEFAULT_FILINGS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--discovery-cache", type=Path, default=DEFAULT_DISCOVERY)
    parser.add_argument("--document-dir", type=Path, default=DEFAULT_DOCUMENT_DIR)
    parser.add_argument("--start-date", default="2014-01-01")
    parser.add_argument("--end-date", default=date.today().isoformat())
    parser.add_argument("--query", action="append", help="replace default EFTS queries")
    parser.add_argument(
        "--metadata-item", action="append", default=None,
        help="always include this 8-K item; default: 1.05",
    )
    parser.add_argument("--refresh-search", action="store_true")
    parser.add_argument("--search-only", action="store_true")
    parser.add_argument("--download-limit", type=int, help="smoke-test limit")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--request-interval", type=float, default=0.125)
    parser.add_argument("--max-document-bytes", type=int, default=25_000_000)
    parser.add_argument("--user-agent", help="SEC-compliant name/email; not logged")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.start_date > args.end_date:
        raise SystemExit("--start-date must be on or before --end-date")
    if args.threads < 1 or args.request_interval < 0.1:
        raise SystemExit("threads must be >= 1 and request interval must be >= 0.1")
    queries = args.query or DEFAULT_QUERIES
    metadata_items = set(args.metadata_item or ["1.05"])
    ciks, reasons = scan_filing_universe(args.filings_csv, metadata_items)
    print(f"filing universe: {len(ciks)} CIKs; metadata candidates: {len(reasons)}")

    discovered = None if args.refresh_search else load_discovery(
        args.discovery_cache, queries, args.start_date, args.end_date
    )
    if discovered is None:
        client = SecClient(
            resolve_user_agent(args.user_agent), args.request_interval
        )
        discovered = search_efts(
            client, ciks, queries, args.start_date, args.end_date
        )
        save_discovery(
            args.discovery_cache, discovered, queries,
            args.start_date, args.end_date,
        )
    else:
        print(f"EFTS discovery cache: {len(discovered)} filings")
    merge_reasons(reasons, discovered)

    candidates = select_candidate_rows(args.filings_csv, reasons)
    candidates.sort(key=lambda row: (row["filing_date"], row["cik"], row["accession_no"]))
    print(f"candidate filings matched to universe: {len(candidates)}", flush=True)
    if args.search_only:
        rows = [manifest_row(row, DownloadResult(status="not_downloaded")) for row in candidates]
        write_manifest(args.output, rows)
        return 0
    if args.download_limit is not None:
        candidates = candidates[: args.download_limit]

    client = SecClient(resolve_user_agent(args.user_agent), args.request_interval)
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=args.threads) as executor:
        futures = {
            executor.submit(
                download_candidate, client, row,
                args.document_dir.expanduser(), args.max_document_bytes,
            ): row
            for row in candidates
        }
        for completed, future in enumerate(as_completed(futures), 1):
            row = futures[future]
            results.append(manifest_row(row, future.result()))
            if completed % 100 == 0 or completed == len(candidates):
                print(f"  documents {completed}/{len(candidates)}", flush=True)
    results.sort(key=lambda row: (row["filing_date"], row["cik"], row["accession_no"]))
    write_manifest(args.output, results)
    failures = sum(row["download_status"] == "error" for row in results)
    print(f"wrote {len(results)} rows to {args.output}; errors: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
