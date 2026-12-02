import json
import unittest
from pathlib import Path
from cboragent import CborError, evaluate_case, verify_cbor

ROOT = Path(__file__).resolve().parents[1]


class TestCborAgentBasic(unittest.TestCase):
    def test_basic_state_fixture(self):
        case = json.loads((ROOT / "fixtures" / "basic_state.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["well_formed"])
        self.assertTrue(rep["deterministic"])
        self.assertEqual(rep["canonical_hex"], case["cbor_hex"])

    def test_truncated_raises(self):
        with self.assertRaises(CborError):
            verify_cbor(bytes.fromhex("646162"))


if __name__ == "__main__":
    unittest.main()
