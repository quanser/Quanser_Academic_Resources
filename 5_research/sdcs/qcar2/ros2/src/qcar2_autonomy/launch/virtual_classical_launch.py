'''
Virtual QCar 2 with the classical colour/shape detector (signs, traffic lights; no obstacles).

Starts the virtual sensor nodes and LiDAR SLAM (the LiDAR_SLAM_stream model built for
the QUARC Linux x86_64 target, rt_models/LiDAR_SLAM_stream.rt-linux_x86_64), perception, lane detector,
behaviour planner, path follower and trip planner:

    ros2 launch qcar2_autonomy virtual_classical_launch.py

Any other qcar2_autonomy_launch.py argument still works, e.g. bringup:=false
or use_lane_detector:=false. Per-car settings are in config/platform_virtual.yaml.
'''

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource


def generate_launch_description():
    return LaunchDescription([
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(
                get_package_share_directory('qcar2_autonomy'), 'launch', 'qcar2_autonomy_launch.py')),
            launch_arguments={'platform': 'virtual', 'perception': 'classical'}.items()),
    ])
