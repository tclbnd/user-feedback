"""ETSI GSM 06.10 RPE-LTP quantization and gain tables."""
import base64
import json
import zlib

LONG_TERM_GAIN = (3277, 11469, 21299, 32767)
REQUANT_TAB = (
    (0,),
    (0, 7),
    (0, 2, 5, 7),
    (0, 1, 2, 3, 4, 5, 6, 7),
)
DEQUANT_TAB = tuple(tuple(row) for row in json.loads(
    zlib.decompress(base64.b64decode("eNpFlottxDAMQ1fpAC3g/2eWovuvUfFRyQEX4SzRiUVJTH5/f9r5/vppJUxtYcb3V/z0V752/r6/fn/mUkSYFsGf2BE//ZVvLjBHkSVMX3kzXVrIewaoykOOYEMPrhHWpYW8ETeOp9VSnptymuJ74Q6EkYv7kMFueURdmxMIuZxFvRyMO3Napa5LC9yBANlIs/JgNnVlEtfluDpKcz5t6pH1+LQns9fFikBgjD1OpLzn1TN5rrODcGfVuVdzXTqFEd06qFYEAmMshDczJgjU6mJFIDDGLhIns0pZlYAuVgQCY+yFTucGy4JMKIA5Ya9zG5y0O7fzVI1iAVMgMMZS+e7ceIYOpYsVgcC488qAU5hTo1BjXawIBCa71JyWlw09mgqYaJrVZ1jca7in4eSoEZTWgmidvpqzRVsNV08QekIXKwKBAbsZp2k26PWqDDCsCe2cq00b+tyuIvOBYU1o5+ycYV7Ly4jbm14w3QyaMzw07mJP5zlVZ8OwJnSy42OkDuRCIQ1H82BYExLsmWMTXF5qmAvMMO8e55zSxj0PyAlJdauTZFgTEsz4TiNf0px7Pa2CYU1IsNQLmjl4hiPmtyklDGvHBPSOaeFwIq4xc49h7ZiAj9Ik6eWlis7C7KyFBSez3rR39QxtHtiYMxnWjglojSjVIuX+9bTSlvTncklQi/pqVbJfXsIYIczNoliyfKo2uG1Qb9WCuS4NwNjhqKDes2j8oJ89FdmjjTB2OCqo91wGICpg2hj7gdoj+zgcFdSaUy1mmZS7AMHA2OGooI/+ZSnKhzp6EJN8ERXUe6bfADOVkKdOBpQJxOGooNat0i2IzidHnQZ2K/t9woNL9vHwbPRUfdPH5C2/cLJSlrzUx8udu1Wk+ZW5pSAYOxwV1NrXmZFujWgd2aTBMHY4Kqj3HMZk1KQPwTjKEWOHo4JaC5vFMNXQXYHUYOxwVNBHP7Mi5UMfjYlJxogKamXMF07N98q2lHqOZe1yfD9v+FNWpybzaldqgnsTa9ektwOcunqBr37vh8KcS7/kThbMgukT3jMndenaNfKTYfDWx9q1UZ0APzq7Z6U0m20L2XW72dq10RqhUw/rGpvyVPZdC8tCELB2HaZe6NSsNkenROSYbWJdsrXrWCgCPR79Ja/Ydt3ln/61tesiLRrLVLzR+3Sp2L/8QdKKZ13WLlWR4Xy+TOqqbbtcpLhSPehcW7sSAP5RWXbEmsOau5xt26TTAPD5Rbhrddkox/GnSTuVl7usXQkAb22rs3RXDmKvP07clbZ2JQC8d/Z2p2tnhi9K1DsvZqxdCQCf35rlbFfP+ao7EAp0GJu+hLDj0W8yrOG/ORTl7Xbb9CWEHfndunZ1EX2P5q+gURAIbPoSwo6/v3+ALlbv")).decode()
))
APCM_ROWS = (
    (1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1),
    (2, 2, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1, 1),
    (2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1),
    (2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 1, 1),
    (2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 1),
    (2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2),
    (3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2),
    (3, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2),
    (3, 3, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2),
    (3, 3, 3, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2),
    (3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3),
)
APCM_BITS = (
    (APCM_ROWS[10], APCM_ROWS[10], APCM_ROWS[10], APCM_ROWS[10]),
    (APCM_ROWS[10], APCM_ROWS[10], APCM_ROWS[10], APCM_ROWS[6]),
    (APCM_ROWS[10], APCM_ROWS[10], APCM_ROWS[7], APCM_ROWS[5]),
    (APCM_ROWS[10], APCM_ROWS[8], APCM_ROWS[5], APCM_ROWS[5]),
    (APCM_ROWS[9], APCM_ROWS[5], APCM_ROWS[5], APCM_ROWS[5]),
    (APCM_ROWS[5], APCM_ROWS[5], APCM_ROWS[5], APCM_ROWS[1]),
    (APCM_ROWS[5], APCM_ROWS[5], APCM_ROWS[2], APCM_ROWS[0]),
    (APCM_ROWS[5], APCM_ROWS[3], APCM_ROWS[0], APCM_ROWS[0]),
    (APCM_ROWS[4], APCM_ROWS[0], APCM_ROWS[0], APCM_ROWS[0]),
)
