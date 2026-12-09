import json
from pathlib import Path
import subprocess
import unittest


class BasicCapture(unittest.TestCase):
    def test_catalog_capture(self):
        archive = bytes.fromhex(Path('examples/capture.hex').read_text())
        result = subprocess.run(['./mqttstream', 'parse', '-', '--chunk-size', '1'],
                                input=archive, capture_output=True, timeout=5)
        self.assertEqual((result.returncode, result.stderr), (0, b''))
        self.assertEqual([json.loads(row) for row in result.stdout.splitlines()], [
            {'conn': 0, 'type': 'pingreq'},
            {'conn': 63, 'type': 'pingreq'},
            {'conn': 63, 'type': 'disconnect', 'reason': 0, 'properties': 0},
            {'conn': 63, 'type': 'fin'},
            {'conn': 0, 'type': 'disconnect', 'reason': 0, 'properties': 0},
            {'conn': 0, 'type': 'fin'},
        ])
