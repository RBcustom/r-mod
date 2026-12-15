"""The "Tell us how it went" report: its exact shape (the report service rejects anything else) and sending."""
import io
import json
from pathlib import Path
import re
import sys
import unittest
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from gui import report

FACTS = report.Facts(mode="test", model="EOS R6 Mark II", firmware="1.5.0",
                     steps={"rom": "skipped", "bootdisk": "skipped", "build": "skipped", "card": "skipped",
                            "test": "skipped"})
TOP_KEYS = {"schema", "app_version", "os", "language", "mode", "camera", "steps", "rom_sha256", "rom_size",
            "camera_reported", "build_sha256", "mods", "answers", "comment"}


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Payload(unittest.TestCase):
    def test_matches_the_service_contract(self):
        data = report.payload(FACTS, {"froze": "yes"}, "", "zh_CN")
        self.assertEqual(set(data), TOP_KEYS)
        self.assertEqual(data["schema"], 1)
        self.assertEqual(set(data["steps"]), {"rom", "bootdisk", "build", "card", "test"})
        self.assertTrue(set(data["steps"].values()) <= set(report.STEP_RESULTS))
        self.assertEqual(data["answers"], {"steps_worked": "not_tried", "camera_started": "not_tried",
                                           "froze": "yes", "error_shown": "no"})
        self.assertIsNone(data["comment"])
        self.assertEqual(data["language"], "zh_CN")
        self.assertTrue(1 <= len(data["os"]) <= 64)
        self.assertIsNone(data["rom_sha256"])
        for mod in data["mods"]:
            self.assertRegex(mod, r"^[a-z0-9_.:-]+$")

    def test_comment_is_cleaned_to_what_the_service_accepts(self):
        text = "line one\r\nline two\rthree\x07\x85 é 中\t!" + "x" * 2000
        comment = report.payload(FACTS, {}, text, "en")["comment"]
        self.assertTrue(comment.startswith("line one\nline two\nthree é 中\t!"))
        self.assertEqual(len(comment), report.COMMENT_MAX)
        self.assertIsNone(re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", comment))

    def test_describe_shows_every_answer_in_plain_words(self):
        rows = dict(report.describe(report.payload(FACTS, {}, "Hello", "en")))
        self.assertEqual(rows["Camera"], "EOS R6 Mark II, firmware 1.5.0")
        self.assertEqual(rows["Did the camera freeze?"], "No")
        self.assertEqual(rows["Comment"], "Hello")
        self.assertNotIn("Firmware code fingerprint", rows)


class Send(unittest.TestCase):
    def test_returns_the_report_number(self):
        seen = {}

        def opener(request, timeout):
            seen.update(url=request.full_url, body=json.loads(request.data), type=request.get_header("Content-type"))
            return Reply(b'{"id":"RM-ABCDEFGH"}')
        data = report.payload(FACTS, {}, "", "en")
        self.assertEqual(report.send(data, url="https://example.test/v1/reports", opener=opener), "RM-ABCDEFGH")
        self.assertEqual(seen["body"], data)
        self.assertEqual(seen["type"], "application/json")

    def test_failures_become_words_for_the_person(self):
        def raises(exc):
            def opener(request, timeout):
                raise exc
            return opener
        data = report.payload(FACTS, {}, "", "en")
        cases = (
            (raises(urllib.error.HTTPError("u", 429, "slow", {}, None)), "Too many"),
            (raises(urllib.error.HTTPError("u", 400, "bad", {}, None)), "error 400"),
            (raises(urllib.error.URLError("offline")), "internet"),
            (lambda request, timeout: Reply(b"not json"), "doesn’t understand"),
            (lambda request, timeout: Reply(b'{"id": 5}'), "doesn’t understand"),
        )
        for opener, words in cases:
            with self.subTest(words=words), self.assertRaises(report.ReportError) as caught:
                report.send(data, url="https://example.test", opener=opener)
            self.assertIn(words, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
