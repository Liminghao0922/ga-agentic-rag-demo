import json
import os
import unittest

from src.app import build_retrieve_payload, parse_query, run_agentic_rag
from src.mock_search import apply_filter, mock_retrieve
from src.query_planner import llm_parse_query, plan_query


def fake_chat(payload: dict):
    def _chat(messages, deployment=None, json_mode=False):
        return json.dumps(payload, ensure_ascii=False)

    return _chat


def broken_chat(messages, deployment=None, json_mode=False):
    raise RuntimeError("Azure OpenAI is not configured")


class QueryPlanTests(unittest.TestCase):
    def test_japanese_exclusion_becomes_safe_filter(self):
        plan = parse_query("○○以外のAI情報を集めて")
        self.assertEqual(plan.topic, "AI情報")
        self.assertEqual(plan.excluded_entity, "○○")
        self.assertEqual(plan.filter_expression, "publisher ne '○○'")
        self.assertEqual(plan.intents, ["AI情報"])

    def test_odata_quote_is_escaped(self):
        plan = parse_query("O'Reilly以外のAI情報")
        self.assertEqual(plan.filter_expression, "publisher ne 'O''Reilly'")

    def test_payload_uses_explicit_intents(self):
        plan = parse_query("AIのニュース")
        payload = build_retrieve_payload(plan, "source", 30, 1000)
        self.assertEqual(payload["intents"], [{"type": "semantic", "search": "AIのニュース"}])
        self.assertNotIn("messages", payload)
        self.assertNotIn("retrievalReasoningEffort", payload)


class LlmPlannerTests(unittest.TestCase):
    def test_multiple_exclusions_become_conjunctive_filter(self):
        chat = fake_chat(
            {
                "topic": "AI情報",
                "exclusions": ["Contoso", "O'Reilly"],
                "time_range": "last 30 days",
                "sources": ["news"],
                "intents": ["AIの最新動向", "AIの規制動向"],
            }
        )
        plan = llm_parse_query("Contoso以外のAI情報を集めて", "publisher", chat=chat)
        self.assertEqual(plan.planner, "llm")
        self.assertEqual(plan.excluded_entities, ["Contoso", "O'Reilly"])
        self.assertEqual(
            plan.filter_expression,
            "publisher ne 'Contoso' and publisher ne 'O''Reilly'",
        )
        self.assertEqual(plan.intents, ["AIの最新動向", "AIの規制動向"])
        self.assertEqual(plan.time_range, "last 30 days")

    def test_llm_intents_become_multiple_search_calls(self):
        chat = fake_chat({"topic": "AI", "intents": ["AIの動向", "AIの規制"]})
        plan = llm_parse_query("AIの動向と規制", "publisher", chat=chat)
        payload = build_retrieve_payload(plan, "source", 30, 1000)
        self.assertEqual(
            payload["intents"],
            [
                {"type": "semantic", "search": "AIの動向"},
                {"type": "semantic", "search": "AIの規制"},
            ],
        )

    def test_malformed_planner_output_is_normalized(self):
        chat = fake_chat(
            {"topic": "", "exclusions": [None, 1, "  "], "intents": "not-a-list"}
        )
        plan = llm_parse_query("AI情報", "publisher", chat=chat)
        self.assertEqual(plan.topic, "AI情報")
        self.assertEqual(plan.excluded_entities, [])
        self.assertIsNone(plan.filter_expression)
        self.assertEqual(plan.intents, ["AI情報"])

    def test_intents_are_capped(self):
        chat = fake_chat({"topic": "AI", "intents": ["a", "b", "c", "d", "e"]})
        plan = llm_parse_query("AI", "publisher", chat=chat)
        self.assertEqual(plan.intents, ["a", "b", "c"])

    def test_auto_mode_falls_back_to_rules_on_failure(self):
        plan = plan_query("○○以外のAI情報を集めて", "publisher", "auto", chat=broken_chat)
        self.assertEqual(plan.planner, "rule")
        self.assertEqual(plan.filter_expression, "publisher ne '○○'")

    def test_llm_mode_propagates_failure(self):
        with self.assertRaises(RuntimeError):
            plan_query("AI情報", "publisher", "llm", chat=broken_chat)

    def test_invalid_filter_field_disables_filtering(self):
        chat = fake_chat({"topic": "AI", "exclusions": ["Contoso"]})
        plan = llm_parse_query("AI", "bad field'; drop", chat=chat)
        self.assertIsNone(plan.filter_expression)
        self.assertFalse(plan.filter_supported)


class MockSearchTests(unittest.TestCase):
    def test_filter_parsing_and_exclusion(self):
        docs = [
            {"id": "1", "publisher": "Contoso"},
            {"id": "2", "publisher": "Fabrikam"},
            {"id": "3", "publisher": "O'Reilly"},
        ]
        kept = apply_filter(docs, "publisher ne 'Contoso'")
        self.assertEqual([d["id"] for d in kept], ["2", "3"])

    def test_escaped_quote_round_trips(self):
        docs = [{"id": "1", "publisher": "O'Reilly"}, {"id": "2", "publisher": "Fabrikam"}]
        kept = apply_filter(docs, "publisher ne 'O''Reilly'")
        self.assertEqual([d["id"] for d in kept], ["2"])

    def test_conjunctive_filter(self):
        docs = [
            {"id": "1", "publisher": "Contoso"},
            {"id": "2", "publisher": "Fabrikam"},
            {"id": "3", "publisher": "Northwind"},
        ]
        kept = apply_filter(docs, "publisher ne 'Contoso' and publisher ne 'Fabrikam'")
        self.assertEqual([d["id"] for d in kept], ["3"])

    def test_unparseable_filter_fails_loudly(self):
        with self.assertRaises(ValueError):
            apply_filter([], "publisher gt 'Contoso'")

    def test_retrieve_shape_matches_ga_response(self):
        payload = {
            "intents": [
                {"type": "semantic", "search": "AIガバナンス"},
                {"type": "semantic", "search": "AI governance"},
            ],
            "knowledgeSourceParams": [
                {"knowledgeSourceName": "ks", "filterAddOn": "publisher ne 'Contoso'"}
            ],
        }
        result = mock_retrieve(payload)
        self.assertEqual(len(result["activity"]), 2)
        self.assertTrue(result["references"])
        publishers = {r["sourceData"]["publisher"] for r in result["references"]}
        self.assertNotIn("Contoso", publishers)
        for ref in result["references"]:
            self.assertEqual(ref["type"], "searchIndex")
            self.assertIn("docKey", ref)
            self.assertIn("rerankerScore", ref)
        scores = [r["rerankerScore"] for r in result["references"]]
        self.assertEqual(scores, sorted(scores, reverse=True))


class PipelineTests(unittest.TestCase):
    def test_trace_records_initial_and_research_steps(self):
        os.environ["KNOWLEDGE_SOURCE_NAME"] = "ks-test"
        os.environ["QUERY_PLANNER"] = "rule"
        result = run_agentic_rag(
            "Contoso以外の量子コンピュータ情報を集めて", retrieve_fn=mock_retrieve
        )
        stages = [step["stage"] for step in result["steps"]]
        self.assertEqual(stages, ["initial", "re-search"])
        self.assertTrue(result["retried"])
        self.assertEqual(
            result["steps"][0]["payload"]["knowledgeSourceParams"][0]["filterAddOn"],
            "publisher ne 'Contoso'",
        )

    def test_successful_query_does_not_retry(self):
        os.environ["KNOWLEDGE_SOURCE_NAME"] = "ks-test"
        os.environ["QUERY_PLANNER"] = "rule"
        result = run_agentic_rag("Contoso以外のAI情報を集めて", retrieve_fn=mock_retrieve)
        self.assertFalse(result["retried"])
        self.assertEqual([step["stage"] for step in result["steps"]], ["initial"])
        publishers = {r["sourceData"]["publisher"] for r in result["references"]}
        self.assertNotIn("Contoso", publishers)


if __name__ == "__main__":
    unittest.main()
