"""热对话：一条 Codex 对话先热身，之后每题接在热身后面跑，跑完退回热身那一步。

只给语气考题（tonecheck.py）用，代回不走这里。考题原来每题新开一条对话，开场 4.4 万 token 平均只有 6 千命中缓存，占考题花费的 78%。
实测（Codex 0.180）：只有「同一条对话、接着上一次完整请求往后加」才命中；新开、分叉（thread/fork）、没热过身只回退的，都只命中约 1 万。

    w = Warm(codex, env, cwd, model=…, effort=…, developer=…)
    code, final, items = w.ask(提示, 180)     # items：这一题跑过的命令（commandExecution），给 tonecheck 看它读了哪些文件
    w.close()

每题之间互相看不见：跑完马上退回，再数一遍对话里剩几轮，对不上这条就不再用（alive 变 False）。
"""
import json
import time

from . import codexapp

HELLO = "先热个身：后面会给你一道道互不相关的题，这一句不用办任何事，不读文件、不跑命令，只回「好」。"
# 热两轮：插件比第一轮晚一拍加载完，第二轮会把整份技能清单重发一次（约 4 千 token），让它也进缓存，不落在每道题上
HELLOS = 2


class WarmError(RuntimeError):
    def __init__(self, msg, code=1):
        super().__init__(msg)
        self.code = code    # codexapp.BUSY：模型忙、限流，过会儿再开就行


class Warm:
    def __init__(self, codex, env, cwd, model=None, effort=None, developer=None, name=None, sandbox="read-only",
                 hellos=HELLOS, timeout=180):
        self.alive, self.hellos, self.effort, self.thread = True, hellos, effort, None
        self.conn = codexapp.connect(codex, env, cwd)
        deadline = time.time() + timeout
        try:
            self.conn.request("initialize", {"clientInfo": codexapp.CLIENT, "capabilities": {"experimentalApi": True}}, deadline)  # thread/revert 要开这个
            self.conn.send({"method": "initialized"})
            config = {}
            keep = {k: env[k] for k in ("ODO_OWNER", "ODO_DRY_RUN", "ODO_AGENT") if env.get(k)}
            if keep:
                config["shell_environment_policy"] = {"set": keep}
            if effort:
                config["model_reasoning_effort"] = effort
            start = {"cwd": cwd, "approvalPolicy": "never", "sandbox": sandbox, "config": config,
                     "model": model, "developerInstructions": developer, "serviceTier": codexapp.SERVICE_TIER}
            res = self.conn.request("thread/start", {k: v for k, v in start.items() if v}, deadline)
            self.thread = res["thread"]["id"]
            if name:
                self.conn.request("thread/name/set", {"threadId": self.thread, "name": name}, deadline)
            for _ in range(hellos):
                code, final, _items, _turn = self._turn(HELLO, deadline)
                if code:
                    raise WarmError(f"热身没成（{code}）：{final}", code)
        except Exception:
            self.close()
            raise

    def _turn(self, prompt, deadline):
        """跑一轮，返回 (退出码, 最后一条回复, 跑过的命令, turn id)。退出码跟 codexapp.run_turn 一样"""
        st = {"status": None, "error": None, "final": "", "retry": None}
        items = []

        def on_event(msg):
            m, p = msg.get("method"), msg.get("params") or {}
            item = p.get("item") or {}
            if m in codexapp.PROGRESS or (m in ("item/started", "item/completed") and item.get("type") != "userMessage"):
                st["retry"] = None
            if m == "item/completed":
                if item.get("type") == "agentMessage" and item.get("text"):
                    st["final"] = item["text"]
                elif item.get("type") == "commandExecution":
                    items.append(item)
            elif m == "turn/completed":
                t = p.get("turn") or {}
                st["status"], st["error"] = t.get("status") or "completed", t.get("error") or st["error"]
            elif m == "error":
                st["error"] = p.get("error") or p
                if p.get("willRetry") and codexapp.BUSY_RE.search(json.dumps(p.get("error"), ensure_ascii=False)):
                    st["retry"] = st["retry"] or time.time()

        turn = {"threadId": self.thread, "input": [{"type": "text", "text": prompt}]}
        if self.effort:
            turn["effort"] = self.effort
        started = self.conn.request("turn/start", turn, deadline, on_event)
        tid = (started.get("turn") or {}).get("id")
        while st["status"] is None:
            give_up = st["retry"] + codexapp.RETRY_GRACE if st["retry"] else deadline
            try:
                msg = self.conn.get(min(deadline, give_up))
            except TimeoutError:
                if time.time() < deadline and (st["retry"] is None or time.time() < st["retry"] + codexapp.RETRY_GRACE):
                    continue    # 刚好恢复了
                return (codexapp.BUSY if time.time() < deadline else 124), st["final"], items, tid
            self.conn.handle(msg, on_event)
        if st["status"] != "completed":
            err = json.dumps(st["error"], ensure_ascii=False) if st["error"] else st["status"]
            return (codexapp.BUSY if codexapp.BUSY_RE.search(err) else 1), err, items, tid
        return 0, st["final"], items, tid

    def ask(self, prompt, timeout):
        """跑一题再退回去。没跑成的这条对话不再用（可能还在后台跑着）；跑成了但没退干净的，答案照用、对话不再用"""
        if not self.alive:
            raise WarmError("这条热对话已经关了")
        deadline = time.time() + timeout
        try:
            code, final, items, tid = self._turn(prompt, deadline)
        except TimeoutError:
            code, final, items, tid = 124, "", [], None
        except (codexapp.AppServerError, OSError) as e:
            code, final, items, tid = 1, str(e), [], None
        if code:
            self.close()
            return code, final, items
        try:
            self._back(tid, time.time() + 20)
        except (codexapp.AppServerError, WarmError, TimeoutError, OSError):
            self.close()
        return 0, final, items

    def _back(self, tid, deadline):
        self.conn.request("thread/revert", {"threadId": self.thread, "beforeTurnId": tid}, deadline)
        left = self.conn.request("thread/turns/list", {"threadId": self.thread, "limit": self.hellos + 2}, deadline).get("data") or []
        if len(left) != self.hellos or any(t.get("id") == tid for t in left):
            raise WarmError(f"没退干净，还剩 {len(left)} 轮")

    def close(self):
        if self.alive:
            self.alive = False
            self.conn.close()
