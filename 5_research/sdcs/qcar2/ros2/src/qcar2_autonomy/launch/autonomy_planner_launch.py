'''
Autonomy nodes only, for a physical QCar 2 with YOLO perception, as before:
run `ros2 launch qcar2_nodes qcar2_slam_stream_launch.py start_node:=0` first (same
start_node as below), then

    ros2 launch qcar2_autonomy autonomy_planner_launch.py

Kept for the existing instructions. The mode-based launch files
(physical_yolo_launch.py and friends, or qcar2_autonomy_launch.py) start
everything in one go.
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
            launch_arguments={'platform': 'physical', 'perception': 'yolo',
                              'bringup': 'false'}.items()),
    ])
