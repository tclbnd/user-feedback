"""Lease bookkeeping for a single DHCPv4 server."""
import ipaddress

DEFAULT_LEASE = 3600


class LeaseError(ValueError):
    """Input document does not follow the case schema."""


class Lease:
    def __init__(self, mac, ip, start, lease_time):
        self.mac, self.ip, self.start, self.expires = mac, ip, start, start + lease_time
        self.t1, self.t2 = start + lease_time // 2, start + lease_time * 7 // 8

    def as_dict(self):
        return {"ip": str(self.ip), "mac": self.mac, "start": self.start, "t1": self.t1, "t2": self.t2,
                "expires": self.expires}


def reply(ev, kind, ip=None, lease_time=None, lease=None, phase=None):
    return {"type": ev["type"], "mac": ev["mac"], "reply": kind, "ip": None if ip is None else str(ip),
            "lease_time": lease_time, "t1": lease.t1 if lease else None, "t2": lease.t2 if lease else None,
            "expires": lease.expires if lease else None, "phase": phase}


class Server:
    def __init__(self):
        self.leases, self.offers = {}, {}

    def lease_of(self, mac):
        return next((lease for lease in self.leases.values() if lease.mac == mac), None)

    def taken(self, ip, mac):
        owners = [self.leases[ip].mac] if ip in self.leases else []
        return any(m != mac for m in owners + [o for o, (held, _) in self.offers.items() if held == ip])

    def discover(self, ev):
        subnet, mac = ev["subnet"], ev["mac"]
        lease = self.lease_of(mac)
        ip = lease.ip if lease else next((ip for ip in subnet["pool"] if not self.taken(ip, mac)), None)
        if ip is None:
            return reply(ev, "IGNORED")
        self.offers[mac] = (ip, ev["t"] + 60)
        return reply(ev, "OFFER", ip, subnet["lease_time"])

    def request(self, ev):
        mac, subnet = ev["mac"], ev["subnet"]
        ip = ev["requested_ip"] or ev["ciaddr"]
        if ip is None or self.taken(ip, mac):
            return reply(ev, "NAK")
        self.leases = {k: v for k, v in self.leases.items() if v.mac != mac}
        lease = self.leases[ip] = Lease(mac, ip, ev["t"], subnet["lease_time"])
        self.offers.pop(mac, None)
        return reply(ev, "ACK", ip, subnet["lease_time"], lease)

    def release(self, ev):
        lease = self.leases.get(ev["ciaddr"])
        if lease is None or lease.mac != ev["mac"]:
            return reply(ev, "IGNORED")
        return reply(ev, "RELEASED", self.leases.pop(lease.ip).ip)

    def decline(self, ev):
        if ev["requested_ip"] in self.leases and self.leases[ev["requested_ip"]].mac == ev["mac"]:
            del self.leases[ev["requested_ip"]]
        self.offers.pop(ev["mac"], None)
        return reply(ev, "DECLINED", ev["requested_ip"])

    def status(self, ev):
        lease = self.lease_of(ev["mac"])
        if lease is None:
            return reply(ev, "STATUS", phase="NONE")
        return reply(ev, "STATUS", lease.ip, lease.expires - lease.start, lease,
                     "BOUND" if ev["t"] < lease.t1 else "RENEWING")

    def snapshot(self):
        offers = sorted((ip, mac, until) for mac, (ip, until) in self.offers.items())
        return {"leases": [self.leases[ip].as_dict() for ip in sorted(self.leases)], "quarantine": [],
                "offers": [{"ip": str(ip), "mac": mac, "until": until} for ip, mac, until in offers]}


def parse_subnet(raw):
    first, last = (int(ipaddress.IPv4Address(x)) for x in raw["pool"])
    return {"pool": [ipaddress.IPv4Address(n) for n in range(first, last + 1)],
            "lease_time": raw.get("lease_time", DEFAULT_LEASE)}


def evaluate_case(payload):
    if not isinstance(payload, dict) or not payload.get("name"):
        raise LeaseError("name must be a non-empty string")
    subnets = {raw["cidr"]: parse_subnet(raw) for raw in payload.get("subnets") or []}
    server = Server()
    handlers = {kind: getattr(server, kind.lower()) for kind in ("DISCOVER", "REQUEST", "RELEASE", "DECLINE", "STATUS")}
    results = []
    for raw in payload.get("events") or []:
        ev = {"type": raw["type"], "t": raw["t"], "mac": raw["mac"].lower(),
              **{k: ipaddress.IPv4Address(raw[k]) if raw.get(k) else None for k in ("requested_ip", "server_id", "ciaddr")}}
        ev["subnet"] = subnets[raw["net"]] if raw.get("net") is not None else None
        results.append(handlers[ev["type"]](ev))
    if not results:
        raise LeaseError("events must be a non-empty list")
    return {"name": payload["name"], "valid": True, "error": None, "results": results, **server.snapshot()}
