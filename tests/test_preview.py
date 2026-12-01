import unittest
from unittest.mock import patch

from src.config import build_config
from src.preview_client import (
    PREVIEW_API_VERSION, SERVICE_API_VERSION, build_preview_payload,
    extract_answer, parse_activity, run_preview,
)

# Legacy response shape from 2026-05-01-preview; the activity fields remain shared.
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

    def test_hint_generated_filters_boosts_and_errors_are_preserved(self):
        hint = {"generatedFilter": "publisher ne 'Contoso'", "generatedBoost": "category:AI^2"}
        parsed = parse_activity([{
            "type": "searchIndex", "queryHintProcessing": hint,
            "searchIndexArguments": {"search": "AI", "queryType": "full"},
            "error": {"message": "partial failure"}, "warning": "partial",
        }])
        search = parsed["rounds"][0]["searches"][0]
        self.assertEqual(search["queryHintProcessing"], hint)
        self.assertEqual(search["error"], {"message": "partial failure"})
        self.assertEqual(search["queryType"], "full")

    def test_nested_model_metadata_from_current_response_is_preserved(self):
        parsed = parse_activity([{
            "type": "modelQueryPlanning", "model": {"modelName": "test-model"},
        }])
        self.assertEqual(parsed["rounds"][0]["planning"]["modelName"], "test-model")


class ExtractAnswerTests(unittest.TestCase):
    def test_joins_text_blocks(self):
        result = {"response": [{"content": [
            {"type": "text", "text": "part one"},
            {"type": "text", "text": "part two"},
        ]}]}
        self.assertEqual(extract_answer(result), "part one\npart two")

    def test_missing_response_returns_empty(self):
        self.assertEqual(extract_answer({}), "")


class PreviewPayloadTests(unittest.TestCase):
    def setUp(self):
        self.config = build_config({
            "searchEndpoint": "https://demo.search.windows.net",
            "knowledgeBase": "kb",
            "knowledgeSource": "ks",
            "previewKnowledgeBase": "kb-service",
            "plannerMode": "rule",
            "filterField": "publisher",
            "maxRuntimeSeconds": 45,
            "maxOutputTokens": 8000,
            "previewQueryHints": {"filters": [{
                "field": "publisher", "fieldValues": ["Contoso", "Fabrikam"],
            }]},
        })

    def test_ga_request_uses_configured_budgets_and_no_preview_properties(self):
        payload = build_preview_payload("question", self.config)
        self.assertEqual(payload["maxOutputSizeInTokens"], 8000)
        self.assertEqual(payload["maxRuntimeInSeconds"], 45)
        self.assertNotIn("maxOutputSize", payload)
        self.assertNotIn("queryHintOverrides", payload["knowledgeSourceParams"][0])

    def test_direct_mode_keeps_user_question_and_requires_the_source_on_both_versions(self):
        question = "Contoso以外のAI情報を集めて"
        contexts = []
        for version in (SERVICE_API_VERSION, PREVIEW_API_VERSION):
            payload = build_preview_payload(question, self.config, api_version=version)
            source = payload["knowledgeSourceParams"][0]
            self.assertTrue(source["alwaysQuerySource"])
            self.assertTrue(source["failOnError"])
            self.assertEqual(payload["messages"][-1], {
                "role": "user", "content": [{"type": "text", "text": question}],
            })
            contexts.append(payload["messages"][0])
            self.assertEqual(contexts[-1]["role"], "assistant")
            self.assertIn("do not ask clarification questions", contexts[-1]["content"][0]["text"])
            self.assertNotIn("intents", payload)
            self.assertEqual(payload["retrievalReasoningEffort"], {"kind": "medium"})
        self.assertEqual(contexts[0], contexts[1])

    def test_raw_mode_preserves_original_unconstrained_messages(self):
        import dataclasses

        payload = build_preview_payload("question", dataclasses.replace(
            self.config, service_query_mode="raw"
        ))
        self.assertEqual(payload["messages"], [
            {"role": "user", "content": [{"type": "text", "text": "question"}]},
        ])
        self.assertNotIn("alwaysQuerySource", payload["knowledgeSourceParams"][0])
        self.assertNotIn("failOnError", payload["knowledgeSourceParams"][0])

    def test_preview_differs_only_by_hint_override_not_planning_or_budgets(self):
        ga = build_preview_payload("question", self.config)
        preview = build_preview_payload("question", self.config, api_version=PREVIEW_API_VERSION)
        hints = preview["knowledgeSourceParams"][0].pop("queryHintOverrides")
        self.assertEqual(hints, self.config.preview_query_hints)
        self.assertNotIn("maxOutputSizeInTokens", preview)
        preview["maxOutputSizeInTokens"] = preview.pop("maxOutputSize")
        self.assertEqual(ga, preview)

    def test_each_version_routes_to_its_own_endpoint_and_preserves_filter(self):
        for version in (SERVICE_API_VERSION, PREVIEW_API_VERSION):
            with (
                self.subTest(version=version),
                patch("src.preview_client.search_headers", return_value={}),
                patch("src.preview_client._post", return_value={}) as post,
            ):
                result = run_preview("question", self.config, api_version=version,
                                     filter_expression="publisher ne 'Contoso'")
                self.assertTrue(post.call_args.args[0].endswith(f"api-version={version}"))
                self.assertEqual(result["apiVersion"], version)
                params = post.call_args.args[2]["knowledgeSourceParams"][0]
                self.assertEqual(params["filterAddOn"], "publisher ne 'Contoso'")

    def test_empty_preview_override_is_sent_not_omitted(self):
        config = build_config({
            "mockSearch": True, "knowledgeBase": "kb", "knowledgeSource": "ks",
            "previewQueryHints": {},
        })
        payload = build_preview_payload("q", config, api_version=PREVIEW_API_VERSION)
        self.assertEqual(payload["knowledgeSourceParams"][0]["queryHintOverrides"], {})

    def test_service_budget_below_minimum_is_not_silently_increased(self):
        config = build_config({
            "mockSearch": True, "knowledgeBase": "kb", "knowledgeSource": "ks",
            "maxRuntimeSeconds": 5,
        })
        with self.assertRaisesRegex(ValueError, "at least 10"):
            build_preview_payload("q", config)


if __name__ == "__main__":
    unittest.main()
