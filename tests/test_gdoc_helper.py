import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "gdoc-helper.py"
SPEC = importlib.util.spec_from_file_location("gdoc_helper", SCRIPT)
gdoc_helper = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = gdoc_helper
SPEC.loader.exec_module(gdoc_helper)


DOC_URL = "https://docs.google.com/document/d/1IlYy0us-jec0AlxaJOpzGlKpOIbL6anevyNUGDpdBHU/edit?tab=t.0"


class GdocHelperTests(unittest.TestCase):
    def test_parse_doc_url_and_tab(self):
        ref = gdoc_helper.parse_doc_ref(DOC_URL)
        self.assertEqual(ref.document_id, "1IlYy0us-jec0AlxaJOpzGlKpOIbL6anevyNUGDpdBHU")
        self.assertEqual(ref.tab_id, "t.0")

    def test_explicit_tab_overrides_url_tab(self):
        ref = gdoc_helper.parse_doc_ref(DOC_URL, "custom-tab")
        self.assertEqual(ref.tab_id, "custom-tab")

    def test_replace_request_scopes_to_tab(self):
        request = gdoc_helper.build_replace_request("old", "new", "t.0", False)
        self.assertEqual(request["replaceAllText"]["tabsCriteria"], {"tabIds": ["t.0"]})
        self.assertEqual(request["replaceAllText"]["containsText"]["text"], "old")

    def test_append_request_uses_end_of_segment_tab_location(self):
        request = gdoc_helper.build_append_request("hello", "t.0")
        self.assertEqual(request["insertText"]["endOfSegmentLocation"], {"tabId": "t.0"})

    def test_extract_text_from_nested_table(self):
        elements = [
            {"paragraph": {"elements": [{"textRun": {"content": "A\n"}}]}},
            {
                "table": {
                    "tableRows": [
                        {
                            "tableCells": [
                                {
                                    "content": [
                                        {
                                            "paragraph": {
                                                "elements": [{"textRun": {"content": "B\n"}}]
                                            }
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
            },
        ]
        self.assertEqual(gdoc_helper.extract_text_from_structural_elements(elements), "A\nB\n")

    def test_set_text_builds_delete_then_insert(self):
        document = {
            "tabs": [
                {
                    "tabProperties": {"tabId": "t.0", "title": "Tab"},
                    "documentTab": {"body": {"content": [{"endIndex": 8}]}},
                }
            ]
        }
        requests = gdoc_helper.build_set_text_requests(document, "t.0", "new")
        self.assertEqual(
            requests,
            [
                {"deleteContentRange": {"range": {"startIndex": 1, "endIndex": 7, "tabId": "t.0"}}},
                {"insertText": {"location": {"index": 1, "tabId": "t.0"}, "text": "new"}},
            ],
        )

    def test_cli_dry_run_does_not_need_google_packages(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "replace",
                DOC_URL,
                "--old",
                "before",
                "--new",
                "after",
                "--dry-run",
            ],
            check=True,
            text=True,
            capture_output=True,
        )
        payload = json.loads(result.stdout)
        self.assertEqual(payload["documentId"], "1IlYy0us-jec0AlxaJOpzGlKpOIbL6anevyNUGDpdBHU")
        self.assertEqual(payload["requests"][0]["replaceAllText"]["tabsCriteria"], {"tabIds": ["t.0"]})


if __name__ == "__main__":
    unittest.main()
