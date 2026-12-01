"""
Drone Research Lab - environment setup (QLabs / qvl)
====================================================

Builds the virtual replica of the Drone Research Lab in Quanser Interactive Labs
and places one QBot Platform and one QDrone 2 at start locations you choose:

  * cinder-block room with the door, crates, spare-mat stack and the aluminium /
    red-panel partition at the front (the glass itself is left out)
  * 4.88 m Penrose floor mat with its black border
  * the open drone stand and the three-walled AprilTag box (tag36h11 IDs read
    from the lab photos), the back tag stand, the front-left tag stand,
    wall-mounted tags and the tag boards leaning on the partition
  * QBot Platform and QDrone 2 at QBOT_START / QDRONE_START

No real-time models are started (any running ones are stopped first), so the
robots sit at their start locations until you start your own models.

Usage
-----
1. Open QLabs and load an empty open world (e.g. "Open Worlds > Plane").
2. Make sure qvl is importable (Quanser_Academic_Resources/0_libraries/python
   on your PYTHONPATH, or edit QVL_PATH below).
3. python drl_environment.py
       builds the room and places the robots at QBOT_START / QDRONE_START
   python drl_environment.py --qbot 0.5,0.2,90 --qdrone -0.85,-0.37,0.625,30
       same, with start poses given as x,y,yaw_deg and x,y,z,yaw_deg
   python drl_environment.py --no-qbot      (or --no-qdrone)
   python drl_environment.py --dry-run      builds nothing, prints actor counts

drl_photo_twin.py imports this file for the photo-matching captures and the
static flying-drone scene.

Coordinate frame (metres): origin at the centre of the floor mat, +x towards
the back wall, +y towards the left wall (the wall with the door), +z up. The
room, mat and object positions were fitted from the lab photos with the
AprilTags on the stands; adjust the constants below to tape-measure values.
"""

import sys
import math
import cmath
import time
import argparse

# Optional: point this at your local copy of the qvl library
QVL_PATH = None  # e.g. r"C:\Quanser\Quanser_Academic_Resources\0_libraries\python"
if QVL_PATH:
    sys.path.insert(0, QVL_PATH)


# =============================================================================
# CONFIG
# =============================================================================

# Room (inner faces of the walls)
ROOM_X_MIN, ROOM_X_MAX = -3.45, 3.20    # glass partition (front) / back wall
ROOM_Y_MIN, ROOM_Y_MAX = -2.77, 2.58    # right wall / left wall (door)
WALL_HEIGHT = 3.6
WALL_THICKNESS = 0.2
ADD_CEILING = False                     # a ceiling darkens the scene in most worlds
ADD_MORTAR_LINES = True                 # horizontal block joints every BLOCK_COURSE m
BLOCK_COURSE = 0.20

# Floor mat: rectangle given by its corners (front-left, front-right, back-right,
# back-left), fitted to the mat edges seen in the photos. The Penrose pattern runs
# right up to the edge.
MAT_YAW_DEG = 0.0                       # mat is parallel to the walls
MAT_CORNERS = [(-2.47, 2.38), (-2.47, -2.50), (2.41, -2.50), (2.41, 2.38)]   # 4.88 m (16 ft) square
MAT_THICKNESS = 0.01
# black runner width outside each edge: front, right, back, left
RUNNER_WIDTHS = [0.28, 0.05, 0.06, 0.09]
MASK_WIDTH = 0.60                       # concrete-coloured strip that hides tile overhang
FRAME_TOP = 0.035                       # top of runner/mask; must sit above the tile splines
PENROSE_EDGE = 0.20                      # rhombus edge length (measured from IMG_1390)
PENROSE_GROUT = 0.030                    # white gap between rhombi
FLOOR_STYLE = "penrose"                 # "penrose" or "plain"

# AprilTag cubes
CUBE_SIZE = 0.60
# Tag IDs per face as [top, bottom-left, bottom-right] seen from outside the face.
# Faces are named in the cube's own frame (+x/-x/+y/-y sides, then top).
# IDs read from the photos with an AprilTag detector; faces never seen in the
# photos keep placeholder IDs.
# Both tag targets are open stands: white side panels + a top panel, with a black
# base plate (white cross, red centre mark) inside. "panels" lists which sides of
# the stand carry a panel, in the stand's own frame (+x/-x/+y/-y). Tag IDs per face
# are [top, bottom-left, bottom-right] seen from outside that face; "<side>_in" is
# the inner face of that panel. IDs were read from the photos with an AprilTag
# detector; faces never seen keep placeholder IDs.
NEAR_CUBE = dict(center=(-0.848, -0.369), yaw_deg=-2.71, panels=["+y", "-y"],   # drone stand (opposite panels)
                 top_yaw_deg=270.0,     # top tags 37/38 (39 under the drone), fitted to IMG_1393/1402
                 tags={"+y": [66, 64, 65], "+y_in": [42, 40, 41],
                       "-y": [57, 55, 56], "-y_in": [33, 31, 32], "top": [39, 37, 38]})
FAR_CUBE  = dict(center=(1.581, -1.072),  yaw_deg=-3.82, panels=["-x", "+y", "+x"],  # three sides + top, open at -y
                 top_yaw_deg=180.0,     # top tag pyramid points toward the open side (IMG_1404)
                 tags={"-x": [54, 52, 53], "-x_in": [30, 28, 29],
                       "+y": [39, 37, 38], "+y_in": [63, 61, 62],
                       "+x": [60, 58, 59], "+x_in": [36, 34, 35], "top": [57, 55, 56]})

STANDS = [
    dict(base=(-2.60, -0.11), height=1.53, board=0.30, tag_id=1, yaw_deg=250.0),  # front-left
    dict(base=(2.40, -0.09),  height=1.48, board=0.22, tag_id=0, yaw_deg=199.0),  # back wall
]

# Wall-mounted AprilTags: (wall, position along wall, centre height, tag size, id)
# wall in {"back", "left", "right", "front"}; position is y for back/front, x for left/right
WALL_TAGS = [
    ("back", -0.06, 1.75, 0.07, 2),
    ("back", -0.02, 1.61, 0.05, 3),
    ("back", -0.16, 1.61, 0.05, 4),
    ("left", -0.02, 2.24, 0.16, 6),
    ("right", 0.31, 1.42, 0.16, 9),
]

# Door on the left wall, clutter in the back-left corner
DOOR = dict(x_center=2.13, width=0.95, height=2.25)
CRATES = dict(center=(2.95, 2.10), size=(0.50, 0.95, 1.15))
MAT_STACK = dict(center=(2.90, 1.15), size=(0.55, 0.95, 0.38))

# Front of the room: aluminium-framed glass partition with red lower panels.
# Sections run across the room; each is (y_a, y_b, has_red_panel). The two
# sections next to the right wall (-y) are glass down to the floor (door).
PARTITION_SECTIONS = [(-2.77, -2.12, False), (-2.12, -0.99, False), (-0.99, 0.40, True),
                      (0.40, 1.56, True), (1.56, 2.58, True)]
PARTITION_RED_TOP = 0.95                 # top of the red panels
PARTITION_TRANSOM = 2.25                 # second horizontal frame member
# Tag boards leaning against the partition: (y centre, size, [top, bl, br] IDs)
LEANING_BOARDS = [(-0.31, 0.62, [36, 34, 35]), (0.80, 0.62, [57, 55, 56])]
RED = [0.72, 0.07, 0.09]
GLASS = [0.80, 0.84, 0.87]
ALUMINIUM = [0.74, 0.75, 0.77]

# Robot start locations ------------------------------------------------------
# QBot Platform: (x, y) on the floor and heading in degrees (0 = facing +x, the
# back wall). Default: where it sits in IMG_1395.
QBOT_START = dict(location=(0.64, 0.15), yaw_deg=33.2)
QBOT_CONFIGURATION = 1                  # same as Quanser's QBot Platform quick-start

# QDrone 2: (x, y, z) and heading in degrees. Default: resting on top of the drone
# stand (top panel at z = 0.615 m), as in the photos.
QDRONE_START = dict(location=(-0.848, -0.369, 0.625), yaw_deg=27.3)
QDRONE2_YAW_DEG = 30.0                  # heading on the stand relative to the stand

# Overview camera that the script leaves you looking through (where IMG_1390 was
# taken). rotation = [roll, pitch, yaw] deg, fov = horizontal field of view deg.
OVERVIEW_CAMERA = dict(location=(-3.284, -2.029, 1.378), rotation=(1.47, 11.46, 30.71), fov=105.57)

# If tags appear mirrored in QLabs, flip this
MIRROR_TAGS = False
# The printed tags in the lab are mounted rotated 180 deg relative to the default
# orientation (measured with an AprilTag detector on the photos)
ROTATE_TAGS_180 = True

# Colours
WHITE = [0.93, 0.93, 0.92]
WALL_WHITE = [0.86, 0.86, 0.85]
MORTAR = [0.70, 0.70, 0.69]
BLACK = [0.02, 0.02, 0.02]
GREY = [0.36, 0.36, 0.38]
CONCRETE = [0.55, 0.50, 0.44]
DOOR_GREY = [0.18, 0.19, 0.20]
STAND_BLACK = [0.05, 0.05, 0.05]


# =============================================================================
# AprilTag tag36h11 codes (6x6 payload, row-major, MSB = top-left, 1 = white)
# Generated with OpenCV cv2.aruco.DICT_APRILTAG_36h11
# =============================================================================
TAG36H11 = {
    0: 0x21a146bab, 1: 0x92d18fe9b, 2: 0x7089014bb, 3: 0x193979e27,
    4: 0x44153d3d7, 5: 0x35cd5b8cf, 6: 0xa10ba56a0, 7: 0x2b874a608,
    8: 0xb57fb8d44, 9: 0x4e20b5a64, 10: 0x61d897f2c, 11: 0xab3469ffc,
    12: 0x594ca45c2, 13: 0xfa1c2d2e2, 14: 0x97c24b972, 15: 0x75928624a,
    16: 0x1caafe99a, 17: 0x3236ddc16, 18: 0x884e527d6, 19: 0x5771a8c7e,
    20: 0xf52925b81, 21: 0x2e59cc1a1, 22: 0x7fa58ab31, 23: 0xeb43384f9,
    24: 0x3913d5345, 25: 0xd79b1a3b5, 26: 0x0dfbe768d, 27: 0x5cd7a031d,
    28: 0xb9c8f7a4b, 29: 0x46987e06b, 30: 0x6e0c5d527, 31: 0x5bc567bb4,
    32: 0x1e6302bc2, 33: 0x8ac7d046a, 34: 0xa65fe2326, 35: 0x5400eb616,
    36: 0xf7a066836, 37: 0x2dd0afdf6, 38: 0x3b9cb60b1, 39: 0xad6a1caf9,
    40: 0x93b62efb5, 41: 0xbb210d93d, 42: 0xdee55094b, 43: 0xa0cd1479b,
    44: 0x2a23abb27, 45: 0x4f67f4b5f, 46: 0x58a815818, 47: 0x743427d64,
    48: 0x1dec40874, 49: 0x892ab3a02, 50: 0x38d5742ee, 51: 0x0c43567a1,
    52: 0x5db311cb1, 53: 0xc957ca1f9, 54: 0xa22457823, 55: 0x29ace98f3,
    56: 0xccc52c528, 57: 0xda8b3578c, 58: 0xd5b4b9e36, 59: 0xac9cdd3ce,
    60: 0xcbdaa8391, 61: 0x1986256b1, 62: 0xbae6cc889, 63: 0xdf91b10e5,
    64: 0xa1a9d5a75, 65: 0x2b651aa9d, 66: 0x4d5c2e19d, 67: 0x5b163736b,
    68: 0xf753d60a8, 69: 0x5e84b37d2, 70: 0xfce43a9f2, 71: 0xbb926d1a6,
    72: 0xed8d236e5, 73: 0x6af846f37, 74: 0xea56a5138, 75: 0x5d497146c,
    76: 0x470360eca, 77: 0x8c4bcd67a, 78: 0x295f3901e, 79: 0xf6b577e97,
}


def tag_bitmap(tag_id):
    """8x8 bitmap (True = black) including the black border."""
    code = TAG36H11[tag_id]
    grid = [[True] * 8 for _ in range(8)]
    for r in range(6):
        for c in range(6):
            bit = (code >> (35 - (r * 6 + c))) & 1
            grid[r + 1][c + 1] = (bit == 0)
    return grid


# =============================================================================
# Scene builder (talks to QLabs, or just records primitives in dry-run mode)
# =============================================================================

class SceneBuilder:
    SYNC_EVERY = 150        # ping QLabs every N commands so its queue never floods

    def __init__(self, qlabs=None, verbose=False):
        self.qlabs = qlabs
        self.verbose = verbose
        self.records = []           # (kind, data) for previews / dry runs
        self._shape_id = 0
        self._spline_id = 0
        self._cmds = 0
        if qlabs is not None:
            from qvl.basic_shape import QLabsBasicShape
            from qvl.spline_line import QLabsSplineLine
            self.shape = QLabsBasicShape(qlabs, verbose)
            self.spline = QLabsSplineLine(qlabs, verbose)

    def _tick(self, n=1):
        self._cmds += n
        if self.qlabs is not None and self._cmds >= self.SYNC_EVERY:
            self.qlabs.ping()
            self._cmds = 0

    # ---- primitives --------------------------------------------------------
    def box(self, center, size, color, yaw=0.0, pitch=0.0):
        self.records.append(("box", dict(center=tuple(center), size=tuple(size),
                                          color=tuple(color), yaw=yaw, pitch=pitch)))
        if self.qlabs is None:
            return
        self.shape.spawn_id(self._shape_id, list(center), [0, pitch, yaw], list(size),
                            self.shape.SHAPE_CUBE, waitForConfirmation=False)
        self.shape.set_material_properties(color, roughness=0.8, metallic=False,
                                           waitForConfirmation=False)
        self._shape_id += 1
        self._tick(2)

    def cylinder(self, center, diameter, height, color):
        self.records.append(("cyl", dict(center=tuple(center), d=diameter, h=height,
                                          color=tuple(color))))
        if self.qlabs is None:
            return
        self.shape.spawn_id(self._shape_id, list(center), [0, 0, 0], [diameter, diameter, height],
                            self.shape.SHAPE_CYLINDER, waitForConfirmation=False)
        self.shape.set_material_properties(color, roughness=0.6, metallic=False,
                                           waitForConfirmation=False)
        self._shape_id += 1
        self._tick(2)

    def rhombus(self, verts, z, color, inset):
        """Flat rhombus drawn as one spline line whose width tapers linearly
        from 0 at the two acute tips to the short diagonal at the centre."""
        self.records.append(("rhombus", dict(verts=verts, color=tuple(color), inset=inset)))
        if self.qlabs is None:
            return
        A, B, D, C = verts                              # rhombus A-B-D-C
        d1, d2 = abs(D - A), abs(C - B)
        if d1 >= d2:
            p, q, long_d, short_d = A, D, d1, d2
        else:
            p, q, long_d, short_d = B, C, d2, d1
        edge = abs(B - A)
        r_in = long_d * short_d / (4.0 * edge)
        s = max(0.05, 1.0 - inset / r_in)
        ctr = (p + q) / 2.0
        p, q = ctr + (p - ctr) * s, ctr + (q - ctr) * s
        w_max = short_d * s
        pts = []
        n = 8                                           # samples per half (keeps edges straight)
        for k in range(2 * n + 1):
            t = k / (2.0 * n)
            pt = p + (q - p) * t
            w = max(0.002, w_max * (1.0 - abs(2.0 * t - 1.0)))
            pts.append([pt.real, pt.imag, z, w])
        self.spline.spawn_id(self._spline_id, [0, 0, 0], [0, 0, 0], [1, 1, 1],
                             configuration=self.spline.LINEAR, waitForConfirmation=False)
        self.spline.set_points(list(color), pts, alignEndPointTangents=False,
                               waitForConfirmation=False)
        self._spline_id += 1
        self._tick(2)

    def finish(self):
        if self.qlabs is not None:
            self.qlabs.ping()


# =============================================================================
# Face helper: places flat things on a planar face (cube side, wall, board)
# =============================================================================

class Face:
    """Planar face with origin c, in-plane axes u (right) / v (up), normal n.
    kind = "vertical" (normal horizontal, yaw = normal heading) or
    "top" (normal +z, yaw = heading of u)."""

    def __init__(self, center, yaw, kind="vertical"):
        self.c = center
        self.yaw = yaw
        self.kind = kind
        cy, sy = math.cos(yaw), math.sin(yaw)
        if kind == "vertical":
            self.n = (cy, sy, 0.0)
            self.u = (-sy, cy, 0.0)
            self.v = (0.0, 0.0, 1.0)
        else:
            self.n = (0.0, 0.0, 1.0)
            self.u = (cy, sy, 0.0)
            self.v = (-sy, cy, 0.0)

    def point(self, du, dv, dn):
        return tuple(self.c[i] + du * self.u[i] + dv * self.v[i] + dn * self.n[i]
                     for i in range(3))

    def rect(self, sb, du, dv, w, h, thick, color, layer=0):
        """Rectangle of size w (along u) x h (along v), thickness along n,
        sitting on the face. layer lifts it off the face to avoid z-fighting."""
        dn = thick / 2.0 + layer * 0.0015
        center = self.point(du, dv, dn)
        if self.kind == "vertical":
            size = (thick, w, h)
        else:
            size = (w, h, thick)
        sb.box(center, size, color, yaw=self.yaw)


def draw_apriltag(sb, face, du, dv, tag_id, size, frame=True, backing=False):
    """AprilTag (tag36h11) centred at (du, dv) on a face. `size` is the width
    of the black 8x8 tag. Black cells are merged into horizontal runs."""
    cell = size / 8.0
    t = 0.003
    margin = cell * 0.9                         # white quiet zone
    outer = size + 2 * margin
    sgn = -1.0 if MIRROR_TAGS else 1.0
    if backing:
        bw = outer + (2 * cell * 0.5 if frame else 0)
        face.rect(sb, du, dv, bw, bw, t, WHITE, layer=0)
    grid = tag_bitmap(tag_id)
    if ROTATE_TAGS_180:                         # matches how the tags are mounted in the lab
        grid = [row[::-1] for row in grid[::-1]]
    for r in range(8):
        c = 0
        while c < 8:
            if not grid[r][c]:
                c += 1
                continue
            c0 = c
            while c < 8 and grid[r][c]:
                c += 1
            run = c - c0
            cu = du + sgn * ((c0 + run / 2.0) - 4.0) * cell
            cv = dv + (4.0 - (r + 0.5)) * cell
            face.rect(sb, cu, cv, run * cell, cell, t, BLACK, layer=1)
    if frame:                                   # thin black outline around the white margin
        lw = cell * 0.45
        half = outer / 2.0
        face.rect(sb, du, dv + half, outer + lw, lw, t, BLACK, layer=1)
        face.rect(sb, du, dv - half, outer + lw, lw, t, BLACK, layer=1)
        face.rect(sb, du + half, dv, lw, outer - lw, t, BLACK, layer=1)
        face.rect(sb, du - half, dv, lw, outer - lw, t, BLACK, layer=1)


# =============================================================================
# Scene parts
# =============================================================================

def build_room(sb):
    lx = ROOM_X_MAX - ROOM_X_MIN
    ly = ROOM_Y_MAX - ROOM_Y_MIN
    cx = (ROOM_X_MAX + ROOM_X_MIN) / 2.0
    cy = (ROOM_Y_MAX + ROOM_Y_MIN) / 2.0
    h, t = WALL_HEIGHT, WALL_THICKNESS

    # concrete floor
    sb.box((cx, cy, 0.0025), (lx, ly, 0.005), CONCRETE)

    # walls
    sb.box((ROOM_X_MAX + t / 2, cy, h / 2), (t, ly + 2 * t, h), WALL_WHITE)   # back
    sb.box((cx, ROOM_Y_MAX + t / 2, h / 2), (lx, t, h), WALL_WHITE)           # left
    sb.box((cx, ROOM_Y_MIN - t / 2, h / 2), (lx, t, h), WALL_WHITE)           # right
    if ADD_CEILING:
        sb.box((cx, cy, h + 0.05), (lx + 2 * t, ly + 2 * t, 0.1), WALL_WHITE)

    if ADD_MORTAR_LINES:
        lw, d = 0.012, 0.004
        z = BLOCK_COURSE
        while z < h - 0.05:
            sb.box((ROOM_X_MAX - d / 2, cy, z), (d, ly, lw), MORTAR)
            sb.box((cx, ROOM_Y_MAX - d / 2, z), (lx, d, lw), MORTAR)
            sb.box((cx, ROOM_Y_MIN + d / 2, z), (lx, d, lw), MORTAR)
            z += BLOCK_COURSE

    # door (dark slab proud of the left wall)
    dw, dh = DOOR["width"], DOOR["height"]
    sb.box((DOOR["x_center"], ROOM_Y_MAX - 0.01, dh / 2), (dw, 0.02, dh), DOOR_GREY)

    # black crates stacked beside the door, and the stack of spare mat tiles
    (x, y), (sx, sy, sz) = CRATES["center"], CRATES["size"]
    sb.box((x, y, FRAME_TOP + sz / 2), (sx, sy, sz), BLACK)
    (x, y), (sx, sy, sz) = MAT_STACK["center"], MAT_STACK["size"]
    sb.box((x, y, FRAME_TOP + sz / 2), (sx, sy, sz), GREY)


def build_partition(sb):
    """Glass partition across the front of the room (behind the IMG_1390 camera)."""
    x0 = ROOM_X_MIN
    h = WALL_HEIGHT
    mt, md = 0.05, 0.06                  # frame member width / depth
    for yl, yr, red in PARTITION_SECTIONS:
        w = abs(yl - yr)
        yc = (yl + yr) / 2
        if red:
            sb.box((x0 - 0.01, yc, PARTITION_RED_TOP / 2), (0.03, w, PARTITION_RED_TOP), RED)
        # the glass itself is left out: QLabs basic shapes are opaque, and the real
        # glass is see-through (IMG_1393 is taken from the doorway behind it)
        for z in ((PARTITION_RED_TOP, PARTITION_TRANSOM) if red else (PARTITION_TRANSOM,)):
            sb.box((x0, yc, z), (md, w, mt), ALUMINIUM)
    ys = sorted({y for s_ in PARTITION_SECTIONS for y in s_[:2]})
    for y in ys:
        sb.box((x0, y, h / 2), (md, mt, h), ALUMINIUM)
    sb.box((x0, (ys[0] + ys[-1]) / 2, 0.02), (md, ys[-1] - ys[0], 0.04), ALUMINIUM)
    # tag boards leaning on the partition (drawn upright, just in front of it)
    for yc, size, ids in LEANING_BOARDS:
        bx = x0 + 0.05
        sb.box((bx, yc, 0.02 + size / 2), (0.012, size, size), WHITE)
        f = Face((bx + 0.006, yc, 0.02 + size / 2), 0.0, "vertical")
        tag = size * 0.345
        _tag_pyramid(sb, f, ids, tag, size * 0.225, size * 0.22, size * 0.23)


def penrose_rhombi(edge, generations):
    """P3 Penrose tiling via Robinson-triangle deflation.
    Returns list of (kind, (A, B, D, C)) with complex vertices; kind 0 = thin, 1 = thick."""
    phi = (1 + 5 ** 0.5) / 2
    R = edge * phi ** generations
    tris = []
    for i in range(10):
        B = cmath.rect(R, (2 * i - 1) * math.pi / 10)
        C = cmath.rect(R, (2 * i + 1) * math.pi / 10)
        if i % 2 == 0:
            B, C = C, B
        tris.append((0, 0j, B, C))
    for _ in range(generations):
        nxt = []
        for col, A, B, C in tris:
            if col == 0:
                P = A + (B - A) / phi
                nxt += [(0, C, P, B), (1, P, C, A)]
            else:
                Q = B + (A - B) / phi
                Rr = B + (C - B) / phi
                nxt += [(1, Rr, C, A), (1, Q, Rr, B), (0, Rr, Q, A)]
        tris = nxt
    seen = {}
    for col, A, B, C in tris:
        D = B + C - A
        key = (round(((B + C) / 2).real, 4), round(((B + C) / 2).imag, 4), col)
        if key not in seen:
            seen[key] = (col, (A, B, D, C))
    return list(seen.values())


def _inside(pt, poly):
    """Point-in-convex-polygon test (poly counter- or clockwise)."""
    sign = 0
    n = len(poly)
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        cr = (x2 - x1) * (pt[1] - y1) - (y2 - y1) * (pt[0] - x1)
        if abs(cr) < 1e-12:
            continue
        s_ = 1 if cr > 0 else -1
        if sign == 0:
            sign = s_
        elif s_ != sign:
            return False
    return True


def build_floor(sb):
    z_mat_top = MAT_THICKNESS + 0.005
    myaw = math.radians(MAT_YAW_DEG)
    to_w = cmath.rect(1, myaw)
    poly = MAT_CORNERS
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]

    def W(lx, ly):
        z = complex(lx, ly) * to_w
        return z.real, z.imag

    # white mat base over the bounding box (the excess is masked below)
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    base_color = WHITE if FLOOR_STYLE == "penrose" else GREY
    wx, wy = W(cx, cy)
    sb.box((wx, wy, 0.005 + MAT_THICKNESS / 2),
           (max(xs) - min(xs), max(ys) - min(ys), MAT_THICKNESS), base_color, yaw=myaw)

    count = 0
    if FLOOR_STYLE == "penrose":
        phi = (1 + 5 ** 0.5) / 2
        needed = max(math.hypot(x, y) for x, y in poly) + PENROSE_EDGE
        gens = 1
        while PENROSE_EDGE * phi ** gens < needed:
            gens += 1
        twist = cmath.rect(1, math.radians(9))   # small twist so the star isn't axis-aligned
        for kind, verts in penrose_rhombi(PENROSE_EDGE, gens):
            local = tuple(v * twist for v in verts)
            # keep every tile that touches the mat; the raised frame hides the overhang
            if any(_inside((v.real, v.imag), poly) for v in local):
                sb.rhombus(tuple(v * to_w for v in local), z_mat_top + 0.0015,
                           GREY if kind == 0 else BLACK, inset=PENROSE_GROUT / 2)
                count += 1

    # frame: black runner on each edge, then a concrete-coloured strip beyond it
    # (covers the part of the white base rectangle that lies outside the mat).
    n = len(poly)
    ccx = sum(xs) / n
    ccy = sum(ys) / n
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        L = math.hypot(x2 - x1, y2 - y1)
        ux, uy = (x2 - x1) / L, (y2 - y1) / L
        nx, ny = uy, -ux
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        if (mx - ccx) * nx + (my - ccy) * ny < 0:   # make the normal point outwards
            nx, ny = -nx, -ny
        edge_yaw = myaw + math.atan2(uy, ux)
        w = RUNNER_WIDTHS[i]
        w_prev, w_next = RUNNER_WIDTHS[i - 1], RUNNER_WIDTHS[(i + 1) % n]
        # black runner reaches exactly to the neighbouring runners' outer edges
        layers = [(0.0, w, BLACK, FRAME_TOP, w_prev, w_next),
                  (w, MASK_WIDTH, CONCRETE, FRAME_TOP - 0.001,
                   MASK_WIDTH + w_prev, MASK_WIDTH + w_next)]
        for off, width, color, ztop, e_prev, e_next in layers:
            if width <= 0:
                continue
            extra = e_prev + e_next
            shift = (e_next - e_prev) / 2.0
            px = mx + nx * (off + width / 2) + ux * shift
            py = my + ny * (off + width / 2) + uy * shift
            wx, wy = W(px, py)
            sb.box((wx, wy, ztop / 2), (L + extra, width, ztop), color, yaw=edge_yaw)
    return count


def _tag_pyramid(sb, f, ids, tag, off_u, off_top, off_bot):
    t_top, t_bl, t_br = ids
    draw_apriltag(sb, f, 0.0, off_top, t_top, tag)
    draw_apriltag(sb, f, -off_u, -off_bot, t_bl, tag)
    draw_apriltag(sb, f, off_u, -off_bot, t_br, tag)


def build_tag_cube(sb, center, yaw_deg, tags, panels=None, top_yaw_deg=0.0):
    """AprilTag target, either a closed white cube (tags on 4 sides + top) or an
    open arch (two side panels + top panel, tags inside and out, black base plate)."""
    L = CUBE_SIZE
    yaw = math.radians(yaw_deg)
    z0 = MAT_THICKNESS + 0.005
    cx, cy = center
    cyw, syw = math.cos(yaw), math.sin(yaw)

    def W(lx, ly):
        return (cx + lx * cyw - ly * syw, cy + lx * syw + ly * cyw)

    tag = L * 0.30                              # black code width (fitted to close-up photos)
    off_u, off_top, off_bot = L * 0.225, L * 0.22, L * 0.23

    if panels:
        T = 0.008                               # panel thickness
        ang = {"+x": 0.0, "+y": math.pi / 2, "-x": math.pi, "-y": -math.pi / 2}
        for side in panels:
            a_out = yaw + ang[side]
            nx, ny = math.cos(a_out), math.sin(a_out)
            sb.box((cx + nx * (L / 2 - T / 2), cy + ny * (L / 2 - T / 2), z0 + L / 2),
                   (T, L, L), WHITE, yaw=a_out)
            f_out = Face((cx + nx * L / 2, cy + ny * L / 2, z0 + L / 2), a_out, "vertical")
            f_in = Face((cx + nx * (L / 2 - T), cy + ny * (L / 2 - T), z0 + L / 2),
                        a_out + math.pi, "vertical")
            _tag_pyramid(sb, f_out, tags[side], tag, off_u, off_top, off_bot)
            if side + "_in" in tags:
                _tag_pyramid(sb, f_in, tags[side + "_in"], tag, off_u, off_top, off_bot)
            f_out.rect(sb, 0.0, L / 2 - 0.02, L, 0.04, 0.003, BLACK, layer=1)
        # top panel with black tape along the edges that have a wall under them
        sb.box((cx, cy, z0 + L - T / 2), (L, L, T), WHITE, yaw=yaw)
        top = Face((cx, cy, z0 + L), yaw, "top")
        top_tags = Face((cx, cy, z0 + L), yaw + math.radians(top_yaw_deg), "top")
        _tag_pyramid(sb, top_tags, tags["top"], tag, off_u, off_top, off_bot)
        for side, (du, dv, w, h) in {"+x": (L / 2 - 0.02, 0.0, 0.04, L), "-x": (-L / 2 + 0.02, 0.0, 0.04, L),
                                     "+y": (0.0, L / 2 - 0.02, L, 0.04), "-y": (0.0, -L / 2 + 0.02, L, 0.04)}.items():
            if side in panels:
                top.rect(sb, du, dv, w, h, 0.003, BLACK, layer=1)
        # black base plate, white cross lines, red centre mark
        base = Face((cx, cy, z0 + 0.02), yaw, "top")
        sb.box((cx, cy, z0 + 0.01), (L - 0.02, L - 0.02, 0.02), BLACK, yaw=yaw)
        base.rect(sb, 0.0, 0.0, L - 0.02, 0.012, 0.002, WHITE, layer=1)
        base.rect(sb, 0.0, 0.0, 0.012, L - 0.02, 0.002, WHITE, layer=1)
        base.rect(sb, 0.0, 0.0, 0.025, 0.025, 0.002, [0.8, 0.05, 0.05], layer=2)
        return

    sb.box((cx, cy, z0 + L / 2), (L, L, L), WHITE, yaw=yaw)
    faces = []
    for k, name in enumerate(["+x", "+y", "-x", "-y"]):
        a = yaw + k * math.pi / 2
        c = (cx + math.cos(a) * L / 2, cy + math.sin(a) * L / 2, z0 + L / 2)
        faces.append((name, Face(c, a, "vertical")))
    faces.append(("top", Face((cx, cy, z0 + L), yaw, "top")))
    for name, f in faces:
        # pyramid of three tags: one on top, two below (as in the photos)
        _tag_pyramid(sb, f, tags[name], tag, off_u, off_top, off_bot)
        if f.kind == "vertical":
            # black tape along the top edge of each side
            f.rect(sb, 0.0, L / 2 - 0.02, L, 0.04, 0.003, BLACK, layer=1)


def build_stand(sb, base, height, board, tag_id, yaw_deg):
    x, y = base
    z0 = FRAME_TOP                                                        # sits on the runner
    sb.cylinder((x, y, z0 + 0.01), 0.45, 0.02, STAND_BLACK)               # round base plate
    sb.cylinder((x, y, z0 + 0.02 + height / 2), 0.028, height, STAND_BLACK)   # pole
    sb.cylinder((x, y, z0 + 0.02 + height * 0.55), 0.045, 0.06, STAND_BLACK)  # clamp
    yaw = math.radians(yaw_deg)
    zc = z0 + 0.02 + height + board / 2
    # white board, then tag on its front face
    sb.box((x, y, zc), (0.012, board, board), WHITE, yaw=yaw)
    front = Face((x + math.cos(yaw) * 0.006, y + math.sin(yaw) * 0.006, zc), yaw, "vertical")
    draw_apriltag(sb, front, 0.0, 0.0, tag_id, board * 0.80, frame=False)
    sb.box((x, y, zc - board / 2 - 0.04), (0.03, 0.03, 0.08), STAND_BLACK)  # mount


def build_wall_tags(sb):
    for wall, pos, height, size, tag_id in WALL_TAGS:
        if wall == "back":
            f = Face((ROOM_X_MAX, pos, height), math.pi, "vertical")
        elif wall == "front":
            f = Face((ROOM_X_MIN, pos, height), 0.0, "vertical")
        elif wall == "left":
            f = Face((pos, ROOM_Y_MAX, height), -math.pi / 2, "vertical")
        else:
            f = Face((pos, ROOM_Y_MIN, height), math.pi / 2, "vertical")
        draw_apriltag(sb, f, 0.0, 0.0, tag_id, size, frame=False, backing=True)


MOVABLE_ID_BASE = 20000                 # basic-shape actor numbers used for the two stands


def build_movables(sb, layout):
    """Drone stand and tag box at the poses given by a layout."""
    for key, cfg in (("near", NEAR_CUBE), ("far", FAR_CUBE)):
        pose = layout.get(key)
        if pose is None:
            continue
        build_tag_cube(sb, pose[:2], pose[2], cfg["tags"], cfg.get("panels"),
                       cfg.get("top_yaw_deg", 0.0))


def build_stands(qlabs, layout=None):
    """Build the drone stand and the tag box with their own actor numbers, so
    drl_photo_twin.py can remove and re-place them."""
    layout = layout or DEFAULT_LAYOUT
    sb = SceneBuilder(qlabs)
    sb._shape_id = MOVABLE_ID_BASE
    build_movables(sb, layout)
    sb.finish()
    return sb


DEFAULT_LAYOUT = dict(near=(NEAR_CUBE["center"][0], NEAR_CUBE["center"][1], NEAR_CUBE["yaw_deg"]),
                      far=(FAR_CUBE["center"][0], FAR_CUBE["center"][1], FAR_CUBE["yaw_deg"]))


def build_static_scene(sb, layout=None):
    """Room, floor, partition, fixed tag stands and wall tags. With a layout (dry
    run / preview only) the two movable stands are added to the same builder."""
    t0 = time.time()
    print("Room ...");           build_room(sb)
    print("Floor mat ...");      n = build_floor(sb)
    print(f"  {n} Penrose rhombi")
    print("Front partition and leaning boards ...")
    build_partition(sb)
    print("Tag stands ...")
    for s in STANDS:
        build_stand(sb, s["base"], s["height"], s["board"], s["tag_id"], s["yaw_deg"])
    print("Wall tags ...");      build_wall_tags(sb)
    if layout is not None:
        build_movables(sb, layout)
    sb.finish()
    shapes = sum(1 for k, _ in sb.records if k in ("box", "cyl"))
    splines = sum(1 for k, _ in sb.records if k in ("rhombus", "taper"))
    print(f"  {shapes} basic shapes, {splines} spline lines ({time.time() - t0:.1f} s)")


def spawn_qbot(qlabs, x, y, yaw_deg, actor_number=0):
    from qvl.qbot_platform import QLabsQBotPlatform
    qbot = QLabsQBotPlatform(qlabs, True)
    qbot.spawn_id_degrees(actorNumber=actor_number, location=[x, y, MAT_THICKNESS + 0.015],
                          rotation=[0, 0, yaw_deg], scale=[1, 1, 1],
                          configuration=QBOT_CONFIGURATION, waitForConfirmation=True)
    return qbot


def spawn_qdrone(qlabs, x, y, z, yaw_deg, actor_number=0):
    from qvl.qdrone2 import QLabsQDrone2
    drone = QLabsQDrone2(qlabs, True)
    drone.spawn_id_degrees(actorNumber=actor_number, location=[x, y, z],
                           rotation=[0, 0, yaw_deg], scale=[1, 1, 1],
                           configuration=0, waitForConfirmation=True)
    return drone


def place_camera(qlabs, view, actor_number=0):
    from qvl.free_camera import QLabsFreeCamera
    cam = QLabsFreeCamera(qlabs)
    cam.spawn_id_degrees(actorNumber=actor_number, location=list(view["location"]),
                         rotation=list(view["rotation"]))
    cam.set_camera_properties(fieldOfView=view["fov"], depthOfField=False,
                              aperture=2.3, focusDistance=0.6)
    return cam


def connect(host="localhost"):
    """Stop any running real-time models and open the QLabs connection."""
    from qvl.qlabs import QuanserInteractiveLabs
    from qvl.real_time import QLabsRealTime
    QLabsRealTime().terminate_all_real_time_models()
    qlabs = QuanserInteractiveLabs()
    print("Connecting to QLabs ...")
    try:
        if not qlabs.open(host):
            print("Unable to connect to QLabs"); return None
    except Exception:
        print("Unable to connect to QLabs"); return None
    print("Connected")
    return qlabs


def build_environment(qlabs):
    """Clear QLabs and build the room plus both stands (no robots)."""
    qlabs.destroy_all_spawned_actors()
    build_static_scene(SceneBuilder(qlabs))
    print("Drone stand and tag box ...")
    build_stands(qlabs)


def _floats(text, n, name):
    vals = [float(v) for v in text.split(",")]
    if len(vals) != n:
        raise SystemExit(f"--{name} needs {n} comma-separated numbers")
    return vals


def _join_negative_values(argv, options):
    """argparse reads a value such as -1,1,0.05,0 as a new option. Turn
    "--qdrone -1,1,0.05,0" into "--qdrone=-1,1,0.05,0" so negatives work."""
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a in options and i + 1 < len(argv) and argv[i + 1][:1] == "-" \
                and argv[i + 1][1:2].replace(".", "").isdigit():
            out.append(f"{a}={argv[i + 1]}")
            i += 2
            continue
        out.append(a)
        i += 1
    return out


def main():
    ap = argparse.ArgumentParser(description="Build the Drone Research Lab in QLabs.")
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--qbot", default=None, help="QBot start as x,y,yaw_deg (default QBOT_START)")
    ap.add_argument("--qdrone", default=None,
                    help="QDrone 2 start as x,y,z,yaw_deg (default QDRONE_START)")
    ap.add_argument("--no-qbot", action="store_true", help="do not spawn the QBot")
    ap.add_argument("--no-qdrone", action="store_true", help="do not spawn the QDrone 2")
    ap.add_argument("--dry-run", action="store_true", help="do not connect; just count actors")
    args = ap.parse_args(_join_negative_values(sys.argv[1:], ("--qbot", "--qdrone")))

    if args.dry_run:
        build_static_scene(SceneBuilder(None), DEFAULT_LAYOUT)
        return

    qlabs = connect(args.host)
    if qlabs is None:
        return
    build_environment(qlabs)

    if not args.no_qbot:
        x, y, yaw = _floats(args.qbot, 3, "qbot") if args.qbot else \
            (*QBOT_START["location"], QBOT_START["yaw_deg"])
        print(f"QBot Platform at ({x:.2f}, {y:.2f}), heading {yaw:.1f} deg")
        spawn_qbot(qlabs, x, y, yaw)
    if not args.no_qdrone:
        x, y, z, yaw = _floats(args.qdrone, 4, "qdrone") if args.qdrone else \
            (*QDRONE_START["location"], QDRONE_START["yaw_deg"])
        print(f"QDrone 2 at ({x:.2f}, {y:.2f}, {z:.2f}), heading {yaw:.1f} deg")
        spawn_qdrone(qlabs, x, y, z, yaw)

    place_camera(qlabs, OVERVIEW_CAMERA, actor_number=0).possess()
    qlabs.close()
    print("Done - environment ready.")


if __name__ == "__main__":
    main()
