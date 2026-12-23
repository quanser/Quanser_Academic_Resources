"""QUARC model manager for the QAR System Utility.

Starts and quits the QUARC real-time model that provides the command stream
to the QArm. The model runs on the NVIDIA computer (network.quarc_host in
config/qarm_settings.json, "localhost" when the GUI runs there); the SBC only
runs the ROS 2 sequences. Commands run asynchronously with QProcess:

    start : quarc_run -D -r -t <quarc.target_uri> <model> -uri <quarc.model_uri>
    quit  : quarc_run -q -Q -t <quarc.target_uri> <model>
"""

import os
import shutil
import subprocess
import sys
import time

from PyQt6.QtCore import QObject, QProcess, QTimer, pyqtSignal

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))


class QuarcManager(QObject):
    """Tracks the QUARC model state and runs quarc_run start/quit commands.

    States: "stopped", "starting", "running", "stopping".
    ensure_running(callback) and quit(callback) call callback(ok, message)
    when the operation finishes. Requests made while an operation is in
    progress are queued and answered when it completes.
    """

    stateChanged = pyqtSignal(str)
    output = pyqtSignal(str)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        q = settings["quarc"]
        self.host = settings.quarc_host
        self.target_uri = settings.quarc_target_uri
        self.model_uri = settings.quarc_model_uri
        self.model_args = [settings.expand(str(a)) for a in settings["quarc"].get("model_args", [])]
        self.quarc_run = q["quarc_run"]
        self.model_name = q["model_name"]
        self.model_ext = q["model_ext"]
        self.startup_timeout_s = float(q["startup_timeout_s"])
        self.quit_timeout_s = float(q["quit_timeout_s"])
        self.quit_before_start = bool(q["quit_before_start"])
        self.state = "stopped"
        self.run_proc = None        # quarc_run -D -r (may stay attached)
        self.cmd_proc = None        # short-lived quarc_run -q
        self._start_waiters = []
        self._quit_waiters = []
        self._pending_start = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

        # Independent watchdog process that quits the model if this process
        # ends for any reason (see quarc_watchdog.py)
        self.quit_on_exit = bool(q["quit_on_exit"])
        self.watchdog = None
        if self.quit_on_exit:
            self._start_watchdog()

    # ------------------------------------------------------------ watchdog
    def _start_watchdog(self):
        script = os.path.join(SCRIPTS_DIR, "quarc_watchdog.py")
        try:
            self.watchdog = subprocess.Popen(
                [sys.executable, script, "--quarc-run", self.quarc_run,
                 "--target", self.target_uri, "--model", self.model_file,
                 "--workdir", SCRIPTS_DIR,
                 "--log", os.path.join(SCRIPTS_DIR, "quarc_watchdog.log")],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                cwd=SCRIPTS_DIR, text=True, bufsize=1,
                start_new_session=True)  # own process group: Ctrl+C does not reach it
        except Exception as exc:
            self.watchdog = None
            self._log(f"WARNING: could not start the QUARC watchdog ({exc}); the model will "
                      "not be stopped automatically if the GUI crashes")

    def _watchdog_send(self, cmd):
        if self.watchdog is None:
            return
        try:
            self.watchdog.stdin.write(cmd + "\n")
            self.watchdog.stdin.flush()
        except (OSError, ValueError):
            self._log("WARNING: QUARC watchdog is not running; restarting it")
            self.watchdog = None
            self._start_watchdog()
            if self.watchdog is not None:
                try:
                    self.watchdog.stdin.write(cmd + "\n")
                    self.watchdog.stdin.flush()
                except (OSError, ValueError):
                    pass

    # ------------------------------------------------------------ helpers
    @property
    def model_file(self):
        return self.model_name + self.model_ext

    @property
    def model_path(self):
        return os.path.join(SCRIPTS_DIR, self.model_file)

    def _log(self, text):
        self.output.emit(f"[{time.strftime('%H:%M:%S')}] QUARC: {text}")

    def _set_state(self, state):
        # Arm the watchdog as soon as a model may be running; disarm only once stopped
        if state in ("starting", "running"):
            self._watchdog_send("arm")
        elif state == "stopped":
            self._watchdog_send("disarm")
        if state != self.state:
            self.state = state
            self.stateChanged.emit(state)

    def _notify(self, which, ok, message):
        """Answer every queued callback in self._start_waiters or self._quit_waiters."""
        self._timer.stop()
        waiters = getattr(self, which)
        setattr(self, which, [])
        self._log(message)
        for cb in waiters:
            cb(ok, message)

    def _make_proc(self):
        proc = QProcess(self)
        proc.setWorkingDirectory(SCRIPTS_DIR)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda p=proc: self._relay(p))
        return proc

    def _relay(self, proc):
        text = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace").strip()
        for line in text.splitlines():
            self.output.emit(f"  quarc_run> {line}")

    def _check_tools(self):
        if shutil.which(self.quarc_run) is None:
            return f"'{self.quarc_run}' not found on PATH (is QUARC installed and sourced?)"
        if not os.path.exists(self.model_path):
            return f"Model not found: {self.model_path}"
        return None

    # --------------------------------------------------------- public API
    def is_running(self):
        return self.state == "running"

    def ensure_running(self, callback):
        """Start the model if needed, then call callback(ok, message)."""
        if self.state == "running":
            callback(True, "QUARC model already running")
            return
        self._start_waiters.append(callback)
        if self.state == "starting":
            return                      # answered when the start finishes
        if self.state == "stopping":
            self._pending_start = True  # start once the quit completes
            return

        err = self._check_tools()
        if err:
            self._notify("_start_waiters", False, err)
            return

        self._set_state("starting")
        if self.quit_before_start:
            self._log("Clearing any previous instance of the model")
            self._run_quit(start_after=True)
        else:
            self._start_model()

    def quit(self, callback):
        """Quit the model on the target, then call callback(ok, message)."""
        self._quit_waiters.append(callback)
        self._pending_start = False
        if self.state == "stopping":
            return
        if self.state == "starting":
            # Abort the start in progress
            if self.cmd_proc is not None:
                proc, self.cmd_proc = self.cmd_proc, None
                proc.finished.disconnect()
                proc.kill()
            self._kill_run_proc()
            self._notify("_start_waiters", False, "Start cancelled by quit request")
        if shutil.which(self.quarc_run) is None:
            self._kill_run_proc()
            self._set_state("stopped")
            self._notify("_quit_waiters", False,
                         f"'{self.quarc_run}' not found on PATH; could not quit model")
            return
        self._set_state("stopping")
        self._log(f"Quitting model {self.model_name} on {self.host}")
        self._run_quit(start_after=False)

    def quit_blocking(self, timeout_s=10.0):
        """Synchronous quit used when the application closes.

        Returns True if quarc_run -q completed. If it did not, the watchdog stays
        armed and runs the quit again once this process has exited."""
        self._timer.stop()
        if self.cmd_proc is not None:
            try:
                self.cmd_proc.finished.disconnect()
            except TypeError:
                pass
            self.cmd_proc.kill()
            self.cmd_proc = None
        self._kill_run_proc()
        done = False
        if shutil.which(self.quarc_run) is not None:
            proc = QProcess()
            proc.start(self.quarc_run, ["-q", "-Q", "-t", self.target_uri, self.model_file])
            done = (proc.waitForFinished(int(timeout_s * 1000)) and
                    proc.exitStatus() == QProcess.ExitStatus.NormalExit)
            if not done:
                proc.kill()
                proc.waitForFinished(1000)
        if done:
            self._set_state("stopped")      # disarms the watchdog
        else:
            self._log("quarc_run -q did not complete; the watchdog will retry after exit")
        return done

    # ----------------------------------------------------------- internals
    def _run_quit(self, start_after):
        self.cmd_proc = self._make_proc()
        self.cmd_proc.finished.connect(
            lambda code, status, sa=start_after: self._on_quit_finished(code, sa))
        self.cmd_proc.start(self.quarc_run, ["-q", "-Q", "-t", self.target_uri, self.model_file])
        self._timer.start(int(self.quit_timeout_s * 1000))

    def _on_quit_finished(self, code, start_after):
        self._timer.stop()
        self.cmd_proc = None
        self._kill_run_proc()
        if start_after:
            self._start_model()
            return
        self._set_state("stopped")
        self._notify("_quit_waiters", True, f"Model quit (quarc_run exit code {code})")
        if self._pending_start:
            self._pending_start = False
            self._set_state("starting")
            self._start_model()

    def _start_model(self):
        self._log(f"Downloading and running {self.model_name} on {self.host}")
        self.run_proc = self._make_proc()
        self.run_proc.finished.connect(self._on_run_finished)
        self.run_proc.errorOccurred.connect(self._on_run_error)
        args = ["-D", "-r", "-t", self.target_uri, self.model_file,
                "-uri", self.model_uri] + self.model_args
        self._log("quarc_run " + " ".join(args))
        self.run_proc.start(self.quarc_run, args)
        self._timer.start(int(self.startup_timeout_s * 1000))

    def _on_run_finished(self, code, status):
        self.run_proc = None
        if self.state == "starting":
            if code == 0 and status == QProcess.ExitStatus.NormalExit:
                self._set_state("running")
                self._notify("_start_waiters", True, "Model started")
            else:
                self._set_state("stopped")
                self._notify("_start_waiters", False,
                             f"Model failed to start (quarc_run exit code {code})")
        elif self.state == "running":
            # quarc_run stayed attached and has now exited: model ended
            self._set_state("stopped")
            self._log(f"quarc_run exited (code {code}); model is no longer running")

    def _on_run_error(self, error):
        if error == QProcess.ProcessError.FailedToStart and self.state == "starting":
            self.run_proc = None
            self._set_state("stopped")
            self._notify("_start_waiters", False, "Could not launch quarc_run")

    def _on_timeout(self):
        if self.state == "starting" and self.run_proc is not None:
            # quarc_run is still attached to the running model: treat as started
            self._set_state("running")
            self._notify("_start_waiters", True,
                         f"Model running (quarc_run still attached after {self.startup_timeout_s:.0f} s)")
        elif self.cmd_proc is not None:
            self._log("quarc_run -q timed out; continuing")
            self.cmd_proc.kill()  # its finished handler continues the sequence

    def _kill_run_proc(self):
        if self.run_proc is not None:
            proc, self.run_proc = self.run_proc, None
            try:
                proc.finished.disconnect()
                proc.errorOccurred.disconnect()
            except TypeError:
                pass
            if proc.state() != QProcess.ProcessState.NotRunning:
                proc.kill()
                proc.waitForFinished(2000)
