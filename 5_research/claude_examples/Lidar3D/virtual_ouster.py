"""Virtual Ouster-style 3D lidar in QLabs, built from a QCar 2's planar lidar.

A QCar 2, shrunk and in ghost mode, rides on a mast on a QBot Platform. It is
rolled 90 degrees so its 360-degree lidar sweeps a vertical plane, then turned
through half a revolution of yaw; every vertical scan fills two opposite
columns (front and back). Each column is sampled at the beam elevations of the
chosen Ouster model, giving the same organized output an Ouster produces: a
channels x columns range image and an xyz point cloud. The geometry matches;
the timing does not (a frame takes seconds, not 0.1 s).

Open QLabs in any open world first (the script clears it and builds a room):

    python virtual_ouster.py                          # OS1-64, 1024 columns, one frame
    python virtual_ouster.py --model OS0-128 --columns 2048
    python virtual_ouster.py --stations 3             # scan from 3 QBot positions and merge into a map
    python virtual_ouster.py --drive --columns 512    # scan continuously while the QBot drives a loop
    python virtual_ouster.py --recalibrate --show     # remeasure the lidar offsets; open the 3D preview

Outputs go to ./output: range_<n>.npy / .png (channels x columns, metres, 0 = no
return), cloud_<n>.ply (sensor frame), map.ply (all stations, world frame) and
preview.png.

Conventions: azimuth is counter-clockwise from the sensor's forward axis,
column 0 is forward; channel 0 is the highest beam (as in Ouster data).
"""

import argparse
import json
import math
import os
import struct
import sys
import time

import numpy as np

from qvl.qlabs import QuanserInteractiveLabs, CommModularContainer
from qvl.qcar2 import QLabsQCar2
from qvl.qbot_platform import QLabsQBotPlatform
from qvl.basic_shape import QLabsBasicShape
from qvl.person import QLabsPerson
from qvl.traffic_cone import QLabsTrafficCone
from qvl.desk import QLabsDesk
from qvl.chair import QLabsChair

HERE = os.path.dirname(os.path.abspath(__file__))
CALIBRATION_FILE = os.path.join(HERE, "calibration.json")

# Ouster-style presets: vertical field of view (deg), max range (m), range noise (m), min range (m).
# Beams are spaced uniformly over the field of view. Max range is also capped by the QCar's 80 m x scale.
MODELS = {
    "OS0": {"vfov": 90.0, "max_range": 50.0, "noise": 0.015, "min_range": 0.3},
    "OS1": {"vfov": 45.0, "max_range": 120.0, "noise": 0.01, "min_range": 0.3},
    "OS2": {"vfov": 22.5, "max_range": 240.0, "noise": 0.01, "min_range": 0.8},
}
CHANNELS = (32, 64, 128)

FLOOR_Z = 0.1                 # top of the room's 0.1 m floor slab
QBOT_DECK = 0.19              # QBot Platform top plate height above the floor (m)
MAST = 0.15                   # lidar centre above the deck (m)
ROOM = {"centre": [0.0, 0.0], "x": 6.0, "y": 5.0, "height": 2.5}


# ---------------------------------------------------------------- QCar lidar

def lidar_raw_angles():
    """The QCar lidar's 4096 sample angles (radians, clockwise from forward), as qvl's get_lidar computes them.

    The lidar is four 1-pixel-high cameras, so the samples are not evenly spaced.
    """
    quarter = np.linspace(0, 45, 4096 // 8)
    lens = np.radians(-0.0077 * quarter * quarter + 1.3506 * quarter)
    return np.concatenate((2 * np.pi - np.flip(lens), lens,
                           np.pi / 2 - np.flip(lens), np.pi / 2 + lens,
                           np.pi - np.flip(lens), np.pi + lens,
                           3 * np.pi / 2 - np.flip(lens), 3 * np.pi / 2 + lens))


RAW_ANGLES = lidar_raw_angles()


def read_lidar_raw(car, scale):
    """One raw 4096-sample scan: (angles, ranges); range 0 means no return. Vectorised version of get_lidar."""
    c = CommModularContainer()
    c.classID = car.ID_QCAR
    c.actorNumber = car.actorNumber
    c.actorFunction = car.FCN_QCAR_LIDAR_DATA_REQUEST
    c.payload = bytearray()
    c.containerSize = c.BASE_CONTAINER_SIZE
    car._qlabs.flush_receive()
    if not car._qlabs.send_container(c):
        return None
    c = car._qlabs.wait_for_container(car.ID_QCAR, car.actorNumber, car.FCN_QCAR_LIDAR_DATA_RESPONSE)
    if c is None or (len(c.payload) - 4) // 2 != 4096:
        return None
    raw = np.frombuffer(bytes(c.payload[4:4 + 8192]), dtype=">u2").astype(np.float64)
    raw[raw >= 65535] = 0
    return RAW_ANGLES, raw / 65535 * 80.0 * scale


def place(car, location, rotation):
    car.set_transform_and_request_state(location=location, rotation=rotation, enableDynamics=False, headlights=False,
                                        leftTurnSignal=False, rightTurnSignal=False, brakeSignal=False,
                                        reverseSignal=False)


def range_at(angles, ranges, angle):
    """Range of the raw sample nearest a given angle (clockwise radians)."""
    d = np.abs((angles - angle + np.pi) % (2 * np.pi) - np.pi)
    return ranges[int(np.argmin(d))]


# ---------------------------------------------------------------- calibration

def calibrate(q, scale):
    """Measure where the QCar's scan plane is, relative to the car, and confirm the angle conventions.

    In a bare test room: the scan centre's forward offset from front/back wall
    distances, the angle direction from a marker on the car's left, and the scan
    plane's height above the car origin by raising the car past a thin plate.
    """
    print("Calibrating the QCar lidar at scale", scale)
    q.destroy_all_spawned_actors()
    X, Y, H = 3.0, 2.5, 2.5
    QLabsBasicShape(q).spawn_id_box_walls_from_center(actorNumbers=[0, 1, 2, 3, 4], centerLocation=[0, -20, 0],
                                                      yaw=0, xSize=2 * X, ySize=2 * Y, zHeight=H, wallThickness=0.1,
                                                      floorThickness=0.1)
    car = QLabsQCar2(q)
    car.spawn_id(actorNumber=0, location=[0, -20, 1.0], rotation=[0, 0, 0], scale=[scale] * 3)
    car.ghost_mode(True, [0.15, 0.15, 0.15])
    marker = QLabsBasicShape(q)
    marker.spawn_id(actorNumber=10, location=[0, -20 + 1.0, 1.0], rotation=[0, 0, 0], scale=[0.4, 0.2, 2.0])
    place(car, [0, -20, 1.0], [0, 0, 0])
    time.sleep(1.0)
    angles, ranges = read_lidar_raw(car, scale)
    front, back = range_at(angles, ranges, 0.0), range_at(angles, ranges, np.pi)
    right, left = range_at(angles, ranges, np.pi / 2), range_at(angles, ranges, 3 * np.pi / 2)
    ox = (back - front) / 2                         # symmetric walls: the offset is half the difference
    clockwise = left < right                       # the marker (0.9 m away on the car's left) must read at 270 deg
    if not clockwise:
        print("Warning: the lidar angles are not clockwise as expected; results may be mirrored")
    marker.destroy()

    # scan-plane height: raise the car past a 1 cm plate 1 m in front of it
    zp, thick = 1.2, 0.01
    plate = QLabsBasicShape(q)
    plate.spawn_id(actorNumber=11, location=[1.0, -20, zp], rotation=[0, 0, 0], scale=[0.3, 1.0, thick])
    hits = []
    for k in range(200):
        cz = zp - 0.35 + k * 0.002
        place(car, [0, -20, cz], [0, 0, 0])
        a, r = read_lidar_raw(car, scale)
        if 0 < range_at(a, r, 0.0) < 1.2:
            hits.append(cz)
    oz = zp - float(np.mean(hits)) if hits else 0.0
    if not hits:
        print("Warning: the calibration plate was never seen; assuming the scan plane is at the car origin")
    cal = {"ox": round(float(ox), 4), "oz": round(oz, 4), "clockwise": bool(clockwise)}
    print(f"  scan centre {ox * 100:.1f} cm ahead of the car origin, {oz * 100:.1f} cm above it; angles clockwise: {clockwise}")
    q.destroy_all_spawned_actors()
    return cal


def load_calibration(q, scale, force):
    cache = json.load(open(CALIBRATION_FILE)) if os.path.exists(CALIBRATION_FILE) else {}
    key = f"{scale:g}"
    if force or key not in cache:
        cache[key] = calibrate(q, scale)
        json.dump(cache, open(CALIBRATION_FILE, "w"), indent=1)
    return cache[key]


# ---------------------------------------------------------------- scene

def build_room(q):
    """A room with things for the lidar to see."""
    cx, cy = ROOM["centre"]
    sx, sy, h = ROOM["x"], ROOM["y"], ROOM["height"]
    walls = QLabsBasicShape(q)
    walls.spawn_id_box_walls_from_center(actorNumbers=[0, 1, 2, 3, 4], centerLocation=[cx, cy, 0], yaw=0, xSize=sx,
                                         ySize=sy, zHeight=h, wallThickness=0.1, floorThickness=0.1,
                                         wallColor=[0.85, 0.85, 0.8], floorColor=[0.45, 0.45, 0.45])

    def shape(n, loc, scale, kind=0, color=(0.6, 0.6, 0.6), yaw=0.0):
        s = QLabsBasicShape(q)
        s.spawn_id_degrees(actorNumber=n, location=[cx + loc[0], cy + loc[1], FLOOR_Z + loc[2]], rotation=[0, 0, yaw],
                           scale=scale, configuration=kind)
        s.set_material_properties(color=list(color))

    shape(20, [1.8, 1.2, 0.5], [0.8, 0.6, 1.0], color=(0.6, 0.4, 0.25), yaw=20)            # crates
    shape(21, [1.8, 1.2, 1.25], [0.5, 0.5, 0.5], color=(0.65, 0.45, 0.3), yaw=35)
    shape(22, [-2.0, -1.4, 0.4], [0.6, 0.6, 0.8], color=(0.6, 0.4, 0.25))
    shape(23, [-1.2, 1.6, 0.75], [0.35, 0.35, 1.5], kind=1, color=(0.2, 0.4, 0.7))        # pillar
    shape(24, [2.2, -1.6, 0.25], [0.5, 0.5, 0.5], kind=2, color=(0.8, 0.2, 0.2))          # ball
    shape(25, [0.6, -1.9, 0.9], [1.4, 0.4, 0.05], color=(0.3, 0.3, 0.3))                  # shelf on legs
    for dx in (-0.6, 0.6):
        shape(26 + (dx > 0), [0.6 + dx, -1.9, 0.45], [0.05, 0.4, 0.9], color=(0.3, 0.3, 0.3))
    for k, (x, y) in enumerate([(1.0, 0.4), (1.3, 0.0), (1.0, -0.4)]):
        QLabsTrafficCone(q).spawn_id_degrees(actorNumber=k, location=[cx + x, cy + y, FLOOR_Z], rotation=[0, 0, 0],
                                             scale=[1, 1, 1], configuration=0)
    QLabsPerson(q).spawn_id_degrees(actorNumber=0, location=[cx - 1.6, cy + 0.2, FLOOR_Z], rotation=[0, 0, 30],
                                    scale=[1, 1, 1], configuration=0)
    desk = QLabsDesk(q)
    desk.spawn_id_degrees(actorNumber=0, location=[cx - 0.8, cy - 1.8, FLOOR_Z], rotation=[0, 0, 0])
    QLabsChair(q).spawn_id_degrees(actorNumber=0, location=[cx - 0.8, cy - 1.2, FLOOR_Z], rotation=[0, 0, 180])


def spawn_platform(q, station, scale):
    """QBot Platform with a mast; the ghost QCar sits on top as the lidar. Returns (qbot, car, mount point)."""
    x, y, yaw = station
    qbot = QLabsQBotPlatform(q)
    qbot.spawn_id_degrees(actorNumber=0, location=[x, y, FLOOR_Z], rotation=[0, 0, yaw], scale=[1, 1, 1])
    time.sleep(0.5)
    mast = QLabsBasicShape(q)           # parented, so it rides along; the lidar itself is placed for every scan
    mast.spawn_id_and_parent_with_relative_transform(actorNumber=60, location=[0, 0, QBOT_DECK + MAST / 2 - 0.03],
                                                     rotation=[0, 0, 0], scale=[0.03, 0.03, MAST - 0.06],
                                                     configuration=1, parentClassID=qbot.classID,
                                                     parentActorNumber=0, parentComponent=0)
    mast.set_material_properties(color=[0.05, 0.05, 0.05])
    car = QLabsQCar2(q)
    mount = [x, y, FLOOR_Z + QBOT_DECK + MAST]
    car.spawn_id(actorNumber=0, location=mount, rotation=[0, 0, 0], scale=[scale] * 3)
    car.ghost_mode(True, [0.15, 0.15, 0.15])
    return qbot, mast, car, mount


def move_platform(qbot, station):
    x, y, yaw = station
    qbot.set_transform_degrees(location=[x, y, FLOOR_Z], rotation=[0, 0, yaw], scale=[1, 1, 1], enableDynamics=False)


class Driver:
    """Drives the QBot along waypoints through QLabs wheel commands, reading its true pose from QLabs."""
    SPEED = 0.05              # m/s: slow, so a frame covers about half a metre
    WHEEL_BASE = 0.3928

    def __init__(self, qbot, waypoints):
        self.qbot = qbot
        self.path = [list(w) for w in waypoints]
        ok, loc, rot, _ = qbot.get_world_transform()
        self.x, self.y, self.yaw = loc[0], loc[1], rot[2]

    @property
    def done(self):
        return not self.path

    def step(self):
        """Send the next wheel command and update the pose. Returns (x, y, yaw)."""
        v = w = 0.0
        if self.path:
            tx, ty = self.path[0]
            if math.hypot(tx - self.x, ty - self.y) < 0.05:
                self.path.pop(0)
            else:
                err = (math.atan2(ty - self.y, tx - self.x) - self.yaw + math.pi) % (2 * math.pi) - math.pi
                w = max(-0.6, min(0.6, 1.5 * err))
                v = self.SPEED * max(0.0, math.cos(err)) if abs(err) < 0.8 else 0.0
        half = self.WHEEL_BASE / 2
        self.qbot.command_and_request_state(v + w * half, v - w * half, [0, 0.6, 1], [0, 0.6, 1])
        # the true pose for mapping: the command reply's heading drifts as the QBot turns, which smeared the map
        ok, loc, rot, _ = self.qbot.get_world_transform()
        if ok:
            self.x, self.y, self.yaw = loc[0], loc[1], rot[2]
        return self.x, self.y, self.yaw


# ---------------------------------------------------------------- the 3D scan

def scan_frame(car, scale, cal, pose_fn, channels, columns, model, rng):
    """One frame. pose_fn() gives the platform's (x, y, yaw) for each vertical scan, so the sensor can move.

    Returns the range image (channels x columns, metres, sensor frame), the beam
    elevations (radians) and each column's (mount point, heading) for mapping.
    """
    spec = MODELS[model]
    half = math.radians(spec["vfov"]) / 2
    elev = np.linspace(half, -half, channels)                     # channel 0 = highest beam
    max_range = min(spec["max_range"], 80.0 * scale * 0.999)
    image = np.zeros((channels, columns))
    mounts = np.zeros((columns, 3))
    headings = np.zeros(columns)
    ox, oz = cal["ox"], cal["oz"]
    # rolled +90 about its forward axis, the car's right side points down and its height axis points left
    for k in range(columns // 2):
        px, py, heading = pose_fn()
        mount = [px, py, FLOOR_Z + QBOT_DECK + MAST]
        for col in (k, k + columns // 2):
            mounts[col], headings[col] = mount, heading
        az = heading + 2 * math.pi * k / columns                  # front column's azimuth (CCW)
        c, s = math.cos(az), math.sin(az)
        # place the car so the scan centre sits on the mount: offset (ox, 0, oz) maps to (ox, -oz, 0) when rolled
        loc = [mount[0] - (c * ox + s * oz), mount[1] - (s * ox - c * oz), mount[2]]
        place(car, loc, [math.pi / 2, 0, az])
        res = read_lidar_raw(car, scale)
        if res is None:
            continue
        angles, ranges = res
        # in-plane angle a (clockwise): elevation -a in front (a near 0), a - pi behind (a near pi)
        for col, centre in ((k, 0.0), (k + columns // 2, math.pi)):
            want = (-elev if centre == 0.0 else math.pi + elev) % (2 * math.pi)
            diff = np.abs((angles[None, :] - want[:, None] + np.pi) % (2 * np.pi) - np.pi)
            r = ranges[np.argmin(diff, axis=1)]
            image[:, col] = r
    # sensor realism: noise, 1 mm quantisation, min/max range
    valid = (image > spec["min_range"]) & (image < max_range)
    image = np.where(valid, np.round(image + rng.normal(0, spec["noise"], image.shape), 3), 0.0)
    return image, elev, mounts, headings


def to_world(image, elev, mounts, headings):
    """Range image to world xyz, using each column's own mount point and heading (deskewed)."""
    channels, columns = image.shape
    az = headings + 2 * np.pi * np.arange(columns) / columns
    e = elev[:, None]
    x = mounts[None, :, 0] + image * np.cos(e) * np.cos(az)[None, :]
    y = mounts[None, :, 1] + image * np.cos(e) * np.sin(az)[None, :]
    z = mounts[None, :, 2] + image * np.sin(e)
    keep = image > 0
    return np.stack([x[keep], y[keep], z[keep]], axis=1)


def to_points(image, elev, heading=0.0):
    """Range image to xyz (sensor frame, or rotated by heading). Returns (N x 3 points, channel per point)."""
    channels, columns = image.shape
    az = heading + 2 * np.pi * np.arange(columns) / columns
    e = elev[:, None]
    x = image * np.cos(e) * np.cos(az)[None, :]
    y = image * np.cos(e) * np.sin(az)[None, :]
    z = image * np.sin(e) * np.ones_like(az)[None, :]
    keep = image > 0
    pts = np.stack([x[keep], y[keep], z[keep]], axis=1)
    ch = np.repeat(np.arange(channels)[:, None], columns, axis=1)[keep]
    return pts, ch


def write_ply(path, pts, channel):
    with open(path, "w") as f:
        f.write(f"ply\nformat ascii 1.0\nelement vertex {len(pts)}\nproperty float x\nproperty float y\n"
                "property float z\nproperty uchar channel\nend_header\n")
        for (x, y, z), c in zip(pts, channel):
            f.write(f"{x:.4f} {y:.4f} {z:.4f} {int(c)}\n")


def save_range_png(path, image, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(12, 3.2))
    shown = np.where(image > 0, image, np.nan)
    im = ax.imshow(shown, aspect="auto", cmap="turbo", interpolation="nearest")
    ax.set_title(title)
    ax.set_xlabel("column (azimuth)")
    ax.set_ylabel("channel")
    fig.colorbar(im, ax=ax, label="range (m)")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def save_preview(path, pts, show):
    import matplotlib
    if not show:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    sel = pts[np.random.default_rng(0).choice(len(pts), size=min(len(pts), 40000), replace=False)]
    fig = plt.figure(figsize=(10, 8))
    ax = fig.add_subplot(projection="3d")
    ax.scatter(sel[:, 0], sel[:, 1], sel[:, 2], c=sel[:, 2], cmap="turbo", s=0.4)
    ax.set_xlabel("x (m)")
    ax.set_ylabel("y (m)")
    ax.set_zlabel("z (m)")
    ax.set_box_aspect((np.ptp(sel[:, 0]), np.ptp(sel[:, 1]), max(np.ptp(sel[:, 2]), 0.5)))
    ax.view_init(elev=35, azim=-60)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    if show:
        plt.show()
    plt.close(fig)


# ---------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", default="OS1-64", help="OS0/OS1/OS2 with 32/64/128 channels, e.g. OS0-128")
    parser.add_argument("--columns", type=int, default=1024, choices=(512, 1024, 2048))
    parser.add_argument("--scale", type=float, default=0.06, help="QCar scale: smaller hides it, but range is 80 m x scale")
    parser.add_argument("--stations", type=int, default=1, help="QBot positions to scan from and merge")
    parser.add_argument("--drive", action="store_true", help="scan continuously while the QBot drives a loop")
    parser.add_argument("--recalibrate", action="store_true")
    parser.add_argument("--show", action="store_true", help="open the 3D preview window")
    args = parser.parse_args()

    name, _, ch = args.model.upper().partition("-")
    if name not in MODELS or int(ch or 64) not in CHANNELS:
        sys.exit(f"Unknown model {args.model}; use one of OS0/OS1/OS2 with -32, -64 or -128")
    channels = int(ch or 64)

    q = QuanserInteractiveLabs()
    if not q.open("localhost") or not q.ping():
        sys.exit("QLabs is not answering; open it in an open world first")
    cal = load_calibration(q, args.scale, args.recalibrate)

    q.destroy_all_spawned_actors()
    build_room(q)
    stations = [(-0.3, 0.0, 0.0), (0.9, -0.6, 45.0), (-0.9, 0.9, -60.0)][:max(1, args.stations)]
    qbot, mast, car, mount = spawn_platform(q, stations[0], args.scale)
    time.sleep(1.0)
    # a loop through the open middle of the room, clear of the cones, desk, chair, pillar and person
    loop = [(0.4, -0.6), (0.5, 0.9), (-0.6, 1.0), (-0.6, -0.4), (-0.3, 0.0)]

    out = os.path.join(HERE, "output")
    os.makedirs(out, exist_ok=True)
    rng = np.random.default_rng()
    world = []
    max_range = min(MODELS[name]["max_range"], 80 * args.scale)
    print(f"{name}-{channels}, {args.columns} columns, {MODELS[name]['vfov']} deg vertical FOV, "
          f"range {MODELS[name]['min_range']}-{max_range:.1f} m (QCar scale {args.scale})")
    def save_frame(n, image, elev, mounts, headings, label, seconds):
        pts, chan = to_points(image, elev)
        np.save(os.path.join(out, f"range_{n}.npy"), image)
        save_range_png(os.path.join(out, f"range_{n}.png"), image,
                       f"{name}-{channels} range image, {label} ({seconds:.0f} s)")
        write_ply(os.path.join(out, f"cloud_{n}.ply"), pts, chan)
        world.append(to_world(image, elev, mounts, headings))
        print(f"{label}: {len(pts)} points ({100 * len(pts) / image.size:.0f}% returns) in {seconds:.1f} s")

    if args.drive:
        driver = Driver(qbot, loop)
        n = 0
        while not driver.done and n < 30:
            t0 = time.time()
            start = (driver.x, driver.y)
            image, elev, mounts, headings = scan_frame(car, args.scale, cal, driver.step, channels, args.columns,
                                                       name, rng)
            moved = math.hypot(driver.x - start[0], driver.y - start[1])
            save_frame(n, image, elev, mounts, headings, f"frame {n} (moved {moved:.2f} m while scanning)",
                       time.time() - t0)
            n += 1
        for _ in range(5):
            qbot.command_and_request_state(0, 0)
    else:
        for n, station in enumerate(stations):
            if n:
                move_platform(qbot, station)
                time.sleep(0.5)
            pose = (station[0], station[1], math.radians(station[2]))
            t0 = time.time()
            image, elev, mounts, headings = scan_frame(car, args.scale, cal, lambda: pose, channels, args.columns,
                                                       name, rng)
            save_frame(n, image, elev, mounts, headings, f"station {n}", time.time() - t0)

    allpts = np.concatenate(world)
    write_ply(os.path.join(out, "map.ply"), allpts, np.zeros(len(allpts)))
    floor = allpts[np.abs(allpts[:, 2] - FLOOR_Z) < 0.05]
    print(f"map: {len(allpts)} points; floor points sit at z {np.median(floor[:, 2]):.3f} m (room floor top is {FLOOR_Z:.2f})"
          if len(floor) else f"map: {len(allpts)} points")
    save_preview(os.path.join(out, "preview.png"), allpts, args.show)
    print("saved to", out)
    q.close()


if __name__ == "__main__":
    main()
