# QArm Mini ROS 2

The ROS 2 nodes for the QArm Mini are maintained in their own repository:

**https://github.com/quanser/qarm_mini_ros2**

| Package | Runs on | Purpose |
|---|---|---|
| `qarm_mini_hardware` | QBot Platform computer | Lifecycle node `qarm_mini_hardware_interface`: stream client between ROS 2 topics and the QUARC model `qarm_mini_driver`. Publishes joint, gripper and end-effector feedback, and sends joint, end-effector and gripper commands once commands are enabled. Also contains the colour camera node `qarm_mini_camera`, and can start / stop the model with `quarc_run`. |

```bash
cd ~/ros2_ws/src && git clone https://github.com/quanser/qarm_mini_ros2.git
```

Requirements, build steps, running the arm and safety notes are in the repository's README.
