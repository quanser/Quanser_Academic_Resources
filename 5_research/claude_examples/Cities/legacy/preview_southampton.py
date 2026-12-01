"""Draws southampton_roads.json the way city_roads_southampton.py will build
it, as a PNG, without needing QLabs running.

Everything here is computed by calling the scene builder's own functions, so
what you see is what QLabs will get: sidewalks trimmed back from junctions,
junction pavement discs, centre lines only where the builder decides a road
carries one, and a marker at every give-way approach. Useful for checking a
re-fetch before spending a few minutes spawning a couple of thousand actors.

    python preview_southampton.py [output.png]
"""

import collections
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import concept_path  # noqa: F401  (puts ../Concept on the path)
from city_roads import (polyline_length, filleted_path, self_intersects,
                        resample_polyline)
import city_roads_southampton as scene

METERS_PER_POINT = 0.82      # linewidth fudge so strokes read at roughly true width


def preview(output_path="southampton_preview.png"):
    data = scene.load_data()
    nodes = data["nodes"]
    edges = scene.orient_edges(nodes, data["edges"])
    adjacency = scene.build_adjacency(nodes, edges)
    links = scene.build_links(nodes, edges, adjacency)
    junctions = scene.classify_junctions(nodes, links, adjacency)

    fig, ax = plt.subplots(figsize=(13, 13))
    ax.set_facecolor("#cfe8c4")

    for link in links:
        offset = link["width"] / 2 + scene.SIDEWALK_WIDTH / 2
        for side in (offset, -offset):
            path = filleted_path(link["shape"], scene.CORNER_RADIUS, offset=side)
            if self_intersects(path):
                continue
            trimmed = scene.trim_polyline(path, link["start_trim"], link["end_trim"])
            if trimmed:
                _draw(ax, resample_polyline(trimmed, scene.RESAMPLE_STEP),
                      "#dedede", scene.SIDEWALK_WIDTH, zorder=1)

    for link in links:
        carriageway = scene.trim_polyline(
            filleted_path(link["shape"], scene.CORNER_RADIUS),
            link["start_road_trim"], link["end_road_trim"])
        if carriageway:
            _draw(ax, resample_polyline(carriageway, scene.RESAMPLE_STEP),
                  "#3d3d42", link["width"], zorder=2)

    for node_id, junction in junctions.items():
        node = nodes[node_id]
        # paving is a square patch aligned to the widest road, not a disc
        widest = max(junction["approaches"], key=lambda a: a["width"])
        along = np.array(widest["direction"]) * junction["radius"]
        centre = np.array([node["x"], node["y"]])
        _draw(ax, [(centre - along).tolist(), (centre + along).tolist()],
              "#3d3d42", junction["radius"] * 2, zorder=3)
        # pavement wrapped round each corner
        for corner, along in scene.kerb_corner_points(junction):
            _draw(ax, [(corner - along * scene.CORNER_PATCH_SIZE / 2).tolist(),
                       (corner + along * scene.CORNER_PATCH_SIZE / 2).tolist()],
                  "#dedede", scene.CORNER_PATCH_SIZE, zorder=3.5)

    for link in links:
        if not link["marked"]:
            continue
        start_clear = scene.clearance_of(link["start"], junctions)
        end_clear = scene.clearance_of(link["end"], junctions)
        centre = scene.trim_polyline(
            filleted_path(link["shape"], scene.CORNER_RADIUS),
            link["start_mark_trim"], link["end_mark_trim"])
        if not centre:
            continue
        total = polyline_length(centre)
        pos = 0.0
        while pos < total:
            dash_end = min(pos + scene.CENTRE_DASH, total)
            a = scene.point_at_distance(centre, pos)
            b = scene.point_at_distance(centre, dash_end)
            ax.plot([a[0], b[0]], [a[1], b[1]], color="white", linewidth=1.2, zorder=4)
            pos += scene.CENTRE_DASH + scene.CENTRE_GAP

    give_way, crossings = [], []
    for junction in junctions.values():
        for approach in junction["minor"]:
            give_way.append(scene.point_at_distance(
                approach["outward_points"], scene.stop_line_reach(junction, approach)))
        for approach in junction["approaches"]:
            if not scene.crossing_here(junction, approach):
                continue
            reach = scene.crossing_reach(approach)
            if approach["reach"] >= reach + scene.CROSSING_CLEARANCE:
                crossings.append(scene.point_at_distance(approach["outward_points"], reach))
    if crossings:
        ax.plot([p[0] for p in crossings], [p[1] for p in crossings], 's',
                color="#2b6cb0", markersize=3, zorder=5,
                label=f"crossing ({len(crossings)})")
    if give_way:
        ax.plot([p[0] for p in give_way], [p[1] for p in give_way], 'v',
                color="crimson", markersize=4, zorder=5,
                label=f"give way ({len(give_way)})")
        ax.legend(loc="upper right")

    marked = sorted({e["name"] for l in links if l["marked"]
                     for e in l["edges"] if e["name"]})
    ax.set_aspect("equal")
    ax.set_title(f"{len(links)} links, {len(junctions)} junctions, "
                 f"{len(give_way)} give-way approaches (north up)\n"
                 f"centre lines: {', '.join(marked)}", fontsize=9)
    plt.savefig(output_path, dpi=90, bbox_inches="tight")
    print(f"Wrote {output_path}")

    components = _components(nodes, edges)
    print(f"connected components: {components}"
          f"{'  <- stranded roads present' if len(components) > 1 else ''}")


def _draw(ax, points, color, width_m, zorder):
    ax.plot([p[0] for p in points], [p[1] for p in points], color=color,
            linewidth=width_m * METERS_PER_POINT, solid_capstyle="butt", zorder=zorder)


def _components(nodes, edges):
    adjacency = collections.defaultdict(list)
    for edge in edges:
        adjacency[edge["u"]].append(edge["v"])
        adjacency[edge["v"]].append(edge["u"])
    seen, sizes = set(), []
    for node_id in nodes:
        if node_id in seen:
            continue
        stack, size = [node_id], 0
        seen.add(node_id)
        while stack:
            current = stack.pop()
            size += 1
            for neighbour in adjacency[current]:
                if neighbour not in seen:
                    seen.add(neighbour)
                    stack.append(neighbour)
        sizes.append(size)
    return sorted(sizes, reverse=True)


if __name__ == "__main__":
    preview(sys.argv[1] if len(sys.argv) > 1 else "southampton_preview.png")
