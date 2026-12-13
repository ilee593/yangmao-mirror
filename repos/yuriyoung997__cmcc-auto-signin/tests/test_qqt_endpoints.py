# -*- coding: utf-8 -*-
"""全球通接口台账：结构完整性、状态标注与 CLI。不触网。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import qqt_endpoints as E  # noqa: E402


class EndpointCatalogTest(unittest.TestCase):
    def test_every_endpoint_has_required_fields(self):
        for e in E.all_endpoints():
            for k in ("id", "name", "method", "url", "auth", "status",
                      "evidence", "note"):
                self.assertTrue(e.get(k), f"{e.get('id')} 缺字段 {k}")
            self.assertIn(e["status"], E.STATUS_LABEL)
            self.assertTrue(e["url"].startswith("https://"))

    def test_ids_unique(self):
        ids = [e["id"] for e in E.all_endpoints()]
        self.assertEqual(len(ids), len(set(ids)))

    def test_native_login_marked_as_needs_root(self):
        marked = {e["id"] for e in E.by_status(E.NEEDS_ROOT)}
        self.assertIn("native.checkUID", marked)
        self.assertIn("native.leadeonLogin", marked)

    def test_premobile_marked_as_needs_cellular(self):
        marked = {e["id"] for e in E.by_status(E.NEEDS_CELLULAR)}
        self.assertIn("login.preMobile", marked)

    def test_sign_endpoints_implemented(self):
        done = {e["id"] for e in E.by_status(E.IMPLEMENTED)}
        self.assertTrue({"sign.info", "sign.sign", "sign.resign",
                         "login.tokenParam"} <= done)

    def test_render_filters_by_status(self):
        text = E.render(E.NEEDS_ROOT)
        self.assertIn("## 需 root 手机逆向", text)
        self.assertNotIn("sign/info", text)

    def test_render_full_catalog(self):
        text = E.render()
        self.assertIn("签到状态", text)
        self.assertIn("checkUID", text)
        self.assertIn("getPreMobile", text)


if __name__ == "__main__":
    unittest.main()
