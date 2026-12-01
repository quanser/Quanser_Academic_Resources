# QDrone 2 ROS 2

The ROS 2 nodes for the QDrone 2 are maintained in their own repository:

**https://github.com/quanser/qdrone2_ros2**

| Package | Runs on | Purpose |
|---|---|---|
| `qdrone2_hardware` | QDrone 2 | Stream server between ROS 2 topics and the QUARC flight model `QD2_DroneStack_PID_2021a`. Sends joystick triggers, measured and desired pose to the model, and starts / stops the model with `quarc_run`. |
| `mission_server` (`qdrone2_mission_server`) | Ground station (or the drone) | Game controller node, VRPN motion capture client and an example circle trajectory. |
| `qdrone2_vision` | QDrone 2 | AprilTag mapping example using the drone's cameras. |

```bash
cd ~/ros2_ws/src && git clone https://github.com/quanser/qdrone2_ros2.git
```

Requirements, build steps, running a flight and safety notes are in the repository's README.
