#!/usr/bin/env python3
"""Dependency diagnostics for the QAR System Utility.

Uses only the Python standard library, so it runs (and reports) even when
PyQt6 or the Quanser packages are missing.

    python3 scripts/check_dependencies.py      # print the report, exit 1 on errors

gui.py runs the same checks at start-up and refuses to start if any
REQUIRED item is missing. OPTIONAL items only produce warnings (for example,
the camera feed is disabled without quanser.multimedia).
"""

import ctypes.util
import importlib
import os
import platform
import re
import shutil
import sys

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(SCRIPTS_DIR)

MIN_PYTHON = (3, 8)

QUANSER_HINT = ("Install the Quanser Python API from the Quanser SDK (on Linux it is "
                "provided as Debian packages): "
                "https://docs.quanser.com/quarc/documentation/python/installation.html")

# python3-pyqt6 is only packaged by apt on Ubuntu 23.04+. On Ubuntu 20.04/22.04
# (including NVIDIA Jetson, arm64) install the pip wheel into the system python3
# so it can still see the Quanser packages (do not use an isolated venv).
# Newer PyQt6 releases (6.8+) only ship arm64 wheels for glibc 2.39 (Ubuntu 24.04);
# on 20.04/22.04 pip would fall back to a source build that needs a full Qt 6 SDK.
PYQT6_HINT = ("python3 -m pip install --user --upgrade pip && "
              "python3 -m pip install --user --only-binary=:all: "
              "\"PyQt6==6.7.1\" \"PyQt6-Qt6==6.7.3\"   "
              "(apt package python3-pyqt6 exists only on Ubuntu 23.04+)")

OK, WARN, ERROR = "OK", "WARN", "ERROR"


class Check:
    def __init__(self, group, name, status, detail="", fix=""):
        self.group = group
        self.name = name
        self.status = status
        self.detail = detail
        self.fix = fix


def _import(module, attr=None):
    """Try to import module (and optionally an attribute). Returns error text or None."""
    try:
        mod = importlib.import_module(module)
        if attr is not None and not hasattr(mod, attr):
            return f"{module} has no attribute {attr}"
        return None
    except Exception as exc:  # ImportError, or a native library failing to load
        return f"{type(exc).__name__}: {exc}"


def _module_check(checks, group, module, required, fix, attr=None, label=None):
    err = _import(module, attr)
    name = label or module
    if err is None:
        checks.append(Check(group, name, OK))
    else:
        checks.append(Check(group, name, ERROR if required else WARN, err, fix))
    return err is None


def _file_check(checks, group, name, path, required, fix):
    if os.path.exists(path):
        checks.append(Check(group, name, OK, path))
        return True
    checks.append(Check(group, name, ERROR if required else WARN, f"not found: {path}", fix))
    return False


def _tool_check(checks, group, tool, required, fix):
    path = shutil.which(tool)
    if path:
        checks.append(Check(group, tool, OK, path))
        return True
    checks.append(Check(group, tool, ERROR if required else WARN, "not found on PATH", fix))
    return False


def _load_settings():
    if SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, SCRIPTS_DIR)
    try:
        from settings import load_settings
        return load_settings()
    except Exception:
        return None


def run_checks():
    """Run every check and return a list of Check objects."""
    checks = []

    # -- Python ------------------------------------------------------------
    ver = sys.version_info
    ok = (ver.major, ver.minor) >= MIN_PYTHON
    checks.append(Check("Python", f"Python {ver.major}.{ver.minor}.{ver.micro}",
                        OK if ok else ERROR,
                        "" if ok else f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ is required",
                        "Run the GUI with python3 (3.8 or newer)."))

    # -- Python packages: GUI ------------------------------------------------
    have_qt = _module_check(checks, "Python packages", "PyQt6.QtWidgets", True,
                            PYQT6_HINT, label="PyQt6")
    qpa = os.environ.get("QT_QPA_PLATFORM", "xcb")
    if have_qt and platform.system() == "Linux" and qpa.startswith("xcb"):
        # Qt 6.5+ needs libxcb-cursor for its default X11 (xcb) platform plugin;
        # without it the GUI fails with "Could not load the Qt platform plugin xcb".
        if ctypes.util.find_library("xcb-cursor") is None:
            checks.append(Check("Python packages", "libxcb-cursor0 (Qt X11 plugin)", ERROR,
                                "library not found",
                                "sudo apt install libxcb-cursor0"))
        else:
            checks.append(Check("Python packages", "libxcb-cursor0 (Qt X11 plugin)", OK))
    _module_check(checks, "Python packages", "numpy", True,
                  "pip install numpy   (or: sudo apt install python3-numpy)")

    # -- Quanser packages ----------------------------------------------------
    have_comm = _module_check(checks, "Quanser API", "quanser.communications", True,
                              QUANSER_HINT + "  (needed for the QArm command stream)")
    if have_comm:
        timeout_ok = (_import("quanser.common", "Timeout") is None or
                      _import("quanser.communications", "Timeout") is None)
        checks.append(Check("Quanser API", "Timeout (quanser.common)", OK if timeout_ok else ERROR,
                            "" if timeout_ok else "Timeout class not found", QUANSER_HINT))
    _module_check(checks, "Quanser API", "quanser.multimedia", False,
                  QUANSER_HINT + "  (needed only for the camera feed)")

    # -- PAL wrappers (installed pal package or local copies) -----------------
    # The wrapper is actually imported, which also exercises the Quanser API.
    if SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, SCRIPTS_DIR)
    for wrapper, cls, required in (("stream", "BasicStream", True), ("vision", "Camera3D", False)):
        what = "command stream" if wrapper == "stream" else "camera feed"
        if _import(f"pal.utilities.{wrapper}", cls) is None:
            checks.append(Check("PAL wrappers", f"{wrapper}.py", OK, f"pal.utilities.{wrapper}"))
            continue
        local = os.path.join(SCRIPTS_DIR, f"{wrapper}.py")
        if not os.path.exists(local):
            checks.append(Check("PAL wrappers", f"{wrapper}.py", ERROR if required else WARN,
                                f"not found: {local}",
                                f"Copy {wrapper}.py from Quanser_Academic_Resources "
                                "(0_libraries/python/pal/utilities) into the scripts folder."))
            continue
        err = _import(wrapper, cls)
        if err is None:
            checks.append(Check("PAL wrappers", f"{wrapper}.py", OK, local))
        else:
            checks.append(Check("PAL wrappers", f"{wrapper}.py", ERROR if required else WARN,
                                f"fails to load ({err})",
                                QUANSER_HINT + f"  (needed for the {what})"))

    # -- Settings --------------------------------------------------------------
    settings = _load_settings()
    if settings is None:
        checks.append(Check("Settings", "settings.py", ERROR, "could not load scripts/settings.py",
                            "Restore scripts/settings.py."))
    else:
        exists = os.path.exists(settings.path)
        checks.append(Check("Settings", "qarm_settings.json", OK if exists else ERROR,
                            settings.path, "Restore config/qarm_settings.json."))
        for err in settings.errors:
            if "not found" in err:
                continue
            # Invalid Home pose only disables motion; the GUI still starts
            checks.append(Check("Settings", "settings value", WARN, err,
                                "Edit config/qarm_settings.json."))

    # -- QUARC stream application (NVIDIA computer) ---------------------------
    quarc_run = settings["quarc"]["quarc_run"] if settings else "quarc_run"
    _tool_check(checks, "QUARC stream app", quarc_run, True,
                "Install QUARC for Linux on this computer and make sure quarc_run is on "
                "PATH for the user that launches the GUI.")
    if settings:
        model = settings["quarc"]["model_name"] + settings["quarc"]["model_ext"]
        _file_check(checks, "QUARC stream app", "QUARC model", os.path.join(SCRIPTS_DIR, model),
                    True, "Copy the compiled QUARC model into the scripts folder, or fix "
                          "quarc.model_name / quarc.model_ext in the settings file.")

    # -- ROS 2 sequence (runs on the SBC over SSH) ------------------------------
    for tool in ("bash", "ssh", "scp"):
        _tool_check(checks, "ROS 2 pack/unpack", tool, True,
                    "sudo apt install openssh-client" if tool != "bash" else "Install bash.")
    remote = os.path.join(SCRIPTS_DIR, "remote_command.sh")
    if _file_check(checks, "ROS 2 pack/unpack", "remote_command.sh", remote, True,
                   "Restore scripts/remote_command.sh."):
        try:
            text = open(remote, encoding="utf-8", errors="replace").read()
            m = re.search(r"^KEY=(\S+)", text, re.MULTILINE)
            if m:
                key = os.path.expanduser(m.group(1).strip("\"'"))
                _file_check(checks, "ROS 2 pack/unpack", "SSH key for the SBC", key, False,
                            "Create the key or update KEY= in scripts/remote_command.sh.")
        except OSError:
            pass
    _file_check(checks, "ROS 2 pack/unpack", "move_qarm_research.py",
                os.path.join(SCRIPTS_DIR, "move_qarm_research.py"), True,
                "Restore scripts/move_qarm_research.py.")

    # -- Cosmetic --------------------------------------------------------------
    _file_check(checks, "Other", "images/QAR.png", os.path.join(PROJECT_DIR, "images", "QAR.png"),
                False, "Add images/QAR.png (shown when the camera is stopped).")
    return checks


def errors(checks):
    return [c for c in checks if c.status == ERROR]


def warnings(checks):
    return [c for c in checks if c.status == WARN]


def format_report(checks, verbose=True):
    """Text report. verbose=False lists only problems."""
    lines = ["QAR System Utility - dependency check", "=" * 50]
    group = None
    for c in checks:
        if not verbose and c.status == OK:
            continue
        if c.group != group:
            group = c.group
            lines.append(f"\n[{group}]")
        line = f"  {c.status:<5}  {c.name}"
        if c.detail and (verbose or c.status != OK):
            line += f"  -  {c.detail}"
        lines.append(line)
        if c.status != OK and c.fix:
            lines.append(f"         fix: {c.fix}")
    errs, warns = errors(checks), warnings(checks)
    lines.append("")
    lines.append("=" * 50)
    if errs:
        lines.append(f"MISSING REQUIRED DEPENDENCIES ({len(errs)}): "
                     + ", ".join(c.name for c in errs))
    else:
        lines.append("All required dependencies found.")
    if warns:
        lines.append(f"Warnings ({len(warns)}): " + ", ".join(c.name for c in warns))
    return "\n".join(lines)


def main():
    checks = run_checks()
    print(format_report(checks))
    return 1 if errors(checks) else 0


if __name__ == "__main__":
    sys.exit(main())
