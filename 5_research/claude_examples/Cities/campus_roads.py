"""Road geometry for campus_scene.py: any fetched road network, drawn in QLabs.

Takes the roads fetch_campus.py writes and turns them into something a
lane-keeping stack can drive -- simplified, filleted, with junctions,
pavements, markings, crossings and signs -- then draws it. campus_scene.py
adds the buildings and traffic and picks the site; this does the roads.

This began as the Southampton-only city_roads_southampton.py, the first
scene built from real OSM data rather than a hand-authored layout, and much
of the reasoning in the comments was worked out against that campus.

Unlike city_roads.py / city_roads_large.py, the layout here isn't known in
advance -- roads meet at whatever angle and however many other roads happen
to share that point in real life, so this can't reuse the hand-fitted
per-intersection code those two use. Instead it works generically over the
graph:

  * The network is simplified for driving first: each junction cluster
    becomes one junction, each pair of one-way carriageways one two-way road
    down their midline, and each named road one lane count along its length.
  * Consecutive road segments that just pass through a plain junction-free
    point (a survey vertex, or a name change with nothing branching off) are
    merged into one continuous "link" and drawn as a single spline actor.
  * Every node where 3+ roads actually meet is a junction: sidewalks and lane
    markings on each approach are trimmed back from it, paving covers the gap
    between them, and crossings are laid across the arms that carry them.
  * Junction control comes from OSM's stop and traffic_signals tags where
    they exist, and otherwise from road class: minor approaches give way,
    ranked by class and, on a tie, by which name most of the junction's roads
    share. A node tagged mini_roundabout gets a painted circle.
  * Markings follow the site's convention, set by campus_scene.py from
    DRIVES_ON_LEFT: a white centre line in the UK, yellow in North America,
    and only on roads of a class that carries one.
"""

import json
import math
from collections import Counter

import numpy as np

from qvl.spline_line import QLabsSplineLine
from qvl.stop_sign import QLabsStopSign
from qvl.yield_sign import QLabsYieldSign
from qvl.traffic_light import QLabsTrafficLight

import concept_path  # noqa: F401  (puts ../Concept on the path)
from city_roads import (
    ROAD_WIDTH, MINOR_WIDTH, SIDEWALK_WIDTH, GROUND_Z,
    CROSSWALK_OFFSET, STOP_LINE_OFFSET, MARK_CLEAR, BOX_HALF,
    ASPHALT, SIDEWALK_COLOR, LANE_WHITE, LANE_YELLOW,
    spline_segment, spline_path, draw_dashed_line,
    point_at_distance, direction_at_distance, trim_polyline, polyline_length,
    simplify_polyline, drop_tight_corners, filleted_path, self_intersects,
    resample_polyline, draw_dashed_polyline, fill_disc,
)

# ---------------------------------------------------------------------------
# Data / layout
# ---------------------------------------------------------------------------

# Real road width by OSM highway classification; anything not listed falls
# back to MINOR_WIDTH. Matched loosely to what these tags mean on the ground
# rather than to any lane count in the data (which is patchy/inconsistent).
WIDTH_BY_HIGHWAY = {
    "motorway": ROAD_WIDTH, "trunk": ROAD_WIDTH, "primary": ROAD_WIDTH,
    "secondary": 6.5, "tertiary": 6.0, "unclassified": 5.5,
    "residential": MINOR_WIDTH, "living_street": 4.5, "service": 4.0,
}

# Relative priority by road class, for deciding which approach at a junction
# gets the right of way (and so which others give way to it).
PRIORITY_RANK = {
    "motorway": 4, "trunk": 4, "primary": 3, "secondary": 3, "tertiary": 2,
    "unclassified": 1, "residential": 1, "living_street": 0, "service": 0,
}

# Which roads carry a centre line. UK practice, which is what's on the ground
# here: classified roads get one, ordinary residential streets get nothing but
# kerbs. Decided per merged link off the highest class in the chain, because
# OSM tags a single road inconsistently across its length -- University Road
# is recorded as part residential and part unclassified, and half-marking it
# would look like a data glitch rather than a road.
MARKED_CLASSES = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified"}
# North America: tertiary and above. "unclassified" there is how industrial
# and business-park streets get tagged -- Spy Court, outside Quanser -- and
# they carry no paint. The UK set keeps it because Southampton's University
# Road is tagged unclassified and is marked.
NA_MARKED_CLASSES = {"motorway", "trunk", "primary", "secondary", "tertiary"}


def marked_classes():
    return MARKED_CLASSES if DRIVES_ON_LEFT else NA_MARKED_CLASSES


# Roads a site marks whatever their class, from campus_sites.py "marked_roads",
# set by campus_scene.py. Waterloo's Ring Road is tagged unclassified and
# has a yellow centre line.
EXTRA_MARKED_NAMES = set()

# Node highway tags that mean "this is a controlled junction" even if only
# two roads meet there (plain survey vertices are untagged).
CONTROL_TAGS = {"traffic_signals", "stop", "mini_roundabout", "roundabout", "give_way"}
RING_JUNCTIONS = {"roundabout", "circular"}    # edge junction= tags of a ring road

# A link this short between two junctions is not a road, it is the gap
# between two OSM nodes of what a driver sees as ONE junction: a dual
# carriageway meeting a cross street is four nodes in a 10 m square, joined
# by 9 m stubs. Each stub used to get crossings, give-way lines and signs at
# both ends, all landing on top of one another in the middle. Nothing is
# painted on a stub; the junction's real arms carry it all.
STUB_LINK_M = 20.0

# Where a road parts into its two carriageways, both links leave one node a
# few degrees apart and each one's own jog sideways is under the simplifying
# tolerance -- so both collapse to straight chords from the shared node and
# overlap for 120 m as a long sliver (Woodbine Avenue, south of the campus:
# 10 m apart within 20 m in the survey, 6 m apart only after 120 m as
# drawn). Two links leaving a node this close in direction that are still
# not clear of each other at the check station are re-simplified from their
# raw points at a tolerance fine enough to keep the jog.
FORK_ANGLE_DEG = 25.0

# Dual carriageways. Each one-way carriageway used to draw its own inner
# pavement, and the "median" was those two butted together: where the
# carriageways run closer than two pavements need (Woodbine Avenue: 9.1 m
# between centrelines against the 10.5 m two pavements need) they overlap by
# a different amount at every point, so the strip swells, narrows, tapers
# into wedges and ends at two different trims. Instead, twins lose their
# inner pavements and one median fills exactly the kerb-to-kerb gap.
#
# Up to 12 m, not up to two pavement widths. Stopping at 4 m -- where two
# pavements just touch, so the handover is seamless -- was the first version,
# and it drew two pavements with grass between wherever twins ran further
# apart than that: Woodbine north of Apple Creek at 7 m. Nobody walks down
# the middle of a dual carriageway, and wherever the gap wandered across
# 4 m the median kept switching style. Beyond 12 m the roads have separated
# for good and get their own pavements back.
MEDIAN_MAX_KERB_GAP = 12.0
# Narrower than this the carriageways have merged. Small, so a median tapers
# to a nose the way a real one does: at 1 m the last metre of gap between
# converging carriageways showed as a sliver of grass.
MEDIAN_MIN_WIDTH = 0.2
# Twins run within ~37 degrees of each other. 25 was too tight: where a
# carriageway jogs in to meet its twin the last few metres converge more
# steeply than that, and the median stopped short of the nose.
TWIN_PARALLEL_COS = 0.8
TWIN_ACROSS_MAX_COS = 0.5      # ...and side by side, not end to end
MIN_WALK_RUN_M = 3.0           # a scrap of pavement shorter than this is dropped
FORK_CHECK_STATION_M = 30.0
FORK_SIMPLIFY_TOLERANCE = 1.5

# Which kerb the signs and lights stand on: the driver's near side. UK
# campuses drive on the left; the North American sites do not. Set per site
# by campus_scene.py from campus_sites.py.
DRIVES_ON_LEFT = True

# Mapped crossings and stop signs for the site being built, from
# fetch_campus.py; set by campus_scene.py. None or empty: rules only.
CONTROL_POINTS = None
POINT_REACH_M = 40.0          # how far up an approach a mapped point can belong to it
POINT_LATERAL_M = 4.0         # ...and how far off its kerb
MARKED_CROSSING_TYPES = {"traffic_signals", "marked", "zebra", "uncontrolled"}
POST_SETBACK = 0.8            # how far off the kerb a sign or light stands

# Signs face the traffic they control at the approach's outward heading plus
# this. It reproduces both hand-placed signs in city_roads.py (stop from the
# north at yaw -90, give-way from the east at yaw 180); the previous rule,
# yaw = -heading, had east-west give-way signs facing away.
SIGN_FACING_OFFSET_DEG = 180.0

# The traffic light, as photographed by calibrate_traffic_light.py: at yaw 0
# its lamps face -y and its arm reaches about 3 m toward -x off a 4.6 m pole.
# So seen from the driver it faces, the arm reaches to the driver's LEFT --
# the pole stands on their right-hand kerb and the head hangs over their
# lanes. It was first placed as if the lamps faced +x, which laid every arm
# along the kerb toward the junction instead of out over the road.
LIGHT_ARM_M = 3.0

# ...except these, which need three arms to mean anything. Where the extract
# has clipped an arm away, OSM's tag survives on what's left as an ordinary
# bend, and taking it at face value paints a roundabout in the middle of a
# corner -- a white disc sitting on a road that just turns.
ROUNDABOUT_TAGS = {"mini_roundabout", "roundabout"}

# How the ribbons are drawn, and at what point spacing. These two go together.
#
# CURVE fits a smooth spline through the points. That bulges badly -- 19 m off
# the path here -- when the points are unevenly spaced, which is what the long
# white arcs sweeping across the grass were. LINEAR avoids that by drawing
# straight between the points, but it renders a ribbon poorly wherever the
# path changes direction: everything past the kink comes out skewed, widening
# into a flap the further it goes, which is what the wedges at corners were.
#
# Resampling to an even spacing removes CURVE's reason to misbehave -- the
# worst segment-length ratio drops from 369x to 1.1x and the bulge with it, to
# under 0.3 m. That is also exactly how l_street_path has always drawn its
# arcs (evenly spaced points, CURVE), and those are the parts of the
# hand-authored scenes that have always rendered cleanly.
#
# If corners ever start bulging again rather than flapping, this is the pair
# to reach for: drop back to LINEAR, or resample finer.
PATH_CONFIG = QLabsSplineLine.CURVE
RESAMPLE_STEP = 3.0                     # metres between points on a drawn path
LINEAR = QLabsSplineLine.LINEAR         # still used for the 2-point dash segments

MARK_GAP = MARK_CLEAR - BOX_HALF        # how far past a junction's edge lane markings resume
CENTRE_DASH, CENTRE_GAP = 2.0, 4.0      # UK centre line: short mark, long gap

# Every road is redrawn as straight runs joined by arcs of CORNER_RADIUS,
# after the surveyed geometry is thinned to the runs it is really made of.
# A road ends up a little off its true line between junctions -- the
# junctions themselves stay put -- and in exchange the road, both sidewalks
# and the lane markings are all built from the same construction and stay
# exactly parallel. Raise SIMPLIFY_TOLERANCE for straighter, more schematic
# roads; lower it to track the survey more closely.
SIMPLIFY_TOLERANCE = 6.0
# ...but never coarser than this fraction of the link's own length. A flat 6 m
# is 16% of a 37 m link, enough to flatten it to a straight line -- and where
# that link is a slip road curving away from the road beside it, losing the
# curve is what turns a 9.5 m overlap into a 22 m wedge of asphalt lying past
# the fork. Costs 5 extra shape points across the whole scene.
SIMPLIFY_LENGTH_RATIO = 12.0
LOOP_SIMPLIFY_TOLERANCE = 1.0           # a road looping back to its own junction
CORNER_RADIUS = 12.0
CROSSING_CLEARANCE = 4.0                # room an approach needs past the crossing
# The crosswalk asset, as measured by calibrate_crosswalk.py against markers
# at known positions: at scale 1 it is 9.07 m long and 2.40 m deep, with
# nine stripes. It behaves as a projected decal -- x is the axis it projects
# along and does nothing visible, y is its depth, z its length. The old
# figure, 13.1 m off a screenshot, drew every crossing at 69% of the road it
# crossed, and the uniform scale used with it shrank a two-lane road's
# crossing to half its depth as well.
CROSSWALK_ASSET_LENGTH = 9.07
CROSSWALK_DEPTH = 2.40
CROSSWALK_KERB_GAP = 0.2        # clear of the kerb corner, before the stripes start
STOP_LINE_GAP = 0.6             # between the far edge of the stripes and the stop line
# Each copy of the asset laid across a road is stretched to about this, so
# stripe spacing matches from road to road: a two-lane North American road
# is one copy, four lanes two, three lanes two rather than one stretched.
CROSSWALK_PIECE_M = 7.0

# The patch that closes a junction corner. Two pavements crossing at a point
# leave the two opposite quadrants of that crossing uncovered, each a square
# of about half a pavement's width -- so a SIDEWALK_WIDTH square centred on
# the crossing covers them and little else. Measured over 22 junctions it
# takes the grass left at corners from 59.6 m2 to 10.4 m2 for 28 m2 of
# pavement over asphalt; a bigger patch, or one run outward along the
# bisector, closes barely more while laying four times as much pavement in
# the road, because the gaps are LATERAL to the bisector, not along it.
CORNER_PATCH_SIZE = SIDEWALK_WIDTH

# Two pavements meeting at a junction corner cross at a point, so their
# squared-off ends leave a small wedge of grass between them -- 0.38 m2 on
# average here, 59 of them across the scene. Running the ends on past each
# other does close them, but a cut end sits exactly at the carriageway edge,
# so extending it puts pavement in the road: measured, even 0.5 m of overlap
# took pavements lying in a carriageway from 43 to 194. Closing these
# properly needs a kerb arc wrapping the corner outside the carriageway, not
# a longer ribbon.
JUNCTION_TRIM_MAX = 30.0                # cap on how far a sidewalk is pulled back


def load_data(path):
    """Loads a fetched campus, from campus_sites.data_path(name)."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# Lane widths, by driving convention and by whether the road is classified.
# OSM tags the lane count on most roads here, and the class table above
# drew every road of a class at one width however many lanes it had:
# Woodbine Avenue, four lanes, at the 6.5 m of a two-lane "secondary".
# Classified roads get full-width lanes; residential and minor streets get
# narrower ones, or Southampton's lanes=2 residential streets would come out
# at 6.5 m against the 5 m they are. North American lanes run wider.
LANE_WIDTH = {                  # (drives on left, classified) -> metres
    (True, True): 3.25, (True, False): 2.75,
    (False, True): 3.5, (False, False): 3.25,
}
# Untagged North American roads: what the class usually carries. UK roads
# keep the class widths above, which were tuned against the survey there.
NA_DEFAULT_LANES = {"motorway": 4, "trunk": 4, "primary": 4, "secondary": 2,
                    "tertiary": 2, "unclassified": 2, "residential": 2}


def lane_width(highway):
    return LANE_WIDTH[(DRIVES_ON_LEFT, highway in MARKED_CLASSES)]


def width_of(edge):
    """Carriageway width for an edge: its tagged lanes where OSM has them,
    otherwise the class default."""
    highway = edge["highway"]
    lanes = edge.get("lanes")
    if not lanes and not DRIVES_ON_LEFT:
        lanes = NA_DEFAULT_LANES.get(highway)
    if lanes:
        return lanes * lane_width(highway)
    return WIDTH_BY_HIGHWAY.get(highway, MINOR_WIDTH)


# ---------------------------------------------------------------------------
# Network simplification, for driving
# ---------------------------------------------------------------------------
#
# Near a junction OSM draws a big road as two short, overlapping one-way
# ways, so that each can carry its turn lanes, and the junction itself as
# four signal nodes joined by 10 m stubs. Drawn literally, that is kerb
# inside the junction box, a zebra per carriageway at two different
# distances, lane lines that stop where the carriageways overlap, and a
# kerb step at every lane-count change. None of which a lane-keeping stack
# can drive. So before anything is drawn: each junction cluster becomes one
# junction, each pair of one-way carriageways becomes one two-way road down
# their midline, and each named road keeps one lane count along its length.
# What goes is the turn-lane widening at junctions and a few metres of
# positional accuracy there.

TWIN_SAMPLES = 40


def simplify_network(nodes, edges):
    """Returns (nodes, edges) with junction clusters collapsed, one-way
    carriageway pairs merged and lane counts made consistent per road.
    `edges` must already have been through orient_edges."""
    nodes = {k: dict(v) for k, v in nodes.items()}
    edges = [dict(e) for e in edges]
    signalised = _tag_signalised_junctions(nodes, edges)
    edges, clusters = _collapse_clusters(nodes, edges)
    edges, pairs = _merge_carriageway_pairs(nodes, edges)
    edges, zipped = _zip_carriageways(nodes, edges)
    if zipped:
        # zipping merges junction nodes, which can leave new clusters
        edges, more = _collapse_clusters(nodes, edges)
        clusters += more
        pairs += zipped
    edges = _continue_dual_tails(nodes, edges)
    roads_evened = _even_lane_counts(edges)
    if signalised:
        print(f"  {signalised} junctions signalised from mapped signal points")
    if clusters or pairs or roads_evened:
        print(f"  simplified for driving: {clusters} junction clusters collapsed, "
              f"{pairs} carriageway pairs merged, lane counts evened on {roads_evened} roads")
    return nodes, orient_edges(nodes, edges)


SIGNAL_POINT_REACH_M = 30.0   # a signal point this close to a junction controls it


SIGNAL_SIDES_APART_DEG = 60.0  # evidence this far apart round a junction is two sides


def _tag_signalised_junctions(nodes, edges):
    """Marks as signalised every junction with signal evidence on at least
    two of its sides within SIGNAL_POINT_REACH_M.

    In the UK the signal sits on each approach's stop-line node, and
    simplifying the network removes those nodes, so the junction itself
    carries no tag. Evidence is a traffic_signals point or a crossing tagged
    crossing=traffic_signals. It is NOT assigned to the nearest junction:
    University Road / Burgess Road is two nodes 10 m apart, nearest-node
    assignment split its eight signal points between them so that neither
    half qualified, and handed two to a Burgess Road split 35 m away that
    has no lights at all. Nodes where every road is the same road (a split
    into carriageways) are never signalised. Returns how many it tagged."""
    evidence = [p for p in (CONTROL_POINTS or [])
                if p["kind"] == "traffic_signals"
                or (p["kind"] == "crossing" and p.get("crossing") == "traffic_signals")]
    if not evidence:
        return 0
    degree = _degrees(edges)
    names = {}
    for e in edges:
        for n in (e["u"], e["v"]):
            names.setdefault(n, set()).add(e.get("name"))
    tagged = 0
    for node_id, node in nodes.items():
        if degree[node_id] < 3 or node.get("highway") == "traffic_signals":
            continue
        if len(names.get(node_id, set())) == 1 and None not in names[node_id]:
            continue                                   # one road splitting
        bearings = []
        for p in evidence:
            dx, dy = p["x"] - node["x"], p["y"] - node["y"]
            if math.hypot(dx, dy) <= SIGNAL_POINT_REACH_M:
                bearings.append(math.degrees(math.atan2(dy, dx)))
        spread = any(abs((a - b + 180.0) % 360.0 - 180.0) >= SIGNAL_SIDES_APART_DEG
                     for i, a in enumerate(bearings) for b in bearings[i + 1:])
        if spread:
            node["highway"] = "traffic_signals"
            tagged += 1
    return tagged


def _degrees(edges):
    degree = Counter()
    for e in edges:
        degree[e["u"]] += 1
        degree[e["v"]] += 1
    return degree


def _collapse_clusters(nodes, edges):
    degree = _degrees(edges)

    def junction_like(n):
        return degree[n] >= 3 or nodes[n].get("highway") in CONTROL_TAGS

    parent = {}

    def root(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    internal = [e for e in edges
                if e["u"] != e["v"] and polyline_length(e["points"]) < STUB_LINK_M
                and junction_like(e["u"]) and junction_like(e["v"])]
    for e in internal:
        parent[root(e["u"])] = root(e["v"])

    groups = {}
    for n in list(parent):
        groups.setdefault(root(n), set()).add(n)
    target, centre, reach = {}, {}, {}
    count = 0
    for members in groups.values():
        if len(members) < 2:
            continue
        inside = [e for e in internal if e["u"] in members and e["v"] in members]
        # dual-carriageway clusters, and signalised pairs: a two-way stub
        # between two ordinary T junctions is a staggered junction and stays
        # two, but one under a single set of lights is one junction -- the
        # University Road / Burgess Road crossroads is two nodes 10 m apart
        signalised = any(nodes[m].get("highway") == "traffic_signals" for m in members)
        if len(members) < 3 and not signalised and not any(e.get("oneway") for e in inside):
            continue
        new_id = "c" + min(members)
        xy = np.array([[nodes[m]["x"], nodes[m]["y"]] for m in members], dtype=float)
        c = xy.mean(axis=0)
        tags = [nodes[m].get("highway") for m in members]
        tag = next((t for t in ("traffic_signals", "stop", "give_way") if t in tags),
                   next((t for t in tags if t), None))
        nodes[new_id] = {"x": float(c[0]), "y": float(c[1]), "highway": tag}
        r = float(np.max(np.linalg.norm(xy - c, axis=1))) + 0.5
        for m in members:
            target[m], centre[m], reach[m] = new_id, c, r
        count += 1

    out = []
    for e in edges:
        u, v = target.get(e["u"], e["u"]), target.get(e["v"], e["v"])
        if u == v and e["u"] != e["v"]:
            # Inside the cluster. Any length: an edge joining two members
            # becomes a loop round the new junction once they are one node,
            # and the 25 m side of Exeter's Rennes Drive triangle drew as a
            # ring. A loop that was a loop in OSM (a cul-de-sac ring) stays.
            continue
        pts = [list(p) for p in e["points"]]
        if e["u"] in target:
            c, r = centre[e["u"]], reach[e["u"]]
            while len(pts) > 2 and np.linalg.norm(np.array(pts[1]) - c) < r:
                pts.pop(1)
            pts[0] = c.tolist()
        if e["v"] in target:
            c, r = centre[e["v"]], reach[e["v"]]
            while len(pts) > 2 and np.linalg.norm(np.array(pts[-2]) - c) < r:
                pts.pop(-2)
            pts[-1] = c.tolist()
        e = dict(e, u=u, v=v, points=pts)
        # a one-way stub that crossed into a cluster now starts at its centre
        if e.get("travel"):
            e["travel"] = [target.get(e["travel"][0], e["travel"][0]),
                           target.get(e["travel"][1], e["travel"][1])]
        out.append(e)
    return out, count


def _same_flow(a, b):
    """Whether a road can run on through the node two edges share as one
    road: not where it turns from one-way to two-way. The edge of an extract
    does that, cutting a dual carriageway so that one side runs on round a
    bend into the two-way road beside it -- Route 9 at MathWorks. As one
    chain it was not all one-way, so it never paired with its twin; as one
    link it was neither, so it got two-way markings and cars facing both
    ways along an eastbound carriageway."""
    return bool(a.get("oneway")) == bool(b.get("oneway"))


def _chains(nodes, edges):
    """Edge chains between nodes where something happens, as dicts with
    start, end, the edges in order and the polyline from start to end."""
    degree = _degrees(edges)
    at = {}
    for i, e in enumerate(edges):
        at.setdefault(e["u"], []).append(i)
        at.setdefault(e["v"], []).append(i)

    def through(n):
        return (degree[n] == 2 and nodes[n].get("highway") not in CONTROL_TAGS
                and _same_flow(*(edges[i] for i in at[n])))

    used, chains = set(), []
    for n in list(at):
        if through(n):
            continue
        for first in at[n]:
            if first in used:
                continue
            chain, poly, here, i = [], [], n, first
            passed, cuts = [n], [0]
            while True:
                used.add(i)
                e = edges[i]
                chain.append(e)
                seg = e["points"] if e["u"] == here else list(reversed(e["points"]))
                poly.extend(seg if not poly else seg[1:])
                here = e["v"] if e["u"] == here else e["u"]
                passed.append(here)
                cuts.append(len(poly) - 1)
                if not through(here):
                    break
                i = next(j for j in at[here] if j != i)
                if i in used:
                    break
            chains.append({"start": n, "end": here, "edges": chain, "points": poly,
                           "nodes": passed, "cuts": cuts})
    return chains


def _resample_fraction(points, count):
    pts = np.asarray(points, dtype=float)
    seg = np.linalg.norm(pts[1:] - pts[:-1], axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    targets = np.linspace(0.0, cum[-1], count)
    return np.column_stack([np.interp(targets, cum, pts[:, 0]), np.interp(targets, cum, pts[:, 1])])


def _unfold_loop(nodes, chain):
    """A loop of one-way road leaving a node and coming back to it is, at
    the edge of the extract, one road's two carriageways meeting where the
    extract cut the rest of it off: Valleywood Drive ran out 50 m west of
    its junction and drew as a U-turn hook. Split it at its far point into
    the two halves, both starting at the node, so they pair like any other."""
    if not all(e.get("oneway") for e in chain["edges"]) or len(chain["edges"]) < 2:
        return [chain]
    start = np.array([nodes[chain["start"]]["x"], nodes[chain["start"]]["y"]])
    inner = chain["nodes"][1:-1]
    far = max(range(len(inner)), key=lambda k: np.linalg.norm(
        np.array([nodes[inner[k]]["x"], nodes[inner[k]]["y"]]) - start)) + 1
    cut = chain["cuts"][far]
    first = {"start": chain["start"], "end": chain["nodes"][far],
             "edges": chain["edges"][:far], "points": chain["points"][:cut + 1]}
    second = {"start": chain["start"], "end": chain["nodes"][far],
              "edges": list(reversed(chain["edges"][far:])),
              "points": list(reversed(chain["points"][cut:]))}
    return [first, second]


def _chain_forward(chain):
    """True if travel runs start->end, False if end->start, None if unknown."""
    travel = chain["edges"][0].get("travel")
    if not travel:
        return None
    first = chain["edges"][0]
    near = chain["start"] if chain["start"] in (first["u"], first["v"]) else None
    return travel[0] == near if near else None


def _merge_carriageway_pairs(nodes, edges):
    chains = []
    for ch in _chains(nodes, edges):
        chains.extend(_unfold_loop(nodes, ch) if ch["start"] == ch["end"] else [ch])
    groups = {}
    for ch in chains:
        if ch["start"] == ch["end"] or not all(e.get("oneway") for e in ch["edges"]):
            continue
        names = {e["name"] for e in ch["edges"]}
        if len(names) != 1 or None in names:
            continue
        groups.setdefault((frozenset((ch["start"], ch["end"])), names.pop()), []).append(ch)

    merged_edges, drop, count = [], set(), 0
    for (_ends, name), group in groups.items():
        if len(group) != 2:
            continue
        a, b = group
        forward_a = _chain_forward(a)
        if b["start"] != a["start"]:
            b = {"start": b["end"], "end": b["start"], "edges": list(reversed(b["edges"])),
                 "points": list(reversed(b["points"])), "flipped": True}
            forward_b = _chain_forward(dict(b, edges=list(reversed(b["edges"])),
                                            start=b["end"]))
            forward_b = None if forward_b is None else not forward_b
        else:
            forward_b = _chain_forward(b)
        if forward_a is not None and forward_b is not None and forward_a == forward_b:
            continue                                   # same direction: not a pair
        pa = _resample_fraction(a["points"], TWIN_SAMPLES)
        pb = _resample_fraction(b["points"], TWIN_SAMPLES)
        apart = np.linalg.norm(pa - pb, axis=1)
        middle = apart[TWIN_SAMPLES // 5: TWIN_SAMPLES - TWIN_SAMPLES // 5]
        highway = max((e["highway"] for e in a["edges"] + b["edges"]),
                      key=lambda h: PRIORITY_RANK.get(h, 0))
        lanes_a = max((e.get("lanes") or 1) for e in a["edges"])
        lanes_b = max((e.get("lanes") or 1) for e in b["edges"])
        width_a, width_b = lanes_a * lane_width(highway), lanes_b * lane_width(highway)
        if float(np.median(middle)) - (width_a + width_b) / 2 > MEDIAN_MAX_KERB_GAP:
            continue                                   # separate roads, not a pair
        mid = ((pa + pb) / 2).tolist()
        mid[0] = [nodes[a["start"]]["x"], nodes[a["start"]]["y"]]
        mid[-1] = [nodes[a["end"]]["x"], nodes[a["end"]]["y"]]
        template = a["edges"][0]
        merged_edges.append({
            "u": a["start"], "v": a["end"], "points": mid,
            "highway": highway, "name": name, "oneway": False, "travel": None,
            "junction": template.get("junction"),
            "length": float(polyline_length(mid)),
            # through lanes: the arriving side counts its turn lanes, the
            # leaving side does not, so the narrower side is what runs on
            "lanes": 2 * min(lanes_a, lanes_b), "lanes_forward": None, "lanes_backward": None,
            "turn_lanes": None, "merged_pair": True,
        })
        for e in a["edges"] + b["edges"]:
            drop.add(id(e))
        count += 1
    return [e for e in edges if id(e) not in drop] + merged_edges, count


ZIP_START_M = 25.0             # carriageway ends this close are the same road end
ZIP_END_M = 25.0               # a shorter twin ending this near the other's end ends with it
ZIP_MAX_ROUNDS = 200


def _zip_carriageways(nodes, edges):
    """Pairs one-way carriageways that do not start and end at the same two
    nodes, working along the road like a zipper.

    _merge_carriageway_pairs only pairs twins sharing both end nodes, and
    that fails wherever a side road joins one carriageway: OSM puts a node
    on that side alone. Waterloo's Hagey Boulevard carriageways start at
    nodes 12 m apart; Westmount Road's west carriageway stops at a T 360 m
    before its twin does. Left unpaired, the carriageways reach junctions as
    separate one-way arms -- seven arms at Westmount and Columbia.

    Each round finds two one-way chains of the same road, travelling in
    opposite directions, starting within ZIP_START_M of each other and
    running side by side. Where the shorter ends, the longer is cut at the
    matching point (unless its own end is near enough), the two starts and
    the two ends each become one node, and the pair becomes one two-way
    road. The rest of the longer one is left for the next round."""
    zipped = 0
    for _round in range(ZIP_MAX_ROUNDS):
        pair = _find_zip_pair(nodes, edges)
        if pair is None:
            break
        edges = _zip_pair(nodes, edges, pair[0], pair[1], pair[2])
        zipped += 1
    return edges, zipped


def _oriented(chain, from_start):
    """A chain as seen from one end: (start node, end node, edges in order,
    points), and whether travel runs away from that start (None if unknown)."""
    if from_start:
        view = (chain["start"], chain["end"], list(chain["edges"]), list(chain["points"]))
        forward = _chain_forward(chain)
    else:
        view = (chain["end"], chain["start"], list(reversed(chain["edges"])),
                list(reversed(chain["points"])))
        forward = _chain_forward(chain)
        forward = None if forward is None else not forward
    return view, forward


def _find_zip_pair(nodes, edges):
    chains = [c for c in _chains(nodes, edges)
              if c["start"] != c["end"] and all(e.get("oneway") for e in c["edges"])
              and len({e["name"] for e in c["edges"]}) == 1 and c["edges"][0]["name"]]
    for i, a in enumerate(chains):
        for b in chains[i + 1:]:
            if a["edges"][0]["name"] != b["edges"][0]["name"]:
                continue
            for a_from in (True, False):
                for b_from in (True, False):
                    (sa, _ea, ea_edges, pa), fa = _oriented(a, a_from)
                    (sb, _eb, eb_edges, pb), fb = _oriented(b, b_from)
                    start_gap = math.hypot(nodes[sa]["x"] - nodes[sb]["x"],
                                           nodes[sa]["y"] - nodes[sb]["y"])
                    if start_gap > ZIP_START_M:
                        continue
                    if fa is not None and fb is not None and fa == fb:
                        continue                         # same direction of travel
                    # measured clear of the node, where carriageways are still
                    # fanning out of the merge: 10 m out, Westmount's were 60 degrees
                    # apart and then ran side by side for 792 m
                    da = direction_at_distance(pa, min(40.0, polyline_length(pa) / 2))
                    db = direction_at_distance(pb, min(40.0, polyline_length(pb) / 2))
                    if float(np.dot(da, db)) < TWIN_PARALLEL_COS:
                        continue
                    shorter, longer = (pa, pb) if polyline_length(pa) <= polyline_length(pb) else (pb, pa)
                    widths = max(e["width"] for e in ea_edges + eb_edges)
                    together = _side_by_side_for(shorter, longer, widths + MEDIAN_MAX_KERB_GAP)
                    if together >= ZIP_MIN_RUN_M:
                        return (a, a_from), (b, b_from), together
    return None


ZIP_MIN_RUN_M = 30.0           # shorter than this side by side is not a dual road
ZIP_SAMPLE_M = 3.0


def _side_by_side_for(shorter, longer, reach):
    """How far from their shared start two carriageways stay within `reach`
    of each other. They meet at the start, so the first stretch is always
    close; what matters is where -- if anywhere -- they splay apart, as a
    dual road does into a roundabout, meeting the ring at two points."""
    length = polyline_length(shorter)
    station = 0.0
    last_close = 0.0
    while station <= length:
        if _distance_to_polyline(longer, point_at_distance(shorter, station)) > reach:
            break
        last_close = station
        station += ZIP_SAMPLE_M
    return length if last_close + ZIP_SAMPLE_M > length else last_close


def _merge_nodes(nodes, edges, keep, drop):
    """Folds node `drop` into `keep`, at their midpoint."""
    if keep == drop:
        return edges
    k, d = nodes[keep], nodes[drop]
    mid = [(k["x"] + d["x"]) / 2, (k["y"] + d["y"]) / 2]
    k["x"], k["y"] = mid
    tags = [k.get("highway"), d.get("highway")]
    k["highway"] = next((t for t in ("traffic_signals", "stop", "give_way") if t in tags),
                        next((t for t in tags if t), None))
    out = []
    for e in edges:
        u = keep if e["u"] == drop else e["u"]
        v = keep if e["v"] == drop else e["v"]
        if u == v and e["u"] != e["v"]:
            continue                                     # the stub between them
        pts = [list(p) for p in e["points"]]
        if u == keep:
            pts[0] = list(mid)
        if v == keep:
            pts[-1] = list(mid)
        travel = e.get("travel")
        if travel:
            travel = [keep if t == drop else t for t in travel]
        out.append(dict(e, u=u, v=v, points=pts, travel=travel))
    return out


def _split_chain(nodes, edges, chain_edges, start, station):
    """Cuts a chain, walked from `start`, at `station` metres, adding a node
    there. Returns (edges, new node id, the chain's edges up to the cut)."""
    walked, here = 0.0, start
    for e in chain_edges:
        pts = e["points"] if e["u"] == here else list(reversed(e["points"]))
        length = polyline_length(pts)
        nxt = e["v"] if e["u"] == here else e["u"]
        if walked + length >= station:
            cut = max(0.5, min(station - walked, length - 0.5))
            p = point_at_distance(pts, cut)
            new_id = f"z{len(nodes)}"
            nodes[new_id] = {"x": float(p[0]), "y": float(p[1]), "highway": None}
            first = trim_polyline(pts, 0.0, length - cut) or [pts[0], p]
            second = trim_polyline(pts, cut, 0.0) or [p, pts[-1]]
            first[-1], second[0] = list(p), list(p)
            travel = e.get("travel")
            t1 = t2 = None
            if travel:
                runs = travel[0] == here
                t1 = [here, new_id] if runs else [new_id, here]
                t2 = [new_id, nxt] if runs else [nxt, new_id]
            a = dict(e, u=here, v=new_id, points=first, travel=t1, length=polyline_length(first))
            b = dict(e, u=new_id, v=nxt, points=second, travel=t2, length=polyline_length(second))
            out = [x for x in edges if x is not e] + [a, b]
            index = chain_edges.index(e)
            return out, new_id, chain_edges[:index] + [a]
        walked += length
        here = nxt
    return edges, here, list(chain_edges)


def _zip_pair(nodes, edges, a_view, b_view, together):
    (a, a_from), (b, b_from) = a_view, b_view
    (sa, ea, a_edges, pa), _fa = _oriented(a, a_from)
    (sb, eb, b_edges, pb), _fb = _oriented(b, b_from)
    if polyline_length(pa) > polyline_length(pb):
        (sa, ea, a_edges, pa), (sb, eb, b_edges, pb) = (sb, eb, b_edges, pb), (sa, ea, a_edges, pa)

    # Zip only as far as they run side by side: where they splay apart, cut
    # the shorter there too, and leave the two splayed ends as one-way roads.
    if polyline_length(pa) - together > ZIP_END_M:
        edges, ea, a_edges = _split_chain(nodes, edges, a_edges, sa, together)
        pa = trim_polyline(pa, 0.0, polyline_length(pa) - together) or pa[:2]

    # where the shorter one ends, on the longer one
    end = np.array([nodes[ea]["x"], nodes[ea]["y"]], dtype=float)
    track = np.asarray(pb, dtype=float)
    seg = track[1:] - track[:-1]
    seg_len = np.maximum(np.linalg.norm(seg, axis=1), 1e-9)
    t = np.clip(((end - track[:-1]) * seg).sum(1) / seg_len ** 2, 0.0, 1.0)
    i = int(np.argmin(np.linalg.norm(end - (track[:-1] + t[:, None] * seg), axis=1)))
    station = float(np.concatenate([[0.0], np.cumsum(seg_len)])[i] + t[i] * seg_len[i])
    total = polyline_length(pb)
    if total - station <= ZIP_END_M:
        partner, b_part = eb, b_edges
    else:
        edges, partner, b_part = _split_chain(nodes, edges, b_edges, sb, station)

    # the merged road, down the middle of the two
    b_points = []
    here = sb
    for e in b_part:
        seg_pts = e["points"] if e["u"] == here else list(reversed(e["points"]))
        b_points.extend(seg_pts if not b_points else seg_pts[1:])
        here = e["v"] if e["u"] == here else e["u"]
    ma = _resample_fraction(pa, TWIN_SAMPLES)
    mb = _resample_fraction(b_points, TWIN_SAMPLES)
    mid = ((ma + mb) / 2).tolist()
    highway = max((e["highway"] for e in a_edges + b_part), key=lambda h: PRIORITY_RANK.get(h, 0))
    lanes_a = max((e.get("lanes") or 1) for e in a_edges)
    lanes_b = max((e.get("lanes") or 1) for e in b_part)
    dropped = {id(e) for e in a_edges + b_part}
    edges = [e for e in edges if id(e) not in dropped]
    merged = {"u": sa, "v": ea, "points": mid, "highway": highway,
              "name": a_edges[0]["name"], "oneway": False, "travel": None,
              "junction": a_edges[0].get("junction"), "length": float(polyline_length(mid)),
              "lanes": 2 * min(lanes_a, lanes_b), "lanes_forward": None,
              "lanes_backward": None, "turn_lanes": None, "merged_pair": True}
    edges.append(merged)
    # one node at each end
    edges = _merge_nodes(nodes, edges, sa, sb)
    edges = _merge_nodes(nodes, edges, ea, partner)
    for e in edges:
        if e is merged or (e.get("merged_pair") and e["u"] in (sa, ea) and e["v"] in (sa, ea)):
            e["points"][0] = [nodes[e["u"]]["x"], nodes[e["u"]]["y"]]
            e["points"][-1] = [nodes[e["v"]]["x"], nodes[e["v"]]["y"]]
    return edges


TAIL_ALIGN_COS = 0.9           # a tail runs on in the merged road's direction


def _continue_dual_tails(nodes, edges):
    """Where the extract cut one carriageway shorter than the other, the
    longer one runs on past the merged road to the edge of the scene as a
    one-way road half its width and off to one side: Route 9 at MathWorks,
    28 m at one end and 96 m at the other. A one-way chain that dead-ends
    and runs straight on from a merged road of its own name is the rest of
    that road, so it becomes more of it -- two-way, the merged lane count,
    and moved across onto the merged road's line."""
    degree = _degrees(edges)
    merged_at = {}
    for e in edges:
        if e.get("merged_pair"):
            merged_at.setdefault(e["u"], []).append(e)
            merged_at.setdefault(e["v"], []).append(e)
    for ch in _chains(nodes, edges):
        if not all(e.get("oneway") for e in ch["edges"]) or ch["start"] == ch["end"]:
            continue
        for start, end, pts in ((ch["start"], ch["end"], ch["points"]),
                                (ch["end"], ch["start"], list(reversed(ch["points"])))):
            name = ch["edges"][0]["name"]
            road = [m for m in merged_at.get(start, []) if m["name"] == name]
            if degree[end] != 1 or len(road) != 1 or len(pts) < 2:
                continue
            road = road[0]
            node = np.array([nodes[start]["x"], nodes[start]["y"]], dtype=float)
            arriving = np.asarray(points_from(road, start), dtype=float)
            ahead = -np.asarray(direction_at_distance(arriving.tolist(),
                                                      min(10.0, polyline_length(arriving) / 2)))
            tail = np.asarray(pts, dtype=float)
            on = np.asarray(direction_at_distance(pts, min(10.0, polyline_length(pts) / 2)))
            if float(np.dot(ahead, on)) < TAIL_ALIGN_COS:
                continue
            # the carriageway's sideways offset from the node, taken out
            beyond = tail[min(1, len(tail) - 1):]
            across = np.array([-ahead[1], ahead[0]])
            shift = -float(np.dot(beyond[0] - node, across)) * across
            moved = {}
            for e in ch["edges"]:
                e_pts = np.asarray(e["points"], dtype=float) + shift
                if e["u"] == start:
                    e_pts[0] = node
                if e["v"] == start:
                    e_pts[-1] = node
                e["points"] = e_pts.tolist()
                for end_id, xy in ((e["u"], e_pts[0]), (e["v"], e_pts[-1])):
                    if end_id != start:
                        moved[end_id] = xy
                e.update(oneway=False, travel=None, lanes=road["lanes"],
                         lanes_forward=None, lanes_backward=None, turn_lanes=None,
                         merged_pair=True, length=float(polyline_length(e["points"])))
            for end_id, xy in moved.items():
                nodes[end_id]["x"], nodes[end_id]["y"] = float(xy[0]), float(xy[1])
            break
    return edges


def _even_lane_counts(edges):
    """Every two-way stretch of a named road takes the lane count it has for
    most of its length, so the kerbs run straight and the lane lines run on
    unbroken. The vote is from the road as mapped between junctions; merged
    pairs near junctions count their turn lanes and do not vote."""
    votes = {}
    for e in edges:
        if e.get("oneway") or e.get("merged_pair") or not e.get("name") or not e.get("lanes"):
            continue
        # Through lanes. An odd count on a two-way road is a shared centre
        # turn lane, and it comes and goes: OSM has Woodbine at 5 lanes for
        # 363 m and 4 for 131 m, and it is a four-lane road.
        through = e["lanes"] - e["lanes"] % 2 if e["lanes"] >= 3 else e["lanes"]
        votes.setdefault(e["name"], Counter())[through] += e.get("length") or \
            polyline_length(e["points"])
    changed = set()
    for e in edges:
        if e.get("oneway") or e.get("name") not in votes:
            continue
        typical = votes[e["name"]].most_common(1)[0][0]
        if e.get("lanes") != typical:
            e["lanes"] = typical
            changed.add(e["name"])
    return len(changed)


def orient_edges(nodes, edges):
    """OSMnx's undirected conversion doesn't guarantee an edge's geometry
    runs u->v; fix that up front so every edge's points can be trusted to
    start at u and end at v."""
    for i, edge in enumerate(edges):
        edge["id"] = i
        pts = edge["points"]
        u, v = nodes[edge["u"]], nodes[edge["v"]]
        to_u = math.hypot(pts[0][0] - u["x"], pts[0][1] - u["y"])
        to_v = math.hypot(pts[0][0] - v["x"], pts[0][1] - v["y"])
        if to_u > to_v:
            pts = list(reversed(pts))
        edge["points"] = pts
        edge["width"] = width_of(edge)
    return edges


def build_adjacency(nodes, edges):
    adjacency = {node_id: [] for node_id in nodes}
    for edge in edges:
        adjacency[edge["u"]].append(edge["id"])
        adjacency[edge["v"]].append(edge["id"])
    return adjacency


def points_from(edge, node_id):
    """This edge's points, reordered to start at `node_id` and run outward."""
    return edge["points"] if edge["u"] == node_id else list(reversed(edge["points"]))


def other_end(edge, node_id):
    return edge["v"] if edge["u"] == node_id else edge["u"]


def is_controlled(node, degree):
    tag = node.get("highway")
    if tag in ROUNDABOUT_TAGS:
        return degree >= 3
    return tag in CONTROL_TAGS


def build_links(nodes, edges, adjacency):
    """Merges chains of plain-pass-through nodes into single continuous
    polylines, so a road that OSM recorded as several segments (a name
    change, a lane-count change, a mid-block survey point) still ends up as
    one spline actor with no seam -- the same reasoning build_side_street
    uses for its own L-shaped path."""
    def is_endpoint(node_id):
        degree = len(adjacency[node_id])
        return (degree != 2 or is_controlled(nodes[node_id], degree)
                or not _same_flow(*(edges[i] for i in adjacency[node_id])))

    used = set()
    links = []
    for node_id in nodes:
        if not is_endpoint(node_id):
            continue
        for start_edge_id in adjacency[node_id]:
            if start_edge_id in used:
                continue

            chain_edges = []
            poly = []
            cur_from = node_id
            cur_edge = edges[start_edge_id]
            while True:
                used.add(cur_edge["id"])
                chain_edges.append(cur_edge)
                seg = points_from(cur_edge, cur_from)
                poly.extend(seg if not poly else seg[1:])
                nxt = other_end(cur_edge, cur_from)
                if is_endpoint(nxt):
                    end_node = nxt
                    break
                next_edge_id = next(e for e in adjacency[nxt] if e != cur_edge["id"])
                cur_edge = edges[next_edge_id]
                cur_from = nxt

            width = max(e["width"] for e in chain_edges)
            loop = node_id == end_node
            # A cul-de-sac ring is narrower than the full tolerance, so
            # simplifying it at full strength folds it into a line doubling
            # back on itself; they're short enough that staying close to the
            # survey costs nothing. Their corners are also genuinely tighter
            # than a sidewalk offset, so they keep them rather than being
            # straightened out of existence.
            tolerance = min(SIMPLIFY_TOLERANCE,
                             polyline_length(poly) / SIMPLIFY_LENGTH_RATIO)
            if loop:
                tolerance = min(tolerance, LOOP_SIMPLIFY_TOLERANCE)
            shape = simplify_polyline(poly, tolerance)
            if not loop:
                shape = drop_tight_corners(
                    shape, width / 2 + SIDEWALK_WIDTH / 2 + 0.5, CORNER_RADIUS)

            links.append({
                "start": node_id,
                "end": end_node,
                "points": poly,
                "shape": shape,
                "width": width,
                "edges": chain_edges,
                "start_trim": 0.0,
                "end_trim": 0.0,
                # sidewalks are cut per side, because a road joining from the
                # left is no reason to cut the pavement on the right
                "start_left_trim": 0.0,
                "start_right_trim": 0.0,
                "end_left_trim": 0.0,
                "end_right_trim": 0.0,
                "start_road_trim": 0.0,
                "end_road_trim": 0.0,
                "start_mark_trim": 0.0,
                "end_mark_trim": 0.0,
            })

    _keep_forks_apart(links)
    _apply_marking(links, edges)
    return links


def _distance_to_polyline(points, p):
    pts = np.asarray(points, dtype=float)
    a, b = pts[:-1], pts[1:]
    ab = b - a
    length = (ab * ab).sum(1)
    length[length < 1e-12] = 1e-12
    t = np.clip(((np.asarray(p) - a) * ab).sum(1) / length, 0.0, 1.0)
    return float(np.linalg.norm(np.asarray(p) - (a + t[:, None] * ab), axis=1).min())


def _keep_forks_apart(links):
    """Re-simplifies the links of a fork that the standard tolerance has
    folded onto one another (see FORK_ANGLE_DEG)."""
    at_node = {}
    for link in links:
        for node_id, shape, _edge, _which in link_ends(link):
            at_node.setdefault(node_id, []).append((link, shape))

    refined = set()
    for ends in at_node.values():
        for i in range(len(ends)):
            for j in range(i + 1, len(ends)):
                (link_a, shape_a), (link_b, shape_b) = ends[i], ends[j]
                if link_a is link_b:
                    continue
                if (polyline_length(shape_a) < FORK_CHECK_STATION_M
                        or polyline_length(shape_b) < FORK_CHECK_STATION_M):
                    continue
                cosine = float(np.clip(np.dot(direction_at_distance(shape_a, 0.1),
                                              direction_at_distance(shape_b, 0.1)), -1.0, 1.0))
                if math.degrees(math.acos(cosine)) > FORK_ANGLE_DEG:
                    continue
                clear = link_a["width"] / 2 + link_b["width"] / 2 + SIDEWALK_WIDTH
                probe = point_at_distance(shape_a, FORK_CHECK_STATION_M)
                if _distance_to_polyline(shape_b, probe) >= clear:
                    continue
                for link in (link_a, link_b):
                    if id(link) in refined:
                        continue
                    refined.add(id(link))
                    fine = simplify_polyline(link["points"], FORK_SIMPLIFY_TOLERANCE)
                    link["shape"] = drop_tight_corners(
                        fine, link["width"] / 2 + SIDEWALK_WIDTH / 2 + 0.5, CORNER_RADIUS)
    if refined:
        print(f"  {len(refined)} fork links kept apart at fine tolerance")


def _apply_marking(links, edges):
    """Decides which links carry a centre line. A road is marked as a whole,
    by name, if OSM classifies any part of it -- University Road is tagged
    unclassified at its north end and residential further south, and marking
    only the top of it would read as a glitch rather than as a road."""
    marked = marked_classes()
    marked_names = {e["name"] for e in edges if e["name"] and e["highway"] in marked}
    marked_names |= EXTRA_MARKED_NAMES
    for link in links:
        link["marked"] = any(e["highway"] in marked or e["name"] in marked_names
                             for e in link["edges"])
    return links


def link_ends(link):
    """Each end of a link, as (node it meets, the link's shape running outward
    from there, the raw edge at that end, which end it is)."""
    yield link["start"], link["shape"], link["edges"][0], "start_trim"
    yield link["end"], list(reversed(link["shape"])), link["edges"][-1], "end_trim"


def classify_junctions(nodes, links, adjacency):
    """For every node where a driver actually has to make a decision (3+
    roads meet, or it's explicitly tagged as controlled), works out how wide
    the junction's pavement needs to fill, and which approaches give way to
    which.

    Approaches are taken from the link ends meeting the node rather than from
    the raw edges, so a crossing or a give-way line is laid out against the
    road as it is actually drawn -- simplified and filleted -- instead of
    against the surveyed line the drawn road no longer exactly follows."""
    marked_names = {e["name"] for link in links for e in link["edges"]
                    if e["name"] and e["highway"] in marked_classes()} | EXTRA_MARKED_NAMES

    arriving = {}
    for link in links:
        for node_id, shape, edge, which in link_ends(link):
            arriving.setdefault(node_id, []).append({
                "edge": edge,
                "outward_points": shape,
                "direction": direction_at_distance(shape, 0.1),
                "width": edge["width"],
                "reach": polyline_length(shape),
                "classified": (edge["highway"] in marked_classes()
                               or edge["name"] in marked_names),
                "link": link,
                "which": which,
                "node": node_id,
            })

    junctions = {}
    for node_id, approaches in arriving.items():
        node = nodes[node_id]
        degree = len(approaches)
        if degree < 3 and not is_controlled(node, degree):
            continue
        # A controlled node with fewer than two real arms is not a junction
        # inside the scene but the edge of it: the extract keeps the edge
        # that crosses its boundary, so a signalised junction just outside
        # the radius arrives as one road ending at a traffic light in a
        # field (Montgomery Court), and a dual carriageway meeting the
        # boundary as two one-arm signal nodes joined by a stub.
        if degree < 3 and sum(1 for a in approaches if not is_stub(a)) < 2:
            continue

        radius = _junction_radius(approaches)
        # One road parting into its carriageways: nothing crosses it, so no
        # paving patch -- which at real widths is a 17.5 m square poking out
        # past the carriageways -- and the pavements run straight on.
        split_names = {a["edge"]["name"] for a in approaches}
        if degree >= 3 and len(split_names) == 1 and None not in split_names:
            radius = 0.0

        control = node.get("highway")
        if control in ROUNDABOUT_TAGS and degree < 3:
            control = None
        if control in ROUNDABOUT_TAGS:
            minor = []       # painted circle only, no give-way lines
        elif control in ("stop", "traffic_signals"):
            minor = approaches       # every approach stops at its own line
        else:
            minor = _minor_approaches(approaches)

        # A node on a roundabout's ring: traffic on the ring has priority and
        # everything entering yields. With the North American stop default
        # every Waterloo roundabout entry was getting a stop sign.
        ring = [a for a in approaches if a["edge"].get("junction") in RING_JUNCTIONS]
        if ring and control not in ("traffic_signals",) and control not in ROUNDABOUT_TAGS:
            control = "ring"
            minor = [a for a in approaches if a["edge"].get("junction") not in RING_JUNCTIONS]
            # no paving square: roads join a ring at shallow angles with
            # nothing crossing, and a square sized to the widest of them
            # stood out past the kerbs at every Waterloo ring node
            radius = 0.0

        _set_trims(approaches, radius)
        _meet_pavements(approaches)

        junctions[node_id] = {
            "radius": radius,
            "approaches": approaches,
            "minor": minor,
            "control": control,
            # who would give way if the lights were out: decides which arms
            # are shown red and which green
            "gives_way": _minor_approaches(approaches),
        }
    _share_priority_across_clusters(junctions, nodes)
    _apply_control_points(junctions, nodes)
    _stop_markings_short(junctions)
    _markings_through(junctions)
    _edge_line_clips(junctions)
    _midblock_crossings(links, junctions, nodes)
    plan_pavements(links, junctions)
    _bridge_pavements(junctions)
    return junctions


BRIDGE_MIN_M, BRIDGE_MAX_M = 0.5, 12.0
BRIDGE_ON_ROAD_MAX = 0.2       # share of a bridge allowed over a carriageway


def _bridge_pavements(junctions):
    """Joins two neighbouring pavements that never cross.

    Where a narrow road meets a wide one at its centreline and runs off at a
    shallow angle, its pavement and the wide road's pass each other a few
    metres apart instead of meeting at a corner: the east slip of Apple Hill
    Drive and Route 9's south pavement at MathWorks miss by 4.3 m, which no
    trim can close, and left a strip of grass with carriageway showing past
    it. The two ends are joined by a straight piece of pavement, unless one
    of them was removed on purpose or the join would lie on a carriageway.
    Sets `walk_bridges` on the junction, as (start, end) pairs."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    for junction in junctions.values():
        junction["walk_bridges"] = []
        roads = None
        for a in junction["approaches"]:
            b = a.get("unmet_left")
            if b is None:
                continue
            ends = []
            for approach, side, cut in ((a, 1, a["left_trim"]), (b, -1, b["right_trim"])):
                link_side = side if approach["which"] == "start_trim" else -side
                if (approach["which"], link_side) in approach["link"].get("walk_suppressed", ()):
                    break
                ends.append(np.array(point_at_distance(_outward_pavement(approach, side), cut)[:2]))
            if len(ends) < 2:
                continue
            span = float(np.linalg.norm(ends[1] - ends[0]))
            if not BRIDGE_MIN_M <= span <= BRIDGE_MAX_M:
                continue
            if roads is None:
                roads = unary_union([
                    LineString([p[:2] for p in trim_polyline(x["outward_points"], 0.0, max(
                        polyline_length(x["outward_points"]) - PAVE_MEET_MAX_M, 0.0))
                        or x["outward_points"]]).buffer(x["width"] / 2 - 0.3, cap_style=2)
                    for x in junction["approaches"]])
            strip = LineString([ends[0].tolist(), ends[1].tolist()]).buffer(SIDEWALK_WIDTH / 2,
                                                                          cap_style=2)
            if strip.intersection(roads).area > BRIDGE_ON_ROAD_MAX * strip.area:
                continue
            junction["walk_bridges"].append((ends[0].tolist(), ends[1].tolist()))


EDGE_CLIP_REACH_M = 40.0       # how far out a side road can cut an edge line


def _edge_line_clips(junctions):
    """The side-road carriageways each link's edge lines must stop at.

    An edge line was cut back from a junction by an estimate: where the
    road's centreline would cross the side road's edge, treating both as
    straight. A side road meeting a wide road's centreline at a shallow angle
    crosses the edge line much further out than that: the east slip of Apple
    Hill Drive runs over Route 9's south edge line for 10 m at MathWorks.
    Instead each link records, as `edge_clips`, the carriageway of every arm
    of its junctions that is not the road carrying on, and marking_runs
    removes whatever part of an edge line lies on one -- so it stops exactly
    at the mouth, on both sides of it, whatever the angle."""
    from shapely.geometry import LineString
    for junction in junctions.values():
        for a in junction["approaches"]:
            for x in junction["approaches"]:
                if x is a or _angle_between(a, x) >= ONWARD_ANGLE_DEG:
                    continue
                reach = polyline_length(x["outward_points"])
                path = trim_polyline(x["outward_points"], 0.0,
                                     max(reach - EDGE_CLIP_REACH_M, 0.0)) or x["outward_points"]
                band = LineString([p[:2] for p in path]).buffer(x["width"] / 2, cap_style=2)
                a["link"].setdefault("edge_clips", []).append(band)


MIDBLOCK_DUPLICATE_M = 6.0     # two mapped points closer than this are one crossing


def _midblock_crossings(links, junctions, nodes):
    """Mapped marked crossings that no junction arm draws, laid across the
    road where they are.

    Crossings only went on junction arms, within POINT_REACH_M of the node,
    so a crossing in the middle of a block was never drawn: Apple Hill Drive
    has three on the MathWorks campus. So was one on a slip road that
    simplification left 44 m from the junction it belongs to, and one on an
    arm with no crossings of its own, such as a road parting into its
    carriageways. Each sets `midblock_crossings` on its link: where it is,
    and the road's direction there."""
    points = [p for p in (CONTROL_POINTS or []) if p["kind"] == "crossing"]
    if not points:
        return
    drawn = {id(a) for j in junctions.values() for a, *_rest in crossings(j)}
    placed = []
    for point in points:
        handled = False
        marked = None
        for node_id, junction in junctions.items():
            for approach in junction["approaches"]:
                if not _point_on_approach(point, nodes[node_id], approach):
                    continue
                if id(approach) in drawn:
                    handled = True
                marked = marked or _crossing_is_marked(point, junction, approach)
        if marked is None:
            kind = point.get("crossing")
            marked = (point.get("markings") not in (None, "no") or kind in MARKED_CROSSING_TYPES)                 and kind not in ("unmarked", "no")
        if handled or not marked:
            continue
        p = np.array([point["x"], point["y"]], dtype=float)
        best = None
        for link in links:
            path = filleted_path(link["shape"], CORNER_RADIUS)
            track = np.asarray(path, dtype=float)
            seg = track[1:] - track[:-1]
            length = np.maximum(np.linalg.norm(seg, axis=1), 1e-9)
            t = np.clip(((p - track[:-1]) * seg).sum(1) / length ** 2, 0.0, 1.0)
            near = track[:-1] + t[:, None] * seg
            gaps = np.linalg.norm(p - near, axis=1)
            i = int(np.argmin(gaps))
            if gaps[i] > link["width"] / 2 + POINT_LATERAL_M:
                continue
            if best is None or gaps[i] < best[0]:
                station = float(np.concatenate([[0.0], np.cumsum(length)])[i] + t[i] * length[i])
                best = (float(gaps[i]), link, near[i], seg[i] / length[i], station, path)
        if best is None:
            continue
        _gap, link, at, along, station, path = best
        # one crossing mapped as a node on each kerb, or on each carriageway
        # of a merged pair, lands in the same place on the road
        if any(np.linalg.norm(at - q) < MIDBLOCK_DUPLICATE_M for q in placed):
            continue
        # clear of both junctions: a zebra in the junction box is a junction's
        clear = CROSSWALK_DEPTH / 2 + SIDEWALK_WIDTH
        if station < link["start_trim"] + clear or                 station > polyline_length(path) - link["end_trim"] - clear:
            continue
        link.setdefault("midblock_crossings", []).append({"at": at.tolist(), "along": along.tolist()})
        placed.append(at)


def midblock_crossings(links):
    """Each mid-block zebra: (link, position, heading in degrees, width), for
    build and preview alike."""
    for link in links:
        for c in link.get("midblock_crossings", []):
            yield link, c["at"], math.degrees(math.atan2(c["along"][1], c["along"][0])), link["width"]


THROUGH_COS = -0.85            # two arms this close to opposite are one road running on


def _markings_through(junctions):
    """Lets a dual road's markings run unbroken past a side road.

    A side road meeting one carriageway of a divided road cannot cross to
    the other, so the median carries straight on past it -- Apple Hill
    Drive's slips at MathWorks meet eastbound Route 9 alone, and Wethersfield
    Road the westbound side. Merged into one road, each of those became a
    junction like any other and the double yellow stopped short on both
    sides of it, which reads as a gap to turn left through. The lane lines
    and the far kerb's edge line stopped too, though nothing crosses them.
    Where a merged pair runs straight through and every other arm joins from
    the same side, the ends meeting there are recorded in the link's
    `through_ends`, with the side of the link the side roads join on, and
    marking_runs carries every line to the node except the edge line across
    the side road's mouth. A side road on both sides is a real crossing and
    keeps the break, as does an arm with a zebra across it, so no line ever
    runs over the stripes."""
    for junction in junctions.values():
        merged = [a for a in junction["approaches"] if a["edge"].get("merged_pair")]
        through = None
        for i, a in enumerate(merged):
            for b in merged[i + 1:]:
                if (a["edge"]["name"] == b["edge"]["name"]
                        and float(np.dot(a["direction"], b["direction"])) < THROUGH_COS):
                    through = (a, b)
        if through is None:
            continue
        a, b = through
        others = [o for o in junction["approaches"] if o is not a and o is not b]
        if not others or any(crossing_here(junction, x) for x in through):
            continue
        along = np.asarray(b["direction"], dtype=float) - np.asarray(a["direction"], dtype=float)
        sides = {float(along[0] * o["direction"][1] - along[1] * o["direction"][0]) > 0
                 for o in others}
        if len(sides) != 1:
            continue
        joins_left = sides.pop()
        for x in through:
            # the same side seen along the link's own point order, which runs
            # outward from a start and inward to an end
            runs_outward = x["which"] == "start_trim"
            side = 1 if joins_left == ((x is b) == runs_outward) else -1
            x["link"].setdefault("through_ends", {})[x["which"]] = side


def _point_on_approach(point, node, approach):
    """Whether a mapped point lies on this approach, near its junction."""
    shape = approach["outward_points"]
    p = np.array([point["x"], point["y"]], dtype=float)
    track = np.asarray(shape, dtype=float)
    seg = track[1:] - track[:-1]
    length = np.maximum(np.linalg.norm(seg, axis=1), 1e-9)
    t = np.clip(((p - track[:-1]) * seg).sum(1) / length ** 2, 0.0, 1.0)
    proj = track[:-1] + t[:, None] * seg
    gaps = np.linalg.norm(p - proj, axis=1)
    i = int(np.argmin(gaps))
    station = float(np.concatenate([[0.0], np.cumsum(length)])[i] + t[i] * length[i])
    return (station <= min(POINT_REACH_M, approach["reach"])
            and gaps[i] <= approach["width"] / 2 + POINT_LATERAL_M)


def _crossing_is_marked(point, junction, approach=None):
    kind = point.get("crossing")
    if point.get("markings") == "no" or kind in ("unmarked", "no"):
        return False
    if kind in MARKED_CROSSING_TYPES or (point.get("markings") or "no") != "no":
        return True
    # Untyped: marked where the junction is signalised, where untyped
    # crossings nearly always are, and across a minor road where it meets a
    # classified one -- the pavement along a main road carries on over the
    # mouth of each side street, and that is painted: Wethersfield Road
    # where it meets Route 9 at MathWorks is untagged in OSM and striped on
    # the ground. Unmarked elsewhere.
    if junction["control"] == "traffic_signals":
        return True
    return (approach is not None and not approach["classified"]
            and any(a["classified"] for a in junction["approaches"]))


def _apply_control_points(junctions, nodes):
    """Mapped crossings and stop signs, where the site has them.

    A site with any mapped crossing gets crossings ONLY where they are
    mapped and marked -- the rule put zebras across Spy Court, which has
    none. Each mapped stop sign makes its approach stop; stop signs on every
    arm make it all-way. Sites with no points keep the rules."""
    points = CONTROL_POINTS or []
    crossings = [p for p in points if p["kind"] == "crossing"]
    stops = [p for p in points if p["kind"] == "stop"]
    for node_id, junction in junctions.items():
        node = nodes[node_id]
        for approach in junction["approaches"]:
            if crossings:
                here = [p for p in crossings if _point_on_approach(p, node, approach)]
                approach["mapped_crossing"] = any(_crossing_is_marked(p, junction, approach)
                                                  for p in here)
            if stops and junction["control"] not in ("traffic_signals", "ring") \
                    and junction["control"] not in ROUNDABOUT_TAGS:
                if any(_point_on_approach(p, node, approach) for p in stops):
                    approach["mapped_stop"] = True
                    if not any(a is approach for a in junction["minor"]):
                        junction["minor"] = list(junction["minor"]) + [approach]
        stopping = [a for a in junction["approaches"] if a.get("mapped_stop")]
        if len(junction["approaches"]) >= 3 and len(stopping) == len(junction["approaches"]):
            junction["control"] = "stop"


MARK_BEHIND_M = 0.4             # clear of the stop line or crossing a marking ends at


def _stop_markings_short(junctions):
    """Ends every lane line behind its approach's stop line, or behind the
    crossing where there is no stop line. They used to end at a trim set
    before crossings had their real depth, and ran on through the stripes."""
    for junction in junctions.values():
        stopping = {id(a) for a, *_rest in control_posts(junction)}
        for approach in junction["approaches"]:
            clear = 0.0
            if crossing_here(junction, approach):
                clear = crossing_reach(approach) + CROSSWALK_DEPTH / 2 + MARK_BEHIND_M
            if id(approach) in stopping:
                clear = max(clear, stop_line_reach(junction, approach) + MARK_BEHIND_M)
            if clear <= 0:
                continue
            link = approach["link"]
            key = approach["which"].replace("_trim", "_mark_trim")
            link[key] = max(link[key], clear)


def _share_priority_across_clusters(junctions, nodes):
    """Decides priority once per junction CLUSTER and hands it to each node.

    A dual carriageway crossing a cross street is four junction nodes joined
    by stubs, each holding one real arm of each road. Ranking at each node
    from the arms it happens to have, with the road classes tied, gave
    Woodbine Avenue green at three nodes and Apple Creek green at the fourth
    -- cross traffic on green together. Here the nodes joined by stubs are
    grouped, every real arm across the group is ranked as one junction, and
    each node takes the group's answer for its own arms."""
    parent = {node_id: node_id for node_id in junctions}

    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for node_id, junction in junctions.items():
        for approach in junction["approaches"]:
            if not is_stub(approach):
                continue
            link = approach["link"]
            other = link["end"] if link["start"] == node_id else link["start"]
            if other in junctions:
                parent[root(node_id)] = root(other)

    clusters = {}
    for node_id in junctions:
        clusters.setdefault(root(node_id), []).append(node_id)

    for members in clusters.values():
        for node_id in members:
            junctions[node_id]["cluster"] = sorted(members)
            junctions[node_id]["cluster_points"] = [[nodes[m]["x"], nodes[m]["y"]]
                                                    for m in sorted(members)]
            junctions[node_id]["cluster_owner"] = node_id == min(members)
        if len(members) < 2:
            continue
        outer = [a for node_id in members
                 for a in junctions[node_id]["approaches"] if not is_stub(a)]
        if not outer:
            continue
        minor = _minor_approaches(outer)
        for node_id in members:
            junction = junctions[node_id]
            shared = [a for a in junction["approaches"]
                      if is_stub(a) or any(a is m for m in minor)]
            junction["gives_way"] = shared
            # plain give-way clusters draw their lines from the same answer;
            # stop and signal nodes already line every arm
            if junction["control"] not in ("stop", "traffic_signals")                     and junction["control"] not in ROUNDABOUT_TAGS:
                junction["minor"] = shared


def is_stub(approach):
    """Whether this approach's link is too short to be a road in its own
    right (see STUB_LINK_M)."""
    return approach["reach"] < STUB_LINK_M


def is_exit(approach):
    """Whether traffic only LEAVES the junction along this approach: a
    one-way road whose direction of travel runs away from the node. Nothing
    arrives here, so there is nothing to stop -- a dual carriageway meets a
    cross street with a light on each carriageway's entry and none on the
    exits. The direction comes from the `travel` pair fetch_campus.py records
    off the directed graph -- NOT from u/v, which the undirected conversion
    leaves in arbitrary order (15 of 17 one-way nodes in the Markham extract
    had both edges "leaving"). Data without it treats every arm as an entry."""
    travel = approach["edge"].get("travel")      # [from_node, to_node], one-way only
    return bool(travel) and travel[0] == approach["node"]


def _edge_crossing(approach, other, own_offset, their_offset):
    """How far past the node two parallel-offset lines meet, for approaches
    `own_offset` and `their_offset` out from their centrelines. None where
    they never converge: the same road, or a road running straight through."""
    cosine = float(np.clip(np.dot(approach["direction"], other["direction"]), -1.0, 1.0))
    angle = math.acos(cosine)
    sine = math.sin(angle)
    if sine < 1e-6 or angle > math.radians(170.0):
        return None
    return (their_offset + own_offset * cosine) / sine


# Two arms at least this far apart are one road carrying on through the
# junction, not a road joining it.
ONWARD_ANGLE_DEG = 140.0


def _angle_between(a, b):
    cosine = float(np.clip(np.dot(a["direction"], b["direction"]), -1.0, 1.0))
    return math.degrees(math.acos(cosine))


def _junction_radius(approaches):
    """How much of the junction is paved: half the widest carriageway meeting
    it, and no more.

    Anything wider shows. The paving is a disc, so a radius beyond the widest
    road's own half-width bulges out past the kerb line as a dark circle
    sitting proud of the junction. It doesn't need to be bigger: the roads
    themselves run almost to the node and pave everything but the middle,
    which is all the disc is there to fill."""
    return max(a["width"] / 2 for a in approaches)


def _set_trims(approaches, radius):
    """How far each approach's carriageway and sidewalks stop short of the
    junction.

    The carriageway stops just inside the paved junction, far enough back
    that the corners of its squared-off end are still covered by the paving
    rather than poking out past the road it meets. The sidewalks come back
    further still: pulling them back by half a carriageway is only enough
    where roads meet square, and at 16 degrees a sidewalk cut back by 4 m is
    still lying across its neighbour when it needs nearly 30."""
    for approach in approaches:
        half = approach["width"] / 2
        # Corner of a squared end at distance t sits sqrt(t^2 + half^2) from
        # the node, so this is the furthest out it can stop and stay paved.
        road_trim = math.sqrt(max(radius * radius - half * half, 0.0))
        approach["road_trim"] = road_trim

        # A sidewalk only has to give way to roads on ITS OWN side. At a T
        # junction the stem arrives on one side of the through road, and the
        # pavement opposite has nothing to clear -- it should run straight past
        # the junction. Cutting both sides leaves a length of pavement missing
        # from the far side for no reason.
        own = half + SIDEWALK_WIDTH / 2
        side_trim = {1: 0.0, -1: 0.0}
        # cuts made only by a road carrying straight on, kept apart because
        # they must not be rounded up to the junction radius (below)
        onward_trim = {1: 0.0, -1: 0.0}
        for other in approaches:
            if other is approach:
                continue
            crossing = _edge_crossing(approach, other, own,
                                       other["width"] / 2 + SIDEWALK_WIDTH / 2)
            if crossing is None:
                continue                      # straight on through, or the same road
            cross = (approach["direction"][0] * other["direction"][1]
                     - approach["direction"][1] * other["direction"][0])
            side = 1 if cross > 0 else -1     # +1 = leaves to our left
            cut = min(crossing, JUNCTION_TRIM_MAX)
            if _angle_between(approach, other) >= ONWARD_ANGLE_DEG:
                onward_trim[side] = max(onward_trim[side], cut)
            else:
                side_trim[side] = max(side_trim[side], cut)

        # Even a pavement with nothing on its side has to clear the junction's
        # own paving. Its inner kerb runs at `half` from the centreline, so it
        # is clear beyond the same distance the carriageway stops at: zero on
        # the widest road, so that pavement runs straight through, and a
        # metre or two on a narrower one meeting a wider road.
        # (Measuring this against the paving's true square footprint instead
        # is more exact and much worse in practice -- it cuts a narrow road's
        # pavement wherever the square reaches under its kerb, which took
        # pavements running through a junction from 95 down to 17.)
        for side in (1, -1):
            if side_trim[side] > 0:
                side_trim[side] = max(side_trim[side], radius, onward_trim[side])
            elif onward_trim[side] > 0:
                # Only the road carrying on meets this side: the two
                # pavements are one kerb with a bend in it, and they stop
                # exactly where they meet. Rounding this up to the junction
                # radius like a side road opened a gap of twice the radius
                # in the far pavement of every T whose through road bends
                # at the node -- 5 m on Lunar Crescent, where it bends 13
                # degrees -- and at the outside of every dual-carriageway
                # split.
                side_trim[side] = onward_trim[side]
            else:
                side_trim[side] = max(side_trim[side], road_trim)
        approach["left_trim"] = side_trim[1]
        approach["right_trim"] = side_trim[-1]
        approach["trim"] = max(side_trim[1], side_trim[-1])

        # Lane markings run down the middle of a carriageway, so where two
        # roads meet at a shallow angle a marking carried up to the junction
        # ends up painted across the road beside it. Stop it where its own
        # centreline would cross the other road's edge.
        mark_trim = road_trim + MARK_GAP
        for other in approaches:
            if other is approach:
                continue
            crossing = _edge_crossing(approach, other, 0.0,
                                       other["width"] / 2 + MARK_GAP)
            if crossing is not None:
                mark_trim = max(mark_trim, crossing)
        approach["mark_trim"] = min(mark_trim, JUNCTION_TRIM_MAX)

        link, which = approach["link"], approach["which"]
        link[which] = max(link[which], approach["trim"])
        road_key = which.replace("_trim", "_road_trim")
        link[road_key] = max(link[road_key], road_trim)
        mark_key = which.replace("_trim", "_mark_trim")
        link[mark_key] = max(link[mark_key], approach["mark_trim"])

        # The end approach runs outward against the link's direction, so its
        # left is the link's right.
        if which == "start_trim":
            link["start_left_trim"] = max(link["start_left_trim"], side_trim[1])
            link["start_right_trim"] = max(link["start_right_trim"], side_trim[-1])
        else:
            link["end_left_trim"] = max(link["end_left_trim"], side_trim[-1])
            link["end_right_trim"] = max(link["end_right_trim"], side_trim[1])


PAVE_MEET_MAX_M = 40.0         # further out than this, two pavements are not a corner


def _outward_pavement(approach, side):
    """An approach's pavement on `side` (+1 = left of its outward heading),
    as drawn -- filleted, at its offset -- running outward from the node."""
    link = approach["link"]
    start = approach["which"] == "start_trim"
    link_side = side if start else -side
    path = filleted_path(link["shape"], CORNER_RADIUS,
                         offset=link_side * (link["width"] / 2 + SIDEWALK_WIDTH / 2))
    return path if start else list(reversed(path))


def _meet_pavements(approaches):
    """Cuts each pair of neighbouring pavements back to where they actually
    cross, as drawn.

    _set_trims finds that point by treating both roads as straight lines out
    of the node at their opening heading. Where a road curves into the
    junction, or joins at a shallow angle, the drawn pavements cross well
    away from it: the east slip of Apple Hill Drive at MathWorks meets Route 9
    at 35 degrees on a curve, and the estimate left 8 m of grass between the
    two pavements with the carriageway showing past them. The crossing point
    is also kept, as `corners`, so the kerb corner patch goes where they
    really meet."""
    from shapely.geometry import LineString, Point
    order = sorted(approaches, key=lambda a: math.atan2(a["direction"][1], a["direction"][0]))
    if len(order) < 2:
        return
    for i, a in enumerate(order):
        b = order[(i + 1) % len(order)]      # next anticlockwise: a's left meets b's right
        if b is a:
            continue
        pa, pb = _outward_pavement(a, 1), _outward_pavement(b, -1)
        if len(pa) < 2 or len(pb) < 2:
            continue
        la, lb = LineString([p[:2] for p in pa]), LineString([p[:2] for p in pb])
        hit = la.intersection(lb)
        points = [hit] if hit.geom_type == "Point" else [
            g for g in getattr(hit, "geoms", []) if g.geom_type == "Point"]
        best = None
        for point in points:
            sa, sb = la.project(point), lb.project(point)
            if 0.0 < sa <= PAVE_MEET_MAX_M and 0.0 < sb <= PAVE_MEET_MAX_M:
                if best is None or sa + sb < best[0] + best[1]:
                    best = (sa, sb, point)
        if best is None:
            a["unmet_left"] = b               # for _bridge_pavements
            continue
        sa, sb, point = best
        for approach, side, cut in ((a, 1, sa), (b, -1, sb)):
            approach["left_trim" if side > 0 else "right_trim"] = cut
            approach.setdefault("corners", {})[side] = np.array([point.x, point.y])
            link, which = approach["link"], approach["which"]
            start = which == "start_trim"
            link_side = side if start else -side
            key = f"{'start' if start else 'end'}_{'left' if link_side > 0 else 'right'}_trim"
            link[key] = cut
    for approach in approaches:
        approach["trim"] = max(approach["left_trim"], approach["right_trim"])


def crossing_reach(approach):
    """How far out along an approach its zebra sits.

    Clear of the pavement corner, not just clear of the junction: the kerb
    wraps SIDEWALK_WIDTH/2 past the corner point, so a zebra measured from
    the trim alone lands on the corner rather than between the two kerbs."""
    return approach["trim"] + SIDEWALK_WIDTH / 2 + CROSSWALK_KERB_GAP + CROSSWALK_DEPTH / 2


def stop_line_reach(junction, approach):
    """How far out the give-way line sits: behind the zebra where there is
    one, so a vehicle waiting at the line never stands on the crossing.

    These used to be measured from different places -- the zebra from the
    approach's own trim, the line from the junction's paving radius -- which
    put them on top of each other wherever the two differed by about a
    metre."""
    if crossing_here(junction, approach):
        return crossing_reach(approach) + CROSSWALK_DEPTH / 2 + STOP_LINE_GAP
    return approach["trim"] + STOP_LINE_OFFSET


def crossing_here(junction, approach):
    """Whether this approach gets a marked pedestrian crossing.

    OSM records no highway=crossing anywhere in this extract, so there is no
    survey data to place them from, and marking every arm of every junction
    is simply wrong for where this is: an ordinary UK residential T-junction
    has no zebra crossing at all. What does carry one is a classified road,
    so they go on the through-road's own arms and nowhere else -- 47 of them
    here rather than 203, which is the difference between a crossing meaning
    something and the junctions disappearing under paint."""
    if is_stub(approach) or same_road_split(junction):
        return False
    if "mapped_crossing" in approach:
        return approach["mapped_crossing"]
    if not approach["classified"]:
        return False
    return any(other["classified"] for other in junction["approaches"])


def same_road_split(junction):
    """Whether this "junction" is one road parting into, or rejoining from,
    its two carriageways: every arm carries the same name. Nobody crosses a
    road where it splits, and there is nothing to give way to, so no paint
    -- Woodbine Avenue had zebras at both ends of its central reservation."""
    names = {a["edge"]["name"] for a in junction["approaches"]}
    return len(names) == 1 and None not in names and len(junction["approaches"]) >= 3


def crossings(junction):
    """Each zebra at this junction: (approach, position, outward heading in
    degrees). Shared by build_junction and the preview so what is drawn
    offline is what gets spawned."""
    for approach in junction["approaches"]:
        if not crossing_here(junction, approach):
            continue
        reach = crossing_reach(approach)
        if approach["reach"] < reach + CROSSING_CLEARANCE:
            continue
        d = approach["direction"]
        yield (approach, point_at_distance(approach["outward_points"], reach),
               math.degrees(math.atan2(d[1], d[0])))


def _yaw_facing(direction):
    """The traffic light's yaw that turns its lamps (-y at yaw 0) to face
    `direction`."""
    return math.degrees(math.atan2(direction[0], -direction[1]))


def signal_scale():
    """The light's scale. The asset's arm reaches to the left of the driver
    it faces, which is over the lanes from a right-hand kerb and over the
    pavement from a left-hand one: at Southampton every arm pointed away
    from the road. Mirroring x on left-hand-traffic sites turns the arm to
    the driver's right; the lamps face along y, so they still face them."""
    return [-1.0, 1.0, 1.0] if DRIVES_ON_LEFT else [1.0, 1.0, 1.0]


def signal_mount(junction, approach, near_post):
    """Where the light for `approach` stands and its yaw, as (xy, yaw).

    North America: on the far-right corner, the way signals are mounted
    there -- on the right kerb of the road straight ahead, just past its
    crossing, facing back at the approaching driver with the arm over their
    lanes. With no road straight ahead (the stem of a T) it stands on the
    near-side right kerb by the stop line instead. UK sites keep the light
    at the stop line on the driver's near (left) kerb, where the primary
    signal goes -- and mirror it, see signal_scale."""
    d = np.array(approach["direction"], dtype=float)       # outward, toward the driver
    if not DRIVES_ON_LEFT:
        ahead = min((a for a in junction["approaches"] if a is not approach),
                    key=lambda a: float(np.dot(a["direction"], d)), default=None)
        if ahead is not None and float(np.dot(ahead["direction"], d)) < -0.7:
            b = np.array(ahead["direction"], dtype=float)  # the driver carries on along +b
            reach = ahead["trim"] + 1.0
            if crossing_here(junction, ahead):
                reach = crossing_reach(ahead) + CROSSWALK_DEPTH / 2 + 0.5
            if ahead["reach"] > reach:
                right = np.array([b[1], -b[0]])
                at = (np.array(point_at_distance(ahead["outward_points"], reach))
                      + right * (ahead["width"] / 2 + POST_SETBACK))
                return at.tolist(), _yaw_facing(-b)
    return list(near_post), _yaw_facing(d)


def control_posts(junction):
    """Where each approach's stop or give-way line goes and where its sign or
    light stands, for build_junction and for the preview to draw the same.

    Yields (approach, line_a, line_b, post_position, outward_heading_deg)."""
    if same_road_split(junction):
        return                               # nothing to stop for where a road splits
    for approach in junction["minor"]:
        if is_stub(approach) or is_exit(approach):
            continue
        d = approach["direction"]
        heading = math.degrees(math.atan2(d[1], d[0]))
        # `normal` is to the right of the OUTWARD direction, which is the
        # left of a driver arriving along it.
        normal = np.array([d[1], -d[0]])
        near_side = normal if DRIVES_ON_LEFT else -normal
        half_w = approach["width"] / 2

        line_pos = np.array(point_at_distance(approach["outward_points"],
                                              stop_line_reach(junction, approach)))
        if approach["edge"].get("oneway"):
            a = (line_pos - normal * half_w).tolist()
            b = (line_pos + normal * half_w).tolist()
        else:
            # A two-way road stops only the lanes arriving: from the centre
            # line to the kerb. Across the full width, a 4-lane road's stop
            # line ran through the lanes leaving the junction too.
            a = line_pos.tolist()
            b = (line_pos + near_side * half_w).tolist()
        post_at = (line_pos + near_side * (half_w + POST_SETBACK)).tolist()
        yield approach, a, b, post_at, heading


def _minor_approaches(approaches):
    """Which of a junction's approaches give way, ranking by road class and,
    if that ties across all of them, by whichever name most of the roads
    meeting here share (the odd one out gives way) -- and if that's still
    tied, a deterministic fallback so exactly one approach keeps priority."""
    ranks = [PRIORITY_RANK.get(a["edge"]["highway"], 0) for a in approaches]
    best = max(ranks)
    minor = [a for a, r in zip(approaches, ranks) if r < best]
    if minor:
        return minor

    names = Counter(a["edge"]["name"] for a in approaches if a["edge"]["name"])
    common = names.most_common()
    # a clear majority name keeps priority; a 2-2 tie is no majority at all,
    # and most_common() would pick one by insertion order, which differs
    # from one node of a junction cluster to the next
    if common and common[0][1] >= 2 and (len(common) == 1 or common[0][1] > common[1][1]):
        return [a for a in approaches if a["edge"]["name"] != common[0][0]]

    # Still tied: the road whose name sorts first keeps priority. Arbitrary,
    # but the SAME arbitrary answer at every node of a cluster, so a dual
    # carriageway's four signal nodes all show the same road green.
    ordered = sorted(approaches, key=lambda a: (a["edge"]["name"] or "~", a["edge"]["id"]))
    lead = ordered[0]["edge"]["name"]
    if lead:
        return [a for a in approaches if a["edge"]["name"] != lead]
    return ordered[1:]


def _is_one_way(link):
    return all(e.get("oneway") for e in link["edges"])


def _names(link):
    return {e["name"] for e in link["edges"] if e["name"]}


def _side_trims(link, side):
    """(start, end) pavement trims for one side of a link (+1 = left)."""
    if side > 0:
        return link["start_left_trim"], link["end_left_trim"]
    return link["start_right_trim"], link["end_right_trim"]


class _Track:
    """A drawn centreline, with what a nearest-point query needs."""

    def __init__(self, link):
        self.link = link
        self.points = np.array(resample_polyline(filleted_path(link["shape"], CORNER_RADIUS),
                                                 RESAMPLE_STEP), dtype=float)
        self.seg = self.points[1:] - self.points[:-1]
        self.seg_len = np.maximum(np.linalg.norm(self.seg, axis=1), 1e-9)
        self.cum = np.concatenate([[0.0], np.cumsum(self.seg_len)])
        self.length = float(self.cum[-1])

    def nearest(self, p):
        """(nearest point, its station, unit direction there)."""
        a = self.points[:-1]
        t = np.clip(((p - a) * self.seg).sum(1) / (self.seg_len ** 2), 0.0, 1.0)
        proj = a + t[:, None] * self.seg
        i = int(np.argmin(np.linalg.norm(p - proj, axis=1)))
        return proj[i], float(self.cum[i] + t[i] * self.seg_len[i]), self.seg[i] / self.seg_len[i]


def _twin_gap(p, direction, side, own_offset, twin):
    """How far it is from the point `p` across to `twin`'s kerb, less
    `own_offset`, as (gap, twin point, unit vector across) -- or None where
    `twin` is not running alongside `p` on `side`."""
    q, station, twin_dir = twin.nearest(p)
    across = q - p
    distance = float(np.linalg.norm(across))
    if distance < 1e-6 or station <= 0.5 or station >= twin.length - 0.5:
        return None                          # at its end: continuing, not alongside
    u = across / distance
    if abs(float(np.dot(direction, twin_dir))) < TWIN_PARALLEL_COS:
        return None
    if abs(float(np.dot(direction, u))) > TWIN_ACROSS_MAX_COS:
        return None
    cross = direction[0] * across[1] - direction[1] * across[0]
    if (cross > 0) != (side > 0):
        return None
    return distance - own_offset - twin.link["width"] / 2, q, u


def _directions(points):
    pts = np.asarray(points, dtype=float)
    d = np.gradient(pts, axis=0)
    return d / np.maximum(np.linalg.norm(d, axis=1)[:, None], 1e-9)


def _cluster_interior_side(link, junctions):
    """For a short link inside a junction cluster of three or more nodes, the
    side (+1 left, -1 right) that faces the middle of the cluster -- or None.

    Only that side loses its pavement. Both sides went at first, which is
    right for two dual roads crossing, where a stub's outer side faces a
    median nose that paves it anyway, and wrong for a small triangular
    junction like Rennes Drive at Exeter, where the outer side is a real
    kerb and removing it left the corners jagged."""
    if polyline_length(link["shape"]) >= STUB_LINK_M:
        return None
    a = junctions.get(link["start"])
    if a is None or link["end"] not in a.get("cluster", []) or len(a["cluster"]) < 3:
        return None
    centre = np.mean(np.array(a["cluster_points"], dtype=float), axis=0)
    p0, p1 = np.array(link["shape"][0], dtype=float), np.array(link["shape"][-1], dtype=float)
    d = p1 - p0
    to_centre = centre - (p0 + p1) / 2
    return 1 if d[0] * to_centre[1] - d[1] * to_centre[0] > 0 else -1


def _keep_run(run, runs):
    if len(run) >= 2 and polyline_length(run) >= MIN_WALK_RUN_M:
        runs.append(run)


def plan_pavements(links, junctions):
    """Decides every pavement run and median in the scene, once, so that
    build_link and the preview draw the same thing.

    Sets on each link: `walk_runs` {+1: [paths], -1: [paths]}, `medians`
    [[x, y, width] lists], and `walk_suppressed`, the (end, side) pairs whose
    pavement was removed on purpose, for kerb corners to skip."""
    tracks = {id(link): _Track(link) for link in links}
    twins = {id(link): [] for link in links}
    candidates = [link for link in links if _is_one_way(link) and _names(link)
                  and polyline_length(link["shape"]) >= STUB_LINK_M]
    for i, a in enumerate(candidates):
        for b in candidates[i + 1:]:
            if _names(a) & _names(b):
                twins[id(a)].append(b)
                twins[id(b)].append(a)

    order = {id(link): i for i, link in enumerate(links)}
    for link in links:
        link["walk_runs"] = {1: [], -1: []}
        link["medians"] = []
        link["seams"] = []
        link["twin_tracks"] = [tracks[id(t)] for t in twins[id(link)]]
        link["walk_suppressed"] = set()

        interior = _cluster_interior_side(link, junctions)
        offset = link["width"] / 2 + SIDEWALK_WIDTH / 2
        for side in (1, -1):
            if side == interior:
                link["walk_suppressed"] |= {("start_trim", side), ("end_trim", side)}
                continue
            path = filleted_path(link["shape"], CORNER_RADIUS, offset=side * offset)
            trimmed = trim_polyline(path, *_side_trims(link, side))
            # A ring tighter than the sidewalk's own offset has no room for
            # one round the inside of it, and forcing one in crosses itself.
            # Tested AFTER trimming: a loop crosses itself only where it
            # closes on its own junction, which the trim removes.
            if not trimmed or self_intersects(trimmed):
                continue
            points = resample_polyline(trimmed, RESAMPLE_STEP)
            if not twins[id(link)]:
                link["walk_runs"][side].append(points)
                continue

            arr = np.asarray(points, dtype=float)
            beside = []
            for p, d in zip(arr, _directions(arr)):
                # measured from the pavement's centre, so its own inner edge
                # is half a pavement back toward the twin (negative offset)
                gaps = [g for g in (_twin_gap(p, d, side, -SIDEWALK_WIDTH / 2,
                                              tracks[id(t)]) for t in twins[id(link)]) if g]
                beside.append(any(g[0] <= MEDIAN_MAX_KERB_GAP for g in gaps))
            runs = link["walk_runs"][side]
            run = []
            for p, hidden in zip(points, beside):
                if hidden:
                    _keep_run(run, runs)
                    run = []
                else:
                    run.append(p)
            _keep_run(run, runs)
            # An end counts as removed when no kept pavement reaches it --
            # not when its first point is beside the twin. The twin test
            # fails for the first metre or so at a node, and the fragment it
            # leaves is too short to keep, so a side with no pavement at all
            # was still getting its kerb corner.
            if not runs or runs[0][0] is not points[0]:
                link["walk_suppressed"].add(("start_trim", side))
            if not runs or runs[-1][-1] is not points[-1]:
                link["walk_suppressed"].add(("end_trim", side))

        # one median per pair, drawn by whichever twin comes first
        twin_ids = {id(t) for t in twins[id(link)]}
        for twin in twins[id(link)]:
            if order[id(twin)] > order[id(link)]:
                medians, seams = _median_runs(link, tracks[id(link)], tracks[id(twin)],
                                              junctions, twin_ids)
                link["medians"].extend(medians)
                link["seams"].extend(seams)


def _median_end(link, which, side, junctions, twin_ids):
    """How far from its node the median on `side` of `link` stops: where its
    centreline meets the kerb of a road crossing it there.

    Not the pavement trim. That is set to clear the pavements of the roads
    it meets, and inside a junction cluster those roads -- the stubs -- have
    none any more, so a median cut there stopped a metre or two short and
    left a notch of grass at every nose. Its square end is centred on the
    kerb line, so of the two small triangles either side of a slightly
    oblique kerb, one is pavement over the road and one is grass, each half
    the size either would be alone."""
    node_id = link["start"] if which == "start_trim" else link["end"]
    junction = junctions.get(node_id)
    if junction is None:
        return 0.0
    own = next((a for a in junction["approaches"]
                if a["link"] is link and a["which"] == which), None)
    if own is None:
        return 0.0
    # the approach runs outward, so at the end its left is the link's right
    approach_side = side if which == "start_trim" else -side
    reach = 0.0
    for other in junction["approaches"]:
        if other is own or id(other["link"]) in twin_ids:
            continue
        crossing = _edge_crossing(own, other, link["width"] / 2 + SIDEWALK_WIDTH / 2,
                                  other["width"] / 2)
        if crossing is None:
            continue
        cross = (own["direction"][0] * other["direction"][1]
                 - own["direction"][1] * other["direction"][0])
        if (cross > 0) != (approach_side > 0):
            continue
        reach = max(reach, min(crossing, JUNCTION_TRIM_MAX))
    return reach


MEDIAN_EXTEND_MAX_M = 8.0      # how far a median end may be carried to its kerb


def _median_runs(link, own, twin, junctions, twin_ids):
    """The median between `link` and `twin`, as runs of [x, y, width].

    Each run that ends near a junction is carried on to that junction's
    kerb line at its end width. The twin test only succeeds from the first
    3 m sample clearly alongside, so without this a median started up to a
    sample late and left grass at its nose."""
    runs, seams = [], []
    dirs = _directions(own.points)
    for side in (1, -1):
        start_cut = _median_end(link, "start_trim", side, junctions, twin_ids)
        end_cut = _median_end(link, "end_trim", side, junctions, twin_ids)
        stop = own.length - end_cut
        run, seam = [], []

        def close(run):
            if len(run) < 2:
                return
            first, last = run[0], run[-1]
            if start_cut > 0 and 0 < first["station"] - start_cut <= MEDIAN_EXTEND_MAX_M:
                run.insert(0, _median_point_at(own, start_cut, first))
            elif first["station"] > RESAMPLE_STEP:
                # a hand-over, not a junction: the pavement that takes over
                # starts on its own sample, so reach back one to meet it
                run.insert(0, _median_point_at(own, first["station"] - RESAMPLE_STEP, first))
            if end_cut > 0 and 0 < stop - last["station"] <= MEDIAN_EXTEND_MAX_M:
                run.append(_median_point_at(own, stop, last))
            elif last["station"] < own.length - RESAMPLE_STEP:
                run.append(_median_point_at(own, last["station"] + RESAMPLE_STEP, last))
            runs.append([[r["x"], r["y"], r["w"]] for r in run])

        for p, d, station in zip(own.points, dirs, own.cum):
            found = None
            if start_cut <= station <= stop:
                found = _twin_gap(p, d, side, link["width"] / 2, twin)
            # Where the carriageways overlap, the road is one road and the
            # line between the directions runs down the middle of the overlap.
            if found and found[0] < 0:
                gap, _q, u = found
                centre = p + u * (link["width"] / 2 + gap / 2)
                seam.append([float(centre[0]), float(centre[1])])
            else:
                if len(seam) >= 2:
                    seams.append(seam)
                seam = []
            if found and MEDIAN_MIN_WIDTH <= found[0] <= MEDIAN_MAX_KERB_GAP:
                gap, _q, u = found
                centre = p + u * (link["width"] / 2 + gap / 2)
                run.append({"x": float(centre[0]), "y": float(centre[1]), "w": float(gap),
                            "station": float(station), "reach": link["width"] / 2 + gap / 2,
                            "u": u})
                continue
            close(run)
            run = []
        close(run)
        if len(seam) >= 2:
            seams.append(seam)
    return runs, seams


def _median_point_at(own, station, like):
    """A median point at `station` on `own`, the same distance across and the
    same width as the point `like`."""
    base = np.array(point_at_distance(own.points.tolist(), station))
    centre = base + like["u"] * like["reach"]
    return {"x": float(centre[0]), "y": float(centre[1]), "w": like["w"],
            "station": station, "reach": like["reach"], "u": like["u"]}


def spline_widths(obj, points_xyw, color, z=GROUND_Z, configuration=PATH_CONFIG):
    """A spline whose width changes point to point. QLabs takes a width per
    point, which is what lets a median follow the real gap."""
    obj.spawn_degrees(location=[0, 0, 0], rotation=[0, 0, 0], scale=[1, 1, 1],
                      configuration=configuration, waitForConfirmation=True)
    obj.set_points(color=color, pointList=[[p[0], p[1], z, p[2]] for p in points_xyw],
                   alignEndPointTangents=False, waitForConfirmation=True)


def cluster_paving(junction):
    """The asphalt patch spanning a junction cluster of three or more nodes,
    as (from, to, width), for the one member that draws it. The carriageways
    run along the cluster's edges and leave its middle bare once the stubs
    between them lose their pavements."""
    members = junction.get("cluster", [])
    if len(members) < 3 or not junction.get("cluster_owner"):
        return None
    from shapely.geometry import MultiPoint
    box = MultiPoint([tuple(p) for p in junction["cluster_points"]]).minimum_rotated_rectangle
    if box.geom_type != "Polygon":
        return None
    c = np.array(box.exterior.coords[:4])
    sides = [float(np.linalg.norm(c[(i + 1) % 4] - c[i])) for i in range(4)]
    if sides[0] >= sides[1]:
        a, b, width = (c[1] + c[2]) / 2, (c[3] + c[0]) / 2, sides[1]
    else:
        a, b, width = (c[0] + c[1]) / 2, (c[2] + c[3]) / 2, sides[0]
    # the nodes are carriageway CENTRES, so the patch can grow by a lane
    # each way and still sit on asphalt
    return a.tolist(), b.tolist(), width + 2.0


def clearance_of(node_id, junctions):
    return junctions[node_id]["radius"] if node_id in junctions else 0.0


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------

def build_link(qlabs, road, walk, paint, link, junctions):
    """Draws one road: pavement, both sidewalks and its lane markings, each
    built by the same filleted construction at a different offset, so they
    are parallel by construction rather than by calculation."""
    shape, radius = link["shape"], CORNER_RADIUS

    # The carriageway stops just inside the paved junction rather than running
    # on to the node: a squared-off end carried all the way in sticks out past
    # whatever it meets, which at a shallow fork leaves a long wedge of
    # asphalt lying beyond the road it was supposed to join.
    carriageway = trim_polyline(filleted_path(shape, radius),
                                 link["start_road_trim"], link["end_road_trim"])
    if carriageway:
        spline_path(road, resample_polyline(carriageway, RESAMPLE_STEP), link["width"],
                     ASPHALT, z=GROUND_Z, configuration=PATH_CONFIG)

    start_clear = link["start_road_trim"]
    end_clear = link["end_road_trim"]

    # which pavements exist, and the medians between dual carriageways, are
    # decided once for the whole scene in plan_pavements
    for side in (1, -1):
        for run in link["walk_runs"][side]:
            spline_path(walk, run, SIDEWALK_WIDTH, SIDEWALK_COLOR,
                         z=GROUND_Z + 0.03, configuration=PATH_CONFIG)
    for median in link["medians"]:
        spline_widths(walk, median, SIDEWALK_COLOR, z=GROUND_Z + 0.03)

    if not link["marked"]:
        return

    mark_start = link["start_mark_trim"]
    mark_end = link["end_mark_trim"]
    centre = trim_polyline(filleted_path(shape, radius), mark_start, mark_end)
    if not centre:
        return

    for line, style, colour, pattern in marking_runs(link):
        if pattern is None:
            spline_path(paint, resample_polyline(line, RESAMPLE_STEP), 0.12,
                         colour, z=GROUND_Z + 0.02, configuration=PATH_CONFIG)
        else:
            dash, gap = pattern
            draw_dashed_polyline(paint, line, dash=dash, gap=gap,
                                  width=0.12, color=colour, z=GROUND_Z + 0.021,
                                  configuration=LINEAR)


LANE_DASH, LANE_GAP = 3.0, 6.0          # lane divider: longer marks than a centre line
YELLOW_PAIR_GAP = 0.3                   # between the two lines of a double yellow


def _runs_with_travel(link):
    """True if the link's point order is its direction of travel, False if
    against it, None if two-way or unknown."""
    first = link["edges"][0]
    travel = first.get("travel")
    if not first.get("oneway") or not travel:
        return None
    return travel[0] == link["start"]


def lane_markings(link):
    """The longitudinal lines on a link, as (offset, style, colour), offset
    positive to the left of the link's point order.

    Lanes come from the tagged edge that sets the link's width, and are
    spaced across the ACTUAL width, so a lane count and a class-default
    width can never disagree about where the lines go. UK roads separate
    the two directions with a dashed white line; North American ones with
    yellow -- double on a road of four lanes or more, and a pair bounding
    the shared centre lane where the count is odd. A one-way carriageway has
    no centre line at all, only lane dividers, and in North America a yellow
    line along its left kerb: where two one-way carriageways meet, those two
    make the double yellow down the middle of the road."""
    width = link["width"]
    widest = max(link["edges"], key=lambda e: e["width"])
    lanes = widest.get("lanes") or max(1, round(width / lane_width(widest["highway"])))
    lane = width / lanes
    half = width / 2 - 0.25
    white, yellow = LANE_WHITE, (LANE_WHITE if DRIVES_ON_LEFT else LANE_YELLOW)
    out = []

    forward = _runs_with_travel(link) if all(e.get("oneway") for e in link["edges"]) else None
    one_way = all(e.get("oneway") for e in link["edges"])
    if one_way:
        # kerb lines: yellow on the left of travel in North America
        left_colour = yellow if forward is True else white
        right_colour = yellow if forward is False else white
        out += [(half, "solid", left_colour), (-half, "solid", right_colour)]
        out += [(width / 2 - k * lane, "dashed", white) for k in range(1, lanes)]
        return out

    out += [(half, "solid", white), (-half, "solid", white)]
    if lanes < 2:
        return out
    per_side = lanes // 2
    centre_lane = lanes % 2 == 1
    inner = lane / 2 if centre_lane else 0.0      # where each direction starts
    if DRIVES_ON_LEFT:
        out.append((0.0, "centre", white))
    elif centre_lane:
        out += [(inner, "solid", yellow), (-inner, "solid", yellow)]
    elif lanes >= 4:
        out += [(YELLOW_PAIR_GAP / 2, "solid", yellow), (-YELLOW_PAIR_GAP / 2, "solid", yellow)]
    else:
        # solid: a dashed yellow means passing is allowed, which on urban
        # two-lane roads it almost never is -- Waterloo's Ring Road is solid
        # -- and a dashed line costs one actor per dash
        out.append((0.0, "solid", yellow))
    for k in range(1, per_side):
        for sign in (1, -1):
            out.append((sign * (inner + k * lane), "dashed", white))
    return out


MARK_SAMPLE_M = 1.0


def _outside_twins(points, twins):
    """Splits a marking line into the runs that do not lie on a twin
    carriageway. Where twin carriageways overlap, each one's own kerb line
    and lane dividers run straight through the other's lanes."""
    if not twins:
        return [points]
    pts = resample_polyline(points, MARK_SAMPLE_M)
    runs, run = [], []
    for p in pts:
        arr = np.asarray(p, dtype=float)
        inside = any(float(np.linalg.norm(arr - t.nearest(arr)[0])) < t.link["width"] / 2 + 0.25
                     for t in twins)
        if inside:
            if len(run) >= 2:
                runs.append(run)
            run = []
        else:
            run.append(p)
    if len(run) >= 2:
        runs.append(run)
    return runs


def _dash_pattern(style):
    return (CENTRE_DASH, CENTRE_GAP) if style == "centre" else (LANE_DASH, LANE_GAP)


def _phased(run, style, at_start, at_end):
    """(points, (dash, gap)) for a dashed run, the pattern lined up on any
    end that carries on through a node.

    Every link starts its own pattern with a dash, so where a dual road's
    lane lines run on past a side road the two links' patterns met at the
    node at whatever phase each had reached -- two dashes nose to tail, or a
    gap half again too long. A through end instead starts half a gap clear
    of the node, so the two sides make one gap there; with both ends through,
    the pattern is stretched a little to fit a whole number of periods."""
    dash, gap = _dash_pattern(style)
    if at_end and not at_start:
        run, at_start, at_end = list(reversed(run)), True, False
    if not at_start:
        return run, (dash, gap)
    if at_end:
        length = polyline_length(run)
        periods = max(1, round(length / (dash + gap)))
        scale = length / (periods * (dash + gap))
        dash, gap = dash * scale, gap * scale
    return trim_polyline(run, gap / 2, 0.0) or run, (dash, gap)


CROSSING_MARK_CLEAR_M = CROSSWALK_DEPTH / 2 + 0.4   # lines stop this far each side of a zebra


EDGE_PIECE_MIN_M = 2.0         # an edge-line scrap shorter than this is dropped


def _clear_of(points, areas):
    """The parts of a line outside every one of `areas`."""
    if not areas:
        return [points]
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    rest = LineString([p[:2] for p in points]).difference(unary_union(areas))
    parts = [rest] if rest.geom_type == "LineString" else list(getattr(rest, "geoms", []))
    return [[list(c) for c in part.coords] for part in parts
            if part.geom_type == "LineString" and part.length >= EDGE_PIECE_MIN_M]


def _clear_of_crossings(points, crossings):
    """Splits a marking line into the runs clear of any mid-block zebra."""
    if not crossings:
        return [points]
    pts = resample_polyline(points, MARK_SAMPLE_M)
    runs, run = [], []
    for p in pts:
        arr = np.asarray(p[:2], dtype=float)
        if any(abs(float(np.dot(arr - at, along))) < CROSSING_MARK_CLEAR_M
               and float(np.linalg.norm(arr - at)) < width
               for at, along, width in crossings):
            if len(run) >= 2:
                runs.append(run)
            run = []
        else:
            run.append(p)
    if len(run) >= 2:
        runs.append(run)
    return runs


def marking_runs(link):
    """Every longitudinal line to paint along a link, fully resolved, as
    (points, style, colour, pattern): trimmed back from the junctions, clear
    of any twin carriageway and mid-block zebra, and with the seam line where
    twins overlap. `pattern` is (dash, gap) for a dashed line, None for a
    solid one."""
    if not link["marked"]:
        return []
    radius = CORNER_RADIUS
    out = []
    through = link.get("through_ends", {})
    crossings = [(np.asarray(c["at"], dtype=float), np.asarray(c["along"], dtype=float),
                  link["width"]) for c in link.get("midblock_crossings", [])]
    for offset, style, colour in lane_markings(link):
        start, end = link["start_mark_trim"], link["end_mark_trim"]
        # a one-sided junction on a dual road breaks only the edge line across
        # the side road's mouth: see _markings_through
        # through the node, and an edge line is cut by the side road's own
        # carriageway instead (_edge_line_clips), which also leaves the far
        # kerb's line whole
        kerb = abs(offset) >= link["width"] / 2 - 0.5
        runs_on = set(through)
        if "start_trim" in through:
            start = 0.0
        if "end_trim" in through:
            end = 0.0
        line = trim_polyline(filleted_path(link["shape"], radius, offset=offset), start, end)
        if not line:
            continue
        pieces = _outside_twins(line, link.get("twin_tracks"))
        if kerb:
            pieces = [q for run in pieces for q in _clear_of(run, link.get("edge_clips"))]
        for run in pieces:
            for piece in _clear_of_crossings(run, crossings):
                if style == "solid":
                    out.append((piece, style, colour, None))
                    continue
                at_start = "start_trim" in runs_on and np.allclose(piece[0][:2], line[0][:2])
                at_end = "end_trim" in runs_on and np.allclose(piece[-1][:2], line[-1][:2])
                piece, pattern = _phased(piece, style, at_start, at_end)
                out.append((piece, style, colour, pattern))
    for seam in link.get("seams", []):
        if polyline_length(seam) < 2 * MARK_SAMPLE_M:
            continue
        if DRIVES_ON_LEFT:
            out.append((seam, "dashed", LANE_WHITE, _dash_pattern("dashed")))
            continue
        for side in (1, -1):
            line = filleted_path(seam, radius, offset=side * YELLOW_PAIR_GAP / 2)
            if not self_intersects(line):
                out.append((line, "solid", LANE_YELLOW, None))
    return out


def kerb_corner_points(junction):
    """Where each pair of pavements meets round the junction.

    A pavement is cut back to the point where its kerb line crosses the next
    road's, so the two pavements meeting at a corner end at the SAME point --
    they touch, they don't overlap. Two ribbons crossing at a point still
    leave a wedge between their squared-off ends, and that wedge is the notch
    of grass that shows at junction corners. This finds those points."""
    corners = []
    for approach in junction["approaches"]:
        half_plus_walk = approach["width"] / 2 + SIDEWALK_WIDTH / 2
        direction = np.array(approach["direction"])
        left = np.array([-direction[1], direction[0]])
        for side, cut in ((1, approach["left_trim"]), (-1, approach["right_trim"])):
            if cut <= 0:
                continue                       # nothing joins on this side
            # the approach's left is its link's left at the start, right at the end
            link_side = side if approach["which"] == "start_trim" else -side
            if (approach["which"], link_side) in approach["link"].get("walk_suppressed", ()):
                continue                       # a median or a cluster stub: no corner
            met = approach.get("corners", {}).get(side)
            if met is not None:
                corners.append((met, direction))
                continue
            along = np.array(point_at_distance(approach["outward_points"], cut))
            corners.append((along + left * side * half_plus_walk, direction))
    return corners


def build_kerb_corners(walk, node, junction):  # noqa: ARG001 - node kept for symmetry
    """Wraps the pavement round each junction corner.

    The wedge between two pavement ends lies within half a pavement's width
    of where they meet, and entirely on the far side from the junction -- the
    near side is already paved as carriageway. So a short patch run outward
    from that point closes it, without laying pavement across the road the
    way simply extending the ribbons did (that took pavements lying in a
    carriageway from 43 to 194).

    Sizing these needed a metric that models ribbon ends as SQUARE, the way
    QLabs draws them. Measuring coverage as distance-to-centreline gives them
    rounded ends, which reports corners as closed when they are not -- it said
    this scene had no wedges left while a capture of one junction showed
    four."""
    drawn = set()
    for corner, along in kerb_corner_points(junction):
        key = (round(corner[0], 2), round(corner[1], 2))
        if key in drawn:
            continue                           # both pavements name the same corner
        drawn.add(key)

        # Square up to the road, not to the bisector out of the junction. The
        # gaps are the quadrants of two ribbons crossing, so a patch aligned
        # with one of them lands square on them; aligned to the bisector it
        # sits at 45 degrees and its corners reach 1.41x as far along each
        # road, spilling onto the carriageway. Measured, squaring up closes
        # 4.2 m2 of grass for 10.6 m2 on asphalt against 10.4 and 28.1.
        spline_segment(walk,
                        (corner - along * (CORNER_PATCH_SIZE / 2)).tolist(),
                        (corner + along * (CORNER_PATCH_SIZE / 2)).tolist(),
                        CORNER_PATCH_SIZE, SIDEWALK_COLOR,
                        z=GROUND_Z + 0.03, configuration=LINEAR)


def spawn_crossing(crosswalk, position, heading, width):
    """One zebra across a road `width` wide, centred on `position`, for a road
    running at `heading` degrees; see build_junction for the asset's axes."""
    copies = max(1, int(round(width / CROSSWALK_PIECE_M)))
    piece = width / copies
    d = np.array([math.cos(math.radians(heading)), math.sin(math.radians(heading))])
    across = np.array([-d[1], d[0]])
    for i in range(copies):
        at = np.array(position[:2], dtype=float) + across * ((i + 0.5) * piece - width / 2)
        crosswalk.spawn_degrees(location=[float(at[0]), float(at[1]), GROUND_Z + 0.035],
                                 rotation=[0, 0, heading + 90],
                                 scale=[1.0, 1.0, piece / CROSSWALK_ASSET_LENGTH],
                                 configuration=0, waitForConfirmation=True)


def build_junction(qlabs, road, walk, paint, crosswalk, node, junction):
    center = [node["x"], node["y"]]
    radius = junction["radius"]

    # Pave the middle of the junction with a single straight patch aligned to
    # the widest road, rather than a disc.
    #
    # fill_disc draws its circle as a 24-point ring carrying a ribbon as wide
    # as the whole radius -- segments of 0.46 m carrying 3.5 m of width. That
    # is the same shape of point list that made the road ribbons flap at
    # corners, and here the disc sits exactly tangent to the kerb, so anything
    # it overshoots by goes straight out through the pavement. A two-point
    # patch has no joints to overshoot at, and because it is aligned to the
    # widest road and no wider than that road, it cannot reach past its kerb.
    widest = max(junction["approaches"], key=lambda a: a["width"])
    along = np.array(widest["direction"]) * radius
    if radius > 0:
        spline_segment(road, (np.array(center) - along).tolist(),
                        (np.array(center) + along).tolist(),
                        radius * 2, ASPHALT, z=GROUND_Z, configuration=LINEAR)

    paving = cluster_paving(junction)
    if paving:
        spline_segment(road, paving[0], paving[1], paving[2], ASPHALT, z=GROUND_Z,
                        configuration=LINEAR)

    build_kerb_corners(walk, node, junction)
    for a, b in junction.get("walk_bridges", []):
        spline_segment(walk, a, b, SIDEWALK_WIDTH, SIDEWALK_COLOR,
                        z=GROUND_Z + 0.03, configuration=LINEAR)

    if junction["control"] in ROUNDABOUT_TAGS:
        fill_disc(paint, center, radius * 0.45, LANE_WHITE, z=GROUND_Z + 0.021, num_points=20)

    for approach, crossing_pos, heading in crossings(junction):
        # The zebra has to lie across the road, so its extent runs along
        # heading+90. At rotation 0 the asset extends along x, so that IS the
        # rotation. (90-heading also reproduces the two right-angled examples
        # in city_roads.py, because the zebra is symmetric under a 180 degree
        # flip -- but it is wrong by twice the heading everywhere else, which
        # is 45 degrees out on a road running at 22.5.)
        # A zebra runs kerb to kerb, so it should match the carriageway.
        # Kerb to kerb at its own depth, laid as however many copies keep each
        # near the asset's own length. The asset has nine stripes whatever
        # its scale, so one copy stretched across Woodbine's 14 m spaced them
        # twice as far apart as one across McIntosh's 7 m; two copies of 7 m
        # match it. The edge lines run along the length, so copies butted
        # end to end read as one crossing.
        spawn_crossing(crosswalk, crossing_pos, heading, approach["width"])

    control = junction["control"]
    for approach, a, b, post_at, heading in control_posts(junction):
        if control == "traffic_signals":
            spline_segment(paint, a, b, 0.3, LANE_WHITE, z=GROUND_Z + 0.022,
                            configuration=LINEAR)
            light = QLabsTrafficLight(qlabs)
            mount, yaw = signal_mount(junction, approach, post_at)
            light.spawn_degrees(location=[mount[0], mount[1], GROUND_Z],
                                 rotation=[0, 0, yaw], scale=signal_scale(),
                                 waitForConfirmation=True)
            # A still scene, so one phase: the road with priority runs green
            # and everything that would give way to it waits at red.
            waits = any(other is approach for other in junction["gives_way"])
            light.set_color(light.COLOR_RED if waits else light.COLOR_GREEN)
            continue

        # Stop where the junction or the map says, and by default in North
        # America, where the minor road at an ordinary junction stops; a
        # give-way is the UK default and rare as one there.
        if control != "ring" and (control == "stop" or approach.get("mapped_stop")
                                  or not DRIVES_ON_LEFT):
            spline_segment(paint, a, b, 0.3, LANE_WHITE, z=GROUND_Z + 0.022,
                            configuration=LINEAR)
            sign = QLabsStopSign(qlabs)
        else:
            draw_dashed_line(paint, a, b, dash=0.3, gap=0.2, width=0.3,
                              color=LANE_WHITE, z=GROUND_Z + 0.022, configuration=LINEAR)
            sign = QLabsYieldSign(qlabs)
        sign.spawn_degrees(location=[post_at[0], post_at[1], GROUND_Z],
                            rotation=[0, 0, heading + SIGN_FACING_OFFSET_DEG],
                            scale=[1, 1, 1], waitForConfirmation=True)
