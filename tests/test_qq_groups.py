# -*- coding: utf-8 -*-
"""开源项目 QQ 群真实链接与群号提取测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from firstboard import enrich_board_with_oshwhub_context
from src.oshwhub import _extract_qq_group_contacts
from tests.test_agent import project


class TestQQGroupContacts(unittest.TestCase):
    def test_extract_real_invites_and_plain_group_numbers(self) -> None:
        text = (
            "QQ交流群：123456789，点击 https://qm.qq.com/q/AbC_123 加入。\n"
            "备用群号：987654321；重复链接 https://qm.qq.com/q/AbC_123\n"
            "另一个群 https://jq.qq.com/?_wv=1027&k=Zyx987\n"
            "恶意域名 https://qm.qq.com.evil.example/q/fake 不应命中。"
        )
        groups = _extract_qq_group_contacts(text)
        self.assertEqual(groups[0].url, "https://qm.qq.com/q/AbC_123")
        self.assertEqual(groups[0].number, "123456789")
        self.assertTrue(any(g.url == "https://jq.qq.com/?_wv=1027&k=Zyx987" for g in groups))
        plain = [g for g in groups if not g.url]
        self.assertEqual(len(plain), 1)
        self.assertEqual(plain[0].number, "987654321")
        self.assertEqual(len([g for g in groups if g.url == "https://qm.qq.com/q/AbC_123"]), 1)
        self.assertFalse(any("evil.example" in g.url for g in groups))

    def test_no_group_info_returns_empty_and_never_fabricates(self) -> None:
        self.assertEqual(_extract_qq_group_contacts("只有作者主页和 GitHub 地址"), [])
        self.assertEqual(_extract_qq_group_contacts("QQ群：1234 和 1234567890123"), [], "4 位或 13 位数字不应被截成群号")

    def test_enrich_board_and_report_keep_group_evidence(self) -> None:
        board = SimpleNamespace(off_board_reminders=[], project_url="")
        proj = project(2)
        enrich_board_with_oshwhub_context(board, proj)
        self.assertEqual(board.qq_groups[0]["url"], "https://qm.qq.com/q/FirstBoardDemo")
        self.assertEqual(board.qq_groups[0]["number"], "123456789")
        self.assertTrue(any("QQ 交流群" in item["title"] for item in board.off_board_reminders))
        detail = next(item["detail"] for item in board.off_board_reminders if "QQ 交流群" in item["title"])
        self.assertIn("https://qm.qq.com/q/FirstBoardDemo", detail)


if __name__ == "__main__":
    unittest.main(verbosity=2)
