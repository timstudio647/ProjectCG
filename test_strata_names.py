"""Offline regression tests for both joint chat modes."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from logs.strata_fast import FastClient, Console, turn
from logs.strata_lifecycle import ModelRuntime, MODEL
from logs.strata_names import FUNCTION, NameConsole, consume


def stream(deltas, finish="stop", done=True, tokens=100):
    events = [{"choices":[{"delta": d}]} for d in deltas]
    events.extend([{"choices":[{"delta":{}, "finish_reason":finish}]},
                   {"choices":[], "usage":{"prompt_tokens":tokens, "completion_tokens":10}}])
    lines = ["data: "+json.dumps(e)+"\n" for e in events]
    if done:
        lines.append("data: [DONE]\n")
    return io.BytesIO("".join(lines).encode())


def plain(text, **kw):
    return stream([{"content":text}], **kw)


def structured(reply="好呀", name=None, **kw):
    return plain(json.dumps(dict(reply=reply, preferred_name=name)), **kw)


def tool(name="橘子", reply="好呀", fn=FUNCTION, prefix="", **kw):
    args = json.dumps(dict(name=name, reply=reply), ensure_ascii=False)
    chunks = [{"content":prefix}] if prefix else []
    for n, part in enumerate([args[:5], args[5:11], args[11:]]):
        chunks.append({"tool_calls":[{"index":0, "function":{
            "name":fn if n==0 else "", "arguments":part}}]})
    return stream(chunks, "tool_calls", **kw)


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"mem"/"memory.json"
        self.log = io.StringIO()
        ctx = redirect_stdout(self.log)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__,None,None,None)
        self.client = Mock(spec=FastClient)
        self.client.model = MODEL
        self.client.context = 32000
        self.client._json.return_value = {"count":100}
        self.runtime = ModelRuntime(lambda:self.client)
        self.runtime.inspect = Mock(return_value=("loaded",32000))

    def console(self, mode, temp=False):
        return NameConsole(self.runtime,self.path,mode,temp)

    def send(self, con, data, user="请叫我橘子"):
        self.client._open.return_value = data
        con.execute(user)

    def test_keyword_default_and_shared_snapshot(self):
        self.assertIs(Console(self.runtime,self.path).send,turn)
        self.send(self.console("tool"),tool())
        other = self.console("structured")
        self.assertEqual("橘子",other.memory._preferred_name)
        self.send(other,structured("好的","小T"),"以后改叫小T")
        saved = Console(self.runtime,self.path).memory
        self.assertEqual("小T",saved._preferred_name)
        self.assertEqual(["好呀","好的"],[a for _,a,_ in saved._history])
        self.assertNotIn(FUNCTION,saved.system_prompt)

    def test_no_extra_model_request_and_count_matches(self):
        for mode, data in [("tool",tool()),("structured",structured(name="橘子"))]:
            self.client.reset_mock()
            con=self.console(mode, True)
            self.send(con,data)
            self.client._open.assert_called_once()
            self.client._json.assert_called_once()
            calc = self.client._json.call_args.args[1]
            req = self.client._open.call_args.args[1]
            self.assertEqual(calc["messages"],req["messages"])
            self.assertEqual(calc["messages"][0]["content"].splitlines()[0],
                             con.memory._persona.splitlines()[0])
            for k in ("tool_choice","tools","response_format"):
                self.assertEqual(calc.get(k),req.get(k))
            self.assertEqual("tool"==mode,"tools" in req)
            self.assertEqual("structured"==mode,"response_format" in req)

    def test_temporary_isolation(self):
        for mode, data in [("tool",tool()),("structured",structured(name="橘子"))]:
            con=self.console(mode)
            con.execute("temp")
            self.send(con,data)
            self.assertEqual("橘子",con.memory._preferred_name)
            con.execute("temp new")
            self.assertIsNone(con.memory._preferred_name)
            con.execute("dream 1")
            con.execute("back")
        self.assertFalse(self.path.parent.exists())

    def test_preserve_name_on_no_change(self):
        con=self.console("tool",True)
        self.send(con,tool())
        self.send(con,plain("喵喵喵"),"今天吃啥")
        self.assertEqual(con.memory._preferred_name,"橘子")
        con=self.console("structured",True)
        self.send(con,structured(name="橘子"))
        self.send(con,structured(),"今天吃啥")
        self.assertEqual(con.memory._preferred_name,"橘子")

    def test_mixed_output_only_shows_one_reply(self):
        con=self.console("tool",True)
        self.send(con,tool(prefix="The user wants to change a name."))
        self.assertNotIn("The user",self.log.getvalue())
        self.assertEqual(self.log.getvalue().count("好呀"),1)
        self.assertNotIn(FUNCTION,self.log.getvalue())

    def test_malformed_responses_leave_memory_untouched(self):
        for mode,data in [
            ("tool",tool(fn="update_system_prompt")),("tool",tool(done=False)),
            ("tool",tool(name="X\nY")),("tool",plain("文字",finish="length")),
            ("structured",plain('{"reply":"hi","preferred_name":null,"x":5}')),
            ("structured",plain('{"reply":"hi","preferred_name":null,"reply":"ok"}')),
            ("structured",plain("not json")),("structured",structured(name=5)),
            ("structured",structured(done=False)),("structured",structured(reply="")),
            ("structured",stream([{"tool_calls":[{}]}],"tool_calls"))]:
            con=self.console(mode,True)
            with self.assertRaises(RuntimeError):
                self.send(con,data)
            self.assertEqual(len(con.memory._history),0)
            self.assertIsNone(con.memory._preferred_name)

    def test_two_tools_and_stream_error(self):
        for data in (stream([{"tool_calls":[{"index":0},{"index":1}]}],"tool_calls"),
                     io.BytesIO(b'data: {"error":{"type":"structured_output_failed"}}\n')):
            with self.assertRaises(ValueError):
                consume(data,"tool",lambda s:None)

    def test_structured_retry_once_and_plain_history(self):
        con=self.console("structured",True)
        self.send(con,structured("Hello","橘子"))
        self.client._open.reset_mock()
        self.client._open.side_effect=[plain("not json"),structured("Hi")]
        con.execute("继续")
        self.assertEqual([c.args[1]["temperature"] for c in self.client._open.call_args_list],[.7,0])
        history=self.client._open.call_args.args[1]["messages"]
        self.assertEqual(history,self.client._json.call_args.args[1]["messages"])
        self.assertEqual(json.loads(history[2]["content"]),{"reply":"Hello","preferred_name":None})
        self.assertEqual([a for _,a,_ in con.memory._history],["Hello","Hi"])
        self.assertEqual(con.memory._preferred_name,"橘子")

    def test_no_retry_flag(self):
        con=NameConsole(self.runtime,self.path,"structured",True,retry=False)
        with self.assertRaises(RuntimeError):
            self.send(con,plain("invalid"))
        self.client._open.assert_called_once()

    def test_no_unsupported_name_and_history_evidence(self):
        con=self.console("structured",True)
        self.send(con,structured(name="影子"),"在考虑叫橘子")
        self.assertIsNone(con.memory._preferred_name)
        self.send(con,structured(name="橘子"),"决定了，就用刚才那个")
        self.assertEqual(con.memory._preferred_name,"橘子")

    def test_budget_mismatch_prevents_eviction(self):
        con=self.console("tool",True)
        self.send(con,plain("hi"),"hello")
        self.client._json.side_effect=[{"count":40000},{"count":100},{"count":100}]
        with self.assertRaises(RuntimeError):
            self.send(con,tool(tokens=101))
        self.assertEqual(con.memory._history[0][0],"hello")
        self.assertIsNone(con.memory._preferred_name)

    def test_failed_save_is_not_applied_in_ram(self):
        con=self.console("structured")
        mem=con.memory
        with patch.object(mem,"save",side_effect=OSError("busy")),self.assertRaises(OSError):
            self.send(con,structured(name="橘子"))
        self.assertIsNone(mem._preferred_name)
        self.assertFalse(mem._history)


if __name__ == "__main__":
    unittest.main()
