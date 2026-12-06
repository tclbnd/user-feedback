"""Lease bookkeeping for a single DHCPv4 server.

The state machine follows RFC 2131 §3.1 (client/server message exchange),
§4.3.1-§4.3.5 (server behaviour for DISCOVER/REQUEST/RELEASE/DECLINE) and
§4.4.5 (client T1/T2 states BOUND/RENEWING/REBINDING), together with the
input/output contract documented in README.md.
"""
import ipaddress
import re

DEFAULT_LEASE = 3600
DEFAULT_OFFER_HOLD = 60
DEFAULT_DECLINE_HOLD = 600

MAC_RE = re.compile(r"^[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}$")
IPV4_OCTET_RE = re.compile(r"^[0-9]{1,3}$")


class LeaseError(ValueError):
    """Input document does not follow the case schema."""


class Lease:
    def __init__(self, mac, ip, start, lease_time):
        self.mac, self.ip, self.start, self.expires = mac, ip, start, start + lease_time
        # RFC 2131 §4.4.5: T1 = 1/2 lease, T2 = 7/8 lease, floor to seconds.
        self.t1, self.t2 = start + lease_time // 2, start + lease_time * 7 // 8

    def as_dict(self):
        return {"ip": str(self.ip), "mac": self.mac, "start": self.start, "t1": self.t1, "t2": self.t2,
                "expires": self.expires}


def reply(ev, kind, ip=None, lease_time=None, lease=None, phase=None):
    return {"type": ev["type"], "mac": ev["mac"], "reply": kind, "ip": None if ip is None else str(ip),
            "lease_time": lease_time, "t1": lease.t1 if lease else None, "t2": lease.t2 if lease else None,
            "expires": lease.expires if lease else None, "phase": phase}


def parse_mac(value, what="mac"):
    if not isinstance(value, str) or MAC_RE.fullmatch(value) is None:
        raise LeaseError(f"{what} must be a colon-separated 6-byte MAC address: {value!r}")
    return value.lower()


def parse_ipv4(value, what="ip"):
    """Strict dotted-quad IPv4 parser returning an IPv4Address."""
    if not isinstance(value, str):
        raise LeaseError(f"{what} must be a dotted IPv4 string, got {type(value).__name__}")
    parts = value.split(".")
    if len(parts) != 4 or any(IPV4_OCTET_RE.fullmatch(p) is None for p in parts):
        raise LeaseError(f"{what} must be a dotted IPv4 address: {value!r}")
    octets = [int(p) for p in parts]
    if any(octet > 255 for octet in octets):
        raise LeaseError(f"{what} address octets must be in 0..255: {value!r}")
    return ipaddress.IPv4Address((octets[0] << 24) | (octets[1] << 16)
                                 | (octets[2] << 8) | octets[3])


def positive_int(value, what):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise LeaseError(f"{what} must be a positive integer")
    return value


class Server:
    """Single-server lease/offer/quarantine state machine."""

    def __init__(self, server_id=None, static_by_mac=None, static_by_ip=None,
                 offer_hold=DEFAULT_OFFER_HOLD, decline_hold=DEFAULT_DECLINE_HOLD):
        self.server_id = server_id
        self.static_by_mac = dict(static_by_mac or {})
        self.static_by_ip = dict(static_by_ip or {})
        self.offer_hold = offer_hold
        self.decline_hold = decline_hold
        self.leases, self.offers, self.quarantine = {}, {}, {}

    def lease_of(self, mac):
        return next((lease for lease in self.leases.values() if lease.mac == mac), None)

    def blocked_for(self, ip, mac):
        """True when *ip* must not be assigned/offered to *mac*.

        Accounts for quarantine (DECLINE hold), active leases and outstanding
        offers owned by other clients, and static bindings reserved for other
        MACs.  A static binding belonging to *mac* never blocks it.
        """
        if ip in self.quarantine:
            return True
        lease = self.leases.get(ip)
        if lease is not None and lease.mac != mac:
            return True
        for offered_mac, (held, _until) in self.offers.items():
            if held == ip and offered_mac != mac:
                return True
        static_mac = self.static_by_ip.get(ip)
        return static_mac is not None and static_mac != mac

    def reap(self, t):
        """Reclaim leases, offer reservations and quarantines expiring at or before *t*.

        README 口径: every event is preceded by reclamation of items whose
        expiry time is not later than the event timestamp.
        """
        for ip in list(self.leases):
            if self.leases[ip].expires <= t:
                del self.leases[ip]
        for mac in list(self.offers):
            if self.offers[mac][1] <= t:
                del self.offers[mac]
        for ip in list(self.quarantine):
            if self.quarantine[ip] <= t:
                del self.quarantine[ip]

    def _ack(self, ev, subnet, ip, mac, t):
        # One MAC holds at most one lease from this server; a (re)commit may
        # move the client to a new address, so drop its previous lease first.
        self.leases = {addr: lease for addr, lease in self.leases.items() if lease.mac != mac}
        lease = self.leases[ip] = Lease(mac, ip, t, subnet["lease_time"])
        self.offers.pop(mac, None)
        return reply(ev, "ACK", ip, subnet["lease_time"], lease)

    def discover(self, ev):
        subnet, mac, t = ev["subnet"], ev["mac"], ev["t"]
        lease = self.lease_of(mac)
        if lease is not None:
            # RFC 2131 §4.3.1: a server that already has a lease for the
            # client may offer the same address again.
            ip = lease.ip
        else:
            # Static bindings win over the dynamic pool (README 口径).
            static_ip = self.static_by_mac.get(mac)
            if static_ip is not None and not self.blocked_for(static_ip, mac):
                ip = static_ip
            else:
                # Dynamic pool: ascending order, first currently usable address.
                ip = next((candidate for candidate in subnet["pool"]
                           if not self.blocked_for(candidate, mac)), None)
        if ip is None:
            return reply(ev, "IGNORED")
        self.offers[mac] = (ip, t + self.offer_hold)
        return reply(ev, "OFFER", ip, subnet["lease_time"])

    def request(self, ev):
        mac, subnet, t = ev["mac"], ev["subnet"], ev["t"]
        server_id, requested, ciaddr = ev["server_id"], ev["requested_ip"], ev["ciaddr"]

        # Combo 1 - SELECTING state (RFC 2131 §3.1/§4.3.2): the REQUEST names
        # the selected server via server-identifier.  A message addressed to a
        # different server MUST be silently discarded.
        if server_id is not None:
            if self.server_id is not None and server_id != self.server_id:
                return reply(ev, "IGNORED")
            ip = requested
            if ip is None or not subnet["network"].network_address <= ip <= subnet["network"].broadcast_address \
                    or self.blocked_for(ip, mac):
                return reply(ev, "NAK", ip)
            return self._ack(ev, subnet, ip, mac, t)

        # Combo 3 - RENEWING (unicast, past T1) or REBINDING (broadcast, past
        # T2): ciaddr is the address the client is currently leasing.  The
        # request only succeeds against a live lease owned by this MAC; an
        # expired/reclaimed or foreign lease is rejected with NAK so the
        # client restarts from INIT.
        if ciaddr is not None:
            lease = self.leases.get(ciaddr)
            if lease is None or lease.mac != mac:
                return reply(ev, "NAK", ciaddr)
            return self._ack(ev, subnet, ciaddr, mac, t)

        # Combo 2 - INIT-REBOOT: the client asks for its previously used
        # address without a server identifier.  Confirm it against the live
        # lease or the MAC's static binding; conflicts are NAKed.  A request
        # for an address this server has no record of is not ours to grant in
        # the reboot role and is ignored (silent discard).
        ip = requested
        own_lease = self.lease_of(mac)
        if (own_lease is not None and own_lease.ip == ip) or self.static_by_mac.get(mac) == ip:
            if not self.blocked_for(ip, mac):
                return self._ack(ev, subnet, ip, mac, t)
            return reply(ev, "NAK", ip)
        if self.blocked_for(ip, mac):
            return reply(ev, "NAK", ip)
        return reply(ev, "IGNORED", ip)

    def release(self, ev):
        lease = self.leases.get(ev["ciaddr"])
        if lease is None or lease.mac != ev["mac"]:
            # RFC 2131 §4.3.3: a RELEASE for an unknown/foreign lease is ignored.
            return reply(ev, "IGNORED")
        return reply(ev, "RELEASED", self.leases.pop(lease.ip).ip)

    def decline(self, ev):
        ip, mac, t = ev["requested_ip"], ev["mac"], ev["t"]
        lease = self.leases.get(ip)
        if lease is not None and lease.mac == mac:
            del self.leases[ip]
        # RFC 2131 §4.3.4: a DECLINE reports an address conflict; the address
        # is isolated (quarantined) for decline_hold seconds and must not be
        # handed to another client in the meantime (README 口径).
        self.quarantine[ip] = t + self.decline_hold
        self.offers.pop(mac, None)
        return reply(ev, "DECLINED", ip)

    def status(self, ev):
        lease = self.lease_of(ev["mac"])
        if lease is None:
            return reply(ev, "STATUS", phase="NONE")
        # RFC 2131 §4.4.5 client state machine, evaluated at the event time.
        if ev["t"] < lease.t1:
            phase = "BOUND"
        elif ev["t"] < lease.t2:
            phase = "RENEWING"
        else:
            phase = "REBINDING"
        return reply(ev, "STATUS", lease.ip, lease.expires - lease.start, lease, phase)

    def snapshot(self):
        offers = sorted((ip, mac, until) for mac, (ip, until) in self.offers.items())
        return {"leases": [self.leases[ip].as_dict() for ip in sorted(self.leases)],
                "offers": [{"ip": str(ip), "mac": mac, "until": until} for ip, mac, until in offers],
                "quarantine": [{"ip": str(ip), "until": until} for ip, until in sorted(self.quarantine.items())]}


def parse_subnet(raw):
    """Parse one subnet document into its CIDR network and ascending host pool."""
    if not isinstance(raw, dict):
        raise LeaseError("each subnet must be an object")
    cidr = raw.get("cidr")
    if not isinstance(cidr, str):
        raise LeaseError("subnet cidr must be a non-empty string")
    try:
        network = ipaddress.IPv4Network(cidr, strict=True)
    except ValueError as exc:
        raise LeaseError(f"subnet cidr must be canonical CIDR: {cidr!r}") from exc
    if network.prefixlen > 30:
        raise LeaseError(f"subnet cidr prefix must not exceed /30: {cidr!r}")
    pool_raw = raw.get("pool")
    if not isinstance(pool_raw, list) or len(pool_raw) != 2:
        raise LeaseError(f"subnet {cidr!r} pool must be [first_address, last_address]")
    first = parse_ipv4(pool_raw[0], f"pool first address of {cidr}")
    last = parse_ipv4(pool_raw[1], f"pool last address of {cidr}")
    if first > last:
        raise LeaseError(f"subnet {cidr!r} pool first address must not exceed last address")
    if not (network.network_address <= first <= network.broadcast_address
            and network.network_address <= last <= network.broadcast_address):
        raise LeaseError(f"pool {first}-{last} is outside subnet {cidr}")
    lease_time = positive_int(raw.get("lease_time", DEFAULT_LEASE), f"lease_time of {cidr}")
    return {"cidr": cidr, "network": network,
            "pool": [ipaddress.IPv4Address(n) for n in range(int(first), int(last) + 1)],
            "lease_time": lease_time}


def parse_static(raw_static, subnets, server_id):
    """Validate static bindings and build mac->ip / ip->mac tables."""
    by_mac, by_ip = {}, {}
    if raw_static is None:
        return by_mac, by_ip
    if not isinstance(raw_static, list):
        raise LeaseError("static must be an array")
    for index, item in enumerate(raw_static):
        if not isinstance(item, dict):
            raise LeaseError(f"static[{index}] must be an object")
        mac = parse_mac(item.get("mac"), f"static[{index}] mac")
        ip = parse_ipv4(item.get("ip"), f"static[{index}] ip")
        if mac in by_mac:
            raise LeaseError(f"static MAC {mac} is bound more than once")
        if ip in by_ip:
            raise LeaseError(f"static address {ip} is bound more than once")
        if ip == server_id:
            raise LeaseError(f"static address {ip} must not equal server_id")
        if not any(sub["network"].network_address <= ip <= sub["network"].broadcast_address
                   for sub in subnets.values()):
            raise LeaseError(f"static address {ip} is not inside any configured subnet")
        by_mac[mac] = ip
        by_ip[ip] = mac
    return by_mac, by_ip


def parse_event(raw, index, subnets):
    if not isinstance(raw, dict):
        raise LeaseError(f"events[{index}] must be an object")
    t = raw.get("t")
    if isinstance(t, bool) or not isinstance(t, int) or t < 0:
        raise LeaseError(f"events[{index}] t must be a non-negative integer")
    etype = raw.get("type")
    if etype not in ("DISCOVER", "REQUEST", "RELEASE", "DECLINE", "STATUS"):
        raise LeaseError(f"events[{index}] type must be one of DISCOVER/REQUEST/RELEASE/DECLINE/STATUS")
    mac = parse_mac(raw.get("mac"), f"events[{index}] mac")

    def addr(key):
        value = raw.get(key)
        return parse_ipv4(value, f"events[{index}] {key}") if value is not None else None

    ev = {"type": etype, "t": t, "mac": mac,
          "requested_ip": addr("requested_ip"),
          "server_id": addr("server_id"),
          "ciaddr": addr("ciaddr"),
          "subnet": None}

    if etype in ("DISCOVER", "REQUEST"):
        net = raw.get("net")
        if not isinstance(net, str) or net not in subnets:
            raise LeaseError(f"events[{index}] {etype} requires a configured 'net' CIDR")
        ev["subnet"] = subnets[net]

    if etype == "REQUEST":
        has_sid = raw.get("server_id") is not None
        has_req = raw.get("requested_ip") is not None
        has_ci = raw.get("ciaddr") is not None
        valid_combo = ((has_sid and has_req and not has_ci)
                       or (has_req and not has_sid and not has_ci)
                       or (has_ci and not has_sid and not has_req))
        if not valid_combo:
            raise LeaseError(
                f"events[{index}] REQUEST must use exactly one of: "
                "server_id+requested_ip, only requested_ip, only ciaddr")
    elif etype == "RELEASE" and raw.get("ciaddr") is None:
        raise LeaseError(f"events[{index}] RELEASE requires ciaddr")
    elif etype == "DECLINE" and raw.get("requested_ip") is None:
        raise LeaseError(f"events[{index}] DECLINE requires requested_ip")
    return ev


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise LeaseError("case document must be a JSON object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise LeaseError("name must be a non-empty string")
    server_id = parse_ipv4(payload.get("server_id"), "server_id")

    raw_subnets = payload.get("subnets")
    if not isinstance(raw_subnets, list) or not raw_subnets:
        raise LeaseError("subnets must be a non-empty array")
    subnets = {}
    networks = []
    for raw in raw_subnets:
        subnet = parse_subnet(raw)
        for network in networks:
            if subnet["network"].overlaps(network):
                raise LeaseError(f"subnets {network} and {subnet['network']} overlap")
        networks.append(subnet["network"])
        subnets[subnet["cidr"]] = subnet

    offer_hold = positive_int(payload.get("offer_hold", DEFAULT_OFFER_HOLD), "offer_hold")
    decline_hold = positive_int(payload.get("decline_hold", DEFAULT_DECLINE_HOLD), "decline_hold")
    static_by_mac, static_by_ip = parse_static(payload.get("static", []), subnets, server_id)

    raw_events = payload.get("events")
    if not isinstance(raw_events, list) or not raw_events:
        raise LeaseError("events must be a non-empty array")

    server = Server(server_id=server_id, static_by_mac=static_by_mac, static_by_ip=static_by_ip,
                    offer_hold=offer_hold, decline_hold=decline_hold)
    handlers = {kind: getattr(server, kind.lower()) for kind in ("DISCOVER", "REQUEST", "RELEASE", "DECLINE", "STATUS")}

    results = []
    previous_t = None
    for index, raw in enumerate(raw_events):
        ev = parse_event(raw, index, subnets)
        if previous_t is not None and ev["t"] < previous_t:
            raise LeaseError(f"events[{index}] t must be non-decreasing")
        previous_t = ev["t"]
        # README 口径: reclaim before processing every event.
        server.reap(ev["t"])
        results.append(handlers[ev["type"]](ev))

    return {"name": name, "valid": True, "error": None, "results": results, **server.snapshot()}
