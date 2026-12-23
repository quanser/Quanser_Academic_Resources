# This is the launch file that starts up the basic QCar2 nodes

import subprocess

from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, ExecuteProcess, LogInfo, RegisterEventHandler, OpaqueFunction, TimerAction)
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch.event_handlers import (OnProcessExit, OnProcessStart)

from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():

    # The RealSense can be opened by one process only. The yolo_detector node
    # opens it itself, so the RGBD node is off by default; turn it on for the
    # classical traffic_system_detector (use_rgbd:=true).
    use_rgbd_arg = DeclareLaunchArgument(
            'use_rgbd', default_value='false',
            description='Start the RealSense RGBD node (not together with yolo_detector)')

    # Front CSI camera for the lane detector (use_csi:=true). On the QCar 2 the
    # front camera is CSI camera 2 (hal.content.qcar_config: csiFront = 2).
    # 820x410 is the resolution its reference intrinsics were calibrated at.
    use_csi_arg = DeclareLaunchArgument(
            'use_csi', default_value='false',
            description='Start the front CSI camera node (/camera/csi_image)')
    csi_camera_num_arg = DeclareLaunchArgument(
            'csi_camera_num', default_value='2',
            description='CSI camera number of the front camera')

    lidar_node = Node(
            package='qcar2_nodes',
            executable='lidar',
            name='Lidar'
        )
    
    realsense_camera_node = Node(
            package='qcar2_nodes',
            executable='rgbd',
            name='RealsenseCamera',
            parameters=[{"frame_width_rgb":640},
                        {"frame_height_rgb":480},
                        {"frame_width_depth":640},
                        {"frame_height_depth":480}],
            condition=IfCondition(LaunchConfiguration('use_rgbd'))
        )
    
    csi_camera_node = Node(
            package='qcar2_nodes',
            executable='csi',
            name='csi_camera',
            parameters=[{'camera_num': LaunchConfiguration('csi_camera_num'),
                         'frame_width': 820,
                         'frame_height': 410,
                         'frame_rate': 30.0}],
            condition=IfCondition(LaunchConfiguration('use_csi'))
        )
    
    qcar2_hardware = Node(
            package='qcar2_nodes',
            executable='qcar2_hardware',
            name='qcar2_hardware',
        )

    sensor_frame_transform = Node(
        package='qcar2_nodes',
        executable='sensor_frame_transform',
        name='sensor_frame_transform')
     
    return LaunchDescription([
        use_rgbd_arg,
        use_csi_arg,
        csi_camera_num_arg,
        lidar_node,
        sensor_frame_transform,
        realsense_camera_node,
        csi_camera_node,
        qcar2_hardware,
    ])
