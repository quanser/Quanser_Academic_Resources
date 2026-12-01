"""Philadelphia landmarks built from QLabs basic shapes.

OSM has these as footprints only, most with no height (One and Two Liberty
Place and Comcast Center all came back at the 8 m default), so each one is
built by hand at its OSM position and grid angle from published heights:

  City Hall           167 m to the top of William Penn's hat
  One Liberty Place   288 m, stepped gables and a spire
  Two Liberty Place   258 m, the same design a size down
  Comcast Center      297 m, a glass obelisk

Everything is approximate. The aim is that the silhouettes read correctly
from street level, not that the details survive a close look.

Each builder works in the landmark's own frame: u along the street grid
(roughly east), v across it (roughly north), z up from the ground.
"""

import math

from qvl.basic_shape import QLabsBasicShape

import philly_site  # noqa: F401  (puts ../Cities and ../Concept on the path)
from city_roads import GROUND_Z

# Center City's grid runs about 9 degrees anticlockwise of true east-west.
GRID_YAW = -9.3

CUBE, CYLINDER, SPHERE, CONE = (QLabsBasicShape.SHAPE_CUBE, QLabsBasicShape.SHAPE_CYLINDER,
                                QLabsBasicShape.SHAPE_SPHERE, QLabsBasicShape.SHAPE_CONE)

# City Hall: marble and granite below, the cast iron above painted to match
MARBLE = [0.80, 0.77, 0.70]
MARBLE_SHADE = [0.70, 0.67, 0.60]
SLATE = [0.42, 0.44, 0.45]
WINDOW = [0.16, 0.17, 0.19]
CLOCK_FACE = [0.95, 0.95, 0.90]
CLOCK_RIM = [0.12, 0.12, 0.12]
BRONZE = [0.30, 0.25, 0.17]
# the towers
LIBERTY_GLASS = [0.36, 0.46, 0.58]
LIBERTY_TRIM = [0.75, 0.78, 0.80]
COMCAST_GLASS = [0.55, 0.65, 0.74]

# OSM names of the footprints these replace
REPLACES = {"Philadelphia City Hall", "One Liberty Place", "Two Liberty Place", "Comcast Center"}


def linear(colour):
    """QLabs takes material colours as linear values, so an sRGB colour
    picked by eye comes out far paler unless it is converted first."""
    return [c ** 2.2 for c in colour]


class Shapes:
    """Spawns basic shapes without waiting for each reply.

    Waiting on every spawn and every material call is two round trips per
    shape, and the facades here run to thousands of shapes. Spawning by
    actor number lets the material call follow at once; the replies are
    read and dropped every so often so they never back up. Numbers start
    well above the ones QLabs hands out to campus_scene's own spawns."""

    def __init__(self, qlabs, first_id=1_000_000):
        self.qlabs = qlabs
        self.shape = QLabsBasicShape(qlabs)
        self.next_id = first_id
        self.count = 0

    def add(self, location, rotation, scale, colour, shape=CUBE, roughness=0.5):
        self.shape.spawn_id_degrees(actorNumber=self.next_id, location=location,
                                    rotation=rotation, scale=scale, configuration=shape,
                                    waitForConfirmation=False)
        self.shape.set_material_properties(color=linear(colour), roughness=roughness,
                                           metallic=False, waitForConfirmation=False)
        self.next_id += 1
        self.count += 1
        if self.count % 50 == 0:
            self.qlabs.flush_receive()

    def finish(self):
        """Waits until QLabs has caught up with everything sent."""
        self.qlabs.flush_receive()
        self.shape.ping()
        self.qlabs.flush_receive()


class Frame:
    """Spawns shapes in a landmark's own frame."""

    def __init__(self, shapes, x, y, yaw=GRID_YAW):
        self.shapes = shapes
        self.x, self.y, self.yaw = x, y, yaw
        self._c, self._s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))

    def world(self, u, v):
        return self.x + u * self._c - v * self._s, self.y + u * self._s + v * self._c

    def add(self, u, v, z0, size_u, size_v, height, colour, shape=CUBE,
            roll=0.0, pitch=0.0, yaw=0.0, roughness=0.5, centred=False):
        """A shape whose base is at height z0 (or whose centre is, if
        `centred`), sized in metres along u, v and z."""
        x, y = self.world(u, v)
        z = GROUND_Z + z0 + (0 if centred else height / 2)
        self.shapes.add([x, y, z], [roll, pitch, self.yaw + yaw], [size_u, size_v, height],
                        colour, shape=shape, roughness=roughness)

    def gable(self, u, v, z_top, length, span, colour, yaw=0.0, roughness=0.5):
        """A triangular gable, ridge along u (rotated by `yaw`), `span` wide
        at its base and span/2 high: a cube turned 45 degrees about its
        length and sunk to the ridge's base, so only the top half shows."""
        side = span / math.sqrt(2)
        self.add(u, v, z_top, length, side, side, colour, roll=45, yaw=yaw,
                 roughness=roughness, centred=True)


def windows(f, u, v, normal_u, normal_v, width, z0, z1, storey=5.0, bay=4.2,
            size=(1.8, 3.0)):
    """Rows of dark window recesses on a face centred at (u, v) facing
    (normal_u, normal_v), `width` across, from z0 to z1. Each is a box half
    sunk into the wall so it reads as a recess from any angle."""
    n = int(width / bay)
    if n < 1:
        return
    along_u, along_v = -normal_v, normal_u
    yaw = 0 if normal_u == 0 else 90
    w, h = size
    z = z0 + (storey - h) / 2
    while z + h <= z1:
        for k in range(n):
            t = -width / 2 + (k + 0.5) * width / n
            f.add(u + along_u * t, v + along_v * t, z,
                  w if yaw == 0 else 0.5, 0.5 if yaw == 0 else w, h, WINDOW, roughness=0.2)
        z += storey


def build_city_hall(shapes, x, y, size_u=135.0, size_v=142.0):
    """City Hall: a hollow square of seven-storey wings with mansard
    pavilions at the corners and the middle of each side, and the tower
    rising from the north wing to William Penn."""
    f = Frame(shapes, x, y)
    hu, hv = size_u / 2, size_v / 2
    wing = 36.0            # depth of each wing around the courtyard
    corner = 24.0          # corner pavilions
    cornice = 34.0

    # wings
    f.add(0, hv - wing / 2, 0, size_u, wing, cornice, MARBLE)
    f.add(0, -hv + wing / 2, 0, size_u, wing, cornice, MARBLE)
    f.add(hu - wing / 2, 0, 0, wing, size_v - 2 * wing, cornice, MARBLE)
    f.add(-hu + wing / 2, 0, 0, wing, size_v - 2 * wing, cornice, MARBLE)
    # a darker plinth band and a cornice ledge so the walls are not flat slabs
    for su, sv, u, v in ((size_u + 1.0, 1.0, 0, hv), (size_u + 1.0, 1.0, 0, -hv),
                         (1.0, size_v + 1.0, hu, 0), (1.0, size_v + 1.0, -hu, 0)):
        f.add(u, v, 0, su, sv, 6.0, MARBLE_SHADE)
        f.add(u, v, cornice - 1.2, su + 0.6, sv + 0.6, 1.2, MARBLE_SHADE)
    # a low slate roof over each wing
    f.add(0, hv - wing / 2, cornice, size_u - 4, wing - 8, 4.0, SLATE)
    f.add(0, -hv + wing / 2, cornice, size_u - 4, wing - 8, 4.0, SLATE)
    f.add(hu - wing / 2, 0, cornice, wing - 8, size_v - 2 * wing, 4.0, SLATE)
    f.add(-hu + wing / 2, 0, cornice, wing - 8, size_v - 2 * wing, 4.0, SLATE)

    # windows along the outer walls, storeys of 5 m above a 6 m base
    for sign in (1, -1):
        windows(f, 0, sign * hv, 0, sign, size_u - 2 * corner, 6.0, cornice - 2)
        windows(f, sign * hu, 0, sign, 0, size_v - 2 * corner, 6.0, cornice - 2)

    def pavilion(u, v, width_u, width_v, top, roof):
        f.add(u, v, 0, width_u, width_v, top, MARBLE)
        # windows on its outward faces (the inward ones are inside the wings)
        for nu, nv in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            if (nu and nu * u > 0) or (nv and nv * v > 0):
                face = width_u if nv else width_v
                windows(f, u + nu * width_u / 2, v + nv * width_v / 2, nu, nv,
                        face - 6, 6.0, top - 3, bay=5.0, size=(2.0, 3.4))
        f.add(u, v, top - 1.5, width_u + 1.0, width_v + 1.0, 1.5, MARBLE_SHADE)
        # mansard: a steep slate block, then a flat cap
        f.add(u, v, top, width_u - 2, width_v - 2, roof, SLATE)
        f.add(u, v, top + roof, width_u - 6, width_v - 6, 1.0, SLATE)

    # corner pavilions stand a metre proud of the walls
    for su in (1, -1):
        for sv in (1, -1):
            pavilion(su * (hu - corner / 2 + 1), sv * (hv - corner / 2 + 1),
                     corner, corner, 40.0, 9.0)
    # centre pavilions over the four portals; the north one is under the tower
    mid = 32.0
    pavilion(0, -hv + wing / 2 - 1, mid, wing + 4, 44.0, 10.0)
    pavilion(hu - wing / 2 + 1, 0, wing + 4, mid, 44.0, 10.0)
    pavilion(-hu + wing / 2 - 1, 0, wing + 4, mid, 44.0, 10.0)

    # --- the tower, over the north portal ---
    tv = hv - wing / 2 + 1
    f.add(0, tv, 0, 30, wing + 4, 50.0, MARBLE)                # base, flush with the wing
    f.add(0, tv, 50, 27, 27, 45.0, MARBLE)                     # shaft
    f.add(0, tv, 50, 28, 28, 1.5, MARBLE_SHADE)
    for nu, nv in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        windows(f, nu * 13.5, tv + nv * 13.5, nu, nv, 14, 54, 94, storey=8.0, bay=4.6,
                size=(1.6, 5.0))
    for su in (1, -1):                                         # corner piers to 100 m
        for sv in (1, -1):
            f.add(su * 12.5, tv + sv * 12.5, 50, 4.5, 4.5, 50.0, MARBLE_SHADE)
            f.add(su * 12.5, tv + sv * 12.5, 100, 4.0, 4.0, 5.0, MARBLE, shape=CONE)
    f.add(0, tv, 95, 29, 29, 2.5, MARBLE_SHADE)                # cornice at the top of the stone
    # clock stage, the cast iron begins
    f.add(0, tv, 97.5, 22, 22, 18.0, MARBLE)
    for su, sv, yaw in ((0, 1, 90), (0, -1, 90), (1, 0, 0), (-1, 0, 0)):
        f.add(su * 11.3, tv + sv * 11.3, 107.0, 8.4, 8.4, 0.5, CLOCK_RIM, shape=CYLINDER,
              pitch=90, yaw=yaw, centred=True)
        f.add(su * 11.6, tv + sv * 11.6, 107.0, 7.6, 7.6, 0.5, CLOCK_FACE, shape=CYLINDER,
              pitch=90, yaw=yaw, centred=True, roughness=0.3)
    f.add(0, tv, 115.5, 24, 24, 2.0, MARBLE_SHADE)             # ledge over the clocks
    for su in (1, -1):                                         # corner urns on the ledge
        for sv in (1, -1):
            f.add(su * 10.5, tv + sv * 10.5, 117.5, 2.2, 2.2, 3.5, MARBLE_SHADE, shape=CYLINDER)
    # colonnaded drum, then the dome
    f.add(0, tv, 117.5, 17, 17, 12.0, MARBLE, shape=CYLINDER)
    for k in range(12):
        a = 2 * math.pi * k / 12
        f.add(8.6 * math.cos(a), tv + 8.6 * math.sin(a), 117.5, 1.2, 1.2, 12.0,
              MARBLE_SHADE, shape=CYLINDER)
    f.add(0, tv, 129.5, 19, 19, 1.5, MARBLE_SHADE, shape=CYLINDER)
    f.add(0, tv, 131.0, 16, 16, 26.0, MARBLE, shape=SPHERE, centred=True)   # dome, top at 144
    # lantern and plinth
    f.add(0, tv, 141.0, 5.5, 5.5, 8.0, MARBLE, shape=CYLINDER)
    f.add(0, tv, 149.0, 6.5, 6.5, 1.0, MARBLE_SHADE, shape=CYLINDER)
    f.add(0, tv, 150.0, 4.5, 4.5, 3.0, MARBLE, shape=SPHERE, centred=True)
    f.add(0, tv, 151.0, 3.0, 3.0, 4.6, MARBLE, shape=CYLINDER)

    build_penn(f, 0, tv, 155.6)


def build_penn(f, u, v, z0):
    """William Penn, 11 m of bronze facing north-east, his right hand
    stretched out over the city. A coat flaring to the ground, a body,
    shoulders, head and the broad-brimmed hat."""
    face = 45.0            # north-east, in the grid frame
    c, s = math.cos(math.radians(face)), math.sin(math.radians(face))
    f.add(u, v, z0, 3.6, 3.6, 6.5, BRONZE, shape=CONE, yaw=face)            # coat skirt
    f.add(u, v, z0 + 3.0, 2.0, 1.6, 5.0, BRONZE, shape=CYLINDER, yaw=face)  # torso
    f.add(u, v, z0 + 7.6, 1.2, 3.0, 1.0, BRONZE, yaw=face)                  # shoulders
    f.add(u, v, z0 + 8.8, 1.5, 1.5, 1.8, BRONZE, shape=SPHERE, centred=True)  # head
    f.add(u, v, z0 + 9.7, 2.9, 2.9, 0.25, BRONZE, shape=CYLINDER)           # brim
    f.add(u, v, z0 + 9.8, 1.5, 1.5, 1.2, BRONZE, shape=CYLINDER)            # crown
    # right arm, out and slightly down toward the treaty site
    reach = 1.6
    side_u, side_v = s * 1.3, -c * 1.3   # his right shoulder
    f.add(u + side_u + c * reach, v + side_v + s * reach, z0 + 7.4, 0.5, 0.5, 3.0,
          BRONZE, shape=CYLINDER, pitch=90 - 15, yaw=face, centred=True)


def build_liberty(shapes, x, y, size_u, size_v, height, shaft_top, tiers=3):
    """One or Two Liberty Place: a glass shaft with notched corners, stepped
    tiers crowned with gables on all four faces, and a spire."""
    f = Frame(shapes, x, y)
    notch = 0.18 * min(size_u, size_v)
    spire_base = shaft_top + (height - shaft_top) * 0.42

    def cross(z0, su, sv, h, colour, roughness=0.3):
        f.add(0, 0, z0, su, sv - 2 * notch * (sv / size_v), h, colour, roughness=roughness)
        f.add(0, 0, z0, su - 2 * notch * (su / size_u), sv, h, colour, roughness=roughness)

    cross(0, size_u, size_v, shaft_top, LIBERTY_GLASS)
    # silver mullion strips up the middle of each face
    for u, v, su, sv in ((size_u / 2, 0, 0.6, 3.0), (-size_u / 2, 0, 0.6, 3.0),
                         (0, size_v / 2, 3.0, 0.6), (0, -size_v / 2, 3.0, 0.6)):
        f.add(u, v, 6, su, sv, shaft_top - 6, LIBERTY_TRIM, roughness=0.3)
    f.add(0, 0, 0, size_u + 1.5, size_v + 1.5, 8.0, LIBERTY_TRIM)    # lobby band

    z = shaft_top
    step = (spire_base - shaft_top) / tiers
    for k in range(tiers + 1):
        scale = 1.0 - 0.2 * k
        su, sv = size_u * scale, size_v * scale
        if k > 0:
            cross(z, su, sv, step, LIBERTY_GLASS)
            z += step
        # the gables: one ridge each way, so every face has its pediment
        f.gable(0, 0, z, su - 2 * notch * scale, sv * 0.75, LIBERTY_TRIM, roughness=0.3)
        f.gable(0, 0, z, sv - 2 * notch * scale, su * 0.75, LIBERTY_TRIM, yaw=90, roughness=0.3)
    # the spire, from inside the top gables
    base = 0.32 * min(size_u, size_v)
    f.add(0, 0, z, base, base, height - z, LIBERTY_TRIM, shape=CONE, roughness=0.25)


def build_comcast(shapes, x, y, size_u=54.0, size_v=38.0, height=297.0):
    """Comcast Center: a pale glass obelisk with a gently tapered top, on a
    glass winter-garden podium."""
    f = Frame(shapes, x, y)
    body = height - 42.0
    f.add(0, 0, 0, size_u, size_v, body, COMCAST_GLASS, roughness=0.2)
    f.add(-size_u / 2 + 0.3, 0, 0, 0.8, size_v + 0.4, body, LIBERTY_TRIM)   # corner edges
    f.add(size_u / 2 - 0.3, 0, 0, 0.8, size_v + 0.4, body, LIBERTY_TRIM)
    z = body
    for k, frac in enumerate((0.92, 0.82, 0.70)):
        h = 14.0
        f.add(0, 0, z, size_u * frac, size_v * frac, h, COMCAST_GLASS, roughness=0.2)
        z += h
    # winter garden on the south side
    f.add(0, -size_v / 2 - 9, 0, size_u * 0.8, 18, 25, COMCAST_GLASS, roughness=0.15)


def build_all(shapes, buildings_by_name):
    """Builds every landmark, at its OSM footprint when there is one."""
    def at(name, fallback):
        b = buildings_by_name.get(name)
        return (b["x"], b["y"]) if b else fallback

    before = shapes.count
    build_city_hall(shapes, *at("Philadelphia City Hall", (4.02, 2.54)))
    build_liberty(shapes, *at("One Liberty Place", (-384.0, 20.7)),
                  size_u=46, size_v=46, height=288, shaft_top=215)
    build_liberty(shapes, *at("Two Liberty Place", (-325.4, -77.75)),
                  size_u=38, size_v=42, height=258, shaft_top=192)
    build_comcast(shapes, *at("Comcast Center", (-426.4, 257.9)))
    shapes.finish()
    return shapes.count - before
