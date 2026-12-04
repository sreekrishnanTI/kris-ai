"""Cloud brain review fixes: turns that used a tool never go to the cloud; the web card shows what would."""

from __future__ import annotations

import unittest
from pathlib import Path

from app.cloud.context import build_cloud_messages, history_preview
from app.providers.base import Message, MessageRole
from app.web.server import PAGE_PATH

U, A, T = MessageRole.USER, MessageRole.ASSISTANT, MessageRole.TOOL


def m(role, text, name=None):
    return Message(role=role, content=text, name=name)


class TestToolTurnsStayLocal(unittest.TestCase):
    HISTORY = [
        m(U, "What is a heat pump?"),
        m(A, "A heat pump moves heat from outside air into a house."),
        m(U, "Summarise my rental agreement"),
        m(T, '{"text": "<document_text>rent 25,000</document_text>"}', name="read_document"),
        m(A, "Your rent is 25,000 a month and the deposit is two months."),  # no marker, still private
        m(U, "Is it efficient in winter?"),
        m(A, "Efficiency drops in deep cold but stays above electric heaters."),
    ]

    def test_turn_with_tool_is_dropped_completely(self):
        msgs, preview = build_cloud_messages("Compare with gas boilers", self.HISTORY, 10)
        sent = "\n".join(x.content for x in msgs)
        self.assertNotIn("rental", sent)
        self.assertNotIn("25,000", sent)
        self.assertIn("heat pump", sent)
        self.assertIn("deep cold", sent)
        self.assertEqual(preview.history, 4)

    def test_named_assistant_message_counts_as_tool_turn(self):
        history = [m(U, "add milk to my list"), m(A, "calling tool", name="add_todo"), m(A, "Added milk.")]
        msgs, preview = build_cloud_messages("hi", history, 10)
        self.assertEqual(preview.history, 0)

    def test_history_preview_shows_excerpts(self):
        msgs, _ = build_cloud_messages("Q", self.HISTORY, 2)
        excerpts = history_preview(msgs[1:-1], width=20)
        self.assertEqual([e["role"] for e in excerpts], ["user", "assistant"])
        self.assertTrue(excerpts[1]["text"].endswith("…"))
        self.assertLessEqual(len(excerpts[1]["text"]), 20)


class TestConfirmCard(unittest.TestCase):
    page = Path(PAGE_PATH).read_text(encoding="utf-8")

    def test_card_present_and_safe(self):
        self.assertIn("function renderCloudConfirm", self.page)
        self.assertIn('"/api/cloud/confirm"', self.page)
        self.assertIn('"/api/cloud/cancel"', self.page)
        self.assertIn("Never sent: your files and documents", self.page)
        start = self.page.index("function renderCloudConfirm")
        body = self.page[start:self.page.index("/* ---- Voice", start)]
        self.assertNotIn("innerHTML", body)


if __name__ == "__main__":
    unittest.main()
