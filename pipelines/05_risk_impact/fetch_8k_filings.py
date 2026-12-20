"""指定した CIK 群の Form 8-K 提出メタデータを EDGAR から取得する。

目的はインシデント判定前の母集団作成である。本文や添付書類は取得せず、SEC
Submissions API のメタデータだけを保存する。これにより通信量を抑え、後続処理で
必要な提出書類だけを選べる。

既定の CIK マスターは Google Sheets ``list`` と同内容のローカル CSV:
``results/extraction_qa/fy2023_2025/firm_list.csv``。CIK は 10 桁文字列で扱う。
抽出対象は filingDate が 2014-01-01 以降の 8-K / 8-K/A。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = ROOT.parent
DEFAULT_MASTER = ROOT / "results/extraction_qa/fy2023_2025/firm_list.csv"
DEFAULT_OUTPUT = ROOT / "data/05_risk_impact/8k_filings_since_2014.csv"
DEFAULT_CACHE = ROOT / "data/05_risk_impact/8k_filings_since_2014.cache.jsonl"
SUBMISSIONS_BASE = "https://data.sec.gov/submissions"
ARCHIVES_BASE = "https://www.sec.gov/Archives/edgar/data"
FORMS = {"8-K", "8-K/A"}

OUTPUT_COLUMNS = [
    "cik", "master_company_name", "master_ticker", "sec_company_name",
    "form", "filing_date", "report_date", "acceptance_datetime",
    "accession_no", "items", "primary_document", "primary_doc_description",
    "is_xbrl", "is_inline_xbrl", "filing_size", "sec_index_url",
    "sec_primary_document_url", "submissions_source",
]


@dataclass(frozen=True)
class MasterCompany:
    cik: str
    company_name: str
    ticker: str


class RateLimiter:
    """全スレッド合計のリクエスト開始間隔を制御する。"""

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

    def get_json(self, url: str) -> dict[str, Any] | None:
        for attempt in range(self.retries):
            self.limiter.wait()
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return None
                if exc.code not in {429, 500, 502, 503, 504}:
                    raise
                retry_after = exc.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else 2**attempt
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                delay = 2**attempt
            if attempt + 1 < self.retries:
                time.sleep(delay)
        raise RuntimeError(f"SEC request failed after {self.retries} attempts: {url}")


def normalize_cik(value: str) -> str:
    digits = "".join(ch for ch in str(value).strip() if ch.isdigit())
    if not digits or len(digits) > 10:
        raise ValueError(f"invalid CIK: {value!r}")
    return digits.zfill(10)


def load_master(path: Path) -> list[MasterCompany]:
    """1 CIK 1 行へ集約する。CSV の後方（通常は新しい FY）の表記を優先。"""
    companies: dict[str, MasterCompany] = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "cik" not in reader.fieldnames:
            raise ValueError(f"master CSV has no 'cik' column: {path}")
        for row in reader:
            raw_cik = (row.get("cik") or "").strip()
            if not raw_cik:
                continue
            cik = normalize_cik(raw_cik)
            current = companies.get(cik)
            name = (row.get("company_name") or "").strip()
            ticker = (row.get("ticker") or "").strip()
            companies[cik] = MasterCompany(
                cik=cik,
                company_name=name or (current.company_name if current else ""),
                ticker=ticker or (current.ticker if current else ""),
            )
    return [companies[cik] for cik in sorted(companies)]


def rows_from_block(
    block: dict[str, Any],
    company: MasterCompany,
    sec_company_name: str,
    source: str,
    start_date: str,
    end_date: str,
) -> list[dict[str, Any]]:
    accessions = block.get("accessionNumber", [])
    rows: list[dict[str, Any]] = []
    for index, accession in enumerate(accessions):
        form = block_value(block, "form", index)
        filing_date = block_value(block, "filingDate", index)
        if form not in FORMS or not (start_date <= filing_date <= end_date):
            continue
        accession_compact = accession.replace("-", "")
        cik_compact = str(int(company.cik))
        primary_document = block_value(block, "primaryDocument", index)
        folder = f"{ARCHIVES_BASE}/{cik_compact}/{accession_compact}"
        rows.append({
            "cik": company.cik,
            "master_company_name": company.company_name,
            "master_ticker": company.ticker,
            "sec_company_name": sec_company_name,
            "form": form,
            "filing_date": filing_date,
            "report_date": block_value(block, "reportDate", index),
            "acceptance_datetime": block_value(block, "acceptanceDateTime", index),
            "accession_no": accession,
            "items": block_value(block, "items", index),
            "primary_document": primary_document,
            "primary_doc_description": block_value(
                block, "primaryDocDescription", index
            ),
            "is_xbrl": block_value(block, "isXBRL", index),
            "is_inline_xbrl": block_value(block, "isInlineXBRL", index),
            "filing_size": block_value(block, "size", index),
            "sec_index_url": f"{folder}/{accession}-index.html",
            "sec_primary_document_url": (
                f"{folder}/{primary_document}" if primary_document else ""
            ),
            "submissions_source": source,
        })
    return rows


def block_value(block: dict[str, Any], key: str, index: int) -> Any:
    values = block.get(key, [])
    return values[index] if index < len(values) else ""


def shard_overlaps(file_info: dict[str, Any], start: str, end: str) -> bool:
    filing_from = file_info.get("filingFrom") or "0000-00-00"
    filing_to = file_info.get("filingTo") or "9999-99-99"
    return filing_to >= start and filing_from <= end


def fetch_company(
    client: SecClient,
    company: MasterCompany,
    start_date: str,
    end_date: str,
) -> list[dict[str, Any]]:
    main_url = f"{SUBMISSIONS_BASE}/CIK{company.cik}.json"
    data = client.get_json(main_url)
    if data is None:
        raise RuntimeError(f"CIK not found: {company.cik}")

    sec_name = str(data.get("name") or "")
    filings = data.get("filings", {})
    rows = rows_from_block(
        filings.get("recent", {}), company, sec_name,
        f"CIK{company.cik}.json", start_date, end_date,
    )
    for file_info in filings.get("files", []):
        if not shard_overlaps(file_info, start_date, end_date):
            continue
        name = file_info.get("name")
        if not name:
            continue
        block = client.get_json(f"{SUBMISSIONS_BASE}/{name}")
        if block:
            rows.extend(rows_from_block(
                block, company, sec_name, name, start_date, end_date
            ))
    return deduplicate_rows(rows)


def deduplicate_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        unique[(str(row["cik"]), str(row["accession_no"]))] = row
    return sorted(
        unique.values(),
        key=lambda row: (row["cik"], row["filing_date"], row["accession_no"]),
    )


def load_cache(path: Path, start_date: str, end_date: str) -> dict[str, list[dict]]:
    cached: dict[str, list[dict]] = {}
    if not path.exists():
        return cached
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                print(f"warning: cache line {line_number} is incomplete; ignored", file=sys.stderr)
                continue
            if record.get("start_date") != start_date or record.get("end_date") != end_date:
                continue
            cached[record["cik"]] = record.get("rows", [])
    return cached


def append_cache(path: Path, cik: str, rows: list[dict], start: str, end: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "cik": cik,
        "start_date": start,
        "end_date": end,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "rows": rows,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        handle.flush()


def write_csv(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)


def resolve_user_agent(cli_value: str | None) -> str:
    user_agent = cli_value or os.environ.get("SEC_USER_AGENT")
    if user_agent:
        return user_agent.strip()

    config_path = ROOT / "config.yaml"
    try:
        import yaml

        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        edgar_config = PROJECT_ROOT / config["edgar_config"]
        value = yaml.safe_load(edgar_config.read_text(encoding="utf-8"))
        return str(value["edgar"]["user_agent"]).strip()
    except (ImportError, KeyError, OSError, TypeError) as exc:
        raise SystemExit(
            "SEC User-Agent is required. Set SEC_USER_AGENT or pass --user-agent."
        ) from exc


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master-csv", type=Path, default=DEFAULT_MASTER)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--start-date", default="2014-01-01")
    parser.add_argument("--end-date", default=date.today().isoformat())
    parser.add_argument("--user-agent", help="SEC policy-compliant name/email; not logged")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument(
        "--request-interval", type=float, default=0.125,
        help="all threads combined; default stays below SEC's 10 requests/sec limit",
    )
    parser.add_argument("--limit", type=int, help="first N CIKs only (smoke test)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.start_date > args.end_date:
        raise SystemExit("--start-date must be on or before --end-date")
    if args.threads < 1 or args.request_interval < 0.1:
        raise SystemExit("--threads must be >= 1 and --request-interval must be >= 0.1")

    companies = load_master(args.master_csv)
    if args.limit is not None:
        companies = companies[: args.limit]
    allowed_ciks = {company.cik for company in companies}
    cache = load_cache(args.cache, args.start_date, args.end_date)
    cache = {cik: rows for cik, rows in cache.items() if cik in allowed_ciks}
    pending = [company for company in companies if company.cik not in cache]
    print(
        f"CIKs: {len(companies)} total, {len(cache)} cached, {len(pending)} to fetch",
        flush=True,
    )

    client = SecClient(
        resolve_user_agent(args.user_agent), args.request_interval
    )
    errors: list[tuple[str, str]] = []
    cache_lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=args.threads) as executor:
        futures = {
            executor.submit(
                fetch_company, client, company, args.start_date, args.end_date
            ): company.cik
            for company in pending
        }
        for completed, future in enumerate(as_completed(futures), 1):
            cik = futures[future]
            try:
                rows = future.result()
            except Exception as exc:  # keep the run resumable; failed CIKs are not cached
                errors.append((cik, str(exc)))
                print(f"error: CIK {cik}: {exc}", file=sys.stderr, flush=True)
                continue
            cache[cik] = rows
            with cache_lock:
                append_cache(args.cache, cik, rows, args.start_date, args.end_date)
            if completed % 100 == 0 or completed == len(pending):
                print(f"  completed {completed}/{len(pending)}", flush=True)

    all_rows = deduplicate_rows(row for rows in cache.values() for row in rows)
    write_csv(args.output, all_rows)
    print(f"wrote {len(all_rows)} filings to {args.output}", flush=True)
    if errors:
        print(
            f"{len(errors)} CIKs failed and were left uncached; rerun to retry",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
