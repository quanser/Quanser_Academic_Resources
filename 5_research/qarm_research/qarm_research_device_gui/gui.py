import sys
import subprocess
import os

# Helper modules (manual control panel, Quanser stream wrapper) live in scripts/
SCRIPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

# ---------------------------------------------------------------------------
# Dependency check. Runs before PyQt6 is imported so a missing package is
# reported clearly instead of as a traceback.
#   python3 gui.py --check         run the check only and exit
#   python3 gui.py --skip-checks   start without checking (not recommended)
# ---------------------------------------------------------------------------
from check_dependencies import run_checks, format_report, errors as dep_errors

if __name__ == "__main__":
    if "--check" in sys.argv:
        _checks = run_checks()
        print(format_report(_checks))
        sys.exit(1 if dep_errors(_checks) else 0)
    if "--skip-checks" not in sys.argv:
        _checks = run_checks()
        if dep_errors(_checks):
            print(format_report(_checks, verbose=False), file=sys.stderr)
            print("\nERROR: the QAR System Utility cannot start until the missing "
                  "dependencies above are installed.\n"
                  "Run 'python3 gui.py --check' for the full report.", file=sys.stderr)
            sys.exit(1)

from PyQt6.QtWidgets import (QApplication, QMainWindow, QTabWidget, QWidget, 
                             QVBoxLayout, QHBoxLayout, QLabel, QPushButton, 
                             QGridLayout, QScrollArea, QTextEdit, QGroupBox)
from PyQt6.QtGui import QPixmap, QFont, QColor
from PyQt6.QtCore import Qt, QProcess, QTimer
from datetime import datetime

from manual_control_tab import ManualControlTab
from camera_panel import CameraPanel
from quarc_manager import QuarcManager
from settings import load_settings

# All start-up values live in config/qarm_settings.json (see scripts/settings.py).
# Use another file with:  python3 gui.py --config /path/to/file.json
# or the QAR_CONFIG environment variable.

class RobotMasterTool(QMainWindow):
    """Main application window for the QArm system utility.

    This class builds a tabbed interface with a dashboard and a console
    output tab. The dashboard contains the camera feed,
    quick actions (ROS 2 pack/unpack, stream Home), the manual joint
    control panel, and a status indicator widget.
    """
    def __init__(self, config_path=None):
        super().__init__()
        self.settings = load_settings(config_path)
        self.setWindowTitle("QAR System Utility")
        self.resize(400, 400)  # Width x Height in pixels

        # Main Tab Widget
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        # Create Tabs
        self.home_tab = QWidget()
        self.console_tab = QWidget() # Console output tab
        
        self.tabs.addTab(self.home_tab, "Dashboard")
        self.tabs.addTab(self.console_tab, "Console")

        # Track console activity
        self.console_has_activity = False
        self.script_running = False  # Track if a script is currently running
        self.status_widget = None    # Status widget reference
        self.status_indicator = None # Status indicator label
        self.status_label = None     # Status text label

        # Console first so other widgets can log during construction
        self.setup_console_tab()
        self.report_settings()
        self.run_diagnostics(startup=True)
        # QUARC model (on the NVIDIA computer) used for every non-ROS 2 command
        self.ros2_busy = False  # True while closing the stream / quitting QUARC for ROS 2
        self.ros2_script_active = False  # the running script is a ROS 2 pack/unpack
        self.ros2_unverified = False     # last ROS 2 run did not confirm ROS 2 stopped
        # ROS 2 pack/unpack session shown on the Dashboard:
        #   "idle"     ROS 2 not running; all inputs available
        #   "handover" closing the stream / quitting QUARC before ROS 2 starts
        #   "running"  ROS 2 on the SBC; only "Close ROS Connection" is active
        #   "closing"  stop sent; waiting for the SBC to confirm ROS 2 stopped
        self.ros_state = "idle"
        self.ros_action = None           # "pack" or "unpack" while ROS 2 is active
        self.process = None
        # If the SBC does not confirm the shutdown in time, drop the SSH session
        # (the SBC script still shuts ROS 2 down when its stdin closes)
        self.ros_close_timer = QTimer(self)
        self.ros_close_timer.setSingleShot(True)
        self.ros_close_timer.timeout.connect(self._on_ros_close_timeout)
        self.quarc = QuarcManager(self.settings)
        self.quarc.output.connect(self.log_from_tab)
        # Manual joint control over the QArm Research stream (shown on the Dashboard).
        # Every connection attempt first makes sure the QUARC model is running.
        self.manual_panel = ManualControlTab(self.settings, log_callback=self.log_from_tab,
                                             prepare_callback=self.prepare_quarc)
        self.setup_home_tab()
        self.refresh_controls()
        self.resize(1200, 800)  # Dashboard holds the manual control panel
        if not self.settings.motion_enabled:
            self.update_status_indicator(
                "ready", "Motion disabled: set joints.home_deg in config/qarm_settings.json")
        if self.settings.errors or self.settings.warnings:
            self.indicate_console_activity()
        if self.settings.errors:
            # Show settings problems up front instead of only in the Console tab
            QTimer.singleShot(0, self.show_settings_errors)

        # Connect tab change signal to clear activity indicator
        self.tabs.currentChanged.connect(self.on_tab_changed)

    def setup_home_tab(self):
        """Build the combined dashboard tab.

        Left column: camera feed and quick actions (ROS 2 pack/unpack,
        stream Home, network check). Right column: manual joint control
        panel (stream connection, joint targets, send / E-Stop).
        The status widget runs along the bottom.
        """
        main_layout = QVBoxLayout(self.home_tab)

        # Top section: left column (image + actions) and manual control panel
        top_widget = QWidget()
        layout = QHBoxLayout(top_widget)

        # Left column ----------------------------------------------------
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)

        # Camera feed (shows the QAR device image while the camera is stopped)
        image_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "images", "QAR.png")
        self.camera_panel = CameraPanel(self.settings, log_callback=self.log_from_tab,
                                        placeholder_pixmap=QPixmap(image_path))
        left_layout.addWidget(self.camera_panel)

        # Quick actions
        # Each entry: (label, kind, target)
        #   kind "script" -> run a local script (ROS 2 pack/unpack, network test)
        #   kind "home"   -> send the predefined Home configuration over the stream
        button_container = QGroupBox("Quick Actions")
        grid = QGridLayout()
        # Stream application (QUARC model on the NVIDIA computer): full-width
        # toggle on the first row. Its label follows the QUARC state.
        self.quarc_btn = QPushButton("Start Stream App")
        self.quarc_btn.setMinimumHeight(50)
        self.quarc_btn.setFont(QFont("Arial", 10, QFont.Weight.Bold))
        self.quarc_btn.setToolTip("Start or stop the QUARC stream application")
        self.quarc_btn.clicked.connect(self.toggle_stream_app)
        grid.addWidget(self.quarc_btn, 0, 0, 1, 2)

        # ROS 2 runs on the QArm's SBC (network.qarm_sbc_ip). Pressing Pack or
        # Unpack starts the sequence; the same button then becomes
        # "Close ROS Connection" and stops ROS 2 when pressed.
        self.ros_labels = {"unpack": "Unpack (ROS 2)", "pack": "Pack (ROS 2)"}
        self.ros_buttons = {}
        actions = [
            (self.ros_labels["unpack"], "ros2", "unpack"),
            (self.ros_labels["pack"], "ros2", "pack"),
            ("Check Network", "script",
             f"network_test.sh --sbc {self.settings.sbc_ip} --quarc-host {self.settings.quarc_host} "
             f"--stream-port {self.settings.stream_host_port[1]}"),
        ]
        for i, (name, kind, target) in enumerate(actions):
            btn = QPushButton(name)
            btn.setMinimumHeight(50)
            btn.setFont(QFont("Arial", 10, QFont.Weight.Bold))
            if kind == "ros2":
                self.ros_buttons[target] = btn
                btn.clicked.connect(lambda checked, a=target: self.on_ros_button(a))
            else:
                self.network_btn = btn
                btn.clicked.connect(lambda checked, s=target: self.run_local_script(s))
            if i == len(actions) - 1 and len(actions) % 2 == 1:
                grid.addWidget(btn, 1 + i // 2, 0, 1, 2)  # odd one out spans the full row
            else:
                grid.addWidget(btn, 1 + i // 2, i % 2)  # 2 buttons per row, below the stream app
        button_container.setLayout(grid)
        left_layout.addWidget(button_container)
        left_layout.addStretch()

        # Right column: manual joint control panel -------------------------
        self.manual_panel.homeResult.connect(self.on_home_result)

        layout.addWidget(left_widget, 1)
        layout.addWidget(self.manual_panel, 2)
        main_layout.addWidget(top_widget, 1)

        # Status indicator at the bottom
        self.setup_status_widget()
        main_layout.addWidget(self.status_widget)

    # ------------------------------------------------------------------
    # QUARC / ROS 2 hand-over
    # ------------------------------------------------------------------
    def confirm_ros2_stopped(self):
        """If the last ROS 2 run did not verify that ROS 2 stopped, ask before
        letting the QUARC stream app talk to the arm. Returns True to proceed."""
        if not self.ros2_unverified:
            return True
        from PyQt6.QtWidgets import QMessageBox
        reply = QMessageBox.warning(
            self, "ROS 2 may still be running",
            "The last ROS 2 pack/unpack did not confirm that ROS 2 stopped.\n\n"
            "If ROS 2 is still running on the SBC, it and the QUARC stream app would both "
            "command the arm.\n\nCheck that the 'open_manipulator' container is stopped "
            "(docker ps on the SBC). Start the stream app anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            self.ros2_unverified = False
            self.log_from_tab("User confirmed ROS 2 is stopped; continuing")
            return True
        return False

    def prepare_quarc(self, done):
        """Called by the manual panel before it connects: make sure the
        QUARC model is running (start it if not), then call done(ok, msg)."""
        if self.ros2_busy or self.script_running:
            done(False, "a ROS 2 / script action is in progress")
            return
        if not self.quarc.is_running() and not self.confirm_ros2_stopped():
            done(False, "ROS 2 shutdown not verified; stream app not started")
            return
        if self.quarc.is_running():
            self.quarc.ensure_running(done)
            return
        self.update_status_indicator("running", "Starting QUARC model")

        def _finished(ok, message):
            if ok:
                self.update_status_indicator("completed", message)
            else:
                self.update_status_indicator("ready", f"QUARC: {message}")
            done(ok, message)
        self.quarc.ensure_running(_finished)

    def on_ros_button(self, action):
        """Pack/Unpack button: start that ROS 2 sequence, or, while it is
        running, close the ROS connection."""
        if self.ros_state == "running" and action == self.ros_action:
            self.close_ros_connection()
        elif self.ros_state == "idle":
            self.run_ros2_sequence(action)

    def run_ros2_sequence(self, action):
        """Hand the arm over to ROS 2: close the stream, quit the QUARC
        model, then run the ROS 2 pack/unpack script on the SBC. ROS 2 keeps
        running until Close ROS Connection is pressed."""
        if self.script_running or self.ros2_busy or self.ros_state != "idle":
            self.append_to_console("ROS 2 request ignored: another action is still running")
            return
        command_string = (f"remote_command.sh --address {self.settings.sbc_ip} "
                          f"{action} --stop-on-stdin")
        self.ros2_busy = True
        self.ros_action = action
        self.set_ros_state("handover")
        self.update_status_indicator("running", "Handing over to ROS 2")
        self.log_from_tab(f"\n[{datetime.now().strftime('%H:%M:%S')}] ROS 2 requested "
                          f"({command_string}): closing stream and quitting QUARC")
        self.manual_panel.close_stream("Stream closed for ROS 2 sequence")
        self.quarc.quit(lambda ok, msg, c=command_string: self._after_quarc_quit(c, ok, msg))

    def _after_quarc_quit(self, command_string, ok, message):
        self.ros2_busy = False
        if not ok:
            # Do not start ROS 2 while the QUARC model may still be driving the arm
            self.update_status_indicator("ready", f"ROS 2 aborted: {message}")
            self.log_from_tab(f"ROS 2 sequence aborted, QUARC quit failed: {message}")
            self.set_ros_state("idle")
            return
        self.ros2_script_active = True
        self.run_local_script(command_string, keep_stdin=True)
        if not self.script_running:      # script failed to launch
            self.ros2_script_active = False
            self.set_ros_state("idle")
            return
        self.set_ros_state("running")
        self.update_status_indicator(
            "running", f"ROS 2 {self.ros_action} active - press Close ROS Connection when done")

    def close_ros_connection(self):
        """Ask the SBC script to shut ROS 2 down (it then verifies the stop)."""
        if self.ros_state != "running":
            return
        self.set_ros_state("closing")
        self.update_status_indicator("running", "Closing ROS connection")
        self.log_from_tab(f"\n[{datetime.now().strftime('%H:%M:%S')}] Close ROS Connection: "
                          "asking the SBC to shut ROS 2 down")
        self._send_ros_stop()
        self.ros_close_timer.start(60000)

    def _send_ros_stop(self):
        """Write "stop" to the SBC script's stdin (forwarded by ssh), then close
        stdin; end-of-file alone also stops it."""
        proc = self.process
        if proc is None or proc.state() == QProcess.ProcessState.NotRunning:
            return
        proc.write(b"stop\n")
        proc.waitForBytesWritten(1000)
        proc.closeWriteChannel()

    def _on_ros_close_timeout(self):
        """The SBC did not confirm the shutdown within 60 s: end the SSH session."""
        if self.ros_state == "closing" and self.process is not None \
                and self.process.state() != QProcess.ProcessState.NotRunning:
            self.log_from_tab("No confirmation from the SBC after 60 s; closing the SSH session. "
                              "ROS 2 shutdown is NOT verified.")
            self.process.kill()

    def set_ros_state(self, state):
        self.ros_state = state
        if state == "idle":
            self.ros_action = None
            self.ros_close_timer.stop()
        self.refresh_controls()

    def refresh_controls(self):
        """Enable or grey out Dashboard inputs. While ROS 2 is active, only the
        Close ROS Connection button is usable (the camera feed stays available)."""
        if not hasattr(self, "ros_buttons"):
            return
        ros_active = self.ros_state != "idle"
        busy = self.script_running or self.ros2_busy
        self.manual_panel.setEnabled(not ros_active)
        self.quarc_btn.setEnabled(not ros_active and not busy
                                  and self.quarc.state in ("stopped", "running"))
        self.network_btn.setEnabled(not ros_active and not busy)
        for action, btn in self.ros_buttons.items():
            if action == self.ros_action and ros_active:
                text = {"handover": "Starting ROS 2...",
                        "running": "Close ROS Connection",
                        "closing": "Closing ROS Connection..."}[self.ros_state]
                btn.setText(text)
                btn.setEnabled(self.ros_state == "running")
            else:
                btn.setText(self.ros_labels[action])
                btn.setEnabled(not ros_active and not busy)

    def toggle_stream_app(self):
        """Manually start or stop the QUARC stream application."""
        if self.script_running or self.ros2_busy:
            self.append_to_console("Stream app request ignored: a ROS 2 / script action is running")
            return
        if self.quarc.state == "stopped":
            if not self.confirm_ros2_stopped():
                return
            self.update_status_indicator("running", "Starting stream application")
            self.quarc.ensure_running(self._on_stream_app_result)
        elif self.quarc.state == "running":
            # Stop commanding the arm before the application goes away
            self.manual_panel.close_stream("Stream closed: stream application stopped")
            self.update_status_indicator("running", "Stopping stream application")
            self.quarc.quit(self._on_stream_app_result)

    def _on_stream_app_result(self, ok, message):
        if ok:
            self.update_status_indicator("completed", message)
        else:
            self.update_status_indicator("ready", f"Stream app: {message}")

    def on_quarc_state(self, state):
        colors = {"running": "#27ae60", "starting": "#f1c40f",
                  "stopping": "#f1c40f", "stopped": "#bdc3c7"}
        labels = {"stopped": "Start Stream App", "running": "Stop Stream App",
                  "starting": "Starting Stream App...", "stopping": "Stopping Stream App..."}
        self.quarc_btn.setText(labels.get(state, "Start Stream App"))
        self.refresh_controls()
        self.quarc_label.setText(f"QUARC: {state}")
        self.quarc_label.setStyleSheet(
            f"QLabel {{ color: {colors.get(state, 'white')}; font-size: 13px; font-weight: bold; }}")

    def report_settings(self):
        """Log where the settings came from and any problems found."""
        s = self.settings
        self.append_to_console(f"Settings: {s.path}")
        self.append_to_console(f"  QArm SBC (ROS 2): {s.sbc_ip}   QUARC host: {s.quarc_host}   "
                               f"stream: {s.stream_uri}")
        if s.motion_enabled:
            self.append_to_console(f"  Home pose [deg]: {s.home_deg}")
        for w in s.warnings:
            self.append_to_console(f"  WARNING: {w}")
        for e in s.errors:
            self.append_to_console(f"  ERROR: {e}")
        if not s.motion_enabled:
            self.append_to_console("  Motion commands (Home, Send Command) are DISABLED "
                                   "until joints.home_deg is set.")

    def show_settings_errors(self):
        """Pop up a summary of settings-file errors at start-up."""
        from PyQt6.QtWidgets import QMessageBox
        text = "\n".join(f"- {e}" for e in self.settings.errors)
        if not self.settings.motion_enabled:
            text += "\n\nHome and Send Command are disabled until this is fixed."
        QMessageBox.warning(self, "Settings problem",
                            f"Problems in {self.settings.path}:\n\n{text}\n\n"
                            "Edit the file and restart the GUI.")

    def home_arm(self):
        """Send the predefined Home configuration over the QArm stream
        (starts the QUARC model and connects first if needed)."""
        if self.script_running or self.ros2_busy:
            self.append_to_console("Home ignored: a ROS 2 / script action is still running")
            return
        self.update_status_indicator("running", "Home (stream)")
        self.manual_panel.send_home()

    def on_home_result(self, success, message):
        """Update the status widget when the Home request finishes."""
        if success:
            self.update_status_indicator("completed", message)
        else:
            self.update_status_indicator("ready", f"Home failed: {message}")
            self.log_from_tab(f"Home failed: {message}")

    def setup_status_widget(self):
        """Setup the status indicator widget.

        The status widget shows current script activity and contains:
        - a colored indicator circle
        - a text label describing the current state
        """
        self.status_widget = QWidget()
        self.status_widget.setObjectName("statusWidget")
        self.status_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.status_widget.setFixedHeight(60)
        self.status_widget.setStyleSheet("""
            QWidget#statusWidget {
                background-color: #82090e;
                border-radius: 10px;
                margin: 5px;
            }
        """)
        
        layout = QHBoxLayout(self.status_widget)
        
        # Status indicator circle
        self.status_indicator = QLabel()
        self.status_indicator.setFixedSize(30, 30)
        self.status_indicator.setStyleSheet("""
            QLabel {
                background-color: #ffffff;
                border-radius: 15px;
                border: 2px solid #543b3d;
            }
        """)
        layout.addWidget(self.status_indicator)
        
        # Status text
        self.status_label = QLabel("Ready - No script running")
        self.status_label.setStyleSheet("""
            QLabel {
                color: white;
                font-size: 14px;
                font-weight: bold;
            }
        """)
        layout.addWidget(self.status_label)
        
        layout.addStretch()

        # QUARC model state on the right of the status bar
        self.quarc_label = QLabel()
        layout.addWidget(self.quarc_label)
        self.on_quarc_state(self.quarc.state)
        self.quarc.stateChanged.connect(self.on_quarc_state)

    def update_status_indicator(self, status, message):
        """Update the status indicator color and message."""
        if self.status_indicator is None or self.status_label is None:
            return  # Status widget not initialized yet
            
        if status == "running":
            self.status_indicator.setStyleSheet("""
                QLabel {
                    background-color: #e74c3c;
                    border-radius: 15px;
                    border: 2px solid #c0392b;
                }
            """)
            self.status_label.setText(f"Running: {message}")
        elif status == "completed":
            self.status_indicator.setStyleSheet("""
                QLabel {
                    background-color: #27ae60;
                    border-radius: 15px;
                    border: 2px solid #229954;
                }
            """)
            self.status_label.setText("Completed - Ready for next command")
            # Auto-reset to neutral after 3 seconds
            QTimer.singleShot(3000, lambda: self.update_status_indicator("ready", "Ready - No script running"))
        else:  # ready
            self.status_indicator.setStyleSheet("""
                QLabel {
                    background-color: #ffdddd;
                    border-radius: 15px;
                    border: 2px solid #ff9999;
                }
            """)
            self.status_label.setText(message)

    def setup_console_tab(self):
        """Create the console tab UI components.

        The console tab displays captured process output and includes
        a button to clear the console contents.
        """
        layout = QVBoxLayout(self.console_tab)
        
        # Console output text area
        # - console_output shows stdout/stderr from executed scripts
        self.console_output = QTextEdit()
        self.console_output.setReadOnly(True)
        self.console_output.setFont(QFont("Consolas", 10))
        self.console_output.setStyleSheet("background-color: #1e1e1e; color: #ffffff; border: 1px solid #333;")
        
        # Clear console button
        clear_btn = QPushButton("Clear Console")
        clear_btn.clicked.connect(self.clear_console)
        
        # Run the dependency check again on demand
        diag_btn = QPushButton("Run Diagnostics")
        diag_btn.clicked.connect(lambda: self.run_diagnostics(startup=False))

        # Add widgets to layout
        layout.addWidget(QLabel("Script Execution Console:"))
        layout.addWidget(self.console_output)
        buttons = QHBoxLayout()
        buttons.addWidget(clear_btn)
        buttons.addWidget(diag_btn)
        buttons.addStretch()
        layout.addLayout(buttons)

    def run_diagnostics(self, startup=False):
        """Run the dependency check and write the result to the console.

        At start-up only problems are listed; the button prints the full report.
        """
        checks = run_checks()
        problems = [c for c in checks if c.status != "OK"]
        if startup and not problems:
            self.append_to_console("Dependency check: all dependencies found.")
            return
        self.append_to_console("")
        self.append_to_console(format_report(checks, verbose=not startup))
        if problems:
            self.indicate_console_activity()

    def run_local_script(self, command_string, keep_stdin=False):
        """Runs a script/command from the scripts folder and displays its
        output in the console.

        Launches a shell or Python script with QProcess, captures stdout and
        stderr, and updates the status indicator during execution. With
        keep_stdin the process's stdin stays open (the ROS 2 sequence reads its
        stop request from it); otherwise it is closed right away.
        """
        if self.script_running:
            return  # Prevent multiple scripts from running simultaneously
        
        # Parse the command string - it can be just a script name or script with arguments
        parts = command_string.split()
        script_name = parts[0]
        args = parts[1:] if len(parts) > 1 else []
        
        # Scripts live next to this file, whatever the current directory is
        script_path = os.path.join(SCRIPTS_DIR, os.path.basename(script_name))
        
        if os.path.exists(script_path):
            try:
                # Mark script as running and show status
                self.script_running = True
                self.update_status_indicator("running", script_name)
                
                # Log the execution start
                self.append_to_console(f"\n{'='*50}")
                self.append_to_console(f"Executing: {command_string}")
                self.append_to_console(f"Path: {script_path}")
                if args:
                    self.append_to_console(f"Arguments: {' '.join(args)}")
                self.append_to_console(f"Time: {datetime.now().strftime('%H:%M:%S')}")
                self.append_to_console(f"{'='*50}\n")
                
                # Indicate there's new console output available
                self.indicate_console_activity()
                
                # Use QProcess to capture output
                self.process = QProcess()
                self.process.setWorkingDirectory(os.path.dirname(script_path))
                self.process.readyReadStandardOutput.connect(self.handle_stdout)
                self.process.readyReadStandardError.connect(self.handle_stderr)
                self.process.finished.connect(self.process_finished)
                
                # Start the process based on file type
                if script_name.endswith('.sh'):
                    self.process.start("bash", [script_path] + args)
                elif script_name.endswith('.py'):
                    self.process.start(sys.executable, [script_path] + args)
                else:
                    self.append_to_console(f"Error: Unsupported file type for {script_name}")
                    self.script_running = False
                    self.update_status_indicator("ready", "Ready - No script running")
                    self.refresh_controls()
                    return
                if not keep_stdin:
                    self.process.closeWriteChannel()
                self.refresh_controls()

            except Exception as e:
                self.append_to_console(f"Error starting script: {e}")
                self.script_running = False
                self.update_status_indicator("ready", "Ready - No script running")
                self.refresh_controls()
        else:
            self.append_to_console(f"Error: File not found: {script_path}")

    def handle_stdout(self):
        """Read and append standard output from the running process."""
        data = self.process.readAllStandardOutput()
        output = bytes(data).decode('utf-8', errors='replace')
        if output.strip():
            self.append_to_console(output.strip())

    def handle_stderr(self):
        """Read and append standard error from the running process."""
        data = self.process.readAllStandardError()
        error = bytes(data).decode('utf-8', errors='replace')
        if error.strip():
            self.append_to_console(f"ERROR: {error.strip()}")

    def process_finished(self):
        """Handle process completion and update status accordingly."""
        exit_code = self.process.exitCode()
        crashed = self.process.exitStatus() != QProcess.ExitStatus.NormalExit
        self.append_to_console(f"\nProcess finished with exit code: {exit_code}")
        self.append_to_console("-" * 50)

        # Mark script as finished and update status
        self.script_running = False
        if self.ros2_script_active:
            # move_qarm_research.py exits 0 only once ROS 2 is verified stopped
            self.ros2_script_active = False
            self.set_ros_state("idle")
            if exit_code == 0 and not crashed:
                self.ros2_unverified = False
                self.update_status_indicator("completed", "ROS 2 sequence done, ROS 2 stopped (verified)")
            else:
                self.ros2_unverified = True
                self.update_status_indicator(
                    "ready", "WARNING: ROS 2 shutdown NOT verified - it may still control the arm")
                self.log_from_tab("WARNING: the ROS 2 sequence did not confirm that ROS 2 stopped "
                                  f"(exit code {exit_code}). Check the 'open_manipulator' container "
                                  "on the SBC before starting the stream app.")
            return
        self.refresh_controls()
        self.update_status_indicator("completed", f"Script completed (exit code: {exit_code})")

    def append_to_console(self, text):
        """Append text to the console output and scroll to the bottom."""
        self.console_output.append(text)
        # Auto-scroll to bottom
        scrollbar = self.console_output.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def console_index(self):
        """Return the current index of the console tab."""
        return self.tabs.indexOf(self.console_tab)

    def log_from_tab(self, text):
        """Log a message from another tab to the console and flag activity."""
        self.append_to_console(text)
        if self.tabs.currentIndex() != self.console_index():
            self.indicate_console_activity()

    def shutdown_all(self):
        """Stop streaming, close the camera and quit the QUARC model.

        Safe to call more than once; runs on window close, app quit, Ctrl+C,
        SIGTERM and SIGHUP. If the process dies without getting here (kill -9,
        crash), the separate QUARC watchdog process quits the model instead."""
        if getattr(self, "_shut_down", False):
            return
        self._shut_down = True
        if self.ros2_script_active and self.process is not None \
                and self.process.state() != QProcess.ProcessState.NotRunning:
            # Ask the SBC to stop ROS 2 and wait for its verification. If this
            # times out, closing the SSH session still makes the SBC stop ROS 2.
            print("Closing the ROS connection on the SBC...", file=sys.stderr)
            self._send_ros_stop()
            if not self.process.waitForFinished(45000):
                print("No confirmation from the SBC; ROS 2 shutdown not verified",
                      file=sys.stderr)
                self.process.kill()
        for step in (self.manual_panel.shutdown, self.camera_panel.shutdown):
            try:
                step()
            except Exception as exc:
                print(f"Shutdown step failed: {exc}", file=sys.stderr)
        if self.settings["quarc"]["quit_on_exit"] and self.quarc.state != "stopped":
            print("Stopping the QUARC model...", file=sys.stderr)
            self.quarc.quit_blocking()

    def closeEvent(self, event):
        """Close the QArm stream and stop the QUARC model when the window closes."""
        self.shutdown_all()
        super().closeEvent(event)

    def clear_console(self):
        """Clear the console output display."""
        self.console_output.clear()

    def indicate_console_activity(self):
        """Update the console tab label to show new output activity."""
        if not self.console_has_activity:
            self.console_has_activity = True
            # Update tab text to show activity indicator
            self.tabs.setTabText(self.console_index(), "Console •")
            # Optional: Change tab color to indicate activity
            self.tabs.tabBar().setTabTextColor(self.console_index(), QColor("#676d71"))

    def clear_console_activity(self):
        """Reset the console activity indicator when the tab is viewed."""
        if self.console_has_activity:
            self.console_has_activity = False
            self.tabs.setTabText(self.console_index(), "Console")
            self.tabs.tabBar().setTabTextColor(self.console_index(), QColor())  # Reset to default color

    def on_tab_changed(self, index):
        """Handle tab change events and clear activity when console is opened."""
        if index == self.console_index():  # Console tab
            self.clear_console_activity()

if __name__ == "__main__":
    app = QApplication(sys.argv)
    # Apply a dark theme (optional)
    # Buttons: padding keeps labels clear of the edges; disabled buttons get a
    # light grey background so their label stays readable.
    app.setStyleSheet("QPushButton { background-color: #82090e; color: white; border-radius: 5px; "
                      "padding: 6px 14px; } "
                      "QPushButton:hover { background-color: #888087; } "
                      "QPushButton:disabled { background-color: #e4dcdd; color: #6f6264; } "
                      "QGroupBox { font-weight: bold; border: 2px solid #888087; border-radius: 5px; margin-top: 1ex; } "
                      "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px 0 5px; }")
    config_path = None
    if "--config" in sys.argv:
        idx = sys.argv.index("--config")
        if idx + 1 < len(sys.argv):
            config_path = sys.argv[idx + 1]
    window = RobotMasterTool(config_path)
    app.aboutToQuit.connect(window.shutdown_all)

    # Ctrl+C (SIGINT), kill (SIGTERM) and closing the terminal (SIGHUP) all go
    # through the same clean shutdown as closing the window.
    import signal

    def _on_signal(signum, _frame):
        print(f"\nReceived {signal.Signals(signum).name}: shutting down", file=sys.stderr)
        window.shutdown_all()
        app.quit()

    for _sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if _sig is not None:
            signal.signal(_sig, _on_signal)
    # Python only runs signal handlers when it gets control; this timer hands it
    # control a few times a second while Qt's event loop is running.
    _signal_timer = QTimer()
    _signal_timer.timeout.connect(lambda: None)
    _signal_timer.start(200)

    window.show()
    sys.exit(app.exec())