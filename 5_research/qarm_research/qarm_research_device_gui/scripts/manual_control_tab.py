"""Manual joint control panel for the QAR System Utility dashboard.

Opens a Quanser stream (pal.utilities.stream.BasicStream) to the QArm Research
and sends the 46-double command buffer defined by the QArm Research stream
interface, with the arm in position mode.

Command buffer layout (float64, 46 elements):
    [0]      operating mode
    [1:7]    joint position command (rad)
    [7:13]   end effector pose command (x, y, z, roll, pitch, yaw)
    [13:19]  joint speed command
    [19:25]  end effector speed command
    [25:31]  joint current command
    [31]     gripper position command
    [32]     gripper current command
    [33]     E-Stop command
    [34:37]  gripper LEDs (R, G, B)
    [37:40]  base LEDs (R, G, B)
    [40]     joint speed limit
    [41]     joint acceleration limit
    [42]     end effector offset
    [43:46]  base collision box (x, y, z)
"""

import math
import re
import socket
import time
import os
import sys
from datetime import datetime

import numpy as np
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout,
                             QGridLayout, QGroupBox, QHBoxLayout, QLabel,
                             QLineEdit, QMessageBox, QPushButton, QScrollArea,
                             QSlider, QSpinBox, QVBoxLayout, QWidget)

# ---------------------------------------------------------------------------
# Stream library import
# Tries the installed Quanser PAL package first, then a local stream.py placed
# next to this file (or in a "lib" subfolder).
# ---------------------------------------------------------------------------
STREAM_IMPORT_ERROR = None
try:
    from pal.utilities.stream import BasicStream
except ImportError:
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path.extend([_here, os.path.join(_here, "lib")])
    try:
        from stream import BasicStream
    except Exception as exc:  # quanser.communications or stream.py missing/broken
        BasicStream = None
        STREAM_IMPORT_ERROR = str(exc)

try:
    from quanser.common import Timeout
except ImportError:
    try:
        from quanser.communications import Timeout
    except ImportError:
        Timeout = None

# ---------------------------------------------------------------------------
# Buffer definition
# ---------------------------------------------------------------------------
BUFFER_SIZE = 46
IDX_MODE = 0
IDX_JOINT = slice(1, 7)
IDX_EE = slice(7, 13)
IDX_JOINT_SPEED = slice(13, 19)
IDX_EE_SPEED = slice(19, 25)
IDX_JOINT_CURRENT = slice(25, 31)
IDX_GRIPPER_POS = 31
IDX_GRIPPER_CURRENT = 32
IDX_ESTOP = 33
IDX_GRIPPER_LEDS = slice(34, 37)
IDX_BASE_LEDS = slice(37, 40)
IDX_JOINT_SPEED_LIMIT = 40
IDX_JOINT_ACCEL_LIMIT = 41
IDX_EE_OFFSET = 42
IDX_COLLISION_BOX = slice(43, 46)

# All start-up values (URI, Home pose, joint limits, motion limits, ...) come
# from config/qarm_settings.json via settings.py; none are hard-coded here.

# Operating mode sent in send_buffer[0]. Fixed at 1 (velocity mode) and not
# editable from the GUI or the settings file.
OPERATING_MODE = 0
OPERATING_MODE_NAME = "position"

# Size of the Send Command / Stop Streaming / E-STOP buttons
ACTION_BUTTON_WIDTH = 160
ACTION_BUTTON_HEIGHT = 45

SLIDER_SCALE = 10  # slider ticks per degree (0.1 deg resolution)


class GripperSlider(QWidget):
    """Slider for the gripper position command with a live value readout.

    Bounds come from gripper.position_min / position_max in the settings file.
    The range is always split into STEPS increments (0.001 for a 0 to 1 range)."""

    STEPS = 1000

    def __init__(self, lo, hi, value, unit="", parent=None):
        super().__init__(parent)
        self.lo, self.hi = float(lo), float(hi)
        self.unit = unit
        step = (self.hi - self.lo) / self.STEPS
        self.decimals = max(0, min(6, -int(math.floor(math.log10(step))))) if step > 0 else 3
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.min_label = QLabel(f"{lo:g}")
        self.min_label.setStyleSheet("color: #888087;")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, self.STEPS)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(self.STEPS // 10)
        self.max_label = QLabel(f"{hi:g}")
        self.max_label.setStyleSheet("color: #888087;")
        self.value_label = QLabel()
        self.value_label.setMinimumWidth(70)
        self.value_label.setStyleSheet("font-weight: bold;")
        layout.addWidget(self.min_label)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.max_label)
        layout.addWidget(self.value_label)
        self.slider.valueChanged.connect(self._update_label)
        self.setValue(value)
        self._update_label()

    def _update_label(self, *_):
        self.value_label.setText(f"{self.value():.{self.decimals}f} {self.unit}".strip())

    def value(self):
        v = self.lo + (self.hi - self.lo) * self.slider.value() / self.STEPS
        return round(v, self.decimals)

    def setValue(self, value):
        t = (float(value) - self.lo) / (self.hi - self.lo)
        self.slider.setValue(int(round(min(max(t, 0.0), 1.0) * self.STEPS)))


class JointControl(QWidget):
    """Slider + spin box pair for one joint, values in degrees."""

    valueChanged = pyqtSignal(float)

    def __init__(self, name, lo, hi, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.label = QLabel(name)
        self.label.setMinimumWidth(60)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(int(lo * SLIDER_SCALE), int(hi * SLIDER_SCALE))
        self.slider.setValue(0)

        self.spin = QDoubleSpinBox()
        self.spin.setRange(lo, hi)
        self.spin.setDecimals(1)
        self.spin.setSingleStep(1.0)
        self.spin.setSuffix(" deg")
        self.spin.setMinimumWidth(100)

        self.sent_label = QLabel("sent: --")
        self.sent_label.setMinimumWidth(95)
        self.sent_label.setStyleSheet("color: #888087;")

        # Measured position read back from the arm
        self.meas_label = QLabel("meas: --")
        self.meas_label.setMinimumWidth(105)
        self.meas_label.setStyleSheet("color: #1f6fb2; font-weight: bold;")

        layout.addWidget(self.label)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.spin)
        layout.addWidget(self.sent_label)
        layout.addWidget(self.meas_label)

        self.slider.valueChanged.connect(self._on_slider)
        self.spin.valueChanged.connect(self._on_spin)

    def _on_slider(self, ticks):
        value = ticks / SLIDER_SCALE
        self.spin.blockSignals(True)
        self.spin.setValue(value)
        self.spin.blockSignals(False)
        self.valueChanged.emit(value)

    def _on_spin(self, value):
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(value * SLIDER_SCALE)))
        self.slider.blockSignals(False)
        self.valueChanged.emit(value)

    def value_deg(self):
        return self.spin.value()

    def set_value_deg(self, value):
        self.spin.setValue(value)  # also moves the slider

    def set_sent(self, value_deg):
        self.sent_label.setText(f"sent: {value_deg:7.1f}")

    def set_measured(self, value_deg, live=True):
        if value_deg is None:
            self.meas_label.setText("meas: --")
        else:
            self.meas_label.setText(f"meas: {value_deg:7.1f}")
        color = "#1f6fb2" if live else "#888087"
        self.meas_label.setStyleSheet(f"color: {color}; font-weight: bold;")

    def set_target_enabled(self, enabled):
        self.slider.setEnabled(enabled)
        self.spin.setEnabled(enabled)


class ManualControlTab(QWidget):
    """Panel that connects to the QArm Research stream and sends position commands.

    Workflow:
      1. Connect: opens the stream (non-blocking, polled from a QTimer so the
         GUI does not freeze). Nothing is sent on connect.
      2. Adjust the joint targets (staged values).
      3. Send Command: copies the staged targets into the active command and
         sends the buffer. If "Stream continuously" is checked, the active
         command is resent at the selected rate until Stop or Disconnect.
      4. send_home() loads joints.home_deg from the settings file into the
         targets and sends them, connecting first if needed. The result is
         reported via homeResult.

    Safety: if the settings file has no valid Home pose, the joint controls,
    Home and Send Command are disabled. Nothing is ever sent from built-in
    zero values.
      5. E-STOP sends estop_command = 1 immediately and latches it until reset.
    """

    # Emitted after a Home request: (success, message)
    homeResult = pyqtSignal(bool, str)

    def __init__(self, settings, log_callback=None, prepare_callback=None, parent=None):
        """settings: settings.Settings loaded from config/qarm_settings.json.
        prepare_callback(done) is called before every connection attempt
        (used to make sure the QUARC model is running); it must eventually
        call done(ok, message)."""
        super().__init__(parent)
        self.cfg = settings
        self.motion_enabled = settings.motion_enabled
        self.home_deg = settings.home_deg if settings.motion_enabled else None
        self.connect_timeout_s = float(settings["stream"]["connect_timeout_s"])
        self.confirm_first_send = bool(settings["safety"]["confirm_first_send"])
        self.send_confirmed = False   # first-send confirmation for this connection
        self.has_sent = False         # a joint command has been sent at least once
        self.log = log_callback or print
        self.prepare = prepare_callback
        self.preparing = False
        self.pending_home = False

        self.stream = None
        self.connect_elapsed = 0.0
        self.streaming = False
        self.estop_latched = False

        # The active command buffer (what is actually sent to the QArm)
        self.command = np.zeros(BUFFER_SIZE, dtype=np.float64)   # the 46 QArm commands
        # What actually goes on the wire (see stream.* in the settings file):
        # 46 commands at command_offset plus the loopback time at loopback_index.
        st = settings["stream"]
        self.wire_size = int(st["send_buffer_size"])
        self.command_offset = int(st["command_offset"])
        self.loopback_index = int(st["loopback_index"])
        self.wire = np.zeros(self.wire_size, dtype=np.float64)

        self.connect_timer = QTimer(self)
        self.connect_timer.setInterval(100)
        self.connect_timer.timeout.connect(self._poll_connection)

        # Joint feedback (measurement buffer sent back by the QUARC stream app)
        self.fb = settings["feedback"]
        self.fb_valid = bool(self.fb.get("valid", True))
        self.measured_deg = None          # latest measured joints, command convention
        self.measured_time = None         # model time of latest packet (echoed as loopback)
        self.latest_fb = None             # newest feedback buffer
        self.last_fb_wall = None          # time.monotonic() of latest packet
        self.loaded_from_feedback = False # targets seeded from feedback this connection
        self.fb_timer = QTimer(self)
        self.fb_timer.setInterval(max(10, int(1000 / float(self.fb["poll_rate_hz"]))))
        self.fb_timer.timeout.connect(self._poll_feedback)

        self.send_timer = QTimer(self)
        self.send_timer.timeout.connect(self._send_active_command)

        self._build_ui()
        # Seed the command buffer from the configured start-up pose so that even
        # an E-STOP packet never carries built-in zero joint values.
        if self.motion_enabled:
            self._build_command_from_ui(update_labels=False)
        self._set_connected_ui(False)

        if BasicStream is None:
            self.connect_btn.setEnabled(False)
            self.conn_status.setText("stream library unavailable")
            self.log("Manual Control: could not import stream library "
                     f"({STREAM_IMPORT_ERROR}). Install the Quanser Python API "
                     "(quanser.communications) and pal, or place stream.py in the scripts folder.")

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        main = QVBoxLayout(content)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        # Connection group ---------------------------------------------
        conn_group = QGroupBox("Stream Connection")
        conn_layout = QGridLayout(conn_group)

        self.uri_edit = QLineEdit(self.cfg.stream_uri)
        self.role_combo = QComboBox()
        self.role_combo.addItems(["Client (QUARC model is server)", "Server (QUARC model connects to GUI)"])
        self.role_combo.setCurrentIndex(0 if self.cfg["stream"]["role"] == "client" else 1)

        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setMinimumHeight(35)
        self.connect_btn.clicked.connect(self._toggle_connection)

        self.conn_indicator = QLabel()
        self.conn_indicator.setFixedSize(18, 18)
        self.conn_status = QLabel("Disconnected")
        self.conn_status.setFont(QFont("Arial", 10, QFont.Weight.Bold))

        conn_layout.addWidget(QLabel("URI:"), 0, 0)
        conn_layout.addWidget(self.uri_edit, 0, 1, 1, 3)
        conn_layout.addWidget(QLabel("Role:"), 1, 0)
        conn_layout.addWidget(self.role_combo, 1, 1)
        conn_layout.addWidget(self.connect_btn, 1, 2)
        status_row = QHBoxLayout()
        status_row.addWidget(self.conn_indicator)
        status_row.addWidget(self.conn_status)
        status_row.addStretch()
        conn_layout.addLayout(status_row, 1, 3)
        main.addWidget(conn_group)

        # Joint command group ------------------------------------------
        joint_group = QGroupBox("Joint Position Command (degrees in GUI, radians on the wire)")
        joint_layout = QVBoxLayout(joint_group)
        if not self.motion_enabled:
            warn = QLabel("Motion disabled: set a valid joints.home_deg in\n"
                          f"{self.cfg.path}\nand restart the GUI.")
            warn.setStyleSheet("QLabel { color: #b00000; font-weight: bold; }")
            joint_layout.addWidget(warn)
        self.joint_controls = []
        jcfg = self.cfg["joints"]
        for name, (lo, hi) in zip(jcfg["names"], jcfg["limits_deg"]):
            jc = JointControl(name, lo, hi)
            jc.valueChanged.connect(self._on_joint_changed)
            joint_layout.addWidget(jc)
            self.joint_controls.append(jc)

        joint_btns = QHBoxLayout()
        self.home_btn = QPushButton("Load Home")
        self.home_btn.setToolTip("Load the predefined Home configuration into the targets")
        self.home_btn.clicked.connect(self._load_home_targets)
        self.revert_btn = QPushButton("Revert to Last Sent")
        self.revert_btn.setEnabled(False)  # nothing sent yet
        self.revert_btn.clicked.connect(self._revert_targets)
        self.live_check = QCheckBox("Live update (send while dragging)")
        self.live_check.setToolTip("When checked, slider changes are applied to the "
                                   "active command immediately while streaming.")
        for w in (self.home_btn, self.revert_btn):
            w.setMinimumHeight(30)
            joint_btns.addWidget(w)
        joint_btns.addWidget(self.live_check)
        joint_btns.addStretch()
        joint_layout.addLayout(joint_btns)

        # Feedback row: reading never moves the arm
        fb_row = QHBoxLayout()
        self.read_check = QCheckBox("Read current position")
        self.read_check.setToolTip("Continuously read the measured joint angles while connected. "
                                   "Reading never sends a command.")
        self.read_check.setChecked(bool(self.fb["read_on_connect"]) and self.fb_valid)
        self.read_check.setEnabled(self.fb_valid)
        self.read_check.toggled.connect(self._on_read_toggled)
        self.use_current_btn = QPushButton("Use Current Position")
        self.use_current_btn.setMinimumHeight(30)
        self.use_current_btn.setToolTip("Copy the measured joint angles into the targets "
                                        "(does not move the arm)")
        self.use_current_btn.clicked.connect(self._use_current_position)
        self.use_current_btn.setEnabled(False)
        self.fb_status = QLabel("Feedback: not connected")
        self.fb_status.setStyleSheet("color: #888087;")
        fb_row.addWidget(self.read_check)
        fb_row.addWidget(self.use_current_btn)
        fb_row.addWidget(self.fb_status, 1)
        joint_layout.addLayout(fb_row)
        main.addWidget(joint_group)
        if self.motion_enabled:
            for jc, deg in zip(self.joint_controls, self.cfg.startup_deg):
                jc.set_value_deg(deg)
        else:
            for jc in self.joint_controls:
                jc.set_target_enabled(False)
            for w in (self.home_btn, self.revert_btn, self.live_check):
                w.setEnabled(False)

        # Gripper / limits group ---------------------------------------
        params_group = QGroupBox("Motion and Gripper Parameters")
        params = QFormLayout(params_group)

        self.mode_label = QLabel(f"{OPERATING_MODE} ({OPERATING_MODE_NAME}, fixed)")
        self.mode_label.setToolTip("Value written to operating_mode (send_buffer[0]); not editable.")

        mcfg, gcfg = self.cfg["motion"], self.cfg["gripper"]
        self.speed_limit_spin = self._dspin(0.0, 10.0, mcfg["joint_speed_limit"], 3, " rad/s")
        self.accel_limit_spin = self._dspin(0.0, 50.0, mcfg["joint_accel_limit"], 3, " rad/s^2")
        self.gripper_spin = GripperSlider(float(gcfg["position_min"]), float(gcfg["position_max"]),
                                          float(gcfg["position"]), gcfg.get("position_unit", ""))
        self.gripper_current_spin = self._dspin(-10.0, 10.0, gcfg["current"], 3, " A")

        params.addRow("Operating mode:", self.mode_label)
        params.addRow("Joint speed limit:", self.speed_limit_spin)
        params.addRow("Joint acceleration limit:", self.accel_limit_spin)
        params.addRow("Gripper position command:", self.gripper_spin)
        params.addRow("Gripper current command:", self.gripper_current_spin)
        main.addWidget(params_group)

        # Advanced group -----------------------------------------------
        adv_group = QGroupBox("Advanced (LEDs, end effector offset, collision box)")
        adv = QGridLayout(adv_group)
        acfg = self.cfg["advanced"]
        self.gripper_led = [self._dspin(0.0, 1.0, v, 2) for v in acfg["gripper_leds_rgb"]]
        self.base_led = [self._dspin(0.0, 1.0, v, 2) for v in acfg["base_leds_rgb"]]
        self.ee_offset_spin = self._dspin(-1.0, 1.0, acfg["end_effector_offset"], 4, " m")
        self.collision_box = [self._dspin(-5.0, 5.0, v, 3, " m") for v in acfg["base_collision_box"]]

        adv.addWidget(QLabel("Gripper LEDs (R, G, B):"), 0, 0)
        for i, w in enumerate(self.gripper_led):
            adv.addWidget(w, 0, i + 1)
        adv.addWidget(QLabel("Base LEDs (R, G, B):"), 1, 0)
        for i, w in enumerate(self.base_led):
            adv.addWidget(w, 1, i + 1)
        adv.addWidget(QLabel("End effector offset:"), 2, 0)
        adv.addWidget(self.ee_offset_spin, 2, 1)
        adv.addWidget(QLabel("Base collision box (x, y, z):"), 3, 0)
        for i, w in enumerate(self.collision_box):
            adv.addWidget(w, 3, i + 1)
        adv_group.setCheckable(True)
        adv_group.setChecked(False)
        adv_group.toggled.connect(lambda on: [c.setVisible(on) for c in adv_group.findChildren(QWidget)])
        for c in adv_group.findChildren(QWidget):
            c.setVisible(False)
        main.addWidget(adv_group)

        # Send controls --------------------------------------------------
        send_group = QGroupBox("Send")
        send_layout = QHBoxLayout(send_group)

        self.stream_check = QCheckBox("Stream continuously at")
        self.stream_check.setChecked(True)
        self.rate_spin = QSpinBox()
        self.rate_spin.setRange(1, 500)
        self.rate_spin.setValue(int(self.cfg["stream"]["send_rate_hz"]))
        self.rate_spin.setSuffix(" Hz")
        self.rate_spin.valueChanged.connect(self._update_rate)

        self.send_btn = QPushButton("Send Command")
        self.send_btn.clicked.connect(self._on_send_clicked)

        self.stop_btn = QPushButton("Stop Streaming")
        self.stop_btn.clicked.connect(self._stop_streaming)

        self.estop_btn = QPushButton("E-STOP")
        self.estop_btn.setStyleSheet(
            "QPushButton { background-color: #d00000; color: white; border: 2px solid #600; "
            "border-radius: 5px; padding: 6px 14px; }"
            "QPushButton:disabled { background-color: #f3d3d3; color: #9a3a3a; border: 2px solid #d9a3a3; }"
            "QPushButton:hover { background-color: #ff2020; }")
        self.estop_btn.clicked.connect(self._on_estop_clicked)

        # Same fixed size and font for all three action buttons
        # (wide enough for the longest label, "RESET E-STOP")
        for btn in (self.send_btn, self.stop_btn, self.estop_btn):
            btn.setFixedSize(ACTION_BUTTON_WIDTH, ACTION_BUTTON_HEIGHT)
            btn.setFont(QFont("Arial", 10, QFont.Weight.Bold))

        send_layout.addWidget(self.stream_check)
        send_layout.addWidget(self.rate_spin)
        send_layout.addStretch()
        send_layout.addWidget(self.send_btn)
        send_layout.addWidget(self.stop_btn)
        send_layout.addWidget(self.estop_btn)
        main.addStretch()

        # Send bar and E-STOP sit outside the scroll area so they are always visible
        outer.addWidget(send_group)
        self.tx_label = QLabel("Packets sent: 0")
        self.tx_label.setStyleSheet("color: #888087;")
        outer.addWidget(self.tx_label)
        self.packets_sent = 0

    @staticmethod
    def _dspin(lo, hi, val, decimals, suffix=""):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSingleStep(10 ** -(decimals - 1) if decimals > 1 else 0.1)
        s.setValue(val)
        if suffix:
            s.setSuffix(suffix)
        return s

    def _set_indicator(self, color):
        self.conn_indicator.setStyleSheet(
            f"QLabel {{ background-color: {color}; border-radius: 9px; border: 1px solid #333; }}")

    def _set_connected_ui(self, connected, connecting=False):
        self.uri_edit.setEnabled(not connected and not connecting)
        self.role_combo.setEnabled(not connected and not connecting)
        self.send_btn.setEnabled(connected and self.motion_enabled and not self.estop_latched)
        self.stop_btn.setEnabled(connected and self.streaming)
        self.estop_btn.setEnabled(connected)
        if connecting:
            self.connect_btn.setText("Cancel")
            self._set_indicator("#f1c40f")
            self.conn_status.setText("Connecting...")
        elif connected:
            self.connect_btn.setText("Disconnect")
            self._set_indicator("#27ae60")
            self.conn_status.setText("Connected")
        else:
            self.connect_btn.setText("Connect")
            self._set_indicator("#7f8c8d")
            self.conn_status.setText("Disconnected")

    # ----------------------------------------------------------- connection
    def _toggle_connection(self):
        if self.stream is None:
            self._request_connect()
        else:
            self._close_stream("Disconnected by user")

    def _request_connect(self):
        """Run the prepare step (start QUARC) if configured, then open the stream."""
        if self.preparing or self.stream is not None:
            return
        if self.prepare is None:
            self._open_stream()
            return
        self.preparing = True
        self._set_connected_ui(False, connecting=True)
        self.connect_btn.setEnabled(False)
        self.conn_status.setText("Starting QUARC model...")
        self.prepare(self._on_prepared)

    def _on_prepared(self, ok, message):
        self.preparing = False
        self.connect_btn.setEnabled(True)
        if ok:
            self._open_stream()
            return
        self._set_connected_ui(False)
        self.conn_status.setText("QUARC not running")
        self.log(f"[{self._ts()}] Manual Control: cannot connect, {message}")
        if self.pending_home:
            self.pending_home = False
            self.homeResult.emit(False, message)

    def _open_stream(self):
        uri = self.uri_edit.text().strip()
        agent = 'C' if self.role_combo.currentIndex() == 0 else 'S'
        self.log(f"[{self._ts()}] Manual Control: opening stream {uri} as "
                 f"{'client' if agent == 'C' else 'server'}")
        try:
            # Receive buffer is not used here; the GUI only sends commands.
            self.stream = BasicStream(uri, agent=agent,
                                      receiveBuffer=np.zeros(int(self.fb["buffer_size"]), dtype=np.float64),
                                      sendBufferSize=2048, recvBufferSize=2048,
                                      nonBlocking=True, verbose=False)
        except Exception as exc:
            self.stream = None
            self.log(f"Manual Control: failed to open stream: {exc}")
            self._set_connected_ui(False)
            if self.pending_home:
                self.pending_home = False
                self.homeResult.emit(False, "Could not open stream")
            return

        self.connect_elapsed = 0.0
        self._set_connected_ui(False, connecting=True)
        self.connect_timer.start()

    def _poll_connection(self):
        if self.stream is None:
            self.connect_timer.stop()
            return
        try:
            self.stream.checkConnection()
        except Exception as exc:
            self.log(f"Manual Control: connection error: {exc}")

        if self.stream.connected:
            self.connect_timer.stop()
            self.log(f"[{self._ts()}] Manual Control: connected to {self.stream.uri}")
            self._set_connected_ui(True)
            self.loaded_from_feedback = False
            self.measured_time = None
            self._start_feedback()  # always: the loopback time comes from feedback
            if self.pending_home:
                self._send_home_now()
            return

        self.connect_elapsed += self.connect_timer.interval() / 1000.0
        # Servers wait indefinitely for the QArm to connect; clients time out.
        if self.stream.agent == 'C' and self.connect_elapsed >= self.connect_timeout_s:
            uri = self.stream.uri
            self._close_stream(f"Connection timed out after {self.connect_timeout_s:.0f} s")
            self._explain_timeout(uri)

    def _explain_timeout(self, uri):
        """After a timeout, probe the port with a plain TCP connect and log a hint."""
        m = re.match(r"^\w+://([^:/?]+):(\d+)", uri)
        if not m:
            self.log(f"  Could not parse host/port from {uri}")
            return
        host, port = m.group(1), int(m.group(2))
        try:
            with socket.create_connection((host, port), timeout=1.0):
                listening = True
        except OSError:
            listening = False
        if listening:
            self.log(f"  {host}:{port} accepts TCP connections, but the stream handshake did not "
                     "complete. Check that the model's Stream Server uses the same protocol "
                     "(tcpip) and that stream.role is 'client'.")
        else:
            self.log(f"  Nothing is listening on {host}:{port}. Likely causes:\n"
                     "    - the stream app (QUARC model) is not running: check QUARC state and "
                     "the quarc_run output above\n"
                     "    - the model's Stream Server uses a different port than stream.uri "
                     "(the GUI passes -stream_port to the model; see quarc.model_args)\n"
                     "    - the model is the client, not the server: set stream.role to 'server'\n"
                     "  Run Check Network for a full test.")
        self.conn_status.setText("Timed out")

    def _close_stream(self, reason=""):
        self.connect_timer.stop()
        self._stop_feedback("Feedback: not connected")
        self.send_confirmed = False  # ask again on the next connection
        if self.pending_home:
            self.pending_home = False
            self.homeResult.emit(False, reason or "Stream closed")
        self._stop_streaming(log=False)
        if self.stream is not None:
            try:
                self.stream.terminate()
            except Exception as exc:
                self.log(f"Manual Control: error while closing stream: {exc}")
        self.stream = None
        if reason:
            self.log(f"[{self._ts()}] Manual Control: {reason}")
        self._set_connected_ui(False)

    # -------------------------------------------------------------- buffer
    def _build_command_from_ui(self, include_joints=True, update_labels=True):
        """Copy the current UI values into the active command buffer."""
        cmd = self.command
        cmd[IDX_MODE] = float(OPERATING_MODE)
        if include_joints:
            cmd[IDX_JOINT] = [math.radians(j.value_deg()) for j in self.joint_controls]
        # Position mode: speed/current/end effector commands stay at zero.
        cmd[IDX_EE] = 0.0
        cmd[IDX_JOINT_SPEED] = 0.0
        cmd[IDX_EE_SPEED] = 0.0
        cmd[IDX_JOINT_CURRENT] = 0.0
        cmd[IDX_GRIPPER_POS] = self.gripper_spin.value()
        cmd[IDX_GRIPPER_CURRENT] = self.gripper_current_spin.value()
        cmd[IDX_ESTOP] = 1.0 if self.estop_latched else 0.0
        cmd[IDX_GRIPPER_LEDS] = [w.value() for w in self.gripper_led]
        cmd[IDX_BASE_LEDS] = [w.value() for w in self.base_led]
        cmd[IDX_JOINT_SPEED_LIMIT] = self.speed_limit_spin.value()
        cmd[IDX_JOINT_ACCEL_LIMIT] = self.accel_limit_spin.value()
        cmd[IDX_EE_OFFSET] = self.ee_offset_spin.value()
        cmd[IDX_COLLISION_BOX] = [w.value() for w in self.collision_box]

        if update_labels:
            for jc, rad in zip(self.joint_controls, cmd[IDX_JOINT]):
                jc.set_sent(math.degrees(rad))

    # Names of the 46 command slots, matching the QArm Research C++ send_buffer
    BUFFER_NAMES = (["operating_mode"]
                    + [f"joint_command[{i}]" for i in range(6)]
                    + [f"end_effector_command[{i}]" for i in range(6)]
                    + [f"joint_speed_command[{i}]" for i in range(6)]
                    + [f"end_effector_speed_command[{i}]" for i in range(6)]
                    + [f"joint_current_command[{i}]" for i in range(6)]
                    + ["gripper_position_command", "gripper_current_command", "estop_command",
                       "gripper_leds_red", "gripper_leds_green", "gripper_leds_blue",
                       "base_leds_red", "base_leds_green", "base_leds_blue",
                       "joint_speed_limit", "joint_acceleration_limit", "end_effector_offset",
                       "base_collision_box[0]", "base_collision_box[1]", "base_collision_box[2]"])

    def _log_buffer(self):
        """Write the exact buffer being sent, index by index, to the Console."""
        b = self._build_wire()
        names = ["(unused)"] * b.size
        for i, n in enumerate(self.BUFFER_NAMES):
            names[self.command_offset + i] = n
        if self.loopback_index >= 0:
            names[self.loopback_index] = "loopback_time (echoed model time)"
        lines = [f"  send_buffer: {b.size} x {b.dtype} = {b.nbytes} bytes"]
        for i, (name, v) in enumerate(zip(names, b)):
            lines.append(f"    [{i:2d}] {name:<34} {v: .6g}")
        self.log("\n".join(lines))

    def _build_wire(self):
        """Pack the 46 commands and the loopback time into the buffer that is sent."""
        w = self.wire
        w[:] = 0.0
        w[self.command_offset:self.command_offset + BUFFER_SIZE] = self.command
        if self.loopback_index >= 0:
            w[self.loopback_index] = self.measured_time if self.measured_time is not None else 0.0
        return w

    def _send_buffer(self):
        if self.stream is None or not self.stream.connected:
            return False
        # Read pending feedback first so the echoed model time is as fresh as possible
        self._drain_feedback()
        if self.stream is None:
            return False
        sent = self.stream.send(self._build_wire())
        if sent is None or sent < 0:
            self._close_stream("Send failed, connection lost")
            return False
        self.packets_sent += 1
        if self.packets_sent % 10 == 0 or not self.streaming:
            self.tx_label.setText(f"Packets sent: {self.packets_sent}")
        return True

    # ------------------------------------------------------------- actions
    def _on_send_clicked(self, _checked=False, confirm=True):
        """Send the staged targets. Returns True if a command was sent."""
        if not self.motion_enabled:
            QMessageBox.warning(self, "Motion disabled",
                                f"No valid Home pose in {self.cfg.path}.")
            return False
        if self.estop_latched:
            QMessageBox.warning(self, "E-Stop active",
                                "E-Stop is latched. Reset it before sending new commands.")
            return False
        targets = [jc.value_deg() for jc in self.joint_controls]
        joints = ", ".join(f"{v:.1f}" for v in targets)
        if confirm and self.confirm_first_send and not self.send_confirmed:
            reply = QMessageBox.question(
                self, "Confirm first command",
                "The arm will move to these joint angles [deg]:\n\n"
                f"[{joints}]\n\nMake sure the workspace is clear. Send?")
            if reply != QMessageBox.StandardButton.Yes:
                return False
        self._build_command_from_ui()
        self.log(f"[{self._ts()}] Manual Control: send joints [deg] = [{joints}], "
                 f"mode = {int(self.command[IDX_MODE])}")
        self._log_buffer()
        if not self._send_buffer():
            return False
        self.send_confirmed = True
        self.has_sent = True
        self.revert_btn.setEnabled(True)
        if self.stream_check.isChecked():
            self._start_streaming()
        return True

    def _send_active_command(self):
        if self.live_check.isChecked() and not self.estop_latched and self.motion_enabled:
            self._build_command_from_ui()
        self._send_buffer()

    def _start_streaming(self):
        if self.streaming:
            return
        self.streaming = True
        self._update_rate()
        self.send_timer.start()
        self.stop_btn.setEnabled(True)
        self.log(f"[{self._ts()}] Manual Control: streaming at {self.rate_spin.value()} Hz")

    def _stop_streaming(self, log=True):
        if not self.streaming:
            return
        self.send_timer.stop()
        self.streaming = False
        self.stop_btn.setEnabled(False)
        self.tx_label.setText(f"Packets sent: {self.packets_sent}")
        if log:
            self.log(f"[{self._ts()}] Manual Control: streaming stopped")

    def _update_rate(self):
        self.send_timer.setInterval(max(1, int(1000 / self.rate_spin.value())))

    def _on_estop_clicked(self):
        if not self.estop_latched:
            self.estop_latched = True
            self.command[IDX_ESTOP] = 1.0
            self._send_buffer()
            # Keep streaming so the E-Stop flag is held on the QArm side.
            if self.stream is not None and self.stream.connected:
                self._start_streaming()
            self.estop_btn.setText("RESET E-STOP")
            self.send_btn.setEnabled(False)
            self.log(f"[{self._ts()}] Manual Control: E-STOP sent")
        else:
            if self.has_sent:
                text = ("Clear the E-Stop? The arm will resume tracking the last sent "
                        "joint command.")
            else:
                text = ("Clear the E-Stop locally? No joint command has been sent yet, so "
                        "nothing is sent now; the E-Stop is released on the QArm with the "
                        "next command you send.")
            reply = QMessageBox.question(self, "Reset E-Stop", text)
            if reply != QMessageBox.StandardButton.Yes:
                return
            self.estop_latched = False
            self.command[IDX_ESTOP] = 0.0
            if self.has_sent:
                self._send_buffer()
            else:
                self._stop_streaming(log=False)
            self.estop_btn.setText("E-STOP")
            self._set_connected_ui(self.is_connected())
            self.log(f"[{self._ts()}] Manual Control: E-Stop reset")

    def _on_joint_changed(self, _value):
        # Live mode is applied by the send timer; nothing else to do here.
        pass

    # ------------------------------------------------------------ feedback
    def _on_read_toggled(self, checked):
        # Feedback keeps being received for the loopback time; this only
        # controls whether the joint display updates.
        if checked and self.is_connected():
            self.fb_status.setText("Feedback: waiting for data...")
            self.fb_status.setStyleSheet("color: #b9770e;")
        elif not checked:
            self._grey_feedback("Feedback: display off")

    def _start_feedback(self):
        self.last_fb_wall = None
        if self.read_check.isChecked():
            self.fb_status.setText("Feedback: waiting for data...")
            self.fb_status.setStyleSheet("color: #b9770e;")
        else:
            self.fb_status.setText("Feedback: display off")
        self.fb_timer.start()

    def _grey_feedback(self, text):
        self.use_current_btn.setEnabled(False)
        self.fb_status.setText(text)
        self.fb_status.setStyleSheet("color: #888087;")
        for jc in self.joint_controls:
            if self.measured_deg is None:
                jc.set_measured(None)
            else:
                jc.meas_label.setStyleSheet("color: #888087; font-weight: bold;")

    def _stop_feedback(self, text):
        self.fb_timer.stop()
        self.use_current_btn.setEnabled(False)
        self.fb_status.setText(text)
        self.fb_status.setStyleSheet("color: #888087;")
        for jc in self.joint_controls:
            if self.measured_deg is None:
                jc.set_measured(None)
            else:
                jc.meas_label.setStyleSheet("color: #888087; font-weight: bold;")

    def _drain_feedback(self):
        """Receive every packet waiting on the stream; keep the newest.

        Updates the model time used for the loopback slot. Returns the newest
        buffer, or None if nothing arrived (or the stream was closed)."""
        if not self.is_connected():
            return None
        latest = None
        for _ in range(500):  # bounded so the GUI never stalls
            try:
                flag, _ = self.stream.receive()
            except Exception as exc:
                self.log(f"Manual Control: feedback receive error: {exc}")
                flag = -1
            if flag is None or flag < 0:
                self._close_stream("Feedback receive failed, connection lost")
                return None
            if flag == 0:
                break
            # receive() overwrites receiveBuffer even when no data arrives, so copy now
            latest = np.array(self.stream.receiveBuffer, dtype=np.float64).ravel().copy()
        if latest is not None and latest.size >= int(self.fb["buffer_size"]):
            self.last_fb_wall = time.monotonic()
            self.measured_time = float(latest[int(self.fb["model_time_index"])])
            self.latest_fb = latest
            return latest
        return None

    def _poll_feedback(self):
        """Timer tick: receive feedback and refresh the display if enabled."""
        latest = self._drain_feedback()
        if not self.is_connected():
            return
        if latest is None and getattr(self, "latest_fb", None) is not None and \
                self.last_fb_wall is not None and self.read_check.isChecked():
            # A send may have drained the newest packet; show it
            if time.monotonic() - self.last_fb_wall < 0.2:
                latest = self.latest_fb
        now = time.monotonic()
        if not self.read_check.isChecked():
            return
        if latest is not None:
            self._apply_feedback(latest)
        elif self.last_fb_wall is not None and now - self.last_fb_wall > float(self.fb["stale_after_s"]):
            self.fb_status.setText(f"Feedback: no data for {now - self.last_fb_wall:.1f} s")
            self.fb_status.setStyleSheet("color: #c0392b;")
            self.use_current_btn.setEnabled(False)
            for jc in self.joint_controls:
                jc.meas_label.setStyleSheet("color: #888087; font-weight: bold;")

    def _apply_feedback(self, buf):
        i = int(self.fb["joint_angles_index"])
        offsets = self.fb["joint_offset_deg"]
        self.measured_deg = [math.degrees(float(v)) + float(o)
                             for v, o in zip(buf[i:i + 6], offsets)]
        self.measured_time = float(buf[int(self.fb["model_time_index"])])
        for jc, deg in zip(self.joint_controls, self.measured_deg):
            jc.set_measured(deg)
        grip = float(buf[int(self.fb["gripper_position_index"])])
        collision = float(buf[int(self.fb["collision_index"])]) != 0.0
        text = f"Feedback: live   t = {self.measured_time:.2f} s   gripper {grip:.0f}%"
        if collision:
            text += "   COLLISION DETECTED"
        self.fb_status.setText(text)
        self.fb_status.setStyleSheet("color: #c0392b; font-weight: bold;" if collision
                                     else "color: #27ae60;")
        self.use_current_btn.setEnabled(self.motion_enabled)

        # Seed the targets from the real pose once per connection, before any command
        if (self.fb["load_targets_on_connect"] and not self.loaded_from_feedback
                and not self.has_sent and self.motion_enabled):
            self.loaded_from_feedback = True
            if self._use_current_position(quiet=True):
                self.log(f"[{self._ts()}] Manual Control: targets set from measured position "
                         f"[{', '.join(f'{d:.1f}' for d in self.measured_deg)}]")

    def _use_current_position(self, _checked=False, quiet=False):
        """Copy the measured joint angles into the targets. Never sends anything."""
        if self.measured_deg is None:
            return False
        bad = [f"{jc.label.text()} = {d:.1f}" for jc, d in zip(self.joint_controls, self.measured_deg)
               if not jc.spin.minimum() <= d <= jc.spin.maximum()]
        if bad:
            msg = ("Measured angles are outside the slider limits, targets not changed:\n"
                   + "\n".join(bad) + "\n\nCheck joints.limits_deg and feedback.joint_offset_deg.")
            self.log(f"Manual Control: {msg}")
            if not quiet:
                QMessageBox.warning(self, "Use Current Position", msg)
            return False
        for jc, d in zip(self.joint_controls, self.measured_deg):
            jc.set_value_deg(round(d, 1))
        return True

    def _load_home_targets(self):
        if self.home_deg is None:
            return
        for jc, deg in zip(self.joint_controls, self.home_deg):
            jc.set_value_deg(deg)

    # ---------------------------------------------------------- public API
    def is_connected(self):
        return self.stream is not None and self.stream.connected

    def is_busy(self):
        """True while starting QUARC or connecting."""
        return self.preparing or (self.stream is not None and not self.stream.connected)

    def close_stream(self, reason=""):
        """Stop streaming and close the connection (public)."""
        self._close_stream(reason)

    def stop_streaming(self):
        """Stop resending commands (connection stays open)."""
        self._stop_streaming()

    def send_home(self):
        """Send the predefined Home configuration, connecting first if needed.

        Returns immediately; the outcome is reported through homeResult.
        """
        if not self.motion_enabled:
            self.homeResult.emit(False, "Home pose not set in the settings file")
            return
        if self.estop_latched:
            self.homeResult.emit(False, "E-Stop is latched, reset it first")
            return
        if BasicStream is None:
            self.homeResult.emit(False, "Stream library unavailable")
            return
        if self.is_connected():
            self._send_home_now()
            return
        self.pending_home = True
        self._request_connect()  # sends Home once connected

    def _send_home_now(self):
        self.pending_home = False
        self._load_home_targets()
        self.stream_check.setChecked(True)  # hold the Home pose
        self.log(f"[{self._ts()}] Manual Control: Home requested")
        # Home is an explicit request for a configured pose: no extra dialog
        sent = self._on_send_clicked(confirm=False)
        if sent and self.is_connected():
            self.homeResult.emit(True, "Home command sent")
        else:
            self.homeResult.emit(False, "Home command failed to send")

    def _revert_targets(self):
        for jc, rad in zip(self.joint_controls, self.command[IDX_JOINT]):
            jc.set_value_deg(math.degrees(rad))

    # ------------------------------------------------------------- helpers
    @staticmethod
    def _ts():
        return datetime.now().strftime("%H:%M:%S")

    def shutdown(self):
        """Call from the main window's closeEvent to release the stream."""
        if self.stream is not None:
            self._close_stream("Stream closed on exit")
