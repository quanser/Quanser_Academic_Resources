#! /usr/bin/env python3

'''
Description:

One-off tool that finds the ground-plane homography the lane_detector needs.

Camera: the front CSI camera by default (-p camera:=csi, /camera/csi_image).
Its wide-angle lens is undistorted first, with the intrinsics from the Image
Interpretation lab guide (lane_geometry.CAMERAS); the homography is from the
undistorted image, the same one the lane_detector builds. The CSI node has to
be running:  ros2 run qcar2_nodes csi --ros-args -p camera_num:=2
For the RealSense: -p camera:=realsense (/camera/color_image, no distortion).

Automatic mode (default, no tape marks):

1. Park the car straight, in the middle of a straight lane, steering straight.
2. Measure the lane width (middle of the yellow line to the black/white road
   edge) and the camera lens position from the rear axle center.
3. Run:

     ros2 run qcar2_autonomy lane_calibrator --ros-args -p lane_width:=0.27 -p camera_x:=0.32

   lane_width is measured from the middle of the yellow center line to where
   the black road meets the white (white_line_mode edge, the default; use
   -p white_line_mode:=band for a painted white stripe, measured to its middle).
4. The fitted lines (red) and the points behind them (yellow = center line,
   cyan = road edge) are drawn live. Only rows below the magenta line are used:
   move it with  ros2 param set /lane_calibrator roi_top 0.55  to cut out the
   wall or the floor beyond the mat. When both red lines sit on the lane press `c`: pitch, yaw and camera height are printed with a
   bird's-eye preview (lane lines straight, parallel, lane_width apart).
   Press `s` to save, `q` to quit.

The saved file holds the camera, the homography, the lane width and the
search window the detector should use (bev_x_min: nearest ground the camera
sees; bev_x_max: where one image row covers 1 cm of floor). By default it is
written to the qcar2_autonomy source config folder as
lane_homography_<camera>.yaml; rebuild qcar2_autonomy and the autonomy launch
uses it.

Marks mode (-p mode:=points), measured tape marks:

1. Park the car on a flat floor or mat with the steering straight.
2. Put 4 or more small marks (tape crosses) on the floor in view of the
   camera, spread over the area the detector should see (about 0.3 m to
   1.1 m ahead, both sides). Measure each mark's position in base_link:
   x forward from the REAR AXLE center, y to the left, in metres.
3. Run, with the marks in the same order you will click them:

     ros2 run qcar2_autonomy lane_calibrator --ros-args -p mode:=points \
       -p ground_points:="[0.40,0.15, 0.40,-0.15, 0.90,0.20, 0.90,-0.20]"

4. Click each mark in the image window in that order. Press `u` to undo,
   `c` to compute. A bird's-eye preview opens: straight lane lines should
   look straight and parallel. Press `s` to save, `q` to quit.

The homography is printed and saved (see above).

Needs a display: run it on the car with a monitor, over `ssh -X`, or on a
PC on the same ROS domain.
'''

import os

import numpy as np
import cv2

import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import Image
from cv_bridge import CvBridge

try:
    from autonomy import lane_geometry
except ImportError:   # run from the source folder
    import lane_geometry


class LaneCalibrator(Node):

    def __init__(self):
        super().__init__('lane_calibrator')
        self.declare_parameter('camera', 'csi')         # csi | realsense
        self.declare_parameter('image_topic', '')       # '' = the camera's default topic
        self.declare_parameter('camera_matrix', [0.0])  # [0.0] = preset (lane_geometry.CAMERAS)
        self.declare_parameter('distortion', [0.0])
        self.declare_parameter('undistort_alpha', 1.0)  # same as the lane_detector's
        self.declare_parameter('ground_points', [0.0])
        # '' = <workspace>/src/qcar2_autonomy/config/lane_homography_<camera>.yaml
        # when that folder exists, else lane_homography_<camera>.yaml here
        self.declare_parameter('output_file', '')
        self.declare_parameter('bev_x_min', 0.30)
        self.declare_parameter('bev_x_max', 1.10)
        self.declare_parameter('bev_y_half_width', 0.45)
        self.declare_parameter('bev_resolution', 0.005)
        # automatic mode
        self.declare_parameter('mode', 'auto')          # auto | points
        self.declare_parameter('lane_width', 0.27)      # m, yellow line middle to the road edge
        self.declare_parameter('camera_x', -1.0)        # m, lens ahead of the rear axle; -1 = preset
        self.declare_parameter('camera_y', 0.0)         # m, lens left of the car centre line
        self.camera = self.get_parameter('camera').value
        if self.camera not in lane_geometry.CAMERAS:
            raise SystemExit(f"camera must be one of {sorted(lane_geometry.CAMERAS)}, got '{self.camera}'")
        # colour thresholds default to the camera's own (yellow differs per camera)
        for k, v in lane_geometry.colour_defaults(self.camera).items():
            self.declare_parameter(k, v)
        K, dist, calib_size = lane_geometry.camera_model(
            self.camera, list(self.get_parameter('camera_matrix').value),
            list(self.get_parameter('distortion').value))
        self.undistorter = lane_geometry.Undistorter(
            K, dist, calib_size, float(self.get_parameter('undistort_alpha').value))
        self.visible = None     # (bev_x_min, bev_x_max) suggested after computing

        self.mode = self.get_parameter('mode').value
        if self.mode not in ('auto', 'points'):
            raise SystemExit(f"mode must be 'auto' or 'points', got '{self.mode}'")
        self.lines = (None, None)
        self.clicks = []
        self.frame = None
        self.H = None
        self.bridge = CvBridge()
        topic = self.get_parameter('image_topic').value or lane_geometry.CAMERAS[self.camera]['topic']
        if self.mode == 'auto':
            self.create_subscription(Image, topic, self._on_image, qos_profile_sensor_data)
            self.get_logger().info(
                f'Automatic mode on {topic}: park straight in a straight lane, then press `c` '
                'when the drawn lines sit on the painted ones. `s` save, `q` quit.')
            cv2.namedWindow('calibrate')
            self.create_timer(1.0 / 15.0, self._draw_auto)
            return

        gp = list(self.get_parameter('ground_points').value)
        if len(gp) < 8 or len(gp) % 2:
            raise SystemExit(
                'ground_points must hold at least 4 (x, y) pairs in metres, e.g. '
                '-p ground_points:="[0.40,0.15, 0.40,-0.15, 0.90,0.20, 0.90,-0.20]"')
        self.ground = np.array(gp, dtype=float).reshape(-1, 2)
        self.create_subscription(Image, topic, self._on_image, qos_profile_sensor_data)
        self.get_logger().info(
            f'Waiting for images on {topic}. Click the {len(self.ground)} marks in order. '
            '`u` undo, `c` compute, `s` save, `q` quit.')

        cv2.namedWindow('calibrate')
        cv2.setMouseCallback('calibrate', self._on_click)
        self.create_timer(1.0 / 30.0, self._draw)

    def _on_image(self, msg):
        if msg.width == 0 or msg.height == 0 or len(msg.data) == 0:
            return   # empty image before the camera's first frame
        raw = self.bridge.imgmsg_to_cv2(msg, desired_encoding='bgr8')
        # everything here works on the undistorted image (as the detector does)
        self.frame = self.undistorter.undistort(raw)

    def _on_click(self, event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN and len(self.clicks) < len(self.ground):
            self.clicks.append((x, y))
            gx, gy = self.ground[len(self.clicks) - 1]
            self.get_logger().info(f'point {len(self.clicks)}: pixel ({x}, {y}) -> ground ({gx}, {gy})')

    # region: automatic mode
    def _geom_params(self):
        return {k: self.get_parameter(k).value for k in lane_geometry.DEFAULTS}

    def _draw_auto(self):
        if self.frame is None:
            cv2.waitKey(1)
            return
        frame = self.frame
        h, w = frame.shape[:2]
        yellow, white, _ = lane_geometry.fit_lane_lines(frame, self._geom_params())
        self.lines = (yellow, white)
        vis = frame.copy()
        top = int(self.get_parameter('roi_top').value * h)
        cv2.line(vis, (0, top), (w - 1, top), (255, 0, 255), 1)
        # points each fit used: yellow = center line, cyan = road / white boundary
        for pts, colour in zip(getattr(lane_geometry.fit_lane_lines, 'points', ([], [])),
                               ((0, 255, 255), (255, 255, 0))):
            for x, y in pts:
                cv2.circle(vis, (int(x), int(y)), 1, colour, -1)
        for line, colour, name in ((yellow, (0, 255, 255), 'yellow'), (white, (255, 255, 255), 'white')):
            if line is None:
                cv2.putText(vis, f'{name} line not found', (10, 45 if name == 'yellow' else 70),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
                continue
            vx, vy, x0, y0 = line
            p1 = (int(x0 + (h - 1 - y0) * vx / vy), h - 1)
            p2 = (int(x0 + (top - y0) * vx / vy), top)
            cv2.line(vis, p1, p2, (0, 0, 255), 2)
        cv2.putText(vis, 'c: compute  s: save  q: quit', (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        cv2.imshow('calibrate', vis)
        if self.H is not None:
            cv2.imshow('bev preview', self._bev(frame))
        key = cv2.waitKey(1) & 0xFF
        if key == ord('c'):
            self._compute_auto()
        elif key == ord('s'):
            self._save()
        elif key == ord('q'):
            raise SystemExit

    def _compute_auto(self):
        h, w = self.frame.shape[:2]
        gp = lambda n: float(self.get_parameter(n).value)  # noqa: E731
        K = self.undistorter.K_new     # camera matrix of the undistorted image
        camera_x = gp('camera_x') if gp('camera_x') >= 0 else lane_geometry.CAMERAS[self.camera]['camera_x']
        try:
            H, info = lane_geometry.homography_from_lane(
                self.lines[0], self.lines[1], gp('lane_width'), K, camera_x, gp('camera_y'), h)
        except ValueError as ex:
            self.get_logger().error(f'Calibration failed: {ex}')
            return
        self.H = H
        self._report_visible(w, h)
        self.get_logger().info(
            f"camera pitch {info['pitch_deg']:.1f} deg (down), yaw {info['yaw_deg']:.1f} deg (left), "
            f"height {info['height_m']:.3f} m. Check the preview: lines straight, parallel and "
            f"{gp('lane_width'):.2f} m apart.")
        self.get_logger().info('homography: ' + self._fmt())
        self.get_logger().info(
            'Try it on the running detector:\n  ros2 param set /lane_detector homography "' + self._fmt() + '"')
    # endregion

    def _draw(self):
        if self.frame is None:
            cv2.waitKey(1)
            return
        vis = self.frame.copy()
        for i, (x, y) in enumerate(self.clicks):
            cv2.drawMarker(vis, (x, y), (0, 0, 255), cv2.MARKER_CROSS, 12, 2)
            cv2.putText(vis, str(i + 1), (x + 6, y - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)
        n_next = len(self.clicks)
        if n_next < len(self.ground):
            gx, gy = self.ground[n_next]
            hint = f'click point {n_next + 1}: x={gx:.3f} y={gy:.3f}'
        else:
            hint = 'all points clicked: press c'
        cv2.putText(vis, hint, (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        cv2.imshow('calibrate', vis)

        if self.H is not None:
            cv2.imshow('bev preview', self._bev(self.frame))

        key = cv2.waitKey(1) & 0xFF
        if key == ord('u') and self.clicks:
            self.clicks.pop()
        elif key == ord('c'):
            self._compute()
        elif key == ord('s'):
            self._save()
        elif key == ord('q'):
            raise SystemExit

    def _compute(self):
        if len(self.clicks) != len(self.ground):
            self.get_logger().warn('Click every point first.')
            return
        img = np.array(self.clicks, dtype=np.float64)
        H, _ = cv2.findHomography(img, self.ground, method=0)
        if H is None:
            self.get_logger().error('Homography failed; check the points are not collinear.')
            return
        H /= H[2, 2]
        proj = cv2.perspectiveTransform(img.reshape(-1, 1, 2), H).reshape(-1, 2)
        err = np.linalg.norm(proj - self.ground, axis=1)
        self.H = H
        self._report_visible(self.frame.shape[1], self.frame.shape[0])
        self.get_logger().info(
            f'Reprojection error per point [mm]: {np.round(1000 * err, 1).tolist()} '
            f'(want < 10 mm)')
        self.get_logger().info('homography: ' + self._fmt())

    def _report_visible(self, w, h):
        near, far = lane_geometry.visible_range(self.H, w, h)
        if not (np.isfinite(near) and far > near + 0.15):
            self.visible = None
            self.get_logger().warn(f'Could not work out the visible ground range (near {near:.2f} m)')
            return
        self.visible = (round(near + 0.02, 2), round(far, 2))
        self.get_logger().info(
            f'Nearest ground in view {near:.2f} m ahead of the rear axle, 1 cm per image row at '
            f'{far:.2f} m: lane detector window bev_x_min {self.visible[0]:.2f}, '
            f'bev_x_max {self.visible[1]:.2f} (saved with the homography)')

    def _bev(self, frame):
        x_min = self.get_parameter('bev_x_min').value
        x_max = self.get_parameter('bev_x_max').value
        if self.visible is not None:
            x_min, x_max = self.visible
        y_half = self.get_parameter('bev_y_half_width').value
        res = self.get_parameter('bev_resolution').value
        S = np.array([[0.0, -1.0 / res, y_half / res],
                      [-1.0 / res, 0.0, x_max / res],
                      [0.0, 0.0, 1.0]])
        size = (int(round(2 * y_half / res)), int(round((x_max - x_min) / res)))
        bev = cv2.warpPerspective(frame, S @ self.H, size)
        return cv2.resize(bev, (size[0] * 2, size[1] * 2), interpolation=cv2.INTER_NEAREST)

    def _fmt(self):
        def f(v):
            t = f'{v:.8g}'
            # always a float literal: ROS rejects a list that mixes ints and floats
            return t if ('.' in t or 'e' in t or 'n' in t) else t + '.0'
        return '[' + ', '.join(f(v) for v in self.H.flatten()) + ']'

    def _save(self):
        if self.H is None:
            self.get_logger().warn('Press c to compute first.')
            return
        path = self._output_path()
        with open(path, 'w') as f:
            f.write('# lane_calibrator output. The autonomy launch reads it from config/\n')
            f.write('lane_detector:\n  ros__parameters:\n')
            f.write(f'    camera: {self.camera}\n')
            f.write(f'    homography: {self._fmt()}\n')
            f.write(f"    lane_width: {float(self.get_parameter('lane_width').value):.3f}\n")
            if self.visible is not None:
                f.write(f'    bev_x_min: {self.visible[0]:.2f}\n')
                f.write(f'    bev_x_max: {self.visible[1]:.2f}\n')
        self.get_logger().info(f'Saved {path}')
        if '/src/qcar2_autonomy/config/' in path.replace(os.sep, '/'):
            self.get_logger().info('Rebuild to use it:  colcon build --packages-select qcar2_autonomy')

    def _output_path(self):
        name = self.get_parameter('output_file').value
        if name:
            return os.path.abspath(os.path.expanduser(name))
        name = f'lane_homography_{self.camera}.yaml'
        try:
            from ament_index_python.packages import get_package_share_directory
            share = get_package_share_directory('qcar2_autonomy')
            # <ws>/install/qcar2_autonomy/share/qcar2_autonomy -> <ws>/src/qcar2_autonomy/config
            ws = os.path.abspath(os.path.join(share, '..', '..', '..', '..'))
            src_cfg = os.path.join(ws, 'src', 'qcar2_autonomy', 'config')
            if os.path.isdir(src_cfg):
                return os.path.join(src_cfg, name)
        except Exception:  # noqa: BLE001
            pass
        return os.path.abspath(name)


def main():
    rclpy.init()
    node = None
    try:
        node = LaneCalibrator()
        rclpy.spin(node)
    except SystemExit as ex:
        if ex.code:
            print(ex.code)
    except KeyboardInterrupt:
        pass
    cv2.destroyAllWindows()
    if node is not None:
        node.destroy_node()
    if rclpy.ok():   # Ctrl+C has already shut the context down
        rclpy.shutdown()


if __name__ == '__main__':
    main()
