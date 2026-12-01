# Claude Examples

This folder collects research examples that build scenes and run experiments in
Quanser Interactive Labs (QLabs) using the `qvl` Python library from the Quanser
SDK. They cover self-driving (QCar 2), manufacturing (QArm and QBot Platform),
aerial (QDrone 2) and sensing setups. Each example is a set of standalone Python
scripts run against an open QLabs session.


## Examples

| Example | Solution / products | What it does | QLabs world and requirements |
|---|---|---|---|
| [Concept](Concept/) | Self-driving (QCar 2 city assets) | Hand-authored city road scenes. `city_roads.py` builds a crossroads with a signalised intersection, a roundabout, stop and yield T-junctions, crosswalks, pedestrians and buildings, then runs the traffic light cycle. `city_roads_large.py` builds a longer avenue with three signalised intersections. Also provides the shared road-drawing helpers that `Cities` imports. | QLabs world not stated in the scripts; they clear all spawned actors and set the outdoor time of day and weather. `qvl`, `numpy`. |
| [Cities](Cities/) | Self-driving (QCar 2) | Builds real road networks and buildings from OpenStreetMap data: roads, junctions, markings, crosswalks, signs, traffic lights, building boxes and parked QCar 2 traffic. Sites included: Southampton, Exeter, Waterloo, Quanser (Markham) and MathWorks (Natick), with the fetched data stored as `*_campus.json`. Includes a traffic-direction checker, an inspection camera script and calibration scripts that measure QLabs assets. | QLabs world not stated in the scripts. Fetch step needs network access, `osmnx`, `networkx`, `shapely`; building needs `qvl`, `numpy`; calibration and inspection need `cv2`. |
| [Philadelphia](Philadelphia/) | Self-driving (QCar 2), promotional imagery | A static Center City Philadelphia set for promotional images, looking up South Broad Street to City Hall, with a hero QCar, traffic, pedestrians, window facades and hand-built landmarks. Reuses the `Cities` pipeline. | Open World > Plane. See its [README](Philadelphia/README.md). |
| [Warehouse Factory](Warehouse%20Factory/) | Manufacturing / smart factory (QArm, QBot Platform) | A manufacturing cell: conveyor with part dispenser and inspection gantry, three QArms for reject, load and put-away, and two QBot Platforms shuttling totes to a stepped storage rack. Runs a production loop with state machines per station. | Open World > Warehouse. `qvl`, `pal`, `hal` and the RT models in `RTMODELS_DIR`. See its [README](Warehouse%20Factory/README.md). |
| [Lidar3D](Lidar3D/) | Mobile robotics (QBot Platform, QCar 2 lidar) | Emulates an Ouster-style 3D lidar by rolling a scaled QCar 2 planar lidar onto its side on a mast on a QBot Platform and sweeping it in yaw. Produces Ouster-shaped range images and point clouds, can merge scans from several stations into a map, or scan while the QBot drives. Geometry matches an Ouster; frame timing does not (seconds per frame). | Any open world (the script clears it and builds a room). `qvl`, `numpy`. Outputs go to `./output`. |
| [drone_research_lab](drone_research_lab/) | Aerial / autonomous research (QDrone 2, QBot Platform) | A virtual replica of the Drone Research Lab: room, Penrose floor mat, drone stand, AprilTag box and tag stands, with one QBot Platform and one QDrone 2 placed at chosen start poses. Starts no RT models. | An empty open world such as Open Worlds > Plane. `qvl` on `PYTHONPATH` or set `QVL_PATH` in the script. |

## Dependencies between examples

- `Cities` imports helpers from `Concept` (`city_roads.py`, `city_roads_large.py`) through `Cities/concept_path.py`, so keep the two folders side by side.
- `Philadelphia` imports the `Cities` pipeline through `Philadelphia/philly_site.py`.

## Where to find more detail

- `Philadelphia` and `Warehouse Factory` have their own READMEs with run commands, file tables and notes on QLabs behaviour found while building them.
- The other examples document themselves in the module docstring at the top of the main script:
  - `Concept/city_roads_large.py` (the constants at the top of `Concept/city_roads.py` describe the layout; that file has no docstring)
  - `Cities/campus_scene.py` for building a site, `Cities/fetch_campus.py` for the data fetch, `Cities/campus_sites.py` for adding a site, `Cities/check_traffic.py` and `Cities/inspect_campus.py` for checks
  - `Lidar3D/virtual_ouster.py` for command-line options and output formats
  - `drone_research_lab/drl_environment.py` for usage, start-pose options and the coordinate frame
- `Cities/legacy/` holds the earlier Southampton-only scripts that the generic campus pipeline replaced. They import `city_roads_southampton.py`, which is not in this folder, so they do not run as they are.
