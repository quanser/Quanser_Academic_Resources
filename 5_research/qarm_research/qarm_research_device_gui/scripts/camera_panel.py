"""Camera feed panel for the QAR System Utility dashboard.

Opens the RGB stream of a Video3D device (e.g. Intel RealSense) through
pal.utilities.vision.Camera3D (640x480 @ 30 Hz by default, set in the
"camera" section of config/qarm_settings.json) and shows the live feed,
measured frame rate and resolution so the user can confirm the camera works.

Frames are read in a worker QThread so the GUI never blocks on the camera.
"""

import os
import sys
import time

import numpy as np
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QFont, QImage, QPixmap
from PyQt6.QtWidgets import (QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                             QPushButton, QVBoxLayout)

# ---------------------------------------------------------------------------
# vision.py import: installed Quanser PAL package first, then the local copy
# in this scripts folder.
# ---------------------------------------------------------------------------
VISION_IMPORT_ERROR = None
try:
    from pal.utilities.vision import Camera3D
except ImportError:
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path:
        sys.path.append(_here)
    try:
        from vision import Camera3D
    except Exception as exc:  # quanser.multimedia or vision.py missing/broken
        Camera3D = None
        VISION_IMPORT_ERROR = str(exc)

# Size of the preview on the dashboard (keeps 4:3)
PREVIEW_WIDTH = 400
PREVIEW_HEIGHT = 300


class CameraWorker(QThread):
    """Opens Camera3D in RGB mode and emits frames until stopped."""

    frameReady = pyqtSignal(object, float)   # BGR uint8 image, measured fps
    message = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, device_id, cam_cfg, parent=None):
        super().__init__(parent)
        self.device_id = device_id
        self.width = int(cam_cfg["width"])
        self.height = int(cam_cfg["height"])
        self.rate = float(cam_cfg["fps"])
        self.no_frame_timeout_s = float(cam_cfg["no_frame_timeout_s"])
        self._running = True

    def stop(self):
        self._running = False

    def run(self):
        cam = None
        try:
            self.message.emit(f"Opening Video3D device '{self.device_id}' RGB "
                              f"{self.width}x{self.height} @ {self.rate:.0f} Hz")
            # readMode=0: non-blocking reads so stop() is always honoured
            cam = Camera3D(mode='RGB',
                           frameWidthRGB=self.width,
                           frameHeightRGB=self.height,
                           frameRateRGB=self.rate,
                           deviceId=self.device_id,
                           readMode=0)
            if not getattr(cam, "streamOpened", False) or not hasattr(cam, "streamRGB"):
                self.failed.emit("Could not open the RGB stream (see terminal for the MediaError)")
                return

            last_frame_time = time.monotonic()
            window_start = last_frame_time
            window_frames = 0
            fps = 0.0

            while self._running:
                timestamp = cam.read_RGB()
                now = time.monotonic()
                if timestamp == -1:
                    if now - last_frame_time > self.no_frame_timeout_s:
                        self.failed.emit(f"No frames received for {self.no_frame_timeout_s:.0f} s")
                        return
                    self.msleep(2)
                    continue

                last_frame_time = now
                window_frames += 1
                if now - window_start >= 1.0:
                    fps = window_frames / (now - window_start)
                    window_start = now
                    window_frames = 0
                self.frameReady.emit(cam.imageBufferRGB.copy(), fps)
        except Exception as exc:
            self.failed.emit(f"Camera error: {exc}")
        finally:
            if cam is not None:
                try:
                    cam.terminate()
                except Exception:
                    pass
            self.message.emit("Camera closed")


class CameraPanel(QGroupBox):
    """Dashboard group showing the live camera feed with start/stop controls."""

    def __init__(self, settings, log_callback=None, placeholder_pixmap=None, parent=None):
        self.cfg = settings["camera"]
        self.rate = float(self.cfg["fps"])
        super().__init__(f"Camera Feed ({self.cfg['width']}x{self.cfg['height']} "
                         f"@ {self.rate:.0f} Hz)", parent)
        self.log = log_callback or print
        self.placeholder = placeholder_pixmap
        self.worker = None

        layout = QVBoxLayout(self)

        self.view = QLabel()
        # Rotation applied to the displayed image (degrees clockwise: 0, 90, 180, 270)
        rot = int(self.cfg.get("rotate_deg", 0)) % 360
        if rot not in (0, 90, 180, 270):
            self.log(f"Camera: camera.rotate_deg must be 0, 90, 180 or 270 (got {rot}); using 0")
            rot = 0
        self.rotate_deg = rot
        # Portrait preview when rotated by 90/270 so the image is not shrunk
        if rot in (90, 270):
            self.preview_w, self.preview_h = 285, 380
        else:
            self.preview_w, self.preview_h = PREVIEW_WIDTH, PREVIEW_HEIGHT
        self.view.setFixedSize(self.preview_w, self.preview_h)
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setStyleSheet("background-color: #0d0415; color: white; border-radius: 6px;")
        layout.addWidget(self.view, alignment=Qt.AlignmentFlag.AlignHCenter)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Device:"))
        self.device_edit = QLineEdit(str(self.cfg["device_id"]))
        self.device_edit.setMaximumWidth(60)
        controls.addWidget(self.device_edit)
        self.toggle_btn = QPushButton("Start Camera")
        self.toggle_btn.setMinimumHeight(32)
        self.toggle_btn.clicked.connect(self.toggle)
        controls.addWidget(self.toggle_btn)
        layout.addLayout(controls)

        status_row = QHBoxLayout()
        self.indicator = QLabel()
        self.indicator.setFixedSize(14, 14)
        self.status = QLabel()
        self.status.setFont(QFont("Arial", 9, QFont.Weight.Bold))
        status_row.addWidget(self.indicator)
        status_row.addWidget(self.status, 1)
        layout.addLayout(status_row)

        self._show_placeholder()
        self._set_state("#7f8c8d", "Camera stopped")

        if Camera3D is None:
            self.toggle_btn.setEnabled(False)
            self._set_state("#7f8c8d", "vision library unavailable")
            self.log("Camera: could not import vision library "
                     f"({VISION_IMPORT_ERROR}). Install the Quanser Python API "
                     "(quanser.multimedia) or place vision.py in the scripts folder.")

    # ------------------------------------------------------------- helpers
    def _set_state(self, color, text):
        self.indicator.setStyleSheet(
            f"QLabel {{ background-color: {color}; border-radius: 7px; border: 1px solid #333; }}")
        self.status.setText(text)

    def _show_placeholder(self):
        if self.placeholder is not None and not self.placeholder.isNull():
            self.view.setPixmap(self.placeholder.scaled(
                self.preview_w, self.preview_h, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
        else:
            self.view.setText("Camera stopped")

    @staticmethod
    def _ts():
        return time.strftime("%H:%M:%S")

    # ------------------------------------------------------------- control
    def is_running(self):
        return self.worker is not None

    def toggle(self):
        if self.worker is None:
            self.start()
        else:
            self.stop()

    def start(self):
        if self.worker is not None or Camera3D is None:
            return
        self.worker = CameraWorker(self.device_edit.text().strip() or str(self.cfg["device_id"]),
                                   self.cfg)
        self.worker.frameReady.connect(self._on_frame)
        self.worker.message.connect(lambda m: self.log(f"[{self._ts()}] Camera: {m}"))
        self.worker.failed.connect(self._on_failed)
        self.worker.finished.connect(self._on_finished)
        self.device_edit.setEnabled(False)
        self.toggle_btn.setText("Stop Camera")
        self._set_state("#f1c40f", "Opening camera...")
        self.worker.start()

    def stop(self):
        if self.worker is not None:
            self.toggle_btn.setEnabled(False)
            self._set_state("#f1c40f", "Stopping...")
            self.worker.stop()

    def shutdown(self):
        """Stop the worker and wait for it; call from the window's closeEvent."""
        if self.worker is not None:
            self.worker.stop()
            self.worker.wait(3000)

    # --------------------------------------------------------------- slots
    def _on_frame(self, image, fps):
        h, w = image.shape[:2]   # native camera resolution, reported in the status
        if self.rotate_deg:
            # np.rot90 turns counter-clockwise for positive k, so negate for clockwise
            image = np.ascontiguousarray(np.rot90(image, k=-(self.rotate_deg // 90)))
        ih, iw = image.shape[:2]
        qimg = QImage(image.data, iw, ih, image.strides[0], QImage.Format.Format_BGR888)
        self.view.setPixmap(QPixmap.fromImage(qimg).scaled(
            self.preview_w, self.preview_h, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation))
        if fps <= 0:
            self._set_state("#f1c40f", f"Receiving {w}x{h}, measuring rate...")
        elif fps >= float(self.cfg["fps_ok_threshold"]) * self.rate:
            self._set_state("#27ae60", f"OK  {w}x{h}  {fps:.1f} fps")
        else:
            self._set_state("#e67e22", f"Low rate  {w}x{h}  {fps:.1f} fps (expected {self.rate:.0f})")

    def _on_failed(self, reason):
        self.log(f"[{self._ts()}] Camera: {reason}")
        self._set_state("#e74c3c", reason)

    def _on_finished(self):
        failed = self.indicator.styleSheet().find("#e74c3c") >= 0
        self.worker.deleteLater()
        self.worker = None
        self.device_edit.setEnabled(True)
        self.toggle_btn.setEnabled(True)
        self.toggle_btn.setText("Start Camera")
        self._show_placeholder()
        if not failed:
            self._set_state("#7f8c8d", "Camera stopped")
