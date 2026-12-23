#-----------------------------------------------------------------------------#
#--------------------Skills Progression 2 - Surveying ------------------------#
#-----------------------------------------------------------------------------#
#------------------------- Lab 4 - Path Planning -----------------------------#
#-----------------------------------------------------------------------------#

# This lab involves running 5 different best-first search algorithms and 
# comparing the performance between them.

# First, run run_path_planning to generate the path files and a summary file for
# all the paths. Then, copy the summary file to a paths folder in the same
# directory as this script. 

"""display_paths.py: show the results saved by run_path_planning.py.

Reads paths/summary_{START_ID}_to_{GOAL_ID}.json (the paths folder sits next
to this script), prints the planner comparison table to the console, and
displays all planners on one figure: one subplot per planner showing its path
and the nodes it expanded, plus a summary table, the legend and the colorbar.
The figure is also saved as a PNG in the paths folder.
"""
import json
import os

from run_path_planning import format_summary, summary_path
from matplotlib.collections import LineCollection
from matplotlib.colors import Normalize
import matplotlib.patheffects as path_effects
import textwrap
import matplotlib.pyplot as plt

# --------------------------------------------------------------------------
# Plotting (same as plan_paths.py)
# --------------------------------------------------------------------------
def plot_planner_result(ax, graphData, titleStr, nodes, startId, goalId, waypoints=None):
    """Draw the base map with one planner's path on top, on the given axes
    (one subplot of the combined figure).

    graphData is the parsed [nodes, edges] JSON, so the file is
    read once and shared across every subplot.

    nodes maps node ID -> (x, y) for the nodes the planner expanded, in the
    order they were expanded. Each node is colormapped to when it was expanded.

    Returns sc, the expanded-node scatter, which can be passed to
    fig.colorbar.
    """

    # Base map: edges as gray lines, then nodes as grey dots with their IDs
    outline = [path_effects.Stroke(linewidth=2, foreground="white"), path_effects.Normal()]
    ax.add_collection(LineCollection([list(zip(*e["waypoints"])) for e in graphData[1]],
                                     colors="0.6", linewidths=1, zorder=1))
    for node in graphData[0]:
        x, y = node["pose"][0][0], node["pose"][1][0]
        ax.plot(x, y, marker="o", markersize=5, zorder=1,
                color=(0.3, 0.3, 0.3))
        ax.text(x + 0.02, y + 0.02, str(node["id"]), fontsize=8, color="k",
                zorder=7, path_effects=outline)
    ax.plot(0, 0, marker="+", markersize=9, color="k", zorder=2)
    ax.set(aspect="equal", adjustable="box", title=titleStr)

    # Expanded nodes
    rankById = {nid: k for k, nid in enumerate(nodes)}  # 0 = first node expanded

    # Edges between two expanded nodes, drawn over the gray base edges
    # (zorder 1) and under the node halos (zorder 1.5).
    segs, edgeRank = [], []
    for edge in graphData[1]:
        a, b, wp = edge["nodeA"], edge["nodeB"], edge["waypoints"]
        if a in rankById and b in rankById and wp and wp[0]:
            segs.append(list(zip(wp[0], wp[1])))
            edgeRank.append(max(rankById[a], rankById[b]))
    if segs:
        lc = LineCollection(segs, cmap="coolwarm", norm=Normalize(vmin=0, vmax=len(graphData[0]) - 1), 
                            linewidths=4, zorder=1.2)
        lc.set_array(edgeRank)
        ax.add_collection(lc)

    ex, ey = [xy[0] for xy in nodes.values()], [xy[1] for xy in nodes.values()]

    sc = ax.scatter(ex, ey, c=list(rankById.values()), cmap="coolwarm", 
                    norm= Normalize(vmin=0, vmax=len(graphData[0]) - 1), s=175, alpha=1.0, 
                    zorder=1.5, label=f"expanded \nnodes", edgecolors=(0.5,0.5,0.5))

    # Start and goal positions come from the full graph, 
    poseById = {n["id"]: (n["pose"][0][0], n["pose"][1][0]) for n in graphData[0]}

    # Path line
    if waypoints is not None:
        ax.plot(waypoints[0], waypoints[1], color=(0.05, 0.95, 0.1),
                linewidth=2, linestyle="-", zorder=5, label="path")
    # start and goal nodes
    for nid, marker, size, color, label in [(startId, "D", 100, (0.1, 0.8, 0.05), "start"),
                                            (goalId, "X", 150, (0.0, 0.8, 0.0), "goal")]:
        ax.scatter(*poseById[nid], marker=marker, s=size, color=color, zorder=6,
                   label=label, edgecolors="white")
    return sc

# --------------------------------------------------------------------------
# Script entry point
# --------------------------------------------------------------------------
if __name__ == "__main__":
    # ----------------------------------------------------------------------
    # Settings: match these to the run of run_path_planning.py to display
    # ----------------------------------------------------------------------
    START_ID = 41                         # start node id
    GOAL_ID = 28                          # goal node id

    # Place summary file into paths folder in script directory
    scriptDir = os.path.dirname(os.path.abspath(__file__))
    OUT_DIR = os.path.join(scriptDir, "paths")

    with open(summary_path(OUT_DIR, START_ID, GOAL_ID)) as f:
        summary = json.load(f)

    print("\n".join(format_summary(summary)))

    with open(os.path.join(scriptDir, summary["graph_file"]), "r") as f:
        graphData = json.load(f)                    # [nodes_data, edges_data]
    poseById = {n["id"]: (n["pose"][0][0], n["pose"][1][0]) for n in graphData[0]}

    # Combined figure on a 2 x 4 grid: four planners on the top row, the fifth
    # in the bottom-left cell, and the bottom row's other three cells shared
    # by the legend and the summary table
    allFig = plt.figure(figsize=(15, 8), layout="constrained")
    gs = allFig.add_gridspec(2, 4)
    planAxes = [allFig.add_subplot(gs[r, c]) for r, c in 
                [(0, 0), (0, 1), (0, 2), (0, 3), (1, 0)]]
    legendAx, tableAx = gs[1, 1:].subgridspec(1, 2, width_ratios=[0.4, 1.0]).subplots()

    allFig.canvas.manager.set_window_title("All planners")
    allFig.suptitle(f"Start node {START_ID} to goal node {GOAL_ID}")
    tableRows = []                                  # one row per planner

    for k, r in enumerate(summary["planners"]):
        # Expanded nodes, in expansion order, with positions from the graph
        expandedNodes = {nid: poseById[nid] for nid in r["expansion_order"]}

        if not r["found"]:
            wp = None
            tableRows.append([r["name"], "-", "-", f"{r['expanded']}", f"{r['time_us']:.1f}",
                              "no path found"])
        else:
            wp = r["waypoints"]
            pathStr = "\n".join(textwrap.wrap(", ".join(str(n) for n in r["node_path"]), width=40))
            tableRows.append([r["name"], f"{r['hops']}", f"{r['length_m']:.3f}",
                              f"{r['expanded']}", f"{r['time_us']:.1f}", pathStr])

        sc = plot_planner_result(planAxes[k], graphData, r["name"], expandedNodes,
                                 START_ID, GOAL_ID, waypoints=wp)

    # Set axis ticks and labels
    for k, ax in enumerate(planAxes):
        ax.set(xticks=[-1, 0, 1], yticks=[-1, 0, 1],
               xlabel="X (m)" if k == 4 else "", ylabel="Y (m)" if k in (0, 4) else "")
        ax.tick_params(axis="y", labelleft=k in (0, 4))

    # Summary table, filling its share of the bottom row
    tableAx.axis("off")
    colLabels = ["Planner", " Hops ", "Length (m)", "Expanded", "Time (us)", "Path"]
    table = tableAx.table(cellText=tableRows, colLabels=colLabels,
                          cellLoc="center", bbox=[0.0, 0.1, 0.95, 0.9], fontsize=10)
    table.auto_set_column_width(list(range(len(colLabels))))
    for c in range(len(colLabels)):
        table[0, c].set_text_props(weight="bold")

    # Vertical colorbar shared by all subplots (same color limits in each).
    cbarAx = planAxes[4].inset_axes([1.05, 0.0, 0.1, 1.0])
    cbarAx.set_in_layout(False)                     # layout ignores it, so columns stay even
    allFig.colorbar(sc, cax=cbarAx).set_label("expansion order", fontsize=12)

    # Vertical legend, one entry per label collected across all subplots (the
    # "path" entry is missing from a subplot whose planner found no path)
    legendAx.axis("off")
    legendItems = {}
    for ax in planAxes:
        for h, lab in zip(*ax.get_legend_handles_labels()):
            legendItems.setdefault(lab, h)
    legendAx.legend(legendItems.values(), legendItems.keys(), loc="upper right",
                    ncol=1, fontsize=10, labelspacing=1.2)

    allFig.savefig(os.path.join(OUT_DIR, f"all_planners_{START_ID}_to_{GOAL_ID}.png"),
                   dpi=150, bbox_inches="tight")

    plt.show()