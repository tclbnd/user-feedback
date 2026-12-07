"""Import GPX track coordinates and build ready-to-use track reports.

The report keeps three layers of evidence for every segment so a surveyor
holding the original export can trace why any point disappeared:

* ``raw``        -- number of ``trkpt`` nodes in the source segment;
* ``kept``       -- source indices that survived cleaning and feed metrics;
* ``simplified`` -- subset of ``kept`` actually used to draw the page line;
* ``rejected``   -- source indices of dropped points with a reason.

Segments are the device's own statement about where recording stopped:
distance and elevation are always computed per segment, segments are never
joined, and tracks with identical names still produce separate reports.
"""
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone

NS = "{http://www.topografix.com/GPX/1/1}"
RADIUS = 6371008.8  # mean Earth radius in metres


@dataclass(frozen=True)
class Point:
    index: int
    lat: float
    lon: float
    elevation: float
    time: datetime


def read_point(node, index):
    """Parse one trkpt node.

    Returns ``(point, None)`` or ``(None, reason)`` where reason is one of
    ``coordinate``, ``elevation`` or ``timestamp``. Elevation and time are
    allowed to be absent; only an unparseable present value is rejected.
    """
    try:
        lat = float(node.get("lat", ""))
        lon = float(node.get("lon", ""))
        if not math.isfinite(lat) or not math.isfinite(lon):
            raise ValueError("non-finite coordinate")
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError("out of bounds")
    except (TypeError, ValueError):
        return None, "coordinate"
    text = node.findtext(NS + "ele")
    if text is None:
        elevation = None
    else:
        try:
            elevation = float(text)
            if not math.isfinite(elevation):
                raise ValueError("non-finite elevation")
        except ValueError:
            return None, "elevation"
    text = node.findtext(NS + "time")
    if text is None:
        at = None
    else:
        try:
            at = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None, "timestamp"
        # GPX 1.1 times are UTC; normalise naive stamps so comparisons work.
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
    return Point(index, lat, lon, elevation, at), None


def distance(a, b):
    """Great-circle distance in metres via the Haversine formula."""
    lat1, lon1 = math.radians(a.lat), math.radians(a.lon)
    lat2, lon2 = math.radians(b.lat), math.radians(b.lon)
    dlat = lat2 - lat1
    dlon = (lon2 - lon1 + math.pi) % (2.0 * math.pi) - math.pi
    hav = (math.sin(dlat / 2.0) ** 2
           + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2.0) ** 2)
    return 2.0 * RADIUS * math.asin(min(1.0, math.sqrt(hav)))


def _segment_length(points):
    return sum(distance(a, b) for a, b in zip(points, points[1:]))


def clean(nodes, max_speed):
    """Stream-clean one segment's nodes.

    Every source position gets an outcome: malformed points are rejected with
    a reason, while usable points stay in source order. A point whose time is
    missing or unusable still stays in the route; speed checks keep looking
    back at the last point carrying a valid time. Dropping a bad record never
    blocks the normal points after it.
    """
    points, rejected = [], []
    last_time = None  # timestamp of the most recent kept point with a time
    for i, node in enumerate(nodes):
        point, reason = read_point(node, i)
        if reason is not None:
            rejected.append({"index": i, "reason": reason})
            continue
        if point.time is not None and last_time is not None:
            if point.time < last_time:
                # Clock went backwards (duplicate/regressed export row).
                rejected.append({"index": i, "reason": "time"})
                continue
            elapsed = (point.time - last_time).total_seconds()
            if elapsed > 0.0 and points:
                speed = distance(points[-1], point) / elapsed
                if speed > max_speed:
                    # Teleport: the device jumped far away for a few seconds.
                    rejected.append({"index": i, "reason": "speed"})
                    continue
        points.append(point)
        if point.time is not None:
            last_time = point.time
    return points, rejected


def elevation_change(points, threshold):
    """Total ascent/descent with a dead-zone (lag/zigzag) filter.

    Flat-road jitter below ``threshold`` is ignored. A run of small steps is
    accumulated against the candidate leg's baseline until it genuinely
    crosses the dead zone, at which point the direction is confirmed. While a
    direction is confirmed its running peak (or valley) is extended. A
    reversal is only confirmed after the value retraces past the peak/valley
    by the dead zone; the finished leg is then settled exactly to that
    peak/valley along the last confirmed direction, and the next leg starts
    there. Missing elevations break the sequence and restart the filter.
    """
    up = down = 0.0
    base = None      # pivot where the current candidate leg started
    extreme = None   # highest/lowest value reached on the open leg
    direction = 0    # +1 climbing, -1 descending, 0 undecided
    for point in points:
        value = point.elevation
        if value is None:
            # Flush the leg measured before the gap, then cut the link to
            # whatever follows: the missing sample cannot join the two legs.
            if direction == 1:
                up += extreme - base
            elif direction == -1:
                down += base - extreme
            base = extreme = None
            direction = 0
            continue
        if base is None:
            base = extreme = value
            continue
        if direction == 0:
            if value - base > threshold:
                direction = 1
                extreme = value
            elif base - value > threshold:
                direction = -1
                extreme = value
        elif direction == 1:
            if value >= extreme:
                extreme = value            # extend the open peak
            elif extreme - value > threshold:
                up += extreme - base        # settle the climb to its peak
                base, extreme, direction = extreme, value, -1
        else:
            if value <= extreme:
                extreme = value            # extend the open valley
            elif value - extreme > threshold:
                down += base - extreme      # settle the fall to its valley
                base, extreme, direction = extreme, value, 1
    if direction == 1:
        up += extreme - base
    elif direction == -1:
        down += base - extreme
    return up, down


def simplify(points, tolerance):
    """Douglas-Peucker thinning returning source indices of drawn points.

    Distance to the chord is measured in metres on a local equirectangular
    plane so a vertically deviant hairpin survives while redundant points on
    a straight line drop out. Both segment endpoints are always kept, which
    keeps turn-backs from collapsing into a single straight segment.
    """
    if len(points) < 3:
        return [point.index for point in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        first, last = stack.pop()
        if last - first < 2:
            continue
        a, b = points[first], points[last]
        lat0 = math.radians((a.lat + b.lat) / 2.0)
        x_scale = math.cos(lat0) * math.radians(1.0) * RADIUS
        y_scale = math.radians(1.0) * RADIUS
        ax, ay = a.lon * x_scale, a.lat * y_scale
        bx, by = b.lon * x_scale, b.lat * y_scale
        dx, dy = bx - ax, by - ay
        chord = math.hypot(dx, dy)
        worst, index = tolerance, -1
        for j in range(first + 1, last):
            px, py = points[j].lon * x_scale, points[j].lat * y_scale
            if chord == 0.0:
                offset = math.hypot(px - ax, py - ay)
            else:
                offset = abs(dy * px - dx * py + bx * ay - by * ax) / chord
            if offset > worst:
                worst, index = offset, j
        if index >= 0:
            keep[index] = True
            stack.append((first, index))
            stack.append((index, last))
    return [point.index for i, point in enumerate(points) if keep[i]]


def metrics(length, up, down):
    return {"distance_m": round(length, 3), "ascent_m": round(up, 3),
            "descent_m": round(down, 3)}


def _check_thresholds(max_speed, elevation_threshold, tolerance):
    for name, value in (("max_speed", max_speed),
                        ("elevation_threshold", elevation_threshold),
                        ("tolerance", tolerance)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(name + " must be a finite non-negative number")
        if not math.isfinite(value) or value < 0:
            raise ValueError(name + " must be a finite non-negative number")


def summarize(xml, max_speed=30.0, elevation_threshold=3.0, tolerance=15.0):
    """Parse a GPX 1.1 document and return one report per track/segment."""
    _check_thresholds(max_speed, elevation_threshold, tolerance)
    root = ET.fromstring(xml)
    if root.tag != NS + "gpx":
        raise ValueError("expected GPX")
    tracks = []
    for track in root.findall(NS + "trk"):
        segments = []
        track_up = track_down = track_length = 0.0
        for segment in track.findall(NS + "trkseg"):
            nodes = segment.findall(NS + "trkpt")
            points, rejected = clean(nodes, max_speed)
            # Metrics run on the whole cleaned segment, never across segments.
            length = _segment_length(points)
            ascent, descent = elevation_change(points, elevation_threshold)
            segments.append(dict(
                metrics(length, ascent, descent),
                raw=len(nodes),
                kept=[p.index for p in points],
                rejected=rejected,
                simplified=simplify(points, tolerance),
            ))
            track_length += length
            track_up += ascent
            track_down += descent
        tracks.append(dict(
            metrics(track_length, track_up, track_down),
            name=(track.findtext(NS + "name") or "").strip(),
            segments=segments,
        ))
    return {"tracks": tracks}
