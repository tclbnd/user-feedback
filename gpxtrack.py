"""Import GPX track coordinates for the report worker."""
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime

NS = "{http://www.topografix.com/GPX/1/1}"
RADIUS = 6371008.8


@dataclass(frozen=True)
class Point:
    index: int
    lat: float
    lon: float
    elevation: float
    time: datetime


def read_point(node, index):
    try:
        lat = float(node.get("lat", ""))
        lon = float(node.get("lon", ""))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("out of bounds")
    except ValueError:
        return None, "coordinate"
    text = node.findtext(NS + "ele")
    try:
        elevation = float(text) if text is not None else None
    except ValueError:
        return None, "elevation"
    text = node.findtext(NS + "time")
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None
    except ValueError:
        return None, "timestamp"
    return Point(index, lat, lon, elevation, at), None


def distance(a, b):
    return RADIUS * math.radians(math.hypot(a.lat - b.lat, a.lon - b.lon))


def clean(nodes, max_speed):
    points, rejected = [], []
    for i, node in enumerate(nodes):
        point, reason = read_point(node, i)
        if point is not None and points and point.time and points[-1].time:
            if point.time < points[-1].time:
                reason = "time"
        if reason:
            rejected.append({"index": i, "reason": reason})
        else:
            points.append(point)
    return points, rejected


def elevation_change(points, threshold):
    up = down = 0.0
    previous = None
    for point in points:
        value = point.elevation
        if value is None:
            previous = None
            continue
        if previous is not None:
            change = value - previous
            if change > threshold:
                up += change
            elif change < -threshold:
                down -= change
        previous = value
    return up, down


def simplify(points, tolerance):
    if len(points) < 2:
        return [point.index for point in points]
    return [points[0].index, points[-1].index]


def metrics(length, up, down):
    return {"distance_m": round(length, 3), "ascent_m": round(up, 3),
            "descent_m": round(down, 3)}


def summarize(xml, max_speed=30.0, elevation_threshold=3.0, tolerance=15.0):
    root = ET.fromstring(xml)
    if root.tag != NS + "gpx":
        raise ValueError("expected GPX")
    tracks = []
    for track in root.findall(NS + "trk"):
        segments, all_kept = [], []
        up = down = 0.0
        for segment in track.findall(NS + "trkseg"):
            nodes = segment.findall(NS + "trkpt")
            points, rejected = clean(nodes, max_speed)
            length = sum(distance(a, b) for a, b in zip(points, points[1:]))
            ascent, descent = elevation_change(points, elevation_threshold)
            segments.append(dict(metrics(length, ascent, descent), raw=len(nodes),
                                 kept=[p.index for p in points], rejected=rejected,
                                 simplified=simplify(points, tolerance)))
            all_kept.extend(points)
            up += ascent
            down += descent
        total = sum(distance(a, b) for a, b in zip(all_kept, all_kept[1:]))
        tracks.append(dict(metrics(total, up, down),
                           name=track.findtext(NS + "name", "").strip(),
                           segments=segments))
    return {"tracks": tracks}
