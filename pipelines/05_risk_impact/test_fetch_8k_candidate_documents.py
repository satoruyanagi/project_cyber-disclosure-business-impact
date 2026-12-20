from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("fetch_8k_candidate_documents.py")
SPEC = importlib.util.spec_from_file_location("fetch_8k_candidate_documents", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class FakeClient:
    def __init__(self, body=b"<html>incident</html>", content_type="text/html"):
        self.body = body
        self.content_type = content_type
        self.calls = []

    def get_bytes(self, url, max_bytes):
        self.calls.append((url, max_bytes))
        return self.body, self.content_type


class CandidateDocumentsTest(unittest.TestCase):
    def test_has_item_uses_exact_item_tokens(self):
        self.assertTrue(MODULE.has_item("1.05,9.01", "1.05"))
        self.assertFalse(MODULE.has_item("11.05,9.01", "1.05"))

    def test_parse_efts_hits_uses_adsh_and_allowed_cik(self):
        data = {
            "hits": {
                "hits": [{
                    "_id": "0000000001-24-000001:exhibit.htm",
                    "_source": {
                        "adsh": "0000000001-24-000001",
                        "ciks": ["123", "999"],
                    },
                }]
            }
        }
        result = MODULE.parse_efts_hits(data, {"0000000123"}, "ransomware")
        key = ("0000000123", "0000000001-24-000001")
        self.assertEqual(result[key], {"efts:ransomware"})

    def test_scan_universe_selects_item_105(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "filings.csv"
            path.write_text(
                "cik,accession_no,items\n"
                "0000000123,one,1.05;9.01\n"
                "0000000123,two,\"1.05,9.01\"\n"
                "0000000456,three,8.01\n",
                encoding="utf-8",
            )
            # The first row intentionally uses a non-SEC separator and must not match.
            ciks, reasons = MODULE.scan_filing_universe(path, {"1.05"})
        self.assertEqual(ciks, {"0000000123", "0000000456"})
        self.assertEqual(reasons, {("0000000123", "two"): {"item:1.05"}})

    def test_download_is_atomic_and_reuses_cache(self):
        row = {
            "cik": "0000000123",
            "accession_no": "0000000001-24-000001",
            "primary_document": "form8-k.htm",
            "sec_primary_document_url": "https://www.sec.gov/form8-k.htm",
        }
        with tempfile.TemporaryDirectory() as directory:
            client = FakeClient()
            first = MODULE.download_candidate(
                client, row, Path(directory), max_bytes=1000
            )
            second = MODULE.download_candidate(
                client, row, Path(directory), max_bytes=1000
            )
        self.assertEqual(first.status, "downloaded")
        self.assertEqual(second.status, "cached")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(first.sha256, second.sha256)


if __name__ == "__main__":
    unittest.main()
