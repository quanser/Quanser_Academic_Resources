# Starts the basic QCar 2 nodes plus LiDAR SLAM through the LiDAR_SLAM_stream
# real-time model, in place of cartographer (qcar2_cartographer_launch.py).
#
#   ros2 launch qcar2_nodes qcar2_slam_stream_launch.py start_node:=0
#   ros2 launch qcar2_nodes qcar2_slam_stream_launch.py platform:=virtual start_node:=0
#
# What runs
#   platform physical (default), on the car:
#     qcar2_launch.py        lidar, qcar2_hardware, sensor_frame_transform (+ RGBD if use_rgbd,
#                            + front CSI camera if use_csi)
#     model                  LiDAR_SLAM_stream.rt-linux_qcar2
#   platform virtual, on the Ubuntu PC running QLabs:
#     qcar2_virtual_launch.py  the virtual lidar, cameras and qcar2_hardware,
#                            + sensor_frame_transform_virtual
#     model                  LiDAR_SLAM_stream.rt-linux_x86_64 (the model built for the
#                            QUARC Linux x86_64 target; put it in qcar2_nodes/rt_models)
#   nav2_qcar2_converter     /cmd_vel_nav -> qcar2_motor_speed_cmd
#   quarc_run                deploys the model to the local QUARC target
#                            (deploy_slam_model:=false if you start the model yourself;
#                            slam_model_path:=... for a model elsewhere)
#   slam_stream_bridge       sends scan + odometry to the model, publishes /slam/pose and
#                            TF map -> base_link
#
# Start pose
#   The model reports poses relative to where the car started. The bridge moves
#   them into SDCS road map coordinates using the car's start pose:
#     start_node:=N            the car was placed on SDCS road map node N (pose from
#                              SDCSRoadMap, in metres, not scaled). Default 0, where the
#                              trip planner's first route starts.
#     start_pose:="x,y,theta"  explicit start pose in SDCS coordinates (m, m, rad);
#                              overrides start_node
#     start_node:=-1           no offset: the start-relative SLAM frame
#
# Reset (car stopped on a node): the bridge drives the model's enable input
# (value 1005), so SLAM can be restarted without restarting anything:
#     ros2 param set /slam_stream_bridge start_node 22     (only if it moved to another node)
#     ros2 param set /slam_stream_bridge reset true
#
# The model is stopped with quarc_run when the launch shuts down (Ctrl+C), and
# any copy left running from an earlier launch is stopped before deploying.
# See docs/LiDAR_SLAM_stream_protocol.md for the stream layout.

import os
import shutil
import subprocess

from ament_index_python.packages import get_package_share_directory

from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, ExecuteProcess, IncludeLaunchDescription,
                            LogInfo, OpaqueFunction, RegisterEventHandler, TimerAction)
from launch.event_handlers import OnShutdown
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration

from launch_ros.actions import Node

PLATFORMS = ('physical', 'virtual')
# real-time model per platform: QCar 2 (aarch64) and Ubuntu x86_64 (virtual car)
SLAM_MODELS = {'physical': 'LiDAR_SLAM_stream.rt-linux_qcar2',
               'virtual': 'LiDAR_SLAM_stream.rt-linux_x86_64'}
QUARC_TARGET = 'tcpip://localhost:17000'


def _platform(context):
    platform = LaunchConfiguration('platform').perform(context).strip().lower()
    if platform not in PLATFORMS:
        raise RuntimeError(f"platform must be one of {PLATFORMS}, got '{platform}'")
    return platform


def _model_path(context):
    path = LaunchConfiguration('slam_model_path').perform(context).strip()
    if path:
        return path
    return os.path.join(get_package_share_directory('qcar2_nodes'), 'rt_models',
                        SLAM_MODELS[_platform(context)])


def resolve_start_pose(start_node, start_pose):
    '''Start pose [x, y, theta] in SDCS road map coordinates, and a description.'''
    if start_pose.strip():
        values = [float(v) for v in start_pose.replace(',', ' ').split()]
        if len(values) != 3:
            raise RuntimeError(f"start_pose needs 'x,y,theta', got '{start_pose}'")
        return values, f'start_pose {values}'
    node = int(start_node)
    if node < 0:
        return [0.0, 0.0, 0.0], 'no start offset (start-relative SLAM frame)'
    from hal.products.mats import SDCSRoadMap  # same road map the path follower uses
    roadmap = SDCSRoadMap()
    if node >= len(roadmap.nodes):
        raise RuntimeError(f'start_node {node} does not exist (SDCS road map has '
                           f'{len(roadmap.nodes)} nodes)')
    x, y, th = (float(v) for v in roadmap.get_node_pose(node).flatten())
    pose = [x, y, th]
    return pose, f'start_node {node} -> [{pose[0]:.3f}, {pose[1]:.3f}, {pose[2]:.3f}]'


def stop_model(reason, model):
    '''Stop the SLAM model on the local QUARC target and wait for quarc_run.

    Runs inside the launch process (not as a launched process): during Ctrl+C
    the launch system kills or never starts processes launched from a shutdown
    handler, which left the model running.'''
    if shutil.which('quarc_run') is None:
        print(f'[slam launch] quarc_run not found; cannot stop {model} ({reason})')
        return
    try:
        result = subprocess.run(['quarc_run', '-q', '-Q', '-t', QUARC_TARGET, model],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=15,
                                # own session: a second Ctrl+C does not kill it
                                start_new_session=True)
        out = result.stdout.strip().replace('\n', ' ')
        print(f'[slam launch] {reason}: quarc_run -q {model} -> exit {result.returncode}'
              + (f' ({out})' if out else ''))
    except subprocess.TimeoutExpired:
        print(f'[slam launch] {reason}: quarc_run -q timed out after 15 s; stop it by hand: '
              f'quarc_run -q -Q -t {QUARC_TARGET} {model}')


def _stop_on_shutdown(context, *args, **kwargs):
    if LaunchConfiguration('deploy_slam_model').perform(context).strip().lower() in ('true', '1', 'yes'):
        stop_model('shutdown', os.path.basename(_model_path(context)))
    return []


def _deploy(context, *args, **kwargs):
    if LaunchConfiguration('deploy_slam_model').perform(context).strip().lower() not in ('true', '1', 'yes'):
        return [LogInfo(msg='deploy_slam_model:=false: start LiDAR_SLAM_stream yourself')]
    path = _model_path(context)
    if not os.path.isfile(path):
        return [LogInfo(msg=f'SLAM model not found: {path}. Build LiDAR_SLAM_stream for this '
                            f'platform ({_platform(context)}) and put it in qcar2_nodes/rt_models '
                            '(then colcon build), or pass slam_model_path:=... . The bridge waits '
                            'for the model; the car will not drive without a pose.')]
    # a model still running from an earlier launch would keep its old map and
    # start pose, and blocks the download
    stop_model('before deploying', os.path.basename(path))
    return [ExecuteProcess(
        cmd=['quarc_run', '-r', '-t', QUARC_TARGET, path, '-d', '/tmp'],
        output='screen')]


def _sensors(context, *args, **kwargs):
    share = get_package_share_directory('qcar2_nodes')
    if _platform(context) == 'virtual':
        return [IncludeLaunchDescription(
                    PythonLaunchDescriptionSource(os.path.join(share, 'launch', 'qcar2_virtual_launch.py')),
                    launch_arguments={'use_rgbd': LaunchConfiguration('use_rgbd')}.items()),
                Node(package='qcar2_nodes', executable='sensor_frame_transform_virtual',
                     name='fixed_lidar_frame')]
    return [IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(share, 'launch', 'qcar2_launch.py')),
        launch_arguments={'use_rgbd': LaunchConfiguration('use_rgbd'),
                          'use_csi': LaunchConfiguration('use_csi')}.items())]


def road_map_node_poses():
    '''All SDCS road map node poses, flattened [x0, y0, th0, x1, ...], in metres like
    resolve_start_pose, so the bridge can switch start node at runtime.'''
    try:
        from hal.products.mats import SDCSRoadMap
    except ImportError:
        return []
    roadmap = SDCSRoadMap()
    out = []
    for i in range(len(roadmap.nodes)):
        x, y, th = (float(v) for v in roadmap.get_node_pose(i).flatten())
        out += [x, y, th]
    return out


def _bridge(context, *args, **kwargs):
    start_node = LaunchConfiguration('start_node').perform(context)
    start_pose = LaunchConfiguration('start_pose').perform(context)
    pose, text = resolve_start_pose(start_node, start_pose)
    node_poses = road_map_node_poses() or [0.0]
    bridge = Node(
        package='qcar2_nodes', executable='slam_stream_bridge', name='slam_stream_bridge',
        parameters=[LaunchConfiguration('slam_params').perform(context),
                    {'start_pose': pose,
                     'start_node': -1 if start_pose.strip() else int(start_node),
                     'node_poses': node_poses}],
        output='screen')
    # The bridge keeps retrying, so a slow model start only delays the first pose.
    return [LogInfo(msg=f'SLAM pose offset: {text}'), TimerAction(period=2.0, actions=[bridge])]


def generate_launch_description():
    share = get_package_share_directory('qcar2_nodes')

    args = [
        DeclareLaunchArgument('platform', default_value='physical',
                              description='physical (QCar 2) or virtual (QLabs, model built for x86_64)'),
        DeclareLaunchArgument('use_rgbd', default_value='false',
                              description='Start the RealSense RGBD node'),
        DeclareLaunchArgument('use_csi', default_value='false',
                              description='Start the front CSI camera node'),
        DeclareLaunchArgument('deploy_slam_model', default_value='true',
                              description='Deploy and run the SLAM model with quarc_run'),
        DeclareLaunchArgument('slam_model_path', default_value='',
                              description='Path to the LiDAR_SLAM_stream real-time executable '
                                          "('' = rt_models/ model for the platform)"),
        DeclareLaunchArgument('slam_params',
                              default_value=os.path.join(share, 'config', 'slam_stream_bridge.yaml'),
                              description='Parameter file for slam_stream_bridge'),
        DeclareLaunchArgument('start_node', default_value='0',
                              description='SDCS road map node the car starts on (-1 = no offset)'),
        DeclareLaunchArgument('start_pose', default_value='',
                              description="'x,y,theta' start pose in SDCS coordinates; overrides start_node"),
    ]

    sensors = OpaqueFunction(function=_sensors)

    # same fixed frame as the cartographer launch, so RViz configs keep working
    map_rotated = Node(
        package='tf2_ros', executable='static_transform_publisher',
        arguments=['0', '0', '0', '3.14159', '0', '0', 'map_rotated', 'map'],
        output='screen')

    nav2_converter = Node(
        package='qcar2_nodes', executable='nav2_qcar2_converter',
        name='nav2_qcar2_converter', output='screen')

    run_model = OpaqueFunction(function=_deploy)

    # OpaqueFunction runs in the launch process and blocks until quarc_run is done
    stop_on_shutdown = RegisterEventHandler(
        OnShutdown(on_shutdown=[OpaqueFunction(function=_stop_on_shutdown)]))

    return LaunchDescription(args + [
        map_rotated,
        sensors,
        nav2_converter,
        run_model,
        stop_on_shutdown,
        OpaqueFunction(function=_bridge),
    ])
