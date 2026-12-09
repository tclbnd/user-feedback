from pathlib import Path
import struct
import sys

rows = (0.0, 1.0, 4.0, 2.0, 9.0, 3.0, 15.0, 2.0, 24.0, 1.0)
Path(sys.argv[1]).write_bytes(struct.pack("<8sQQ10d", b"TAIL01\0\0", 5, 0, *rows))
