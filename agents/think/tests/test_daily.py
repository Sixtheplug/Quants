"""daily.sh and anchors: verify -> anchor -> report; tamper => FAIL and no anchor."""
import json, os, shutil, subprocess, sys, tempfile, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from think_bet import chain, verify as vf
from think_bet.store import Store


def live_rec(i, **kw):
    now = chain.utcnow_iso()
    r = {"id": f"LIVE-PICK-{i}", "kind": "pick", "track": "live", "created_at": now, "source": "multi",
         "snapshot_refs": [{"path": "x", "sha256": "0" * 64, "fetched_at": now}],
         "event": {"event_id": "1", "league": "eng.1", "start_time": "2999-01-01T00:00:00Z"}, "stake_units": 1.0}
    r.update(kw); return r


class DailyScript(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="think_daily_")
        os.makedirs(os.path.join(self.d, "live"))
        for f in ("picks.jsonl", "grades.jsonl"):
            open(os.path.join(self.d, "live", f), "w").close()
        self.env = dict(os.environ, THINK_ROOT=self.d)

    def tearDown(self): shutil.rmtree(self.d, ignore_errors=True)

    def run_daily(self):
        return subprocess.run([os.path.join(ROOT, "daily.sh")], capture_output=True, text=True, env=self.env)

    def test_empty_logs_pass_anchor_and_print_heads(self):
        r = self.run_daily()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("VERIFY: PASS", r.stdout)
        self.assertIn("picks    records=0", r.stdout); self.assertIn("head=" + "0" * 64, r.stdout)
        self.assertIn("anchors  records=1", r.stdout)
        st = Store(self.d)
        self.assertEqual(chain.read_records(st.anchors_path)[0]["heads"]["picks:live"], [0, chain.GENESIS])

    def test_same_day_same_heads_does_not_add_duplicate_anchor(self):
        self.run_daily(); r = self.run_daily()
        self.assertIn("anchors  records=1", r.stdout)

    def test_changed_log_adds_a_new_chained_anchor(self):
        self.run_daily()
        chain.append(os.path.join(self.d, "live", "picks.jsonl"), live_rec(0))
        r = self.run_daily()
        self.assertIn("anchors  records=2", r.stdout); self.assertIn("picks    records=1", r.stdout)
        a = chain.read_records(Store(self.d).anchors_path)
        self.assertEqual(a[1]["prev_hash"], a[0]["hash"])

    def test_tampering_fails_verify_and_does_not_anchor(self):
        pp = os.path.join(self.d, "live", "picks.jsonl")
        chain.append(pp, live_rec(0))
        self.run_daily()
        rec = json.loads(open(pp).read()); rec["stake_units"] = 99.0          # edit without fixing the hash
        open(pp, "w").write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")
        n_before = len(chain.read_records(Store(self.d).anchors_path))
        r = self.run_daily()
        self.assertEqual(r.returncode, 1); self.assertIn("VERIFY: FAIL", r.stdout); self.assertIn("skipped", r.stdout)
        self.assertEqual(len(chain.read_records(Store(self.d).anchors_path)), n_before)

    def test_truncation_after_anchor_is_caught(self):
        pp = os.path.join(self.d, "live", "picks.jsonl")
        for i in range(2): chain.append(pp, live_rec(i))
        self.run_daily()
        open(pp, "w").write(open(pp).readline())                              # drop the last record
        self.assertEqual(self.run_daily().returncode, 1)


if __name__ == "__main__":
    unittest.main()
