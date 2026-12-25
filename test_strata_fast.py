import unittest
import tempfile
import json
from datetime import datetime,timedelta,timezone
from pathlib import Path
from logs.strata_fast import StableMemory,FastClient,NAME_HINT,NAME_UPDATE_FORMAT,DREAM_RESPONSE_FORMAT
class Test(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path=Path(t.name)/"memory.json"
        self.now=datetime(2026,12,24,tzinfo=timezone.utc)
        self.mem=self.load()
    def load(self):
        m=StableMemory("persona",None,"model")
        m.load(self.path)
        return m
    def test_prefix(self):
        m=self.mem
        for n in range(4):
            now=self.now+timedelta(seconds=10*n)
            sent=m.chat_messages("这是一句中文",now=now)
            m.record_turn("这是一句中文","回答",recorded_at=now)
            self.assertEqual(m.chat_messages()[:-1], sent)
        before=m.chat_messages()
        m.archive_oldest(1)
        m.save(self.path)
        self.assertEqual([before[0],*before[3:]], self.load().chat_messages())
        self.assertNotIn("收到时间",self.path.read_text(encoding="utf-8"))
    def test_budget(self):
        m=self.mem
        for i in range(100):
            m.record_turn(str(i),"hello",recorded_at=self.now)
        counts=[]
        def count(x):
            counts.append(len(x))
            return len(x)
        out,size,n=m.fit_chat("test",count,100)
        self.assertEqual((size,n),(100,51))
        self.assertLessEqual(len(counts),11)
        self.assertEqual(out[1]["content"].splitlines()[-1],"51")
        self.assertEqual(len(m._history),100)
        with self.assertRaises(ValueError):
            m.fit_chat("test",count,1)
    def test_counter(self):
        c=FastClient.__new__(FastClient)
        c.context=128000
        c.model="q"
        def fake(url,body):
            self.assertEqual(url,"/tokenize")
            self.assertEqual(body["reasoning_effort"],"none")
            self.assertEqual(body.get("response_format"),schema)
            return {"count":100}
        c._json=fake
        for schema in [None,NAME_UPDATE_FORMAT,DREAM_RESPONSE_FORMAT]:
            self.assertEqual(c.count(self.mem.chat_messages("test"),schema),100)
        c._json=lambda *a: {"count":False}
        with self.assertRaises(RuntimeError):
            c.count([])
    def test_name(self):
        for text in ["我叫Tim，但以后喊我小T","以后叫我小T吧","call me Tom"]:
            self.assertTrue(NAME_HINT.search(text))
        self.assertFalse(NAME_HINT.search("早，吃饭了吗"))
if __name__=="__main__":
    unittest.main()
