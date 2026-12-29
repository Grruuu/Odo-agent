"""在办过期自动清掉"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest

from odo import store, todos  # noqa: E402

DAY = 86400


class ExpireTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM todos")
        store.db().execute("DELETE FROM todo_logs")

    def _add(self, age_days, title="等老周自行答复参数表", **kw):
        now = store.now()
        args = dict(title=title, for_name="主人", waiting="老周自行答复", next_at=now + 3600,
                    done_when="老周填完表", goal=title, deliver_to="主人", now=now - age_days * DAY)
        args.update(kw)
        if "next_at" not in kw:
            args["next_at"] = now - age_days * DAY + 3600
        tid = todos.add(**args)
        store.db().execute("UPDATE todos SET next_at=? WHERE id=?", (now + 3600, tid))
        return tid

    def test_old_without_date_is_dropped_with_children(self):
        old = self._add(8)
        kid = self._add(8, title="子项：问老周", parent=old)
        fresh = self._add(3, title="三天前建的")
        out = todos.expire()
        self.assertEqual([x["id"] for x in out], [old])
        self.assertEqual(todos.get(old)["status"], "dropped")
        self.assertIn(todos.EXPIRE_TAG, todos.get(old)["result"])
        self.assertEqual(todos.get(kid)["status"], "dropped")
        self.assertEqual(todos.get(fresh)["status"], "open")

    def test_explicit_date_keeps_it_until_date_passes(self):
        now = store.now()
        future = self._add(10, title="档期 12-20", due_at=now + 5 * DAY)
        passed = self._add(10, title="约好的日子过了", due_at=now - 2 * DAY)
        just = self._add(10, title="昨天半天前到期", due_at=now - DAY // 2)
        ids = [x["id"] for x in todos.expire()]
        self.assertEqual(ids, [passed])
        self.assertEqual(todos.get(future)["status"], "open")
        self.assertEqual(todos.get(just)["status"], "open")

    def test_urgent_is_kept(self):
        """急件不自动清：12-15 Richi 六款还没寄出就被「约定日子已过」清掉"""
        tid = self._add(15, title="阿宁六份合同", due_at=store.now() - 2 * DAY)
        store.db().execute("UPDATE todos SET urgent='{\"by\": \"auto\", \"reason\": \"x\"}' WHERE id=?", (tid,))
        self.assertEqual(todos.expire(), [])
        self.assertEqual(todos.get(tid)["status"], "open")

    def test_dry_run_changes_nothing(self):
        tid = self._add(9)
        self.assertEqual([x["id"] for x in todos.expire(dry_run=True)], [tid])
        self.assertEqual(todos.get(tid)["status"], "open")

    def test_note_sets_and_clears_due(self):
        tid = self._add(9)
        todos.note(tid, "她说 12-20 前回", due_at=store.now() + 3 * DAY)
        self.assertEqual(todos.expire(), [])
        todos.note(tid, "她又不确定了", due_at=todos.NO_DUE)
        self.assertIsNone(todos.get(tid)["due_at"])
        self.assertEqual([x["id"] for x in todos.expire()], [tid])

    def test_reopen_survives_next_sweep(self):
        tid = self._add(9)
        todos.expire()
        todos.reopen(tid, "还要接着办", store.now() + 2 * DAY)
        self.assertEqual(todos.expire(), [])
        self.assertEqual(todos.get(tid)["status"], "open")

    def test_claim_sweeps(self):
        tid = self._add(9)
        todos.due(claim=True)
        self.assertEqual(todos.get(tid)["status"], "dropped")


if __name__ == "__main__":
    unittest.main()
