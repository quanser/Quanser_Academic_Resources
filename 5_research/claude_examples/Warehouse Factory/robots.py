"""Robot agents: QArms through MultiAgent, QArm stations and QBot shuttles.

QBots are driven straight through the QLabs API (command_and_request_state)
with no RT models. With QArm RT models running, QLabs stopped acting on the
QBot workspace models, and the QBots never needed their cameras, lidar or
driver models anyway.

QArmStation is the only place that knows it is talking to a QArm. To move to
the QArm Research later, write a class with the same public methods
(pick_and_place, update, idle, terminate) and swap it in run_factory.py.
"""

import math
import subprocess
import time

import numpy as np

from qvl.multi_agent import MultiAgent
from qvl.qbot_platform import QLabsQBotPlatform
from pal.products.qarm import QArm
from hal.products.qarm import QArmUtilities

import layout as L
from qvl.qlabs import QuanserInteractiveLabs


# qvl keeps the receive buffers on the QuanserInteractiveLabs class, and the
# "+=" in receive_new_data grows that shared bytearray in place, so every
# connection in a process starts with whatever the previous ones left behind.
# This process runs two at once (ours and MultiAgent's), so give each its own.
def _own_buffers(self):
    self._readBuffer = bytearray(self._BUFFER_SIZE)
    self._sendBuffer = bytearray()
    self._receivePacketBuffer = bytearray()
    self._receivePacketSize = 0
    self._receivePacketContainerIndex = 0
    self._send_queue = bytearray()


QuanserInteractiveLabs.__init__ = _own_buffers

# The joints do not move while the gripper works, so these steps end on time
# alone; lifting before the fingers finish closing drops the part.
GRIP_TIME = 1.5
RELEASE_TIME = 0.8

ARM_NAMES = ["reject", "load", "putaway"]       # MultiAgent actor numbers 0, 1, 2
ARM_SPECS = {"reject": L.ARM_REJECT, "load": L.ARM_LOAD, "putaway": L.ARM_PUTAWAY}


def spawn_robots(qlabs):
    """Spawn the QArms with MultiAgent (which starts their RT models), then the QBots directly.

    MultiAgent clears every QArm and QBot Platform when it starts, so the QBots
    come after it. It also opens (and here closes) its own QLabs connection;
    keep the caller's connection open. Returns MultiAgent.robotsDict
    ({"QA_0": {"hilPort": ...}, ...}).
    """
    agents = []
    for i, name in enumerate(ARM_NAMES):
        spec = ARM_SPECS[name]
        agents.append({"RobotType": "QArm", "Location": spec["location"], "Rotation": [0, 0, spec["yaw"]],
                       "ActorNumber": i})
    spawns = MultiAgent(agents)
    spawns.qlabs.close()

    for i, spec in enumerate(L.QBOT_SPAWNS):
        QLabsQBotPlatform(qlabs).spawn_id_degrees(actorNumber=i, location=spec["location"],
                                                  rotation=[0, 0, spec["yaw"]], scale=[1, 1, 1])
    return spawns.robotsDict


def stop_rt_models(timeout=15.0):
    """Stop every RT model and wait until their processes have exited.

    QLabsRealTime.terminate_all_real_time_models() returns immediately; models
    still shutting down (or left running) keep their ports and break the next
    run, and QLabs ignores new connections while robot models run.
    """
    names = ("QArm_Spawn", "QBotPlatform_Workspace", "qbot_platform_driver")
    deadline = time.time() + timeout
    while time.time() < deadline:
        # one pass is not always enough: a QBot workspace can outlive the
        # request while its driver is still shutting down
        subprocess.run(["quarc_run", "-q", "-Q", "-t", "tcpip://localhost:17000", "*.rt-win64"],
                       capture_output=True)
        time.sleep(1.0)
        tasks = subprocess.run(["tasklist"], capture_output=True, text=True).stdout
        if not any(n.lower() in tasks.lower() for n in names):
            return True
    print("Warning: some RT models are still running")
    return False


def wrap(angle):
    return (angle + math.pi) % (2 * math.pi) - math.pi


def solve_ik(utils, target, phi_prev):
    """QArm joint angles that reach forward to an IK-frame target, or None.

    inverse_kinematics() returns the solution nearest the current joints. From
    the belt, that was the one with the base still facing the belt and the arm
    folded back over itself, which the arm cannot reach: it timed out, let go of
    the part in the wrong place and swung over the QBot. Keep only solutions
    whose base points at the target, then take the nearest.
    """
    target = np.array(target, dtype=np.float64)
    phi_all, _ = utils.inverse_kinematics(target, 0, phi_prev)
    heading = math.atan2(target[1], target[0])
    best = None
    for k in range(phi_all.shape[1]):
        phi = phi_all[:, k]
        if np.isnan(phi).any() or utils._check_joint_limits(phi):
            continue
        if abs(wrap(phi[0] - heading)) > math.radians(20):
            continue
        cost = np.linalg.norm(phi - phi_prev)
        if best is None or cost < best[0]:
            best = (cost, np.array(phi, dtype=np.float64))
    return None if best is None else best[1]


# ---------------------------------------------------------------- arms

class QArmStation:
    """Virtual QArm doing queued pick-and-place moves given world coordinates."""

    ARRIVE_TOL = 0.01          # rad; looser lets a grasp start before the fingers reach the part
    SETTLED_SPEED = 0.02       # rad/s, joints this slow count as arrived (the arm sags ~0.08 rad at low reach)
    SETTLED_TIME = 0.25        # s the joints must stay that slow
    SAG_TOL = 0.15             # rad; "settled" only counts this close to the target, so a stalled arm is not "arrived"
    STEP_TIMEOUT = 5.0         # s before a step is re-commanded
    STEP_RETRIES = 2           # re-commands before giving up on a step

    def __init__(self, name, hilPort):
        spec = ARM_SPECS[name]
        self.name = name
        self.base = spec["location"]
        self.frame_yaw = math.radians(spec["yaw"] + L.ARM_FRAME_YAW_OFFSET)
        self.home = spec["home"]

        self.arm = QArm(hardware=0, hilPort=hilPort)
        self.utils = QArmUtilities()

        self.phi_cmd = np.zeros(4, dtype=np.float64)
        self.grip_cmd = L.GRIPPER_OPEN
        self.led = np.array([0, 1, 0], dtype=np.float64)
        self.steps = []
        self.step_start = 0.0
        self.still_since = None
        self.retries = 0
        self._command(self.home, L.GRIPPER_OPEN)

    def world_to_arm(self, point):
        dx = point[0] - self.base[0]
        dy = point[1] - self.base[1]
        c, s = math.cos(-self.frame_yaw), math.sin(-self.frame_yaw)
        return [c * dx - s * dy, s * dx + c * dy, point[2] - self.base[2]]

    def grip_target(self, point):
        """IK target that puts a part's centre at a world point (see GRIP_*_OFFSET in layout)."""
        x, y, z = self.world_to_arm(point)
        r = math.hypot(x, y)
        ux, uy = (x / r, y / r) if r > 1e-6 else (1.0, 0.0)
        return [x + ux * L.GRIP_RADIAL_OFFSET - uy * L.GRIP_LATERAL_OFFSET,
                y + uy * L.GRIP_RADIAL_OFFSET + ux * L.GRIP_LATERAL_OFFSET,
                z + L.GRIP_Z_OFFSET]

    def _command(self, ik_point, grip):
        phi = solve_ik(self.utils, ik_point, self.arm.measJointPosition[0:4])
        if phi is None:
            print(f"[arm {self.name}] target {np.round(ik_point, 3)} is unreachable, holding position")
        else:
            self.phi_cmd = phi
        self.grip_cmd = grip

    def pick_and_place(self, pick, place, on_grasped=None, on_released=None):
        """Queue a full cycle. pick/place are world points at the part centre."""
        up = L.APPROACH_HEIGHT
        place = [place[0], place[1], place[2] + L.PLACE_RELEASE_HEIGHT]
        above_pick = [pick[0], pick[1], pick[2] + up]
        above_place = [place[0], place[1], place[2] + up]
        o, c = L.GRIPPER_OPEN, L.GRIPPER_CLOSED
        # (world point or None for home, grip, minimum dwell, callback when done)
        self.steps = [
            (above_pick, o, 0.0, None),
            (pick, o, 0.3, None),
            (pick, c, GRIP_TIME, None),
            (above_pick, c, 0.0, on_grasped),
            (above_place, c, 0.0, None),
            (place, c, 0.2, None),
            (place, o, RELEASE_TIME, on_released),
            (above_place, o, 0.0, None),
            (None, o, 0.0, None),
        ]
        self.led = np.array([1, 0.5, 0], dtype=np.float64)
        self._start_step()

    def _start_step(self):
        point, grip, _, _ = self.steps[0]
        self._command(self.home if point is None else self.grip_target(point), grip)
        self.step_start = time.time()
        self.still_since = None

    @property
    def idle(self):
        return not self.steps

    def update(self):
        self.arm.read_write_std(phiCMD=self.phi_cmd, gprCMD=self.grip_cmd, baseLED=self.led)
        if not self.steps:
            return
        _, _, dwell, callback = self.steps[0]
        now = time.time()
        elapsed = now - self.step_start
        error = np.max(np.abs(self.arm.measJointPosition[0:4] - self.phi_cmd))
        moving = np.max(np.abs(self.arm.measJointSpeed[0:4])) > self.SETTLED_SPEED
        if moving or elapsed < 0.3:
            self.still_since = None
        elif self.still_since is None:
            self.still_since = now
        settled = (self.still_since is not None and now - self.still_since > self.SETTLED_TIME
                   and error < self.SAG_TOL)
        if elapsed > self.STEP_TIMEOUT:
            print(f"[arm {self.name}] step {9 - len(self.steps)} timed out, joint error "
                  f"{np.round(self.arm.measJointPosition[0:4] - self.phi_cmd, 3)} rad"
                  f"{', retrying' if self.retries < self.STEP_RETRIES else ', giving up on it'}")
            if self.retries < self.STEP_RETRIES:
                self.retries += 1
                self._start_step()
                return
        elif not ((error < self.ARRIVE_TOL or settled) and elapsed >= dwell):
            return
        self.retries = 0
        self.steps.pop(0)
        if callback:
            callback()
        if self.steps:
            self._start_step()
        else:
            self.led = np.array([0, 1, 0], dtype=np.float64)

    def terminate(self):
        self.arm.terminate()


# ---------------------------------------------------------------- QBots

class QBotShuttle:
    """QBot Platform driven by wheel commands through QLabs; each command's reply carries the pose."""

    WAYPOINT_TOL = 0.10
    GOAL_TOL = 0.03
    HEADING_TOL = math.radians(2)
    PERIOD_MOVING = 1 / 10          # s between QLabs commands while driving
    PERIOD_PARKED = 1 / 2           # and while parked (only the dock-drift check needs the pose)

    def __init__(self, qlabs, actorNumber):
        self.actorNumber = actorNumber
        self.actor = QLabsQBotPlatform(qlabs)
        self.actor.actorNumber = actorNumber
        self.path = []
        self.final_heading = None
        self.led = [0, 0.4, 1]
        self.x = self.y = self.yaw = 0.0
        self.last_command = 0.0
        self.pose_failures = 0
        self.v = self.w = 0.0            # last commanded speeds, for predicting the pose between replies
        self.pose_time = time.time()
        self.tote = []                   # [(shape, local offset, scale)] moved to follow this QBot
        self.tote_pose = None
        self.tote_offset = 0.0           # tote position along the QBot's heading
        self.tote_target = 0.0
        self.tote_lift = 0.0             # tote height above its normal position
        self.lift_target = 0.0
        self.sep_extra = 0.0             # height added to the bento separators
        self.sep_target = 0.0
        self.tote_time = time.time()
        self.read_pose()

    TOTE_SYNC_SPEED = 0.02          # m/s the tote eases back onto a parked QBot
    TOTE_SYNC_TURN = 0.1            # rad/s

    def attach_tote(self, pieces):
        self.tote = pieces
        self.tote_pose = None
        self.bin = [self.x, self.y, self.yaw]

    def advance_bin(self, now, dt):
        """Dead-reckon the tote on the commanded speeds; while parked, ease it onto the QBot's pose.

        Following the reported pose made the tote lurch at every 10 Hz reply,
        which knocked parts loose and shoved the QBot.
        """
        x, y, yaw = self.bin
        if self.v or self.w:
            mid = yaw + self.w * dt / 2
            self.bin = [x + self.v * math.cos(mid) * dt, y + self.v * math.sin(mid) * dt, wrap(yaw + self.w * dt)]
            return
        dx, dy, da = self.x - x, self.y - y, wrap(self.yaw - yaw)
        d = math.hypot(dx, dy)
        k = min(1.0, self.TOTE_SYNC_SPEED * dt / d) if d > 1e-4 else 1.0
        a = max(-self.TOTE_SYNC_TURN * dt, min(self.TOTE_SYNC_TURN * dt, da))
        self.bin = [x + dx * k, y + dy * k, wrap(yaw + a)]

    @property
    def tote_synced(self):
        """True once the tote has eased onto the parked QBot (within 2 mm / 0.3 deg)."""
        if not self.tote:
            return True
        return math.hypot(self.x - self.bin[0], self.y - self.bin[1]) < 0.002 and \
            abs(wrap(self.yaw - self.bin[2])) < math.radians(0.3)

    def tote_to_world(self, local):
        """Tote-frame [x, y] (tote centred, before any slide) to world [x, y]."""
        x, y, yaw = self.bin if self.tote else (self.x, self.y, self.yaw)
        c, s = math.cos(yaw), math.sin(yaw)
        lx = local[0] + self.tote_offset
        return [x + c * lx - s * local[1], y + s * lx + c * local[1]]

    def set_tote_mode(self, mode):
        """"loading", "transport" or "unloading" (see TOTE_* modes in layout)."""
        self.lift_target = L.TOTE_UNLOAD_LIFT if mode == "unloading" else 0.0
        self.sep_target = L.TOTE_TRANSPORT_EXTRA if mode == "transport" else 0.0

    def slide_tote(self, offset):
        """Slide the tote to `offset` along the heading at TOTE_SLIDE_SPEED."""
        self.tote_target = offset

    @property
    def tote_settled(self):
        """True once any slide, lift and separator change has finished."""
        return (abs(self.tote_offset - self.tote_target) < 1e-4 and abs(self.tote_lift - self.lift_target) < 1e-4
                and abs(self.sep_extra - self.sep_target) < 1e-4)

    def step_tote(self, dt):
        """Advance the tote by dt (called by ToteMover at a fixed rate).

        Returns [(piece index, location, rotation, scale)] to send, or [] when
        nothing moved. The height of every piece is fixed.
        """
        if not self.tote:
            return []
        def approach(value, target, rate):
            step = rate * dt
            return value + max(-step, min(step, target - value))
        self.tote_offset = approach(self.tote_offset, self.tote_target, L.TOTE_SLIDE_SPEED)
        self.tote_lift = approach(self.tote_lift, self.lift_target, L.TOTE_MODE_SPEED)
        self.sep_extra = approach(self.sep_extra, self.sep_target, L.TOTE_MODE_SPEED)
        self.advance_bin(time.time(), dt)
        x, y, yaw = self.bin
        pose = (x, y, yaw, self.tote_offset, self.tote_lift, self.sep_extra)
        if self.tote_pose and math.hypot(x - self.tote_pose[0], y - self.tote_pose[1]) < 0.0002 \
                and abs(wrap(yaw - self.tote_pose[2])) < 0.0005 \
                and all(abs(a - b) < 0.0002 for a, b in zip(pose[3:], self.tote_pose[3:])):
            return []
        self.tote_pose = pose
        c, s = math.cos(yaw), math.sin(yaw)
        out = []
        for k, (shape, local, scale, kind) in enumerate(self.tote):
            lx = local[0] + self.tote_offset
            z, size = local[2] + self.tote_lift, list(scale)
            if kind == "separator":                  # grow upward from the tote floor
                size[2] = scale[2] + self.sep_extra
                z = local[2] - scale[2] / 2 + size[2] / 2 + self.tote_lift
            out.append((k, [x + c * lx - s * local[1], y + s * lx + c * local[1], z], [0, 0, yaw], size))
        return out

    def read_pose(self):
        ok, loc, rot, _ = self.actor.get_world_transform()
        if ok:
            self.x, self.y = loc[0], loc[1]
            self.yaw = wrap(rot[2] + math.radians(L.QBOT_HEADING_OFFSET))
        return self.x, self.y, self.yaw

    def command(self, v, w):
        """Send body speeds as wheel speeds; the reply carries the pose.

        The reply's location has y negated and its heading mirrored relative to
        get_world_transform (measured), so both are flipped back here.
        """
        half = L.QBOT_WHEEL_BASE / 2
        led = list(self.led)
        r = self.actor.command_and_request_state(v + w * half, v - w * half, led, led)
        if r[0]:
            self.x, self.y = r[1][0], -r[1][1]
            self.yaw = wrap(-r[8] + math.radians(L.QBOT_HEADING_OFFSET))
            self.pose_failures = 0
            self.pose_time = time.time()
            self.v, self.w = v, w
        else:
            self.pose_failures += 1
            if self.pose_failures > 25:
                raise RuntimeError(f"QBot {self.actorNumber}: no reply from QLabs for 25 commands")

    def to_world(self, local):
        """QBot-frame [x, y] to world [x, y]."""
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        return [self.x + c * local[0] - s * local[1], self.y + s * local[0] + c * local[1]]

    def drive(self, waypoints, final_heading_deg=None):
        self.last_command = 0.0             # act on the new path at the next update
        self.path = [list(w[0:2]) for w in waypoints]
        self.final_heading = None if final_heading_deg is None else math.radians(final_heading_deg)

    @property
    def arrived(self):
        return not self.path and self.final_heading is None

    def update(self):
        now = time.time()
        if now - self.last_command < (self.PERIOD_PARKED if self.arrived else self.PERIOD_MOVING):
            return
        dt = min(now - self.last_command, 0.2)
        self.last_command = now
        v = w = 0.0
        if self.path:
            tx, ty = self.path[0]
            dist = math.hypot(tx - self.x, ty - self.y)
            last = len(self.path) == 1
            if dist < (self.GOAL_TOL if last else self.WAYPOINT_TOL):
                self.path.pop(0)
            else:
                err = wrap(math.atan2(ty - self.y, tx - self.x) - self.yaw)
                w = float(np.clip(2.5 * err, -L.QBOT_MAX_TURN, L.QBOT_MAX_TURN))
                if abs(err) < 0.6:
                    v = L.QBOT_MAX_SPEED * math.cos(err)
                    if last:
                        v = min(v, max(0.05, 0.8 * dist))
        elif self.final_heading is not None:
            err = wrap(self.final_heading - self.yaw)
            if abs(err) < self.HEADING_TOL:
                self.final_heading = None
            else:
                w = float(np.clip(2.0 * err, -L.QBOT_MAX_TURN, L.QBOT_MAX_TURN))
                w = math.copysign(max(abs(w), 0.15), w)
        # ramp toward the wanted speeds so the QBot and its tote never lurch
        v = self.v + float(np.clip(v - self.v, -L.QBOT_ACCEL * dt, L.QBOT_ACCEL * dt))
        w = self.w + float(np.clip(w - self.w, -L.QBOT_TURN_ACCEL * dt, L.QBOT_TURN_ACCEL * dt))
        self.command(v, w)

    def stop(self):
        """Zero the wheels; QLabs keeps the last wheel speeds until told otherwise."""
        self.path = []
        self.final_heading = None
        for _ in range(3):
            self.command(0.0, 0.0)
