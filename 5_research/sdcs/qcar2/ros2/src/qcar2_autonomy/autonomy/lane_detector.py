#! /usr/bin/env python3

'''
Description:

Camera-based lane detector for the QCar 2 on the SDCS road map.

The car drives in the right lane, so the lane it is in is bounded by the
yellow center line on the left and the white edge line on the right. Each
frame is:

1. warped to a metric bird's-eye view (BEV) of the ground in front of the car,
   using a ground-plane homography found with the lane_calibrator node. With
   the wide-angle front CSI camera the lens distortion is removed in the same
   step (one remap from the raw image to the BEV). With a second, far camera (the RealSense, `far_homography`) the BEV is
   extended to `far_x_max` and stitched: every BEV pixel is taken from the
   camera that sees that piece of ground in more detail (the CSI camera close
   to the car, the RealSense further out),
2. colour corrected (gray-world white balance per camera, which removes the
   CSI camera's magenta cast so yellow paint looks yellow) and thresholded in
   HSV for yellow and white paint,
3. searched with sliding windows for the left (yellow) and right (white)
   lines, tracking last frame's fit when there is one,
4. fitted with y = c0 + c1*x + c2*x^2 per line, in base_link metres,
5. combined into a lane center line, using the nominal lane width when only
   one line is visible.

The result is published as qcar2_interfaces/LaneEstimate on /lane_estimate.
The path follower uses it to shift its pure pursuit target toward the lane
center. A debug image with the BEV, the masks and the fits is published on
/lane_detector/debug_image.
'''

import time

import numpy as np
import cv2

import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import Image
from cv_bridge import CvBridge
from rcl_interfaces.msg import SetParametersResult

from qcar2_interfaces.msg import LaneEstimate

try:
    from autonomy import lane_geometry
except ImportError:   # run from the source folder
    import lane_geometry


class LineFit:
    '''Quadratic fit y = c0 + c1*x + c2*x^2 of one painted line, in metres.'''

    def __init__(self, coeffs, x_min, x_max, hit_ratio):
        self.coeffs = np.asarray(coeffs, dtype=float)   # [c0, c1, c2]
        self.x_min = x_min
        self.x_max = x_max
        self.hit_ratio = hit_ratio

    def y(self, x):
        c0, c1, c2 = self.coeffs
        return c0 + c1 * x + c2 * x * x


class LaneDetector(Node):

    def __init__(self):
        super().__init__('lane_detector')

        # ---------------- parameters ----------------
        # Image source and camera. 'csi': the front CSI camera (/camera/csi_image,
        # 820x410, wide-angle, undistorted here). 'realsense': the RealSense colour
        # image (/camera/color_image, or /qcar_camera/rgb from yolo_detector).
        self.declare_parameter('camera', 'csi')
        self.declare_parameter('image_topic', '/camera/csi_image')
        # Override the preset intrinsics (row major 3x3) and distortion
        # [k1, k2, p1, p2, k3] at the preset's resolution; [0.0] = preset
        # (lane_geometry.CAMERAS). Must match what lane_calibrator used.
        self.declare_parameter('camera_matrix', [0.0])
        self.declare_parameter('distortion', [0.0])
        # 1 = undistorted image keeps the nearest visible ground, 0 = crops it.
        # Must match what lane_calibrator used.
        self.declare_parameter('undistort_alpha', 1.0)

        # Ground-plane homography, UNDISTORTED image pixel -> base_link metres
        # (x fwd, y left), row-major 3x3. Produce it with
        # `ros2 run qcar2_autonomy lane_calibrator` for the same camera.
        # The default is a placeholder and must be replaced for your car.
        self.declare_parameter('homography', [
            0.0, 0.0, 0.0,
            0.0, 0.0, 0.0,
            0.0, 0.0, 1.0])

        # BEV window in base_link metres and its resolution
        self.declare_parameter('bev_x_min', 0.30)
        self.declare_parameter('bev_x_max', 1.10)
        self.declare_parameter('bev_y_half_width', 0.45)
        self.declare_parameter('bev_resolution', 0.005)  # metres per BEV pixel

        # Far camera stitched into the BEV beyond the lane camera's range. Off
        # while far_homography is all zeros (the launch sets it from the RealSense
        # calibration). Homography: far camera image pixel -> base_link metres,
        # same convention as `homography` (lane_calibrator -p camera:=realsense).
        self.declare_parameter('far_camera', 'realsense')
        self.declare_parameter('far_image_topic', '/camera/color_image')
        self.declare_parameter('far_homography', [0.0] * 9)
        self.declare_parameter('far_x_max', 1.30)      # m, BEV far edge with the far camera
        self.declare_parameter('far_max_age', 0.25)    # s, older far images are not used

        # Road geometry. Measure lane_width on your mat: distance between the
        # middle of the yellow line and the middle of the white edge line.
        self.declare_parameter('lane_width', 0.30)
        self.declare_parameter('lane_width_tolerance', 0.35)  # fraction

        # Colour correction before the HSV thresholds: 'gray_world' (white balance
        # each camera so the ground averages grey) or 'none'.
        self.declare_parameter('colour_correction', 'gray_world')
        self.declare_parameter('colour_correction_rate', 0.2)   # gain smoothing per frame
        self.declare_parameter('colour_max_gain', 2.0)

        # HSV thresholds (OpenCV hue is 0..179). Yellow defaults to the range for
        # a colour-corrected image (lane_geometry.CORRECTED_YELLOW), or with
        # colour_correction none to the camera's own (the CSI image has a magenta
        # cast, lane_geometry.CAMERAS).
        colours = lane_geometry.colour_defaults(
            str(self.get_parameter('camera').value).lower(),
            corrected=str(self.get_parameter('colour_correction').value).lower() != 'none')
        self.declare_parameter('yellow_hsv_low', colours['yellow_hsv_low'])
        self.declare_parameter('yellow_hsv_high', colours['yellow_hsv_high'])
        self.declare_parameter('white_hsv_low', [0, 0, 170])
        self.declare_parameter('white_hsv_high', [179, 60, 255])
        # 'edge': the right boundary is where the black road meets white (a white
        # area beside the road, or the inner edge of a white stripe); lane_width
        # is then measured to that boundary. 'band': a painted white stripe.
        self.declare_parameter('white_line_mode', 'edge')
        self.declare_parameter('edge_width', 0.015)   # m, width of the edge strip searched

        # Sliding window search
        self.declare_parameter('n_windows', 10)
        self.declare_parameter('window_half_width', 0.04)  # metres
        self.declare_parameter('min_window_pixels', 12)
        self.declare_parameter('min_hit_ratio', 0.35)  # fraction of windows with pixels
        self.declare_parameter('min_fit_span', 0.25)   # metres of x covered by pixels

        # Temporal smoothing of the center line, 0 = no smoothing, ->1 = heavy
        self.declare_parameter('smoothing', 0.5)
        self.declare_parameter('max_missed_frames', 5)

        self.declare_parameter('publish_debug_image', True)
        self.declare_parameter('debug_image_every_n', 3)

        self._load_parameters()
        self.add_on_set_parameters_callback(self._on_set_parameters)

        # ---------------- state ----------------
        self.bridge = CvBridge()
        self.prev_left = None
        self.prev_right = None
        self.prev_center = None     # smoothed [c0, c1, c2]
        self.missed_frames = 0
        self.frame_count = 0
        self.proc_time_avg = 0.0
        self.far_msg = None         # latest far camera image and its arrival time
        self.far_rx_time = 0.0
        self.far_used = False

        image_topic = self.get_parameter('image_topic').value
        self.image_sub = self.create_subscription(
            Image, image_topic, self.image_callback, qos_profile_sensor_data)
        self.far_sub = None
        if self.far_enabled:
            far_topic = self.get_parameter('far_image_topic').value
            self.far_sub = self.create_subscription(
                Image, far_topic, self._far_callback, qos_profile_sensor_data)
            self.get_logger().info(
                f'Far camera {self.far_camera} on {far_topic}: BEV extended to {self.x_max:.2f} m')
        self.lane_pub = self.create_publisher(LaneEstimate, '/lane_estimate', 10)
        self.debug_pub = self.create_publisher(Image, '/lane_detector/debug_image', 1)

        if not self.homography_ok:
            self.get_logger().warn(
                'No ground homography set. Run `ros2 run qcar2_autonomy lane_calibrator` '
                'and put the result in config/lane_detector.yaml. Publishing invalid '
                'estimates until then.')
        self.get_logger().info(f'Lane detector listening on {image_topic}')

    # region: parameters
    def _load_parameters(self):
        gp = lambda n: self.get_parameter(n).value  # noqa: E731

        self.H_img2ground = np.array(gp('homography'), dtype=float).reshape(3, 3)
        self.homography_ok = abs(np.linalg.det(self.H_img2ground)) > 1e-12
        self.camera = str(gp('camera')).lower()
        K, dist, calib_size = lane_geometry.camera_model(
            self.camera, list(gp('camera_matrix')), list(gp('distortion')))
        self.undistorter = lane_geometry.Undistorter(K, dist, calib_size, float(gp('undistort_alpha')))
        self.bev_maps = None     # raw image -> BEV remap, built for the first image size

        self.x_min = float(gp('bev_x_min'))
        self.near_x_max = float(gp('bev_x_max'))
        self.x_max = self.near_x_max

        # far camera: on when its homography is set and it is another camera
        self.far_camera = str(gp('far_camera')).lower()
        self.H_far = np.array(gp('far_homography'), dtype=float).reshape(3, 3)
        self.far_enabled = (self.far_camera not in ('', 'none', self.camera)
                            and self.far_camera in lane_geometry.CAMERAS
                            and abs(np.linalg.det(self.H_far)) > 1e-12)
        if self.far_enabled:
            K_f, d_f, size_f = lane_geometry.camera_model(self.far_camera)
            self.far_undistorter = lane_geometry.Undistorter(K_f, d_f, size_f, 1.0)
            self.x_max = max(self.near_x_max, float(gp('far_x_max')))
        self.far_maps = None
        self.far_max_age = float(gp('far_max_age'))
        self.sel_far = None      # BEV pixels taken from the far camera

        self.colour_correction = str(gp('colour_correction')).lower() != 'none'
        rate, max_gain = float(gp('colour_correction_rate')), float(gp('colour_max_gain'))
        self.wb_near = lane_geometry.WhiteBalance(rate, max_gain)
        self.wb_far = lane_geometry.WhiteBalance(rate, max_gain)
        self.y_half = float(gp('bev_y_half_width'))
        self.res = float(gp('bev_resolution'))
        self.lane_width = float(gp('lane_width'))
        self.lane_width_tol = float(gp('lane_width_tolerance'))

        self.yellow_lo = np.array(gp('yellow_hsv_low'), dtype=np.uint8)
        self.yellow_hi = np.array(gp('yellow_hsv_high'), dtype=np.uint8)
        self.white_lo = np.array(gp('white_hsv_low'), dtype=np.uint8)
        self.white_hi = np.array(gp('white_hsv_high'), dtype=np.uint8)
        self.white_edge_mode = str(gp('white_line_mode')).lower() == 'edge'
        self.edge_px = max(1, int(round(float(gp('edge_width')) / float(gp('bev_resolution')))))

        self.n_windows = int(gp('n_windows'))
        # same window height over a BEV extended by the far camera
        near_len = max(0.1, self.near_x_max - float(gp('bev_x_min')))
        self.n_windows = max(self.n_windows, int(round(
            self.n_windows * (self.x_max - float(gp('bev_x_min'))) / near_len)))
        self.win_half = float(gp('window_half_width'))
        self.min_win_px = int(gp('min_window_pixels'))
        self.min_hit_ratio = float(gp('min_hit_ratio'))
        self.min_fit_span = float(gp('min_fit_span'))
        self.smoothing = float(np.clip(gp('smoothing'), 0.0, 0.95))
        self.max_missed = int(gp('max_missed_frames'))
        self.publish_debug = bool(gp('publish_debug_image'))
        self.debug_every = max(1, int(gp('debug_image_every_n')))

        # BEV image size. Row 0 is the far edge (x_max), the last row is x_min.
        # Column 0 is the left edge (y = +y_half), the last column is y = -y_half.
        self.bev_rows = int(round((self.x_max - self.x_min) / self.res))
        self.bev_cols = int(round(2 * self.y_half / self.res))

        # ground metres -> BEV pixel:  col = (y_half - y)/res,  row = (x_max - x)/res
        S = np.array([
            [0.0, -1.0 / self.res, self.y_half / self.res],
            [-1.0 / self.res, 0.0, self.x_max / self.res],
            [0.0, 0.0, 1.0]])
        self.M_img2bev = S @ self.H_img2ground

    def _build_bev_maps(self, w, h):
        '''remap maps raw camera image -> BEV: BEV pixel -> ground -> undistorted
        pixel (homography) -> raw pixel (lens model).'''
        self.undistorter.setup(w, h)
        cols, rows = np.meshgrid(np.arange(self.bev_cols, dtype=np.float64),
                                 np.arange(self.bev_rows, dtype=np.float64))
        u, v, _ = lane_geometry.project_ground(
            self.H_img2ground, self._row_to_x(rows), self._col_to_y(cols))
        mx, my = self.undistorter.remap_maps(u, v)
        self.bev_maps = (mx, my, (w, h))
        self.sel_far = None

    def _build_far_maps(self, w, h):
        '''remap maps far camera image -> the same BEV grid.'''
        self.far_undistorter.setup(w, h)
        cols, rows = np.meshgrid(np.arange(self.bev_cols, dtype=np.float64),
                                 np.arange(self.bev_rows, dtype=np.float64))
        u, v, ok = lane_geometry.project_ground(
            self.H_far, self._row_to_x(rows), self._col_to_y(cols))
        mx, my = self.far_undistorter.remap_maps(u, v)
        mx[~ok], my[~ok] = -1.0, -1.0       # ground behind the far camera
        self.far_maps = (mx, my, (w, h))
        self.sel_far = None

    def _build_selection(self):
        '''Per BEV pixel: take it from the far camera where only the far camera
        sees it, beyond the lane camera's window (bev_x_max), or where the far
        camera sees that ground in more detail.'''
        d_near = lane_geometry.source_density(self.bev_maps[0], self.bev_maps[1])
        d_far = lane_geometry.source_density(self.far_maps[0], self.far_maps[1])
        rows = np.arange(self.bev_rows, dtype=np.float64)[:, None]
        beyond = self._row_to_x(rows) > self.near_x_max
        far_ok = d_far > 0
        self.sel_far = far_ok & ((d_near <= 0) | beyond | (d_far > d_near))
        n = self.sel_far.mean()
        x_far = self._row_to_x(np.nonzero(self.sel_far.any(axis=1))[0])
        self.get_logger().info(
            f'BEV stitched: far camera covers {100 * n:.0f} % of it'
            + (f', from {x_far.min():.2f} m' if len(x_far) else ''))

    def _far_callback(self, msg):
        # converted only when the lane camera's next frame uses it
        self.far_msg = msg
        self.far_rx_time = time.time()

    def _far_image(self):
        '''Latest far camera image if recent enough, else None.'''
        if self.far_msg is None or time.time() - self.far_rx_time > self.far_max_age:
            return None
        try:
            img = self.bridge.imgmsg_to_cv2(self.far_msg, desired_encoding='bgr8')
        except Exception as ex:  # noqa: BLE001
            self.get_logger().warn(f'Could not convert far image: {ex}', throttle_duration_sec=5.0)
            return None
        return img if img is not None and img.size else None

    def _on_set_parameters(self, params):
        # rclpy stores the new values only after this callback returns, so
        # reload them on the next frame (lets you tune thresholds live with
        # `ros2 param set /lane_detector ...`)
        self._pending_reload = True
        return SetParametersResult(successful=True)

    # endregion

    # region: coordinate helpers
    def _col_to_y(self, col):
        return self.y_half - col * self.res

    def _row_to_x(self, row):
        return self.x_max - row * self.res

    def _y_to_col(self, y):
        return (self.y_half - y) / self.res

    def _x_to_row(self, x):
        return (self.x_max - x) / self.res
    # endregion

    def image_callback(self, msg):
        if getattr(self, '_pending_reload', False):
            self._pending_reload = False
            self._load_parameters()

        t_start = time.time()
        stamp = msg.header.stamp
        if stamp.sec == 0 and stamp.nanosec == 0:
            stamp = self.get_clock().now().to_msg()

        out = LaneEstimate()
        out.header.stamp = stamp
        out.header.frame_id = 'base_link'
        out.lane_width = float(self.lane_width)

        if not self.homography_ok:
            out.valid = False
            self.lane_pub.publish(out)
            return

        try:
            img = self.bridge.imgmsg_to_cv2(msg, desired_encoding='bgr8')
        except Exception as ex:  # noqa: BLE001
            self.get_logger().warn(f'Could not convert image: {ex}', throttle_duration_sec=5.0)
            return
        if img is None or img.size == 0:
            self.get_logger().warn('Empty camera image, skipping', throttle_duration_sec=5.0)
            return

        h_img, w_img = img.shape[:2]
        if self.bev_maps is None or self.bev_maps[2] != (w_img, h_img):
            self._build_bev_maps(w_img, h_img)
            self.get_logger().info(
                f'Lane camera {self.camera} {w_img}x{h_img}'
                + ('' if self.undistorter.identity else ', undistorting')
                + f'; BEV {self.x_min:.2f}-{self.x_max:.2f} m ahead of the rear axle')
        bev = cv2.remap(img, self.bev_maps[0], self.bev_maps[1], cv2.INTER_LINEAR,
                        borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        near_valid = self.bev_maps[0] >= 0
        if self.colour_correction:
            self.wb_near.update(bev, near_valid)
            bev = self.wb_near.apply(bev)

        far_img = self._far_image() if self.far_enabled else None
        self.far_used = far_img is not None
        if far_img is not None:
            fh, fw = far_img.shape[:2]
            if self.far_maps is None or self.far_maps[2] != (fw, fh):
                self._build_far_maps(fw, fh)
            if self.sel_far is None:
                self._build_selection()
            bev_far = cv2.remap(far_img, self.far_maps[0], self.far_maps[1], cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            if self.colour_correction:
                self.wb_far.update(bev_far, self.sel_far)
                bev_far = self.wb_far.apply(bev_far)
            bev[self.sel_far] = bev_far[self.sel_far]

        hsv = cv2.cvtColor(bev, cv2.COLOR_BGR2HSV)
        yellow = cv2.inRange(hsv, self.yellow_lo, self.yellow_hi)
        white = cv2.inRange(hsv, self.white_lo, self.white_hi)
        # yellow paint can pass the white test under strong light; keep them apart
        white = cv2.bitwise_and(white, cv2.bitwise_not(yellow))
        kernel = np.ones((3, 3), np.uint8)
        yellow = cv2.morphologyEx(yellow, cv2.MORPH_OPEN, kernel)
        white = cv2.morphologyEx(white, cv2.MORPH_OPEN, kernel)
        if self.white_edge_mode:
            white = self._inner_edge(white)

        center_col = self.bev_cols / 2.0
        left_fit, left_windows = self._find_line(
            yellow, self.prev_left, search_cols=(0, int(center_col + 0.05 / self.res)))
        right_fit, right_windows = self._find_line(
            white, self.prev_right, search_cols=(int(center_col - 0.05 / self.res), self.bev_cols))

        # Sanity check the pair: lines must be the right way round and about one
        # lane apart. If not, keep the one that agrees better with last frame.
        measured_width = None
        if left_fit is not None and right_fit is not None:
            x_ref = 0.5 * (max(left_fit.x_min, right_fit.x_min) + min(left_fit.x_max, right_fit.x_max))
            measured_width = left_fit.y(x_ref) - right_fit.y(x_ref)
            lo = self.lane_width * (1.0 - self.lane_width_tol)
            hi = self.lane_width * (1.0 + self.lane_width_tol)
            if not (lo <= measured_width <= hi):
                if left_fit.hit_ratio >= right_fit.hit_ratio:
                    right_fit = None
                else:
                    left_fit = None
                measured_width = None

        center = self._combine(left_fit, right_fit)

        if center is None:
            self.missed_frames += 1
            if self.missed_frames > self.max_missed:
                self.prev_left = None
                self.prev_right = None
                self.prev_center = None
            out.valid = False
        else:
            self.missed_frames = 0
            coeffs, x_lo, x_hi, conf = center
            if self.prev_center is not None:
                coeffs = self.smoothing * self.prev_center + (1.0 - self.smoothing) * coeffs
            self.prev_center = coeffs
            self.prev_left = left_fit
            self.prev_right = right_fit

            c0, c1, c2 = coeffs
            out.valid = True
            out.confidence = float(conf)
            out.c0, out.c1, out.c2 = float(c0), float(c1), float(c2)
            out.x_min, out.x_max = float(x_lo), float(x_hi)
            # extrapolating the quadratic back to x = 0 (rear axle) is less
            # reliable than its slope, so use the linear part only there
            out.lateral_offset = float(-c0)
            out.heading_error = float(-np.arctan(c1))
            if measured_width is not None:
                out.lane_width = float(measured_width)
            out.left_line_detected = left_fit is not None
            out.right_line_detected = right_fit is not None

        self.lane_pub.publish(out)

        dt = time.time() - t_start
        self.proc_time_avg = 0.95 * self.proc_time_avg + 0.05 * dt
        self.frame_count += 1
        if self.frame_count % 150 == 0:
            self.get_logger().info(
                f'lane detector: {1000.0 * self.proc_time_avg:.1f} ms/frame, '
                f'valid={out.valid} conf={out.confidence:.2f} offset={out.lateral_offset:+.3f} m')

        if self.publish_debug and self.frame_count % self.debug_every == 0 \
                and self.debug_pub.get_subscription_count() > 0:
            self._publish_debug(bev, yellow, white, left_windows, right_windows,
                                left_fit, right_fit, out, msg.header)

    def _find_line(self, mask, prev_fit, search_cols):
        '''Sliding-window search for one line in a BEV mask.

        Returns (LineFit or None, list of window rectangles for the debug view).
        '''
        rows, cols = mask.shape
        win_h = rows // self.n_windows
        half_w = max(2, int(self.win_half / self.res))
        windows = []

        nz_rows, nz_cols = mask.nonzero()
        if nz_rows.size < self.min_win_px:
            return None, windows

        # starting column for the bottom (nearest) window
        if prev_fit is not None:
            start_col = self._y_to_col(prev_fit.y(self._row_to_x(rows - 0.5 * win_h)))
        else:
            c_lo, c_hi = max(0, search_cols[0]), min(cols, search_cols[1])
            if c_hi - c_lo < 2:
                return None, windows
            hist = mask[rows // 2:, c_lo:c_hi].sum(axis=0).astype(float)
            if hist.max() <= 0:
                return None, windows
            start_col = c_lo + float(np.argmax(hist))

        col = start_col
        good_rows, good_cols = [], []
        hits = 0
        for w in range(self.n_windows):
            r_hi = rows - w * win_h
            r_lo = r_hi - win_h
            if prev_fit is not None:
                # follow last frame's curve instead of drifting window to window
                col = self._y_to_col(prev_fit.y(self._row_to_x(0.5 * (r_lo + r_hi))))
            c_lo = int(col - half_w)
            c_hi = int(col + half_w)
            windows.append((c_lo, r_lo, c_hi, r_hi))
            sel = ((nz_rows >= r_lo) & (nz_rows < r_hi) &
                   (nz_cols >= c_lo) & (nz_cols < c_hi))
            n = int(sel.sum())
            if n >= self.min_win_px:
                hits += 1
                good_rows.append(nz_rows[sel])
                good_cols.append(nz_cols[sel])
                if prev_fit is None:
                    col = float(np.mean(nz_cols[sel]))

        hit_ratio = hits / float(self.n_windows)
        if hit_ratio < self.min_hit_ratio or not good_rows:
            return None, windows

        r = np.concatenate(good_rows).astype(float)
        c = np.concatenate(good_cols).astype(float)
        x = self._row_to_x(r)
        y = self._col_to_y(c)
        span = x.max() - x.min()
        if span < self.min_fit_span:
            return None, windows

        # a short span cannot pin down curvature, so fall back to a straight line
        deg = 2 if span > 0.45 else 1
        try:
            p = np.polyfit(x, y, deg)
        except (np.linalg.LinAlgError, ValueError):
            return None, windows
        coeffs = np.zeros(3)
        coeffs[:deg + 1] = p[::-1]      # polyfit returns highest power first

        # reject fits that bend implausibly hard inside the BEV window
        # (stop lines and crosswalk stripes produce these)
        if abs(coeffs[2]) > 3.0 or abs(coeffs[1]) > 1.5:
            return None, windows

        return LineFit(coeffs, float(x.min()), float(x.max()), hit_ratio), windows

    def _combine(self, left, right):
        '''Lane center line from whichever lines were found.'''
        half = 0.5 * self.lane_width
        if left is not None and right is not None:
            coeffs = 0.5 * (left.coeffs + right.coeffs)
            x_lo = max(left.x_min, right.x_min)
            x_hi = min(left.x_max, right.x_max)
            if x_hi - x_lo < 0.1:
                x_lo = min(left.x_min, right.x_min)
                x_hi = max(left.x_max, right.x_max)
            conf = min(1.0, 0.5 * (left.hit_ratio + right.hit_ratio) + 0.2)
            return coeffs, x_lo, x_hi, conf
        if left is not None:
            coeffs = left.coeffs.copy()
            coeffs[0] -= half
            return coeffs, left.x_min, left.x_max, 0.7 * left.hit_ratio
        if right is not None:
            coeffs = right.coeffs.copy()
            coeffs[0] += half
            # the white line alone is the less reliable cue: driveway and
            # parking markings are also white
            return coeffs, right.x_min, right.x_max, 0.6 * right.hit_ratio
        return None

    def _inner_edge(self, white):
        '''Keep only the white pixels next to the road: the first edge_px pixels
        of every white run, counted from the lane side (BEV column 0 is the
        car's left, so the lane is on the lower-column side of the right edge).'''
        not_white = white == 0
        # distance in pixels from the nearest non-white pixel on the left
        edge = np.zeros_like(white)
        prev = not_white[:, :-1]
        cur = white[:, 1:] > 0
        start = np.zeros_like(not_white)
        start[:, 1:] = prev & cur
        for k in range(self.edge_px):
            shifted = np.zeros_like(start)
            shifted[:, k:] = start[:, :start.shape[1] - k]
            edge[shifted & (white > 0)] = 255
        return edge

    def _publish_debug(self, bev, yellow, white, left_windows, right_windows,
                       left_fit, right_fit, est, header):
        vis = bev.copy()
        vis[yellow > 0] = (0, 255, 255)
        vis[white > 0] = (255, 255, 255)
        for (c_lo, r_lo, c_hi, r_hi) in left_windows:
            cv2.rectangle(vis, (c_lo, r_lo), (c_hi, r_hi), (0, 200, 255), 1)
        for (c_lo, r_lo, c_hi, r_hi) in right_windows:
            cv2.rectangle(vis, (c_lo, r_lo), (c_hi, r_hi), (200, 200, 200), 1)

        xs = np.linspace(self.x_min, self.x_max, 40)

        def draw(coeffs, color, thickness):
            y = coeffs[0] + coeffs[1] * xs + coeffs[2] * xs * xs
            pts = np.stack([self._y_to_col(y), self._x_to_row(xs)], axis=1).astype(np.int32)
            cv2.polylines(vis, [pts], False, color, thickness)

        if left_fit is not None:
            draw(left_fit.coeffs, (0, 140, 255), 1)
        if right_fit is not None:
            draw(right_fit.coeffs, (255, 0, 0), 1)
        if est.valid:
            draw(np.array([est.c0, est.c1, est.c2]), (0, 255, 0), 2)

        # where the far camera's part of the BEV starts
        if self.far_used and self.sel_far is not None:
            seam = cv2.morphologyEx(self.sel_far.astype(np.uint8), cv2.MORPH_GRADIENT,
                                    np.ones((3, 3), np.uint8)) > 0
            vis[seam] = (255, 255, 0)

        # car centerline for reference
        cv2.line(vis, (int(self._y_to_col(0.0)), 0),
                 (int(self._y_to_col(0.0)), self.bev_rows - 1), (80, 80, 255), 1)

        vis = cv2.resize(vis, (vis.shape[1] * 2, vis.shape[0] * 2), interpolation=cv2.INTER_NEAREST)
        text = (('NEAR+FAR ' if self.far_used else '')
                + f'valid={int(est.valid)} conf={est.confidence:.2f} '
                f'off={est.lateral_offset:+.3f}m hdg={np.degrees(est.heading_error):+.1f}deg')
        cv2.putText(vis, text, (5, 15), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1)

        dbg = self.bridge.cv2_to_imgmsg(vis, 'bgr8')
        dbg.header = header
        self.debug_pub.publish(dbg)


def main():
    rclpy.init()
    node = LaneDetector()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    node.destroy_node()
    if rclpy.ok():   # Ctrl+C may have shut the context down already
        rclpy.shutdown()


if __name__ == '__main__':
    main()
