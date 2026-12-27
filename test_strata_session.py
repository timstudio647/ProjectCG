"""Offline tests. No real memory or Strata instance is used."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from time import perf_counter
from urllib.error import HTTPError

from logs.strata_fast import Console, TemporaryMemory, FastClient
from logs.strata_lifecycle import ModelRuntime, MODEL


class FakeClient:
    model = MODEL
    context = 32000
    always_name = False

    def __init__(self):
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kw):
        message = SimpleNamespace(content='{"preferred_name":"Blue"}')
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason='stop')])

    def structured_count(self, schema):
        return self.count

    def count(self, messages):
        return len(messages)

    def generate(self, messages, max_tokens):
        self.actual = len(messages)
        self.first_text_at = perf_counter()
        return "OK"


class SessionTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        out = redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.path = Path(d.name) / "primary" / "memory.json"
        self.rt = ModelRuntime(FakeClient)
        self.rt.inspect = Mock(return_value=("loaded", 32000))
        self.con = Console(self.rt, self.path)
        self.run_cmd = self.con.execute

    def test_temp_isolation_and_return(self):
        self.run_cmd("first")
        main = self.con.memory
        main._preferred_name = "Original"
        main.save(self.path)
        def snapshot():
            return {f.name: f.read_bytes() for f in self.path.parent.iterdir()}
        before = snapshot()
        self.run_cmd("/temp")
        self.assertNotIn("Original", self.con.memory.system_prompt)
        self.assertEqual(1, len(self.con.memory.chat_messages()))
        self.run_cmd("call me Blue")
        self.assertIn("Blue", self.con.memory.system_prompt)
        self.run_cmd("temp")
        self.assertEqual(1, len(self.con.memory._history))
        self.run_cmd("temp new")
        self.assertNotIn("Blue", self.con.memory.system_prompt)
        self.run_cmd("temp off")
        self.assertIs(main, self.con.memory)
        self.assertIn("Original", main.system_prompt)
        self.assertEqual(before, snapshot())
        self.assertEqual(1, len(main._history))

    def test_no_disk_or_load_for_debug_commands(self):
        c = Console(self.rt, self.path, True)
        for cmd in ("context", "sys", "dream 1", "temp new", "/unknown", "help"):
            c.execute(cmd)
        self.rt.inspect.assert_not_called()
        c.execute("hello")
        c.execute("back")
        self.assertFalse(c.execute("quit"))
        self.assertFalse(self.path.parent.exists())

    def test_temp_budget(self):
        self.run_cmd("temp")
        self.run_cmd("alpha")
        self.run_cmd("beta")
        m = self.con.memory
        self.assertIsInstance(m, TemporaryMemory)
        before = m.chat_messages()
        m.archive_oldest(1)
        self.assertEqual([before[0], *before[3:]], m.chat_messages())
        self.assertIsNone(m._archive_path)
        with self.assertRaises(ValueError):
            m.save(self.path)

    def test_eject_keeps_active_chat_and_message_reloads(self):
        self.run_cmd("temp")
        self.run_cmd("hello")
        active = self.con.memory
        self.rt.inspect.side_effect = [('loaded',32000), ('unloaded',32000),
                                       ('unloaded',32000), ('loaded',32000)]
        self.rt._control = Mock(side_effect=["unloaded", "loaded"])
        self.assertTrue(self.run_cmd("eject"))
        self.assertIsNone(self.rt.client)
        self.run_cmd("call me Blue")
        self.assertIs(self.con.memory, active)
        self.assertEqual(2, len(active._history))
        self.assertIn("Blue", active.system_prompt)
        self.assertEqual([c.args[0] for c in self.rt._control.call_args_list], ["/unload","/load"])

    def test_eject_offline_or_unloaded_never_starts(self):
        self.rt._start = Mock()
        self.rt._control = Mock()
        for state in ("offline", "unloaded"):
            self.rt.inspect.return_value = (state, None)
            self.assertEqual(self.rt.eject(), state)
        self.rt._start.assert_not_called()
        self.rt._control.assert_not_called()

    def test_busy_preserves_client(self):
        client = self.rt.ensure()
        self.rt.http.open = Mock(side_effect=HTTPError("local",409,"busy",{},io.BytesIO()))
        with self.assertRaisesRegex(RuntimeError, "busy"):
            self.rt.eject()
        self.assertIs(self.rt.client, client)

    def test_unexpected_model_rejected(self):
        runtime = ModelRuntime(FastClient)
        runtime._request = Mock(return_value={"data":[{"id":"other"}]})
        with self.assertRaisesRegex(RuntimeError, "Unexpected model"):
            runtime.eject()
        runtime._request.assert_called_once_with("/v1/models")

    def test_cold_start_bound_to_parent(self):
        rt = self.rt
        rt.inspect.side_effect = [("offline",None), ("loaded",32000)]
        folder = self.path.parent / "Strata" / "launch"
        folder.mkdir(parents=True)
        (folder / (rt.profile + ".json")).write_text(json.dumps(
            dict(host="127.0.0.1",port=8080,model_name=MODEL)),encoding="utf-8")
        with patch.dict(os.environ,LOCALAPPDATA=str(self.path.parent)), \
                patch("shutil.which",return_value="strata.cmd"), \
                patch("subprocess.run",return_value=SimpleNamespace(returncode=0)) as proc:
            rt.ensure()
            cmd = proc.call_args.args[0]
            self.assertEqual(cmd[cmd.index("--die-with-pid")+1], str(os.getpid()))
            self.assertIn("launch-"+rt.profile, cmd)


if __name__ == "__main__":
    unittest.main()
