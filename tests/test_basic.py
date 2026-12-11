import unittest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from hotpatch.service import ServiceRuntime


class TestBasic(unittest.TestCase):
    def test_single_thread_operations(self):
        rt = ServiceRuntime(num_shards=4, max_entries_per_shard=64, pool_size=4)
        rt.put("k1", "v1", ttl=30.0)
        self.assertEqual(rt.get("k1"), "v1")
        res = rt.execute_with_conn({"n": 7}, lambda cid, p: {"cid": cid, "n": p["n"] * 2})
        self.assertEqual(res["n"], 14)
        self.assertEqual(rt.pool_available(), 4)
        val = rt.get_or_load("k2", lambda k: f"val:{k}", ttl=30.0)
        self.assertEqual(val, "val:k2")
        rt.reload_config(2, {"primary": 0.7, "canary": 0.3}, 500)
        ver, w, rl = rt.read_config_snapshot()
        self.assertEqual((ver, rl), (2, 500))
        self.assertAlmostEqual(w["primary"], 0.7)


if __name__ == "__main__":
    unittest.main()
