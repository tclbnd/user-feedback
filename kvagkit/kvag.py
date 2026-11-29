"""Simon & Schuster Interactive KVAG (.kvag) container and ADPCM_IMA_SSI decoder."""


class KvagError(ValueError):
    pass


def parse(data: bytes) -> dict:
    raise KvagError("not implemented")
