"""Builds any fetched campus in QLabs: roads, junctions, markings, buildings.

    python fetch_campus.py exeter        # once, needs network
    python campus_scene.py exeter        # build it in QLabs
    python campus_scene.py exeter --preview out.png    # no QLabs needed

The road geometry is campus_roads.py's -- the simplification, filleting,
junction classification, per-side pavement trimming, kerb corners,
crossings and give-way rules. What this adds is buildings and traffic, and
pointing the whole thing at a site from campus_sites.py.

Buildings are OSM footprints reduced at fetch time to oriented boxes, since
QLabs builds from boxes. Any that end up sitting on a carriageway are
dropped: the roads here are simplified and filleted, so they drift a few
metres off the surveyed line, and a footprint that was correctly beside the
real road can end up under ours.
"""

import math
import os
import sys

import numpy as np

from qvl.qlabs import QuanserInteractiveLabs
from qvl.environment_outdoors import QLabsEnvironmentOutdoors
from qvl.basic_shape import QLabsBasicShape
from qvl.spline_line import QLabsSplineLine
from qvl.crosswalk import QLabsCrosswalk

import concept_path  # noqa: F401  (puts ../Concept on the path)
from city_roads import GROUND_Z, GRASS, ROOF_TRIM, filleted_path, trim_polyline
from city_roads_large import BUILDING_PALETTE
import campus_roads as roads
import campus_sites
import ambient_traffic

BUILDING_CLEARANCE_M = 1.0     # how far a building must stay off a carriageway
# Buildings are fetched over the whole radius but the roads are only the piece
# the campus sits in, so the raw set includes clusters with no road anywhere
# near them -- streets of housing whose own roads were dropped. A building you
# cannot drive to is scenery the scene has no context for, so it goes.
BUILDING_MAX_ROAD_DISTANCE_M = 150.0
ROOF_TRIM_MIN_AREA_M2 = 400    # only bigger blocks get the roof cap, to save actors


def load(name):
    """Everything the builder needs for one campus."""
    # the one road convention that differs between sites the builder knows
    roads.DRIVES_ON_LEFT = campus_sites.site(name).get("drives_on_left", True)
    roads.EXTRA_MARKED_NAMES = set(campus_sites.site(name).get("marked_roads", ()))
    data = roads.load_data(campus_sites.data_path(name))
    roads.CONTROL_POINTS = data.get("control_points")
    nodes = data["nodes"]
    edges = roads.orient_edges(nodes, data["edges"])
    # one junction per cluster, one road per carriageway pair, one lane
    # count per road: see simplify_network
    nodes, edges = roads.simplify_network(nodes, edges)
    adjacency = roads.build_adjacency(nodes, edges)
    links = roads.build_links(nodes, edges, adjacency)
    junctions = roads.classify_junctions(nodes, links, adjacency)
    buildings = filter_buildings(data.get("buildings", []), links)
    return data, nodes, links, junctions, buildings


def filter_buildings(buildings, links):
    """Keeps the footprints that belong to this scene: near a road we drew,
    and not sitting on one."""
    corridors = []
    for link in links:
        path = np.array(filleted_path(link["shape"], roads.CORNER_RADIUS), dtype=float)
        corridors.append((path, link["width"] / 2 + BUILDING_CLEARANCE_M))

    kept = on_road = orphaned = 0
    out = []
    for building in buildings:
        centre = np.array([building["x"], building["y"]])
        # the box's own half-diagonal, so a long building is tested fairly
        reach = math.hypot(building["width"], building["depth"]) / 2
        nearest = float("inf")
        clash = False
        for path, half in corridors:
            a, b = path[:-1], path[1:]
            span = b - a
            length = (span * span).sum(1)
            length[length < 1e-12] = 1e-12
            t = np.clip(((centre - a) * span).sum(1) / length, 0, 1)
            gap = np.linalg.norm(centre - (a + t[:, None] * span), axis=1).min()
            nearest = min(nearest, gap)
            if gap < half + reach * 0.35:
                clash = True
                break
        if clash:
            on_road += 1
        elif nearest > BUILDING_MAX_ROAD_DISTANCE_M:
            orphaned += 1
        else:
            out.append(building)
            kept += 1
    print(f"  buildings: {kept} kept, {on_road} dropped for sitting on a road, "
          f"{orphaned} dropped as further than "
          f"{BUILDING_MAX_ROAD_DISTANCE_M:.0f} m from any road")
    return out


def build_ground(qlabs, nodes, buildings, margin=60.0):
    xs = [n["x"] for n in nodes.values()] + [b["x"] for b in buildings]
    ys = [n["y"] for n in nodes.values()] + [b["y"] for b in buildings]
    ground = QLabsBasicShape(qlabs)
    ground.spawn_degrees(location=[(min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2,
                                    GROUND_Z - 0.1],
                          rotation=[0, 0, 0],
                          scale=[(max(xs) - min(xs)) + 2 * margin,
                                 (max(ys) - min(ys)) + 2 * margin, 0.2],
                          configuration=ground.SHAPE_CUBE, waitForConfirmation=True)
    ground.set_material_properties(color=GRASS, roughness=0.9, metallic=False)


def building_parts(building):
    """The boxes that make up one building. A rectangular building is one box;
    an irregular one was split at fetch time so its boxes follow the real
    footprint instead of spanning the empty corner of an L."""
    parts = building.get("parts")
    if parts:
        return parts
    return [{"x": building["x"], "y": building["y"], "width": building["width"],
             "depth": building["depth"], "angle": building["angle"]}]


def build_buildings(qlabs, buildings):
    shape = QLabsBasicShape(qlabs)
    for index, building in enumerate(buildings):
        height = building["height"]
        colour = BUILDING_PALETTE[index % len(BUILDING_PALETTE)]
        for part in building_parts(building):
            shape.spawn_degrees(
                location=[part["x"], part["y"], GROUND_Z + height / 2],
                rotation=[0, 0, part["angle"]],
                scale=[part["width"], part["depth"], height],
                configuration=shape.SHAPE_CUBE, waitForConfirmation=True)
            shape.set_material_properties(color=colour, roughness=0.6, metallic=False)

            # One cap per part would draw seams across a split building, so the
            # cap only goes on a building drawn as a single box.
            if (len(building_parts(building)) == 1
                    and part["width"] * part["depth"] >= ROOF_TRIM_MIN_AREA_M2):
                shape.spawn_degrees(
                    location=[part["x"], part["y"], GROUND_Z + height + 0.1],
                    rotation=[0, 0, part["angle"]],
                    scale=[part["width"] * 0.94, part["depth"] * 0.94, 0.2],
                    configuration=shape.SHAPE_CUBE, waitForConfirmation=True)
                shape.set_material_properties(color=ROOF_TRIM, roughness=0.8,
                                               metallic=False)


def build(qlabs, nodes, links, junctions, buildings, cars=()):
    build_ground(qlabs, nodes, buildings)

    road = QLabsSplineLine(qlabs)
    walk = QLabsSplineLine(qlabs)
    paint = QLabsSplineLine(qlabs)
    crosswalk = QLabsCrosswalk(qlabs)

    print("Building roads...")
    for link in links:
        roads.build_link(qlabs, road, walk, paint, link, junctions)

    print("Building junctions...")
    for node_id, junction in junctions.items():
        roads.build_junction(qlabs, road, walk, paint, crosswalk,
                              nodes[node_id], junction)
    for _link, at, heading, width in roads.midblock_crossings(links):
        roads.spawn_crossing(crosswalk, at, heading, width)

    print(f"Building {len(buildings)} buildings...")
    build_buildings(qlabs, buildings)

    if cars:
        print(f"Placing {len(cars)} cars...")
        ambient_traffic.build_cars(qlabs, cars)


def preview(name, output_path, zoom=None):
    """Draws the scene to a PNG, so a new campus can be checked before
    spending several minutes spawning actors. `zoom` is (x, y, half_span)
    in scene metres, for looking at one junction the way the camera would;
    it also labels the nodes in view with their OSM id and control tag."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    from city_roads import self_intersects, resample_polyline

    data, nodes, links, junctions, buildings = load(name)
    fig, ax = plt.subplots(figsize=(14, 14))
    ax.set_facecolor("#cfe8c4")

    def stroke(points, colour, width_m, z):
        ax.plot([p[0] for p in points], [p[1] for p in points], color=colour,
                linewidth=width_m * 0.55, solid_capstyle="butt", zorder=z)

    for link in links:
        for side in (1, -1):
            for run in link["walk_runs"][side]:
                stroke(run, "#dedede", roads.SIDEWALK_WIDTH, 2)
        for median in link["medians"]:
            # variable width: draw each span at its own width
            for a, b in zip(median[:-1], median[1:]):
                stroke([a[:2], b[:2]], "#dedede", (a[2] + b[2]) / 2, 2)
    for link in links:
        carriageway = trim_polyline(filleted_path(link["shape"], roads.CORNER_RADIUS),
                                     link["start_road_trim"], link["end_road_trim"])
        if carriageway:
            stroke(resample_polyline(carriageway, roads.RESAMPLE_STEP), "#3d3d42",
                   link["width"], 3)
    for node_id, junction in junctions.items():
        node = nodes[node_id]
        widest = max(junction["approaches"], key=lambda a: a["width"])
        along = np.array(widest["direction"]) * junction["radius"]
        centre = np.array([node["x"], node["y"]])
        if junction["radius"] > 0:
            stroke([(centre - along).tolist(), (centre + along).tolist()], "#3d3d42",
                   junction["radius"] * 2, 3)
        paving = roads.cluster_paving(junction)
        if paving:
            stroke([paving[0], paving[1]], "#3d3d42", paving[2], 3)
        for approach, pos, heading in roads.crossings(junction):
            zebra = Rectangle((-approach["width"] / 2, -1.25), approach["width"], 2.5,
                              facecolor="white", edgecolor="none", alpha=0.9, zorder=6)
            zebra.set_transform(matplotlib.transforms.Affine2D()
                                .rotate_deg(heading + 90).translate(pos[0], pos[1]) + ax.transData)
            ax.add_patch(zebra)
        for _approach, a, b, post_at, heading in roads.control_posts(junction):
            ax.plot([a[0], b[0]], [a[1], b[1]], color="white", lw=1.2, zorder=6)
            colour = "#e0b000" if junction["control"] == "traffic_signals" else "#c02020"
            ax.plot(post_at[0], post_at[1], marker=(3, 0, heading - 90), color=colour,
                    ms=7, zorder=8)
        for a, b in junction.get("walk_bridges", []):
            stroke([a, b], "#dedede", roads.SIDEWALK_WIDTH, 3.5)
        for corner, direction in roads.kerb_corner_points(junction):
            stroke([(corner - direction * roads.CORNER_PATCH_SIZE / 2).tolist(),
                    (corner + direction * roads.CORNER_PATCH_SIZE / 2).tolist()],
                   "#dedede", roads.CORNER_PATCH_SIZE, 3.5)

    for _link, at, heading, width in roads.midblock_crossings(links):
        zebra = Rectangle((-width / 2, -1.25), width, 2.5,
                          facecolor="white", edgecolor="none", alpha=0.9, zorder=6)
        zebra.set_transform(matplotlib.transforms.Affine2D()
                            .rotate_deg(heading + 90).translate(at[0], at[1]) + ax.transData)
        ax.add_patch(zebra)

    for car in ambient_traffic.plan_cars(name, links, junctions):
        body = Rectangle((-ambient_traffic.CAR_LENGTH_M / 2, -0.95), ambient_traffic.CAR_LENGTH_M, 1.9,
                         facecolor="#d62728" if car["braking"] else "#1f77b4", edgecolor="none", zorder=7)
        body.set_transform(matplotlib.transforms.Affine2D().rotate_deg(car["yaw"])
                           .translate(car["x"], car["y"]) + ax.transData)
        ax.add_patch(body)
    for index, building in enumerate(buildings):
        colour = BUILDING_PALETTE[index % len(BUILDING_PALETTE)]
        for part in building_parts(building):
            rect = Rectangle((-part["width"] / 2, -part["depth"] / 2),
                             part["width"], part["depth"],
                             facecolor=[c * 0.9 for c in colour], edgecolor="none",
                             zorder=5)
            transform = (matplotlib.transforms.Affine2D()
                         .rotate_deg(part["angle"])
                         .translate(part["x"], part["y"]) + ax.transData)
            rect.set_transform(transform)
            ax.add_patch(rect)

    if zoom:
        ax.set_xlim(zoom[0] - zoom[2], zoom[0] + zoom[2])
        ax.set_ylim(zoom[1] - zoom[2], zoom[1] + zoom[2])
        for node_id, node in nodes.items():
            if abs(node["x"] - zoom[0]) < zoom[2] and abs(node["y"] - zoom[1]) < zoom[2]:
                ax.plot(node["x"], node["y"], "r.", ms=6, zorder=9)
                ax.annotate(f"{node_id}\n{node.get('highway') or ''}",
                            (node["x"], node["y"]), fontsize=6, color="red",
                            zorder=9, xytext=(3, 3), textcoords="offset points")
    ax.set_aspect("equal")
    ax.set_title(f"{data['meta']['description']}\n"
                 f"{len(links)} road links, {len(junctions)} junctions, "
                 f"{len(buildings)} buildings", fontsize=11)
    plt.savefig(output_path, dpi=90, bbox_inches="tight")
    print(f"Wrote {output_path}")


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: python campus_scene.py <campus> "
                         "[--preview out.png [--zoom x y half_span]]\n"
                         "  known: " + ", ".join(sorted(campus_sites.CAMPUS_SITES)))
    name = sys.argv[1]
    if "--preview" in sys.argv:
        where = sys.argv[sys.argv.index("--preview") + 1]
        zoom = None
        if "--zoom" in sys.argv:          # --zoom x y half_span
            at = sys.argv.index("--zoom")
            zoom = tuple(float(v) for v in sys.argv[at + 1:at + 4])
        preview(name, where, zoom)
        return

    os.system('cls' if os.name == 'nt' else 'clear')
    data, nodes, links, junctions, buildings = load(name)
    print(f"{data['meta']['description']}")
    print(f"  {len(links)} road links, {len(junctions)} junctions, "
          f"{len(buildings)} buildings")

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

    cars = [] if "--no-cars" in sys.argv else ambient_traffic.plan_cars(name, links, junctions)
    build(qlabs, nodes, links, junctions, buildings, cars)
    qlabs.close()
    print("Done!")


if __name__ == "__main__":
    main()
