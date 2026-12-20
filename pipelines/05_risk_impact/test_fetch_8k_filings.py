from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("fetch_8k_filings.py")
SPEC = importlib.util.spec_from_file_location("fetch_8k_filings", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class FakeClient:
    def __init__(self, responses):
        self.responses = responses
        self.urls = []

    def get_json(self, url):
        self.urls.append(url)
        return self.responses[url]


class Fetch8KFilingsTest(unittest.TestCase):
    def test_load_master_deduplicates_and_zero_pads_cik(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "master.csv"
            path.write_text(
                "cik,company_name,ticker,fiscal_year\n"
                "123,Old Name,OLD,2022\n"
                "123,New Name,NEW,2025\n"
                "42,Other Corp,OTH,2025\n",
                encoding="utf-8",
            )
            companies = MODULE.load_master(path)
        self.assertEqual([c.cik for c in companies], ["0000000042", "0000000123"])
        self.assertEqual(companies[1].company_name, "New Name")
        self.assertEqual(companies[1].ticker, "NEW")

    def test_rows_from_block_filters_form_and_filing_date(self):
        company = MODULE.MasterCompany("0000000123", "Master Co", "MST")
        block = {
            "accessionNumber": ["0001-14-000001", "0001-13-000002", "0001-14-000003"],
            "form": ["8-K", "8-K", "10-K"],
            "filingDate": ["2014-01-01", "2013-12-31", "2014-02-01"],
            "reportDate": ["2013-12-30", "2013-12-30", "2013-12-31"],
            "items": ["8.01", "8.01", ""],
            "primaryDocument": ["a.htm", "b.htm", "c.htm"],
        }
        rows = MODULE.rows_from_block(
            block, company, "SEC Co", "recent", "2014-01-01", "2026-11-30"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["accession_no"], "0001-14-000001")
        self.assertEqual(rows[0]["items"], "8.01")
        self.assertTrue(rows[0]["sec_index_url"].endswith("/0001-14-000001-index.html"))
        self.assertTrue(rows[0]["sec_primary_document_url"].endswith("/a.htm"))

    def test_fetch_company_reads_only_overlapping_history_shards(self):
        company = MODULE.MasterCompany("0000000123", "Master Co", "MST")
        main_url = f"{MODULE.SUBMISSIONS_BASE}/CIK0000000123.json"
        old_url = f"{MODULE.SUBMISSIONS_BASE}/old.json"
        responses = {
            main_url: {
                "name": "SEC Co",
                "filings": {
                    "recent": {
                        "accessionNumber": ["0001-20-000001"],
                        "form": ["8-K"],
                        "filingDate": ["2020-01-02"],
                    },
                    "files": [
                        {"name": "old.json", "filingFrom": "2014-01-01", "filingTo": "2019-12-31"},
                        {
                            "name": "ancient.json",
                            "filingFrom": "2000-01-01",
                            "filingTo": "2013-12-31",
                        },
                    ],
                },
            },
            old_url: {
                "accessionNumber": ["0001-14-000001", "0001-12-000001"],
                "form": ["8-K/A", "8-K"],
                "filingDate": ["2014-05-01", "2012-05-01"],
            },
        }
        client = FakeClient(responses)
        rows = MODULE.fetch_company(client, company, "2014-01-01", "2026-11-30")
        self.assertEqual(len(rows), 2)
        self.assertIn(old_url, client.urls)
        self.assertFalse(any(url.endswith("ancient.json") for url in client.urls))


if __name__ == "__main__":
    unittest.main()
