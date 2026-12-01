import unittest
from unittest.mock import patch

from src.clients import AzureCallError
from src.config import build_config
from src.modes import MODES, run_mode, run_preview_only

BASE = {
    "searchEndpoint": "https://demo.search.windows.net",
    "knowledgeBase": "kb",
    "knowledgeSource": "ks",
    "plannerMode": "rule",
    "filterField": "publisher",
}


class ModeCatalogTests(unittest.TestCase):
    def test_comparison_modes_exist(self):
        self.assertEqual(set(MODES), {"gaApp", "previewOnly", "previewService"})

    def test_each_mode_declares_responsibility_split(self):
        for mode in MODES.values():
            self.assertIn(mode["planning"], ("application", "service"))
            self.assertIn(mode["answering"], ("application", "service"))
            self.assertTrue(mode["label"])
            self.assertTrue(mode["apiVersion"])

    def test_api_versions(self):
        self.assertEqual(MODES["gaApp"]["apiVersion"], "2026-04-01")
        self.assertEqual(MODES["previewOnly"]["apiVersion"], "2026-10-01")
        self.assertEqual(MODES["previewService"]["apiVersion"], "2026-11-01-preview")

    def test_modes_sit_on_opposite_sides_of_the_split(self):
        self.assertEqual(MODES["gaApp"]["planning"], "application")
        self.assertEqual(MODES["previewOnly"]["planning"], "service")


class ModeGuardTests(unittest.TestCase):
    def test_unknown_mode_rejected(self):
        cfg = build_config({**BASE, "mockSearch": True})
        with self.assertRaises(ValueError):
            run_mode("nope", "q", cfg)

    def test_removed_mode_is_rejected(self):
        """previewApp was removed; it must not silently resolve."""
        cfg = build_config({**BASE, "mockSearch": True})
        with self.assertRaises(ValueError):
            run_mode("previewApp", "q", cfg)

    def test_preview_modes_refuse_mock(self):
        cfg = build_config({**BASE, "mockSearch": True, "previewKnowledgeBase": "kb-p"})
        with self.assertRaises(ValueError) as ctx:
            run_mode("previewOnly", "q", cfg)
        self.assertIn("mock", str(ctx.exception).lower())

    def test_preview_modes_require_a_preview_kb(self):
        cfg = build_config({**BASE, "mockSearch": False})
        with self.assertRaises(ValueError) as ctx:
            run_mode("previewOnly", "q", cfg)
        self.assertIn("service-side knowledge base", str(ctx.exception).lower())


class PreviewInstructionAccessTests(unittest.TestCase):
    def test_missing_disabled_and_sent_hints_are_distinguished_in_the_trace(self):
        result = {
            "plan": {
                "rounds": [{"planning": None, "searches": [{"search": "AI"}]}],
                "generatedQueries": ["AI"], "replanned": False, "totals": {},
            },
            "payload": {}, "references": [], "answer": "", "answerIsSynthesized": False,
            "reasoningEffort": "medium", "outputMode": "extractiveData",
        }
        cases = (
            ("previewOnly", None, "unsupported"),
            ("previewService", None, "sourceDefaults"),
            ("previewService", {}, "disabled"),
            ("previewService", {"filters": []}, "disabled"),
            ("previewService", {"filters": [{"field": "publisher", "fieldValues": ["Contoso"]}]},
             "requestOverride"),
        )
        with (
            patch("src.modes.run_preview", return_value=result),
            patch("src.modes.get_instructions", return_value={}),
        ):
            for mode, hints, expected in cases:
                with self.subTest(mode=mode, hints=hints):
                    config = build_config({
                        **BASE, "previewKnowledgeBase": "kb-preview", "previewQueryHints": hints,
                    })
                    trace = run_mode(mode, "AI", config)
                    plan = trace["planning"]
                    self.assertEqual(plan["hintConfiguration"], expected)
                    self.assertEqual(
                        any("No request-time" in o for o in plan["observations"]),
                        expected == "sourceDefaults",
                    )
                    self.assertEqual(
                        any("unconfirmed" in o for o in plan["observations"]),
                        expected == "requestOverride",
                    )

    def test_generated_filter_is_reported_from_activity_not_inferred_from_results(self):
        config = build_config({
            **BASE, "previewKnowledgeBase": "kb-preview",
            "previewQueryHints": {"filters": [{"field": "publisher", "fieldValues": ["Contoso"]}]},
        })
        result = {
            "plan": {
                "rounds": [{"planning": None, "searches": [{
                    "search": "AI", "queryHintProcessing": {"generatedFilter": "publisher ne 'Contoso'"},
                }]}],
                "generatedQueries": ["AI"], "replanned": False, "totals": {},
            },
            "payload": {}, "references": [], "answer": "", "answerIsSynthesized": False,
            "reasoningEffort": "medium", "outputMode": "extractiveData",
        }
        with (
            patch("src.modes.run_preview", return_value=result),
            patch("src.modes.get_instructions", return_value={}),
        ):
            trace = run_mode("previewService", "AI", config)
        self.assertEqual(trace["planning"]["generatedFilters"], ["publisher ne 'Contoso'"])
        self.assertEqual(trace["planning"]["observations"], [])

    def test_versioned_service_modes_share_controls_but_route_to_different_apis(self):
        config = build_config({
            **BASE, "previewKnowledgeBase": "kb-preview",
            "serviceFilter": "publisher ne 'Contoso'",
            "previewQueryHints": {"filters": [{"field": "publisher", "fieldValues": ["Contoso"]}]},
        })
        result = {
            "plan": {"rounds": [], "generatedQueries": [], "replanned": False, "totals": {}},
            "payload": {}, "references": [], "answer": "", "answerIsSynthesized": False,
            "reasoningEffort": "low", "outputMode": "extractiveData",
        }
        with (
            patch("src.modes.run_preview", return_value=result) as retrieve,
            patch("src.modes.get_instructions", return_value={}),
        ):
            for mode, version in (("previewOnly", "2026-10-01"),
                                  ("previewService", "2026-11-01-preview")):
                trace = run_mode(mode, "AI", config)
                self.assertEqual(trace["apiVersion"], version)
                self.assertEqual(trace["mode"]["id"], mode)
                self.assertEqual(trace["planning"]["filter"], "publisher ne 'Contoso'")
                self.assertEqual(retrieve.call_args.kwargs["api_version"], version)
                self.assertEqual(retrieve.call_args.kwargs["filter_expression"], "publisher ne 'Contoso'")
            self.assertEqual(trace["planning"]["queryHints"], config.preview_query_hints)
            self.assertTrue(any("unconfirmed" in o for o in trace["planning"]["observations"]))
            self.assertTrue(any("No searchIndex" in o for o in trace["planning"]["observations"]))

    def test_denied_optional_instructions_preserve_retrieval_and_answer(self):
        config = build_config({**BASE, "previewKnowledgeBase": "kb-preview"})
        reference = {"docKey": "doc-1", "sourceData": {"publisher": "Fabrikam"}}
        result = {
            "plan": {
                "rounds": [],
                "generatedQueries": ["AI"],
                "replanned": False,
                "totals": {},
            },
            "payload": {},
            "references": [reference],
            "answer": "A grounded answer.",
            "answerIsSynthesized": True,
            "reasoningEffort": "medium",
            "outputMode": "answerSynthesis",
        }
        with (
            patch("src.modes.run_preview", return_value=result),
            patch("src.modes.get_instructions", side_effect=AzureCallError("Denied", status=403)),
        ):
            trace = run_preview_only("AI", config)
        self.assertEqual(trace["references"], [reference])
        self.assertEqual(trace["answer"]["text"], "A grounded answer.")
        self.assertFalse(trace["planning"]["instructions"]["available"])
        self.assertEqual(trace["planning"]["instructions"]["reason"], "Denied")


class GaAppTraceTests(unittest.TestCase):
    """The GA mode runs fully against the mock backend, so it is testable offline."""

    def setUp(self):
        # Pass mock explicitly rather than via os.environ: build_config falls back
        # to the environment, and a stray variable would leak across test cases.
        self.cfg = build_config({**BASE, "mockSearch": True})

    def test_normalized_trace_shape(self):
        trace = run_mode("gaApp", "Contoso以外のAI情報を集めて", self.cfg)
        for key in ("mode", "apiVersion", "planning", "references", "publishers", "answer", "cost"):
            self.assertIn(key, trace)
        self.assertEqual(trace["mode"]["id"], "gaApp")
        self.assertEqual(trace["planning"]["by"], "application")
        self.assertEqual(trace["answer"]["by"], "application")

    def test_exclusion_becomes_a_filter_and_is_enforced(self):
        trace = run_mode("gaApp", "Contoso以外のAI情報を集めて", self.cfg)
        self.assertEqual(trace["planning"]["filter"], "publisher ne 'Contoso'")
        self.assertEqual(trace["planning"]["exclusions"], ["Contoso"])
        self.assertNotIn("Contoso", trace["publishers"])

    def test_app_planned_mode_reports_no_search_side_tokens(self):
        trace = run_mode("gaApp", "AI情報", self.cfg)
        self.assertEqual(trace["cost"]["totalTokens"], 0)

    def test_rationale_is_exposed_for_app_planning(self):
        trace = run_mode("gaApp", "Contoso以外のAI情報を集めて", self.cfg)
        self.assertTrue(trace["planning"]["exposesRationale"])
        self.assertTrue(trace["planning"]["topic"])

    def test_rounds_include_the_request_body(self):
        trace = run_mode("gaApp", "AI情報", self.cfg)
        first = trace["planning"]["rounds"][0]
        self.assertIn("intents", first["payload"])
        self.assertNotIn("messages", first["payload"])


class TokenMeterTests(unittest.TestCase):
    def test_records_usage_from_a_chat_response(self):
        from src.clients import TokenMeter

        m = TokenMeter()
        m.record("queryPlanning", "gpt-5-mini",
                 {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}, 42.4)
        m.record("answerGeneration", "gpt-5-mini",
                 {"prompt_tokens": 900, "completion_tokens": 300, "total_tokens": 1200,
                  "completion_tokens_details": {"reasoning_tokens": 250}}, 1500.0)
        t = m.totals()
        self.assertEqual(t["promptTokens"], 1000)
        self.assertEqual(t["completionTokens"], 320)
        self.assertEqual(t["reasoningTokens"], 250)
        self.assertEqual(t["subtotal"], 1320)
        self.assertEqual(t["callCount"], 2)
        self.assertEqual(t["elapsedMs"], 1542.4)

    def test_missing_usage_does_not_break_totals(self):
        from src.clients import TokenMeter

        m = TokenMeter()
        m.record("chat", "d", None, 10.0)
        t = m.totals()
        self.assertEqual(t["subtotal"], 0)
        self.assertEqual(t["callCount"], 1)

    def test_empty_meter(self):
        from src.clients import TokenMeter

        t = TokenMeter().totals()
        self.assertEqual(t["subtotal"], 0)
        self.assertEqual(t["calls"], [])


class CostShapeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = build_config({**BASE, "mockSearch": True})

    def test_cost_has_both_sides(self):
        trace = run_mode("gaApp", "AI情報", self.cfg)
        self.assertIn("search", trace["cost"])
        self.assertIn("application", trace["cost"])
        self.assertIn("totalTokens", trace["cost"])

    def test_rule_planner_without_llm_spends_nothing(self):
        trace = run_mode("gaApp", "Contoso以外のAI情報を集めて", self.cfg)
        self.assertEqual(trace["cost"]["totalTokens"], 0)
        self.assertEqual(trace["cost"]["application"]["callCount"], 0)
        self.assertEqual(trace["cost"]["search"]["subtotal"], 0)

    def test_search_subtotal_includes_reasoning(self):
        from src.modes import _search_cost

        c = _search_cost({
            "planningInputTokens": 1000, "planningOutputTokens": 100,
            "reasoningTokens": 5000, "synthesisTokens": 2000,
        })
        # parse_activity's own total omits reasoning; the comparison must not.
        self.assertEqual(c["subtotal"], 8100)


if __name__ == "__main__":
    unittest.main()
