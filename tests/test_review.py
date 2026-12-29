"""发之前先过一遍（review.py）：代回 Codex 往复核的会话发先压着，放行才发（主人 11-30）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from odo import __main__ as cli, later, pending, review, store  # noqa: E402

G = "oc_review_g"


def args(cmd="send-note", **k):
    base = dict(cmd=cmd, to=G, to_type="chat_id", flow="oms.x", reply_to="om_q", uuid=None, mood=None, footnote=None, identity=None,
                title=None, template=None, option=None, allow=None, notify_url=None)
    return SimpleNamespace(**{**base, **k})


class ReviewTest(unittest.TestCase):
    def setUp(self):
        for t in ("deferred_sends", "meta", "messages", "chats", "sends"):
            store.db().execute(f"DELETE FROM {t}")
        store.db().commit()
        review.main(SimpleNamespace(action="set", target=G, by="claude", hours=1, note="", text_file=None))

    def _as(self, who, deferred=None):
        env = {"ODO_OWNER": who}
        if deferred:
            env["ODO_DEFERRED"] = "1"
        return mock.patch.dict(os.environ, env)

    def test_codex_is_held_and_others_are_not(self):
        with self._as("codex"):
            q = review.hold(args(), text="补到 60 天")
            self.assertTrue(q["review"])
            self.assertIsNone(review.hold(args(to="oc_other"), text="x"))
            with self.assertRaises(review.ReviewHeld):
                review.hold(args("send-raw"))
        with self._as("local_abc"):
            self.assertIsNone(review.hold(args(), text="x"))
        self.assertEqual([h["id"] for h in review.held()], [q["queued"]])
        self.assertEqual(later.run_due(now=store.now() + 10 ** 6), [], "没放行不会自己发")

    def test_approve_with_corrected_text_then_gone(self):
        with self._as("codex"):
            rid = review.hold(args(), text="旧")["queued"]
        with mock.patch("odo.later.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="{}", stderr="")) as run:
            r = review.approve(rid, "改好的")
        self.assertEqual(r["status"], "sent")
        argv, env = run.call_args.args[0], run.call_args.kwargs["env"]
        self.assertEqual(argv[argv.index("--text") + 1], "改好的")
        self.assertEqual((env["ODO_OWNER"], env["ODO_DEFERRED"]), ("codex", "1"))
        self.assertIn("error", review.approve(rid))

    def test_choice_card_keeps_options(self):
        with self._as("codex"):
            rid = review.hold(args("send-choice", title="走哪个", option=["美森", "快递"], allow=["ou_1"]), body="")["queued"]
        row = store.db().execute("SELECT * FROM deferred_sends WHERE id=?", (rid,)).fetchone()
        argv = later._argv(row)
        self.assertEqual([argv[i + 1] for i, x in enumerate(argv) if x == "--option"], ["美森", "快递"])

    def test_file_is_kept_and_sent_on_approve(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "tmp.bin")
            open(src, "w").write("hi")
            with self._as("codex"):
                rid = review.hold(args("send-file", attach=src, name=None, attach_name="需求.xlsx"))["queued"]
        row = store.db().execute("SELECT * FROM deferred_sends WHERE id=?", (rid,)).fetchone()
        argv = later._argv(row)
        path = argv[argv.index("--attach") + 1]
        self.assertEqual((open(path).read(), argv[argv.index("--name") + 1]), ("hi", "需求.xlsx"))
        self.assertIn("error", review.approve(rid, "改"))

    def test_drop_and_expiry(self):
        with self._as("codex"):
            rid = review.hold(args(), text="x")["queued"]
            self.assertEqual(review.drop(rid), {"dropped": rid})
            store.set_meta(f"review:{G}", {"by": "claude", "until": store.now() - 1})
            self.assertIsNone(review.hold(args(), text="x"), "到点自动不复核")

    def test_unreviewed_tells_owner_once(self):
        with self._as("codex"):
            review.hold(args(), text="等着")
        store.db().execute("UPDATE deferred_sends SET created_at=created_at-1900")
        said = []
        with mock.patch.dict(os.environ, {"ODO_OVERDUE_MIN": "20"}):
            pending.check_overdue(notify=said.append)
            pending.check_overdue(notify=said.append)
        self.assertEqual(len([s for s in said if "复核" in s]), 1)
        self.assertNotIn("odo review", said[0], "给主人的话里不让他跑命令")

    # ---- 没人看时 Codex 代看（主人 11-30） ----
    def _held(self, age=0, text="表发到群里啦"):
        with self._as("codex"):
            rid = review.hold(args(), text=text)["queued"]
        store.db().execute("UPDATE deferred_sends SET created_at=created_at-? WHERE id=?", (age, rid))
        store.db().commit()
        return rid

    def _run(self, agent, trigger, run="r_rev_aaaa"):
        from odo import runs
        runs.start(run, kind="复核", agent=agent, trigger=trigger)
        return mock.patch.dict(os.environ, {"ODO_OWNER": "codex", "ODO_HUB_RUN": run})

    def _cli(self, *argv):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"ODO_LOCAL": "1"}), redirect_stdout(out), redirect_stderr(io.StringIO()):
            try:
                cli.main(["review", *argv])
            except SystemExit as e:
                return e.code, out.getvalue()
        return 0, out.getvalue()


    def test_only_the_review_run_for_this_item_decides(self):
        rid = self._held(age=400)
        with self._as("codex"):
            self.assertEqual(self._cli("drop", str(rid))[0], 3, "没有 run 的不行")
        with self._run("reply", "message:group"):
            self.assertEqual(self._cli("approve", str(rid))[0], 3, "写这条的那轮不行")
        with self._run("review", "review:9999"):
            self.assertEqual(self._cli("approve", str(rid))[0], 3, "别的编号的复核不行")
        with self._run("review", f"review:{rid}"):
            self.assertEqual(self._cli("set", G)[0], 3)
            self.assertEqual(self._cli("clear", G)[0], 3)
            code, out = self._cli("drop", str(rid))
        self.assertEqual((code, '"dropped"' in out), (0, True))
        self.assertEqual(review.held(), [])

    def test_ended_run_cannot_decide(self):
        from odo import runs
        rid = self._held()
        with self._run("review", f"review:{rid}", run="r_rev_bbbb"):
            runs.end("r_rev_bbbb", status="done")
            self.assertEqual(self._cli("approve", str(rid))[0], 3)

    def test_escalate_once_then_owner_reply_decides(self):
        rid, said = self._held(age=400), []
        with self._run("reply", "message:owner_followup", run="r_rev_cccc"):
            self.assertFalse(review.may_decide(rid), "没找过主人的，不算他定的")
        self.assertEqual(review.escalate(rid, "件数对不上", notify=said.append), {"escalated": rid})
        self.assertEqual(review.escalate(rid, "再来", notify=said.append), {"already": rid})
        self.assertEqual(len(said), 1)
        self.assertIn("件数对不上", said[0])
        self.assertNotIn("odo review", said[0])
        self.assertEqual(review.codex_due(), [])
        store.db().execute("UPDATE deferred_sends SET created_at=created_at-5000")
        with mock.patch.dict(os.environ, {"ODO_OVERDUE_MIN": "20"}):
            pending.check_overdue(notify=said.append)
        self.assertEqual(len([s for s in said if "复核" in s]), 1, "找过主人就不再兜底提醒")
        with self._run("reply", "message:owner_followup", run="r_rev_dddd"):
            self.assertTrue(review.may_decide(rid))

    def test_approve_lost_race(self):
        rid = self._held()
        real = store.db().execute("SELECT * FROM deferred_sends WHERE id=?", (rid,)).fetchone()
        review.drop(rid)
        with mock.patch("odo.later.run_one") as run:
            self.assertIn("error", review.approve(rid))
        self.assertFalse(run.called)
        self.assertEqual(real["status"], "review")

    def test_fetch_file(self):
        import base64
        import tempfile
        f = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        f.write(b"abc")
        f.close()
        with self._as("codex"):
            rid = review.hold(args("send-file", attach=f.name, name="表.xlsx"))["queued"]
        got = review.fetch(rid)
        self.assertEqual((got["name"], base64.b64decode(got["b64"])), ("表.xlsx", b"abc"))
        self.assertIn("error", review.fetch(self._held()))



    def test_skipped_can_be_approved_again_with_repeat(self):
        with self._as("codex"):
            rid = review.hold(args(), text="表在这")["queued"]
        taken = SimpleNamespace(returncode=3, stdout="", stderr="没发")
        ok = SimpleNamespace(returncode=0, stdout="{}", stderr="")
        with mock.patch("odo.later.subprocess.run", side_effect=[taken, ok]) as run:
            self.assertEqual(review.approve(rid)["status"], "skipped")
            self.assertNotIn("--repeat", run.call_args.args[0])
            self.assertIn("error", review.approve(rid), "没带 --repeat 不能再放")
            self.assertEqual(review.approve(rid, repeat=True)["status"], "sent")
            self.assertIn("--repeat", run.call_args.args[0])
            self.assertIn("error", review.approve(rid, repeat=True), "发出去的不能再发")

    def test_codex_cannot_approve(self):
        with self._as("codex"), mock.patch.dict(os.environ, {"ODO_LOCAL": "1"}), self.assertRaises(SystemExit) as e:
            cli.main(["review", "approve", "1"])
        self.assertEqual(e.exception.code, 3)


if __name__ == "__main__":
    unittest.main()
