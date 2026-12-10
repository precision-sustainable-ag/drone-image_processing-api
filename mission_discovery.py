"""Calendar-date and rectangle discovery for the scoped Atlas catalog."""
import math
import re
from datetime import date, datetime, timezone

from shapely.geometry import Polygon, box
from shapely.errors import GEOSException

WEB_MERCATOR_LIMIT = 20037508.342789244
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def calendar_date(value):
    if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value):
        raise ValueError("Expected YYYY-MM-DD")
    return date.fromisoformat(value)


def rectangle(ring):
    """Accept four axis-aligned EPSG:3857 corners, optionally closed."""
    if not isinstance(ring, (list, tuple)) or len(ring) not in (4, 5):
        raise ValueError("Expected four rectangle corners")
    points = []
    for point in ring:
        if (not isinstance(point, (list, tuple)) or len(point) != 2 or
                any(type(v) not in (int, float) or
                    not -WEB_MERCATOR_LIMIT <= v <= WEB_MERCATOR_LIMIT or
                    not math.isfinite(v) for v in point)):
            raise ValueError("Invalid projected coordinate")
        points.append(tuple(point))
    if len(points) == 5:
        if points[0] != points[-1]:
            raise ValueError("Unclosed rectangle")
        points.pop()
    xs, ys = {p[0] for p in points}, {p[1] for p in points}
    if (len(xs) != 2 or len(ys) != 2 or
            set(points) != {(x, y) for x in xs for y in ys}):
        raise ValueError("Expected nonempty axis-aligned rectangle")
    polygon = Polygon(points)
    if not polygon.is_valid or polygon.area <= 0:
        raise ValueError("Invalid rectangle order")
    return box(min(xs), min(ys), max(xs), max(ys))


def parse_discovery(payload):
    if (not isinstance(payload, dict) or
            set(payload) != {"start_date", "end_date", "polygon_coordinates"}):
        raise ValueError("Invalid discovery request")
    start = calendar_date(payload["start_date"])
    end = calendar_date(payload["end_date"])
    if start > end:
        raise ValueError("Reversed date range")
    polygons = payload["polygon_coordinates"]
    if not isinstance(polygons, list) or len(polygons) != 1:
        raise ValueError("Expected one selection rectangle")
    return start, end, rectangle(polygons[0])


def matches_discovery(row, selection):
    """Use the stored MongoDB date convention and legacy bounding box overlap.

    PyMongo returns naive UTC datetimes by default. Treat aware datetimes
    consistently by converting to UTC before comparing calendar dates.
    Missing or malformed spatial metadata cannot establish a match.
    """
    timestamp = row.get("mission_start_time")
    if not isinstance(timestamp, datetime):
        return False
    start, end, area = selection
    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone(timezone.utc)
    if not start <= timestamp.date() <= end:
        return False
    try:
        return area.intersects(rectangle(row.get("flight_bounding_box_3857")))
    except (ValueError, GEOSException):
        return False
