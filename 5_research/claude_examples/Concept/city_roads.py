import os
import sys
import time
import math

import numpy as np

from qvl.qlabs import QuanserInteractiveLabs
from qvl.environment_outdoors import QLabsEnvironmentOutdoors
from qvl.basic_shape import QLabsBasicShape
from qvl.spline_line import QLabsSplineLine
from qvl.crosswalk import QLabsCrosswalk
from qvl.traffic_light import QLabsTrafficLight
from qvl.stop_sign import QLabsStopSign
from qvl.yield_sign import QLabsYieldSign
from qvl.roundabout_sign import QLabsRoundaboutSign
from qvl.traffic_cone import QLabsTrafficCone
from qvl.person import QLabsPerson

# ---------------------------------------------------------------------------
# Scene geometry constants (all in meters, full scale). Tune these first if
# anything looks the wrong size or in the wrong place once you see it live.
# ---------------------------------------------------------------------------

ROAD_WIDTH = 7.0                       # main road, one lane each way
MINOR_WIDTH = 5.0                      # side street width
SIDEWALK_WIDTH = 2.0
BOX_HALF = ROAD_WIDTH / 2.0            # half-width of the central intersection box

ARM_LENGTH = 25.0                      # north/east/south arm length from center
WEST_END_X = -26.0                     # west arm terminates into the roundabout hub
ROUNDABOUT_RING_WIDTH = 5.0
ROUNDABOUT_RING_RADIUS = 6.0           # centerline radius of the ring road
ROUNDABOUT_ISLAND_RADIUS = 3.0

# Each side street is an "L" with a rounded corner: it leaves its main road at
# right angles, runs out SIDE_LEG_IN, turns 90 degrees through a curve of
# SIDE_TURN_RADIUS, then carries on SIDE_LEG_OUT in the new direction. Meeting
# the main road square (rather than merging tangentially alongside it) keeps
# the junction compact -- the gap it needs in the main road's sidewalk is just
# the side street's own corridor width.
T_EAST_X = 15.0                        # east arm: where the side street leaves it
T_SOUTH_Y = -15.0                      # south arm: where the side street leaves it
SIDE_LEG_IN = 5.0
SIDE_TURN_RADIUS = 5.0
SIDE_LEG_OUT = 4.0

# Road + sidewalk half-width of a side street, i.e. how much room its corridor
# needs either side of its centerline.
SIDE_CORRIDOR_HALF = MINOR_WIDTH / 2 + SIDEWALK_WIDTH

GROUND_Z = 0.02                        # clearance above the world's own default ground plane,
                                        # to avoid z-fighting/flicker where our grass coincides
                                        # with it. Every flat/ground-level element below is
                                        # built on top of this offset.

CROSSWALK_OFFSET = 0.8                 # distance beyond the box edge to crosswalk center
STOP_LINE_OFFSET = 1.8                 # distance beyond the box edge to the stop line
MARK_CLEAR = BOX_HALF + 2.2            # lane markings resume beyond this distance

# Ordering approaching the box from either arm: box edge -> crosswalk -> stop
# line -> resumed lane markings. The stop line sits farther back than the
# crosswalk so a stopped vehicle never blocks pedestrians using it.

ASPHALT = [0.045, 0.045, 0.05]
SIDEWALK_COLOR = [0.62, 0.62, 0.58]
LANE_WHITE = [0.92, 0.92, 0.9]
LANE_YELLOW = [0.95, 0.82, 0.05]
GRASS = [0.20, 0.42, 0.16]
ISLAND_GREEN = [0.16, 0.38, 0.14]
ROOF_TRIM = [0.15, 0.15, 0.15]

# (quadrant_signs (sx, sy), local offset x, local offset y, footprint x, footprint y, height, color)
#
# Every footprint below is checked to clear the road + sidewalk corridor
# (near edge >= 6.5m from the crossroad centerline, i.e. >=1m past the
# sidewalk's outer edge at 5.5m) and, for the NE quadrant only, to also clear
# the two T-junction stub roads INCLUDING their own sidewalks (each stub's
# road+sidewalk corridor extends to its centerline +/- (MINOR_WIDTH/2 +
# SIDEWALK_WIDTH) = +/-4.5m, i.e. east stub corridor is x in [10.5, 19.5],
# north stub corridor is y in [10.5, 19.5]).
BUILDING_SPECS = [
    ((1, 1), 8.0, 10.0, 3, 3, 7.0, [0.75, 0.35, 0.25]),    # NE, west of the east side street's first leg
    ((1, 1), 22.0, 20.0, 3, 3, 5.0, [0.85, 0.78, 0.60]),   # NE, north of that street's second leg
    ((1, -1), 9.5, 8.5, 3, 3, 9.0, [0.55, 0.60, 0.65]),    # SE, north of the south side street's first leg
    ((1, -1), 18.5, 8.5, 4, 4, 5.0, [0.70, 0.55, 0.35]),   # SE
    ((-1, -1), 9.5, 9.5, 6, 6, 5.0, [0.90, 0.90, 0.85]),   # SW
    ((-1, -1), 18.5, 8.5, 5, 4, 6.5, [0.40, 0.45, 0.50]),  # SW
    ((-1, 1), 9.5, 9.5, 5, 5, 8.0, [0.55, 0.35, 0.30]),    # NW
    ((-1, 1), 18.5, 8.5, 4, 4, 3.5, [0.80, 0.80, 0.75]),   # NW
]

GREEN_TIME = 8.0
YELLOW_TIME = 3.0
ALL_RED_TIME = 1.5
WALK_SPEED = QLabsPerson.WALK


# ---------------------------------------------------------------------------
# Spline / geometry helpers
# ---------------------------------------------------------------------------

def spline_segment(obj, p0, p1, width, color, z=GROUND_Z, configuration=1):
    """Spawns a fresh spline actor and draws a straight segment between two
    world-space points. Configuration 1 (CURVE) is used throughout to match
    the convention used in the Splines tutorial. `z` is an absolute world
    height; callers stacking things above the ground should add GROUND_Z."""
    obj.spawn_degrees(location=[0, 0, 0], rotation=[0, 0, 0], scale=[1, 1, 1],
                       configuration=configuration, waitForConfirmation=True)
    obj.set_points(color=color,
                    pointList=[[p0[0], p0[1], z, width], [p1[0], p1[1], z, width]],
                    alignEndPointTangents=False, waitForConfirmation=True)


def spline_path(obj, points_xy, width, color, z=GROUND_Z, configuration=1):
    """Like spline_segment, but draws a whole multi-point path as a single
    spline actor. Because it's one continuous point list, the path cannot
    develop gaps between its pieces."""
    obj.spawn_degrees(location=[0, 0, 0], rotation=[0, 0, 0], scale=[1, 1, 1],
                       configuration=configuration, waitForConfirmation=True)
    obj.set_points(color=color,
                    pointList=[[p[0], p[1], z, width] for p in points_xy],
                    alignEndPointTangents=False, waitForConfirmation=True)


def arc_points(center, radius, start_deg, end_deg, num=12):
    """Points along a circular arc, in world coordinates."""
    pts = []
    for i in range(num + 1):
        angle = math.radians(start_deg + (end_deg - start_deg) * i / num)
        pts.append([center[0] + radius * math.cos(angle),
                    center[1] + radius * math.sin(angle)])
    return pts


DIRECTIONS = {'N': [0.0, 1.0], 'S': [0.0, -1.0], 'E': [1.0, 0.0], 'W': [-1.0, 0.0]}


def rot90(v, sign):
    """Rotates a 2D vector 90 degrees: sign +1 turns left, -1 turns right."""
    return [-sign * v[1], sign * v[0]]


def l_street_path(start, out_dir, leg_in, turn_sign, radius, leg_out, offset=0.0, num=12):
    """Centerline of an L-shaped street with a rounded corner: out from `start`
    along `out_dir` for `leg_in`, a 90 degree turn (`turn_sign` +1 left, -1
    right) of the given radius, then `leg_out` in the new direction.

    `offset` shifts the whole path sideways (positive = left of travel), which
    is how the sidewalks are drawn. Offsetting adjusts the corner radius to
    match, so the offset legs and the offset corner still meet exactly and the
    sidewalk stays continuous around the bend."""
    d = DIRECTIONS[out_dir]
    left = rot90(d, 1)
    turn = rot90(d, turn_sign)

    corner = [start[0] + d[0] * leg_in, start[1] + d[1] * leg_in]
    center = [corner[0] + turn[0] * radius, corner[1] + turn[1] * radius]

    leg_in_start = [start[0] + left[0] * offset, start[1] + left[1] * offset]
    leg_in_end = [corner[0] + left[0] * offset, corner[1] + left[1] * offset]

    # A left turn puts the centre on the left, so a left-offset path runs
    # inside it (smaller radius); a right turn is the mirror of that.
    offset_radius = radius - turn_sign * offset
    start_angle = math.degrees(math.atan2(leg_in_end[1] - center[1],
                                           leg_in_end[0] - center[0]))
    arc = arc_points(center, offset_radius, start_angle, start_angle + turn_sign * 90, num)

    exit_pt = arc[-1]
    leg_out_end = [exit_pt[0] + turn[0] * leg_out, exit_pt[1] + turn[1] * leg_out]

    return [leg_in_start] + arc + [leg_out_end]


def offset_points(p0, p1, distance):
    """Returns p0/p1 shifted perpendicular to the p0->p1 direction by `distance`."""
    a = np.array(p0, dtype=float)
    b = np.array(p1, dtype=float)
    d = b - a
    length = np.linalg.norm(d)
    n = np.array([-d[1], d[0]]) / length
    return (a + n * distance).tolist(), (b + n * distance).tolist()


def draw_dashed_line(obj, p0, p1, dash, gap, width, color, z=GROUND_Z + 0.02,
                      configuration=1):
    a = np.array(p0, dtype=float)
    b = np.array(p1, dtype=float)
    total = np.linalg.norm(b - a)
    if total <= 0:
        return
    direction = (b - a) / total
    pos = 0.0
    while pos < total:
        seg_end = min(pos + dash, total)
        spline_segment(obj, a + direction * pos, a + direction * seg_end, width, color, z,
                        configuration=configuration)
        pos += dash + gap


def draw_road_pavement(road, p0, p1, width):
    spline_segment(road, p0, p1, width, ASPHALT, z=GROUND_Z)


def draw_sidewalk_side(walk, p0, p1, offset):
    """Draws a single sidewalk strip parallel to p0->p1, offset perpendicular
    to it (positive = left side, negative = right side)."""
    a, b = offset_points(p0, p1, offset)
    spline_segment(walk, a, b, SIDEWALK_WIDTH, SIDEWALK_COLOR, z=GROUND_Z + 0.03)


def draw_sidewalks(walk, p0, p1, road_width):
    off = road_width / 2 + SIDEWALK_WIDTH / 2
    draw_sidewalk_side(walk, p0, p1, off)
    draw_sidewalk_side(walk, p0, p1, -off)


def draw_sidewalk_side_with_gap(walk, p0, p1, offset, gap_center, gap_half, min_piece=1.5):
    """Same as draw_sidewalk_side, but leaves a gap where a side street enters
    (gap_center/gap_half measured as distance along p0->p1 from p0). Pieces
    shorter than min_piece are dropped rather than left as stray slivers."""
    a = np.array(p0, dtype=float)
    b = np.array(p1, dtype=float)
    total = np.linalg.norm(b - a)
    direction = (b - a) / total

    gap_start = gap_center - gap_half
    gap_end = gap_center + gap_half

    if gap_start > min_piece:
        draw_sidewalk_side(walk, p0, (a + direction * gap_start).tolist(), offset)
    if total - gap_end > min_piece:
        draw_sidewalk_side(walk, (a + direction * gap_end).tolist(), p1, offset)


def draw_lane_markings(paint, p0, p1, road_width):
    e1, f1 = offset_points(p0, p1, road_width / 2 - 0.25)
    e2, f2 = offset_points(p0, p1, -(road_width / 2 - 0.25))
    spline_segment(paint, e1, f1, 0.12, LANE_WHITE, z=GROUND_Z + 0.02)
    spline_segment(paint, e2, f2, 0.12, LANE_WHITE, z=GROUND_Z + 0.02)
    draw_dashed_line(paint, p0, p1, dash=1.5, gap=1.5, width=0.12, color=LANE_YELLOW, z=GROUND_Z + 0.021)


# ---------------------------------------------------------------------------
# Multi-point polyline helpers. The helpers above all take a straight p0->p1
# segment, which is enough for hand-authored layouts; a road traced from real
# survey data curves, so these do the same jobs -- offsetting, trimming,
# dashing -- by walking an arbitrary point list's own arc length instead of
# assuming two points and one direction.
# ---------------------------------------------------------------------------

def polyline_length(points):
    pts = np.array(points, dtype=float)
    return float(np.linalg.norm(pts[1:] - pts[:-1], axis=1).sum())


def point_at_distance(points, distance):
    """The point `distance` meters along `points`, measured from its start
    and clamped to the path's own length."""
    pts = np.array(points, dtype=float)
    seg_lens = np.linalg.norm(pts[1:] - pts[:-1], axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total = cum[-1]
    distance = min(max(distance, 0.0), total)
    idx = int(min(max(np.searchsorted(cum, distance, side='right') - 1, 0), len(seg_lens) - 1))
    seg_len = seg_lens[idx] if seg_lens[idx] > 1e-9 else 1e-9
    t = (distance - cum[idx]) / seg_len
    return (pts[idx] + t * (pts[idx + 1] - pts[idx])).tolist()


def direction_at_distance(points, distance, eps=0.1):
    """Unit direction of travel at `distance` along `points`, from a small
    step either side -- works the same whether that point falls on a
    straight run or in the middle of a curve."""
    total = polyline_length(points)
    a = point_at_distance(points, max(distance - eps, 0.0))
    b = point_at_distance(points, min(distance + eps, total))
    d = np.array(b) - np.array(a)
    norm = np.linalg.norm(d)
    return (d / norm).tolist() if norm > 1e-9 else [1.0, 0.0]


def trim_polyline(points, start_clip, end_clip, min_piece=1.5):
    """Like surviving_segments, but for one multi-point path clipped at each
    end (e.g. back from a junction it runs into) rather than a straight
    segment split around blocked intervals. Returns None if what survives is
    shorter than min_piece."""
    pts = np.array(points, dtype=float)
    seg_lens = np.linalg.norm(pts[1:] - pts[:-1], axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total = cum[-1]
    start_clip = max(start_clip, 0.0)
    end_clip = max(end_clip, 0.0)
    if total - start_clip - end_clip < min_piece:
        return None

    end_dist = total - end_clip
    start_pt = point_at_distance(points, start_clip)
    end_pt = point_at_distance(points, end_dist)
    interior = [p.tolist() for p, c in zip(pts, cum) if start_clip < c < end_dist]

    result = [start_pt] + interior + [end_pt]
    cleaned = [result[0]]
    for p in result[1:]:
        if np.linalg.norm(np.array(p) - np.array(cleaned[-1])) > 1e-6:
            cleaned.append(p)
    return cleaned if len(cleaned) >= 2 else None


def resample_polyline(points, step):
    """The same path with its points evenly spaced, roughly `step` apart.

    Point SPACING, not point count, is what an interpolating spline needs to
    behave: a curve fitted through points that jump from millimetres to
    hundreds of metres apart bulges wildly between them, while the same curve
    through evenly spaced points stays on the path. l_street_path's arcs have
    always been drawn this way -- evenly spaced points, drawn as a CURVE --
    and they are the parts of the hand-authored scenes that render cleanly."""
    total = polyline_length(points)
    if total < 1e-9 or step <= 0:
        return [list(map(float, p)) for p in points]
    count = max(1, int(round(total / step)))
    return [point_at_distance(points, total * i / count) for i in range(count + 1)]


def offset_polyline(points, distance, corner_step_deg=20.0, miter_limit=4.0):
    """Like offset_points, but for a multi-point path: a true parallel offset,
    where every point stays `distance` from the centreline.

    Corners are the whole difficulty. On the OUTSIDE of a bend the exact
    offset is an arc of radius `distance` swept about the vertex, so that's
    what gets drawn. Mitring there instead -- running the two offset segments
    out until they meet -- puts the corner `distance / cos(half the turn)`
    from the bend, which balloons the sidewalk outward by metres on anything
    sharp. On the INSIDE the two offset segments overlap and their meeting
    point is the right answer, and it still sits `distance` from the
    centreline because its perpendicular foot lands back along the segment
    rather than on the vertex.

    Where a bend turns tighter than the offset distance the result still
    crosses itself, so any loop left over is resolved afterwards."""
    pts = np.array(points, dtype=float)
    seg_dirs = pts[1:] - pts[:-1]
    seg_lens = np.linalg.norm(seg_dirs, axis=1)
    seg_lens[seg_lens < 1e-9] = 1e-9
    normals = np.stack([-seg_dirs[:, 1], seg_dirs[:, 0]], axis=1) / seg_lens[:, None]

    out = [(pts[0] + normals[0] * distance).tolist()]
    for i in range(1, len(pts) - 1):
        out.extend(offset_corner(pts[i], normals[i - 1], normals[i], distance,
                                  corner_step_deg, miter_limit))
    out.append((pts[-1] + normals[-1] * distance).tolist())

    return dedupe_points(drop_self_intersections(dedupe_points(out)))


def dedupe_points(points, tolerance=1e-3):
    """Drops points that sit on top of their neighbour. Coincident points make
    a path's segment lengths span orders of magnitude, which leaves anything
    interpolating through it badly conditioned, and they carry no shape."""
    cleaned = [list(map(float, points[0]))]
    for point in points[1:]:
        if math.hypot(point[0] - cleaned[-1][0], point[1] - cleaned[-1][1]) > tolerance:
            cleaned.append(list(map(float, point)))
    return cleaned if len(cleaned) >= 2 else [list(map(float, p)) for p in points[:2]]


def offset_corner(vertex, n1, n2, distance, corner_step_deg=20.0, miter_limit=4.0):
    """The offset path's corner at one vertex: an arc round the outside of the
    bend, the meeting point of the two offset lines on the inside."""
    cross = float(n1[0] * n2[1] - n1[1] * n2[0])
    if abs(cross) < 1e-12 and float(np.dot(n1, n2)) > 0:
        return [(vertex + n1 * distance).tolist()]          # straight through

    if cross * distance < 0:                                 # outside: sweep an arc
        start = n1 * distance
        finish = n2 * distance
        a0 = math.atan2(start[1], start[0])
        a1 = math.atan2(finish[1], finish[0])
        sweep = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi
        if abs(math.degrees(sweep)) < 1e-3:
            return [(vertex + start).tolist()]
        steps = max(1, int(math.ceil(abs(math.degrees(sweep)) / corner_step_deg)))
        radius = abs(distance)
        return [(vertex + radius * np.array([math.cos(a0 + sweep * k / steps),
                                              math.sin(a0 + sweep * k / steps)])).tolist()
                for k in range(steps + 1)]

    bisector = n1 + n2                                       # inside: they meet
    length = np.linalg.norm(bisector)
    cos_half = float(np.dot(bisector / length, n1)) if length > 1e-9 else 0.0
    if cos_half < 1.0 / miter_limit:
        # Doubling back; the meeting point runs away to infinity, so cut square.
        return [(vertex + n1 * distance).tolist(), (vertex + n2 * distance).tolist()]
    return [(vertex + (bisector / length) * (distance / cos_half)).tolist()]


def simplify_polyline(points, tolerance):
    """Douglas-Peucker. Drops any point lying within `tolerance` of the line
    between the points either side, so a surveyed kerb line collapses to the
    few straight runs it is really made of. The endpoints are always kept,
    which is what keeps each road pinned to its junctions."""
    pts = [list(map(float, p)) for p in points]
    if len(pts) < 3:
        return pts

    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        lo, hi = stack.pop()
        if hi <= lo + 1:
            continue
        a, b = np.array(pts[lo]), np.array(pts[hi])
        span = b - a
        length = np.linalg.norm(span)
        worst, worst_at = -1.0, -1
        for i in range(lo + 1, hi):
            p = np.array(pts[i])
            if length < 1e-9:
                deviation = np.linalg.norm(p - a)
            else:
                t = np.clip(np.dot(p - a, span) / (length * length), 0.0, 1.0)
                deviation = np.linalg.norm(p - (a + t * span))
            if deviation > worst:
                worst, worst_at = deviation, i
        if worst > tolerance:
            keep[worst_at] = True
            stack.append((lo, worst_at))
            stack.append((worst_at, hi))
    return [p for p, k in zip(pts, keep) if k]


def drop_tight_corners(points, needed_radius, max_radius, max_passes=12):
    """Removes interior vertices whose corner the legs either side are too
    short to round at `needed_radius`, worst first, until every corner left
    can be.

    Straightening through a corner moves the road a little off its surveyed
    line, which is the trade made deliberately here: a corner too tight to
    round at the sidewalk's own offset cannot carry a sidewalk parallel round
    the inside of it, and a road that is a few metres off between junctions
    reads far better than a sidewalk that pinches into it."""
    pts = [list(map(float, p)) for p in points]
    for _ in range(max_passes):
        if len(pts) < 3:
            break
        arr = np.array(pts)
        legs = arr[1:] - arr[:-1]
        lengths = np.linalg.norm(legs, axis=1)
        lengths[lengths < 1e-9] = 1e-9
        directions = legs / lengths[:, None]

        tightest, tightest_at = None, None
        for i in range(1, len(pts) - 1):
            turn = math.acos(float(np.clip(np.dot(directions[i - 1], directions[i]), -1.0, 1.0)))
            if turn < 1e-6:
                continue
            room = 0.5 * min(lengths[i - 1], lengths[i])
            achievable = min(max_radius, room / math.tan(turn / 2.0))
            if achievable < needed_radius and (tightest is None or achievable < tightest):
                tightest, tightest_at = achievable, i
        if tightest_at is None:
            break
        pts.pop(tightest_at)
    return pts


def filleted_path(points, radius, offset=0.0, step_deg=12.0, min_radius=0.4):
    """`points` rebuilt as straight runs joined by circular arcs, shifted
    sideways by `offset` (positive = left of travel).

    This is l_street_path's trick generalised from one 90 degree corner to a
    chain of arbitrary ones, and the reason for it is the same: the offset
    path is CONSTRUCTED rather than derived by offsetting the finished path.
    Both share each corner's centre and differ only in radius, so an offset
    leg and its offset arc still meet exactly, at every corner, at any
    offset. A sidewalk built this way stays parallel to its road all the way
    round a bend and cannot pinch, balloon or knot the way an offset of an
    arbitrary polyline does.

    Each corner's radius is cut down where the legs either side are too short
    to fit it, and an inner arc is never allowed below `min_radius`."""
    pts = np.array(points, dtype=float)
    if len(pts) < 2:
        return [list(map(float, p)) for p in points]

    legs = pts[1:] - pts[:-1]
    leg_lengths = np.linalg.norm(legs, axis=1)
    leg_lengths[leg_lengths < 1e-9] = 1e-9
    directions = legs / leg_lengths[:, None]
    normals = np.stack([-directions[:, 1], directions[:, 0]], axis=1)

    out = [(pts[0] + normals[0] * offset).tolist()]
    for i in range(1, len(pts) - 1):
        d1, d2 = directions[i - 1], directions[i]
        cross = float(d1[0] * d2[1] - d1[1] * d2[0])
        turn = math.acos(float(np.clip(np.dot(d1, d2), -1.0, 1.0)))
        if turn < 1e-6 or abs(cross) < 1e-12:
            out.append((pts[i] + normals[i - 1] * offset).tolist())
            continue

        # Biggest arc the two legs can hold: its tangent runs back
        # radius*tan(turn/2) from the corner, and may take at most half of
        # the shorter leg so neighbouring corners never overlap.
        if turn > math.radians(179.0):
            # Doubling straight back: there is no corner to round, and no
            # bisector to place one on.
            out.extend(offset_corner(pts[i], normals[i - 1], normals[i], offset,
                                      step_deg, min_radius))
            continue

        room = 0.5 * min(leg_lengths[i - 1], leg_lengths[i])
        corner_radius = min(radius, room / math.tan(turn / 2.0))
        tangent = corner_radius * math.tan(turn / 2.0)

        sign = 1.0 if cross > 0 else -1.0           # +1 turning left
        centre = pts[i] - d1 * tangent + sign * normals[i - 1] * corner_radius
        # Where the corner turns tighter than the offset there is no room for
        # a full arc inside it; the offset then hugs the corner as tightly as
        # it can. Running the offset legs out to meet instead would throw the
        # corner clear of the road, which is worse.
        offset_radius = max(corner_radius - sign * offset, min_radius)

        from_centre = -sign * normals[i - 1]
        start_angle = math.atan2(from_centre[1], from_centre[0])
        sweep = sign * turn
        steps = max(1, int(math.ceil(math.degrees(turn) / step_deg)))
        for k in range(steps + 1):
            angle = start_angle + sweep * k / steps
            out.append((centre + offset_radius * np.array([math.cos(angle),
                                                            math.sin(angle)])).tolist())

    out.append((pts[-1] + normals[-1] * offset).tolist())
    return dedupe_points(out)


def segment_intersection(p1, p2, p3, p4):
    """Where segments p1->p2 and p3->p4 cross, or None if they don't (meeting
    only at an endpoint doesn't count)."""
    d1 = np.array(p2, dtype=float) - np.array(p1, dtype=float)
    d2 = np.array(p4, dtype=float) - np.array(p3, dtype=float)
    denominator = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(denominator) < 1e-12:
        return None
    dx, dy = p3[0] - p1[0], p3[1] - p1[1]
    t = (dx * d2[1] - dy * d2[0]) / denominator
    u = (dx * d1[1] - dy * d1[0]) / denominator
    if 1e-9 < t < 1 - 1e-9 and 1e-9 < u < 1 - 1e-9:
        return (np.array(p1, dtype=float) + t * d1).tolist()
    return None


def self_intersects(points):
    """Whether a path crosses itself anywhere."""
    for i in range(len(points) - 1):
        for j in range(i + 2, len(points) - 1):
            if segment_intersection(points[i], points[i + 1],
                                     points[j], points[j + 1]) is not None:
                return True
    return False


def drop_self_intersections(points):
    """Resolves a loop the path makes over itself, which an offset picks up
    where a bend turns tighter than the offset distance.

    A crossing splits the path into the loop between the two crossing
    segments and the through-path either side of it, and the fix is to keep
    whichever of the two carries more length. Always discarding the loop
    looks right for a little knot at a corner, but a road that closes on
    itself -- a cul-de-sac ring hung off a stem -- crosses near where the
    stem meets the ring, and there the loop IS the sidewalk: discarding it
    throws away the whole ring and keeps two stubs."""
    pts = [list(map(float, p)) for p in points]
    spliced = True
    while spliced:
        spliced = False
        for i in range(len(pts) - 1):
            for j in range(i + 2, len(pts) - 1):
                crossing = segment_intersection(pts[i], pts[i + 1], pts[j], pts[j + 1])
                if crossing is None:
                    continue
                loop = [crossing] + pts[i + 1:j + 1] + [crossing]
                through = pts[:i + 1] + [crossing] + pts[j + 1:]
                pts = loop if polyline_length(loop) > polyline_length(through) else through
                spliced = True
                break
            if spliced:
                break
    return pts


def draw_dashed_polyline(obj, points, dash, gap, width, color, z=GROUND_Z + 0.02,
                          configuration=1):
    """Like draw_dashed_line, but for a multi-point path. Each dash is still
    drawn as a straight chord, which is invisible at these dash lengths
    against how gently a real road curves between its survey points."""
    total = polyline_length(points)
    if total <= 0:
        return
    pos = 0.0
    while pos < total:
        seg_end = min(pos + dash, total)
        spline_segment(obj, point_at_distance(points, pos), point_at_distance(points, seg_end),
                        width, color, z, configuration=configuration)
        pos += dash + gap


def fill_disc(obj, center, radius, color, z, num_points=24):
    """A solid filled circle: the same ring trick build_roundabout uses for
    its ring road, just widened until the hole in the middle closes up."""
    obj.spawn_degrees(location=[center[0], center[1], z], rotation=[0, 0, 0],
                       scale=[1, 1, 1], configuration=1, waitForConfirmation=True)
    obj.circle_from_center(radius=radius / 2, lineWidth=radius, color=color,
                            numSplinePoints=num_points, waitForConfirmation=True)


# ---------------------------------------------------------------------------
# Scene construction
# ---------------------------------------------------------------------------

def build_ground(qlabs):
    ground = QLabsBasicShape(qlabs)
    ground.spawn_degrees(location=[0, 0, GROUND_Z - 0.1], rotation=[0, 0, 0],
                          scale=[130, 130, 0.2], configuration=ground.SHAPE_CUBE,
                          waitForConfirmation=True)
    ground.set_material_properties(color=GRASS, roughness=0.9, metallic=False)


def side_street_gap(junction_coord, path_start, path_sign=1, margin=0.3):
    """Returns (gap_center, gap_half) for draw_sidewalk_side_with_gap: the gap a
    side street needs in the main road's sidewalk where it joins. Because the
    side street meets the main road square, that gap is just its own corridor
    width. `path_start` is where the sidewalk's path begins and `path_sign`
    which way it advances from there."""
    return ((junction_coord - path_start) * path_sign, SIDE_CORRIDOR_HALF + margin)


def build_main_roads(qlabs, road, walk, paint):
    # Full-length north/south road (also fills the central intersection box).
    ns_p0 = [0.0, -ARM_LENGTH]
    ns_p1 = [0.0, ARM_LENGTH]
    draw_road_pavement(road, ns_p0, ns_p1, ROAD_WIDTH)

    ns_off = ROAD_WIDTH / 2 + SIDEWALK_WIDTH / 2
    # North arm: nothing branches off it, so both sides run uninterrupted.
    draw_sidewalks(walk, [0.0, BOX_HALF], ns_p1, ROAD_WIDTH)

    # South arm, drawn from the intersection outward so gap distances are
    # measured from the intersection. Its west side is plain; its east side is
    # swept by the south side street's curve, so leave a gap clear of it.
    south_start = [0.0, -BOX_HALF]
    draw_sidewalk_side(walk, south_start, ns_p0, -ns_off)
    south_gap = side_street_gap(T_SOUTH_Y, -BOX_HALF, path_sign=-1)
    draw_sidewalk_side_with_gap(walk, south_start, ns_p0, ns_off,
                                 gap_center=south_gap[0], gap_half=south_gap[1])
    draw_lane_markings(paint, [0.0, MARK_CLEAR], ns_p1, ROAD_WIDTH)
    draw_lane_markings(paint, ns_p0, [0.0, -MARK_CLEAR], ROAD_WIDTH)

    # Full-length east/west road (west end feeds the roundabout hub).
    ew_p0 = [WEST_END_X, 0.0]
    ew_p1 = [ARM_LENGTH, 0.0]
    draw_road_pavement(road, ew_p0, ew_p1, ROAD_WIDTH)

    ew_off = ROAD_WIDTH / 2 + SIDEWALK_WIDTH / 2
    # South side of the east arm: plain, no side street crosses it.
    draw_sidewalk_side(walk, [BOX_HALF, 0.0], ew_p1, -ew_off)
    # North side of the east arm: the east side street's curve sweeps across
    # this sidewalk's line, so leave a gap wide enough to clear it.
    ew_gap = side_street_gap(T_EAST_X, BOX_HALF)
    draw_sidewalk_side_with_gap(walk, [BOX_HALF, 0.0], ew_p1, ew_off,
                                 gap_center=ew_gap[0], gap_half=ew_gap[1])
    draw_sidewalks(walk, [WEST_END_X + ROUNDABOUT_RING_RADIUS, 0.0], [-BOX_HALF, 0.0], ROAD_WIDTH)
    draw_lane_markings(paint, [MARK_CLEAR, 0.0], ew_p1, ROAD_WIDTH)
    draw_lane_markings(paint, [WEST_END_X + ROUNDABOUT_RING_RADIUS, 0.0], [-MARK_CLEAR, 0.0], ROAD_WIDTH)


def build_side_street(qlabs, start, out_dir, turn_sign, width):
    """Builds an L-shaped side street off a main road: out at right angles,
    around a rounded corner, then on in the new direction. Pavement and both
    sidewalks are each drawn as a single continuous spline running the whole
    L, so no piece of it can end up detached from its neighbours."""
    def path(offset):
        return l_street_path(start, out_dir, SIDE_LEG_IN, turn_sign,
                              SIDE_TURN_RADIUS, SIDE_LEG_OUT, offset=offset)

    road = QLabsSplineLine(qlabs)
    centerline = path(0.0)
    spline_path(road, centerline, width, ASPHALT, z=GROUND_Z)

    sidewalk_offset = width / 2 + SIDEWALK_WIDTH / 2
    for side in (sidewalk_offset, -sidewalk_offset):
        walk = QLabsSplineLine(qlabs)
        spline_path(walk, path(side), SIDEWALK_WIDTH, SIDEWALK_COLOR, z=GROUND_Z + 0.03)

    # Dashed centre line along the two straight legs (skipping the bend).
    paint = QLabsSplineLine(qlabs)
    corner_entry = centerline[1]
    corner_exit = centerline[-2]
    draw_dashed_line(paint, centerline[0], corner_entry, dash=1.5, gap=1.5,
                      width=0.12, color=LANE_YELLOW, z=GROUND_Z + 0.021)
    draw_dashed_line(paint, corner_exit, centerline[-1], dash=1.5, gap=1.5,
                      width=0.12, color=LANE_YELLOW, z=GROUND_Z + 0.021)


def build_roundabout(qlabs, road):
    center_x, center_y = WEST_END_X, 0.0
    ring = QLabsSplineLine(qlabs)
    ring.spawn_degrees(location=[center_x, center_y, GROUND_Z], rotation=[0, 0, 0],
                        scale=[1, 1, 1], configuration=1, waitForConfirmation=True)
    ring.circle_from_center(radius=ROUNDABOUT_RING_RADIUS, lineWidth=ROUNDABOUT_RING_WIDTH,
                             color=ASPHALT, numSplinePoints=24, waitForConfirmation=True)

    lane_ring = QLabsSplineLine(qlabs)
    lane_ring.spawn_degrees(location=[center_x, center_y, GROUND_Z + 0.021], rotation=[0, 0, 0],
                             scale=[1, 1, 1], configuration=1, waitForConfirmation=True)
    lane_ring.circle_from_center(radius=ROUNDABOUT_RING_RADIUS, lineWidth=0.12,
                                  color=LANE_YELLOW, numSplinePoints=24, waitForConfirmation=True)

    # Raised clear of the road surface so the solid cylinder base doesn't
    # coincide with the ground/road plane and z-fight.
    island_height = 0.3
    island = QLabsBasicShape(qlabs)
    island.spawn_degrees(location=[center_x, center_y, GROUND_Z + 0.08 + island_height / 2], rotation=[0, 0, 0],
                          scale=[ROUNDABOUT_ISLAND_RADIUS * 2, ROUNDABOUT_ISLAND_RADIUS * 2, island_height],
                          configuration=island.SHAPE_CYLINDER, waitForConfirmation=True)
    island.set_material_properties(color=ISLAND_GREEN, roughness=0.9, metallic=False)

    # Placed beyond the road's sidewalk (not in a travel lane) on the
    # approach, as an advance warning before the roundabout.
    roundabout_sign = QLabsRoundaboutSign(qlabs)
    roundabout_sign.spawn_degrees(
        location=[center_x + ROUNDABOUT_RING_RADIUS + ROUNDABOUT_RING_WIDTH / 2 + 1.5,
                  ROAD_WIDTH / 2 + SIDEWALK_WIDTH + 0.5, GROUND_Z],
        rotation=[0, 0, 180], scale=[1, 1, 1], waitForConfirmation=True)

    cone = QLabsTrafficCone(qlabs)
    for a in (-1.0, 1.0):
        cone.spawn_degrees(
            location=[center_x, center_y + a * (ROUNDABOUT_RING_RADIUS + ROUNDABOUT_RING_WIDTH / 2 - 0.3), GROUND_Z],
            rotation=[0, 0, 0], scale=[1, 1, 1], waitForConfirmation=True)


def build_main_intersection(qlabs):
    # Raised above the sidewalk (GROUND_Z + 0.03) so the crosswalk's outer
    # edge, which butts right up against the sidewalk, renders on top of it
    # instead of being partially hidden underneath it.
    crosswalk_z = GROUND_Z + 0.035
    crosswalk = QLabsCrosswalk(qlabs)
    cw = CROSSWALK_OFFSET + BOX_HALF
    crosswalk.spawn_degrees(location=[0.0, cw, crosswalk_z], rotation=[0, 0, 0], scale=[1, 1, 1],
                             configuration=0, waitForConfirmation=True)
    crosswalk.spawn_degrees(location=[0.0, -cw, crosswalk_z], rotation=[0, 0, 0], scale=[1, 1, 1],
                             configuration=0, waitForConfirmation=True)
    crosswalk.spawn_degrees(location=[cw, 0.0, crosswalk_z], rotation=[0, 0, 90], scale=[1, 1, 1],
                             configuration=0, waitForConfirmation=True)
    crosswalk.spawn_degrees(location=[-cw, 0.0, crosswalk_z], rotation=[0, 0, 90], scale=[1, 1, 1],
                             configuration=0, waitForConfirmation=True)

    paint = QLabsSplineLine(qlabs)
    sl = BOX_HALF + STOP_LINE_OFFSET
    spline_segment(paint, [-BOX_HALF, sl], [BOX_HALF, sl], 0.35, LANE_WHITE, z=GROUND_Z + 0.022)
    spline_segment(paint, [-BOX_HALF, -sl], [BOX_HALF, -sl], 0.35, LANE_WHITE, z=GROUND_Z + 0.022)
    spline_segment(paint, [sl, -BOX_HALF], [sl, BOX_HALF], 0.35, LANE_WHITE, z=GROUND_Z + 0.022)
    spline_segment(paint, [-sl, -BOX_HALF], [-sl, BOX_HALF], 0.35, LANE_WHITE, z=GROUND_Z + 0.022)

    setback = BOX_HALF + 0.8
    lights = {
        'N': QLabsTrafficLight(qlabs),  # controls southbound traffic from the north arm
        'S': QLabsTrafficLight(qlabs),  # controls northbound traffic from the south arm
        'E': QLabsTrafficLight(qlabs),  # controls westbound traffic from the east arm
        'W': QLabsTrafficLight(qlabs),  # controls eastbound traffic from the west arm
    }
    # Rotations are flipped 180 degrees from the geometric "faces into the
    # intersection" guess -- the asset's front face points the other way.
    lights['S'].spawn_degrees(location=[setback, setback, GROUND_Z], rotation=[0, 0, 0],
                               scale=[1, 1, 1], waitForConfirmation=True)
    lights['N'].spawn_degrees(location=[-setback, -setback, GROUND_Z], rotation=[0, 0, 180],
                               scale=[1, 1, 1], waitForConfirmation=True)
    lights['W'].spawn_degrees(location=[-setback, setback, GROUND_Z], rotation=[0, 0, 90],
                               scale=[1, 1, 1], waitForConfirmation=True)
    lights['E'].spawn_degrees(location=[setback, -setback, GROUND_Z], rotation=[0, 0, -90],
                               scale=[1, 1, 1], waitForConfirmation=True)

    ns_lights = [lights['N'], lights['S']]
    ew_lights = [lights['E'], lights['W']]

    edge = BOX_HALF + SIDEWALK_WIDTH / 2 + 0.3
    person_z = GROUND_Z + 1.0
    ns_crossings = [
        {'person': QLabsPerson(qlabs), 'a': [-edge, cw, person_z], 'b': [edge, cw, person_z], 'at_a': True},
        {'person': QLabsPerson(qlabs), 'a': [-edge, -cw, person_z], 'b': [edge, -cw, person_z], 'at_a': True},
    ]
    ew_crossings = [
        {'person': QLabsPerson(qlabs), 'a': [cw, -edge, person_z], 'b': [cw, edge, person_z], 'at_a': True},
        {'person': QLabsPerson(qlabs), 'a': [-cw, -edge, person_z], 'b': [-cw, edge, person_z], 'at_a': True},
    ]
    for c in ns_crossings + ew_crossings:
        start = c['a']
        c['person'].spawn_degrees(location=start, rotation=[0, 0, 0], scale=[1, 1, 1],
                                   configuration=0, waitForConfirmation=True)

    return ns_lights, ew_lights, ns_crossings, ew_crossings


def build_t_intersection_stop(qlabs):
    # Leaves the EW road's north edge heading north, then bends right to head
    # east.
    build_side_street(qlabs, [T_EAST_X, BOX_HALF], 'N', turn_sign=-1, width=MINOR_WIDTH)

    half_minor = MINOR_WIDTH / 2
    stop_y = BOX_HALF + STOP_LINE_OFFSET

    paint = QLabsSplineLine(qlabs)
    spline_segment(paint, [T_EAST_X - half_minor, stop_y], [T_EAST_X + half_minor, stop_y],
                    0.3, LANE_WHITE, z=GROUND_Z + 0.022)

    stop_sign = QLabsStopSign(qlabs)
    stop_sign.spawn_degrees(location=[T_EAST_X + half_minor + 0.8, stop_y, GROUND_Z],
                             rotation=[0, 0, -90], scale=[1, 1, 1], waitForConfirmation=True)


def build_t_intersection_yield(qlabs):
    # Leaves the NS road's east edge heading east, then bends right to head
    # south.
    build_side_street(qlabs, [BOX_HALF, T_SOUTH_Y], 'E', turn_sign=-1, width=MINOR_WIDTH)

    half_minor = MINOR_WIDTH / 2
    yield_x = BOX_HALF + STOP_LINE_OFFSET

    paint = QLabsSplineLine(qlabs)
    draw_dashed_line(paint, [yield_x, T_SOUTH_Y - half_minor], [yield_x, T_SOUTH_Y + half_minor],
                      dash=0.3, gap=0.2, width=0.3, color=LANE_WHITE, z=GROUND_Z + 0.022)

    yield_sign = QLabsYieldSign(qlabs)
    yield_sign.spawn_degrees(location=[yield_x, T_SOUTH_Y + half_minor + 0.8, GROUND_Z],
                              rotation=[0, 0, 180], scale=[1, 1, 1], waitForConfirmation=True)


def build_buildings(qlabs):
    shape = QLabsBasicShape(qlabs)
    for (sx, sy), ox, oy, sizex, sizey, height, color in BUILDING_SPECS:
        cx = sx * ox
        cy = sy * oy
        shape.spawn_degrees(location=[cx, cy, GROUND_Z + height / 2], rotation=[0, 0, 0],
                             scale=[sizex, sizey, height], configuration=shape.SHAPE_CUBE,
                             waitForConfirmation=True)
        shape.set_material_properties(color=color, roughness=0.6, metallic=False)

        shape.spawn_degrees(location=[cx, cy, GROUND_Z + height + 0.1], rotation=[0, 0, 0],
                             scale=[sizex * 0.9, sizey * 0.9, 0.2], configuration=shape.SHAPE_CUBE,
                             waitForConfirmation=True)
        shape.set_material_properties(color=ROOF_TRIM, roughness=0.8, metallic=False)

    # A couple of accent rooftop features for visual variety, sitting on top
    # of the NW corner building (peaked roof) and the SE corner building
    # (small rooftop tower).
    shape.spawn_degrees(location=[-9.5, 9.5, GROUND_Z + 8.0 + 0.6], rotation=[0, 0, 0],
                         scale=[1.6, 1.6, 1.2], configuration=shape.SHAPE_CONE,
                         waitForConfirmation=True)
    shape.set_material_properties(color=[0.4, 0.15, 0.12], roughness=0.5, metallic=False)

    shape.spawn_degrees(location=[18.5, -8.5, GROUND_Z + 5.0 + 1.5], rotation=[0, 0, 0],
                         scale=[1.2, 1.2, 3.0], configuration=shape.SHAPE_CYLINDER,
                         waitForConfirmation=True)
    shape.set_material_properties(color=[0.5, 0.55, 0.6], roughness=0.3, metallic=True)


# ---------------------------------------------------------------------------
# Runtime control: traffic light cycling + pedestrian crossings
# ---------------------------------------------------------------------------

def set_group_color(lights, color):
    for light in lights:
        light.set_color(color, waitForConfirmation=False)


def send_crossings(crossings):
    for c in crossings:
        target = c['b'] if c['at_a'] else c['a']
        c['person'].move_to(location=target, speed=WALK_SPEED, waitForConfirmation=False)
        c['at_a'] = not c['at_a']


def run_intersection_forever(ns_lights, ew_lights, ns_crossings, ew_crossings):
    RED, YELLOW, GREEN = QLabsTrafficLight.COLOR_RED, QLabsTrafficLight.COLOR_YELLOW, QLabsTrafficLight.COLOR_GREEN

    set_group_color(ns_lights, GREEN)
    set_group_color(ew_lights, RED)

    print("Traffic control running. Press Ctrl+C to stop and leave the scene in place.")
    try:
        while True:
            # Phase 1: NS green / EW red -> safe for the east/west crosswalks.
            set_group_color(ns_lights, GREEN)
            set_group_color(ew_lights, RED)
            send_crossings(ew_crossings)
            time.sleep(GREEN_TIME)

            set_group_color(ns_lights, YELLOW)
            time.sleep(YELLOW_TIME)

            set_group_color(ns_lights, RED)
            time.sleep(ALL_RED_TIME)

            # Phase 2: EW green / NS red -> safe for the north/south crosswalks.
            set_group_color(ew_lights, GREEN)
            set_group_color(ns_lights, RED)
            send_crossings(ns_crossings)
            time.sleep(GREEN_TIME)

            set_group_color(ew_lights, YELLOW)
            time.sleep(YELLOW_TIME)

            set_group_color(ew_lights, RED)
            time.sleep(ALL_RED_TIME)
    except KeyboardInterrupt:
        print("\nStopping traffic control. The scene remains in QLabs.")


def main():
    os.system('cls' if os.name == 'nt' else 'clear')
    qlabs = QuanserInteractiveLabs()

    print("Connecting to QLabs...")
    if not qlabs.open("localhost"):
        print("Unable to connect to QLabs")
        return

    print("Connected")

    qlabs.destroy_all_spawned_actors()

    env = QLabsEnvironmentOutdoors(qlabs)
    env.set_time_of_day(14.0)
    env.set_weather_preset(env.CLEAR_SKIES)

    build_ground(qlabs)

    road = QLabsSplineLine(qlabs)
    walk = QLabsSplineLine(qlabs)
    paint = QLabsSplineLine(qlabs)
    build_main_roads(qlabs, road, walk, paint)

    build_roundabout(qlabs, road)

    build_t_intersection_stop(qlabs)
    build_t_intersection_yield(qlabs)

    ns_lights, ew_lights, ns_crossings, ew_crossings = build_main_intersection(qlabs)

    build_buildings(qlabs)

    print("Scene built. Starting traffic light cycle and pedestrian crossings...")
    run_intersection_forever(ns_lights, ew_lights, ns_crossings, ew_crossings)

    qlabs.close()
    print('Done!')


if __name__ == "__main__":
    main()
