#! /usr/bin/env python3

# Quanser specific packages
from hal.products.mats import SDCSRoadMap
from pal.utilities.math import wrap_to_pi

# Generic python packages
import time  # Time library
import numpy as np
import scipy.signal as signal
from scipy.spatial.transform  import Rotation as R
from pal.utilities.scope import MultiScope

# ROS specific packages
from rclpy.duration import Duration # Handles time for ROS 2
import rclpy # Python client library for ROS 2
from geometry_msgs.msg import PoseStamped # Pose with ref frame and timestamp
from rclpy.node import Node
from nav_msgs.msg import Path
from geometry_msgs.msg import Twist, PoseStamped
from sensor_msgs.msg import Imu, JointState, LaserScan
from rcl_interfaces.msg import SetParametersResult
from rclpy.qos import qos_profile_sensor_data
from std_msgs.msg import Bool, Float32, String
from qcar2_interfaces.msg import LaneEstimate, BehaviourCommand
try:
    from autonomy import stanley, pose_correction, obstacle_avoidance
except ImportError:   # run from the source folder
    import stanley
    import pose_correction
    import obstacle_avoidance
from geometry_msgs.msg import Point


'''
Description:

Navigates a robot from an initial pose to a goal pose described by a series of
given nodes based on Quanser's SDCSRoadMap class
'''


class PathFollower(Node):

    def __init__(self):
      super().__init__('path_follower')

      # define new parameters for node to use
      self.declare_parameter('node_values', [0,8,10])
      self.waypoints = list(self.get_parameter("node_values").get_parameter_value().integer_array_value)

      self.declare_parameter('desired_speed', [0.5])   # m/s; the trip planner sets ride_speed on each ride
      self.desired_speed = list(self.get_parameter("desired_speed").get_parameter_value().double_array_value)


      self.declare_parameter('visualize_pose', [False])
      self.pose_visualize_flag = list(self.get_parameter("visualize_pose").get_parameter_value().bool_array_value)[0]

      '''
      ================= For future reference =================

      If using the nav_to_pose on virtual qcar these are the values to use if the QCar starts close to node 10

      Rotation for virtual
      33.0
      Translation for virtual
      1.05,0.9

      (the old notes also scaled the virtual car's path by 0.975; the
      waypoints are no longer scaled)

      If using the nav_to_pose on physical qcar but starting close to node 10
      Rotation
      44.0
      Translation
      1.15,0.55
      '''

      # Scale on the waypoints only (x and y about the SDCS map origin), for a
      # mat whose size differs from hal's SDCSRoadMap. 1.0 = the map as hal
      # defines it. The pose (SLAM, start node) is not scaled. Live:
      #   ros2 param set /path_follower path_scale 0.98
      # rescales the current route at once, keeping the car's progress along it.
      self.declare_parameter('path_scale', 1.0)
      self.scale = float(self.get_parameter('path_scale').value)
      if not 0.5 <= self.scale <= 1.5:
          raise ValueError(f'path_scale {self.scale} is outside 0.5 .. 1.5')
      if self.scale != 1.0:
          self.get_logger().info(f'Road map scaled by path_scale = {self.scale}')

      self.declare_parameter('start_path', [False])
      self.path_execute_flag = list(self.get_parameter("start_path").get_parameter_value().bool_array_value)[0]

      self.add_on_set_parameters_callback(self.parameter_update_callback)

      # ---------------- pose ----------------
      # geometry_msgs/PoseStamped of the rear axle in SDCS road map coordinates,
      # from slam_stream_bridge (/slam/pose). The LiDAR_SLAM_stream model already
      # fuses LiDAR, encoder and gyro, so it is used as is. Read once at startup.
      self.pose_topic = self.declare_parameter('pose_topic', '/slam/pose').get_parameter_value().string_value
      self.pose_timeout = self.declare_parameter('pose_timeout', 0.5).get_parameter_value().double_value
      self.pose_rx_time = None     # time.time() of the last good pose, None = none yet

      # parameters common to all methods
      self.dt = 1/200

      self.yaw = 0
      # butterworth filter parameters
      self.cutoff_frequency_filter = 15.0
      self.a1, self.b1 = self.filter_coefficients(self.cutoff_frequency_filter,self.dt)

      self.path_control_timer = self.create_timer(self.dt, self.path_planner)

      # Waypoint and path specific settings

      self.pose_subscriber = self.create_subscription(
          PoseStamped, self.pose_topic, self.pose_callback, 10)
      self.get_logger().info(f'Using pose from {self.pose_topic}')
      self.translation = [0,0,0]
      self.rotation =[0,0,0]
      self.wp  = SDCSRoadMap().generate_path(self.waypoints)*self.scale
      self.N = len(self.wp[0, :])
      self.wpi = 0
      self.stanley_idx = 0      # path index nearest the front axle (Stanley)
      self.wp_prior = []
      self.current_steering =0

      self.publisher = self.create_publisher(Twist,'/cmd_vel_nav', 1)
      # another node publishing /cmd_vel_nav (a second path follower left running,
      # for example) fights this one: commands alternate and the car jitters or
      # drives on its own. Checked once a second in path_planner.
      self.cmd_publisher_check_counter = 0
      self.other_cmd_publishers = 0
      self.cyclic = False

      # ---- steering (all live: ros2 param set /path_follower steering_gain 1.4)
      # 'stanley' (default): heading + cross-track error at the front axle plus
      # curvature feedforward (autonomy/stanley.py). 'pure_pursuit': the original.
      self.declare_parameter('steering_controller', 'stanley')
      self.declare_parameter('stanley_gain', 3.0)            # cross-track gain k [1/s]
      self.declare_parameter('stanley_softening', 0.3)       # m/s added to the speed in atan(k e / (ks + v))
      self.declare_parameter('stanley_curvature_ff', 0.0)    # x atan(L * path curvature); keep 0, see autonomy/stanley.py
      self.declare_parameter('stanley_ff_preview', 0.15)     # m of path ahead of the front axle the curvature is averaged over
      self.declare_parameter('stanley_ff_lead_time', 0.0)    # s: read that curvature speed*lead m further ahead, so the
                                                              # wheels are turning when the curve arrives (servo, pose delay)
      self.declare_parameter('stanley_lane_preview', 0.60)   # m ahead of the rear axle where the camera lane is compared with the path
      # pure pursuit angle x steering_gain, minus yaw damping, clipped to
      # +/- max_steering_angle. 0.6 rad is where Quanser's QCar drivers clip the
      # steering command (hal/pal qcar.py).
      self.declare_parameter('steering_gain', 1.2)
      self.declare_parameter('max_steering_angle', 0.6)
      # rad per rad/s of yaw-rate ERROR (measured minus what the current steering
      # should give at the measured speed). Damps oscillation without taking
      # steering away in a steady turn, as damping the raw yaw rate did
      # (old behaviour: 5 * pi/180 = 0.087 on the raw yaw rate).
      self.declare_parameter('steering_yaw_damping', 0.087)
      # lookahead = clip(lookahead_gain * speed, lookahead_min, lookahead_max) [m].
      # Shorter follows tight curves more closely; too short weaves on straights.
      self.declare_parameter('lookahead_gain', 0.5)
      self.declare_parameter('lookahead_min', 0.512)   # was fixed at 2 x wheelbase
      self.declare_parameter('lookahead_max', 0.75)
      self._load_steering_parameters()
      self.steering_publisher = self.create_publisher(Float32, '/path_follower/steering', 10)
      # diagnostics: where the car thinks it is relative to the path (rear axle,
      # + = left of the path) and the steering angle the car actually achieves,
      # from the gyro and speed: atan(L * yaw_rate / speed)
      self.path_error_publisher = self.create_publisher(Float32, '/path_follower/path_error', 10)
      self.steering_effective_publisher = self.create_publisher(Float32, '/path_follower/steering_effective', 10)
      self.path_error = 0.0
      self.steering_effective = 0.0

      # ---- camera position correction (autonomy/pose_correction.py) ----
      # On straight roads with both lane lines seen, the difference between the
      # lane center the camera sees and the map path gives the position error of
      # the SLAM pose (start placement, drift). A filtered offset (dx, dy) is
      # added to the pose both controllers use. SLAM itself is not changed.
      # created before the parameters are declared: the parameter callback is
      # already registered and runs for values set in the yaml files
      self.pose_corr = pose_correction.LaneAnchoredOffset()
      self.pose_corr_enable = False
      self.declare_parameter('pose_correction_enable', False)
      for key, value in pose_correction.DEFAULTS.items():
          self.declare_parameter('pose_correction_' + key, float(value))
      self.pose_corr.set_params(self._pose_correction_params())
      self.pose_corr_enable = bool(self.get_parameter('pose_correction_enable').value)
      self._pc_last_lane = None
      self._pc_prev_raw = None
      self._pose_gap = False
      self._pc_counter = 0
      self.path_ahead_publisher = self.create_publisher(Path, '/path_follower/path_ahead', 1)
      self.pose_offset_publisher = self.create_publisher(Point, '/path_follower/pose_offset', 1)

      self.joint_state_subscriber = self.create_subscription(JointState, '/qcar2_joint',self.joint_state_callback, 1)
      self.qcar2_measurred_speed = 0

      self.object_detection_flag = self.create_subscription(Bool, '/motion_enable',self.object_detector_callback, 1)
      self.motion_flag = True
      self.path_complete = False

      self.imu_subscrition = self.create_subscription(Imu, '/qcar2_imu',self.imu_callback, 10)
      self.gyroscope = [0,0,0]

      self.path_publisher_topic = self.create_publisher(Path, '/planned_path',1)

      self.path_status_publisher = self.create_publisher(Bool, '/path_status',1)

      # ---------------- camera lane-centering correction ----------------
      # The lane_detector publishes the lane center line seen by the camera.
      # When it is trusted, the pure pursuit target point is pulled sideways
      # toward that line, so the car tracks the painted lane instead of only
      # the map waypoints (which carry map and localization error).
      # Off by default: enable after calibrating the camera with
      #   ros2 param set /path_follower lane_correction_enable true
      self.declare_parameter('lane_correction_enable', False)
      self.declare_parameter('lane_correction_gain', 0.8)          # 0..1, weight on the camera at confidence 1
      self.declare_parameter('lane_min_confidence', 0.4)
      self.declare_parameter('lane_max_disagreement', 0.15)        # m, ignore camera if it is this far from the map path
      self.declare_parameter('lane_max_shift', 0.10)               # m, largest sideways move of the target point
      self.declare_parameter('lane_timeout', 0.25)                 # s, estimate older than this is ignored
      self.declare_parameter('lane_blend_rate', 2.0)               # 1/s, how fast the camera weight fades in/out
      self.declare_parameter('lane_max_path_turn', 0.35)           # rad, path heading change ahead above which the camera is ignored (intersections)
      self.declare_parameter('lane_extrapolation', 0.15)           # m, how far outside the fitted x range to evaluate the lane line
      self._load_lane_parameters()

      self.lane_estimate = None
      self.lane_rx_time = 0.0
      self.lane_weight = 0.0      # current blend weight (rate limited)
      self.lane_diff = 0.0        # last accepted camera-minus-map lateral difference [m]
      self.lane_shift = 0.0       # sideways shift applied to the target point [m]
      self.lane_subscriber = self.create_subscription(
          LaneEstimate, '/lane_estimate', self.lane_estimate_callback, 10)
      self.lane_shift_publisher = self.create_publisher(Float32, '/path_follower/lane_shift', 10)

      # ---------------- behaviour planner ----------------
      # When enabled, the behaviour planner's /behaviour/command scales the
      # speed (0 = stop) and can switch the lane correction off, and the
      # legacy /motion_enable flag is ignored. If commands stop arriving the
      # car stops.
      self.declare_parameter('use_behaviour_planner', True)
      self.declare_parameter('behaviour_timeout', 0.5)   # s
      self.use_behaviour_planner = bool(self.get_parameter('use_behaviour_planner').value)
      self.behaviour_timeout = float(self.get_parameter('behaviour_timeout').value)
      self.behaviour_cmd = None
      self.behaviour_rx_time = 0.0
      self.behaviour_subscriber = self.create_subscription(
          BehaviourCommand, '/behaviour/command', self.behaviour_callback, 10)
      self.turn_ahead_publisher = self.create_publisher(Float32, '/path_follower/turn_ahead', 10)
      self.turn_ahead_counter = 0

      # ---------------- LiDAR obstacle avoidance (autonomy/obstacle_avoidance.py) ----------------
      # An object in the car's lane ahead is passed in the neighbouring lane when
      # that lane is free (the tracked route is shifted sideways by pass_offset);
      # otherwise the car stops where it can still pull out. Off by default:
      #   ros2 param set /path_follower obstacle_avoidance_enable true
      # The LiDAR mounting matches slam_stream_bridge (lidar_yaw, P.LIDAR_X).
      self.avoider = obstacle_avoidance.ObstacleAvoider()
      self.avoid_enable = False
      self.declare_parameter('obstacle_avoidance_enable', False)
      self.declare_parameter('obstacle_pass_side', 'left')       # left, right or auto
      for key, value in obstacle_avoidance.DEFAULTS.items():
          self.declare_parameter('obstacle_' + key, value)
      self.declare_parameter('obstacle_scan_topic', '/scan')
      self.declare_parameter('obstacle_lidar_x', 0.11538)        # m, LiDAR ahead of the rear axle
      self.declare_parameter('obstacle_lidar_yaw', -np.pi)       # rad, base_link to base_scan
      self.declare_parameter('obstacle_scan_timeout', 0.5)       # s: no scan for this long = stop
      self._load_obstacle_parameters()
      self.route = obstacle_avoidance.RouteFrame(self.wp)
      self.avoid_factor = 1.0
      self.avoid_state = 'OFF'
      self.scan_rx_time = None
      self._last_pose = None      # (x, y, th) used by the controller, for the scan
      self.create_subscription(LaserScan, str(self.get_parameter('obstacle_scan_topic').value),
                               self.scan_callback, qos_profile_sensor_data)
      self.avoid_state_publisher = self.create_publisher(String, '/path_follower/avoidance', 10)
      self.avoid_offset_publisher = self.create_publisher(Float32, '/path_follower/avoid_offset', 10)

      # Multiscope info
      self.t0 = time.time()
      self.t_plot = 0
      self.plot_visualized = False
      self.scopeTimer = self.create_timer(0.1, self.scopeDataTimer)


    def parameter_update_callback(self, params):
        for param in params:
          if param.name == 'path_scale':
              try:
                  value = float(param.value)
              except (TypeError, ValueError):
                  value = float('nan')
              if not 0.5 <= value <= 1.5:
                  return SetParametersResult(successful=False,
                                             reason='path_scale must be a number from 0.5 to 1.5')
        for param in params:

          if param.name == 'node_values' and param.type_== param.Type.INTEGER_ARRAY:
              # Navigation specific variables
              self.waypoints = list(param.value)
              # print(self.waypoints)
              self.wp  = SDCSRoadMap().generate_path(self.waypoints)*self.scale
              self.N = len(self.wp[0, :])
              self.route = obstacle_avoidance.RouteFrame(self.wp)
              self.avoider.reset()
              self.wpi = 0
              self.stanley_idx = 0
              self.previous_steering_value = 0
              self.path_complete = False
              self.get_logger().info('nodes updated!')
              print(self.waypoints)

          elif param.name == 'desired_speed' and param.type_== param.Type.DOUBLE_ARRAY:
              self.desired_speed = list(param.value)
              self.get_logger().info('new desired speed...')
              print(self.desired_speed)

          elif param.name == 'start_path' and param.type_== param.Type.BOOL_ARRAY:
              self.path_execute_flag = list(param.value)[0]
              self.get_logger().info('path status changed!')

          elif param.name == 'visualize_pose' and param.type_== param.Type.BOOL_ARRAY:
              self.pose_visualize_flag = list(param.value)[0]
              if self.pose_visualize_flag and not self.plot_visualized:
                self.get_logger().info('Pose performance to be displayed.. Note: visualizing pose will impact driving performance...')

                tf = 200

                self.steeringScope = MultiScope(
                      rows=4,
                      cols=1,
                      title='Vehicle Steering Control',
                      fps=10
                  )

                self.steeringScope.addAxis(
                      row=0,
                      col=0,
                      timeWindow=tf,
                      yLabel='x Position [m]',
                      yLim=(-2.5, 2.5)
                  )
                self.steeringScope.axes[0].attachSignal(name='x_meas')

                self.steeringScope.addAxis(
                      row=1,
                      col=0,
                      timeWindow=tf,
                      yLabel='y Position [m]',
                      yLim=(-1, 6)
                  )
                self.steeringScope.axes[1].attachSignal(name='y_meas')

                self.steeringScope.addAxis(
                      row=2,
                      col=0,
                      timeWindow=tf,
                      yLabel='steering cmd [rad]',
                      yLim=(-0.6,0.6)
                  )
                self.steeringScope.axes[2].attachSignal(name='delta')

                self.steeringScope.addAxis(
                      row=3,
                      col=0,
                      timeWindow=tf,
                      yLabel='heading',
                      yLim=(-np.pi,np.pi)
                  )
                self.steeringScope.axes[3].attachSignal(name='theta_meas')

                self.plot_visualized = True
              
              elif self.pose_visualize_flag and self.plot_visualized:
                self.get_logger().info('visualization running...')

              elif not self.pose_visualize_flag and self.plot_visualized:
                self.plot_visualized = False

          elif param.name == 'use_behaviour_planner':
              self.use_behaviour_planner = bool(param.value)
              self.motion_flag = True
              self.get_logger().info(f'use_behaviour_planner = {self.use_behaviour_planner}')

          elif param.name == 'behaviour_timeout':
              self.behaviour_timeout = float(param.value)

          elif param.name == 'path_scale':
              old = self.scale
              self.scale = float(param.value)
              # same unscaled path, so the indices (progress along it) stay valid
              self.wp = SDCSRoadMap().generate_path(self.waypoints)*self.scale
              self.N = len(self.wp[0, :])
              self.route = obstacle_avoidance.RouteFrame(self.wp)
              self.avoider.reset()
              self.get_logger().info(f'path_scale {old} -> {self.scale}: current route rescaled')

          elif param.name == 'pose_correction_enable':
              self.pose_corr_enable = bool(param.value)
              self.pose_corr.reset()
              self.get_logger().info(f'pose_correction_enable = {self.pose_corr_enable} (offset cleared)')

          elif param.name.startswith('pose_correction_'):
              self.pose_corr.set_params({param.name[len('pose_correction_'):]: param.value})

          elif param.name.startswith('lane_'):
              self._pending_lane_reload = True

          elif param.name.startswith('obstacle_'):
              self._pending_obstacle_reload = True

          elif param.name.startswith('steering_') or param.name.startswith('lookahead_') \
                  or param.name.startswith('stanley_') or param.name == 'max_steering_angle':
              self._pending_steering_reload = True

        return SetParametersResult(successful=True)

    def _load_steering_parameters(self):
        gp = lambda n: float(self.get_parameter(n).value)  # noqa: E731
        self.steering_gain = max(0.0, gp('steering_gain'))
        self.max_steering_angle = float(np.clip(gp('max_steering_angle'), 0.05, 0.7))
        self.steering_yaw_damping = max(0.0, gp('steering_yaw_damping'))
        self.lookahead_gain = max(0.0, gp('lookahead_gain'))
        self.lookahead_min = max(0.1, gp('lookahead_min'))
        self.lookahead_max = max(self.lookahead_min, gp('lookahead_max'))
        controller = str(self.get_parameter('steering_controller').value).lower()
        if controller not in ('stanley', 'pure_pursuit'):
            self.get_logger().error(f"steering_controller must be 'stanley' or 'pure_pursuit', "
                                    f"got '{controller}'; using stanley")
            controller = 'stanley'
        if controller != getattr(self, 'steering_controller', None):
            self.get_logger().info(f'Steering controller: {controller}')
        self.steering_controller = controller
        self.stanley_gain = max(0.0, gp('stanley_gain'))
        self.stanley_softening = max(0.01, gp('stanley_softening'))
        self.stanley_curvature_ff = max(0.0, gp('stanley_curvature_ff'))
        self.stanley_ff_preview = max(0.0, gp('stanley_ff_preview'))
        self.stanley_ff_lead_time = max(0.0, gp('stanley_ff_lead_time'))
        self.stanley_lane_preview = max(0.0, gp('stanley_lane_preview'))

    def _load_obstacle_parameters(self):
        gp = lambda n: self.get_parameter(n).value  # noqa: E731
        enable = bool(gp('obstacle_avoidance_enable'))
        if enable != self.avoid_enable:
            self.get_logger().info(f'obstacle_avoidance_enable = {enable}')
            self.avoider.reset()
        self.avoid_enable = enable
        self.avoider.set_params({k: gp('obstacle_' + k) for k in obstacle_avoidance.DEFAULTS})
        side = str(gp('obstacle_pass_side')).lower()
        if side not in ('left', 'right', 'auto'):
            self.get_logger().error(f"obstacle_pass_side must be left, right or auto, got '{side}'; using left")
            side = 'left'
        self.avoider.side = side
        self.lidar_x = float(gp('obstacle_lidar_x'))
        self.lidar_yaw = float(gp('obstacle_lidar_yaw'))
        self.scan_timeout = float(gp('obstacle_scan_timeout'))

    def scan_callback(self, msg):
        if getattr(self, '_pending_obstacle_reload', False):
            self._pending_obstacle_reload = False
            self._load_obstacle_parameters()
        self.scan_rx_time = time.time()
        if not self.avoid_enable or self._last_pose is None or self.path_complete:
            return
        t_start = time.perf_counter()
        x, y, th = self._last_pose
        # every 2nd beam (0.43 deg apart, still 3 points on a 10 cm object at 2 m),
        # out to just past the look-ahead
        step = 2
        r_max = self.avoider.p['detect_distance'] + 0.6
        cx, cy = obstacle_avoidance.scan_to_car_frame(
            np.asarray(msg.ranges, dtype=float)[::step], msg.angle_min, msg.angle_increment*step,
            self.lidar_x, self.lidar_yaw, r_max=r_max)
        c, si = np.cos(th), np.sin(th)
        px, py = x + c*cx - si*cy, y + si*cx + c*cy
        i_front = int(np.clip(self.stanley_idx, 0, self.N - 1))
        reach = self.avoider.p['detect_distance'] + self.avoider.p['margin_after'] + \
            2.0*self.avoider.p['ramp_length'] + 0.5
        s, d, valid = self.route.project(px, py, i_front - 80, i_front + int(reach/0.01))
        old = self.avoid_state
        self.avoid_factor = self.avoider.update(s[valid], d[valid], float(self.route.s[i_front]))
        self.avoid_state = self.avoider.state
        if self.avoid_state != old:
            self.get_logger().info(f'avoidance: {old} -> {self.avoid_state} ({self.avoider.reason})')
            self._publish_avoid_state()
        ms = 1000.0*(time.perf_counter() - t_start)
        if ms > 15.0:
            self.get_logger().warn(f'obstacle avoidance: scan took {ms:.0f} ms ({len(cx)} points); '
                                   'the steering loop runs on the same thread', throttle_duration_sec=5.0)

    def _publish_avoid_state(self):
        # "STATE: reason", read by the behaviour planner and the debug image
        text = self.avoid_state + (f': {self.avoider.reason}' if self.avoider.reason else '')
        self.avoid_state_publisher.publish(String(data=text))

    def _shifted(self, a, b):
        '''Route points a..b, shifted sideways by the obstacle avoidance plan.'''
        wpx, wpy = self.wp[0, a:b], self.wp[1, a:b]
        if not self.avoider.active:
            return wpx, wpy
        off = self.avoider.offset(self.route.s[a:b])
        return wpx + off*self.route.nx[a:b], wpy + off*self.route.ny[a:b]

    def avoidance_speed_factor(self):
        '''1.0 when off; the avoider's factor; 0 if the LiDAR went quiet.'''
        if getattr(self, '_pending_obstacle_reload', False):
            self._pending_obstacle_reload = False
            self._load_obstacle_parameters()
        if not self.avoid_enable:
            return 1.0
        if self.scan_rx_time is None or time.time() - self.scan_rx_time > self.scan_timeout:
            if self.path_execute_flag and not self.path_complete:
                self.get_logger().warn('Obstacle avoidance on but no LiDAR scan: holding the car stopped',
                                       throttle_duration_sec=2.0)
            return 0.0
        return float(self.avoid_factor)

    def _stanley_step(self, p, th, speed_command, L, gyro_filtered):
        '''Stanley steering (autonomy/stanley.py) at the front axle. Returns
        (steering, speed_command); also advances self.wpi and finishes the path.'''
        # the part of the path around the car, in the pose frame (same offsets
        # as pure pursuit)
        i_prev = int(self.stanley_idx)
        a = max(0, i_prev - 20)
        b = min(self.N, i_prev + 400)
        wpx, wpy = self._shifted(a, b)

        fx = p[0] + L*np.cos(th)
        fy = p[1] + L*np.sin(th)
        i = stanley.nearest_index(wpx, wpy, fx, fy, i_prev - a)
        heading = stanley.path_heading(wpx, wpy, i)
        e = stanley.cross_track(wpx, wpy, i, fx, fy, heading)

        # camera lane correction: compare the lane with the path at a point the
        # camera sees, and move the path sideways by the (limited, blended) shift
        k = stanley.index_ahead(wpx, wpy, i, max(0.0, self.stanley_lane_preview - L))
        Rcar = np.array([[np.cos(th), -np.sin(th)], [np.sin(th), np.cos(th)]])
        self.apply_lane_correction(np.array([wpx[k]-p[0], wpy[k]-p[1]]) @ Rcar)
        e_eff = e - self.lane_shift

        v = abs(float(self.qcar2_measurred_speed))
        kappa = stanley.path_curvature(wpx, wpy, i, self.stanley_ff_preview)
        # feedforward from the curvature ahead: lead time = how long the car
        # takes to get its wheels turned (servo lag, pose delay), so it starts
        # steering into a curve before the front axle reaches it
        i_ff = stanley.index_ahead(wpx, wpy, i, v * self.stanley_ff_lead_time) \
            if self.stanley_ff_lead_time > 0 else i
        kappa_ff = stanley.path_curvature(wpx, wpy, i_ff, self.stanley_ff_preview)
        delta = stanley.stanley_angle(heading - th, e_eff, v, kappa_ff, L, self.stanley_gain,
                                      self.stanley_softening, self.stanley_curvature_ff)
        # steering_gain is not applied: it compensated pure pursuit for wheels
        # that turn less than commanded, which Stanley's error feedback already
        # does (a gain on top makes it cut inside).
        # damp the yaw rate against what the path asks for, not against zero,
        # so the damping does not take steering away in a turn
        steering = float(np.clip(
            delta - self.steering_yaw_damping*(gyro_filtered - v*kappa),
            -self.max_steering_angle, self.max_steering_angle))

        if abs(e) > 0.5:
            self.get_logger().warn(f'{e:+.2f} m from the path: is the pose right (start node, SLAM)?',
                                   throttle_duration_sec=2.0)

        self.stanley_idx = a + i
        self.wpi = int(np.clip(self.stanley_idx, 0, self.N - 5))
        if self.stanley_idx >= self.N - 5:
            speed_command = 0.0
            steering = 0.0
            self.wp_prior = self.wp
            self.path_complete = True
        elif self.stanley_idx > self.N - 100:
            speed_command = 0.2
        return steering, speed_command

    def _pose_correction_params(self):
        return {k: self.get_parameter('pose_correction_' + k).value for k in pose_correction.DEFAULTS}

    def _apply_pose_correction(self, p, th):
        '''Advance the camera position correction and return the corrected pose
        (SLAM pose + offset). Also publishes the path ahead (car frame) for the
        debug image and the offset, at 10 Hz.'''
        if self._pose_gap:
            # the pose stream stopped (SLAM reset): the old offset no longer applies
            self._pose_gap = False
            if np.any(self.pose_corr.x != 0.0):
                self.get_logger().info('Pose gap (SLAM reset?): position offset cleared')
            self.pose_corr.reset()
        if self._pc_prev_raw is not None:
            self.pose_corr.predict(float(np.hypot(p[0] - self._pc_prev_raw[0], p[1] - self._pc_prev_raw[1])))
        self._pc_prev_raw = (p[0], p[1])
        self.pose_corr.step_applied(self.dt)
        off = self.pose_corr.applied if self.pose_corr_enable else np.zeros(2)
        pc = [p[0] + off[0], p[1] + off[1]]

        a = max(0, int(self.stanley_idx) - 60)
        b = min(self.N, int(self.stanley_idx) + 300)
        wpx, wpy = self.wp[0, a:b], self.wp[1, a:b]
        i_near = stanley.nearest_index(wpx, wpy, pc[0], pc[1], int(self.stanley_idx) - a + 20, back=80)

        est = self.lane_estimate
        # not while passing an obstacle: the camera then sees the other lane
        if (self.pose_corr_enable and not self.avoider.active
                and est is not None and est is not self._pc_last_lane
                and time.time() - self.lane_rx_time < self.lane_timeout):
            self._pc_last_lane = est
            updated, reason = self.pose_corr.update(est, wpx, wpy, i_near, pc, th,
                                                    float(self.qcar2_measurred_speed), time.time())
            if updated:
                x = self.pose_corr.x
                self.get_logger().info(
                    f'position correction: offset dx {100*x[0]:+.1f} dy {100*x[1]:+.1f} cm '
                    f'(+/- {100*self.pose_corr.sigma:.1f}), camera vs map {100*self.pose_corr.last_residual:+.1f} cm',
                    throttle_duration_sec=1.0)

        self._pc_counter += 1
        if self._pc_counter >= int(0.1/self.dt):
            self._pc_counter = 0
            # the route the controller follows (shifted while passing an obstacle)
            sx, sy = self._shifted(a, b)
            cx, cy = pose_correction.path_in_car_frame(sx, sy, i_near, pc, th, 1.6)
            path = Path()
            path.header.stamp = self.get_clock().now().to_msg()
            path.header.frame_id = 'base_link'
            for xi, yi in zip(cx, cy):
                ps = PoseStamped()
                ps.header = path.header
                ps.pose.position.x = float(xi)
                ps.pose.position.y = float(yi)
                ps.pose.orientation.w = 1.0
                path.poses.append(ps)
            self.path_ahead_publisher.publish(path)
            msg = Point()
            msg.x = float(off[0]); msg.y = float(off[1])
            msg.z = float(self.pose_corr.sigma) if self.pose_corr_enable else -1.0
            self.pose_offset_publisher.publish(msg)
        return pc

    def _update_diagnostics(self, p, th, gyro_filtered, L):
        '''Path error of the rear axle as the car itself sees it, and the steering
        angle the wheels actually achieve. Logs both once a second in turns:
        a small path error while the car is physically off the road means the
        pose or the map is wrong; an effective angle well below the command
        means the wheels turn less than commanded.'''
        try:
            a = max(0, int(self.stanley_idx) - 60)
            b = min(self.N, int(self.stanley_idx) + 200)
            seg = self.wp[:, a:b].T
            i = stanley.nearest_index(seg[:, 0], seg[:, 1], p[0], p[1], int(self.stanley_idx) - a + 20, back=80)
            hd = stanley.path_heading(seg[:, 0], seg[:, 1], i)
            self.path_error = stanley.cross_track(seg[:, 0], seg[:, 1], i, p[0], p[1], hd)
        except (ValueError, IndexError):
            return
        v = float(self.qcar2_measurred_speed)
        if abs(v) > 0.1:
            self.steering_effective = float(np.arctan(L*gyro_filtered/v))
        cmd = float(self.current_steering)
        if abs(cmd) > 0.15 and abs(v) > 0.1:
            ratio = self.steering_effective/cmd
            self.get_logger().info(
                f'turn: steer cmd {cmd:+.2f} rad, achieved {self.steering_effective:+.2f} rad '
                f'({100*ratio:.0f}%), path error {100*self.path_error:+.1f} cm (+ = left)',
                throttle_duration_sec=1.0)

    def _load_lane_parameters(self):
        gp = lambda n: self.get_parameter(n).value
        self.lane_enable = bool(gp('lane_correction_enable'))
        self.lane_gain = float(np.clip(gp('lane_correction_gain'), 0.0, 1.0))
        self.lane_min_conf = float(gp('lane_min_confidence'))
        self.lane_max_disagreement = float(gp('lane_max_disagreement'))
        self.lane_max_shift = float(gp('lane_max_shift'))
        self.lane_timeout = float(gp('lane_timeout'))
        self.lane_blend_rate = float(gp('lane_blend_rate'))
        self.lane_max_path_turn = float(gp('lane_max_path_turn'))
        self.lane_extrapolation = float(gp('lane_extrapolation'))

    def lane_estimate_callback(self, msg):
        self.lane_estimate = msg
        self.lane_rx_time = time.time()

    def _path_turn_ahead(self, n_ahead=40):
        # heading change of the planned path between the current waypoint and
        # n_ahead waypoints later (waypoints are 1 cm apart)
        i0 = int(np.clip(self.wpi, 0, self.N - 2))
        i1 = int(np.clip(self.wpi + n_ahead, 0, self.N - 2))
        h0 = np.arctan2(self.wp[1, i0+1]-self.wp[1, i0], self.wp[0, i0+1]-self.wp[0, i0])
        h1 = np.arctan2(self.wp[1, i1+1]-self.wp[1, i1], self.wp[0, i1+1]-self.wp[0, i1])
        return abs(wrap_to_pi(h1 - h0))

    def apply_lane_correction(self, v_car):
        '''Shift the pure pursuit target (car frame, x fwd / y left) toward the
        camera's lane center line. Returns the corrected target.'''
        if getattr(self, '_pending_lane_reload', False):
            self._pending_lane_reload = False
            self._load_lane_parameters()

        target_weight = 0.0
        est = self.lane_estimate
        x_t, y_t = float(v_car[0]), float(v_car[1])

        if (self.lane_enable and self.behaviour_allows_lane_correction()
                and not self.avoider.active
                and est is not None and est.valid
                and est.confidence >= self.lane_min_conf
                and time.time() - self.lane_rx_time < self.lane_timeout
                and est.x_min - self.lane_extrapolation <= x_t <= est.x_max + self.lane_extrapolation
                and self._path_turn_ahead() < self.lane_max_path_turn):
            y_lane = est.c0 + est.c1*x_t + est.c2*x_t*x_t
            diff = y_lane - y_t
            if abs(diff) <= self.lane_max_disagreement:
                target_weight = self.lane_gain*est.confidence
                self.lane_diff = diff

        # fade the camera in and out instead of stepping the target point,
        # which would kick the steering whenever the lines appear or vanish
        step = self.lane_blend_rate*self.dt
        self.lane_weight += np.clip(target_weight - self.lane_weight, -step, step)

        self.lane_shift = float(np.clip(self.lane_weight*self.lane_diff,
                                        -self.lane_max_shift, self.lane_max_shift))
        return np.array([x_t, y_t + self.lane_shift])
  
    def filter_coefficients(self, freq,dt):
      nyq_freq = 0.5*(1/dt)
      norm_cut = freq/nyq_freq


      b, a = signal.butter(2,norm_cut)
      self.hist = {
          'gyro': {'in': [0.0]*3, 'out': [0.0]*3},
          }

      return a,b
   
    def apply_filter(self, key, new_input, a,b):
        h = self.hist[key]
        h['in'] = [new_input] + h['in'][:2]
        y = (
            b[0]*h['in'][0] +
            b[1]*h['in'][1] +
            b[2]*h['in'][2] -
            a[1]*h['out'][0] -
            a[2]*h['out'][1]
        )
        h['out'] = [y] + h['out'][:2]
        return y

    def behaviour_callback(self, msg):
      self.behaviour_cmd = msg
      self.behaviour_rx_time = time.time()

    def behaviour_fresh(self):
      return (self.behaviour_cmd is not None
              and time.time() - self.behaviour_rx_time < self.behaviour_timeout)

    def behaviour_speed_factor(self):
      '''1.0 without the planner; the planner's factor, or 0 if its commands are stale.'''
      if not self.use_behaviour_planner:
        return 1.0
      if not self.behaviour_fresh():
        return 0.0
      return float(np.clip(self.behaviour_cmd.speed_factor, 0.0, 1.0))

    def behaviour_allows_lane_correction(self):
      if not self.use_behaviour_planner:
        return True
      return self.behaviour_fresh() and bool(self.behaviour_cmd.lane_correction)

    def object_detector_callback(self, msg):
      # legacy stop flag from a detector; the behaviour planner replaces it
      if self.use_behaviour_planner:
        return
      self.motion_flag = msg.data
      # self.get_logger().info(f"motion Falg received was:{self.motion_flag}")

    def joint_state_callback(self, msg):
      self.qcar2_measurred_speed = (msg.velocity[0]/(720.0*4.0))*((13.0*19.0)/(70.0*37.0))*(2.0*np.pi)*0.033

    def imu_callback(self,msg):
       self.gyroscope = [msg.angular_velocity.x,msg.angular_velocity.y,msg.angular_velocity.z]

    def path_publisher(self):
        path_msg = Path()
        path_msg.header.stamp = self.get_clock().now().to_msg()
        path_msg.header.frame_id = "map"
        # path_msg.header.frame_id = "map_rotated"

        for i in range(self.wpi):
        # for i in range(self.N):
          if i >= self.N:
             i = self.N-1
          pose = PoseStamped()
          wp_1_mod = [self.wp[0,i], self.wp[1,i]]
          pose.header.stamp = self.get_clock().now().to_msg()
          # pose.header.frame_id = "map_rotated"
          pose.header.frame_id = "map"
          pose.pose.position.x =wp_1_mod[0]
          pose.pose.position.y =wp_1_mod[1]

          path_msg.poses.append(pose)

        self.path_publisher_topic.publish(path_msg)

    def path_planner(self):

        max_speed = 1.5
        enable = 1
        speed_command = self.desired_speed[0]
        # self.max_rate = np.clip(0.01*(speed_command)/max_speed,0.001,0.1)
        skip_index = 0

        self.t_plot = time.time()-self.t0

        # publish latest path value based on current waypoint every 2 seconds
        if round(self.t_plot) % 2 == 0:
          self.path_publisher()

        try:
          if not self.path_complete :

            # extract waypoints of interest
            wp_1 = np.array(self.wp[:, self.wpi])
            wp_2 = np.array(self.wp[:, self.wpi+1])

            wp_1_mod = wp_1      # waypoints and pose are both in road map coordinates
            if self.avoider.active:
                j = int(self.wpi)
                off = float(self.avoider.offset(self.route.s[j]))
                wp_1_mod = wp_1 + off*np.array([self.route.nx[j], self.route.ny[j]])

            L= 0.256

            # latest pose from the localization, used as is
            try:
              p = [self.translation.x,self.translation.y]
              th = self.yaw
            except AttributeError:
              p = [0,0]
              th = 0
            # camera position correction: SLAM pose + learned offset
            p = self._apply_pose_correction(p, th)
            self._last_pose = (float(p[0]), float(p[1]), float(th))

            if getattr(self, '_pending_steering_reload', False):
              self._pending_steering_reload = False
              self._load_steering_parameters()
            # run every cycle in both modes, so the filter state stays current
            gyro_filtered = self.apply_filter('gyro', self.gyroscope[2],self.a1, self.b1)

            if self.steering_controller == 'stanley':
              steering, speed_command = self._stanley_step(
                  p, th, speed_command, L, gyro_filtered)
            else:
              v = [wp_1_mod[0]-p[0],wp_1_mod[1]-p[1]]
              R = np.array([[np.cos(th), -np.sin(th)],[np.sin(th),np.cos(th)]])
              v_car = v@R

              # pull the target point toward the lane center seen by the camera
              v_car = self.apply_lane_correction(v_car)

              WaypointDist = np.linalg.norm(v_car)
              psi = np.arctan2(v_car[1],v_car[0])


              # pure pursuit algorithm
              delta = np.arctan2(2*L*np.sin(psi),WaypointDist)
              dist = np.linalg.norm([p[0]-wp_1_mod[0],p[1]-wp_1_mod[1]])

              lookahead_dist = speed_command*self.lookahead_gain
              skip_index = int(speed_command*(speed_command/max_speed))
              lookahead_dist = np.clip(lookahead_dist,self.lookahead_min,self.lookahead_max)
              skip_index = np.clip(skip_index,5,60)



              if dist<lookahead_dist:
                if self.wpi < self.N-2:
                  self.wpi += skip_index

              self.wpi = np.clip(self.wpi,0,self.N-5)
              # keep Stanley's search index near the car (the pure pursuit
              # target is ~0.3-0.5 m ahead), so switching controllers while
              # driving finds the right part of the path
              self.stanley_idx = max(0, int(self.wpi) - 60)

              if self.wpi >= self.N-5:
                if dist <0.4:
                  speed_command = 0.0
                  steering = 0.0
                  self.wp_prior = self.wp
                  self.path_complete = True

              if self.wpi > self.N-100 :
                 speed_command = 0.2

              # yaw rate the current steering should give (bicycle model); damping
              # only the difference keeps full steering in a steady turn
              yaw_rate_expected = self.qcar2_measurred_speed*np.tan(self.current_steering)/L
              steering = np.clip(
                            self.steering_gain*delta
                            - self.steering_yaw_damping*(gyro_filtered - yaw_rate_expected),
                            -self.max_steering_angle,
                            self.max_steering_angle)


            self.current_steering = steering
            self._update_diagnostics(p, th, gyro_filtered, L)



        except KeyboardInterrupt:
          speed_command = 0.0
          steering = 0.0
        if self.path_execute_flag== True:
          if self.motion_flag == True:
              enable = 1.0
        if self.path_execute_flag == False or self.motion_flag == False or self.path_complete:
            enable = 0.0

        # never drive without a current pose: before the first one arrives the
        # controller would steer from (0, 0, 0)
        if not self.pose_fresh():
            enable = 0.0
            if self.path_execute_flag and not self.path_complete:
                self.get_logger().warn(f'No current pose ({self.pose_topic}): holding the car stopped',
                                       throttle_duration_sec=2.0)

        # refuse to drive while another node also commands the car
        self.cmd_publisher_check_counter += 1
        if self.cmd_publisher_check_counter >= 200:
            self.cmd_publisher_check_counter = 0
            self.other_cmd_publishers = max(0, self.count_publishers('/cmd_vel_nav') - 1)
        if self.other_cmd_publishers > 0:
            enable = 0.0
            self.get_logger().error(
                f'{self.other_cmd_publishers} other node(s) publish /cmd_vel_nav (another path_follower '
                'still running?). Holding this one stopped; stop the other one: ros2 topic info '
                '/cmd_vel_nav --verbose', throttle_duration_sec=2.0)

        # behaviour planner: scale speed, full stop when it says 0 or goes quiet
        behaviour_factor = self.behaviour_speed_factor()
        speed_command = speed_command*behaviour_factor
        if behaviour_factor <= 0.01:
            enable = 0.0
            if self.path_execute_flag and not self.path_complete and not self.behaviour_fresh():
                self.get_logger().warn('No /behaviour/command from the behaviour planner: holding the car stopped',
                                       throttle_duration_sec=2.0)

        # LiDAR obstacle avoidance: slow while passing, stop when blocked
        avoid_factor = self.avoidance_speed_factor()
        speed_command = speed_command*avoid_factor
        if avoid_factor <= 0.01:
            enable = 0.0
            if self.path_execute_flag and not self.path_complete and self.avoid_enable \
                    and self.avoid_factor <= 0.01:
                self.get_logger().info(f'Stopped for an obstacle: {self.avoider.reason}',
                                       throttle_duration_sec=2.0)

        # tell the behaviour planner how sharply the path turns ahead (20 Hz)
        self.turn_ahead_counter += 1
        if self.turn_ahead_counter >= 10:
            self.turn_ahead_counter = 0
            turn = Float32()
            turn.data = float(self._path_turn_ahead())
            self.turn_ahead_publisher.publish(turn)
            if self.avoid_enable:
                self._publish_avoid_state()
                off = Float32()
                off.data = float(self.avoider.offset(self.route.s[int(np.clip(self.stanley_idx, 0, self.N - 1))]))
                self.avoid_offset_publisher.publish(off)


        # publishing commands
        self.nav_command(enable, speed_command)
        self.path_status()

    def nav_command(self,enable, speed_command):
      QCarCommands = Twist()
      QCarCommands.linear.x = enable*np.clip(speed_command*np.power(np.cos(self.current_steering),1),0.05,0.7)
      QCarCommands.angular.z = enable*self.current_steering
      self.publisher.publish(QCarCommands)
      steer = Float32()
      steer.data = float(QCarCommands.angular.z)
      self.steering_publisher.publish(steer)
      msg = Float32(); msg.data = float(self.path_error)
      self.path_error_publisher.publish(msg)
      msg = Float32(); msg.data = float(self.steering_effective)
      self.steering_effective_publisher.publish(msg)

    def path_status(self):
      msg = Bool()
      msg.data = self.path_complete
      self.path_status_publisher.publish(msg)

      shift = Float32()
      shift.data = self.lane_shift
      self.lane_shift_publisher.publish(shift)

    def pose_callback(self, msg):
      q = msg.pose.orientation
      if not all(np.isfinite([msg.pose.position.x, msg.pose.position.y, q.z, q.w])):
        return
      now = time.time()
      if self.pose_rx_time is not None and now - self.pose_rx_time > 0.4:
        self._pose_gap = True      # e.g. a SLAM reset (no poses for 0.5 s)
      self.translation = msg.pose.position
      _, _, self.yaw = R.from_quat([q.x, q.y, q.z, q.w]).as_euler('xyz')
      self.pose_rx_time = now

    def pose_fresh(self):
      return self.pose_rx_time is not None and time.time() - self.pose_rx_time < self.pose_timeout

    def scopeDataTimer(self):
      if self.pose_visualize_flag:
        if self.t_plot >200:
          self.t0 = time.time()
          self.steeringScope.axes[0].clean()
          self.steeringScope.axes[1].clean()
          self.steeringScope.axes[2].clean()
          self.steeringScope.axes[3].clean()
          MultiScope.refreshAll()

        try:
          x_ref = self.translation.x
          y_ref = self.translation.y
        except AttributeError:
          x_ref = 0
          y_ref = 0
        self.steeringScope.axes[0].sample(self.t_plot, [x_ref])
        self.steeringScope.axes[1].sample(self.t_plot, [y_ref])
        self.steeringScope.axes[2].sample(self.t_plot, [self.current_steering])
        self.steeringScope.axes[3].sample(self.t_plot, [self.yaw])

        MultiScope.refreshAll()     
      
      else:
        try:
            self.steeringScope.graphicsLayoutWidget.close()
            self.get_logger().info('previous scope closed...')

        except AttributeError:
          # self.get_logger().info('no visualization running...')
          pass



def main():

  # Start the ROS 2 Python Client Library
  rclpy.init()

  node = PathFollower()
  try:
      rclpy.spin(node)
  except KeyboardInterrupt:
      pass

  if rclpy.ok():   # Ctrl+C may have shut the context down already
    rclpy.shutdown()

if __name__ == '__main__':
  main()