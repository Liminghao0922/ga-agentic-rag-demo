import unittest

from src.preview_client import extract_answer, parse_activity

# Shape taken from a real 2026-05-01-preview response.
ACTIVITY = [
    {"type": "modelQueryPlanning", "id": 0, "inputTokens": 1170, "outputTokens": 78, "elapsedMs": 2505},
    {"type": "searchIndex", "id": 1, "count": 11, "elapsedMs": 0,
     "knowledgeSourceName": "ks", "searchIndexArguments": {"search": "AI企業 一覧", "filter": None}},
    {"type": "searchIndex", "id": 2, "count": 16, "elapsedMs": 0,
     "warning": "6 additional documents were dropped",
     "searchIndexArguments": {"search": "主要なAI企業 2024", "filter": "publisher ne 'Contoso'"}},
    {"type": "modelQueryPlanning", "id": 3, "inputTokens": 900, "outputTokens": 120, "elapsedMs": 1000},
    {"type": "searchIndex", "id": 4, "count": 3, "elapsedMs": 0,
     "searchIndexArguments": {"search": "second round query"}},
    {"type": "modelAnswerSynthesis", "id": 5, "inputTokens": 1000, "outputTokens": 500,
     "modelName": "gpt-5-mini", "elapsedMs": 12061},
    {"type": "agenticReasoning", "id": 6, "reasoningTokens": 7369,
     "retrievalReasoningEffort": {"kind": "medium"}},
]


class ParseActivityTests(unittest.TestCase):
    def setUp(self):
        self.parsed = parse_activity(ACTIVITY)

    def test_searches_group_under_their_planning_round(self):
        self.assertEqual(self.parsed["roundCount"], 2)
        self.assertEqual(len(self.parsed["rounds"][0]["searches"]), 2)
        self.assertEqual(len(self.parsed["rounds"][1]["searches"]), 1)

    def test_multiple_planning_entries_flag_replanning(self):
        self.assertTrue(self.parsed["replanned"])

    def test_generated_queries_are_collected_in_order(self):
        self.assertEqual(
            self.parsed["generatedQueries"],
            ["AI企業 一覧", "主要なAI企業 2024", "second round query"],
        )

    def test_token_totals_sum_across_rounds(self):
        totals = self.parsed["totals"]
        self.assertEqual(totals["planningInputTokens"], 2070)
        self.assertEqual(totals["planningOutputTokens"], 198)
        self.assertEqual(totals["synthesisTokens"], 1500)
        self.assertEqual(totals["reasoningTokens"], 7369)
        self.assertEqual(totals["totalTokens"], 3768)

    def test_warning_is_preserved(self):
        self.assertIn("dropped", self.parsed["rounds"][0]["searches"][1]["warning"])

    def test_reasoning_effort_captured(self):
        self.assertEqual(self.parsed["reasoning"]["effort"], "medium")

    def test_single_round_without_planning(self):
        """Intents input produces searches with no modelQueryPlanning entry."""
        parsed = parse_activity(
            [{"type": "searchIndex", "id": 0, "count": 5,
              "searchIndexArguments": {"search": "x"}}]
        )
        self.assertEqual(parsed["roundCount"], 1)
        self.assertFalse(parsed["replanned"])
        self.assertIsNone(parsed["rounds"][0]["planning"])
        self.assertEqual(parsed["generatedQueries"], ["x"])

    def test_empty_activity(self):
        parsed = parse_activity([])
        self.assertEqual(parsed["roundCount"], 0)
        self.assertEqual(parsed["generatedQueries"], [])
        self.assertEqual(parsed["totals"]["totalTokens"], 0)


class ExtractAnswerTests(unittest.TestCase):
    def test_joins_text_blocks(self):
        result = {"response": [{"content": [
            {"type": "text", "text": "part one"},
            {"type": "text", "text": "part two"},
        ]}]}
        self.assertEqual(extract_answer(result), "part one\npart two")

    def test_missing_response_returns_empty(self):
        self.assertEqual(extract_answer({}), "")


if __name__ == "__main__":
    unittest.main()
