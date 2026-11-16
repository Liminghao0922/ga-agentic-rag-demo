import os
import tempfile
import unittest
from unittest.mock import patch

from src import mock_search
from src.web import app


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


if __name__ == "__main__":
    unittest.main()
