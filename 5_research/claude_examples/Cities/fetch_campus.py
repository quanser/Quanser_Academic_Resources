"""One-time data fetch for campus_scene.py: roads AND buildings, any campus.

The road pipeline projects to metres, collapses to undirected, keeps only
what you can drive to and re-centres on the campus, driven by a campus name
from campus_sites.py. It also pulls building footprints. It started as the
Southampton-only fetch_southampton_roads.py, now in legacy/.

    python fetch_campus.py exeter
    python fetch_campus.py southampton

Buildings come from OSM the same way the roads do, so no imagery or tracing
is involved. Each footprint is reduced to boxes, because QLabs builds from
boxes and has no polygon extrusion. A building that nearly fills its
bounding rectangle is that rectangle. Anything more awkward -- an L, a
courtyard block, a curved terrace -- is rasterised and covered with up to
MAX_BUILDING_PARTS boxes, framed on its longest wall. Both numbers that
matter are reported: how much ground the boxes cover against the real
footprints, and how far they sit off the building's own walls.

Heights come from the `height` tag where a building has been surveyed, from
`building:levels` times a storey height otherwise, and from a default when
OSM knows neither.
"""

import json
import os
import math
import sys
import time

import networkx as nx
import numpy as np
import osmnx as ox

from shapely import affinity, prepared
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from campus_sites import site, data_path

# Three, not six: from a shared corporate IP Overpass can turn every request
# away for as long as you keep asking, while the same query from another IP
# goes straight through. Six attempts with growing waits spent five minutes
# waiting before the roads fell back to the OSM API; three spend one.
RETRY_ATTEMPTS = 3
RETRY_BASE_WAIT_S = 20

# A single box is honest for a rectangular building and a lie for an L or a
# courtyard block: the minimum-area rectangle of an L spans the empty corner
# too, so Parkes Building came out as a 10,237 m2 slab over a 4,156 m2
# footprint. Anything fitting worse than GOOD_FIT is covered with up to
# MAX_BUILDING_PARTS boxes instead, found by rasterising the footprint in its
# own frame and greedily taking the largest clear rectangle each time.
GOOD_FIT = 0.80
MAX_BUILDING_PARTS = 4
PART_CELL_M = 2.0
PART_TARGET_COVERAGE = 0.92
# A box smaller than this is not a wing, it is the rasteriser chasing a
# diagonal wall two metres at a time: a 45-degree facade on an industrial
# unit came out as a row of 4 x 8 m teeth. Real annexes are bigger than 4%
# of the building they are attached to; leave the rest uncovered.
PART_MIN_AREA_M2 = 40.0
PART_MIN_FRACTION = 0.04
# ...and no box thinner than two cells. The largest box in a frame stops a
# cell short of the wall, and the 2 m strip left behind clears the area
# floor on any long building while being nothing but a slab along its side.
PART_MIN_SIDE_M = 2 * PART_CELL_M

STOREY_HEIGHT_M = 3.2          # when only building:levels is known
DEFAULT_HEIGHT_M = 8.0         # when OSM knows neither height nor levels
NETWORK_TYPE = "drive"

# Lane tags. OSMnx keeps `lanes` by default and drops the rest; the split
# by direction and the turn lanes are what say a 4-lane road arriving at a
# junction is left|through|through|right and the 2 lanes leaving it are not.
LANE_TAGS = ["lanes:forward", "lanes:backward", "turn:lanes"]
for _tag in LANE_TAGS:
    if _tag not in ox.settings.useful_tags_way:
        ox.settings.useful_tags_way = list(ox.settings.useful_tags_way) + [_tag]


def _first(value):
    """OSM tags are sometimes a list when a way has conflicting values across
    its constituent segments (pre-simplification); just take the first."""
    if isinstance(value, list):
        return value[0] if value else None
    return value


def lane_count(value):
    """An OSM lane count as an int, or None. Simplification merges ways, so
    a tag can arrive as a list ("2" and "4" on one edge) -- take the most,
    which is what the carriageway has to be wide enough for."""
    values = value if isinstance(value, list) else [value]
    counts = []
    for raw in values:
        try:
            # "2;3" appears where mappers disagreed; any part will do
            counts.extend(int(float(part)) for part in str(raw).split(";") if part.strip())
        except (TypeError, ValueError):
            continue
    counts = [c for c in counts if 0 < c < 12]
    return max(counts) if counts else None


def travel_direction(directed, u, v, data):
    """[from, to] for a one-way edge, or None.

    The undirected graph's u/v is in whatever order networkx hands back --
    15 of the 17 one-way pass-through nodes in the Markham extract had both
    their edges "leaving" -- so the direction has to be read off the directed
    graph, matching on OSM way id in case two one-way edges join the same
    pair of nodes. Two-way roads get None: there is nothing to record."""
    if not data.get("oneway"):
        return None
    ways = data.get("osmid")
    ways = set(ways) if isinstance(ways, list) else {ways}

    def matches(a, b):
        for _key, other in directed.get_edge_data(a, b, default={}).items():
            theirs = other.get("osmid")
            theirs = set(theirs) if isinstance(theirs, list) else {theirs}
            if ways & theirs:
                return True
        return False

    forward, backward = matches(u, v), matches(v, u)
    if forward and not backward:
        return [str(u), str(v)]
    if backward and not forward:
        return [str(v), str(u)]
    return None


def keep_campus_component(graph, centre_xy):
    """Keeps the piece of the network the campus is actually in.

    The Southampton fetch keeps the LARGEST connected piece, which worked
    there because the campus was in it. It isn't a safe rule: at Exeter the
    largest piece is a corridor of public road west of the site (Cowley
    Bridge Road, New North Road) and the campus itself -- Stocker Road,
    Streatham Drive, Rennes Drive, North Park Road -- is a separate piece
    that got thrown away. Which piece is biggest is an accident of where the
    radius happens to cut; which piece the campus centre sits in is not."""
    components = list(nx.connected_components(graph))
    if len(components) <= 1:
        return graph

    def distance_to_centre(component):
        return min(math.dist((graph.nodes[n]["x"], graph.nodes[n]["y"]), centre_xy)
                   for n in component)

    keep = set(min(components, key=distance_to_centre))
    for component in components:
        if not keep & component and _twins_carriageway(graph, keep, component):
            keep |= component
    dropped = set(graph.nodes) - keep
    names = set()
    for u, v, data in graph.edges(data=True):
        if u in dropped or v in dropped:
            names.add(_first(data.get("name")) or "unnamed")
    print(f"  keeping the {len(keep)}-node piece the campus centre sits in; "
          f"dropping {len(components) - 1} other piece(s), {len(dropped)} nodes")
    if names:
        listed = ", ".join(sorted(names)[:8])
        more = "" if len(names) <= 8 else f", +{len(names) - 8} more"
        print(f"    dropped: {listed}{more}")
    graph.remove_nodes_from(dropped)
    return graph


# A divided road whose crossovers lie outside the radius arrives as two
# pieces, one carriageway in each: at MathWorks, Route 9's westbound side and
# every street north of it were a separate piece, so the scene got the
# eastbound half alone and drew it as a whole road. A piece is kept with the
# campus's when one of its one-way roads runs alongside a one-way road of the
# same name there -- the builder pairs the two into one road, which joins the
# pieces up. Reach is centreline to centreline: Route 9's run 10 m apart.
TWIN_REACH_M = 30.0
TWIN_MIN_RUN_M = 30.0


def _one_way_lines(graph, nodes):
    """{name: [LineString]} for the named one-way edges among `nodes`."""
    out = {}
    for u, v, data in graph.edges(nodes, data=True):
        name = _first(data.get("name"))
        if not data.get("oneway") or not name:
            continue
        line = data.get("geometry")
        if line is None:
            line = LineString([(graph.nodes[u]["x"], graph.nodes[u]["y"]),
                               (graph.nodes[v]["x"], graph.nodes[v]["y"])])
        out.setdefault(name, []).append(line)
    return out


def _twins_carriageway(graph, keep, component):
    """True if `component` carries the other carriageway of a road in `keep`."""
    theirs = _one_way_lines(graph, component)
    if not theirs:
        return False
    ours = _one_way_lines(graph, keep)
    for name, lines in theirs.items():
        if name not in ours:
            continue
        corridor = unary_union(ours[name]).buffer(TWIN_REACH_M)
        if unary_union(lines).intersection(corridor).length >= TWIN_MIN_RUN_M:
            return True
    return False


def with_retries(label, call, *args, **kwargs):
    """Overpass is a shared free service and throttles heavy users, returning
    429s and 504s and dropping connections once you have asked for a lot in
    one sitting. That surfaces through osmnx as a connect timeout, which
    looks like a network fault and isn't one. Backing off and retrying is the
    correct response; hammering a mirror instead is not."""
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            return call(*args, **kwargs)
        except Exception as error:
            if attempt == RETRY_ATTEMPTS:
                raise
            wait = RETRY_BASE_WAIT_S * attempt
            print(f"  {label}: Overpass busy ({type(error).__name__}); "
                  f"retrying in {wait}s [{attempt}/{RETRY_ATTEMPTS - 1}]")
            time.sleep(wait)


def site_centre(spec):
    """The point a site is built around, from explicit coordinates or a query.

    Three ways, in order, because only the first is guaranteed. A `centre`
    of (lat, lon) in campus_sites.py skips the geocoder entirely and always
    works. Otherwise `geocode_to_gdf` is tried, which is the best answer for
    a campus because it returns the mapped boundary and we take its middle --
    but it accepts nothing without a polygon. Falling back to `geocode` takes
    the top match of any shape, which is what finds a street address or a
    single mapped point. A company is usually neither a boundary nor a
    mapped place: "Quanser Consulting Inc, Markham" returns nothing at all,
    while its street address returns a point.
    """
    explicit = spec.get("centre")
    if explicit:
        lat, lon = explicit
        return Point(float(lon), float(lat)), "given in campus_sites.py"

    query = spec["query"]
    try:
        return ox.geocode_to_gdf(query).geometry.iloc[0].centroid, "mapped boundary"
    except Exception:
        pass
    try:
        lat, lon = ox.geocode(query)
        return Point(lon, lat), "point match, no boundary"
    except Exception:
        pass
    raise SystemExit(
        f"""Nominatim could not find {query!r}.
  A company or building name is often not mapped. Try instead:
    - its street address, e.g. '119 Spy Court, Markham, Ontario, Canada'
    - the street it is on, or the district
    - coordinates, by adding "centre": (43.85585, -79.35552) to
      the site in campus_sites.py, which skips the geocoder altogether""")


USE_OSM_API = False            # --osm-api: skip Overpass altogether
EXTRACT_IN_USE = [None]        # set by fetch() when the roads came from an extract


def fetch(name):
    spec = site(name)
    query, radius = spec["query"], spec["radius_m"]

    print(f"Geocoding {query!r}...")
    centre, how = site_centre(spec)
    print(f"  centre ({centre.y:.5f}, {centre.x:.5f}) [{how}], radius {radius} m")

    print("Downloading the drivable road network...")
    extract = None
    if USE_OSM_API:
        extract = download_osm_extract(name, centre, radius)
    graph = None
    if extract is None:
        try:
            graph = with_retries("roads", ox.graph_from_point, (centre.y, centre.x),
                                  dist=radius, network_type=NETWORK_TYPE, retain_all=True,
                                  simplify=True, truncate_by_edge=True)
        except Exception as error:
            print(f"  Overpass failed ({type(error).__name__}); trying the OSM API")
            extract = download_osm_extract(name, centre, radius)
            if extract is None:
                raise SystemExit("Neither Overpass nor the OSM API is answering.")
    if graph is None:
        graph = roads_from_extract(extract, centre, radius)
    EXTRACT_IN_USE[0] = extract
    graph = ox.project_graph(graph)
    crs = graph.graph.get("crs")
    directed = graph            # kept: the only record of one-way direction
    graph = ox.convert.to_undirected(graph)
    graph.remove_nodes_from([n for n in graph.nodes if graph.degree(n) == 0])

    # Centre the local frame on the CAMPUS, not on whatever roads survived.
    # Deriving it from the road nodes put Exeter's buildings 424 m off to one
    # side of its roads, because the two were measured from different things.
    projected, _ = ox.projection.project_geometry(Point(centre.x, centre.y),
                                                   to_crs=crs)
    origin = (projected.x, projected.y)
    graph = keep_campus_component(graph, origin)

    nodes = {str(n): {"x": round(d["x"] - origin[0], 3),
                      "y": round(d["y"] - origin[1], 3),
                      "highway": _first(d.get("highway"))}
             for n, d in graph.nodes(data=True)}

    edges = []
    for u, v, _k, d in graph.edges(keys=True, data=True):
        geometry = d.get("geometry")
        if geometry is not None:
            points = [[round(x - origin[0], 3), round(y - origin[1], 3)]
                      for x, y in geometry.coords]
        else:
            points = [[nodes[str(u)]["x"], nodes[str(u)]["y"]],
                      [nodes[str(v)]["x"], nodes[str(v)]["y"]]]
        edges.append({"u": str(u), "v": str(v),
                      "highway": _first(d.get("highway")) or "unclassified",
                      "name": _first(d.get("name")),
                      "oneway": bool(d.get("oneway")),
                      "travel": travel_direction(directed, u, v, d),
                      "lanes": lane_count(d.get("lanes")),
                      "lanes_forward": lane_count(d.get("lanes:forward")),
                      "lanes_backward": lane_count(d.get("lanes:backward")),
                      "turn_lanes": text_or_none(d.get("turn:lanes")),
                      "junction": _first(d.get("junction")),
                      "length": round(d.get("length", 0.0), 2),
                      "points": points})

    control_points = fetch_control_points(centre, radius, crs, origin)
    buildings = fetch_buildings(name, centre, radius, crs, origin,
                                 spec["min_building_area_m2"])

    out = {"meta": {"source": "OpenStreetMap, via osmnx/Overpass",
                    "campus": name,
                    "description": spec["description"],
                    "query": query,
                    "radius_m": radius,
                    "crs": str(crs),
                    "origin_utm": list(origin),
                    "note": "x/y are metres in a local frame centred on the "
                            "campus; x=east, y=north."},
           "nodes": nodes, "edges": edges, "buildings": buildings,
           "control_points": control_points}

    path = data_path(name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)

    print(f"\nWrote {path}")
    print(f"  {len(nodes)} nodes, {len(edges)} road segments, "
          f"{len(buildings)} buildings")
    if nodes:
        print(f"  extent x [{min(n['x'] for n in nodes.values()):.0f}, "
              f"{max(n['x'] for n in nodes.values()):.0f}], "
              f"y [{min(n['y'] for n in nodes.values()):.0f}, "
              f"{max(n['y'] for n in nodes.values()):.0f}] m")


# traffic_signals too: UK mappers put the signal on each approach's stop-line
# node, not on the junction, so the simplified network never sees it -- the
# University Road / Burgess Road lights at Southampton were lost that way.
CONTROL_POINT_TAGS = ["crossing", "stop", "give_way", "traffic_signals"]


OSM_API_MAP = "https://api.openstreetmap.org/api/0.6/map.json"
OSM_API_HEADERS = {"User-Agent": "QuanserVirtualLab-campus-scene/1.0 (road scene builder)"}
OSM_API_MAX_TILES = 4          # per side; a campus never needs more than 16 requests


def osm_api_points(centre, radius, crs, origin):
    """The control points straight from the main OpenStreetMap API, which is
    a separate service from Overpass and answers when Overpass is swamped.
    Its /map call returns everything in a box, so it is only for occasional
    small areas like this; a box over its 50,000-node limit is split into
    tiles. Returns None if the API cannot be reached."""
    import requests
    from pyproj import Transformer

    # the bounding box of the circle, in degrees
    lat, lon = centre.y, centre.x
    dlat = radius / 111_320.0
    dlon = radius / (111_320.0 * math.cos(math.radians(lat)))
    wanted = set(CONTROL_POINT_TAGS)
    to_local = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    cx, cy = to_local.transform(lon, lat)

    for tiles in range(1, OSM_API_MAX_TILES + 1):
        found, too_big = {}, False
        for i in range(tiles):
            for j in range(tiles):
                box = (lon - dlon + 2 * dlon * i / tiles, lat - dlat + 2 * dlat * j / tiles,
                       lon - dlon + 2 * dlon * (i + 1) / tiles,
                       lat - dlat + 2 * dlat * (j + 1) / tiles)
                try:
                    reply = requests.get(OSM_API_MAP, headers=OSM_API_HEADERS, timeout=90,
                                         params={"bbox": ",".join(f"{v:.6f}" for v in box)})
                except requests.RequestException as error:
                    print(f"  OSM API: {type(error).__name__}")
                    return None
                if reply.status_code == 400:           # too many nodes: tile finer
                    too_big = True
                    break
                if reply.status_code != 200:
                    print(f"  OSM API: HTTP {reply.status_code}")
                    return None
                for element in reply.json().get("elements", []):
                    tags = element.get("tags") or {}
                    if element.get("type") == "node" and tags.get("highway") in wanted:
                        found[element["id"]] = (element["lon"], element["lat"], tags)
            if too_big:
                break
        if too_big:
            continue
        points = []
        for lon_, lat_, tags in found.values():
            x, y = to_local.transform(lon_, lat_)
            if math.hypot(x - cx, y - cy) > radius:
                continue                               # in the box, outside the circle
            points.append({
                "kind": tags.get("highway"),
                "x": round(x - origin[0], 2), "y": round(y - origin[1], 2),
                "crossing": tags.get("crossing"), "markings": tags.get("crossing:markings"),
                "stop": tags.get("stop"), "direction": tags.get("direction"),
            })
        kinds = {}
        for point in points:
            kinds[point["kind"]] = kinds.get(point["kind"], 0) + 1
        print(f"  from the OSM API ({tiles * tiles} request{'s' if tiles > 1 else ''}): {kinds or 'none mapped'}")
        return points
    print("  OSM API: area too dense even in tiles")
    return None


OSM_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "osm_cache")
OSM_API_MAP_XML = "https://api.openstreetmap.org/api/0.6/map"

# osmnx's "drive" filter, applied by hand to data that did not come through
# Overpass: what a car may use, less service roads, private access and areas.
DRIVE_EXCLUDED_HIGHWAYS = {
    "abandoned", "bridleway", "bus_guideway", "construction", "corridor", "cycleway",
    "elevator", "escalator", "footway", "no", "path", "pedestrian", "planned", "platform",
    "proposed", "raceway", "razed", "service", "steps", "track", "busway", "via_ferrata",
}


def download_osm_extract(name, centre, radius):
    """Everything OSM has around the site, straight from the main OpenStreetMap
    API into osm_cache/<site>.osm, tiled below the API's 50,000-node limit.

    The fallback for when Overpass is swamped, as it was for most of a day
    of fetching: the API answered in half a second while Overpass timed out
    on every attempt. Its /map call is for occasional small areas -- a
    campus is several requests, once -- and the cached file means
    re-running a fetch does not ask again. Returns the path, or None."""
    import requests
    import xml.etree.ElementTree as ET

    os.makedirs(OSM_CACHE_DIR, exist_ok=True)
    path = os.path.join(OSM_CACHE_DIR, f"{name}.osm")
    if os.path.exists(path):
        print(f"  using the cached extract {path}")
        return path

    lat, lon = centre.y, centre.x
    # a little over the radius, so edges crossing the circle come whole
    reach = radius * 1.15
    dlat = reach / 111_320.0
    dlon = reach / (111_320.0 * math.cos(math.radians(lat)))
    for tiles in range(1, 6):
        found = {"node": {}, "way": {}, "relation": {}}
        too_big = False
        for i in range(tiles):
            for j in range(tiles):
                box = (lon - dlon + 2 * dlon * i / tiles, lat - dlat + 2 * dlat * j / tiles,
                       lon - dlon + 2 * dlon * (i + 1) / tiles,
                       lat - dlat + 2 * dlat * (j + 1) / tiles)
                try:
                    reply = requests.get(OSM_API_MAP_XML, headers=OSM_API_HEADERS, timeout=180,
                                         params={"bbox": ",".join(f"{v:.6f}" for v in box)})
                except requests.RequestException as error:
                    print(f"  OSM API: {type(error).__name__}")
                    return None
                if reply.status_code == 400:
                    too_big = True
                    break
                if reply.status_code != 200:
                    print(f"  OSM API: HTTP {reply.status_code}")
                    return None
                for element in ET.fromstring(reply.content):
                    if element.tag in found:
                        found[element.tag][element.get("id")] = element
            if too_big:
                break
        if too_big:
            print(f"  {tiles * tiles} tile(s) too dense, trying {(tiles + 1) ** 2}")
            continue
        root = ET.Element("osm", {"version": "0.6", "generator": "fetch_campus.py"})
        for kind in ("node", "way", "relation"):
            for element in found[kind].values():
                root.append(element)
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
        print(f"  downloaded {len(found['node'])} nodes, {len(found['way'])} ways "
              f"in {tiles * tiles} request(s) -> {path}")
        return path
    print("  OSM API: too dense even in 25 tiles")
    return None


def _drivable(data):
    highway = _first(data.get("highway"))
    if not highway or highway in DRIVE_EXCLUDED_HIGHWAYS:
        return False
    if _first(data.get("area")) == "yes" or _first(data.get("access")) == "private":
        return False
    if _first(data.get("motor_vehicle")) == "no" or _first(data.get("motorcar")) == "no":
        return False
    return True


def roads_from_extract(path, centre, radius):
    """The drivable network from a cached extract, trimmed to the circle the
    same way graph_from_point trims it: an edge stays if either end is inside."""
    for tag in ("area", "access", "motor_vehicle", "motorcar"):
        if tag not in ox.settings.useful_tags_way:
            ox.settings.useful_tags_way = list(ox.settings.useful_tags_way) + [tag]
    graph = ox.graph_from_xml(path, simplify=False, retain_all=True)
    graph.remove_edges_from([(u, v, k) for u, v, k, d in graph.edges(keys=True, data=True)
                             if not _drivable(d)])
    inside = {n for n, d in graph.nodes(data=True)
              if ox.distance.great_circle(centre.y, centre.x, d["y"], d["x"]) <= radius}
    keep = set(inside)
    for n in inside:
        keep.update(graph.successors(n))
        keep.update(graph.predecessors(n))
    graph = graph.subgraph(keep).copy()
    graph.remove_nodes_from([n for n in list(graph.nodes) if graph.degree(n) == 0])
    return ox.simplify_graph(graph)


def points_from_extract(path, centre, radius, crs, origin):
    import xml.etree.ElementTree as ET
    from pyproj import Transformer
    to_local = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    cx, cy = to_local.transform(centre.x, centre.y)
    wanted = set(CONTROL_POINT_TAGS)
    points = []
    for node in ET.parse(path).getroot().iter("node"):
        tags = {t.get("k"): t.get("v") for t in node.iter("tag")}
        if tags.get("highway") not in wanted:
            continue
        x, y = to_local.transform(float(node.get("lon")), float(node.get("lat")))
        if math.hypot(x - cx, y - cy) > radius:
            continue
        points.append({"kind": tags.get("highway"),
                       "x": round(x - origin[0], 2), "y": round(y - origin[1], 2),
                       "crossing": tags.get("crossing"), "markings": tags.get("crossing:markings"),
                       "stop": tags.get("stop"), "direction": tags.get("direction")})
    kinds = {}
    for point in points:
        kinds[point["kind"]] = kinds.get(point["kind"], 0) + 1
    print(f"  from the extract: {kinds or 'none mapped'}")
    return points


def fetch_control_points(centre, radius, crs, origin):
    """Mapped pedestrian crossings, stop signs and give-way signs, as points.

    The road network loses these: they sit on the approach a few metres
    before the junction, and simplifying the graph folds them away. Around
    Quanser OSM has 37 crossings, each saying whether it is signalised,
    marked or unmarked, and 8 stop signs saying which approach they stop --
    the scene was guessing at both. Returns [] where a site has none, and
    None where the download failed -- which is not the same thing, and
    fetch_campus.py <site> --points retries just this part."""
    print("Downloading crossings, stop signs and signals...")
    points = (points_from_extract(EXTRACT_IN_USE[0], centre, radius, crs, origin)
              if EXTRACT_IN_USE[0] else osm_api_points(centre, radius, crs, origin))
    if points is not None:
        return points
    print("  OSM API unavailable; trying Overpass")
    try:
        features = with_retries("control points", ox.features_from_point,
                                 (centre.y, centre.x),
                                 tags={"highway": CONTROL_POINT_TAGS}, dist=radius)
    except ox._errors.InsufficientResponseError:
        print("  none mapped")
        return []
    except Exception as error:
        print(f"  FAILED ({type(error).__name__}) -- retry with: "
              f"python fetch_campus.py <site> --points")
        return None
    features = features[features.geometry.geom_type == "Point"]
    if features.empty:
        print("  none found")
        return []
    features = features.to_crs(crs)
    points = []
    for _, row in features.iterrows():
        points.append({
            "kind": text_or_none(row.get("highway")),
            "x": round(float(row.geometry.x - origin[0]), 2),
            "y": round(float(row.geometry.y - origin[1]), 2),
            "crossing": text_or_none(row.get("crossing")),
            "markings": text_or_none(row.get("crossing:markings")),
            "stop": text_or_none(row.get("stop")),
            "direction": text_or_none(row.get("direction")),
        })
    kinds = {}
    for point in points:
        kinds[point["kind"]] = kinds.get(point["kind"], 0) + 1
    print(f"  {kinds}")
    return points


def fetch_buildings(name, centre, radius, crs, origin, min_area):
    """Building footprints, each reduced to an oriented box.

    From the roads' OSM API extract when there is one, otherwise Overpass --
    and if Overpass gives up, the OSM API after all, the way the roads do.
    Every failure used to be reported as "none found" and the site written
    with no buildings, which a throttled Overpass made the usual outcome."""
    print("Downloading building footprints...")
    extract = EXTRACT_IN_USE[0]
    features = None
    if not extract:
        try:
            features = with_retries("buildings", ox.features_from_point,
                                     (centre.y, centre.x), tags={"building": True},
                                     dist=radius)
        except ox._errors.InsufficientResponseError:
            print("  none mapped")
            return []
        except Exception as error:
            print(f"  Overpass failed ({type(error).__name__}); trying the OSM API")
            extract = download_osm_extract(name, centre, radius)
            if extract is None:
                raise SystemExit("Neither Overpass nor the OSM API gave the buildings; "
                                 "nothing written. Try again later.")
    if features is None:
        from shapely.geometry import box as bounding_box
        dlat = radius / 111_320.0
        dlon = radius / (111_320.0 * math.cos(math.radians(centre.y)))
        area = bounding_box(centre.x - dlon, centre.y - dlat, centre.x + dlon, centre.y + dlat)
        try:
            features = ox.features_from_xml(extract, polygon=area, tags={"building": True})
        except ox._errors.InsufficientResponseError:
            print("  none mapped")
            return []

    shapes = features[features.geometry.geom_type.isin(["Polygon", "MultiPolygon"])]
    if shapes.empty:
        print("  none found")
        return []
    shapes = shapes.to_crs(crs)

    buildings, skipped = [], 0
    for _, row in shapes.iterrows():
        footprint = row.geometry
        if footprint.area < min_area:
            skipped += 1
            continue
        box = footprint.minimum_rotated_rectangle
        corners = list(box.exterior.coords)[:4]
        if len(corners) < 4:
            continue
        a, b, c = (np.array(corners[i], dtype=float) for i in range(3))
        width, depth = np.linalg.norm(b - a), np.linalg.norm(c - b)
        along = (b - a) / width if width > 1e-9 else np.array([1.0, 0.0])
        centroid = box.centroid
        # How much of its box the real footprint actually fills. A rectangular
        # building scores near 1.0; an L-shape, a courtyard block or a curved
        # terrace scores low, and that is exactly where the box approximation
        # will look wrong. Recording it here means the scene can be inspected
        # at its worst cases instead of hunting for them.
        fill = float(footprint.area / box.area) if box.area > 0 else 0.0
        angle = math.degrees(math.atan2(along[1], along[0]))
        if fill >= GOOD_FIT:
            # the box already is the building
            parts = [{"x": centroid.x, "y": centroid.y, "width": float(width),
                      "depth": float(depth), "angle": angle}]
        else:
            # irregular: build it from its own walls, not from the diagonal
            # rectangle that happens to enclose it
            parts = decompose_footprint(footprint) or [
                {"x": centroid.x, "y": centroid.y, "width": float(width),
                 "depth": float(depth), "angle": angle}]
            angle = parts[0]["angle"]
        for part in parts:
            part["x"] = round(part["x"] - origin[0], 2)
            part["y"] = round(part["y"] - origin[1], 2)
            part["width"] = round(part["width"], 2)
            part["depth"] = round(part["depth"], 2)
            part["angle"] = round(part["angle"], 2)

        buildings.append({
            "parts": parts,
            "x": round(centroid.x - origin[0], 2),
            "y": round(centroid.y - origin[1], 2),
            "width": round(float(width), 2),
            "depth": round(float(depth), 2),
            "angle": round(angle, 2),
            # the building's own orientation, kept so a build can be checked
            # for the fault this was written to fix: a box sitting diagonally
            # across the building it is meant to be
            "wall_angle": round(wall_angle(footprint), 2),
            "height": round(building_height(row), 2),
            "footprint_area": round(float(footprint.area), 1),
            "fill": round(fill, 3),
            "name": text_or_none(row.get("name")),
        })

    print(f"  {len(buildings)} kept, {skipped} below {min_area} m2 skipped")
    if buildings:
        fills = sorted(b["fill"] for b in buildings)
        poor = sum(1 for f in fills if f < 0.7)
        parts = sum(len(b["parts"]) for b in buildings)
        split = sum(1 for b in buildings if len(b["parts"]) > 1)
        # how much ground the boxes cover against the real footprints
        one_box = sum(b["width"] * b["depth"] for b in buildings)
        many = sum(p["width"] * p["depth"] for b in buildings for p in b["parts"])
        real = sum(b["footprint_area"] for b in buildings)
        print(f"  box fit: median {fills[len(fills)//2]:.2f}, {poor} below 0.70")
        print(f"  {split} split into parts; {parts} boxes for {len(buildings)} buildings")
        print(f"  ground covered: {one_box/real:.2f}x the real footprints with one box "
              f"each, {many/real:.2f}x as built")
        # a box is symmetric every 90 degrees, so an angle only counts as wrong
        # once it is off modulo 90 -- otherwise every building whose short wall
        # was measured reads as 90 degrees out
        skew = sorted(min(d % 90, 90 - d % 90) for d in
                      (abs(b["parts"][0]["angle"] - b["wall_angle"]) for b in buildings))
        print(f"  rotation off the dominant wall: median {skew[len(skew)//2]:.1f} deg, "
              f"worst {skew[-1]:.1f}, {sum(1 for d in skew if d > 5)} over 5 deg")
    surveyed = sum(1 for b in buildings if b["height"] != DEFAULT_HEIGHT_M)
    print(f"  {surveyed} have a surveyed height or storey count, "
          f"{len(buildings) - surveyed} use the {DEFAULT_HEIGHT_M} m default")
    return buildings


def largest_true_rectangle(grid):
    """Biggest all-True axis-aligned rectangle in a boolean grid, as
    (row0, col0, row1, col1) exclusive of the far edge. Standard largest-
    rectangle-in-histogram scan, run once per row."""
    rows, cols = grid.shape
    heights = np.zeros(cols, dtype=int)
    best = (0, None)
    for r in range(rows):
        heights = np.where(grid[r], heights + 1, 0)
        stack = []
        for c in range(cols + 1):
            height = heights[c] if c < cols else 0
            start = c
            while stack and stack[-1][1] >= height:
                left, tall = stack.pop()
                area = tall * (c - left)
                if area > best[0]:
                    best = (area, (r - tall + 1, left, r + 1, c))
                start = left
            stack.append((start, height))
    return best[1]


def wall_angle(footprint, bin_deg=2.0):
    """The direction most of a building's wall length runs in, modulo 90.

    The minimum-area rectangle is the right box for a rectangular building
    and the wrong FRAME for anything else: the smallest rectangle enclosing
    an L or a cross can sit diagonally across it, which is why some campus
    blocks came out rotated about 45 degrees to the roads they face.

    The longest single edge was the first replacement and is nearly right.
    It fails where OSM traces a straight wall as several short segments (a
    node at every loading dock) so that one unbroken diagonal outranks the
    real wall -- 43 degrees out on one Markham unit. So: bin every edge by
    its direction modulo 90, weighted by length, take the fullest bin and
    refine to the length-weighted mean of the edges near it."""
    if footprint.geom_type != "Polygon":
        footprint = max(footprint.geoms, key=lambda p: p.area)
    ring = list(footprint.exterior.coords)
    bins = np.zeros(int(round(90.0 / bin_deg)))
    edges = []
    for a, b in zip(ring[:-1], ring[1:]):
        length = math.dist(a, b)
        if length < 0.5:
            continue
        angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 90.0
        edges.append((angle, length))
        bins[int(angle // bin_deg) % len(bins)] += length
    if not edges:
        return 0.0
    # a wall straddling a bin boundary still has to win, so score neighbours too
    smoothed = bins + np.roll(bins, 1) + np.roll(bins, -1)
    peak = (int(np.argmax(smoothed)) + 0.5) * bin_deg
    weighted = total = 0.0
    for angle, length in edges:
        away = (angle - peak + 45.0) % 90.0 - 45.0
        if abs(away) <= 2 * bin_deg:
            weighted += length * away
            total += length
    return (peak + (weighted / total if total else 0.0)) % 90.0


def largest_box(piece, angle_deg):
    """The biggest rectangle that fits inside `piece` with its sides along
    `angle_deg`, found by rasterising the piece in that frame."""
    centre = piece.centroid
    local = affinity.rotate(piece, -angle_deg, origin=centre)
    minx, miny, maxx, maxy = local.bounds
    cols = max(1, int(math.ceil((maxx - minx) / PART_CELL_M)))
    rows = max(1, int(math.ceil((maxy - miny) / PART_CELL_M)))

    test = prepared.prep(local)
    grid = np.zeros((rows, cols), dtype=bool)
    for r in range(rows):
        y = miny + (r + 0.5) * PART_CELL_M
        for c in range(cols):
            x = minx + (c + 0.5) * PART_CELL_M
            grid[r, c] = test.contains(Point(x, y))
    found = largest_true_rectangle(grid)
    if found is None:
        return None
    r0, c0, r1, c1 = found
    box_centre = Point(minx + (c0 + c1) / 2 * PART_CELL_M,
                       miny + (r0 + r1) / 2 * PART_CELL_M)
    placed = affinity.rotate(box_centre, angle_deg, origin=centre)
    return {"x": placed.x, "y": placed.y,
            "width": (c1 - c0) * PART_CELL_M,
            "depth": (r1 - r0) * PART_CELL_M,
            "angle": angle_deg}


def box_polygon(box):
    half_w, half_d = box["width"] / 2, box["depth"] / 2
    square = Polygon([(-half_w, -half_d), (half_w, -half_d),
                      (half_w, half_d), (-half_w, half_d)])
    return affinity.translate(affinity.rotate(square, box["angle"], origin=(0, 0)),
                              box["x"], box["y"])


def decompose_footprint(footprint):
    """Covers a footprint with a few boxes, each in the frame of the walls it
    is covering.

    One frame for the whole building was the first version, and it is wrong
    for any building with a wing set at an angle to its body -- two of the
    Markham units have a 45-degree annex, and a box framed on the body sits
    diagonally across the annex and renders as a sawtooth. So each box gets
    its own frame: take what is still uncovered, measure the direction ITS
    walls run in, fit the biggest box in that frame, subtract it, repeat."""
    remaining = footprint
    min_area = max(PART_MIN_AREA_M2, PART_MIN_FRACTION * footprint.area)
    parts = []
    while len(parts) < MAX_BUILDING_PARTS and not remaining.is_empty:
        if remaining.geom_type == "Polygon":
            piece = remaining
        else:
            piece = max(remaining.geoms, key=lambda p: p.area)
        if piece.area < min_area:
            break
        box = largest_box(piece, wall_angle(piece))
        if (box is None or box["width"] * box["depth"] < min_area
                or min(box["width"], box["depth"]) < PART_MIN_SIDE_M):
            break
        parts.append(box)
        remaining = remaining.difference(box_polygon(box))
        if 1.0 - remaining.area / footprint.area >= PART_TARGET_COVERAGE:
            break
    return parts


def text_or_none(value):
    """A tag pandas filled with NaN is absent, not a building called 'nan'."""
    value = _first(value)
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value).strip()
    return text or None


def building_height(row):
    """Metres, from whichever of OSM's two conventions the building carries."""
    # A missing tag comes back from pandas as NaN rather than None, and
    # float("nan") parses happily -- which silently gave every Exeter building
    # a height of NaN while reporting them all as surveyed.
    for raw, scale in ((_first(row.get("height")), 1.0),
                       (_first(row.get("building:levels")), STOREY_HEIGHT_M)):
        if raw is None:
            continue
        try:
            value = float(str(raw).replace("m", "").strip()) * scale
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0:
            return value
    return DEFAULT_HEIGHT_M


def fetch_points_only(name):
    """Re-downloads just the crossings, stop signs and signals into an
    existing data file, for when that one request failed: a single small
    query instead of the roads and buildings over again."""
    path = data_path(name)
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    meta = data["meta"]
    spec = site(name)
    centre, _how = site_centre(spec)
    points = fetch_control_points(centre, meta["radius_m"], meta["crs"], meta["origin_utm"])
    if points is None:
        raise SystemExit("Still failing; the data file is unchanged.")
    data["control_points"] = points
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"Wrote {len(points)} control points into {path}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        from campus_sites import CAMPUS_SITES
        raise SystemExit("usage: python fetch_campus.py <campus> [--points] [--osm-api]\n"
                         "  known: " + ", ".join(sorted(CAMPUS_SITES)))
    USE_OSM_API = "--osm-api" in sys.argv
    if "--points" in sys.argv:
        fetch_points_only(sys.argv[1])
    else:
        fetch(sys.argv[1])
