import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf
from workflow import graph, EST


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.inputs = dict(directory=str(EST / "example"), output=tmp.name)

    def test_local(self):
        result = graph.invoke(self.inputs)
        changes = json.loads(Path(result["files"]["changes"]).read_text())
        self.assertEqual(changes["monthlySaving"], 70.08)
        with pymupdf.open(result["files"]["report"]) as pdf:
            text = " ".join(page.get_text() for page in pdf)
            self.assertIn("rollback", text)
            self.assertIn("$840.96", text)

    @patch("workflow.requests.post")
    def test_project(self, post):
        post.return_value.json.return_value = {"results":[{"id":"42","text":"Check peak traffic."}]}
        result = graph.invoke(dict(self.inputs, project="demo"))
        self.assertTrue(post.call_args.args[0].endswith("/api/v1/nlp/index/search/demo"))
        self.assertEqual(result["details"]["changes"][0]["references"][0]["text"], "Check peak traffic.")

    @patch("workflow.requests.post")
    def test_unchanged(self, post):
        result = graph.invoke(dict(self.inputs, resizes={}, project="demo"))
        post.assert_not_called()
        self.assertEqual(result["details"]["monthlySaving"], 0)
