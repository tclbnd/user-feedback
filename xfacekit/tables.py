"""Standard X-Face probability and 12-neighbour prediction tables."""
import base64
import json
import zlib

PROBRANGES_PER_LEVEL = (
    ((1, 255), (251, 0), (4, 251)),
    ((1, 255), (200, 0), (55, 200)),
    ((33, 223), (159, 0), (64, 159)),
    ((131, 0), (0, 0), (125, 131)),
)

PROBRANGES_2X2 = (
    (0, 0), (38, 0), (38, 38), (13, 152),
    (38, 76), (13, 165), (13, 178), (6, 230),
    (38, 114), (13, 191), (13, 204), (6, 236),
    (13, 217), (6, 242), (5, 248), (3, 253),
)

_RAW = json.loads(zlib.decompress(base64.b64decode("eJxtVksS3TgIvMqrrN/CCH1zlVQqyznE1Nx9DA0Iy6nyTxYgoKGlf3/88+e6fvz8/Lq+n/sivfBdypAHfz/tfuNFDVMDnzp7j6vrEGNCXiJ0xQT01vfT77s+pmCDZL41e4TRprr9linXsEnq8LRM+UtYktqhH5c4wpRnx+3DvO3bxLzfQwTERn9IrgYRjQaLa/DysEXT+kvfnpitI/8l9uVmyc36EhgOl6kjLwQV9hjDQZVaZkZ0EQBjsFWhf7FJzzt9PFJc1NaZNg9Gpy2eElO6nuBQbrGoio2oh1zNJao3UmRAe+hTUwRDu7QoZ4eL6FoF0l56RU4814ZDf9i4P6dOVb0oa0rIanrcM73C4cCntOpBB+aa7jTcmd1y+ost6tUSEBTdtBWPB9HKlaO+8npLnFqUVh9P+TayZ9uYLkL0MrbVr78a9IY3nAFJ0Yta5oGCtg04BElOxaWFWhWfgyPItFv8KA+hPSqQhqCUB41UR1ENkB/mlTiipLN9K5SjK7mKFQitisi8JETqviUJdGJdhjc/iMGbGl0mS7BKm2DuVi3ITWYgwbEyCrqSOKOExZuGDpDCV8AsuVgPl0Votd1+2qJ8MqWzArLCyOMEKaj7ml+PVN7XTFx1FIv4E015WcooeZWQp5qB6EEx92/BjlKmENA1zvqEdA9DwnvTJJu9U19uXc+NpeDRtJKAlVAFF3BOO3mBUX/zeO5O9e/o+GAnfIkAX28yepsqumJ9s/+Tnq4HD2l1HBbZcRg5vXnB39+PHBxIDg6wYlXSrDjQFM12KxJzum1VEarvzWnbLGJzXhhROprgmgZQNYR0i6hATLMm5dEA72NDA/+w+UEQMSN6uvCpXPU4YWDzAI3QQIQNXQwbzXfWjduw1Ip73fzr1tOFwY6+BYvSq+uQgKIJqOlsJhVVu8l1hhirmPiW70n2vZ7/z3E75dbzrnaTtb2ragvGYMCV6pBZSazHGY+joYWSJbnF6aJv6pbIZrAFpx2dZLdWmu9RRLy7ZiO3wlVkToEsdgq1l4Pcbbid8+buby7cTDzf/VU5mc1MVMgRN3cMegPgG6dl+duti6ImmlE+OWWP05kcOoq9Rbmq9YY4xY84xuj+a55q9PXrJzuGs+QHfVQ3pz9Yf7jtXLSkvEAoHuhYNetE8aLV0bRgjTasiMKCXuKN7Uyd80JKFr2adR0Zc7AOqJs9H/33P8TuUAk=")).decode())
G_TABLES = {k: bytes(v) for k, v in _RAW.items()}
