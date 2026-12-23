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
        
    lidar_node = Node(
            package='qcar2_nodes',
            executable='lidar',
            name='Lidar',
            parameters=[{"device_type":"virtual"}]
        )
    
    realsense_camera_node = Node(
            package='qcar2_nodes',
            executable='rgbd',
            name='RealsenseCamera',
            parameters=[{"device_type":"virtual"},
                        {"frame_width_rgb":640},
                        {"frame_height_rgb":480},
                        {"frame_width_depth":640},
                        {"frame_height_depth":480}],
            condition=IfCondition(LaunchConfiguration('use_rgbd'))
        )
    
    csi_camera_node = Node(
            package='qcar2_nodes',
            executable='csi',
            name='csi_camera',
            parameters=[{"device_type":"virtual"},
                        {"frame_width":410},
                        {"frame_height":205},
                        {"frame_rate":15.0},
                        {"camera_num":1}]
        )
    
    qcar2_hardware = Node(
            package='qcar2_nodes',
            executable='qcar2_hardware',
            name='qcar2_hardware',
            parameters=[{"device_type":"virtual"}]

        )
     
    # yolo_detector reads the virtual RealSense itself; launch with
    # use_rgbd:=false when running it, so the two do not fight over the camera
    use_rgbd_arg = DeclareLaunchArgument(
            'use_rgbd', default_value='true',
            description='Start the RealSense RGBD node (not together with yolo_detector)')

    return LaunchDescription([
        use_rgbd_arg,
        lidar_node,
        realsense_camera_node,
        csi_camera_node,
        qcar2_hardware,
    ])
