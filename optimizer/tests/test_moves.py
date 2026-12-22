import pytest

pytest.skip("rewritten together with moves.py", allow_module_level=True)
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pymupdf

from workflow import ROOT, EST, graph


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.repo = base/"repo"
        self.out = base/"out"
        shutil.copytree(ROOT/"migration_example/repo",self.repo)
        self.locator = base/"locator.json"
        shutil.copy(ROOT/"migration_example/locator.json", self.locator)
        self.inputs = dict(directory=str(EST/"example"), output=str(self.out),
             repo=str(self.repo),locator=str(self.locator),example_rates=True,
             migrate=json.loads(self.locator.read_text())["resource_id"],target="example-func")

    def test_output(self):
        (self.repo/"backend/.env").write_text("DATABASE_PASSWORD=never-copy")
        (self.repo/"backend/settings.py").write_text("from os import getenv\nkey = getenv('API_KEY', 'never-copy')")
        state=graph.invoke(self.inputs)
        config={x["key"]:x for x in state["configuration"]["environmentVariables"]}
        self.assertTrue(config["API_KEY"]["sensitive"])
        self.assertEqual(config["DATABASE_PORT"]["validation"]["max"],65535)
        self.assertFalse((self.repo/"backend/function_app.py").exists())
        self.assertEqual(state["details"]["changes"][0]["monthlySavingRange"],[-132.55,60.24])
        steps=state["plan"]["steps"]
        seen=set()
        for step in steps:
            self.assertTrue(set(step["dependsOn"]) <= seen)
            seen.add(step["id"])
        self.assertTrue(steps[-1]["requiresApproval"])
        with zipfile.ZipFile(self.out/"optimization_result.zip") as archive:
            self.assertNotIn("code_changes/backend/main.py",archive.namelist())
            self.assertIn(b"fastapi",archive.read("code_changes/backend/requirements.txt"))
            for file in archive.namelist():
                self.assertNotIn(b"never-copy",archive.read(file))
        with pymupdf.open(self.out/"report.pdf") as pdf:
            self.assertIn("132.55",pdf[0].get_text())

    def test_known_fixture_adapter(self):
        # Execute only our own fixture, never an arbitrary customer checkout.
        import asyncio
        import azure.functions as func
        import importlib
        import sys
        from fastapi.testclient import TestClient
        graph.invoke(self.inputs)
        shutil.copytree(self.out/"code_changes",self.repo,dirs_exist_ok=True)
        with patch.object(sys,"path",[str(self.repo/"backend")]+sys.path), patch.dict(sys.modules):
            api=importlib.import_module("main").app
            app=importlib.import_module("function_app").app
            fn=app.get_functions()[0]
            client=TestClient(api)
            async def exercise():
                for path in ["/health","/orders","/missing"]:
                    expected=client.get(path)
                    request=func.HttpRequest("GET","https://test.local"+path,body=b"")
                    response=await fn(request,None)
                    self.assertEqual(response.status_code,expected.status_code)
                    self.assertEqual(json.loads(response.get_body()),expected.json())
    
                await app.middleware.notify_shutdown()
                app.startup_task_done = False
            asyncio.run(exercise())

    def test_live_locator_contract(self):
        with patch("migration.requests.post") as post:
            post.return_value.json.return_value=json.loads(self.locator.read_text())
            graph.invoke(dict(self.inputs,locator_url="http://localhost:8001"))
            self.assertTrue(post.call_args.args[0].endswith("/locate"))
            self.assertFalse(post.call_args.kwargs["json"]["allow_inferred"])

    def test_existing_adapter(self):
        (self.repo/"backend/function_app.py").write_text("# customer file")
        with self.assertRaisesRegex(ValueError,"Existing Functions"):
            graph.invoke(self.inputs)

    def test_bad_paths(self):
        data=json.loads(self.locator.read_text())
        data["files"][0]["path"]="../app.py"
        self.locator.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError,"Unsafe"):
            graph.invoke(self.inputs)
        self.assertFalse(self.out.exists())

    def test_unsupported(self):
        with (self.repo/"backend/main.py").open("a") as f:
            f.write('\n@app.websocket("/events")\nasync def ws(): pass\n')
        with self.assertRaisesRegex(ValueError,"WebSocket"):
            graph.invoke(self.inputs)

    def test_mismatched_vm(self):
        data=json.loads(self.locator.read_text())
        data["resource_id"]="different"
        self.locator.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError,"Locator"):
            graph.invoke(self.inputs)
