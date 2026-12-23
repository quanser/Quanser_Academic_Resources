#! /usr/bin/env python3

'''
Pose debug image on /pose/debug_image: where a pose source says the QCar 2 is, and
whether that pose jitters. Works with any localization, in any activity:

    ros2 run qcar2_autonomy pose_debug                                          /slam/pose
    ros2 run qcar2_autonomy pose_debug --ros-args -p pose_topic:=/ekf_odom      another topic
    ros2 run qcar2_autonomy pose_debug --ros-args -p pose_topic:=tf             TF (Cartographer)
    ros2 run qcar2_autonomy pose_debug --ros-args -p map:=sdcs                  on the SDCS road map

    ros2 run rqt_image_view rqt_image_view /pose/debug_image

  left    overview. map:=grid (default): a metric grid that grows with the drive, and
          everywhere the car has been. map:=sdcs: the SDCS road map with node
          numbers, for poses in road map coordinates
  right   a close-up of the ground around the car. Every pose is one cyan dot, so a
          steady pose gives an even line of dots and a jittering one scatters. The
          view stays still while the car moves inside it, and only jumps when the
          car nears its edge, so any shaking you see is the pose. Below it, a graph of the
          pose's deviation from its own smoothed track, sideways and along the car
  bottom  source, pose, speed and jitter numbers, and what else is available

Pose sources: geometry_msgs PoseStamped or PoseWithCovarianceStamped, nav_msgs
Odometry (the type is found from the topic), or `tf` for map_frame -> base_frame.
Switch while running:  ros2 param set /pose_debug pose_topic /ekf_pose_estimate

Optional, shown when present:
  path_topic          any nav_msgs/Path in the frame of the pose, e.g. Nav2's /plan
  path_follower       with map:=sdcs, its route (rebuilt from node_values and
                      path_scale, because /planned_path holds only the part already
                      driven); and its camera position correction, if it uses the
                      same pose topic: the car is then drawn at the corrected pose
  behaviour_planner   its state

The jitter numbers compare each pose with a smooth curve (Savitzky-Golay, quadratic, 0.5 s;
up to 1.5 s for slow sources) through the poses around it. That needs at least 5 poses
a second. They show fast noise and
steps. A slow drift or a constant offset does not count as jitter. A red cross marks a
jump: a pose more than jump_threshold away from where the previous motion puts it.

This node only listens. Nothing is drawn while nobody subscribes.
'''

import math
import time
from collections import deque

import numpy as np
import cv2
from scipy.signal import savgol_filter

import rclpy
import rclpy.time
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Image
from std_msgs.msg import Bool, String
from nav_msgs.msg import Odometry, Path
from geometry_msgs.msg import Point, PoseStamped, PoseWithCovarianceStamped
from cv_bridge import CvBridge
from rcl_interfaces.msg import SetParametersResult
from rcl_interfaces.srv import GetParameters

from qcar2_interfaces.msg import BehaviourCommand

try:
    from autonomy import stanley
except ImportError:   # run from the source folder
    import stanley


# BGR
BACKGROUND = (38, 34, 30)
ROAD = (74, 68, 62)
NODE = (170, 165, 160)
WHITE = (255, 255, 255)
GREY = (165, 165, 165)
GREEN = (90, 220, 90)
YELLOW = (0, 220, 255)
RED = (70, 70, 255)
MAGENTA = (255, 60, 255)
DRIVEN = (140, 60, 140)
CYAN = (255, 230, 60)
ORANGE = (30, 150, 255)
HISTORY = (150, 130, 60)
FONT = cv2.FONT_HERSHEY_SIMPLEX

LANE_WIDTH = 0.27                 # m, drawn width of one lane
# car outline from the rear axle [m]: rear bumper, front bumper, half width
CAR_REAR, CAR_FRONT, CAR_HALF_WIDTH = -0.085, 0.34, 0.096

MAP_SIZE = (560, 720)             # px (width, height)
ZOOM_SIZE = (580, 380)
PLOT_SIZE = (580, 130)
POSE_GAP = 0.4                    # s without a pose = localization reset, the trail restarts
                                  # (or 5 pose intervals, for sources slower than 12 Hz)
HISTORY_STEP = 0.02               # m between the points kept of the whole drive

# message types a pose can come in
POSE_TYPES = {
    'geometry_msgs/msg/PoseStamped': (PoseStamped, lambda m: m.pose),
    'geometry_msgs/msg/PoseWithCovarianceStamped': (PoseWithCovarianceStamped, lambda m: m.pose.pose),
    'nav_msgs/msg/Odometry': (Odometry, lambda m: m.pose.pose),
}


class View:
    '''Map metres to pixels, x to the right and y up.'''

    def __init__(self, size, centre, scale):
        self.size, self.centre, self.scale = size, centre, scale

    def px(self, x, y):
        u = self.size[0] / 2 + (np.asarray(x, dtype=float) - self.centre[0]) * self.scale
        v = self.size[1] / 2 - (np.asarray(y, dtype=float) - self.centre[1]) * self.scale
        return np.stack([u, v], axis=-1)

    def line(self, img, x, y, colour, width):
        if len(x) >= 2:
            # 1/16 px, so millimetres survive the rounding
            pts = np.clip(self.px(x, y) * 16, -1e6, 1e6)
            cv2.polylines(img, [np.round(pts).astype(np.int32)], False, colour, width, cv2.LINE_AA, 4)

    def dots(self, img, x, y, colour, radius):
        pts = self.px(x, y)
        ok = np.all((pts > -20) & (pts < np.array(self.size) + 20), axis=1)
        for u, v in np.round(pts[ok] * 16).astype(int):
            cv2.circle(img, (int(u), int(v)), radius * 16, colour, -1, cv2.LINE_AA, 4)


def jitter(t, x, y, th, window=0.5):
    '''Deviation of the poses from their own smoothed track.

    Returns (sideways [m], along [m], heading [rad]) for each sample, in the car's
    frame (+ = left, forward, counter-clockwise), or None with too few poses
    (fewer than about 5 a second).'''
    t = np.asarray(t, dtype=float)
    if len(t) < 8 or t[-1] - t[0] < window:
        return None
    # evenly spaced samples for the filter
    n = len(t)
    dt = (t[-1] - t[0]) / (n - 1)
    # slow sources need a longer window for enough poses, but beyond 1.5 s the smooth
    # curve no longer follows the drive and would report jitter that is not there
    k = max(round(window / dt), min(15, round(1.5 / dt))) | 1
    if k < 7:
        return None
    k = max(5, min(k, n if n % 2 else n - 1))
    tu = np.linspace(t[0], t[-1], n)
    th = np.unwrap(np.asarray(th, dtype=float))
    res = []
    for v in (np.asarray(x, dtype=float), np.asarray(y, dtype=float), th):
        smooth = savgol_filter(np.interp(tu, t, v), k, 2)
        res.append(v - np.interp(t, tu, smooth))
    c, s = np.cos(th - res[2]), np.sin(th - res[2])
    return -s * res[0] + c * res[1], c * res[0] + s * res[1], res[2]


class PoseTrack:
    '''The last seconds of poses, with jump detection. No ROS in here.'''

    def __init__(self, seconds=10.0, jump_threshold=0.05):
        self.seconds = seconds
        self.jump_threshold = jump_threshold
        self.poses = deque()        # (t, x, y, theta)
        self.jumps = deque()        # (t, x, y)
        self.jump_count = 0
        self.history = deque(maxlen=20000)      # (x, y) of the whole drive, thinned

    def clear(self):
        self.poses.clear()
        self.jumps.clear()
        self.history.clear()

    def gap(self):
        '''Seconds without a pose that count as an interruption.'''
        q = self.poses
        n = min(len(q), 50)
        if n < 2:
            return 2.0
        return max(POSE_GAP, 5.0 * (q[-1][0] - q[-n][0]) / (n - 1))

    def add(self, t, x, y, th):
        q = self.poses
        if q and (t - q[-1][0] > self.gap() or t < q[-1][0]):
            self.clear()
        if q and t == q[-1][0]:
            return
        if len(q) >= 3 and t - q[-1][0] <= 0.25:     # slower: the car may have turned
            # where the motion of the last 0.3 s puts the car now
            last = q[-1]
            first = last
            for p in reversed(q):
                first = p
                if last[0] - p[0] >= 0.3:
                    break
            span = last[0] - first[0]
            if span > 0.1:
                f = (t - last[0]) / span
                px = last[1] + f * (last[1] - first[1])
                py = last[2] + f * (last[2] - first[2])
                if math.hypot(x - px, y - py) > self.jump_threshold:
                    self.jumps.append((t, x, y))
                    self.jump_count += 1
        q.append((t, x, y, th))
        h = self.history
        if not h or math.hypot(x - h[-1][0], y - h[-1][1]) > HISTORY_STEP:
            h.append((x, y))
        while q[0][0] < t - self.seconds:
            q.popleft()
        while self.jumps and self.jumps[0][0] < t - self.seconds:
            self.jumps.popleft()

    def arrays(self):
        return np.array(self.poses, dtype=float).reshape(-1, 4).T

    def rates(self):
        '''(poses per second, poses per second that differ from the one before),
        over the last 2 s.'''
        t, x, y, th = self.arrays()
        if len(t) < 3:
            return 0.0, 0.0
        keep = t >= t[-1] - 2.0
        t, p = t[keep], np.stack([x, y, th])[:, keep]
        if len(t) < 3 or t[-1] <= t[0]:
            return 0.0, 0.0
        new = np.any(np.diff(p, axis=1) != 0.0, axis=0)
        return (len(t) - 1) / (t[-1] - t[0]), np.count_nonzero(new) / (t[-1] - t[0])

    def motion(self):
        '''Speed [m/s, + = forward] and yaw rate [rad/s] over the last 0.5 s.'''
        t, x, y, th = self.arrays()
        keep = t >= t[-1] - 0.5 if len(t) else []
        if len(t) < 5 or np.count_nonzero(keep) < 5:
            return None
        t = t[keep] - t[-1]
        vx, vy = np.polyfit(t, x[keep], 1)[0], np.polyfit(t, y[keep], 1)[0]
        a = float(th[-1])
        return vx * math.cos(a) + vy * math.sin(a), float(np.polyfit(t, np.unwrap(th[keep]), 1)[0])


class PoseDebug(Node):

    def __init__(self):
        super().__init__('pose_debug')
        self.declare_parameter('pose_topic', '/slam/pose')    # a pose topic, or 'tf'
        self.declare_parameter('map_frame', 'map')            # pose_topic tf: from this frame
        self.declare_parameter('base_frame', 'base_link')     # ... to this one
        self.declare_parameter('map', 'grid')                 # grid or sdcs
        self.declare_parameter('path_topic', '')              # nav_msgs/Path to draw, '' = none
        self.declare_parameter('rate', 5.0)               # Hz, output rate; every pose is drawn anyway
        self.declare_parameter('trail_seconds', 10.0)     # poses kept and graphed
        self.declare_parameter('zoom_width', 1.2)         # m of ground across the close-up
        self.declare_parameter('graph_range', 0.03)       # m, +/- range of the jitter graph
        self.declare_parameter('jump_threshold', 0.05)    # m, marks a jump
        self.add_on_set_parameters_callback(self._check_parameters)

        self.bridge = CvBridge()
        self.track = PoseTrack()
        self.source = None              # connected pose source: topic, or ('tf', from, to)
        self.source_sub = None
        self.source_note = ''           # why there is no pose
        self.tf_buffer = self.tf_listener = None
        self.pose_rx = None             # time the last pose arrived
        self.path_topic = ''
        self.path_sub = None

        self.pose_offset = None         # (time, Point) camera position correction
        self.path_ahead = None          # (time, Path) route the controller follows, car frame
        self.avoidance = None           # (time, str)
        self.behaviour = None           # (time, BehaviourCommand)
        self.finished = None            # (time, bool) /path_status
        self.follower_topic = None      # pose topic the path follower uses

        self.route_key = None           # (nodes, scale) of a path follower route
        self.route = None               # 2 x N points
        self.route_left = None          # m to go from each point
        self.route_idx = 0
        self.started = False            # path follower's start_path
        self.zoom_centre = None

        self.road_map_class = None      # hal's SDCSRoadMap, imported only when needed
        self.roads = self.nodes = None
        self.roads_shown = False
        self.map_mode = None            # 'sdcs' or 'grid'
        self.map_key = None             # what the background below was drawn for
        self.map_view = self.map_img = None
        self.scale = 1.0                # path_scale of the road map

        self.create_subscription(Point, '/path_follower/pose_offset',
                                 lambda m: setattr(self, 'pose_offset', (time.time(), m)), 1)
        self.create_subscription(Path, '/path_follower/path_ahead',
                                 lambda m: setattr(self, 'path_ahead', (time.time(), m)), 1)
        self.create_subscription(String, '/path_follower/avoidance',
                                 lambda m: setattr(self, 'avoidance', (time.time(), m.data)), 10)
        self.create_subscription(BehaviourCommand, '/behaviour/command',
                                 lambda m: setattr(self, 'behaviour', (time.time(), m)), 10)
        self.create_subscription(Bool, '/path_status', self._on_finished, 1)
        self.debug_pub = self.create_publisher(Image, '/pose/debug_image', 1)

        self.param_client = self.create_client(GetParameters, '/path_follower/get_parameters')
        self._configure()
        self.create_timer(0.5, self._configure)
        self.create_timer(0.5, self._refresh_route)
        self.create_timer(0.01, self._poll_tf)
        self.create_timer(1.0 / max(0.5, float(self.get_parameter('rate').value)), self._draw)
        self.get_logger().info('Publishing /pose/debug_image (only while someone is watching)')

    # region: settings and pose source
    @staticmethod
    def _check_parameters(params):
        for p in params:
            if p.name == 'map' and p.value not in ('grid', 'sdcs'):
                return SetParametersResult(successful=False, reason='map must be grid or sdcs')
            if p.name in ('trail_seconds', 'zoom_width', 'graph_range', 'jump_threshold') and not p.value > 0:
                return SetParametersResult(successful=False, reason=f'{p.name} must be above 0')
        return SetParametersResult(successful=True)

    def _configure(self):
        '''Apply the parameters; called twice a second, so all of them (but rate) are live
        and a pose topic may appear after this node starts.'''
        def get(name):
            return self.get_parameter(name).value
        self.track.seconds = max(1.0, float(get('trail_seconds')))
        self.track.jump_threshold = float(get('jump_threshold'))
        if get('map') != self.map_mode:
            self._set_map(get('map'))
        self._connect_pose(str(get('pose_topic')).strip())
        topic = str(get('path_topic')).strip()
        if topic != self.path_topic:
            if self.path_sub is not None:
                self.destroy_subscription(self.path_sub)
            self.path_topic, self.route, self.route_key = topic, None, None
            self.path_sub = self.create_subscription(Path, topic, self._on_path, 1) if topic else None

    def _connect_pose(self, topic):
        if topic.lower() == 'tf':
            wanted = ('tf', self.get_parameter('map_frame').value, self.get_parameter('base_frame').value)
        else:
            wanted = topic if topic.startswith('/') else '/' + topic
        if wanted == self.source:
            return
        if self.source is not None:
            self._disconnect_pose()
        if topic.lower() == 'tf':
            import tf2_ros
            self.tf_buffer = tf2_ros.Buffer()
            self.tf_listener = tf2_ros.TransformListener(self.tf_buffer, self)
            self.source = wanted
            self.source_note = f'no transform {wanted[1]} -> {wanted[2]}'
            return
        types = dict(self.get_topic_names_and_types()).get(wanted, [])
        if not types or not self.count_publishers(wanted):
            self.source_note = f'{wanted} is not published'
            return
        known = [n for n in types if n in POSE_TYPES]
        if not known:
            self.source_note = f'{wanted} is a {types[0]}, not a pose'
            return
        cls, pose_of = POSE_TYPES[known[0]]
        # match a best-effort publisher; otherwise reliable, so no pose is lost. Deep
        # queue: poses arrive while an image is being drawn.
        best_effort = any(i.qos_profile.reliability == ReliabilityPolicy.BEST_EFFORT
                          for i in self.get_publishers_info_by_topic(wanted))
        qos = QoSProfile(depth=200, reliability=ReliabilityPolicy.BEST_EFFORT if best_effort
                         else ReliabilityPolicy.RELIABLE)
        self.source_sub = self.create_subscription(
            cls, wanted, lambda m: self._add_pose(m.header.stamp, pose_of(m).position, pose_of(m).orientation), qos)
        self.source, self.source_note = wanted, f'no messages on {wanted}'
        self.get_logger().info(f'Pose source {wanted} ({known[0]})')

    def _disconnect_pose(self):
        if self.source_sub is not None:
            self.destroy_subscription(self.source_sub)
            self.source_sub = None
        if self.tf_listener is not None:
            self.tf_listener.unregister()
            self.tf_buffer = self.tf_listener = None
        self.source = self.pose_rx = self.zoom_centre = None
        self.track.clear()
        self.track.jump_count = 0

    def _available(self):
        '''Pose topics that could be used instead.'''
        return sorted(n for n, types in self.get_topic_names_and_types()
                      if n != self.source and any(k in POSE_TYPES for k in types) and self.count_publishers(n))

    def _poll_tf(self):
        if self.tf_buffer is None:
            return
        try:
            tf = self.tf_buffer.lookup_transform(self.source[1], self.source[2], rclpy.time.Time())
        except Exception:  # noqa: BLE001   not there (yet)
            return
        last = self.track.poses[-1][0] if self.track.poses else None
        if last != self._seconds(tf.header.stamp):      # otherwise the one already seen
            self._add_pose(tf.header.stamp, tf.transform.translation, tf.transform.rotation)

    @staticmethod
    def _seconds(stamp):
        return stamp.sec + 1e-9 * stamp.nanosec

    def _add_pose(self, stamp, p, q):
        if not all(math.isfinite(v) for v in (p.x, p.y, q.x, q.y, q.z, q.w)):
            return
        # the sender's time stamp: arrival times jitter by themselves
        t = self._seconds(stamp) or time.time()
        yaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
        self.track.add(t, p.x, p.y, yaw)
        self.pose_rx = time.time()
    # endregion

    # region: map background
    def _set_map(self, mode):
        self.map_mode, self.map_key = mode, None
        if self.route_key is not None:      # a path follower route: only on the road map
            self.route = self.route_key = None
        if mode == 'sdcs' and self.roads is None:
            try:
                from hal.products.mats import SDCSRoadMap
                self.road_map_class = SDCSRoadMap
                road_map = SDCSRoadMap()
                self.roads = [np.asarray(e.waypoints, dtype=float) for e in road_map.edges
                              if e.waypoints is not None and np.shape(e.waypoints)[1] >= 2]
                self.nodes = [np.asarray(n.pose, dtype=float).ravel()[:3] for n in road_map.nodes]
            except ImportError as ex:
                self.get_logger().warn(f'map sdcs needs Quanser hal ({ex}); showing the grid')
        self.roads_shown = mode == 'sdcs' and self.roads is not None

    def _background(self):
        '''Redraw the overview's background when it has to change.'''
        key = ('sdcs', self.scale) if self.roads_shown else self._grid_area()
        if key == self.map_key:
            return
        self.map_key = key
        w, h = MAP_SIZE
        img = np.full((h, w, 3), BACKGROUND, np.uint8)
        if self.roads_shown:
            pts = np.concatenate(self.roads, axis=1) * self.scale
            lo, hi, margin = pts.min(axis=1), pts.max(axis=1), 0.35
        else:
            lo, hi, margin = np.array(key[:2], float), np.array(key[2:], float), 0.0
        s = min(w / (hi[0] - lo[0] + 2 * margin), h / (hi[1] - lo[1] + 2 * margin))
        view = View(MAP_SIZE, (lo + hi) / 2, s)
        if self.roads_shown:
            self._draw_roads(img, view)
            # numbers on the right of each lane, off the road
            for i, (x, y, th) in enumerate(self.nodes):
                x, y = x * self.scale, y * self.scale
                view.dots(img, [x], [y], NODE, 3)
                u, v = view.px(x + 0.23 * math.sin(th), y - 0.23 * math.cos(th))
                (tw, tk), _ = cv2.getTextSize(str(i), FONT, 0.42, 1)
                cv2.putText(img, str(i), (int(u - tw / 2), int(v + tk / 2)), FONT, 0.42, NODE, 1, cv2.LINE_AA)
        else:
            step = next((k for k in (0.5, 1, 2, 5, 10, 20, 50, 100) if k * s >= 45), 200)
            self._draw_grid(img, view, step, labels=True)
        self.map_view, self.map_img = view, img

    def _grid_area(self):
        '''Area of the grid (x0, y0, x1, y1), in whole metres around the drive, at least
        4 m each way. It only grows, so the overview does not shake with the pose.'''
        pts = np.array(self.track.history, dtype=float).reshape(-1, 2)
        if self.route is not None:
            pts = np.concatenate([pts, self.route.T])
        if not len(pts):
            return self.map_key or (-2, -2, 2, 2)
        lo, hi = np.floor(pts.min(axis=0) - 0.4), np.ceil(pts.max(axis=0) + 0.4)
        old = self.map_key
        # start afresh once the drive has moved right out of the old area
        if old is not None and np.all(lo < old[2:]) and np.all(hi > old[:2]):
            lo, hi = np.minimum(lo, old[:2]), np.maximum(hi, old[2:])
        short = np.maximum(0, 4 - (hi - lo))
        lo -= np.ceil(short / 2)
        hi += np.floor(short / 2)
        return tuple(int(v) for v in (*lo, *hi))

    def _draw_roads(self, img, view):
        for r in self.roads:
            view.line(img, r[0] * self.scale, r[1] * self.scale, ROAD, max(1, int(LANE_WIDTH * view.scale)))

    @staticmethod
    def _draw_grid(img, view, step, labels):
        w, h = view.size
        half = np.array([w, h]) / 2 / view.scale
        for axis in (0, 1):
            first = math.ceil((view.centre[axis] - half[axis]) / step)
            for k in range(first, int((view.centre[axis] + half[axis]) / step) + 1):
                a = k * step
                u, v = np.round(view.px(*((a, view.centre[1]) if axis == 0 else (view.centre[0], a)))).astype(int)
                colour = NODE if k == 0 and labels else ROAD
                if axis == 0:
                    cv2.line(img, (int(u), 0), (int(u), h), colour, 1)
                else:
                    cv2.line(img, (0, int(v)), (w, int(v)), colour, 1)
                if labels:
                    at = (int(u) + 4, h - 6) if axis == 0 else (4, int(v) - 5)
                    cv2.putText(img, f'{a:g}' + (' m' if k == 0 else ''), at, FONT, 0.4, NODE, 1, cv2.LINE_AA)
    # endregion

    # region: route
    def _refresh_route(self):
        if self.param_client.service_is_ready():
            req = GetParameters.Request(names=['node_values', 'path_scale', 'start_path', 'pose_topic'])
            self.param_client.call_async(req).add_done_callback(self._on_follower)
        elif self.route_key is not None:            # the path follower is gone
            self.route = self.route_key = self.follower_topic = None

    def _on_follower(self, future):
        try:
            v = future.result().values
            nodes = tuple(int(n) for n in v[0].integer_array_value)
            scale = float(v[1].double_value)
            self.started = any(v[2].bool_array_value)
            self.follower_topic = v[3].string_value
        except Exception:  # noqa: BLE001
            return
        # its route is in road map coordinates
        if self.roads_shown and not self.path_topic:
            self._set_nodes(nodes, scale)

    def _set_nodes(self, nodes, scale):
        if (nodes, scale) == self.route_key or len(nodes) < 2 or not 0.5 <= scale <= 1.5:
            return
        try:
            route = self.road_map_class().generate_path(list(nodes))
        except Exception:  # noqa: BLE001
            route = None
        new_nodes = self.route_key is None or self.route_key[0] != nodes
        self.route_key, self.scale = (nodes, scale), scale
        if route is None:
            self.route = None
            self.get_logger().warn(f'No route on the road map for nodes {list(nodes)}')
            return
        self._set_route(np.asarray(route, dtype=float) * scale)
        if new_nodes:               # a rescaled route keeps the progress along it
            self.route_idx = 0

    def _on_path(self, msg):
        pts = np.array([(p.pose.position.x, p.pose.position.y) for p in msg.poses], dtype=float)
        if len(pts) < 2:
            self.route = None
        elif self.route is None or self.route.shape != pts.T.shape or np.any(self.route != pts.T):
            self._set_route(pts.T)
            self.route_idx = 0

    def _set_route(self, route):
        step = np.hypot(*np.diff(route, axis=1))
        self.route_left = np.append(np.cumsum(step[::-1])[::-1], 0.0)
        self.route = route

    def _follow_route(self, x, y):
        '''Advance the progress along the route to the point nearest the car. It is
        searched near the last one, because routes can cross themselves; over the
        whole route when that is far off (car moved, or nobody was watching).'''
        wx, wy = self.route
        self.route_idx = stanley.nearest_index(wx, wy, x, y, min(self.route_idx, len(wx) - 1))
        if math.hypot(wx[self.route_idx] - x, wy[self.route_idx] - y) > 0.4:
            self.route_idx = int(np.argmin((wx - x) ** 2 + (wy - y) ** 2))

    def _on_finished(self, msg):
        if self.finished is not None and self.finished[1] and not msg.data:
            self.route_idx = 0          # started again, maybe on the same route
        self.finished = (time.time(), bool(msg.data))
    # endregion

    @staticmethod
    def _fresh(item, age=1.0):
        return item is not None and time.time() - item[0] < age

    def _offset(self):
        '''Camera position correction (dx, dy) of the path follower, or None when it is
        off or belongs to another pose source.'''
        if self.source == self.follower_topic and self._fresh(self.pose_offset) and self.pose_offset[1].z >= 0:
            return self.pose_offset[1].x, self.pose_offset[1].y
        return None

    # region: drawing
    def _draw(self):
        if self.debug_pub.get_subscription_count() == 0:
            return
        out = self.bridge.cv2_to_imgmsg(self.render(), 'bgr8')
        out.header.stamp = self.get_clock().now().to_msg()
        out.header.frame_id = 'map'
        self.debug_pub.publish(out)

    def render(self):
        t, x, y, th = self.track.arrays()
        car = None
        if len(t):
            off = self._offset() or (0.0, 0.0)
            car = (x[-1] + off[0], y[-1] + off[1], th[-1])
            if self.route is not None:
                self._follow_route(car[0], car[1])

        self._background()
        w = MAP_SIZE[0] + ZOOM_SIZE[0]
        img = np.full((MAP_SIZE[1], w, 3), BACKGROUND, np.uint8)
        overview = self.map_img.copy()
        if not self.roads_shown and len(self.track.history) > 1:
            self.map_view.line(overview, *np.array(self.track.history).T, HISTORY, 1)
        self._draw_scene(overview, self.map_view, x, y, car, close=False)
        img[:, :MAP_SIZE[0]] = overview

        zh, ph = ZOOM_SIZE[1], PLOT_SIZE[1]
        img[:zh, MAP_SIZE[0]:] = self._zoom(x, y, car)
        jit = jitter(t, x, y, th)
        img[zh:zh + ph, MAP_SIZE[0]:] = self._graph(t, jit)
        for i, (text, colour) in enumerate(self._panel_lines(t, jit)[:8]):
            cv2.putText(img, text, (MAP_SIZE[0] + 10, zh + ph + 24 + 23 * i), FONT, 0.48, colour, 1, cv2.LINE_AA)
        cv2.line(img, (MAP_SIZE[0], 0), (MAP_SIZE[0], img.shape[0]), GREY, 1)
        return img

    def _draw_scene(self, img, view, x, y, car, close):
        '''Route, pose trail, jumps and car, in the overview and in the close-up.'''
        if self.route is not None:
            i = self.route_idx
            view.line(img, self.route[0, :i + 1], self.route[1, :i + 1], DRIVEN, 2)
            view.line(img, self.route[0, i:], self.route[1, i:], MAGENTA, 2)
            view.dots(img, self.route[0, -1:], self.route[1, -1:], MAGENTA, 6)
        if car is not None and close:
            self._draw_car(img, view, car)
        if close:
            view.dots(img, x, y, CYAN, 2)
        else:
            view.line(img, x, y, CYAN, 2)
        for _, jx, jy in self.track.jumps:
            u, v = np.round(view.px(jx, jy)).astype(int)
            cv2.drawMarker(img, (int(u), int(v)), RED, cv2.MARKER_TILTED_CROSS, 14, 2, cv2.LINE_AA)
        if car is not None and not close:
            self._draw_car(img, view, car)

    def _draw_car(self, img, view, car):
        cx, cy, th = car
        c, s = math.cos(th), math.sin(th)

        def world(px, py):
            px, py = np.asarray(px), np.asarray(py)
            return cx + c * px - s * py, cy + s * px + c * py

        w = CAR_HALF_WIDTH
        view.line(img, *world([CAR_REAR, CAR_FRONT, CAR_FRONT, CAR_REAR, CAR_REAR], [-w, -w, w, w, -w]), ORANGE, 2)
        view.line(img, *world([0.0, CAR_FRONT], [0.0, 0.0]), ORANGE, 1)
        view.dots(img, [cx], [cy], ORANGE, 4)         # rear axle
        # the shifted route while the path follower passes an obstacle
        if self.source == self.follower_topic and self._fresh(self.avoidance) \
                and self.avoidance[1].startswith('PASSING') \
                and self._fresh(self.path_ahead, 0.5):
            px = [p.pose.position.x for p in self.path_ahead[1].poses]
            py = [p.pose.position.y for p in self.path_ahead[1].poses]
            view.line(img, *world(px, py), YELLOW, 2)

    def _zoom(self, x, y, car):
        w, h = ZOOM_SIZE
        img = np.full((h, w, 3), BACKGROUND, np.uint8)
        if car is None:
            cv2.putText(img, 'waiting for a pose', (200, h // 2), FONT, 0.6, GREY, 1, cv2.LINE_AA)
            return img
        scale = w / max(0.2, float(self.get_parameter('zoom_width').value))
        # Keep the view still, so that only the pose moves in it. It is re-centred
        # when the car leaves the middle, with the car's centre and not its axle.
        mid = np.array([car[0] + 0.13 * math.cos(car[2]), car[1] + 0.13 * math.sin(car[2])])
        room = np.array([w, h]) / scale * 0.22
        if self.zoom_centre is None or np.any(np.abs(mid - self.zoom_centre) > room):
            self.zoom_centre = mid
        view = View(ZOOM_SIZE, self.zoom_centre, scale)
        if self.roads_shown:
            self._draw_roads(img, view)
        else:
            self._draw_grid(img, view, 0.1, labels=False)
        self._draw_scene(img, view, x, y, car, close=True)
        # 10 cm scale bar
        n = int(0.1 * scale)
        cv2.line(img, (w - 20 - n, h - 16), (w - 20, h - 16), WHITE, 2)
        cv2.putText(img, '10 cm', (w - 20 - n, h - 24), FONT, 0.42, WHITE, 1, cv2.LINE_AA)
        cv2.putText(img, 'close-up: one dot per pose', (10, 20), FONT, 0.45, GREY, 1, cv2.LINE_AA)
        return img

    def _graph(self, t, jit):
        w, h = PLOT_SIZE
        img = np.full((h, w, 3), (24, 21, 18), np.uint8)
        rng = max(0.001, float(self.get_parameter('graph_range').value))
        left, mid, half = 52, h // 2 + 8, h // 2 - 16
        for f in (-1.0, 0.0, 1.0):
            v = int(mid - f * half)
            cv2.line(img, (left, v), (w - 1, v), ROAD, 1)
            cv2.putText(img, f'{100 * f * rng:+.0f} cm' if f else '0', (4, v + 4), FONT, 0.38, GREY, 1, cv2.LINE_AA)
        secs = self.track.seconds
        cv2.putText(img, f'pose jitter, last {secs:.0f} s:', (left, 13), FONT, 0.42, GREY, 1, cv2.LINE_AA)
        cv2.putText(img, 'sideways', (left + 175, 13), FONT, 0.42, CYAN, 1, cv2.LINE_AA)
        cv2.putText(img, 'along', (left + 255, 13), FONT, 0.42, YELLOW, 1, cv2.LINE_AA)
        if jit is None:
            return img
        u = left + (w - 1 - left) * (1.0 + (t - t[-1]) / secs)
        for values, colour in ((jit[1], YELLOW), (jit[0], CYAN)):
            v = mid - np.clip(values / rng, -1.15, 1.15) * half
            pts = np.round(np.stack([u, v], axis=1) * 16).astype(np.int32)
            cv2.polylines(img, [pts], False, colour, 1, cv2.LINE_AA, 4)
        return img

    def _panel_lines(self, t, jit):
        name = f'TF {self.source[1]} -> {self.source[2]}' if isinstance(self.source, tuple) else self.source
        if self.pose_rx is None:
            lines = [(f'POSE: {self.source_note}'[:70], RED)]
            others = self._available()
            if others:
                lines.append(('Pose topics found (ros2 param set /pose_debug pose_topic ...):', GREY))
                lines += [(f'   {n}'[:70], WHITE) for n in others[:6]]
            return lines
        silent = time.time() - self.pose_rx
        rate, new = self.track.rates()
        if silent > max(0.5, self.track.gap()):
            lines = [(f'SOURCE: {name}   lost, last pose {silent:.1f} s ago'[:70], RED)]
        else:
            lines = [(f'SOURCE: {name}   {rate:.0f} Hz ({new:.0f} Hz new)'[:70], CYAN)]
        _, x, y, th = self.track.poses[-1]
        text = f'POSE: x {x:+.3f}  y {y:+.3f}  {math.degrees(th):+.1f} deg'
        motion = self.track.motion()
        if motion is not None:
            text += f'   {motion[0]:+.2f} m/s  {math.degrees(motion[1]):+.0f} deg/s'
        lines.append((text, CYAN))

        if jit is None:
            lines.append(('JITTER: needs 5 poses a second' if 0 < rate < 5 else 'JITTER: collecting poses', GREY))
        else:
            recent = t >= t[-1] - 3.0
            side, along, head = (v[recent] for v in jit)
            peak = max(np.max(np.abs(side)), np.max(np.abs(along)))
            colour = RED if peak > 0.03 else (YELLOW if peak > 0.01 else GREEN)

            def stat(v, k, d):
                return f'{k * np.sqrt(np.mean(v * v)):.{d}f} / {k * np.max(np.abs(v)):.{d}f}'
            lines.append((f'JITTER (3 s, rms / peak): side {stat(side, 1000, 0)} mm  '
                          f'along {stat(along, 1000, 0)} mm', colour))
            lines.append((f'   heading {stat(head, 180 / math.pi, 2)} deg   '
                          f'jumps > {100 * self.track.jump_threshold:.0f} cm: {self.track.jump_count}',
                          RED if self.track.jumps else colour))

        if self.route is not None:
            left = f'{self.route_left[self.route_idx]:.1f} m to go'
            if self.route_key is None:
                lines.append((f'PATH: {self.path_topic}   {left}'[:70], MAGENTA))
            else:
                if self._fresh(self.finished) and self.finished[1]:
                    left = 'finished'
                elif not self.started:
                    left = 'not started'
                lines.append((f'ROUTE: {" > ".join(str(n) for n in self.route_key[0])}   {left}'[:70], MAGENTA))
        off = self._offset()
        if off is not None:
            lines.append((f'OFFSET (camera): dx {100 * off[0]:+.1f}  dy {100 * off[1]:+.1f} cm', ORANGE))
        if self._fresh(self.behaviour):
            b = self.behaviour[1]
            colour = RED if b.speed_factor <= 0.01 else (YELLOW if b.speed_factor < 0.99 else GREEN)
            text = f'BEHAVIOUR: {b.state} x{b.speed_factor:.2f}'
            if self._fresh(self.avoidance):
                text += '   AVOID: ' + self.avoidance[1].split(':')[0]
            lines.append((text[:70], colour))
        return lines
    # endregion


def main():
    rclpy.init()
    node = PoseDebug()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    node.destroy_node()
    if rclpy.ok():
        rclpy.shutdown()


if __name__ == '__main__':
    main()
