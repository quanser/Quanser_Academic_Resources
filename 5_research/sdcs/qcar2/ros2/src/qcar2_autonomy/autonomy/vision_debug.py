#! /usr/bin/env python3

'''
One debug image of everything the vision side is doing, on /vision/debug_image:

  * the lane camera's image (the front CSI camera by default), undistorted the
    same way the lane_detector does it;
  * the traffic detector's own debug image (RealSense, boxes around signs and
    lights) in the top-right corner, under the text, when it publishes one;
  * the lane the lane_detector found, projected onto the lane camera image:
    green = lane center, thin lines = lane edges (center +/- lane_width / 2),
    red = where the car is heading (its center line on the ground);
  * the path the car is following (from the path follower, magenta, with dots
    every 10 cm), drawn where the car's pose (SLAM + camera position
    correction) says it is: if it does not sit on the lane center, the pose is
    off by that much;
  * a panel with the lane estimate, whether the path follower is using it and
    how far it shifts the steering target, the behaviour planner's state and
    reason, and every detection with its distance.

View it with:  ros2 run rqt_image_view rqt_image_view /vision/debug_image

The ground projection and the undistortion use the lane_detector's `homography`,
`camera`, `camera_matrix`, `distortion` and `undistort_alpha`, read from that
node every 2 s, so `ros2 param set /lane_detector homography ...`
shows up here straight away. Nothing is drawn while nobody subscribes.
'''

import time

import numpy as np
import cv2

import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, DurabilityPolicy, qos_profile_sensor_data
from sensor_msgs.msg import Image
from std_msgs.msg import Float32, String
from nav_msgs.msg import Path
from geometry_msgs.msg import Point
from cv_bridge import CvBridge
from rcl_interfaces.srv import GetParameters

from qcar2_interfaces.msg import LaneEstimate, Detections, BehaviourCommand

try:
    from autonomy import lane_geometry
except ImportError:   # run from the source folder
    import lane_geometry


GREEN = (0, 255, 0)
RED = (0, 0, 255)
YELLOW = (0, 255, 255)
WHITE = (255, 255, 255)
GREY = (160, 160, 160)
MAGENTA = (255, 0, 255)


class VisionDebug(Node):

    def __init__(self):
        super().__init__('vision_debug')
        self.declare_parameter('image_topic', '/camera/csi_image')   # the lane detector's camera
        self.declare_parameter('detector_debug_topic', '/traffic_system_detector/debug_image')
        self.declare_parameter('rate', 10.0)              # Hz, max output rate
        # m ahead of the rear axle; the lane is drawn over the range the detector
        # measured it, the car's center line over this range
        self.declare_parameter('x_min', 0.60)
        self.declare_parameter('x_max', 1.30)

        self.bridge = CvBridge()
        self.camera = None              # (time, msg)
        self.detector_debug = None      # (time, msg)
        self.lane = None                # (time, LaneEstimate)
        self.detections = None          # (time, Detections)
        self.behaviour = None           # (time, BehaviourCommand)
        self.lane_shift = None          # (time, float)
        self.steering = None            # (time, float) path follower steering command [rad]
        self.path_ahead = None          # (time, Path) path follower's path, car frame
        self.pose_offset = None         # (time, Point) camera position correction
        self.avoidance = None           # (time, str) path follower obstacle avoidance "STATE: reason"
        self.H_img2ground = None
        self.H_ground2img = None
        self.lane_enabled = None        # path_follower lane_correction_enable
        self.camera_params = None       # lane_detector camera settings
        self.undistorter = None

        self.create_subscription(Image, self.get_parameter('image_topic').value,
                                 lambda m: setattr(self, 'camera', (time.time(), m)), qos_profile_sensor_data)
        self.create_subscription(Image, self.get_parameter('detector_debug_topic').value,
                                 lambda m: setattr(self, 'detector_debug', (time.time(), m)), 1)
        self.create_subscription(LaneEstimate, '/lane_estimate',
                                 lambda m: setattr(self, 'lane', (time.time(), m)), 10)
        self.create_subscription(Detections, '/detections',
                                 lambda m: setattr(self, 'detections', (time.time(), m)), 10)
        self.create_subscription(BehaviourCommand, '/behaviour/command',
                                 lambda m: setattr(self, 'behaviour', (time.time(), m)), 10)
        self.create_subscription(Float32, '/path_follower/lane_shift',
                                 lambda m: setattr(self, 'lane_shift', (time.time(), m.data)), 10)
        self.create_subscription(Float32, '/path_follower/steering',
                                 lambda m: setattr(self, 'steering', (time.time(), m.data)), 10)
        self.create_subscription(Path, '/path_follower/path_ahead',
                                 lambda m: setattr(self, 'path_ahead', (time.time(), m)), 1)
        self.create_subscription(Point, '/path_follower/pose_offset',
                                 lambda m: setattr(self, 'pose_offset', (time.time(), m)), 1)
        self.create_subscription(String, '/path_follower/avoidance',
                                 lambda m: setattr(self, 'avoidance', (time.time(), m.data)), 10)

        self.debug_pub = self.create_publisher(Image, '/vision/debug_image', 1)

        self.lane_param_client = self.create_client(GetParameters, '/lane_detector/get_parameters')
        self.follower_param_client = self.create_client(GetParameters, '/path_follower/get_parameters')
        self.create_timer(2.0, self._refresh_parameters)
        self.create_timer(1.0 / max(1.0, float(self.get_parameter('rate').value)), self._draw)
        self.get_logger().info('Publishing /vision/debug_image (only while someone is watching)')

    # region: parameters from the other nodes
    def _refresh_parameters(self):
        if self.lane_param_client.service_is_ready():
            req = GetParameters.Request(names=['homography', 'camera', 'camera_matrix',
                                               'distortion', 'undistort_alpha'])
            self.lane_param_client.call_async(req).add_done_callback(self._on_homography)
        if self.follower_param_client.service_is_ready():
            req = GetParameters.Request(names=['lane_correction_enable'])
            self.follower_param_client.call_async(req).add_done_callback(self._on_follower)

    def _on_homography(self, future):
        try:
            res = future.result().values
            values = list(res[0].double_array_value)
            cam = (res[1].string_value or 'csi', tuple(res[2].double_array_value),
                   tuple(res[3].double_array_value), float(res[4].double_value))
        except Exception:  # noqa: BLE001
            return
        if cam != self.camera_params:
            try:
                K, dist, size = lane_geometry.camera_model(cam[0], list(cam[1]), list(cam[2]))
                self.undistorter = lane_geometry.Undistorter(K, dist, size, cam[3])
                self.camera_params = cam
            except ValueError as ex:
                self.get_logger().warn(str(ex), throttle_duration_sec=10.0)
        if len(values) != 9:
            return
        H = np.array(values, dtype=float).reshape(3, 3)
        if abs(np.linalg.det(H)) < 1e-12:
            self.H_img2ground = self.H_ground2img = None
            return
        self.H_img2ground = H
        self.H_ground2img = np.linalg.inv(H)

    def _on_follower(self, future):
        try:
            self.lane_enabled = bool(future.result().values[0].bool_value)
        except Exception:  # noqa: BLE001
            pass
    # endregion

    @staticmethod
    def _fresh(item, age=1.0):
        return item is not None and time.time() - item[0] < age

    def _project(self, xs, ys):
        u, v, ok = lane_geometry.project_ground(self.H_img2ground, xs, ys)
        return np.stack([u[ok], v[ok]], axis=1)

    def _polyline(self, vis, xs, ys, colour, thickness):
        pts = self._project(xs, ys)
        if len(pts) >= 2:
            cv2.polylines(vis, [np.round(pts).astype(np.int32)], False, colour, thickness, cv2.LINE_AA)

    def _draw(self):
        if self.debug_pub.get_subscription_count() == 0:
            return
        base = self.camera
        if base is None:
            return
        try:
            vis = self.bridge.imgmsg_to_cv2(base[1], desired_encoding='bgr8')
        except Exception:  # noqa: BLE001
            return
        if vis.size == 0:
            return
        # the homography is defined on the undistorted image
        vis = (self.undistorter.undistort(vis) if self.undistorter is not None else vis).copy()
        h, w = vis.shape[:2]
        x_min = float(self.get_parameter('x_min').value)
        x_max = float(self.get_parameter('x_max').value)
        xs = np.linspace(x_min, x_max, 30)

        lane = self.lane[1] if self._fresh(self.lane, 0.5) else None
        if self.H_ground2img is not None:
            # the car's own center line on the ground
            self._polyline(vis, xs, np.zeros_like(xs), RED, 1)
            if lane is not None and lane.valid:
                if lane.x_max > lane.x_min:
                    xs = np.linspace(lane.x_min, lane.x_max, 30)
                c = lane.c0 + lane.c1 * xs + lane.c2 * xs * xs
                half = 0.5 * lane.lane_width
                self._polyline(vis, xs, c + half, YELLOW, 1)
                self._polyline(vis, xs, c - half, WHITE, 1)
                self._polyline(vis, xs, c, GREEN, 2)
            # the path the controller follows, where the pose puts it
            if self._fresh(self.path_ahead, 0.5):
                px = np.array([ps.pose.position.x for ps in self.path_ahead[1].poses])
                py = np.array([ps.pose.position.y for ps in self.path_ahead[1].poses])
                keep = px >= 0.3
                px, py = px[keep], py[keep]
                if len(px) >= 2:
                    self._polyline(vis, px, py, MAGENTA, 2)
                    for x, y in zip(px[::2], py[::2]):
                        for u, v in self._project(np.array([x]), np.array([y])):
                            if 0 <= u < w and 0 <= v < h:
                                cv2.circle(vis, (int(round(u)), int(round(v))), 3, MAGENTA, -1, cv2.LINE_AA)

        lines = self._panel_lines(lane)
        panel_h = 18 * len(lines) + 8
        # after the lane (it is another camera's image), top right just under the
        # panel: over the ceiling, clear of the road edges at the bottom
        self._inset(vis, panel_h)
        overlay = vis.copy()
        cv2.rectangle(overlay, (0, 0), (w, panel_h), (0, 0, 0), -1)
        vis = cv2.addWeighted(overlay, 0.55, vis, 0.45, 0)
        for i, (text, colour) in enumerate(lines):
            cv2.putText(vis, text, (6, 16 + 18 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.47, colour, 1, cv2.LINE_AA)

        out = self.bridge.cv2_to_imgmsg(vis, 'bgr8')
        out.header = base[1].header
        self.debug_pub.publish(out)

    def _inset(self, vis, top):
        '''Traffic detector debug image (other camera) in the top-right corner,
        just below the text panel.'''
        if not self._fresh(self.detector_debug, 0.5):
            return
        try:
            det = self.bridge.imgmsg_to_cv2(self.detector_debug[1], desired_encoding='bgr8')
        except Exception:  # noqa: BLE001
            return
        if det.size == 0:
            return
        h, w = vis.shape[:2]
        iw = w // 4
        ih = max(1, int(det.shape[0] * iw / det.shape[1]))
        if top + ih >= h:
            return
        vis[top:top + ih, w - iw:] = cv2.resize(det, (iw, ih), interpolation=cv2.INTER_AREA)
        cv2.rectangle(vis, (w - iw, top), (w - 1, top + ih - 1), WHITE, 1)

    def _panel_lines(self, lane):
        lines = []
        if self.H_ground2img is None:
            lines.append(('LANE: no homography - run lane_calibrator', RED))
        elif lane is None:
            lines.append(('LANE: no /lane_estimate', RED))
        elif not lane.valid:
            lines.append((f'LANE: not found (conf {lane.confidence:.2f})', RED))
        else:
            sides = ('Y' if lane.left_line_detected else '-') + ('W' if lane.right_line_detected else '-')
            lines.append((f'LANE: off {100 * lane.lateral_offset:+.1f} cm  hdg '
                          f'{np.degrees(lane.heading_error):+.1f} deg  conf {lane.confidence:.2f}  '
                          f'lines {sides}  width {100 * lane.lane_width:.0f} cm', GREEN))

        shift = self.lane_shift[1] if self._fresh(self.lane_shift) else None
        if self.lane_enabled is None:
            state = 'unknown (path_follower not running?)'
        else:
            state = 'ON' if self.lane_enabled else 'OFF (lane_correction_enable false)'
        colour = GREEN if self.lane_enabled else GREY
        text = f'CORRECTION: {state}'
        if shift is not None:
            text += f'  shift {100 * shift:+.1f} cm'
        if self._fresh(self.steering):
            # steering command; 0.60 rad is the limit (max_steering_angle)
            text += f'  steer {self.steering[1]:+.2f} rad'
        lines.append((text, colour))

        if self._fresh(self.pose_offset):
            o = self.pose_offset[1]
            if o.z < 0:
                lines.append(('POSITION: camera correction off (pose_correction_enable false)', GREY))
            else:
                path_note = 'path = magenta' if self._fresh(self.path_ahead, 0.5) else \
                    'path late (> 0.5 s): follower loop slow?'
                lines.append((f'POSITION: offset dx {100 * o.x:+.1f} dy {100 * o.y:+.1f} cm '
                              f'(+/- {100 * o.z:.1f})   {path_note}', MAGENTA))
        else:
            lines.append(('POSITION: no route active', GREY))

        if self._fresh(self.avoidance):
            text = self.avoidance[1]
            state = text.split(':')[0]
            colour = RED if state in ('BLOCKED', 'EMERGENCY') else \
                (YELLOW if state in ('PASSING', 'APPROACH') else GREEN)
            lines.append((f'AVOID: {text}'[:90], colour))

        if self._fresh(self.behaviour):
            b = self.behaviour[1]
            colour = RED if b.speed_factor <= 0.01 else (YELLOW if b.speed_factor < 0.99 else GREEN)
            lines.append((f'BEHAVIOUR: {b.state} x{b.speed_factor:.2f}  {b.reason}'[:90], colour))
        else:
            lines.append(('BEHAVIOUR: no /behaviour/command', GREY))

        if self._fresh(self.detections):
            dets = self.detections[1].detections
            if not dets:
                lines.append(('DETECTIONS: none', GREY))
            for d in dets[:5]:
                label = d.label + (f' ({d.light_color})' if d.light_color else '')
                dist = f'{d.distance:.2f} m' if d.distance > 0 else '? m'
                lines.append((f'  {label}  {dist}  conf {d.confidence:.2f}  x {d.x_center:.2f}', YELLOW))
        else:
            lines.append(('DETECTIONS: no /detections (detector down?)', RED))
        return lines


def main():
    rclpy.init()
    node = VisionDebug()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    node.destroy_node()
    if rclpy.ok():
        rclpy.shutdown()


if __name__ == '__main__':
    main()
