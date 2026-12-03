"""Basic CIDR address parser prototype."""
import ipaddress


class CidrMeshError(ValueError):
    """Raised when an input case violates schema expectations."""


def parse_address(text):
    addr = ipaddress.ip_address(text.strip())
    return addr.version, int(addr)


def format_address(version, value):
    return str(ipaddress.IPv4Address(value) if version == 4 else ipaddress.IPv6Address(value))


def parse_cidr(cidr, strict_host_bits=True):
    if not isinstance(cidr, str):
        raise CidrMeshError("cidr must be a string")
    try:
        net = ipaddress.ip_network(cidr.strip(), strict=False)
    except ValueError:
        return {"ok": False, "version": None, "network": None, "prefix_len": None,
                "first_address": None, "last_address": None, "address_count": None,
                "is_ipv4_mapped": None, "mapped_ipv4": None, "error_code": "INVALID_ADDRESS"}
    return {
        "ok": True, "version": net.version, "network": str(net), "prefix_len": net.prefixlen,
        "first_address": str(net.network_address), "last_address": str(net.broadcast_address),
        "address_count": net.num_addresses, "is_ipv4_mapped": False, "mapped_ipv4": None, "error_code": None,
    }
