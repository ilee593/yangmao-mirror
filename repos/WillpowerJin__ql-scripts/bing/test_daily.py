#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest
from unittest.mock import Mock, patch

import daily


class CookieValidationTest(unittest.TestCase):
    def test_rewards_session_is_valid_without_u_username_or_positive_points(self):
        """新版 Rewards Cookie 可缺少 _U；0 积分也不能视为登录失效。"""
        account = daily.Account(name="Bing", cookie="MUID=test; SRCHD=test")

        with (
            patch.object(daily, "get_username", return_value=None),
            patch.object(daily, "get_earn_page", return_value='"balance":0'),
            patch.object(daily, "check_points", return_value=0),
            patch.object(daily, "rewards_session_ok", return_value=True),
            patch.object(daily, "get_dashboard", return_value=""),
        ):
            result = daily.run_account(account, daily.AppConfig(), check_only=True)

        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(result["message"], "Cookie 可用")
        self.assertEqual(result["points_before"], 0)

    def test_invalid_rewards_session_still_fails(self):
        """没有可识别的登录信息且 Rewards 会话无效时仍判定失败。"""
        account = daily.Account(name="Bing", cookie="MUID=test")

        with (
            patch.object(daily, "get_username", return_value=None),
            patch.object(daily, "get_earn_page", return_value=""),
            patch.object(daily, "check_points", return_value=None),
            patch.object(daily, "rewards_session_ok", return_value=False),
        ):
            result = daily.run_account(account, daily.AppConfig(), check_only=True)

        self.assertFalse(result["ok"])
        self.assertIn("无效或已过期", result["message"])


class FakeResponse:
    def __init__(self, text="", status_code=200, url="https://www.bing.com/search"):
        self.text = text
        self.status_code = status_code
        self.url = url


class SearchReportingTest(unittest.TestCase):
    def test_search_uses_dynamic_ids_and_posts_without_redirects(self):
        """动态 5059/5049、AppVer，且 POST 不得经 302 丢请求体。"""
        ig1 = "A" * 32
        ig2 = "B" * 32
        html1 = (
            f'IG:"{ig1}"; window.data_iid = "SERP.5059"; '
            f'<input id="nc_iid" _iid="SERP.5049" _IG="{ig1}">; _G.AppVer="78994489";'
        )
        html2 = (
            f'IG:"{ig2}"; window.data_iid = "SERP.5059"; '
            f'<input id="nc_iid" _iid="SERP.5049" _IG="{ig2}">; _G.AppVer="78994489";'
        )
        session = Mock()
        session.get.side_effect = [FakeResponse(html1), FakeResponse(html2)]
        session.post.return_value = FakeResponse("")

        self.assertTrue(daily.do_search(session, "咖啡"))
        self.assertEqual(session.post.call_count, 4)
        posts = session.post.call_args_list
        for call in posts:
            self.assertTrue(call.args[0].startswith("https://www.bing.com/"))
            self.assertEqual(call.kwargs.get("allow_redirects"), False)
        self.assertEqual(posts[0].kwargs["params"]["IID"], "SERP.5049")
        self.assertEqual(posts[0].kwargs["params"]["ver"], "78994489")
        self.assertEqual(posts[1].kwargs["params"]["IID"], "SERP.5059")
        self.assertEqual(posts[1].kwargs["params"]["IG"], ig1)
        self.assertEqual(posts[2].kwargs["params"]["IID"], "SERP.5049")
        self.assertEqual(posts[3].kwargs["params"]["IID"], "SERP.5059")
        self.assertEqual(posts[3].kwargs["params"]["IG"], ig2)

    def test_report_rejects_explicit_unauthenticated_response(self):
        """HTTP 200 但必应明确返回未登录时，不能显示上报成功。"""
        session = Mock()
        session.post.side_effect = [
            FakeResponse(""),
            FakeResponse('{"IsAuthenticated":false,"RewardsSessionData":{"IsRewardUser":false}}'),
        ]

        ok = daily._report_search_activity(
            session,
            "https://www.bing.com/search?q=test&form=QBLH",
            "A" * 32,
            "test",
            "https://www.bing.com/search?q=test&form=QBLH",
            "78994489",
            "SERP.5049",
            "SERP.5059",
        )

        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
