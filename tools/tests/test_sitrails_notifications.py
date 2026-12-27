#!/usr/bin/env python3
"""Security Officer chat-notice policy for Sitrails monitoring.

Contract: chat stays quiet for progress (new alerts, dismissed reviews,
inconclusive reviews). The user is only warned when a completed review
recommends investigation — something worth being alarmed about.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from bridge.sitrails_security import chat_notice


class ChatNoticePolicyTests(unittest.TestCase):
    def test_new_alerts_are_suppressed(self):
        self.assertIsNone(chat_notice(added=3))
        self.assertIsNone(chat_notice(added=17))

    def test_quiet_poll_yields_nothing(self):
        self.assertIsNone(chat_notice())

    def test_dismissed_review_is_quiet(self):
        self.assertIsNone(chat_notice(review=(
            "dismiss candidate",
            "Every detected value matches a placeholder pattern. "
            "Verify the matched value and context in Sitrails before dismissing.",
        )))

    def test_insufficient_evidence_is_quiet(self):
        self.assertIsNone(chat_notice(review=(
            "insufficient evidence",
            "The available evidence does not establish that every detected value is an example. "
            "Inspect the original alert before deciding whether to dismiss it.",
        )))

    def test_investigation_recommendation_warns(self):
        message = chat_notice(review=(
            "investigate",
            "A sensitive pattern was recorded in tool output. "
            "The value looks like a real credential. Inspect the Sitrails evidence and verify any real exposure or execution.",
        ))
        self.assertIsNotNone(message)
        self.assertIn("Security Officer flagged an alert for investigation", message)
        self.assertIn("real credential", message)
        self.assertIn("See the Security log.", message)

    def test_long_assessment_is_bounded(self):
        long_text = ("First sentence ends here. " * 40) + "Final tail without terminal punctuation"
        message = chat_notice(review=("investigate", long_text))
        self.assertIsNotNone(message)
        # The bounded summary stays well under the 500-char notification body cap.
        self.assertLess(len(message), 480)
        self.assertTrue(message.endswith("See the Security log."))

    def test_assessment_whitespace_is_normalized(self):
        message = chat_notice(review=("investigate", "  spaced   out\ttext\nhere  "))
        self.assertIn("spaced out text here", message)


if __name__ == "__main__":
    unittest.main()