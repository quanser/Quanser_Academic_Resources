"""Static scene: everything in the cell except the robots.

Robots are spawned separately through qvl.multi_agent.MultiAgent (see
robots.py), because MultiAgent clears all QArms and QBot Platforms when it
starts and launches their RT models.
"""

import math

from qvl.basic_shape import QLabsBasicShape
from qvl.conveyor_straight import QLabsConveyorStraight
from qvl.delivery_tube import QLabsDeliveryTube
from qvl.generic_sensor import QLabsGenericSensor
from qvl.free_camera import QLabsFreeCamera
from qvl.desk import QLabsDesk
from qvl.chair import QLabsChair
from qvl.computer_monitor import QLabsComputerMonitor
from qvl.computer_keyboard import QLabsComputerKeyboard
from qvl.computer_mouse import QLabsComputerMouse
from qvl.computer import QLabsComputer
from qvl.qbot_platform import QLabsQBotPlatform
from qvl.shredder import QLabsShredder

import layout as L

# Fixed actor numbers for things the production loop needs to find again.
CONVEYOR_ID = 0
TUBE_ID = 0
INSPECT_BEAM_ID = 0
REJECT_BEAM_ID = 1
LOAD_BEAM_ID = 2
PROBE_BEAM_ID = 3
SHREDDER_IDS = {"scrap": 0, "qc": 1, "outbound": 2}
TOTE_ID_START = 920            # TOTE_PIECES shapes per tote
TOTE_PIECES = 9
CAMERA_IDS = {name: i for i, name in enumerate(L.CAMERAS)}


# ---------------------------------------------------------------- helpers

def box(qlabs, location, scale, color, yaw=0, roughness=0.5, metallic=False, collisions=True):
    shape = QLabsBasicShape(qlabs)
    shape.spawn_degrees(location=location, rotation=[0, 0, yaw], scale=scale, configuration=shape.SHAPE_CUBE)
    shape.set_material_properties(color=color, roughness=roughness, metallic=metallic)
    if not collisions and not shape.set_enable_collisions(False):
        print(f"Warning: could not disable collisions on basic shape {shape.actorNumber}")
    return shape


def cylinder(qlabs, location, scale, color, rotation=[0, 0, 0], roughness=0.4, metallic=False):
    shape = QLabsBasicShape(qlabs)
    shape.spawn_degrees(location=location, rotation=rotation, scale=scale, configuration=shape.SHAPE_CYLINDER)
    shape.set_material_properties(color=color, roughness=roughness, metallic=metallic)
    return shape


def tape(qlabs, a, b, color=L.TAPE_COLOR, width=L.TAPE_WIDTH, layer="zones"):
    """Floor tape strip from point a to point b, mostly sunk into the floor, with no collisions.

    Each layer's top sits a millimetre above the one below, so crossing
    markings do not z-fight.
    """
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy) + width
    yaw = math.degrees(math.atan2(dy, dx))
    top = (L.TAPE_LAYERS[layer] + 1) * L.TAPE_LAYER_STEP
    mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, top - L.TAPE_THICKNESS / 2]
    return box(qlabs, mid, [length, width, L.TAPE_THICKNESS], color, yaw=yaw, roughness=0.8, collisions=False)


def tape_rect(qlabs, center, size_x, size_y, color=L.TAPE_COLOR, layer="zones"):
    x0, x1 = center[0] - size_x / 2, center[0] + size_x / 2
    y0, y1 = center[1] - size_y / 2, center[1] + size_y / 2
    corners = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    for i in range(4):
        tape(qlabs, corners[i], corners[(i + 1) % 4], color, layer=layer)


def shredder(qlabs, actorNumber, spec):
    s = QLabsShredder(qlabs)
    s.spawn_id_degrees(actorNumber=actorNumber, location=spec["location"], rotation=[0, 0, 0],
                       scale=[spec["scale"]] * 3, configuration=spec["color"])
    return s


def beam_sensor(qlabs, actorNumber, spec):
    sensor = QLabsGenericSensor(qlabs)
    sensor.spawn_id_degrees(actorNumber=actorNumber, location=spec["location"], rotation=[0, 0, spec["yaw"]],
                            scale=[1, 1, 1], configuration=0, waitForConfirmation=True)
    sensor.show_sensor(showBeam=True, showOriginIcon=True, iconScale=0.1, waitForConfirmation=True)
    sensor.set_beam_size(startDistance=0, endDistance=L.BEAM_LENGTH, heightOrRadius=0.01, width=0.01,
                         waitForConfirmation=True)
    return sensor


# ---------------------------------------------------------------- production line

def draw_line(qlabs):
    conveyor = QLabsConveyorStraight(qlabs)
    conveyor.spawn_id_degrees(actorNumber=CONVEYOR_ID, location=L.CONVEYOR_ORIGIN, rotation=[0, 0, L.CONVEYOR_YAW],
                              scale=[1, 1, 1], configuration=L.CONVEYOR_CONFIG)
    conveyor.set_speed(0)

    # stand under the belt, parented so it follows the conveyor frame
    stand = QLabsBasicShape(qlabs)
    stand.spawn_id_and_parent_with_relative_transform(actorNumber=800,
                                                      location=[L.CONVEYOR_LENGTH / 2 - 0.025, 0, -0.15],
                                                      rotation=[0, 0, 0],
                                                      scale=[L.CONVEYOR_LENGTH - 0.1, 0.3, 0.3],
                                                      configuration=stand.SHAPE_CUBE,
                                                      parentClassID=conveyor.classID,
                                                      parentActorNumber=CONVEYOR_ID,
                                                      parentComponent=0)
    stand.set_material_properties(color=[0.3, 0.3, 0.3], roughness=0.4)

    # end stop so parts wait at the load station instead of falling off
    box(qlabs, L.p(L.END_STOP_X, L.LINE_Y, L.BELT_TOP_Z + 0.03), [0.02, 0.3, 0.06], [0.8, 0.1, 0.1])

    tube = QLabsDeliveryTube(qlabs)
    tube.spawn_id_degrees(actorNumber=TUBE_ID, location=L.DISPENSER_TUBE_TOP, rotation=[0, 180, 0],
                          scale=[1, 1, 1], configuration=1)
    tube.set_height(height=L.DISPENSER_TUBE_HEIGHT)

    lamp = draw_inspection_gantry(qlabs)

    sensors = {
        "inspect": beam_sensor(qlabs, INSPECT_BEAM_ID, L.INSPECT_BEAM),
        "reject": beam_sensor(qlabs, REJECT_BEAM_ID, L.REJECT_BEAM),
        "load": beam_sensor(qlabs, LOAD_BEAM_ID, L.LOAD_BEAM),
    }
    probe = QLabsGenericSensor(qlabs)
    probe.spawn_id_degrees(actorNumber=PROBE_BEAM_ID, location=L.PROBE_PARK, rotation=[0, 0, 0], scale=[1, 1, 1])
    probe.set_beam_size(startDistance=0, endDistance=L.BEAM_LENGTH, heightOrRadius=0.003, width=0.003)
    sensors["probe"] = probe

    shredder(qlabs, SHREDDER_IDS["scrap"], L.SCRAP_SHREDDER)
    shredder(qlabs, SHREDDER_IDS["qc"], L.QC_SHREDDER)

    # arm pedestals, top at each arm's base height
    for arm in (L.ARM_REJECT, L.ARM_LOAD, L.ARM_PUTAWAY):
        loc = arm["location"]
        h = loc[2]
        box(qlabs, [loc[0], loc[1], h / 2], [0.3, 0.3, h], [0.3, 0.3, 0.3])

    return conveyor, tube, sensors, lamp


def draw_inspection_gantry(qlabs):
    """Arch over the belt with a downward camera head and a status lamp. Returns the lamp."""
    x, y = L.GANTRY_X, L.LINE_Y
    h, span = L.GANTRY_HEIGHT, L.GANTRY_SPAN
    frame = [0.75, 0.75, 0.78]
    for side in (-1, 1):
        box(qlabs, L.p(x, y + side * span / 2, h / 2), [0.05, 0.05, h], frame, metallic=True)
    box(qlabs, L.p(x, y, h), [0.08, span + 0.05, 0.06], frame, metallic=True)

    box(qlabs, L.p(x, y, h - 0.09), [0.10, 0.12, 0.10], [0.1, 0.1, 0.1])
    cylinder(qlabs, L.p(x, y, h - 0.16), [0.05, 0.05, 0.05], [0.02, 0.02, 0.02])
    cylinder(qlabs, L.p(x, y, h - 0.20), [0.16, 0.16, 0.01], [0.9, 0.9, 1.0])     # ring light

    lamp = cylinder(qlabs, L.p(x, y + span / 2, h + 0.07), [0.06, 0.06, 0.08], [0.2, 0.2, 0.2])
    return lamp


# ---------------------------------------------------------------- storage

def draw_racks(qlabs):
    slot_w = L.RACK_WIDTH / L.RACK_SLOTS_PER_LEVEL
    for i, rx in enumerate(L.RACK_CENTERS_X):
        cx, cy = L.p(rx, L.RACK_Y)[0:2]
        hw, hd = L.RACK_WIDTH / 2, L.RACK_DEPTH / 2

        for sx in (-1, 1):
            for sy in (-1, 1):
                box(qlabs, [cx + sx * hw, cy + sy * hd, L.RACK_TOP_Z / 2], [0.05, 0.05, L.RACK_TOP_Z],
                    L.UPRIGHT_COLOR, metallic=True)

        for z in L.RACK_LEVELS_Z:
            box(qlabs, [cx, cy, z], [L.RACK_WIDTH, L.RACK_DEPTH, 0.02], L.DECK_COLOR, roughness=0.7)
            for sy in (-1, 1):
                # cross bar runs between the uprights' inner faces (uprights are 0.05 square)
                box(qlabs, [cx, cy + sy * hd, z - 0.03], [L.RACK_WIDTH - 0.05, 0.04, 0.06], L.BEAM_COLOR)

        for lv, z in enumerate(L.RACK_LEVELS_Z):
            for s in range(L.RACK_SLOTS_PER_LEVEL):
                if (i + lv + s) % 4 == 3:
                    continue                    # leave a few gaps
                sx = cx - hw + slot_w * (s + 0.5)
                size = [0.30, 0.30, 0.22] if (i + lv + s) % 2 == 0 else [0.26, 0.32, 0.28]
                box(qlabs, [sx, cy, z + 0.01 + size[2] / 2], size, L.BOX_COLOR, roughness=0.9)


def draw_putaway(qlabs):
    """Stepped rack in front of QArm C and the outbound shredder."""
    arm = L.ARM_PUTAWAY["location"]
    width = (L.PUTAWAY_LATERAL[-1] - L.PUTAWAY_LATERAL[0]) + 0.12
    for d, top in L.PUTAWAY_TIERS:
        y = arm[1] - d
        box(qlabs, [arm[0], y, (top - 0.02) / 2], [width, L.PUTAWAY_TIER_DEPTH, top - 0.02], L.UPRIGHT_COLOR)
        box(qlabs, [arm[0], y, top - 0.01], [width + 0.02, L.PUTAWAY_TIER_DEPTH + 0.01, 0.02], L.DECK_COLOR, roughness=0.7)
        # slot dividers
        for k in range(len(L.PUTAWAY_LATERAL) + 1):
            x = arm[0] + L.PUTAWAY_LATERAL[0] - 0.06 + k * 0.12
            box(qlabs, [x, y, top + 0.004], [0.006, L.PUTAWAY_TIER_DEPTH, 0.008], L.BEAM_COLOR, collisions=False)
    shredder(qlabs, SHREDDER_IDS["outbound"], L.OUTBOUND_SHREDDER)


# ---------------------------------------------------------------- floor markings

def draw_floor(qlabs):
    # production cell and storage zone outlines
    tape_rect(qlabs, L.p(-1.0, -0.1), 2.9, 1.56)
    tape_rect(qlabs, L.p(3.1, 0.3), 4.3, 0.85)

    # QBot loop centreline
    route = [L.DOCK, L.p(L.LOOP_EAST_X, L.LANE_Y), L.p(L.LOOP_EAST_X, L.RETURN_Y), L.STAGING,
             L.p(L.STAGING[0], L.LANE_Y), L.DOCK]
    for a, b in zip(route[:-1], route[1:]):
        tape(qlabs, a, b, color=[0.9, 0.9, 0.9], width=0.03, layer="route")

    # dock and staging boxes
    tape_rect(qlabs, L.DOCK, 0.6, 0.6, color=[0.1, 0.7, 0.2], layer="boxes")
    tape_rect(qlabs, L.STAGING, 0.6, 0.6, color=[0.1, 0.4, 0.9], layer="boxes")
    tape_rect(qlabs, L.PUTAWAY_DOCK, 0.6, 0.6, color=[0.1, 0.7, 0.2], layer="boxes")
    tape(qlabs, L.p(L.PUTAWAY_APPROACH[0], L.LANE_Y - 0.3), L.p(L.PUTAWAY_APPROACH[0], L.LANE_Y + 0.3),
         color=[0.9, 0.1, 0.1], layer="lines")


def draw_operator_desk(qlabs, id=50):
    spec = L.OPERATOR_DESK
    hDesk = QLabsDesk(qlabs)
    hDesk.spawn_id_degrees(actorNumber=id, location=spec["location"], rotation=[0, 0, spec["yaw"]],
                           waitForConfirmation=True)
    parent = dict(parentClassID=hDesk.classID, parentActorNumber=hDesk.actorNumber, waitForConfirmation=False)

    QLabsChair(qlabs).spawn_id_and_parent_with_relative_transform(actorNumber=id, location=[0, 0.6, 0], rotation=[0, 0, 0], **parent)
    # the operator sits on the +y side: keyboard and mouse turned to face them (relative rotations are radians)
    QLabsComputerMonitor(qlabs).spawn_id_and_parent_with_relative_transform(actorNumber=id, location=[0, -0.15, 0.752], rotation=[0, 0, 0], **parent)
    QLabsComputerKeyboard(qlabs).spawn_id_and_parent_with_relative_transform(actorNumber=id, location=[0, 0.135, 0.752], rotation=[0, 0, math.pi], **parent)
    QLabsComputerMouse(qlabs).spawn_id_and_parent_with_relative_transform(actorNumber=id, location=[-0.345, 0.150, 0.752], rotation=[0, 0, math.pi], **parent)
    QLabsComputer(qlabs).spawn_id_and_parent_with_relative_transform(actorNumber=id, location=[0.475, 0, 0], rotation=[0, 0, 0], **parent)


def draw_cameras(qlabs):
    cameras = {}
    for name, spec in L.CAMERAS.items():
        cam = QLabsFreeCamera(qlabs)
        cam.spawn_id_degrees(actorNumber=CAMERA_IDS[name], location=spec["location"],
                             rotation=L.look_at(spec["location"], spec["target"]))
        cameras[name] = cam
    cameras[L.START_CAMERA].possess()
    return cameras


def build_static(qlabs):
    """Spawn everything except robots. Returns handles the production loop uses."""
    print("Drawing floor markings...")
    draw_floor(qlabs)
    print("Drawing production line...")
    conveyor, tube, sensors, lamp = draw_line(qlabs)
    print("Drawing storage racks...")
    draw_racks(qlabs)
    draw_putaway(qlabs)
    draw_operator_desk(qlabs)
    cameras = draw_cameras(qlabs)
    return {"conveyor": conveyor, "tube": tube, "sensors": sensors, "lamp": lamp, "cameras": cameras}


# ---------------------------------------------------------------- totes (after robots exist)

def draw_tote(qlabs, index, pose):
    """Open tote sitting on a QBot's deck at pose (x, y, yaw radians).

    The tote is not parented to the QBot: as a fixed child, every part that hit
    its walls shoved the QBot. QBotShuttle moves these pieces to follow its pose
    instead. Returns [(shape, local offset [x, y, z], scale, kind)] where kind
    is "separator" for the bento lips and dividers (their height changes with
    the tote mode) and "body" for the floor and walls.
    """
    lx, ly, h = L.TOTE_SIZE
    t = L.TOTE_WALL
    z0 = L.QBOT_DECK_Z + 0.005
    floor = z0 + t
    lip_h, lip = L.TOTE_LIP_HEIGHT, L.TOTE_LIP
    pocket_x = L.TOTE_SLOTS[0][0]
    half = L.TOTE_POCKET_LENGTH / 2
    inner_y = ly - 2 * t
    layout = [
        ([0, 0, z0 + t / 2], [lx, ly, t]),
        ([lx / 2 - L.TOTE_PUSHER / 2, 0, z0 + h / 2], [L.TOTE_PUSHER, ly, h]),
        ([-lx / 2 + L.TOTE_PUSHER / 2, 0, z0 + h / 2], [L.TOTE_PUSHER, ly, h]),
        ([0, ly / 2, z0 + h / 2], [lx, t, h]),
        ([0, -ly / 2, z0 + h / 2], [lx, t, h]),
        # "bento" pockets: thick front and back lips across all slots, thin dividers between them
        ([pocket_x + half + L.TOTE_PUSHER / 2, 0, floor + lip_h / 2], [L.TOTE_PUSHER, inner_y, lip_h]),
        ([pocket_x - half - L.TOTE_PUSHER / 2, 0, floor + lip_h / 2], [L.TOTE_PUSHER, inner_y, lip_h]),
    ]
    ys = sorted(s[1] for s in L.TOTE_SLOTS)
    for a, b in zip(ys[:-1], ys[1:]):
        layout.append(([pocket_x, (a + b) / 2, floor + lip_h / 2], [L.TOTE_POCKET_LENGTH, lip, lip_h]))
    assert len(layout) <= TOTE_PIECES
    x, y, yaw = pose
    c, s = math.cos(yaw), math.sin(yaw)
    pieces = []
    for k, (local, scale) in enumerate(layout):
        shape = QLabsBasicShape(qlabs)
        world = [x + c * local[0] - s * local[1], y + s * local[0] + c * local[1], local[2]]
        shape.spawn_id(actorNumber=TOTE_ID_START + index * TOTE_PIECES + k, location=world, rotation=[0, 0, yaw],
                       scale=scale, configuration=shape.SHAPE_CUBE)
        shape.set_material_properties(color=L.TOTE_COLOR, roughness=0.8)
        pieces.append((shape, local, scale, "separator" if k >= 5 else "body"))
    return pieces


def tote_floor_z():
    return L.QBOT_DECK_Z + 0.005 + L.TOTE_WALL
