"""Cell layout for the warehouse manufacturing scene.

Every position used by the scene builder and the production loop lives here,
so the cell can be rearranged without touching the logic. All values are in
metres / degrees, in the QLabs world frame of the Warehouse open world.

Top view (x to the right, y up):

        y=2.0  <---------------- return lane -------------------  (5.3, 2.0)
               STAGING (-0.9, 2.0)                                      ^
                  |                                                     |
        y=1.0  DOCK [QBot] ---- approach ---- PUT-AWAY DOCK [QBot] ---> (5.3, 1.0)
                  [QArm B] [QC]                [QArm C]
               |                    [ rack ]  [stepped rack]  [ rack ]
        y=0.0  tube -> gantry -> reject pick -> end stop
                         [QArm A] [scrap]
               [operator desk]

Values marked TUNE are estimates that have not been checked in QLabs yet.
"""

import math

# Shift the whole cell if it collides with fixed warehouse geometry.
CELL_OFFSET = [0.0, 0.0]


def p(x, y, z=0.0):
    """World point with the cell offset applied."""
    return [x + CELL_OFFSET[0], y + CELL_OFFSET[1], z]


# ---------------------------------------------------------------- conveyor
# Straight conveyors extend along their local +x from the spawn point, and a
# positive speed moves parts back toward the spawn point (from the Southampton
# virtual factory). The spawn point therefore sits at the downstream end and
# the conveyor is yawed 180 so parts flow toward world +x.
CONVEYOR_Z = 0.30              # conveyor actor origin height (sits on its stand)
BELT_TOP_Z = 0.40              # top surface of the belt (parts rest at 0.429 in QLabs)
LINE_Y = 0.0
LINE_START_X = -2.0
LINE_END_X = 0.0
CONVEYOR_LENGTH = LINE_END_X - LINE_START_X
CONVEYOR_CONFIG = round((CONVEYOR_LENGTH - 0.5) / 0.25)   # 0 -> 0.5 m, +0.25 m per step
CONVEYOR_ORIGIN = p(LINE_END_X, LINE_Y, CONVEYOR_Z)
CONVEYOR_YAW = 180
BELT_SPEED = 0.1

# ---------------------------------------------------------------- parts
# Parts are widgets: conveyors only carry widgets (basic shapes sit still on a
# running belt). Widgets cannot be addressed after spawning, so each one
# carries "id:defect" in its properties string for the beam sensors to read.
PART_SIZE = 0.05               # cylinders, same size the QArm gripper handled in the Southampton demo
PART_MASS = 0.05
PART_GOOD_COLOR = [0.10, 0.35, 0.85]
PART_DEFECT_COLOR = [0.85, 0.25, 0.10]
DEFECT_RATE = 0.25
DISPENSE_INTERVAL = 3.5        # seconds of belt running time between parts

# ---------------------------------------------------------------- dispenser
DISPENSER_X = -1.85
DISPENSER_TUBE_TOP = p(DISPENSER_X, LINE_Y, 2.6)
DISPENSER_TUBE_HEIGHT = 2.0    # tube hangs down from its spawn point
DISPENSE_POINT = p(DISPENSER_X, LINE_Y, BELT_TOP_Z + 0.22)

# ---------------------------------------------------------------- inspection
GANTRY_X = -1.5
GANTRY_HEIGHT = 0.95
GANTRY_SPAN = 0.7

# Beam sensors sit beside the belt and shoot across it, as in the Southampton
# layout (sensor at y=+0.3, yaw -90, 0.5 m beam).
BEAM_Z = BELT_TOP_Z + 0.05     # at +0.03 the beam passes under widgets
BEAM_LENGTH = 0.5
PROBE_PARK = p(0.0, 0.0, -1.0)  # hidden probe beam rests here between scans
INSPECT_BEAM = {"location": p(GANTRY_X, LINE_Y + 0.3, BEAM_Z), "yaw": -90}

# ---------------------------------------------------------------- arms
# The QArm IK frame is rotated +90 deg from the actor's yaw: at yaw 0 the arm
# reaches toward world +y. Derived from the Southampton pick points
# (arm at y=-0.5 picks the belt at IK x=0.53).
ARM_FRAME_YAW_OFFSET = 90
ARM_PEDESTAL_HEIGHT = 0.30
GRIPPER_OPEN = 0.1             # pal clamps the gripper command to 0.1..0.9
GRIPPER_CLOSED = 0.85
APPROACH_HEIGHT = 0.22         # hover above pick/place points; from 0.12 the open gripper
                               # sweeps in at an angle and knocks the part aside (measured)

# Where the fingers actually close relative to the IK point, measured with
# calibrate_arm.py: a part is gripped when the IK target is 0.01-0.04 m beyond
# it (radially), -0.02..+0.01 m to the side and at or above its centre. The
# Southampton pick point (0.53 for a belt 0.50 away, y -0.025) has the same bias.
GRIP_RADIAL_OFFSET = 0.025
GRIP_LATERAL_OFFSET = -0.005
GRIP_Z_OFFSET = 0.01
PLACE_RELEASE_HEIGHT = 0.02    # let go this far above the surface instead of pressing into it

REJECT_X = -1.0
REJECT_BEAM = {"location": p(REJECT_X, LINE_Y + 0.3, BEAM_Z), "yaw": -90}
ARM_REJECT = {
    "location": p(REJECT_X, LINE_Y - 0.5, ARM_PEDESTAL_HEIGHT),
    "yaw": 0,
    "home": [0.30, 0.0, 0.35],          # IK frame
}

# Shredders delete widgets that fall in, which keeps the part count bounded.
# At scale 1 a shredder is 0.21 m square and 0.21 m tall, origin at the bottom
# centre (measured in QLabs). Scale must be uniform.
SHREDDER_SIZE = 0.21
SHREDDER_RED, SHREDDER_GREEN, SHREDDER_BLUE, SHREDDER_WHITE = 0, 1, 2, 3
SCRAP_SHREDDER = {"location": p(REJECT_X + 0.35, LINE_Y - 0.5, 0.0), "scale": 1.5, "color": SHREDDER_RED}


def drop_point(shredder):
    """Where an arm releases a part over a shredder."""
    loc = shredder["location"]
    return [loc[0], loc[1], SHREDDER_SIZE * shredder["scale"] + 0.12]


# The open gripper spreads ~0.08 m either side of the part (across the arm's
# reach), so the load pick sits well clear of the end stop.
LOAD_X = LINE_END_X - 0.15
LOAD_PICK_X = LOAD_X - 0.02
END_STOP_X = LINE_END_X + 0.01
LOAD_BEAM = {"location": p(LOAD_X, LINE_Y - 0.3, BEAM_Z), "yaw": 90}
ARM_LOAD = {
    "location": p(LOAD_PICK_X, LINE_Y + 0.5, ARM_PEDESTAL_HEIGHT),
    "yaw": -90,                         # belt and tote at -90 / +90 in the IK frame (base joint is +-170)
    "home": [0.30, 0.0, 0.35],
}
# defects that slip past the reject arm are shredded here by the load arm
QC_SHREDDER = {"location": p(LOAD_PICK_X + 0.35, LINE_Y + 0.5, 0.0), "scale": 1.0, "color": SHREDDER_WHITE}

# ---------------------------------------------------------------- QBots
QBOT_DECK_Z = 0.215            # top plate is 0.19, but a centreline fitting rises to 0.21 (measured)
TOTE_SIZE = [0.26, 0.24, 0.035]   # wide and low so the arm's open fingers clear the walls at the far slot
TOTE_WALL = 0.008
TOTE_COLOR = [0.15, 0.15, 0.15]
# Slots run across the QBot (QBot frame y). Docked QBots face +x, so the arms
# reach along the slot row and the open fingers spread along the tote's long side.
TOTE_SLOTS = [[0.0, -0.07], [0.0, 0.0], [0.0, 0.07]]   # 7 cm apart: ~7 mm clearance per side in each pocket
TOTE_CAPACITY = len(TOTE_SLOTS)
# Parts are not dragged along by the tote (QLabs moves it rather than pushing
# it), so each slot is a "bento" pocket of low lips that limits how far a part
# can slide. The lips stay below the open fingers: the fingertips sit 1 cm
# above a part's centre.
TOTE_LIP_HEIGHT = 0.022        # height of the bento lips and dividers
# Tote modes. Loading (at the conveyor dock): separators at TOTE_LIP_HEIGHT.
# Transport: separators raised so parts cannot tip out. Unloading (at the
# put-away dock): separators back down and the whole tote lifted, which brings
# the parts up from below QArm C's base, where the arm cannot reach properly.
TOTE_TRANSPORT_EXTRA = 0.03    # m added to the separators while driving
TOTE_UNLOAD_LIFT = 0.05        # m the tote rises at the put-away dock
TOTE_MODE_SPEED = 0.03         # m/s for both changes
# QArm C's pick from the lifted tote, relative to the part's centre.
TOTE_PICK_Z_ADJUST = 0.0
TOTE_LIP = 0.006               # divider thickness (between slots, across the direction of travel)
# Lips and walls that push parts along the direction of travel must be much
# thicker than one tote update step (6 mm at 0.3 m/s and 50 Hz), or they jump
# through the part instead of pushing it.
TOTE_PUSHER = 0.02
TOTE_POCKET_LENGTH = 0.07      # along the QBot's heading; part is 0.05, so +-1 cm of play
TOTE_REST_OFFSET = -0.01       # driving forward leaves parts against the back lip
# Extra release height over the tote, on top of PLACE_RELEASE_HEIGHT. A 5 cm
# drop tipped the tall parts over, so the part lets go 2 cm above the floor.
TOTE_DROP_HEIGHT = 0.0
# Optional slide of the tote along the QBot at the put-away dock (it re-centres
# loose parts that piled up at the back wall). The pockets make it unnecessary.
TOTE_SLIDE = 0.0
TOTE_SLIDE_SPEED = 0.4         # m/s; fast so the floor slips out from under the parts (at 0.05 it dragged them along)

DOCK = p(LOAD_PICK_X, 1.0)
DOCK_HEADING = 0
STAGING = p(-0.9, 2.0)
LANE_Y = 1.0
PUTAWAY_X = 3.1
PUTAWAY_DOCK = p(PUTAWAY_X, 1.0)
PUTAWAY_APPROACH = p(2.0, 1.0)  # wait here while the put-away dock is busy
RETURN_Y = 2.0
LOOP_EAST_X = 5.3

QBOT_SPAWNS = [
    {"location": DOCK, "yaw": DOCK_HEADING},
    {"location": STAGING, "yaw": -90},
]
QBOT_MAX_SPEED = 0.30          # m/s, gentle so parts stay in the tote
QBOT_WHEEL_BASE = 0.3928       # m, from pal QBotPlatformDriver
QBOT_MAX_TURN = 1.2            # rad/s
QBOT_ACCEL = 0.4               # m/s^2: speed ramps so the QBot and its tote start and stop smoothly
QBOT_TURN_ACCEL = 2.0          # rad/s^2
QBOT_HEADING_OFFSET = 0        # deg, if the actor's forward is not its +x

# ---------------------------------------------------------------- storage
# Put-away station: QArm C unloads totes onto a stepped rack. The far tier is
# higher than the near one, so every slot is reachable from above with no
# shelf overhead.
ARM_PUTAWAY = {
    "location": p(PUTAWAY_X, 0.5, ARM_PEDESTAL_HEIGHT),
    "yaw": -90,                         # tote at +90, rack at -90 in the IK frame
    "home": [0.30, 0.0, 0.35],
}
PUTAWAY_TIERS = [                       # (distance from the arm toward -y, shelf top z)
    (0.36, 0.29),                       # every slot above QArm C's base, where it can reach properly
    (0.50, 0.45),
]
PUTAWAY_TIER_DEPTH = 0.12
# when the rack is full the oldest part is shipped (shredded) to make room
OUTBOUND_SHREDDER = {"location": p(PUTAWAY_X + 0.42, 0.5, 0.0), "scale": 1.2, "color": SHREDDER_GREEN}
PUTAWAY_LATERAL = [-0.24, -0.12, 0.0, 0.12, 0.24]   # slot offsets along x


def putaway_slots():
    """Part-centre positions on the stepped rack, in fill order (near tier first)."""
    arm = ARM_PUTAWAY["location"]
    return [[arm[0] + dx, arm[1] - d, top + PART_SIZE / 2 + 0.005]
            for d, top in PUTAWAY_TIERS for dx in PUTAWAY_LATERAL]


# Dressing racks either side of the put-away station, fully stocked with boxes
RACK_CENTERS_X = [1.6, 4.6]
RACK_Y = 0.35
RACK_WIDTH = 1.2
RACK_DEPTH = 0.4
RACK_LEVELS_Z = [0.12, 0.50, 0.88]
RACK_TOP_Z = 1.25
RACK_SLOTS_PER_LEVEL = 3
UPRIGHT_COLOR = [0.05, 0.20, 0.55]
BEAM_COLOR = [0.95, 0.45, 0.05]
DECK_COLOR = [0.55, 0.55, 0.55]
BOX_COLOR = [0.62, 0.45, 0.28]


# ---------------------------------------------------------------- floor and dressing
TAPE_COLOR = [0.95, 0.80, 0.05]
TAPE_WIDTH = 0.05
TAPE_THICKNESS = 0.004
TAPE_LAYER_STEP = 0.001        # overlapping markings sit 1 mm apart so they do not flicker
# Tape is sunk into the floor so its top is only 1-4 mm up: QBots tipped over
# 5 mm strips even with collisions disabled.
TAPE_LAYERS = {"zones": 0, "route": 1, "boxes": 2, "lines": 3}
OPERATOR_DESK = {"location": p(-1.0, -1.5, 0.0), "yaw": 0}

CAMERAS = {
    "overview": {"location": p(-3.6, -3.4, 3.4), "target": p(1.2, 0.8, 0.0)},
    "line": {"location": p(-2.4, -1.4, 1.3), "target": p(-0.6, 0.2, 0.35)},
    "storage": {"location": p(2.0, 2.4, 1.5), "target": p(PUTAWAY_X, 0.5, 0.3)},
}
START_CAMERA = "overview"


def look_at(location, target):
    """Free camera rotation [roll, pitch, yaw] in degrees. Positive pitch looks down."""
    dx = target[0] - location[0]
    dy = target[1] - location[1]
    dz = target[2] - location[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(-dz, math.hypot(dx, dy)))
    return [0, pitch, yaw]
