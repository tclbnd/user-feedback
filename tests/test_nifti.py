import pathlib, unittest
from niftikit.nifti import parse, NiftiError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class NiftiTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "brain_i16_le.nii").read_bytes())
        for k in ("endian", "ndim", "shape", "width", "height", "datatype", "picture_crc32"):
            self.assertIn(k, r)

    def test_bad_magic(self):
        with self.assertRaises(NiftiError):
            parse(b"\x00" * 360)


if __name__ == "__main__":
    unittest.main()
