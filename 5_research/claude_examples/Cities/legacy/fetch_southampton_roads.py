"""One-time data-fetch step for city_roads_southampton.py.

Pulls the real drivable road network around the University of Southampton's
Highfield campus from OpenStreetMap (via osmnx/Overpass), projects it to a
local metric coordinate system centred on the campus, and writes the result
to southampton_roads.json.

This script needs osmnx/geopandas/shapely/pyproj and network access; the
scene builder (city_roads_southampton.py) does not -- it only reads the JSON
this produces, so re-running the simulation never touches the network. Run
this again only if you want to re-pull the data (e.g. a wider/narrower area).

Scope: "through-roads only" -- the public roads in and around the Highfield
campus, found by intersecting OSM's drivable-road graph with the campus
polygon buffered by ~390m. This deliberately excludes campus-internal
service roads/car parks and all footways/cycleways/steps, which would add
over a thousand more segments.

Two settings below matter more than they look:

  * truncate_by_edge=True. Without it (osmnx's default), only nodes strictly
    inside the polygon survive and every road is chopped at the boundary --
    which cut University Road, the campus's whole north-south spine, down to
    an 85m stub and left Chamberlain Road and Hartley Avenue as disconnected
    fragments floating in space. With it, a road crossing the boundary stays
    whole and the network stays connected.
  * The buffer. Nominatim's campus polygon is an irregular shape covering
    only the built-up core, and several of the roads that actually define
    the campus run along or just outside its edge, so a tight buffer misses
    them entirely. It also has to be wide enough to take in the junctions
    that hold the network together: at ~165m, Chamberlain Road, Hawthorn
    Road, Oakhurst Road, Highcrown Street and Roselands Gardens all came
    through as fragments connected to nothing, because the ordinary
    residential roads joining them to the rest sat just outside the cut.
    ~390m is where this network closes up into a single connected piece.
"""

import json

import networkx as nx
import osmnx as ox

CAMPUS_QUERY = "Highfield Campus, Southampton"
CAMPUS_BUFFER_DEG = 0.0035     # ~390m, the point at which the network is fully connected
OUTPUT_PATH = "southampton_roads.json"


def fetch():
    print(f"Geocoding '{CAMPUS_QUERY}'...")
    campus_gdf = ox.geocode_to_gdf(CAMPUS_QUERY)
    campus_polygon = campus_gdf.geometry.iloc[0].buffer(CAMPUS_BUFFER_DEG)

    print("Downloading the drivable road network from OpenStreetMap...")
    graph = ox.graph_from_polygon(campus_polygon, network_type="drive",
                                   retain_all=True, simplify=True,
                                   truncate_by_edge=True)

    print("Projecting to local metric coordinates...")
    graph = ox.project_graph(graph)              # -> UTM meters (x=east, y=north)

    # (Tried ox.consolidate_intersections here to merge junction clusters.
    # It merges the wrong things: at 15 m it left two roads leaving one node
    # 1.2 degrees apart -- a 240 m wedge, far worse than the 22 m one it was
    # meant to fix -- and cut the network from 116 links to 79.)
    graph = ox.convert.to_undirected(graph)       # one edge per road, not one per direction

    isolated = [n for n in graph.nodes if graph.degree(n) == 0]
    graph.remove_nodes_from(isolated)
    graph = keep_largest_component(graph)

    xs = [data["x"] for _, data in graph.nodes(data=True)]
    ys = [data["y"] for _, data in graph.nodes(data=True)]
    origin_x = (min(xs) + max(xs)) / 2.0
    origin_y = (min(ys) + max(ys)) / 2.0

    nodes = {}
    for node_id, data in graph.nodes(data=True):
        nodes[str(node_id)] = {
            "x": round(data["x"] - origin_x, 3),
            "y": round(data["y"] - origin_y, 3),
            # highway=traffic_signals / stop / mini_roundabout / etc., when present
            "highway": _first(data.get("highway")),
        }

    edges = []
    for u, v, k, data in graph.edges(keys=True, data=True):
        geometry = data.get("geometry")
        if geometry is not None:
            points = [[round(x - origin_x, 3), round(y - origin_y, 3)]
                      for x, y in geometry.coords]
        else:
            points = [[nodes[str(u)]["x"], nodes[str(u)]["y"]],
                      [nodes[str(v)]["x"], nodes[str(v)]["y"]]]

        edges.append({
            "u": str(u),
            "v": str(v),
            "highway": _first(data.get("highway")) or "unclassified",
            "name": _first(data.get("name")),
            "oneway": bool(data.get("oneway")),
            "junction": _first(data.get("junction")),
            "length": round(data.get("length", 0.0), 2),
            "points": points,
        })

    out = {
        "meta": {
            "source": "OpenStreetMap, via osmnx/Overpass",
            "query": CAMPUS_QUERY,
            "scope": "drive-network roads in and around the campus polygon "
                     f"(buffered {CAMPUS_BUFFER_DEG} deg, ~{CAMPUS_BUFFER_DEG * 111000:.0f}m, "
                     "truncate_by_edge)",
            "crs": str(graph.graph.get("crs")),
            "origin_utm": [origin_x, origin_y],
            "note": "x/y are meters in a local frame centred on the campus; "
                    "x=east, y=north, matching the convention used elsewhere "
                    "in this project (city_roads.py).",
        },
        "nodes": nodes,
        "edges": edges,
    }

    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)

    print(f"Wrote {len(nodes)} nodes and {len(edges)} edges to {OUTPUT_PATH}")
    print(f"Extent: x [{min(n['x'] for n in nodes.values()):.0f}, "
          f"{max(n['x'] for n in nodes.values()):.0f}], "
          f"y [{min(n['y'] for n in nodes.values()):.0f}, "
          f"{max(n['y'] for n in nodes.values()):.0f}] meters")


def keep_largest_component(graph):
    """Drops roads there's no way to drive to. However the extract is cut,
    roads near the edge of it lose the junctions that joined them to
    everything else, and what's left floats in the middle of the scene
    connected to nothing -- useless to drive and obviously wrong on sight.
    Widening the area doesn't fix this, it just moves the problem outward to
    a new boundary; keeping only the largest connected component is the one
    cut that doesn't depend on where the boundary happens to fall."""
    components = sorted(nx.connected_components(graph), key=len, reverse=True)
    if len(components) <= 1:
        return graph

    stranded = set().union(*components[1:])
    names = set()
    for u, v, data in graph.edges(data=True):
        if u in stranded or v in stranded:
            name = _first(data.get("name"))
            names.add(name or "unnamed")
    print(f"  dropped {len(components) - 1} stranded fragment(s) "
          f"({len(stranded)} nodes): {', '.join(sorted(names))}")
    graph.remove_nodes_from(stranded)
    return graph


def _first(value):
    """OSM tags are sometimes a list when a way has conflicting values across
    its constituent segments (pre-simplification); just take the first."""
    if isinstance(value, list):
        return value[0] if value else None
    return value


if __name__ == "__main__":
    fetch()
