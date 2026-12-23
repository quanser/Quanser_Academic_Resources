"""Settings loader for the QAR System Utility.

All start-up values (network hosts, stream URI, Home pose, joint limits, motion
limits, camera and QUARC options) live in config/qarm_settings.json at the
project root, so they can be changed without editing the Python code.

Safety rules:
  * If joints.home_deg is null or invalid, motion commands (Home, Send
    Command) are disabled. If the key is missing, the fallback Home pose below
    (the same pose as config/qarm_settings.json) is used and a warning is reported.
  * Every joint value is checked against joints.limits_deg.
  * Any other missing key falls back to the value in FALLBACKS below and a
    warning is reported, so a partial file still works.
"""

import copy
import json
import re
import os

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG_PATH = os.path.join(PROJECT_DIR, "config", "qarm_settings.json")
CONFIG_ENV_VAR = "QAR_CONFIG"

NUM_JOINTS = 6

# Fallbacks used only when a key is missing from the file. They match the
# values shipped in config/qarm_settings.json; keep the two in sync.
FALLBACKS = {
    "network": {
        # SBC in the QArm: only the ROS 2 pack/unpack sequence runs here
        "qarm_sbc_ip": "192.168.10.20",
        # Computer running the QUARC model (the NVIDIA computer); "localhost"
        # when the GUI runs on that same computer
        "quarc_host": "localhost",
    },
    "stream": {
        "uri": "tcpip://{quarc_host}:18888",
        "role": "client",
        "send_rate_hz": 50,
        # The stream app's Stream Server receives 47 doubles: the 46 QArm commands
        # (starting at command_offset) plus a loopback time at loopback_index. The
        # GUI echoes back the model time it last received (feedback.model_time_index)
        # so the model can measure how stale the commands are.
        "send_buffer_size": 47,
        "command_offset": 0,
        "loopback_index": 46,
        "connect_timeout_s": 15.0,
    },
    # Layout of the measurement buffer the QUARC stream application sends back
    # (37 doubles: currents 0-5, joint angles DH 6-11, joint velocities 12-17,
    # EE position 18-20, EE quaternion 21-24, EE linear velocity 25-27,
    # angular-velocity quaternion 28-31, gripper current 32, gripper position 33,
    # collision 34, loopback time 35, model time 36).
    "feedback": {
        "read_on_connect": True,
        "load_targets_on_connect": True,
        "buffer_size": 37,
        "joint_angles_index": 6,
        "gripper_position_index": 33,
        "collision_index": 34,
        "model_time_index": 36,
        "joint_offset_deg": [0.0] * NUM_JOINTS,
        "poll_rate_hz": 30,
        "stale_after_s": 1.0,
    },
    "joints": {
        "names": ["Joint 1", "Joint 2", "Joint 3", "Joint 4", "Joint 5", "Joint 6"],
        "limits_deg": [
            [-180.0, 180.0],
            [45.0, 120.0],
            [-180.0, 180.0],
            [40.0, 220.0],
            [0.0, 360.0],
            [-180.0, 180.0],
        ],
        "home_deg": [0.0, 90.0, -90.0, 180.0, 90.0, 0.0],
        "startup_deg": "home",
    },
    "motion": {
        "joint_speed_limit": 0.5,
        "joint_accel_limit": 1.0,
    },
    "gripper": {
        "position": 0.0,          # start-up gripper position command
        "position_min": 0.0,      # slider lower bound
        "position_max": 1.0,      # slider upper bound (the gripper takes 0 to 1)
        "position_unit": "",
        "current": 0.0,
    },
    "advanced": {
        "gripper_leds_rgb": [0.0, 0.0, 0.0],
        "base_leds_rgb": [0.0, 0.0, 0.0],
        "end_effector_offset": 0.0,
        "base_collision_box": [2.0, 2.0, 0.025],
    },
    "camera": {
        "device_id": "0",
        "width": 640,
        "height": 480,
        "fps": 30.0,
        "no_frame_timeout_s": 3.0,
        "fps_ok_threshold": 0.8,
        "rotate_deg": 270,  # 90 degrees counter-clockwise
    },
    "quarc": {
        "quarc_run": "quarc_run",
        "target_uri": "tcpip://{quarc_host}:17000",
        "model_uri": "tcpip://{quarc_host}:17001?retries=10",
        "model_name": "QArm_Research_Stream_Interface",
        "model_ext": ".rt-linux_qcar2",
        # Extra arguments passed to the model after the model file. The model's
        # -stream_port argument sets the port of its Stream Server, so it always
        # matches the port in stream.uri.
        "model_args": ["-stream_port", "{stream_port}"],
        "startup_timeout_s": 20.0,
        "quit_timeout_s": 20.0,
        "quit_before_start": True,
        "quit_on_exit": True,
    },
    "safety": {"confirm_first_send": True},
}


class Settings(dict):
    """dict of settings plus load diagnostics."""

    def __init__(self, data, path, warnings, errors, motion_enabled):
        super().__init__(data)
        self.path = path
        self.warnings = warnings
        self.errors = errors
        # False when the Home pose (or startup pose) is unusable
        self.motion_enabled = motion_enabled

    @property
    def sbc_ip(self):
        return self["network"]["qarm_sbc_ip"]

    @property
    def quarc_host(self):
        return self["network"]["quarc_host"]

    @property
    def stream_host_port(self):
        """(host, port) parsed from stream.uri, e.g. ('localhost', 18888)."""
        uri = self["stream"]["uri"].replace("{sbc_ip}", self.sbc_ip).replace(
            "{quarc_host}", self.quarc_host)
        m = re.match(r"^\w+://([^:/?]+):(\d+)", uri)
        return (m.group(1), int(m.group(2))) if m else (None, None)

    def expand(self, text):
        """Replace {sbc_ip}, {quarc_host} and {stream_port} placeholders."""
        port = self.stream_host_port[1]
        text = text.replace("{sbc_ip}", self.sbc_ip).replace("{quarc_host}", self.quarc_host)
        return text.replace("{stream_port}", "" if port is None else str(port))

    @property
    def stream_uri(self):
        return self.expand(self["stream"]["uri"])

    @property
    def quarc_target_uri(self):
        return self.expand(self["quarc"]["target_uri"])

    @property
    def quarc_model_uri(self):
        return self.expand(self["quarc"]["model_uri"])

    @property
    def home_deg(self):
        return self["joints"]["home_deg"]

    @property
    def startup_deg(self):
        start = self["joints"]["startup_deg"]
        return self.home_deg if start == "home" else start


def _merge(defaults, loaded, prefix, warnings):
    """Recursively fill missing keys of `loaded` from `defaults`."""
    out = {}
    for key, default in defaults.items():
        name = f"{prefix}{key}"
        if key not in loaded:
            warnings.append(f"'{name}' missing, using {default!r}")
            out[key] = copy.deepcopy(default)
        elif isinstance(default, dict):
            sub = loaded[key] if isinstance(loaded[key], dict) else {}
            out[key] = _merge(default, sub, name + ".", warnings)
        else:
            out[key] = loaded[key]
    # keep keys we do not know about (e.g. "_notes")
    for key, value in loaded.items():
        out.setdefault(key, value)
    return out


def _check_pose(name, pose, limits, errors):
    if pose is None:
        errors.append(f"'{name}' is not set")
        return False
    if not isinstance(pose, list) or len(pose) != NUM_JOINTS:
        errors.append(f"'{name}' must be a list of {NUM_JOINTS} numbers")
        return False
    ok = True
    for i, (value, (lo, hi)) in enumerate(zip(pose, limits)):
        if not isinstance(value, (int, float)):
            errors.append(f"'{name}'[{i}] is not a number")
            ok = False
        elif not lo <= value <= hi:
            errors.append(f"'{name}' joint {i + 1} = {value} is outside limits [{lo}, {hi}]")
            ok = False
    return ok


def resolve_path(path=None):
    return path or os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG_PATH


def load_settings(path=None):
    """Load and validate the settings file. Never raises."""
    path = resolve_path(path)
    warnings, errors = [], []
    loaded = {}
    if not os.path.exists(path):
        errors.append(f"Settings file not found: {path}")
    else:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"Could not read {path}: {exc}")
            loaded = {}

    # Backward compatibility: older settings files used qarm_pi_ip / {pi_ip}
    net = loaded.get("network") if isinstance(loaded.get("network"), dict) else None
    if net is not None and "qarm_sbc_ip" not in net and "qarm_pi_ip" in net:
        net["qarm_sbc_ip"] = net.pop("qarm_pi_ip")
    loaded = json.loads(json.dumps(loaded).replace("{pi_ip}", "{sbc_ip}"))

    data = _merge(FALLBACKS, loaded, "", warnings)

    # Joint limits
    limits = data["joints"]["limits_deg"]
    if (not isinstance(limits, list) or len(limits) != NUM_JOINTS or
            any(not isinstance(l, list) or len(l) != 2 or l[0] >= l[1] for l in limits)):
        errors.append("'joints.limits_deg' must be 6 [min, max] pairs; using fallback limits")
        limits = data["joints"]["limits_deg"] = copy.deepcopy(FALLBACKS["joints"]["limits_deg"])

    # Home / startup poses gate all motion commands
    motion_enabled = _check_pose("joints.home_deg", data["joints"]["home_deg"], limits, errors)
    start = data["joints"]["startup_deg"]
    if start != "home":
        motion_enabled &= _check_pose("joints.startup_deg", start, limits, errors)

    g = data["gripper"]
    try:
        lo, hi, pos = float(g["position_min"]), float(g["position_max"]), float(g["position"])
        if lo >= hi:
            raise ValueError("position_min must be less than position_max")
        if not lo <= pos <= hi:
            warnings.append(f"'gripper.position' {pos:g} is outside [{lo:g}, {hi:g}]; "
                            "clamped to the nearest bound")
            g["position"] = min(max(pos, lo), hi)
    except (TypeError, ValueError, KeyError) as exc:
        errors.append(f"'gripper' bounds are invalid ({exc}); using 0 to 1")
        g["position_min"], g["position_max"] = 0.0, 1.0
        g["position"] = min(max(float(g.get("position", 0.0) or 0.0), 0.0), 1.0)

    st = data["stream"]
    try:
        size, off, loop = int(st["send_buffer_size"]), int(st["command_offset"]), int(st["loopback_index"])
        if off < 0 or off + 46 > size:
            raise ValueError("the 46 command values do not fit in send_buffer_size at command_offset")
        if loop >= 0 and (loop >= size or off <= loop < off + 46):
            raise ValueError("loopback_index must be outside the 46 command slots and inside the buffer")
    except (TypeError, ValueError, KeyError) as exc:
        errors.append(f"'stream' send buffer settings are invalid ({exc}); motion disabled")
        motion_enabled = False

    fb = data["feedback"]
    try:
        size = int(fb["buffer_size"])
        idx = [int(fb[k]) for k in ("joint_angles_index", "gripper_position_index",
                                     "collision_index", "model_time_index")]
        if fb["joint_angles_index"] + NUM_JOINTS > size or max(idx) >= size or min(idx) < 0:
            raise ValueError("an index is outside the buffer")
        if len(fb["joint_offset_deg"]) != NUM_JOINTS:
            raise ValueError("joint_offset_deg must have 6 values")
    except (TypeError, ValueError, KeyError) as exc:
        errors.append(f"'feedback' section is invalid ({exc}); joint feedback disabled")
        fb["read_on_connect"] = False
        fb["valid"] = False
    else:
        fb["valid"] = True

    if data["stream"]["role"] not in ("client", "server"):
        warnings.append("'stream.role' must be 'client' or 'server'; using 'client'")
        data["stream"]["role"] = "client"

    return Settings(data, path, warnings, errors, motion_enabled)
