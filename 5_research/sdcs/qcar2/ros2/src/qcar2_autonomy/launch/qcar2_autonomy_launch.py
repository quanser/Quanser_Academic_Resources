'''
One launch file for the whole QCar 2 self-driving stack, configured by mode.

    ros2 launch qcar2_autonomy qcar2_autonomy_launch.py platform:=physical perception:=yolo

Arguments
  platform               physical | virtual     which car (default physical)
  perception             yolo | classical       which detector feeds /detections (default yolo;
                                                the virtual car has classical only)
  start_node             SDCS node number       road map node the car is placed on at start
                                                (default 0). The trip planner's first route starts
                                                here, and the SLAM pose is moved into SDCS road
                                                map coordinates with this node's pose.
  start_pose             'x,y,theta'            explicit SDCS start pose, overrides start_node

Localization is always LiDAR SLAM: the LiDAR_SLAM_stream model and slam_stream_bridge
(qcar2_nodes qcar2_slam_stream_launch.py, model .rt-linux_qcar2 on the car,
.rt-linux_x86_64 for the virtual car). The path follower uses /slam/pose as is, in
road map coordinates.
  bringup                true | false           also start the hardware/sensor nodes and the
                                                SLAM localization from qcar2_nodes
                                                (default true; false if you start those yourself)
  lane_camera            auto | csi | realsense camera the lane detector uses. csi: front CSI
                                                camera (low, wide angle, undistorted with the lab
                                                guide intrinsics); the launch starts its node.
                                                realsense: the RealSense colour image.
                                                auto (default): csi on the physical car,
                                                realsense on the virtual one. The traffic
                                                detectors always use the RealSense (they need
                                                its depth)
  far_camera             true | false           with lane_camera csi: stitch the RealSense image
                                                into the lane detector's bird's-eye view beyond
                                                the CSI camera's range (default true; needs a
                                                RealSense homography: config/
                                                lane_homography_realsense.yaml or the one in
                                                platform_<platform>.yaml)
  use_lane_detector      true | false           camera lane detector (default true; the path
                                                follower only uses it once lane_correction_enable
                                                is true)
  use_vision_debug       true | false           combined debug image on /vision/debug_image
                                                (camera + lane + detections + behaviour state;
                                                default true, draws only while watched)
  use_pose_debug         true | false           pose debug image on /pose/debug_image: pose jitter,
                                                car and route on the road map (default true, draws only while
                                                watched)
  use_behaviour_planner  true | false           behaviour planner (default true). false = old
                                                behaviour: the detector publishes /motion_enable
                                                and the path follower obeys it
  use_trip_planner       true | false           trip planner (default true). false = the path
                                                follower waits for you: set node_values and
                                                start_path yourself with ros2 param set
  start_delay            seconds                wait before the trip planner starts driving, so
                                                localization has settled (default 5.0)
  path_scale             config | number        scale on the path follower's waypoints (x and y
                                                about the SDCS map origin); the pose is not
                                                scaled. config (default): path_scale in
                                                platform_<platform>.yaml (1.0). Live:
                                                ros2 param set /path_follower path_scale 0.98
  steering_controller    config | stanley |     path follower steering law. config (default):
                         pure_pursuit           the value in platform_<platform>.yaml (stanley on
                                                the physical car). Switch while running with
                                                ros2 param set /path_follower steering_controller ...
  obstacle_avoidance     config | true | false  drive around objects in the lane using the LiDAR
                                                (pass in the neighbouring lane when it is free,
                                                otherwise stop). config (default): the value in
                                                platform_<platform>.yaml (off). Live:
                                                ros2 param set /path_follower obstacle_avoidance_enable true

Shortcut launch files with the mode fixed:
  physical_yolo_launch.py, physical_classical_launch.py, virtual_classical_launch.py

Parameter files, later ones override earlier ones:
  config/lane_detector.yaml, config/behaviour_planner.yaml   common
  config/perception_<perception>.yaml                        detector settings
  config/platform_<platform>.yaml                            per car: homography, steering, focal length
  config/lane_homography_<camera>.yaml                       lane_calibrator output for the lane
    (or lane_homography.yaml, if its camera matches;         camera: homography, lane_width and
     a file without `camera:` is a RealSense one)            search window. Overrides
                                                             platform_<platform>.yaml for the
                                                             lane_detector (read by this file,
                                                             not passed to the nodes). With
                                                             lane_camera csi and no CSI file the
                                                             lane detector gets no homography
                                                             (the RealSense one would be wrong).

What runs in each perception mode
  yolo       yolo_detector reads the RealSense itself (RGBD node off) and publishes
             /qcar_camera/rgb, /qcar_camera/depth and /detections. Detects signs,
             traffic lights and cars.
  classical  RGBD node on (/camera/color_image), traffic_system_detector publishes
             /detections. Detects signs and traffic lights only (no obstacles).
'''

import os

import yaml

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, IncludeLaunchDescription, LogInfo,
                            OpaqueFunction, TimerAction)
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


PLATFORMS = ('physical', 'virtual')
PERCEPTIONS = ('yolo', 'classical')
LANE_CAMERAS = ('auto', 'csi', 'realsense')

IMAGE_TOPIC = {
    'yolo': '/qcar_camera/rgb',        # republished by yolo_detector
    'classical': '/camera/color_image',  # RGBD node
}

# hardware, sensors and LiDAR SLAM, from qcar2_nodes (platform physical or virtual)
BRINGUP_LAUNCH = 'qcar2_slam_stream_launch.py'


def _bool(context, name):
    return LaunchConfiguration(name).perform(context).strip().lower() in ('true', '1', 'yes')


def _far_camera_params(cfg, platform_cfg):
    '''lane_detector far camera parameters from the RealSense calibration:
    config/lane_homography_realsense.yaml, else the RealSense homography in the
    platform file. ({}, note) when there is none.'''
    rs, note = _read_calibration(cfg, 'realsense')
    if rs is None:
        try:
            with open(platform_cfg) as f:
                data = (yaml.safe_load(f) or {})['lane_detector']['ros__parameters']
            rs = {'homography': [float(v) for v in data['homography']]}
            if 'bev_x_max' in data:
                rs['bev_x_max'] = float(data['bev_x_max'])
            note = os.path.basename(platform_cfg)
        except Exception:  # noqa: BLE001
            rs = None
    if rs is None or len(rs['homography']) != 9 or not any(rs['homography'][:8]):
        return {}, 'off (no RealSense homography)'
    out = {'far_camera': 'realsense', 'far_homography': rs['homography']}
    if 'bev_x_max' in rs:
        out['far_x_max'] = rs['bev_x_max']
    return out, f"realsense from {note}, BEV to {out.get('far_x_max', 1.30):.2f} m"


def _read_calibration(cfg, camera):
    '''lane_detector overrides from the lane_calibrator file for `camera`, or None,
    and a description for the log.

    Looks for config/lane_homography_<camera>.yaml, then config/lane_homography.yaml
    (accepted only if its `camera` matches; files saved before the CSI camera was
    supported have none and are RealSense calibrations). Values are forced to
    floats here: ROS rejects a list mixing 1 and 1.0.'''
    for name in (f'lane_homography_{camera}.yaml', 'lane_homography.yaml'):
        path = os.path.join(cfg, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path) as f:
                data = (yaml.safe_load(f) or {})['lane_detector']['ros__parameters']
            file_camera = str(data.get('camera', 'realsense')).lower()
            if file_camera != camera:
                if name == 'lane_homography.yaml':
                    continue
                return None, f'config/{name} is for camera {file_camera}, not {camera}; ignored'
            values = [float(v) for v in data['homography']]
            if len(values) != 9:
                return None, f'config/{name} has {len(values)} homography values, needs 9'
            out = {'homography': values}
            for key in ('lane_width', 'bev_x_min', 'bev_x_max'):
                if key in data:
                    out[key] = float(data[key])
        except Exception as ex:  # noqa: BLE001
            return None, f'could not read config/{name} ({ex})'
        return out, f'config/{name}'
    return None, f'no config/lane_homography_{camera}.yaml'


def _setup(context, *args, **kwargs):
    platform = LaunchConfiguration('platform').perform(context).strip().lower()
    perception = LaunchConfiguration('perception').perform(context).strip().lower()
    if platform not in PLATFORMS:
        raise RuntimeError(f"platform must be one of {PLATFORMS}, got '{platform}'")
    if perception not in PERCEPTIONS:
        raise RuntimeError(f"perception must be one of {PERCEPTIONS}, got '{perception}'")
    if platform == 'virtual' and perception == 'yolo':
        raise RuntimeError('perception:=yolo is not available on the virtual car; use classical '
                           '(virtual_classical_launch.py)')
    lane_camera = LaunchConfiguration('lane_camera').perform(context).strip().lower()
    if lane_camera not in LANE_CAMERAS:
        raise RuntimeError(f"lane_camera must be one of {LANE_CAMERAS}, got '{lane_camera}'")
    if lane_camera == 'auto':
        lane_camera = 'csi' if platform == 'physical' else 'realsense'

    bringup = _bool(context, 'bringup')
    use_lane = _bool(context, 'use_lane_detector')
    use_bp = _bool(context, 'use_behaviour_planner')
    use_vision_debug = _bool(context, 'use_vision_debug')
    use_pose_debug = _bool(context, 'use_pose_debug')
    start_delay = float(LaunchConfiguration('start_delay').perform(context))
    steering_controller = LaunchConfiguration('steering_controller').perform(context).strip().lower()
    if steering_controller not in ('config', 'stanley', 'pure_pursuit'):
        raise RuntimeError(f"steering_controller must be config, stanley or pure_pursuit, "
                           f"got '{steering_controller}'")
    use_trip = _bool(context, 'use_trip_planner')
    avoid_arg = LaunchConfiguration('obstacle_avoidance').perform(context).strip().lower()
    if avoid_arg not in ('config', 'true', 'false'):
        raise RuntimeError(f"obstacle_avoidance must be config, true or false, got '{avoid_arg}'")

    cfg = os.path.join(get_package_share_directory('qcar2_autonomy'), 'config')
    common = [os.path.join(cfg, 'lane_detector.yaml'), os.path.join(cfg, 'behaviour_planner.yaml')]
    perception_cfg = os.path.join(cfg, f'perception_{perception}.yaml')
    platform_cfg = os.path.join(cfg, f'platform_{platform}.yaml')
    path_scale_arg = LaunchConfiguration('path_scale').perform(context).strip().lower()
    if path_scale_arg == 'config':
        with open(platform_cfg) as f:
            path_scale = float((yaml.safe_load(f) or {}).get('path_follower', {})
                               .get('ros__parameters', {}).get('path_scale', 1.0))
    else:
        path_scale = float(path_scale_arg)
    if not 0.5 <= path_scale <= 1.5:
        raise RuntimeError(f'path_scale {path_scale} is outside 0.5 .. 1.5')
    params = common + [perception_cfg, platform_cfg]
    # lane_calibrator's saved file, copied into config/ (and installed by colcon build).
    # Read here rather than passed as a params file: the values are forced to floats
    # (ROS rejects a list mixing 1 and 1.0) and a bad file only affects the lane detector.
    lane_overrides, calibration_note = _read_calibration(cfg, lane_camera)

    start_node = LaunchConfiguration('start_node').perform(context).strip()
    start_pose = LaunchConfiguration('start_pose').perform(context).strip()
    # the path follower works in road map coordinates, so SLAM needs the start pose
    if not start_pose and int(start_node) < 0:
        raise RuntimeError('start_node must be a road map node (0 or more), or give start_pose: '
                           'the SLAM pose is placed on the road map from the start pose')

    image_topic = IMAGE_TOPIC[perception]
    lane_topic = '/camera/csi_image' if lane_camera == 'csi' else image_topic
    lane_params = {'camera': lane_camera, 'image_topic': lane_topic}
    if lane_overrides is not None:
        lane_params.update(lane_overrides)
        calibration_note = 'from ' + calibration_note
    elif lane_camera == 'csi':
        # the platform file's homography is a RealSense calibration
        lane_params['homography'] = [0.0] * 8 + [1.0]
        calibration_note += ('; NO homography for the CSI camera: run lane_calibrator '
                             '(lane centering stays off until then)')
    else:
        calibration_note += f'; using the homography in config/platform_{platform}.yaml'
    if lane_camera == 'csi':
        if _bool(context, 'far_camera'):
            far_params, far_note = _far_camera_params(cfg, platform_cfg)
            lane_params.update(far_params, far_image_topic=image_topic)
            calibration_note += '; far camera ' + far_note
        else:
            calibration_note += '; far camera off'
    use_csi = (use_lane or use_vision_debug) and lane_camera == 'csi'
    actions = [LogInfo(msg=f'Lane camera {lane_camera} ({lane_topic}), calibration: {calibration_note}'),
               LogInfo(msg=f'QCar 2 autonomy: platform={platform} perception={perception} '
                           f'localization=slam bringup={bringup} lane_detector={use_lane} behaviour_planner={use_bp}')]

    # ---------------- hardware, sensors and localization ----------------
    if bringup:
        actions.append(IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(
                get_package_share_directory('qcar2_nodes'), 'launch', BRINGUP_LAUNCH)),
            # the RealSense can only be opened once: by the RGBD node (classical)
            # or by yolo_detector (yolo)
            launch_arguments={'platform': platform,
                              'use_rgbd': 'true' if perception == 'classical' else 'false',
                              'use_csi': 'true' if use_csi else 'false',
                              'start_node': start_node, 'start_pose': start_pose}.items()))
    else:
        if perception == 'classical':
            actions.append(LogInfo(msg='bringup:=false with perception:=classical: make sure the '
                                       'RGBD node is running (use_rgbd:=true in the qcar2_nodes launch).'))
        if use_csi:
            actions.append(LogInfo(msg='bringup:=false with lane_camera csi: make sure the CSI '
                                       'node is running (use_csi:=true in the qcar2_nodes launch).'))

    # ---------------- perception ----------------
    if perception == 'yolo':
        actions.append(Node(
            package='qcar2_autonomy', executable='yolo_detector', name='yolo_detector',
            parameters=params + [{'publish_motion_enable': not use_bp}],
            output='screen'))
    else:
        actions.append(Node(
            package='qcar2_autonomy', executable='traffic_system_detector',
            name='traffic_system_detector',
            parameters=params + [{'image_topic': image_topic,
                                  'publish_motion_enable': not use_bp}],
            output='screen'))

    if use_lane:
        actions.append(Node(
            package='qcar2_autonomy', executable='lane_detector', name='lane_detector',
            parameters=params + [lane_params],
            output='screen'))

    if use_vision_debug:
        actions.append(Node(
            package='qcar2_autonomy', executable='vision_debug', name='vision_debug',
            parameters=[{'image_topic': lane_topic,
                         # the classical detector draws its boxes on this one
                         'detector_debug_topic': '/traffic_system_detector/debug_image'
                         if perception == 'classical' else '/yolo_detector/debug_image'}],
            output='screen'))

    if use_pose_debug:
        actions.append(Node(
            package='qcar2_autonomy', executable='pose_debug', name='pose_debug',
            parameters=[{'pose_topic': '/slam/pose', 'map': 'sdcs'}], output='screen'))

    # ---------------- planning and control ----------------
    if use_bp:
        actions.append(Node(
            package='qcar2_autonomy', executable='behaviour_planner', name='behaviour_planner',
            parameters=params, output='screen'))

    follower_overrides = {'use_behaviour_planner': use_bp,
                          'pose_topic': '/slam/pose'}
    follower_overrides['path_scale'] = path_scale   # waypoints only
    if steering_controller != 'config':
        follower_overrides['steering_controller'] = steering_controller
    if avoid_arg != 'config':
        follower_overrides['obstacle_avoidance_enable'] = avoid_arg == 'true'
    actions.append(Node(
        package='qcar2_autonomy', executable='path_follower', name='path_follower',
        parameters=params + [follower_overrides],
        output='screen'))

    trip_planner = Node(
        package='qcar2_autonomy', executable='trip_planner', name='trip_planner',
        parameters=params + ([{'start_node': int(start_node)}] if int(start_node) >= 0 else []),
        output='screen')
    if use_trip:
        actions.append(TimerAction(period=start_delay, actions=[trip_planner]) if start_delay > 0
                       else trip_planner)
    else:
        actions.append(LogInfo(msg='use_trip_planner:=false: start a route with '
                                   'ros2 param set /path_follower node_values "[a,b]" and '
                                   'ros2 param set /path_follower start_path "[true]"'))
    return actions


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument('platform', default_value='physical',
                              description='physical or virtual QCar 2'),
        DeclareLaunchArgument('perception', default_value='yolo',
                              description='yolo or classical detector'),
        DeclareLaunchArgument('start_node', default_value='0',
                              description='SDCS road map node the car starts on'),
        DeclareLaunchArgument('start_pose', default_value='',
                              description="'x,y,theta' SDCS start pose, overrides start_node"),
        DeclareLaunchArgument('bringup', default_value='true',
                              description='also start hardware, sensors and localization'),
        DeclareLaunchArgument('lane_camera', default_value='auto',
                              description='auto, csi (front CSI camera) or realsense'),
        DeclareLaunchArgument('far_camera', default_value='true',
                              description='lane_camera csi: stitch the RealSense into the BEV'),
        DeclareLaunchArgument('use_lane_detector', default_value='true',
                              description='start the camera lane detector'),
        DeclareLaunchArgument('use_vision_debug', default_value='true',
                              description='publish /vision/debug_image'),
        DeclareLaunchArgument('use_pose_debug', default_value='true',
                              description='publish /pose/debug_image (pose, jitter, route on the road map)'),
        DeclareLaunchArgument('use_behaviour_planner', default_value='true',
                              description='start the behaviour planner'),
        DeclareLaunchArgument('use_trip_planner', default_value='true',
                              description='start the trip planner'),
        DeclareLaunchArgument('start_delay', default_value='5.0',
                              description='seconds before the trip planner starts'),
        DeclareLaunchArgument('path_scale', default_value='config',
                              description='waypoint scale: config (platform yaml) or a number'),
        DeclareLaunchArgument('steering_controller', default_value='config',
                              description='config (platform yaml), stanley or pure_pursuit'),
        DeclareLaunchArgument('obstacle_avoidance', default_value='config',
                              description='config (platform yaml), true or false: LiDAR obstacle avoidance'),
        OpaqueFunction(function=_setup),
    ])
