import unittest

from src.config import (
    AUTH_API_KEY,
    AUTH_MANAGED_IDENTITY,
    ConfigError,
    build_config,
)

BASE = {
    "searchEndpoint": "https://demo.search.windows.net",
    "knowledgeBase": "kb-1",
    "knowledgeSource": "ks-1",
}


class EndpointAllowListTests(unittest.TestCase):
    def test_valid_search_endpoint(self):
        cfg = build_config(BASE)
        self.assertEqual(cfg.search_endpoint, "https://demo.search.windows.net")

    def test_foreign_host_is_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            build_config({**BASE, "searchEndpoint": "https://evil.example.com"})
        self.assertIn("not allowed", str(ctx.exception))

    def test_internal_address_is_rejected(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "searchEndpoint": "https://169.254.169.254"})

    def test_http_is_rejected(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "searchEndpoint": "http://demo.search.windows.net"})

    def test_custom_port_is_rejected(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "searchEndpoint": "https://demo.search.windows.net:8443"})

    def test_lookalike_suffix_is_rejected(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "searchEndpoint": "https://demo.search.windows.net.evil.com"})

    def test_openai_host_allow_list(self):
        cfg = build_config({**BASE, "aoaiEndpoint": "https://r.openai.azure.com"})
        self.assertEqual(cfg.aoai_endpoint, "https://r.openai.azure.com")
        with self.assertRaises(ConfigError):
            build_config({**BASE, "aoaiEndpoint": "https://r.example.com"})


class AuthTests(unittest.TestCase):
    def test_managed_identity_discards_keys(self):
        cfg = build_config({**BASE, "authMode": AUTH_MANAGED_IDENTITY, "searchApiKey": "abc", "aoaiApiKey": "def"})
        self.assertEqual(cfg.search_api_key, "")
        self.assertEqual(cfg.aoai_api_key, "")

    def test_api_key_mode_requires_a_key(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "authMode": AUTH_API_KEY})

    def test_admin_key_length_triggers_warning(self):
        cfg = build_config({**BASE, "authMode": AUTH_API_KEY, "searchApiKey": "A" * 52})
        self.assertTrue(any("admin key" in w for w in cfg.warnings))

    def test_unknown_auth_mode_rejected(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "authMode": "anonymous"})


class ValidationTests(unittest.TestCase):
    def test_filter_field_must_be_identifier(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "filterField": "publisher'; drop"})

    def test_object_names_are_constrained(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "knowledgeBase": "kb')/x('"})

    def test_numeric_bounds_enforced(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "maxRuntimeSeconds": 9999})
        with self.assertRaises(ConfigError):
            build_config({**BASE, "minResults": -1})

    def test_max_output_tokens_must_exceed_service_minimum(self):
        """The service rejects <= 5000 with 'must be greater than 5000'."""
        with self.assertRaises(ConfigError):
            build_config({**BASE, "maxOutputTokens": 5000})
        with self.assertRaises(ConfigError):
            build_config({**BASE, "maxOutputTokens": 500})
        self.assertEqual(build_config({**BASE, "maxOutputTokens": 5001}).max_output_tokens, 5001)

    def test_llm_planner_requires_deployment(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "plannerMode": "llm"})
        cfg = build_config({
            **BASE,
            "plannerMode": "llm",
            "aoaiEndpoint": "https://r.openai.azure.com",
            "answerDeployment": "gpt-x",
        })
        self.assertEqual(cfg.effective_planner_deployment(), "gpt-x")

    def test_bad_api_version_rejected(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "aoaiApiVersion": "latest"})

    def test_mock_mode_skips_endpoint_requirement(self):
        cfg = build_config({"knowledgeBase": "kb", "knowledgeSource": "ks", "mockSearch": True})
        self.assertTrue(cfg.mock_search)
        self.assertEqual(cfg.search_endpoint, "https://mock.search.windows.net")

    def test_mock_mode_still_enforces_the_allow_list(self):
        """Mock relaxes the requirement for an endpoint, never its validation."""
        for bad in ("https://169.254.169.254", "https://evil.example.com", "http://x.search.windows.net"):
            with self.subTest(endpoint=bad):
                with self.assertRaises(ConfigError):
                    build_config({
                        "knowledgeBase": "kb",
                        "knowledgeSource": "ks",
                        "mockSearch": True,
                        "searchEndpoint": bad,
                    })

    def test_missing_endpoint_without_mock_is_rejected(self):
        with self.assertRaises(ConfigError):
            build_config({"knowledgeBase": "kb", "knowledgeSource": "ks"})


class RedactionTests(unittest.TestCase):
    def test_secrets_never_appear_in_redacted_output(self):
        cfg = build_config({
            **BASE,
            "authMode": AUTH_API_KEY,
            "searchApiKey": "super-secret-key",
            "aoaiEndpoint": "https://r.openai.azure.com",
            "aoaiApiKey": "another-secret",
            "answerDeployment": "gpt-x",
        })
        blob = repr(cfg.redacted())
        self.assertNotIn("super-secret-key", blob)
        self.assertNotIn("another-secret", blob)
        self.assertEqual(cfg.redacted()["searchApiKey"], "***")
        self.assertEqual(cfg.redacted()["aoaiApiKey"], "***")


class PreviewConfigTests(unittest.TestCase):
    def test_service_query_mode_defaults_to_direct_but_can_use_raw(self):
        self.assertEqual(build_config(BASE).service_query_mode, "direct")
        cfg = build_config({**BASE, "serviceQueryMode": "raw"})
        self.assertEqual(cfg.service_query_mode, "raw")
        self.assertEqual(cfg.redacted()["serviceQueryMode"], "raw")
        for value in ("invalid", 1, []):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                build_config({**BASE, "serviceQueryMode": value})

    def test_request_hints_accept_json_and_preserve_empty_override(self):
        cfg = build_config({**BASE, "previewQueryHints": '{"filters": []}'})
        self.assertEqual(cfg.preview_query_hints, {"filters": []})
        self.assertEqual(build_config({**BASE, "previewQueryHints": "{}"}).preview_query_hints, {})
        self.assertIsNone(build_config(BASE).preview_query_hints)

    def test_invalid_request_hints_are_rejected(self):
        for value in ("{", "[]", {"filters": {}}, {"filters": [1]}, {"unknown": []},
                      {"filters": [{"field": "publisher", "autoConfiguration": {}}]}):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                build_config({**BASE, "previewQueryHints": value})

    def test_exclusion_evaluation_and_explicit_filter_are_separate(self):
        cfg = build_config({
            **BASE, "expectedExcludedPublishers": ["Contoso", "Contoso", " Northwind "],
            "serviceFilter": "publisher ne 'Contoso'",
        })
        self.assertEqual(cfg.expected_excluded_publishers, ("Contoso", "Northwind"))
        self.assertEqual(cfg.service_filter, "publisher ne 'Contoso'")
        self.assertEqual(cfg.redacted()["expectedExcludedPublishers"], ["Contoso", "Northwind"])
        for value in ("Contoso", [None], [""], ["a" * 129]):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                build_config({**BASE, "expectedExcludedPublishers": value})

    def test_preview_defaults(self):
        cfg = build_config(BASE)
        self.assertEqual(cfg.preview_knowledge_base, "")
        self.assertEqual(cfg.preview_output_mode, "answerSynthesis")
        self.assertEqual(cfg.preview_reasoning_effort, "medium")

    def test_minimal_effort_rejected(self):
        """The service rejects 'minimal' with messages input, which is all we send now."""
        with self.assertRaises(ConfigError):
            build_config({**BASE, "previewReasoningEffort": "minimal"})

    def test_unknown_effort_rejected(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "previewReasoningEffort": "extreme"})

    def test_invalid_output_mode_rejected(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "previewOutputMode": "prose"})

    def test_preview_kb_name_is_constrained(self):
        with self.assertRaises(ConfigError):
            build_config({**BASE, "previewKnowledgeBase": "kb')/evil('"})


if __name__ == "__main__":
    unittest.main()
