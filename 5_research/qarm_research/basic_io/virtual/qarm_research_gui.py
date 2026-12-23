"""
qarm_research_gui.py
Window used by basic_io_pos_mode.py. You do not run this file directly; the
example imports it.

ArmGUI is one Qt window, styled with the Quanser palette:
  * left: one tab per QArm_Research operating mode, plus live arm state
  * right (optional): real-time plots of measured and commanded values, drawn
    with pal.utilities.scope (MultiScope)

It needs PyQt6 and pyqtgraph, from 1_setup/requirements.txt.

The window does not talk to the arm itself. The example's arm thread asks it
for the latest command and reports back; the main thread keeps it drawn:

    gui = ArmGUI(home_position, stop_event, show_scope=True)
    command = gui.take_command()           # arm thread: Command or None
    gui.set_mode(mode)                     # arm thread
    gui.set_status("Target reached", "ok") # arm thread
    gui.sample(qarm)                       # arm thread, after each packet
    gui.update(qarm)                       # main thread, about every 20 ms
"""

import queue
from collections import deque
from dataclasses import dataclass

import numpy as np
import pyqtgraph as pg  # imports PyQt6, which pal.utilities.scope needs
from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

from pal.utilities.scope import MultiScope


# --------------------------------------------------------------------------
# Operating modes and commands
# --------------------------------------------------------------------------

MODE_JOINT_POSITION = 0
MODE_EE_POSITION = 1
MODE_JOINT_SPEED = 2
MODE_EE_SPEED = 3
MODE_NAMES = {
    MODE_JOINT_POSITION: "Joint position",
    MODE_EE_POSITION: "End effector position",
    MODE_JOINT_SPEED: "Joint speed",
    MODE_EE_SPEED: "End effector speed",
}


@dataclass
class Command:
    """A command from the window, in SI units (m, rad, m/s, rad/s).

    is_stop is True when the user pressed STOP; values is then None.
    """
    mode: int
    values: np.ndarray = None
    is_stop: bool = False


# Slider ranges. Set these to the arm's real limits.
JOINT_LIMITS_DEG = [(-180.0, 180.0)] * 6
EE_POSITION_LIMITS_M = [(-0.8, 0.8), (-0.8, 0.8), (-0.2, 1.0)]
EE_ANGLE_LIMITS_DEG = [(-180.0, 180.0)] * 3
JOINT_SPEED_LIMIT_DEG_S = 45.0
EE_LINEAR_SPEED_LIMIT_M_S = 0.1
EE_ANGULAR_SPEED_LIMIT_DEG_S = 30.0

# Plot settings.
PLOT_TIME_WINDOW_S = 10.0
PLOT_SAMPLE_RATE_HZ = 50.0
PLOT_FPS = 15


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------

def fmt(values, precision=3):
    """Format a vector for compact printing."""
    return np.array2string(
        np.asarray(values), precision=precision, suppress_small=True
    )


def describe(mode, values):
    """One-line description of a command, in the units the window shows."""
    spec = next(s for s in MODE_SPECS if s.mode == mode)
    shown = np.asarray(values) / np.array([a.to_si for a in spec.axes])
    parts = [f"{a.label}={v:.3g}" for a, v in zip(spec.axes, shown)]
    return f"{MODE_NAMES[mode]}: " + ", ".join(parts)


def state_summary(qarm):
    """Full readout of every field in the receive stream."""
    rotation = np.array2string(
        qarm.task_space_rotation_matrix_measured,
        precision=3,
        suppress_small=True,
        prefix="  Rotation matrix R06:      ",
    )
    return "\n".join([
        "Arm state:",
        f"  Joint positions:          {fmt(np.rad2deg(qarm.joint_positions_measured), 2)} deg",
        f"  Joint velocities:         {fmt(qarm.joint_velocities_measured)} rad/s",
        f"  Profiled joint vel. cmd:  {fmt(qarm.joint_velocity_commands_profiled)} rad/s",
        f"  Joint currents:           {fmt(qarm.joint_currents_measured)} A",
        f"  EE position P06:          {fmt(qarm.task_space_linear_positions_measured)} m",
        f"  EE yaw, pitch, roll:      {fmt(np.rad2deg(qarm.task_space_angular_positions_measured), 2)} deg",
        f"  Rotation matrix R06:      {rotation}",
        f"  EE linear velocity V06:   {fmt(qarm.task_space_linear_velocities_measured)} m/s",
        f"  EE angular velocity W06:  {fmt(qarm.task_space_angular_velocities_measured)} rad/s",
        f"  Joint position error:     {fmt(qarm.joint_position_error)}",
        f"  EE pose error:            {fmt(qarm.task_space_pose_error)}",
        f"  Joint velocity error:     {fmt(qarm.joint_velocity_error)}",
        f"  EE pose velocity error:   {fmt(qarm.task_space_velocity_error)}",
        f"  Gripper position (0-1):   {qarm.gripper_position_measured:.3f}",
        f"  Gripper current:          {qarm.gripper_current_measured:.3f} A",
        f"  Flange button:            {int(qarm.flange_button)}",
        f"  Collision detected:       {bool(qarm.collision_detected)}",
        f"  Loop back time:           {qarm.loop_back_time * 1000:.2f} ms",
        f"  Server time:              {qarm.server_time:.3f} s",
    ])


# --------------------------------------------------------------------------
# Quanser palette (matches build_scripts/release_tool/.../style.qss)
# --------------------------------------------------------------------------

QUANSER_RED = "#E31B23"
QUANSER_RED_DARK = "#CE171F"
INK = "#231F20"
GREY_DARK = "#4D4D4F"
GREY = "#636466"
GREY_LIGHT = "#BCBEC0"
GREY_LINE = "#E2E3E5"
SURFACE = "#F4F5F6"
WHITE = "#FFFFFF"
BADGES = {  # kind: (text colour, background)
    "ok": ("#1E7F47", "#E6F4EC"),
    "run": ("#2F5E8C", "#E8F0F8"),
    "warn": ("#9A6200", "#FCF3E1"),
    "bad": ("#B51218", "#FCE8E9"),
    "idle": (GREY, "#ECEDEE"),
}
# Plots use the pal.utilities.scope look: pyqtgraph's black background and
# grey axes, with line colours taken from pal's Signal.defaultStyles. pal's
# dark grey (85, 85, 85) is skipped because it is hard to see on black.
PLOT_BACKGROUND = "k"
PLOT_FOREGROUND = "d"
PLOT_COLORS = [
    (196, 78, 82),    # red
    (85, 168, 104),   # green
    (76, 114, 176),   # blue
    (248, 217, 86),   # yellow
    (129, 114, 179),  # purple
    (221, 132, 82),   # orange
]

STYLE_SHEET = f"""
QWidget {{ font-family: "Segoe UI"; font-size: 10pt; color: {INK}; background: {WHITE}; }}
#header {{ background: {SURFACE}; border-bottom: 1px solid {GREY_LINE}; }}
#header QLabel {{ background: {SURFACE}; }}
#header #qmark {{ background: {QUANSER_RED}; color: {WHITE}; font-weight: 800; font-size: 13pt;
         border-radius: 5px; min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px; }}
#eyebrow {{ color: {QUANSER_RED}; font-weight: 700; font-size: 8pt; letter-spacing: 1px; }}
#title {{ font-weight: 700; font-size: 12pt; }}
#muted {{ color: {GREY}; font-size: 9pt; }}
#colhead {{ color: {GREY}; font-weight: 700; font-size: 8pt; }}
#value {{ font-family: Consolas; font-size: 10pt; }}
#axis {{ font-weight: 700; }}
QPushButton {{ border: 1px solid {GREY_LIGHT}; background: {WHITE}; border-radius: 6px;
              padding: 5px 14px; font-weight: 600; }}
QPushButton:hover {{ border-color: {INK}; }}
QPushButton#primary {{ background: {INK}; color: {WHITE}; border-color: {INK}; }}
QPushButton#primary:hover {{ background: {GREY_DARK}; }}
QPushButton#danger {{ background: {QUANSER_RED}; color: {WHITE}; border-color: {QUANSER_RED}; }}
QPushButton#danger:hover {{ background: {QUANSER_RED_DARK}; }}
QLineEdit {{ border: 1px solid {GREY_LIGHT}; border-radius: 6px; padding: 3px 6px;
            selection-background-color: {QUANSER_RED}; }}
QLineEdit:focus {{ border-color: {QUANSER_RED}; }}
QTabWidget::pane {{ border: 1px solid {GREY_LINE}; border-radius: 6px; top: -1px; }}
QTabBar::tab {{ padding: 7px 14px; color: {GREY}; font-weight: 600;
               border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {INK}; border-bottom: 2px solid {QUANSER_RED}; }}
QGroupBox {{ border: 1px solid {GREY_LINE}; border-radius: 6px; margin-top: 14px; padding: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; color: {GREY_DARK}; font-weight: 700; }}
QSlider::groove:horizontal {{ height: 4px; background: {GREY_LINE}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {INK}; width: 12px; margin: -6px 0; border-radius: 6px; }}
QSlider::handle:horizontal:hover, QSlider::handle:horizontal:pressed {{ background: {QUANSER_RED}; }}
"""


def badge_style(kind):
    fg, bg = BADGES[kind]
    return (f"color: {fg}; background: {bg}; border-radius: 4px;"
            "padding: 3px 10px; font-weight: 700; font-size: 9pt;")


# --------------------------------------------------------------------------
# Mode tab definitions
# --------------------------------------------------------------------------

@dataclass
class Axis:
    """One slider row: label, unit, range, and conversion to SI units."""
    label: str
    unit: str
    low: float
    high: float
    resolution: float
    to_si: float  # multiply the shown value by this to get m, rad, m/s or rad/s


def deg_axis(label, unit, low, high, resolution=0.5):
    return Axis(label, unit, low, high, resolution, np.pi / 180)


def si_axis(label, unit, low, high, resolution):
    return Axis(label, unit, low, high, resolution, 1.0)


@dataclass
class ModeSpec:
    mode: int
    tab: str
    axes: list
    is_speed: bool

    def measured(self, qarm):
        """Measured values for this mode, in the units the tab shows."""
        if self.mode == MODE_JOINT_POSITION:
            si = qarm.joint_positions_measured
        elif self.mode == MODE_EE_POSITION:
            si = np.concatenate([
                qarm.task_space_linear_positions_measured,
                qarm.task_space_angular_positions_measured,
            ])
        elif self.mode == MODE_JOINT_SPEED:
            si = qarm.joint_velocities_measured
        else:
            si = np.concatenate([
                qarm.task_space_linear_velocities_measured,
                qarm.task_space_angular_velocities_measured,
            ])
        return np.asarray(si) / np.array([a.to_si for a in self.axes])


JOINT_LABELS = [f"J{i + 1}" for i in range(6)]
MODE_SPECS = [
    ModeSpec(
        MODE_JOINT_POSITION, "Joint position",
        [deg_axis(name, "deg", low, high)
         for name, (low, high) in zip(JOINT_LABELS, JOINT_LIMITS_DEG)],
        is_speed=False,
    ),
    ModeSpec(
        MODE_EE_POSITION, "EE position",
        [si_axis(name, "m", low, high, 0.005)
         for name, (low, high) in zip("XYZ", EE_POSITION_LIMITS_M)]
        + [deg_axis(name, "deg", low, high)
           for name, (low, high) in zip(["Yaw", "Pitch", "Roll"], EE_ANGLE_LIMITS_DEG)],
        is_speed=False,
    ),
    ModeSpec(
        MODE_JOINT_SPEED, "Joint speed",
        [deg_axis(name, "deg/s", -JOINT_SPEED_LIMIT_DEG_S, JOINT_SPEED_LIMIT_DEG_S)
         for name in JOINT_LABELS],
        is_speed=True,
    ),
    ModeSpec(
        MODE_EE_SPEED, "EE speed",
        [si_axis(name, "m/s", -EE_LINEAR_SPEED_LIMIT_M_S, EE_LINEAR_SPEED_LIMIT_M_S, 0.005)
         for name in ["Vx", "Vy", "Vz"]]
        + [deg_axis(name, "deg/s", -EE_ANGULAR_SPEED_LIMIT_DEG_S, EE_ANGULAR_SPEED_LIMIT_DEG_S)
           for name in ["Wx", "Wy", "Wz"]],
        is_speed=True,
    ),
]


# --------------------------------------------------------------------------
# Widgets
# --------------------------------------------------------------------------

def label(text="", name=None):
    widget = QtWidgets.QLabel(text)
    if name:
        widget.setObjectName(name)
    return widget


class ModePanel(QtWidgets.QWidget):
    """Slider rows, measured column and buttons for one operating mode."""

    def __init__(self, gui, spec, default):
        super().__init__()
        self.gui = gui
        self.spec = spec
        self.sliders, self.entries, self.measured = [], [], []
        self._last_measured = None

        grid = QtWidgets.QGridLayout(self)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(8)
        for col, text in [(2, "COMMAND"), (3, "UNIT"), (4, "MEASURED")]:
            grid.addWidget(label(text, "colhead"), 0, col)

        for i, axis in enumerate(spec.axes):
            slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
            slider.setRange(0, round((axis.high - axis.low) / axis.resolution))
            slider.setMinimumWidth(240)
            slider.valueChanged.connect(
                lambda step, i=i: self.entries[i].setText(
                    self._text(i, self._from_step(i, step))
                )
            )
            entry = QtWidgets.QLineEdit()
            entry.setFixedWidth(80)
            entry.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
            entry.returnPressed.connect(self.send)
            measured = label("-", "value")
            measured.setMinimumWidth(72)
            measured.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight
                                  | QtCore.Qt.AlignmentFlag.AlignVCenter)

            grid.addWidget(label(axis.label, "axis"), i + 1, 0)
            grid.addWidget(slider, i + 1, 1)
            grid.addWidget(entry, i + 1, 2)
            grid.addWidget(label(axis.unit, "muted"), i + 1, 3)
            grid.addWidget(measured, i + 1, 4)
            self.sliders.append(slider)
            self.entries.append(entry)
            self.measured.append(measured)
        self.set_values(default)

        buttons = QtWidgets.QHBoxLayout()
        send = QtWidgets.QPushButton("Send")
        send.setObjectName("primary")
        send.clicked.connect(self.send)
        buttons.addWidget(send)
        if spec.mode in (MODE_JOINT_POSITION, MODE_EE_POSITION):
            home = QtWidgets.QPushButton("Home")
            home.clicked.connect(self.home)
            buttons.addWidget(home)
        if spec.is_speed:
            zero = QtWidgets.QPushButton("Zero and send")
            zero.clicked.connect(self.zero)
            buttons.addWidget(zero)
            hint = "Speeds keep running until changed or stopped."
        else:
            copy = QtWidgets.QPushButton("Copy measured")
            copy.clicked.connect(self.copy_measured)
            buttons.addWidget(copy)
            hint = "Arm moves to the target and holds."
        buttons.addSpacing(8)
        buttons.addWidget(label(hint, "muted"))
        buttons.addStretch(1)
        grid.addLayout(buttons, len(spec.axes) + 1, 0, 1, 5)
        grid.setRowStretch(len(spec.axes) + 2, 1)

    def _text(self, i, value):
        decimals = 3 if self.spec.axes[i].resolution < 0.1 else 1
        return f"{value:.{decimals}f}"

    def _from_step(self, i, step):
        axis = self.spec.axes[i]
        return axis.low + step * axis.resolution

    def set_values(self, values):
        """Show values (displayed units) on the sliders and entry boxes."""
        for i, value in enumerate(values):
            axis = self.spec.axes[i]
            value = float(min(max(value, axis.low), axis.high))
            slider = self.sliders[i]
            slider.blockSignals(True)
            slider.setValue(round((value - axis.low) / axis.resolution))
            slider.blockSignals(False)
            self.entries[i].setText(self._text(i, value))

    def read_values(self):
        """Return the entered values (displayed units), clamped to range."""
        values = []
        for axis, entry in zip(self.spec.axes, self.entries):
            try:
                value = float(entry.text())
            except ValueError:
                raise ValueError(f"{axis.label} is not a number.")
            if not np.isfinite(value):
                raise ValueError(f"{axis.label} must be a finite number.")
            values.append(min(max(value, axis.low), axis.high))
        self.set_values(values)
        return np.array(values)

    def send(self):
        try:
            shown = self.read_values()
        except ValueError as error:
            self.gui.set_status(f"Invalid command: {error}", "bad")
            return
        si = shown * np.array([a.to_si for a in self.spec.axes])
        self.gui._commands.put(Command(self.spec.mode, si))

    def home(self):
        if self.spec.mode == MODE_JOINT_POSITION:
            home_si = self.gui.home_position
        else:
            home_si = self.gui.ee_home_pose
            if home_si is None:
                self.gui.set_status("EE home not known yet: move to joint Home first", "warn")
                return
        self.set_values(home_si / np.array([a.to_si for a in self.spec.axes]))
        self.send()

    def zero(self):
        self.set_values(np.zeros(len(self.spec.axes)))
        self.send()

    def copy_measured(self):
        if self._last_measured is not None:
            self.set_values(self._last_measured)

    def refresh(self, qarm):
        values = self.spec.measured(qarm)
        self._last_measured = values
        for i, (widget, value) in enumerate(zip(self.measured, values)):
            widget.setText(self._text(i, value))


def draw_as_one_curve(signal, time_window):
    """Make a pal scope Signal redraw one curve instead of adding new ones.

    pal.utilities.scope adds a new plot item for every signal on every frame
    and keeps a full time window of them. With 48 signals that is thousands
    of items, and each frame took about 250 ms to draw. Here each signal
    keeps one curve holding only the samples inside the time window, which
    makes a frame take a few milliseconds. Sampling, axes, legends and
    styles still come from MultiScope.
    """
    curve = pg.PlotDataItem(pen=signal.pen, skipFiniteCheck=True)
    signal.plot.addItem(curve)
    times, values = deque(), deque()

    def add_chunk(x, y):
        times.append(np.array(x, dtype=float))
        values.append(np.array(y, dtype=float))
        oldest_needed = times[-1][-1] - time_window
        while len(times) > 1 and times[0][-1] < oldest_needed:
            times.popleft()
            values.popleft()
        curve.setData(np.concatenate(times), np.concatenate(values))

    def clear():
        times.clear()
        values.clear()
        curve.clear()

    signal.add_chunk = add_chunk
    signal.clear = clear


class Plots:
    """Measured (solid) and commanded (dashed) values, drawn with MultiScope.

    Layout, positions on the left and speeds on the right:
        Joint position (deg)      Joint speed (deg/s)
        EE position (m)           EE linear speed (m/s)
        EE orientation (deg)      EE angular speed (deg/s)

    The dashed lines show the command the example is sending for that mode.
    When that mode is not active the driver ignores the field, so the dashed
    line follows the measured value instead. Joint speed always shows the
    driver's profile adjusted joint velocity command, which it reports in
    every mode. Time is the driver's server time, starting at zero.
    """

    LAYOUT = [  # row, col, y label, component names
        (0, 0, "Joint position (deg)", JOINT_LABELS),
        (0, 1, "Joint speed (deg/s)", JOINT_LABELS),
        (1, 0, "EE position (m)", ["X", "Y", "Z"]),
        (1, 1, "EE linear speed (m/s)", ["Vx", "Vy", "Vz"]),
        (2, 0, "EE orientation (deg)", ["Yaw", "Pitch", "Roll"]),
        (2, 1, "EE angular speed (deg/s)", ["Wx", "Wy", "Wz"]),
    ]

    def __init__(self):
        self.widget = pg.GraphicsLayoutWidget()
        self.widget.setBackground(PLOT_BACKGROUND)  # not the window's white style
        self._sample_period = 1.0 / PLOT_SAMPLE_RATE_HZ
        self._t0 = None
        self._last_t = None

        self.scope = MultiScope(
            rows=3, cols=2, fps=PLOT_FPS, maxSampleRate=PLOT_SAMPLE_RATE_HZ,
            graphicsLayoutWidget=self.widget,
        )
        for row, col, y_label, names in self.LAYOUT:
            self.scope.addAxis(
                row=row, col=col, timeWindow=PLOT_TIME_WINDOW_S, yLabel=y_label,
                xLabel="Time (s)" if row == 2 else None,
            )
            axis = self.scope.axes[-1]
            for i, name in enumerate(names):
                axis.attachSignal(name=name, color=PLOT_COLORS[i],
                                  width=1.5, lineStyle="-")
            for i in range(len(names)):  # unnamed, so not in the legend
                axis.attachSignal(color=PLOT_COLORS[i], width=1.5, lineStyle="--")
            axis.plot.legend.setColumnCount(3)
            axis.plot.legend.setBrush(pg.mkBrush(0, 0, 0, 140))  # lines show through
            axis.plot.legend.anchor((1, 0), (1, 0), offset=(-4, 4))  # top right
            axis.plot.getAxis("left").enableAutoSIPrefix(False)  # keep m, not x0.001
            for signal in axis.signals:
                draw_as_one_curve(signal, PLOT_TIME_WINDOW_S)

    def sample(self, qarm):
        t = float(qarm.server_time)
        if self._t0 is None:
            self._t0 = t
        t -= self._t0
        if self._last_t is not None and t - self._last_t < self._sample_period:
            return  # plot at PLOT_SAMPLE_RATE_HZ, not the driver's packet rate
        self._last_t = t

        mode = qarm.qarm_research_operating_mode
        joints = np.asarray(qarm.joint_positions_measured)
        pose = np.concatenate([qarm.task_space_linear_positions_measured,
                               qarm.task_space_angular_positions_measured])
        ee_speed = np.concatenate([qarm.task_space_linear_velocities_measured,
                                   qarm.task_space_angular_velocities_measured])
        joints_cmd = (np.ravel(qarm.joint_position_commands)
                      if mode == MODE_JOINT_POSITION else joints)
        pose_cmd = (np.ravel(qarm.task_space_commands)
                    if mode == MODE_EE_POSITION else pose)
        ee_speed_cmd = (np.ravel(qarm.task_space_velocity_commands)
                        if mode == MODE_EE_SPEED else ee_speed)

        deg = np.rad2deg
        groups = [  # same order as LAYOUT
            (deg(joints), deg(joints_cmd)),
            (deg(qarm.joint_velocities_measured), deg(qarm.joint_velocity_commands_profiled)),
            (pose[:3], pose_cmd[:3]),
            (ee_speed[:3], ee_speed_cmd[:3]),
            (deg(pose[3:]), deg(pose_cmd[3:])),
            (deg(ee_speed[3:]), deg(ee_speed_cmd[3:])),
        ]
        for axis, (measured, commanded) in zip(self.scope.axes, groups):
            axis.sample(t, [float(v) for v in np.concatenate([measured, commanded])])

    def refresh(self):
        MultiScope.refreshAll()

    def close(self):
        if self.scope in MultiScope.activeScopes:
            MultiScope.activeScopes.remove(self.scope)


class _Window(QtWidgets.QWidget):
    """Top-level window; closing it sets the stop event."""

    def __init__(self, stop_event):
        super().__init__()
        self._stop_event = stop_event

    def closeEvent(self, event):
        self._stop_event.set()
        event.accept()


class ArmGUI:
    """Single window: mode controls and arm state, plus optional plots.

    Called from the arm thread:
        take_command()          newest Command since the last call, or None
        set_mode(mode)          show the arm's active operating mode
        set_status(text, kind)  show a status badge (ok, run, warn, bad, idle)
        set_ee_home(pose)       pose for Home on the EE position tab
        sample(qarm)            add the newest arm state to the plots
    Called from the main thread:
        update(qarm)            redraw readings and plots, handle clicks
        close()
    Closing the window or pressing Quit sets stop_event.
    """

    def __init__(self, home_position, stop_event, show_scope=True):
        self.home_position = np.asarray(home_position, dtype=float)
        self.stop_event = stop_event
        self._commands = queue.Queue()
        self._status = ("Waiting for first packet", "idle")
        self._mode = None
        self._ee_prefilled = False
        self.ee_home_pose = None  # [x, y, z (m), yaw, pitch, roll (rad)], see set_ee_home

        pg.setConfigOptions(background=PLOT_BACKGROUND, foreground=PLOT_FOREGROUND,
                            antialias=False)
        self.app = pg.mkQApp("QArm Research")
        self.app.setStyleSheet(STYLE_SHEET)

        self.window = _Window(stop_event)
        self.window.setWindowTitle("QArm Research - Basic I/O")
        outer = QtWidgets.QVBoxLayout(self.window)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_header())

        body = QtWidgets.QHBoxLayout()
        body.setContentsMargins(12, 10, 12, 12)
        body.setSpacing(12)
        outer.addLayout(body, 1)
        body.addLayout(self._build_controls(), 0)

        self.plots = None
        if show_scope:
            self.plots = Plots()
            plot_box = QtWidgets.QVBoxLayout()
            plot_box.addWidget(label(
                "Solid lines: measured.   Dashed lines: commanded.", "muted"))
            plot_box.addWidget(self.plots.widget, 1)
            body.addLayout(plot_box, 1)
            self.window.resize(1500, 780)
        self.window.show()

    # ---- layout -----------------------------------------------------------

    def _build_header(self):
        header = QtWidgets.QFrame()
        header.setObjectName("header")
        row = QtWidgets.QHBoxLayout(header)
        row.setContentsMargins(12, 8, 12, 8)
        qmark = label("Q", "qmark")
        qmark.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        row.addWidget(qmark)
        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("QARM RESEARCH", "eyebrow"))
        titles.addWidget(label("Basic I/O", "title"))
        row.addLayout(titles)
        row.addStretch(1)
        self.mode_badge = QtWidgets.QLabel()
        row.addWidget(self.mode_badge)
        return header

    def _build_controls(self):
        column = QtWidgets.QVBoxLayout()
        column.setSpacing(10)

        self.tabs = QtWidgets.QTabWidget()
        self.panels = {}
        for spec in MODE_SPECS:
            if spec.mode == MODE_JOINT_POSITION:
                default = np.round(np.rad2deg(self.home_position), 1)
            else:
                default = np.zeros(len(spec.axes))
            panel = ModePanel(self, spec, default)
            self.tabs.addTab(panel, spec.tab)
            self.panels[spec.mode] = panel
        column.addWidget(self.tabs)

        state = QtWidgets.QGroupBox("Arm state")
        grid = QtWidgets.QGridLayout(state)
        grid.setColumnStretch(1, 1)
        grid.addWidget(label("Status", "muted"), 0, 0)
        self.status_badge = QtWidgets.QLabel()
        grid.addWidget(self.status_badge, 0, 1, QtCore.Qt.AlignmentFlag.AlignLeft)
        self.state_labels = {}
        for row, name in enumerate(
            ["EE position (m)", "EE yaw, pitch, roll (deg)", "Gripper (0-1)",
             "Collision", "Loop back time"], start=1
        ):
            grid.addWidget(label(name, "muted"), row, 0)
            value = label("-", "value")
            grid.addWidget(value, row, 1)
            self.state_labels[name] = value
        column.addWidget(state)

        actions = QtWidgets.QHBoxLayout()
        stop = QtWidgets.QPushButton("STOP")
        stop.setObjectName("danger")
        stop.clicked.connect(
            lambda: self._commands.put(Command(MODE_JOINT_POSITION, is_stop=True))
        )
        actions.addWidget(stop)
        actions.addWidget(label("Holds the arm at its current joint positions.", "muted"))
        actions.addStretch(1)
        quit_button = QtWidgets.QPushButton("Quit")
        quit_button.clicked.connect(self.stop_event.set)
        actions.addWidget(quit_button)
        column.addLayout(actions)
        column.addStretch(1)
        return column

    # ---- called from the arm thread --------------------------------------

    def take_command(self):
        """Return the newest command since the last call, or None."""
        command = None
        try:
            while True:
                command = self._commands.get_nowait()
        except queue.Empty:
            pass
        return command

    def set_mode(self, mode):
        self._mode = mode

    def set_status(self, text, kind="idle"):
        self._status = (text, kind)

    def set_ee_home(self, pose):
        """Pose used by Home on the EE position tab: x, y, z (m); yaw, pitch, roll (rad)."""
        self.ee_home_pose = np.array(pose, dtype=float)

    def sample(self, qarm):
        if self.plots is not None:
            self.plots.sample(qarm)

    # ---- called from the main thread -------------------------------------

    def update(self, qarm):
        """Redraw readings and plots, and handle clicks."""
        for panel in self.panels.values():
            panel.refresh(qarm)

        # Give the EE position tab a sensible starting target once data arrives.
        if not self._ee_prefilled and qarm.server_time:
            ee = self.panels[MODE_EE_POSITION]
            ee.set_values(ee.spec.measured(qarm))
            self._ee_prefilled = True

        if self._mode is None:
            self._set_badge(self.mode_badge, "No mode yet", "idle")
        else:
            self._set_badge(self.mode_badge,
                            f"Mode {self._mode}: {MODE_NAMES[self._mode]}", "run")
        self._set_badge(self.status_badge, *self._status)

        self.state_labels["EE position (m)"].setText(
            fmt(qarm.task_space_linear_positions_measured))
        self.state_labels["EE yaw, pitch, roll (deg)"].setText(
            fmt(np.rad2deg(qarm.task_space_angular_positions_measured), 1))
        self.state_labels["Gripper (0-1)"].setText(f"{qarm.gripper_position_measured:.2f}")
        collision = bool(qarm.collision_detected)
        collision_label = self.state_labels["Collision"]
        if collision_label.text() != ("DETECTED" if collision else "none"):
            collision_label.setText("DETECTED" if collision else "none")
            collision_label.setStyleSheet(
                f"color: {BADGES['bad'][0] if collision else INK};")
        self.state_labels["Loop back time"].setText(f"{qarm.loop_back_time * 1000:.2f} ms")

        if self.plots is not None:
            self.plots.refresh()
        self.app.processEvents()

    @staticmethod
    def _set_badge(widget, text, kind):
        if widget.property("badge") != (text, kind):  # restyle only on change
            widget.setProperty("badge", (text, kind))
            widget.setText(text)
            widget.setStyleSheet(badge_style(kind))

    def close(self):
        if self.plots is not None:
            self.plots.close()
        self.window.close()
        self.app.processEvents()
