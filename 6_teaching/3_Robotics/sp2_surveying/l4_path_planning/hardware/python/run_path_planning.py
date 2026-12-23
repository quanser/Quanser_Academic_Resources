#-----------------------------------------------------------------------------#
#--------------------Skills Progression 2 - Surveying ------------------------#
#-----------------------------------------------------------------------------#
#-------------------------- Lab 4 - Path Planning ----------------------------#
#-----------------------------------------------------------------------------#

"""run_path_planning.py: load the warehouse graph JSON and run graph-search planners.

The planners themselves live in QBPPlanning (qbot_platform_functions.py).
All planners share one best-first search loop; they differ only in the
priority f(n) they use and in whether edges cost their length or count as
one hop each.

When run as a script, each planner's path is exported as a JSON file of xy
waypoints, and the results of all planners, including the order in which
each planner expanded its nodes, are written to
summary_{START_ID}_to_{GOAL_ID}.json. Use display_paths.py to print the
comparison table and plot the paths and expanded nodes from that summary file.
"""
import json
import os
import time
import numpy as np
from hal.content.qbot_platform_functions import QBPPlanning


# --------------------------------------------------------------------------
# Summary formatting (shared with display_paths.py)
# --------------------------------------------------------------------------
def format_summary(summary):
    """Return the console comparison table for a summary dict as a list of lines."""
    lines = [f"start {summary['start_id']} -> goal {summary['goal_id']}"]
    for r in summary["planners"]:
        if not r["found"]:
            lines.append(f"{r['name']:20s} no path found  expanded {r['expanded']:2d}")
        else:
            lines.append(f"{r['name']:20s} hops {r['hops']:2d}  length {r['length_m']:6.3f} m  "
                         f"expanded {r['expanded']:2d}  {r['time_us']:7.1f} us  "
                         f"path {r['node_path']}")
    return lines


def summary_path(outDir, startId, goalId):
    """File path of the summary JSON for a start/goal pair."""
    return os.path.join(outDir, f"summary_{startId}_to_{goalId}.json")


# --------------------------------------------------------------------------
# Script entry point
# --------------------------------------------------------------------------
if __name__ == "__main__":
    # ----------------------------------------------------------------------
    # Settings: edit these to change the graph, start/goal nodes, and output
    # ----------------------------------------------------------------------
    GRAPH_FILE = "nodes_and_edges.json"   # graph JSON exported from the map
    START_ID = 41                         # start node id
    GOAL_ID = 28                          # goal node id
    OUT_DIR = "paths"                     # folder for JSON outputs



    os.makedirs(OUT_DIR, exist_ok=True)

    planner = QBPPlanning()
    nodes, edges, adjacency = planner.load_graph(GRAPH_FILE)

    # (display name, file-name key, planner function)
    planners = [("Breadth-first", "bfs", planner.bfs),
                ("Dijkstra", "dijkstra", planner.dijkstra),
                ("A*", "astar", planner.astar),
                ("Weighted A* (w=2)", "weighted_astar_w2",
                 lambda startId, goalId: planner.weighted_astar(startId, goalId, 2.0)),
                ("Greedy best-first", "greedy", planner.greedy)]

    sxy, gxy = nodes[START_ID], nodes[GOAL_ID]
    summary = {"graph_file": GRAPH_FILE,
               "start_id": START_ID,
               "goal_id": GOAL_ID,
               "start_xy": [float(sxy[0]), float(sxy[1])],
               "goal_xy": [float(gxy[0]), float(gxy[1])],
               "planners": []}

    for name, key, fn in planners:
        t0 = time.perf_counter()
        nodePath, edgePath, _, st = fn(START_ID, GOAL_ID)
        dt = (time.perf_counter() - t0) * 1e6

        base = os.path.join(OUT_DIR, f"path_{key}_{START_ID}_to_{GOAL_ID}")
        record = {"name": name,
                  "key": key,
                  "found": nodePath is not None,
                  "expanded": int(st["expanded"]),
                  "expansion_order": [int(n) for n in st["expansion_order"]],
                  "time_us": float(dt)}

        if nodePath is not None:
            wp = planner.path_to_waypoints(nodePath, edgePath)
            planner.export_waypoints(base + ".json", wp)
            record.update({"hops": len(edgePath),
                           "length_m": float(planner.path_length(edgePath)),
                           "node_path": [int(n) for n in nodePath],
                           "waypoints_file": base + ".json",
                           "waypoints": [np.asarray(wp[0], dtype=float).tolist(),
                                         np.asarray(wp[1], dtype=float).tolist()]})

        summary["planners"].append(record)

    outFile = summary_path(OUT_DIR, START_ID, GOAL_ID)
    with open(outFile, "w") as f:
        json.dump(summary, f, indent=2)

    print("\n".join(format_summary(summary)))
    print(f"summary written to {outFile}")
