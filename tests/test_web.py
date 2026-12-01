import os
import tempfile
import unittest
from unittest.mock import patch

from src import mock_search
from src.web import _exclusion_check, _retrieval_check, app


class WebLayoutTests(unittest.TestCase):
    def test_home_page_loads_the_bundled_template(self):
        with app.test_client() as client:
            response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Agentic RAG Debug Console", response.data)

    def test_mock_comparison_works_outside_the_repository_directory(self):
        original_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                with patch.object(mock_search, "_CACHE", None), app.test_client() as client:
                    response = client.post("/api/compare", json={
                        "query": "Collect AI information excluding Contoso",
                        "leftMode": "gaApp",
                        "rightMode": "gaApp",
                        "config": {
                            "knowledgeBase": "kb",
                            "knowledgeSource": "ks",
                            "plannerMode": "rule",
                            "mockSearch": True,
                        },
                    })
            finally:
                os.chdir(original_directory)
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        for side in ("left", "right"):
            self.assertTrue(result[side]["references"])
            self.assertNotIn("Contoso", result[side]["publishers"])

    def test_service_comparison_defaults_and_explicit_evaluation(self):
        reference = {"docKey": "doc-1", "sourceData": {"publisher": "Contoso"}}
        trace = {"references": [reference], "planning": {"exclusions": []},
                 "publishers": {"Contoso": 1}}
        with patch("src.web.run_mode", return_value=trace) as run, app.test_client() as client:
            response = client.post("/api/compare", json={
                "query": "Contoso以外のAI情報を集めて",
                "config": {"mockSearch": True, "knowledgeBase": "kb",
                           "knowledgeSource": "ks", "expectedExcludedPublishers": ["Contoso"]},
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c.args[0] for c in run.call_args_list], ["previewOnly", "previewService"])
        diff = response.get_json()["diff"]
        self.assertEqual(diff["exclusionCheckLeft"]["status"], "fail")
        self.assertEqual(diff["exclusionCheckRight"]["violations"],
                         [{"docKey": "doc-1", "publisher": "Contoso"}])


class ExclusionCheckTests(unittest.TestCase):
    def test_empty_or_missing_metadata_is_not_a_pass(self):
        for references in ([], [{"docKey": "x"}], [{"sourceData": {"publisher": ""}}]):
            with self.subTest(references=references):
                self.assertEqual(_exclusion_check(references, ["Contoso"])["status"], "inconclusive")

    def test_known_violation_fails_even_with_unknown_metadata(self):
        references = [{"sourceData": {"publisher": "Contoso"}}, {"docKey": "unknown"}]
        check = _exclusion_check(references, ["Contoso"])
        self.assertEqual(check["status"], "fail")
        self.assertEqual(check["unknownPublisherCount"], 1)

    def test_nonexcluded_known_publisher_passes_only_the_metadata_check(self):
        check = _exclusion_check([{"sourceData": {"publisher": "Fabrikam"}}], ["Contoso"])
        self.assertEqual(check["status"], "pass")
        self.assertIn("not answer text", check["scope"])
        self.assertEqual(_exclusion_check([], [])["status"], "not_requested")


class RetrievalReadinessTests(unittest.TestCase):
    def trace(self, searches, references, activity=None):
        return {
            "planning": {"rounds": [{"searches": searches}], "exclusions": []},
            "references": references, "publishers": {},
            "activity": activity or [], "answer": {"text": "Please clarify your request."},
        }

    def test_clarification_without_search_is_not_comparable_even_with_answer_or_references(self):
        for references in ([], [{"docKey": "unverified"}]):
            check = _retrieval_check(self.trace([], references))
            self.assertEqual(check["status"], "not_searched")
            self.assertEqual(check["queryCount"], 0)

    def test_search_without_returned_documents_is_not_padded_or_marked_ready(self):
        check = _retrieval_check(self.trace([{"search": "AI", "count": 10}], []))
        self.assertEqual(check["status"], "no_references")
        self.assertEqual(check["referenceCount"], 0)

    def test_source_or_model_errors_are_not_a_successful_comparison(self):
        for searches, activity in (
            ([{"search": "AI", "error": {"message": "source failed"}}], []),
            ([{"search": "AI"}], [{"type": "modelAnswerSynthesis", "error": "failed"}]),
        ):
            check = _retrieval_check(self.trace(searches, [{"docKey": "x"}], activity))
            self.assertEqual(check["status"], "retrieval_error")

    def test_completed_search_with_documents_is_ready_despite_nonfatal_warning(self):
        check = _retrieval_check(self.trace(
            [{"search": "AI", "warning": "some documents pruned"}], [{"docKey": "x"}]
        ))
        self.assertEqual(check["status"], "ready")
        self.assertEqual(check["queryCount"], 1)

    def test_comparison_preserves_both_traces_and_does_not_retry_until_success(self):
        complete = self.trace([{"search": "AI"}], [{"docKey": "x"}])
        skipped = self.trace([], [])
        with (
            patch("src.web.run_mode", side_effect=[complete, skipped]) as run,
            app.test_client() as client,
        ):
            response = client.post("/api/compare", json={
                "query": "AI",
                "config": {"mockSearch": True, "knowledgeBase": "kb", "knowledgeSource": "ks"},
            })
        result = response.get_json()
        self.assertFalse(result["comparison"]["ready"])
        self.assertEqual(result["comparison"]["left"]["status"], "ready")
        self.assertEqual(result["comparison"]["right"]["status"], "not_searched")
        self.assertEqual(result["right"]["answer"]["text"], "Please clarify your request.")
        self.assertEqual(run.call_count, 2)

    def test_comparison_is_ready_only_when_both_sides_have_searches_and_documents(self):
        complete = self.trace([{"search": "AI"}], [{"docKey": "x"}])
        with patch("src.web.run_mode", return_value=complete), app.test_client() as client:
            response = client.post("/api/compare", json={
                "query": "AI",
                "config": {"mockSearch": True, "knowledgeBase": "kb", "knowledgeSource": "ks"},
            })
        self.assertTrue(response.get_json()["comparison"]["ready"])


if __name__ == "__main__":
    unittest.main()
