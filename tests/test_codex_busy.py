"""模型忙（at capacity）：换备用模型接着同一条对话再跑；两个都忙就过几分钟再接，不问 Claude 接手。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import tempfile
import unittest
from unittest import mock

from odo import codexapp, codexreply  # noqa: E402


class BusyFallbackTest(unittest.TestCase):
    def setUp(self):
        codexreply._model_cool.clear()
        codexreply._busy.update(until=0.0, since=None, told=False)

    def test_busy_resumes_same_thread_on_fallback_model(self):
        calls = []

        def fake(prompt, codex, env, cwd, thread_id=None, name=None, model=None, **kw):
            calls.append((prompt, thread_id, model))
            if len(calls) == 1:
                return codexapp.BUSY, "t1", "我会对照……\n（这一轮没跑完（failed）：Selected model is at capacity.）"
            return 0, thread_id, "结果：已回复"

        recorded = []
        with mock.patch.object(codexapp, "run_turn", side_effect=fake), \
             mock.patch.object(codexreply, "_run_record", side_effect=lambda *a: recorded.append(a)), \
             mock.patch.object(codexreply, "log"):
            code, thread, final = codexreply.run_codex("原提示", name="odo--回复--小禾")
        self.assertEqual((code, thread, final), (0, "t1", "结果：已回复"))
        self.assertEqual(calls[1][1], "t1")                 # 接着同一条对话
        self.assertEqual(calls[1][2], codexreply.FALLBACK_MODEL)
        self.assertEqual(calls[1][0], codexreply.BUSY_RESUME)  # 叫它别重发
        end_call = next(c for c in recorded if c and c[0] == "end")
        self.assertEqual(end_call[end_call.index("--model") + 1], codexreply.FALLBACK_MODEL)

    def test_multi_tier_fallback_cascades_in_order(self):
        self.assertEqual(codexreply.MODEL, "gpt-6.3-astra")
        self.assertEqual(codexreply.FALLBACK_MODELS, ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol"))
        calls = []

        def fake(prompt, codex, env, cwd, thread_id=None, name=None, model=None, **kw):
            calls.append((prompt, thread_id, model))
            if len(calls) <= 2:
                return codexapp.BUSY, "t1", "（这一轮没跑完（failed）：Selected model is at capacity.）"
            return 0, thread_id, "结果：已回复"

        recorded = []
        with mock.patch.object(codexapp, "run_turn", side_effect=fake), \
             mock.patch.object(codexreply, "_run_record", side_effect=lambda *a: recorded.append(a)), \
             mock.patch.object(codexreply, "log"):
            code, thread, final = codexreply.run_codex("原提示", name="odo--回复--小禾")
        self.assertEqual((code, thread, final), (0, "t1", "结果：已回复"))
        self.assertEqual([c[2] for c in calls], ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.2-astra"])
        end_call = next(c for c in recorded if c and c[0] == "end")
        self.assertEqual(end_call[end_call.index("--model") + 1], "gpt-6.2-astra")

    def test_light_agent_starts_on_sol_and_falls_back_to_astra_first(self):
        calls = []

        def fake(prompt, codex, env, cwd, thread_id=None, name=None, model=None, **kw):
            calls.append((prompt, thread_id, model))
            if len(calls) == 1:
                return codexapp.BUSY, "t2", "（这一轮没跑完（failed）：429）"
            return 0, thread_id, "结果：放行"

        recorded = []
        with mock.patch.object(codexapp, "run_turn", side_effect=fake), \
             mock.patch.object(codexreply, "_run_record", side_effect=lambda *a: recorded.append(a)), \
             mock.patch.object(codexreply, "log"):
            code, _, _ = codexreply.run_codex("复核提示", name="odo--复核--群A")
        self.assertEqual(code, 0)
        self.assertEqual([c[2] for c in calls], ["gpt-6.2-sol", "gpt-6.3-astra"])
        start_call = next(c for c in recorded if c and c[0] == "start")
        end_call = next(c for c in recorded if c and c[0] == "end")
        self.assertEqual(start_call[start_call.index("--model") + 1], "gpt-6.2-sol")
        self.assertEqual(end_call[end_call.index("--model") + 1], "gpt-6.3-astra")

    def test_all_models_busy_triggers_cooling(self):
        calls = []

        def fake(prompt, codex, env, cwd, thread_id=None, name=None, model=None, **kw):
            calls.append(model)
            return codexapp.BUSY, "t3", "（这一轮没跑完（failed）：429）"

        with mock.patch.object(codexapp, "run_turn", side_effect=fake), \
             mock.patch.object(codexreply, "_run_record"), \
             mock.patch.object(codexreply, "busy_hit") as bh, \
             mock.patch.object(codexreply, "log"):
            code, _, _ = codexreply.run_codex("原提示", name="odo--回复--小禾")
        self.assertEqual(code, codexapp.BUSY)
        self.assertEqual(calls, ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol"])
        self.assertEqual(bh.call_count, 1)

    def test_single_model_cooldown_skips_directly_to_fallback(self):
        """12-02：主模型撞 429 切 sol 后进入 6 分钟冷却，冷却期内下一轮直接走 sol，不再先撞 60 秒 429。"""
        calls = []

        def fake(prompt, codex, env, cwd, thread_id=None, name=None, model=None, **kw):
            calls.append(model)
            if len(calls) == 1:
                return codexapp.BUSY, "t1", "（这一轮没跑完：模型忙，重试 60 秒还没恢复：429）"
            return 0, thread_id or "t2", "结果：已回复"

        with mock.patch.object(codexapp, "run_turn", side_effect=fake), \
             mock.patch.object(codexreply, "_run_record"), \
             mock.patch.object(codexreply, "log"):
            code1, _, _ = codexreply.run_codex("一", name="odo--回复--小禾")
            self.assertTrue(codexreply.model_cooling("gpt-6.3-astra"))
            self.assertFalse(codexreply.model_cooling("gpt-6.2-sol"))
            code2, _, _ = codexreply.run_codex("二", name="odo--回复--小禾")
        self.assertEqual((code1, code2), (0, 0))
        self.assertEqual(calls, ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.2-sol"])

    def test_allow_fallback_false_keeps_requested_model(self):
        """tone-check 指定 --model 时不自动切备用，免得把别的模型草稿算到待测模型头上。"""
        codexreply.model_busy_hit("gpt-6.2-sol", secs=300)
        calls = []

        def fake(prompt, codex, env, cwd, thread_id=None, name=None, model=None, **kw):
            calls.append(model)
            return codexapp.BUSY, "t1", "429"

        with mock.patch.object(codexapp, "run_turn", side_effect=fake), \
             mock.patch.object(codexreply, "busy_hit"), \
             mock.patch.object(codexreply, "log"):
            code, _, _ = codexreply._run_codex("p", dry=True, model="gpt-6.2-sol", allow_fallback=False)
        self.assertEqual(code, codexapp.BUSY)
        self.assertEqual(calls, ["gpt-6.2-sol"])

    def test_context_window_passthrough_optional(self):
        seen = []

        class FakeConn:
            kind = "proc"

            def request(self, method, params=None, deadline=None, on_event=None):
                seen.append((method, params))
                if method == "thread/start":
                    return {"thread": {"id": "th_ctx"}}
                if method == "turn/start" and on_event:
                    on_event({"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "ok"}}})
                    on_event({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
                return {}

            def send(self, obj):
                pass

            def close(self):
                pass

        with mock.patch.object(codexapp, "connect", return_value=FakeConn()):
            codexapp.run_turn("p", "codex", {}, ".", model="gpt-6.2-astra", effort="high")
            codexapp.run_turn("p", "codex", {}, ".", model="gpt-6.2-astra", effort="high",
                              context_window=500000, auto_compact_token_limit=450000)
        starts = [p for m, p in seen if m == "thread/start"]
        self.assertNotIn("model_context_window", starts[0].get("config", {}))
        self.assertEqual(starts[1]["config"]["model_context_window"], 500000)
        self.assertEqual(starts[1]["config"]["model_auto_compact_token_limit"], 450000)

    def test_other_errors_not_retried(self):
        with mock.patch.object(codexapp, "run_turn", return_value=(1, "t1", "别的错")) as rt:
            self.assertEqual(codexreply.run_codex("p")[0], 1)
        self.assertEqual(rt.call_count, 1)

    def test_both_busy_retries_later_then_tells_owner(self):
        d = tempfile.mkdtemp()
        item = {"chat_id": "oc_x", "last_message_id": "om_1", "name": "小禾", "reason": "crm", "last_at": "11-26 15:51:21"}
        told = []
        with mock.patch.object(codexreply, "DATA", d), \
             mock.patch.object(codexreply, "odo", return_value=mock.Mock(returncode=0, stderr="")), \
             mock.patch.object(codexreply, "run_codex", return_value=(codexapp.BUSY, "t1", "（at capacity）")), \
             mock.patch.object(codexreply, "build_prompt", return_value="p"), \
             mock.patch.object(codexreply, "record"), mock.patch.object(codexreply, "log"), \
             mock.patch.object(codexreply, "commit_notes"), \
             mock.patch.object(codexreply, "tell_owner", side_effect=lambda t, **k: told.append(t)):
            for _ in codexreply.BUSY_RETRY_MIN:
                codexreply.handle(item)
                st = codexreply.load_state()
                self.assertNotIn("om_1", st["handled"])
                self.assertIn("om_1", st["retry"])
                self.assertEqual(told, [])
            codexreply.handle(item)
            st = codexreply.load_state()
        self.assertIn("om_1", st["handled"])
        self.assertNotIn("om_1", st["retry"])
        self.assertEqual(len(told), 1)
        self.assertNotIn("Claude", told[0])

    def test_private_chat_failure_retries_once_then_tells_owner(self):
        """Codex 令牌刷新那一下报「model not supported」，私聊原来直接算处理过、不再接。"""
        d = tempfile.mkdtemp()
        item = {"chat_id": "oc_y", "last_message_id": "om_2", "name": "阿澄", "reason": "crm", "last_at": "12-09 16:51:00"}
        told = []
        with mock.patch.object(codexreply, "DATA", d), \
             mock.patch.object(codexreply, "odo", return_value=mock.Mock(returncode=0, stderr="")), \
             mock.patch.object(codexreply, "run_codex", return_value=(1, "t1", "（这一轮没跑完（failed）：model is not supported）")), \
             mock.patch.object(codexreply, "build_prompt", return_value="p"), \
             mock.patch.object(codexreply, "fetch_images", return_value=([], [])), \
             mock.patch.object(codexreply, "record"), mock.patch.object(codexreply, "log"), \
             mock.patch.object(codexreply, "commit_notes"), \
             mock.patch.object(codexreply, "tell_owner", side_effect=lambda t, **k: told.append(t)):
            codexreply.handle(item)
            st = codexreply.load_state()
            self.assertNotIn("om_2", st["handled"])
            self.assertIn("om_2", st["retry"])
            self.assertEqual(told, [])
            codexreply.handle(item)
            st = codexreply.load_state()
        self.assertIn("om_2", st["handled"])
        self.assertEqual(len(told), 1)


if __name__ == "__main__":
    unittest.main()


class RetryStallTest(unittest.TestCase):
    """模型满载时 Codex 发 error(willRetry, 429) 然后自己退避重试好几分钟，原来干等满 15 分钟被掐（124）。
    报了「忙、会重试」之后 RETRY_GRACE 秒还没恢复干活，就停掉按模型忙（BUSY）处理，好换备用模型。"""

    def _conn(self, queue_msgs, sent):
        import time as _t

        class FakeConn:
            kind = "proc"

            def request(self, method, params=None, deadline=None, on_event=None):
                if method == "thread/start":
                    return {"thread": {"id": "th1"}}
                if method == "turn/start":
                    return {"turn": {"id": "tu1"}}
                return {}

            def get(self, deadline):
                if queue_msgs:
                    return queue_msgs.pop(0)
                if deadline - _t.time() > 5:
                    raise AssertionError("应该按 RETRY_GRACE 提前放弃，而不是等到总时限")
                raise TimeoutError

            def handle(self, msg, on_event):
                on_event(msg)

            def send(self, obj):
                sent.append(obj)

            def close(self):
                pass

        return FakeConn()

    RETRY = {"method": "error", "params": {"error": {"message": "Reconnecting... 1/5",
             "additionalDetails": "exceeded retry limit, last status: 429 Too Many Requests"}, "willRetry": True}}

    def test_busy_retry_without_progress_gives_up_as_busy(self):
        sent = []
        with mock.patch.object(codexapp, "connect", return_value=self._conn([self.RETRY], sent)), \
                mock.patch.object(codexapp, "RETRY_GRACE", 0):
            code, tid, final = codexapp.run_turn("p", "codex", {}, ".", timeout=900)
        self.assertEqual(code, codexapp.BUSY)
        self.assertEqual(tid, "th1")
        self.assertIn("429", final)
        self.assertEqual(sent[-1]["method"], "turn/interrupt")  # 停掉，别让它在后台接着重试
        self.assertEqual(sent[-1]["params"], {"threadId": "th1", "turnId": "tu1"})

    def test_recovers_after_retry_keeps_running(self):
        msgs = [self.RETRY,
                {"method": "item/reasoning/summaryTextDelta", "params": {}},
                {"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "好了"}}},
                {"method": "turn/completed", "params": {"turn": {"status": "completed"}}}]
        with mock.patch.object(codexapp, "connect", return_value=self._conn(msgs, [])), \
                mock.patch.object(codexapp, "RETRY_GRACE", 0):
            self.assertEqual(codexapp.run_turn("p", "codex", {}, ".", timeout=900), (0, "th1", "好了"))

    def test_non_busy_retry_not_treated_as_busy(self):
        other = {"method": "error", "params": {"error": {"message": "Reconnecting... 1/5", "additionalDetails": "stream reset"},
                                               "willRetry": True}}
        msgs = [other, {"method": "turn/completed", "params": {"turn": {"status": "completed"}}}]
        with mock.patch.object(codexapp, "connect", return_value=self._conn(msgs, [])), \
                mock.patch.object(codexapp, "RETRY_GRACE", 0):
            self.assertEqual(codexapp.run_turn("p", "codex", {}, ".", timeout=900)[0], 0)


class ProxyUnreachableIsBusyTest(unittest.TestCase):
    """12-03 本机模型代理挂了：502 ECONNREFUSED 也按模型忙算，过几分钟接着同一条对话再跑"""
    def test_proxy_errors_match(self):
        msg = ("unexpected status 502 Bad Gateway: Provider unreachable: ECONNREFUSED: Unable to connect. "
               "Is the computer able to access the url?, url: http://127.0.0.1:10100/v1/responses")
        self.assertTrue(codexapp.BUSY_RE.search(msg))

    def test_ordinary_failure_not_busy(self):
        self.assertIsNone(codexapp.BUSY_RE.search("command failed: odo todo show 6 exited 1"))
