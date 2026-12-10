import json
import subprocess
import tempfile
import unittest
from pathlib import Path


SQUARE = """ELASTO2D 1 HEAT
NODES 5
0 0
1 0
1 1
0 1
0.5 0.5
MATERIALS 1
1 0 1 2 1 0 0
TRIANGLES 4
0 1 4 0 12 0 0
1 2 4 0 12 0 0
2 3 4 0 12 0 0
3 0 4 0 12 0 0
DIRICHLET 4
0 T 0
1 T 0
2 T 0
3 T 0
NEUMANN 0
ROBIN 0
END
"""


def execute(binary, contents):
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
        mesh = Path(folder) / "case.mesh"
        mesh.write_text(contents, encoding="ascii")
        return subprocess.run([binary, "run", str(mesh)], text=True, capture_output=True, timeout=12)


class Basic(unittest.TestCase):
    def test_heated_square(self):
        p = execute("./elasto2d", SQUARE)
        self.assertEqual(p.returncode, 0, p.stderr)
        row = json.loads(p.stdout)
        self.assertEqual((row["nodes"], row["triangles"]), (5, 4))
        temperature = row["heat"]
        self.assertEqual(temperature["values"][:4], [0] * 4)
        self.assertAlmostEqual(temperature["values"][4], 1, places=13)
        self.assertAlmostEqual(sum(temperature["reactions"]), -12, places=12)

    def test_zero_source(self):
        p = execute("./elasto2d", SQUARE.replace(" 12 0 0", " 0 0 0"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["heat"]["values"], [0] * 5)


if __name__ == "__main__":
    unittest.main()
