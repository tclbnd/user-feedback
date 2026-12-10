import json
import math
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

REVERSED_SQUARE = SQUARE.replace("0 1 4 0 12 0 0", "0 4 1 0 12 0 0") \
    .replace("1 2 4 0 12 0 0", "1 4 2 0 12 0 0") \
    .replace("2 3 4 0 12 0 0", "2 4 3 0 12 0 0") \
    .replace("3 0 4 0 12 0 0", "3 4 0 0 12 0 0")

DEGENERATE = """ELASTO2D 1 HEAT
NODES 3
0 0
1 0
2 0
MATERIALS 1
1 0 1 1 1 0 0
TRIANGLES 1
0 1 2 0 1 0 0
DIRICHLET 1
0 T 0
NEUMANN 0
ROBIN 0
END
"""


def fan_heat_case(segments):
    nodes = [(0.0, 0.0), (0.0, 1.0), (2.0, 0.0)]
    hypotenuse = [2]
    for k in range(1, segments):
        nodes.append((2.0 * (1.0 - k / segments), k / segments))
        hypotenuse.append(len(nodes) - 1)
    hypotenuse.append(1)
    triangles = []
    for k in range(segments):
        triangles.append((0, hypotenuse[k], hypotenuse[k + 1], 0, 0.0, 0.0, 0.0))
    lines = ["ELASTO2D 1 HEAT", f"NODES {len(nodes)}"]
    lines += [f"{x:.17g} {y:.17g}" for x, y in nodes]
    lines += ["MATERIALS 1", "1 0 1 1 1 0 0", f"TRIANGLES {len(triangles)}"]
    lines += [" ".join(map(str, triangle)) for triangle in triangles]
    lines += ["DIRICHLET 2", "0 T 0", "1 T 0", f"NEUMANN {segments}"]
    for k in range(segments):
        lines.append(f"{hypotenuse[k]} {hypotenuse[k + 1]} T 0.5 0.5")
    lines += ["ROBIN 0", "END"]
    return "\n".join(lines) + "\n"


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


class Regression(unittest.TestCase):
    def test_reversed_vertex_order_is_invariant(self):
        forward = json.loads(execute("./elasto2d", SQUARE).stdout)
        backward = execute("./elasto2d", REVERSED_SQUARE)
        self.assertEqual(backward.returncode, 0, backward.stderr)
        reversed_row = json.loads(backward.stdout)
        self.assertEqual(reversed_row["heat"]["values"], forward["heat"]["values"])
        self.assertEqual(reversed_row["heat"]["reactions"], forward["heat"]["reactions"])

    def test_collinear_triangle_is_rejected(self):
        p = execute("./elasto2d", DEGENERATE)
        self.assertEqual(p.returncode, 2)
        self.assertIn("degenerate triangle", p.stderr)
        self.assertEqual(p.stdout, "")

    def test_hypotenuse_refinement_preserves_total_input(self):
        totals = []
        length = math.sqrt(5.0)
        for segments in (2, 8, 32):
            p = execute("./elasto2d", fan_heat_case(segments))
            self.assertEqual(p.returncode, 0, p.stderr)
            heat = json.loads(p.stdout)["heat"]
            total = sum(heat["reactions"][:2])
            totals.append(total)
            self.assertAlmostEqual(total, -0.5 * length, delta=1e-9)
            self.assertLess(max(heat["balance"]), 1e-9)
        self.assertLess(max(abs(a - b) for a, b in zip(totals, totals[1:])), 1e-10)

    def test_rotated_conductivity_changes_transverse_response(self):
        def case(kxy):
            contents = f"""ELASTO2D 1 HEAT
NODES 5
0 0
1 0
1 1
0 1
0.5 0.5
MATERIALS 1
5.5 {kxy} 5.5 1 1 0 0
TRIANGLES 4
0 1 4 0 0 0 0
1 2 4 0 0 0 0
2 3 4 0 0 0 0
3 0 4 0 0 0 0
DIRICHLET 2
0 T 0
3 T 0
NEUMANN 1
1 2 T 1 1
ROBIN 0
END
"""
            p = execute("./elasto2d", contents)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)["heat"]["values"]

        positive = case(4.5)
        negative = case(-4.5)
        aligned = case(0.0)
        self.assertAlmostEqual(positive[1], negative[2], delta=1e-10)
        self.assertAlmostEqual(positive[2], negative[1], delta=1e-10)
        self.assertGreater(abs(positive[1] - positive[2]), 1e-6)
        self.assertAlmostEqual(aligned[1], aligned[2], delta=1e-12)


if __name__ == "__main__":
    unittest.main()
