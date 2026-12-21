import base64
import hashlib
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aijia import sign
from aijia.client import YdkjClient


class SignTests(unittest.TestCase):
    def test_vss_signature_matches_live_probe_vector(self):
        params = {
            "timestamp": "1797852295165",
            "nonce": "u4ris9",
            "tenantCode": "95667344",
            "appKey": "VBM25nuRMSJj",
            "deviceId": "b1c7a862d2204a3da8757692f2f7bb76",
            "deviceType": "WEB",
            "content": '{"clientId":"YDKJ-WEB","packageName":"com.cmcc.ydkj.web","deviceUuid":"a2a79c396f8c4e15a963bd3f5856be0c"}',
        }
        self.assertEqual(
            sign.vss_sign("POST", params),
            "uJ6TRL6bNPN3digKP6QNmKGAGZMfsRXt5RtSk5d4Qgo=",
        )

    def test_vss_signature_is_order_independent(self):
        a = {"z": "last", "a": "first", "space": "a b+c/d"}
        b = dict(reversed(list(a.items())))
        self.assertEqual(sign.vss_sign("POST", a), sign.vss_sign("post", b))

    def test_h5_encode_decode_roundtrip_unicode(self):
        obj = json.dumps(
            {"account": "13800138000", "extra": '{"token":"a+b/c="}', "note": "中文", "ok": True},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        encoded = sign.h5_encode(obj)
        self.assertGreater(len(encoded), 30)
        self.assertEqual(sign.h5_decode(encoded), obj)

    def test_h5_sign_skips_signature_and_null(self):
        params = {"b": 2, "a": "x", "signature": "ignored", "none": None, "flag": True}
        expected = hashlib.md5((sign.H5_SECRET + "a=xb=2flag=true").encode()).hexdigest()
        self.assertEqual(sign.h5_sign(params), expected)

    def test_pc_signed_url_contains_expected_parts(self):
        url = sign.pc_signed_url("https://example.test/", "/dcs/device/getLiveAddress", {"macId": "AA:BB"})
        self.assertTrue(url.startswith("https://example.test/dcs/device/getLiveAddress?"))
        self.assertIn("macId=AA%3ABB", url)
        for key in ("sign=", "time=", "nonce="):
            self.assertIn(key, url)

    def test_biz_query_places_signature_first(self):
        query = sign.biz_query({"user_id": "13800138000", "page": 0, "number": 200}, "/camera/core/api/bind/queryList")
        self.assertTrue(query.startswith("sign="))
        self.assertIn("&time=", query)
        self.assertIn("&nonce=", query)
        self.assertIn("&user_id=13800138000&page=0&number=200", query)


class LiveProbeTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("AIJIA_LIVE_TEST") == "1", "set AIJIA_LIVE_TEST=1 for network probe")
    def test_query_lg_token_live(self):
        result = YdkjClient().query_qrcode()
        self.assertTrue(result["qr_url"].startswith("http"))
        self.assertGreater(len(result["qr_token"]), 16)


if __name__ == "__main__":
    unittest.main()
