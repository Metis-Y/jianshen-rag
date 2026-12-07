from unittest import TestCase
from unittest.mock import patch

from app import config


class ChatConfigTests(TestCase):
    def test_no_thinking_parameters_follow_the_provider(self):
        cases = (
            ("https://api.siliconflow.cn/v1", {"enable_thinking": False}),
            ("https://api.siliconflow.com/v1", {"enable_thinking": False}),
            ("https://dashscope.aliyuncs.com/compatible-mode/v1", {"enable_thinking": False}),
            ("https://api.xiaomimimo.com/v1", {"thinking": {"type": "disabled"}}),
            ("http://localhost:8080/v1", None),
        )
        for url, expected in cases:
            with self.subTest(url=url), patch.object(config, "CHAT_BASE_URL", url):
                self.assertEqual(config.chat_no_thinking(), expected)
