import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import _extract_live_url, _hash_password, _verify_password


class HelperTests(unittest.TestCase):
    def test_password_hash_roundtrip(self):
        record = _hash_password("correct horse battery staple")
        self.assertTrue(_verify_password("correct horse battery staple", record))
        self.assertFalse(_verify_password("wrong", record))
        self.assertNotIn("correct horse", str(record))

    def test_extract_live_url_variants(self):
        self.assertEqual(_extract_live_url({"liveFlv": "https://cdn.example/a.ts"}), "https://cdn.example/a.ts")
        self.assertEqual(_extract_live_url({"stream": {"url": "http://cdn.example/b.m3u8"}}), "http://cdn.example/b.m3u8")
        self.assertEqual(_extract_live_url({"code": 0, "msg": "ok"}), "")
        self.assertEqual(_extract_live_url({"url": "javascript:alert(1)"}), "")


if __name__ == "__main__":
    unittest.main()
