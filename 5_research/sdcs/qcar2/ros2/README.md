# ROS 2 for QCar 2

This guide covers the launch files and nodes for the QCar 2, from the basic sensor nodes up to the
full self-driving stack. It combines the original *ROS 2 QCar2* guide with the additions made for
the physical car:

- LiDAR SLAM localization through the `LiDAR_SLAM_stream` real-time model, with a reset input.
- Camera lane centering with the front CSI camera.
- A behaviour planner.
- A combined debug image of everything the vision side is doing.
- Steering tuning parameters.

See [What changed](#what-changed) for the list.

All examples are written for ROS 2 Humble. If you are new to ROS 2, start with the
[ROS 2 Humble documentation](https://docs.ros.org/en/humble/index.html). This guide assumes you
know how workspaces, packages and nodes fit together.

## Contents

- [Workspace setup](#workspace-setup)
- [Packages](#packages)
- [qcar2_interfaces](#qcar2_interfaces)
- [qcar2_nodes](#qcar2_nodes)
- [qcar2_autonomy](#qcar2_autonomy)
- [Running examples](#running-examples)
- [Self-driving on the physical QCar 2](#self-driving-on-the-physical-qcar-2)
- [Lane camera calibration](#lane-camera-calibration)
- [Tuning](#tuning)
- [Troubleshooting](#troubleshooting)
- [What changed](#what-changed)
- [Verification status](#verification-status)

## Workspace setup

See *User Manual - Connectivity* for how to copy files onto the QCar 2 (for example with WinSCP).
Every QCar 2 has a `~/ros2/src` folder. From the resources on your Windows PC
(`Documents/Quanser/5_research/sdcs/qcar2/ros2/src`), copy these three packages into `~/ros2/src`
on the car:

- `qcar2_interfaces`
- `qcar2_nodes`
- `qcar2_autonomy`

Build and source the workspace on the car:

```bash
source /opt/ros/humble/setup.bash
cd ~/ros2
colcon build
source install/setup.bash
```

Every new terminal needs both `source` lines. After changing one package, rebuilding just that
package is faster:

```bash
cd ~/ros2 && colcon build --packages-select qcar2_autonomy && source install/setup.bash
```

Configuration files (`config/*.yaml`) and the real-time model are copied into `install/` at build
time. After editing a file in `src/.../config` or replacing the model, rebuild the package.

To test the virtual QCar 2 with ROS 2, follow the *ROS 2 for virtual QCar 2* GitHub repository to set
up your system.

## Packages

| Package | Type | Contents |
| --- | --- | --- |
| `qcar2_interfaces` | ament_cmake | Custom messages |
| `qcar2_nodes` | ament_cmake (C++) | Sensor and hardware nodes, the SLAM bridge, launch files for bringup, mapping and Nav2 |
| `qcar2_autonomy` | ament_python | Self-driving nodes: perception, lane detection, behaviour planner, path follower, trip planner |

### How the stack fits together

One control cycle, from the sensors to the motors, on the physical car. Arrow labels are topics.

```mermaid
flowchart TB
    subgraph SENSE["Sensors"]
        LIDAR["lidar"]
        HW["qcar2_hardware<br/>encoder, IMU"]
        CSI["csi<br/>front camera"]
        RS["RealSense<br/>colour and depth"]
    end
    subgraph LOC["Localization: where is the car"]
        BRIDGE["slam_stream_bridge"]
        MODEL["LiDAR_SLAM_stream<br/>real-time model"]
        BRIDGE <-->|"Quanser Stream"| MODEL
    end
    subgraph SEE["Perception: what is around it"]
        LANE["lane_detector"]
        DET["traffic_system_detector<br/>or yolo_detector"]
    end
    subgraph DECIDE["Decisions: where to go, how fast"]
        TRIP["trip_planner"]
        BEH["behaviour_planner"]
    end
    PF["path_follower<br/>route, steering, obstacle avoidance"]
    CONV["nav2_qcar2_converter"]
    MOTORS["qcar2_hardware<br/>steering and drive motors"]

    LIDAR -->|"/scan"| BRIDGE
    HW -->|"/qcar2_joint, /qcar2_imu"| BRIDGE
    CSI -->|"/camera/csi_image"| LANE
    RS -->|"far view"| LANE
    RS --> DET
    BRIDGE -->|"/slam/pose"| PF
    LIDAR -->|"/scan, obstacle avoidance"| PF
    LANE -->|"/lane_estimate"| PF
    DET -->|"/detections"| BEH
    TRIP -->|"route nodes, ride speed"| PF
    BEH -->|"/behaviour/command"| PF
    PF -->|"/cmd_vel_nav"| CONV
    CONV -->|"/qcar2_motor_speed_cmd"| MOTORS
```

The path follower also reports back: `/path_status` (route finished) to both planners, and
`/path_follower/turn_ahead` and `/path_follower/avoidance` to the behaviour planner. It reads the speed and
yaw rate from `qcar2_hardware` as well. The detectors and the lane detector never command the car.

## qcar2_interfaces

| Message | Used for |
| --- | --- |
| `MotorCommands` | Steering and throttle commands to `qcar2_hardware` |
| `BooleanLeds` | LED control |
| `Detection`, `Detections` | Signs, traffic lights and objects from either detector (`/detections`) |
| `LaneEstimate` | Lane center line from the lane detector (`/lane_estimate`) |
| `BehaviourCommand` | The behaviour planner's decision (`/behaviour/command`) |

`LaneEstimate` describes the lane center as `y = c0 + c1*x + c2*x^2` in `base_link` metres (x forward
from the rear axle, y to the left). It includes `lateral_offset` (+ = car is left of center),
`heading_error`, `lane_width`, `confidence`, and which lines were seen (`left_line_detected` = yellow
center line, `right_line_detected` = white edge).

`BehaviourCommand` carries `state` (for example `CRUISE`, `STOP_SIGN_HOLD`, `RED_LIGHT_STOP`), a
`reason`, a `speed_factor` from 0 to 1 that scales the path follower's speed, and `lane_correction`
(whether the path follower may use the camera).

## qcar2_nodes

### Sensor nodes

| Node | Publishes |
| --- | --- |
| `qcar2_hardware` | Subscribes to motor commands and LED values. Publishes IMU (`/qcar2_imu`), battery level and joint states (`/qcar2_joint`, encoder). |
| `lidar` | RPLidar A2M12 scan on `/scan` |
| `csi` | One CSI camera on `/camera/csi_image`. Camera numbers: 0 right, 1 rear, 2 front, 3 left. |
| `rgbd` | Intel RealSense D435 colour (`/camera/color_image`) and depth |

The RealSense can be opened by one process only. The `rgbd` node and `yolo_detector` cannot run at
the same time.

### User node

| Node | Purpose |
| --- | --- |
| `command` | Manual driving with a Logitech F710 joystick |

### Application nodes

| Node | Purpose |
| --- | --- |
| `slam_stream_bridge` | **New.** Client of the `LiDAR_SLAM_stream` real-time model. Sends it the LiDAR scan and odometry, and publishes the pose it returns on `/slam/pose` (plus TF `map` to `base_link`) for vehicle control. See [LiDAR SLAM localization](#lidar-slam-localization). |
| `scan_match` | Estimates the pose by matching LiDAR scans to a reference scan. Parameters: `init_pose` ([0, 0, 0]), `calibrate` (false: save a reference scan when true), `odom_pub` (false), `tf_pub` (false). |
| `ekf_fusor` | Fuses IMU, wheel encoder, steering and a pose estimate with an extended Kalman filter. Parameter: `tf_pub` (true). |

### Helper nodes

These convert frames and message types. They are meant to run inside a launch file, not on their own.

| Node | Purpose |
| --- | --- |
| `sensor_frame_transform` | LiDAR frame aligned with the front of the physical QCar 2 |
| `sensor_frame_transform_virtual` | Same for the virtual QCar 2 |
| `nav2_qcar2_converter` | Converts `/cmd_vel_nav` (Twist: `linear.x` speed, `angular.z` steering angle) to the motor command topic `qcar2_hardware` expects |

### Launch files

Physical QCar 2:

| Launch file | Starts |
| --- | --- |
| `qcar2_launch.py` | Sensor nodes: LiDAR, hardware, frame transform. `use_rgbd:=true` adds the RealSense, `use_csi:=true` the front CSI camera (`csi_camera_num`, default 2). |
| `qcar2_manual_drive_launch.py` | Sensor nodes plus the joystick `command` node |
| `qcar2_cartographer_launch.py` | Mapping with Cartographer, without the joystick node |
| `qcar2_manual_cartographer_launch.py` | Manual driving while Cartographer builds a map |
| `qcar2_slam_and_nav_bringup_launch.py` | Nav2 navigation to a goal pose set in RViz2 |
| `qcar2_scan_match_launch.py` | LiDAR scan matching and EKF localization |
| `qcar2_slam_stream_launch.py` | **New.** Sensor nodes, `LiDAR_SLAM_stream` model and `slam_stream_bridge`, in place of Cartographer. `platform:=virtual` starts the virtual sensor nodes and the model built for Ubuntu x86_64 instead |

Virtual QCar 2:

| Launch file | Starts |
| --- | --- |
| `qcar2_virtual_launch.py` | Sensor nodes for the virtual QCar 2 |
| `qcar2_cartographer_virtual_launch.py` | Mapping, without a command node |
| `qcar2_slam_and_nav_bringup_virtual_launch.py` | Nav2 navigation to a goal pose set in RViz2 |

### LiDAR SLAM localization

The `LiDAR_SLAM_stream` real-time model (`qcar2_nodes/rt_models/LiDAR_SLAM_stream.rt-linux_qcar2`, source
`LiDAR_SLAM_stream.slx` in the same folder) runs LiDAR SLAM with an Ackermann error-state Kalman filter on
the car. `slam_stream_bridge` connects to its Stream Server block (`tcpip://localhost:18999`).

The autonomy example uses this SLAM server only, on both cars. For the virtual QCar 2, build the same model
for the QUARC Linux x86_64 target and put `LiDAR_SLAM_stream.rt-linux_x86_64` in `qcar2_nodes/rt_models`
(then `colcon build`); `qcar2_slam_stream_launch.py platform:=virtual` deploys it on the PC running QLabs.
Until that file exists the launch says so and the car does not drive (no pose).

The stream:

- **To the model,** at 100 Hz, 1005 doubles:
  - 500 ranges and 500 angles (counter-clockwise in the car frame)
  - the number of valid points
  - speed (m/s)
  - steering (rad)
  - yaw rate (rad/s)
  - **enable** (1 = run)
- **From the model:** the pose `[x, y, theta]`.

What the bridge does in each 10 ms step, and during a reset:

```mermaid
sequenceDiagram
    participant S as Sensor topics
    participant B as slam_stream_bridge
    participant M as LiDAR_SLAM_stream
    participant P as path_follower
    S->>B: /scan, speed, yaw rate, steering command
    loop every 10 ms
        B->>M: latest scan, odometry, enable = 1
        Note over B,M: scan older than 0.3 s: 0 points are sent,<br/>SLAM continues on odometry
        M-->>B: x, y, theta relative to the start
        B->>P: /slam/pose in road map coordinates
    end
    Note over B,M: Reset requested
    B->>M: enable = 0 for 0.3 s
    B->>M: enable = 1
    Note over B,P: No pose for 0.5 s in total: the car is held stopped
    B->>P: /slam/pose starts again at the start pose
```

The full protocol is in
[qcar2_nodes/docs/LiDAR_SLAM_stream_protocol.md](src/qcar2_nodes/docs/LiDAR_SLAM_stream_protocol.md).

The path follower takes `/slam/pose` as is: no TF lookup and no second filter. The bridge never commands the car.
If the model stops answering, the pose goes stale and the path follower holds the car stopped.

**Start pose.** SLAM reports poses relative to where the car started. The bridge moves them into
SDCS road map coordinates using the node the car was placed on. The whole stack tracks the **rear
axle**: place the car with the centre of its rear axle over the node, facing along the road, and
`/slam/pose` after a reset reads the node pose itself (node 11: x 0.000, y 2.163, heading -90 deg).
A placement that is off along the road becomes the same error sideways after a 90 degree turn.
(`start_point_x` in `slam_stream_bridge.yaml` says which point sits on the node, in m ahead of the
rear axle; default 0.)

![Route from node 11 with the rear axle on the node, and with the car 20 cm past it: the error is invisible on the first straight and is 20 cm sideways after the turn](docs/images/start_placement.svg)

| Launch argument | Meaning |
| --- | --- |
| `start_node:=N` | The car starts on SDCS road map node N (default 0), facing along the road. Also the trip planner's first node. |
| `start_pose:="x,y,theta"` | Explicit start pose in SDCS coordinates; overrides `start_node` for SLAM |
| `start_node:=-1` | No offset (start-relative frame). Only for `qcar2_slam_stream_launch.py` on its own: the autonomy launch refuses it, because the path follower works in road map coordinates |

**Reset.** Value 1005 of the packet drives the enable ports of the model's filter and SLAM subsystems.
Both reset their states when re-enabled. To restart SLAM without relaunching, stop the car on a node and
run:

```bash
ros2 param set /slam_stream_bridge reset true
```

or use the service:

```bash
ros2 service call /slam_stream_bridge/reset std_srvs/srv/Trigger
```

The bridge sends enable = 0 for 0.3 s, then 1, and publishes no pose for 0.5 s in total, so the path
follower holds the car stopped. If the car is on a different node than at launch, set it first; the new
start pose applies at the next reset:

```bash
ros2 param set /slam_stream_bridge start_node 22
```

`reset_input: false` in `config/slam_stream_bridge.yaml` selects the older 1004-value layout, for a model
built without the enable input.

**Deploying the model.** `qcar2_slam_stream_launch.py` handles the model:
- **At start,** it stops any copy left running and starts the model with `quarc_run`.
- **On Ctrl+C,** it stops the model and waits for `quarc_run` to finish. The log shows
  `[slam launch] shutdown: quarc_run -q ... -> exit 0`.
- **To start the model yourself,** for example from Simulink, pass `deploy_slam_model:=false`.

After rebuilding the model, copy the new `.rt-linux_qcar2` into `qcar2_nodes/rt_models/` and rebuild
`qcar2_nodes`.

Do not run Cartographer and the SLAM bridge together: both publish a transform to `base_link`.

**Accuracy checks on the car:**

| Check | Result |
| --- | --- |
| Push 2.00 m in a straight line | SLAM 1.98 m, wheel encoder 1.99 m (the speed conversion matches Quanser's constants) |
| Push through a 90 degree curve, heading against the gyro | Within 2.5 deg throughout, 1.1 deg at the end |
| `/scan` messages | Full revolutions (1680 points, 0 to 2 pi), as the model assumes |
| Push along the lane centre from node 11 through the first curve | 19 to 21 cm sideways error after the curve with the old start convention (base_link on the node, 12.8 cm ahead of the rear axle); 7 cm after the change to the rear axle, most of it from the first straight (placement and push) |
| `scan_timeout` 0.08 s instead of 0.3 s | No visible effect; the default stays 0.3 s |

## qcar2_autonomy

### Nodes

| Node (executable) | Source | Purpose |
| --- | --- | --- |
| `traffic_system_detector` | `traffic_system_detector.py`, `classical_vision.py` | Classical colour and shape detection of stop signs, yield signs and traffic lights (with colour) on the RealSense image (`/camera/color_image`), distances from depth. Publishes `/detections` and a debug image. |
| `yolo_detector` | `yolo_detector.py` | YOLOv8 detection of signs, traffic lights and cars. Needs `QCar2DepthAlign.rt-linux_qcar2` to read the RealSense (so `rgbd` cannot run). Republishes `/qcar_camera/rgb` and `/qcar_camera/depth`, publishes `/detections`. |
| `lane_detector` | `lane_detector.py`, `lane_geometry.py` | **New.** Finds the lane in the lane camera's image and publishes `/lane_estimate` |
| `lane_calibrator` | `lane_calibrator.py` | **New.** One-off tool that finds the lane camera's ground homography |
| `vision_debug` | `vision_debug.py` | **New.** Combined debug image on `/vision/debug_image` |
| `pose_debug` | `pose_debug.py` | **New.** Shows any pose source and its jitter on `/pose/debug_image`, on a grid or on the road map. Also useful on its own, in other activities. |
| `behaviour_planner` | `behaviour_planner.py`, `behaviours.py` | **New.** Decides the driving behaviour from detections and the path ahead |
| `path_follower` | `nav_to_pose.py` | Path planning on the SDCS road map and trajectory tracking (Stanley, or pure pursuit) |
| `trip_planner` | `trip_planner.py` | High-level trips: drives to the taxi/start zone, then performs trips |

Both detectors publish the same `/detections` message, so the rest of the stack does not depend on which
one runs.

### path_follower (nav_to_pose.py)

1. **Position.** It reads `/slam/pose`, the rear axle in SDCS road map coordinates, and uses it as it
   arrives: the SLAM model already filters it. The waypoints are in the same coordinates, so there is no
   alignment between the two (the old `rotation_offset` / `translation_offset` and the TF lookup for
   Cartographer were removed, and so was the EKF from the state estimation skills activity, whose estimate
   never reached the controller). With no fresh pose (older than 0.5 s) it holds the car stopped.
2. **Path planning.** `node_values` gives the start and end nodes (or a list of nodes) on the SDCS road map,
   which generates the waypoints, 1 cm apart, in metres as `hal`'s `SDCSRoadMap` defines them, times
   `path_scale` (default 1.0, see [Road map scale](#road-map-scale)). This runs when a new route is given.
3. **Trajectory tracking (new: Stanley).** `steering_controller: stanley` (default) steers from the front
   axle's heading error and its distance from the path, `atan(k e / (k_s + v))`, the Stanley controller
   (Hoffmann et al., 2007, `autonomy/stanley.py`). Unlike pure pursuit it keeps correcting until the car is
   back on the path, so wheels that turn less than commanded do not make the car run wide.
   `steering_controller: pure_pursuit` selects the original pure pursuit controller. Both damp the
   yaw-rate error and clip to `max_steering_angle` (see [Steering](#steering)).
4. **Lane correction (new).** When the lane detector has a confident estimate that agrees with the map, the
   path is shifted sideways toward the lane center the camera sees (with pure pursuit: its target point). The shift is limited, fades in
   and out, and turns off in sharp turns and at intersections.
5. **Position correction (new).** On straight roads where the camera sees both lines, the difference
   between the lane centre it sees and the map path, 0.6 m ahead, is the error of the SLAM pose (an
   inaccurate start placement or slow drift). A small Kalman filter learns it as an offset (dx, dy) that is
   added to the pose both controllers use; SLAM itself is unchanged. See
   [Position correction](#position-correction).
6. **Speed.** The behaviour planner's `speed_factor` scales the speed; 0 stops the car. Without the
   behaviour planner (`use_behaviour_planner:=false`), the detector's `/motion_enable` stops the car as
   before.

The steps above as one control cycle (200 Hz). The steering and the speed are worked out separately:

```mermaid
flowchart TB
    POSE["SLAM pose"] --> FIX["Add the learned<br/>position offset"]
    ROUTE["Route from the road map,<br/>times path_scale"] --> SHIFT["Shift sideways if<br/>passing an obstacle"]
    FIX --> ERR["Heading error and distance<br/>from the route, at the front axle"]
    SHIFT --> ERR
    CAM["Camera lane estimate"] --> CHECK{"Confident, agrees<br/>with the map,<br/>road not turning?"}
    CHECK -->|"yes"| LC["Shift of up to 10 cm<br/>toward the lane centre"]
    CHECK -->|"no"| FADE["Shift fades to 0"]
    LC --> LAW
    FADE --> LAW
    ERR --> LAW["Stanley steering"]
    LAW --> DAMP["Yaw-rate damping,<br/>limit to 0.6 rad"]

    SPEED["desired_speed"] --> SCALE["Multiply by the behaviour factor<br/>and the avoidance factor"]
    SCALE --> CURVE["Multiply by cos(steering),<br/>limit to 0.7 m/s"]
    CURVE --> SAFE{"All safety<br/>checks pass?"}
    DAMP --> SAFE
    SAFE -->|"yes"| GO["Send speed and steering"]
    SAFE -->|"no"| STOP["Send 0"]
```

The Stanley law in step 3, drawn for a car 8.5 cm to the right of the route in a left curve. The heading
error is `θ_path - θ`; `δ` is the wheel angle before damping:

![Stanley steering geometry: heading error and cross-track error measured at the front axle](docs/images/stanley.svg)

Safety checks: the car does not move before a route is started, without a fresh pose, without a
behaviour command (when the planner is used), or while another node also publishes `/cmd_vel_nav`.
With obstacle avoidance on, it also stops without a LiDAR scan for 0.5 s.

**Obstacle avoidance** (off by default, `obstacle_avoidance:=true` or
`ros2 param set /path_follower obstacle_avoidance_enable true`). See [Obstacle avoidance](#obstacle-avoidance).

Useful topics: `/path_follower/lane_shift` (m), `/path_follower/steering` (rad),
`/path_follower/turn_ahead` (rad of heading change ahead), `/path_follower/path_error` (m, rear axle from the
path as the car itself sees it, + = left), `/path_follower/steering_effective` (rad, the angle the wheels
actually achieve: atan(L x yaw rate / speed)). In turns the node logs both once a second:
`turn: steer cmd +0.38 rad, achieved +0.29 rad (75%), path error +1.8 cm`.

### behaviour_planner

Each behaviour looks at the detections, the path ahead and the car's state, and may request a state, a
speed factor and whether the lane correction may be used. The highest-priority request names the state;
the lowest speed factor wins; lane correction is used only if every request allows it. With no requests the
state is `CRUISE`.

| Behaviour | States |
| --- | --- |
| Perception watchdog | `PERCEPTION_LOST` (detector silent: stop) |
| Mission stop | `MISSION_STOP` |
| Obstacle | `OBSTACLE_FOLLOW`, `OBSTACLE_STOP` |
| Traffic light | `RED_LIGHT_APPROACH`, `RED_LIGHT_STOP`, `RED_LIGHT_LOST` (needs red or yellow for 0.3 s continuously, so a one-frame false detection does not stop the car) |
| Stop sign | `STOP_SIGN_APPROACH`, `STOP_SIGN_STOPPING`, `STOP_SIGN_HOLD` |
| Yield | `YIELD`, `YIELD_WAIT` |
| Intersection | `INTERSECTION` (slows down where the path turns sharply) |

Example: the car nears a red light while its route turns ahead. The state comes from the traffic light
(highest priority), and the lowest speed factor and the stricter lane rule are used:

```mermaid
flowchart LR
    IN["Detections, route ahead,<br/>speed, 20 times a second"] --> L["Traffic light, priority 70<br/>speed x 0.5, lane correction allowed"]
    IN --> I["Intersection, priority 20<br/>speed x 0.75, lane correction off"]
    IN --> O["Other behaviours:<br/>no request"]
    L --> A["Arbiter"]
    I --> A
    O -.-> A
    A --> D["state RED_LIGHT_APPROACH<br/>speed_factor 0.5<br/>lane_correction false"]
```

Priorities, highest first: perception watchdog 100, mission stop 90, obstacle stop 80, traffic light 70,
stop sign 60, yield 50, obstacle follow 40, intersection 20.

The traffic light and stop sign behaviours remember where they are in the manoeuvre. After each one, a
cooldown keeps the car from stopping again for the same sign or light.

**Traffic light**

```mermaid
stateDiagram-v2
    state "Idle" as Idle
    state "RED_LIGHT_APPROACH<br/>half speed" as Approach
    state "RED_LIGHT_STOP<br/>stopped" as Stopped
    state "Cooldown 3 s<br/>lights ignored" as Cooldown
    [*] --> Idle
    Idle --> Approach: red or yellow for 0.3 s, within 1.5 m
    Idle --> Stopped: same, already within 0.9 m
    Approach --> Idle: green, or light lost for 3 s
    Approach --> Stopped: within 0.9 m
    Stopped --> Cooldown: green for 0.2 s, or light lost for 3 s
    Cooldown --> Idle
```

Yellow closer than 0.6 m does not count as a reason to stop.

**Stop sign**

```mermaid
stateDiagram-v2
    state "Idle" as Idle
    state "STOP_SIGN_APPROACH<br/>half speed" as Approach
    state "STOP_SIGN_STOPPING<br/>braking" as Stopping
    state "STOP_SIGN_HOLD<br/>stopped for 3 s" as Hold
    state "Cooldown 4 s<br/>stop signs ignored" as Cooldown
    [*] --> Idle
    Idle --> Approach: stop sign within 1.2 m
    Approach --> Stopping: within 0.55 m, or lost from view within 0.80 m
    Approach --> Idle: lost from view farther away
    Stopping --> Hold: speed near 0, or 2 s passed
    Hold --> Cooldown: 3 s passed
    Cooldown --> Idle
```

Parameters are in `config/behaviour_planner.yaml`.

### trip_planner

Controls the high-level behaviour when several stops are needed. It has two super states:

- **Moving to taxi/starting zone:** drives from the start node (`start_node`, default 0) to the taxi
  location, once, when the node starts.
- **Performing trip:** sends each leg of the trip to the path follower and returns to the start zone
  before accepting a new trip.

```mermaid
stateDiagram-v2
    state "Wait 3 s at the start node<br/>magenta" as Start
    state "Drive to the taxi hub<br/>green" as First
    state "Wait at the hub for a ride<br/>magenta" as Hub
    state "Drive the next leg<br/>green" as Leg
    state "Stopped 3 s at the end of the leg<br/>pick-up blue, drop-off orange, hub magenta" as Stop
    [*] --> Start
    Start --> First
    First --> Hub: route finished
    Hub --> Leg: trip_nodes set
    Leg --> Stop: route finished
    Stop --> Leg: more legs
    Stop --> Hub: back at the hub
```

A ride has three legs for two nodes: hub to pick-up, pick-up to drop-off, drop-off to hub. A stop between
pick-up and drop-off shows red.

Rides are driven at `ride_speed` (default 0.5 m/s; it was a fixed 1.0 m/s), sent to the path follower when a
ride starts. The first drive to the taxi hub uses the path follower's `desired_speed` (also 0.5 m/s).
Request a ride once the car waits at the hub (magenta LEDs):
`ros2 param set /trip_planner trip_nodes "[pick_up, drop_off]"`.

Place the car with its rear axle on `start_node` (or reset SLAM there) before a trip.

### Lane detector

The lane detector warps the lane camera image into a metric bird's-eye view of the ground ahead.
It then:
1. colour corrects each camera (gray-world white balance) and thresholds the yellow center line and the
   white road edge in HSV;
2. tracks each line with sliding windows;
3. fits each line with a quadratic;
4. combines the two into a lane center line, or uses one line plus the lane width when only one is
   seen.

```mermaid
flowchart TB
    CSI["CSI image"] --> W1["Undistort and warp<br/>to the ground plane"]
    RS["RealSense image"] --> W2["Warp to the<br/>ground plane"]
    W1 --> C1["Colour correct"]
    W2 --> C2["Colour correct"]
    C1 --> BEV["One bird's-eye view:<br/>CSI near, RealSense far"]
    C2 --> BEV
    BEV --> Y["Yellow mask<br/>centre line"]
    BEV --> WH["White mask<br/>inner road edge"]
    Y --> FY["Sliding windows,<br/>quadratic fit"]
    WH --> FW["Sliding windows,<br/>quadratic fit"]
    FY --> PAIR{"Which lines<br/>were found?"}
    FW --> PAIR
    PAIR -->|"both, about one<br/>lane apart"| MID["Average of the two"]
    PAIR -->|"both, wrong width"| BEST["Keep the line seen<br/>in more windows"]
    PAIR -->|"one"| HALF["That line, moved<br/>half a lane width"]
    BEST --> HALF
    PAIR -->|"none"| NONE["valid = false"]
    MID --> SMOOTH["Smooth with the<br/>last frame"]
    HALF --> SMOOTH
    SMOOTH --> OUT["/lane_estimate"]
    NONE --> OUT
```

- **Lane camera.** The front CSI camera by default on the physical car (`lane_camera:=csi`), the
  RealSense on the virtual one. The CSI camera's wide-angle lens is undistorted in the same step as the
  warp. Its intrinsics come from the *Image Interpretation* skills activity lab guide, at 820x410:
  - fx 495.84, fy 454.60, cx 408.03, cy 181.21
  - distortion [-0.57513, 0.37175, -0.00489, -0.00277, -0.11136]
- **Road edge.** `white_line_mode: edge` (default) uses the boundary where the black road meets white
  (a white area or the inner edge of a white stripe). `band` uses the middle of a painted stripe.
- **Far camera (new).** With the CSI lane camera, the RealSense image is stitched into the bird's-eye
  view, which then reaches `far_x_max` (1.30 m with the current calibration) instead of the CSI camera's
  0.9 m. Each pixel of the view comes from the camera that sees that ground in more detail: in practice
  the CSI camera up to about 0.6 m and the RealSense beyond. The longer view shows a curve before the car
  reaches it and gives the fit more of each line. The RealSense homography comes from
  `config/lane_homography_realsense.yaml` (`lane_calibrator -p camera:=realsense`), else from the
  RealSense homography in `platform_physical.yaml`. Off with `far_camera:=false`; images older than
  `far_max_age` (0.25 s) are not used. In `/lane_detector/debug_image` a cyan line marks where the
  RealSense part starts and the text starts with `NEAR+FAR`.
- **Colour correction (new).** The CSI image has a magenta cast that turns the yellow paint orange and the
  white mat pink. `colour_correction: gray_world` (default) scales each camera's colour channels so the
  ground averages grey; the gains adapt slowly and ignore paint and clipped pixels. On images from the car
  this moved the yellow line from hue 9-16 to 20-38 and made the white road edge solid where it was
  patchy. One yellow range then fits both cameras: `[15, 60, 90]` to `[42, 255, 255]`. With
  `colour_correction: none` the old per-camera ranges apply (CSI `[5, 65, 120]` to `[30, 255, 255]`).
  `/lane_detector/debug_image` shows the corrected colours.
- **Search window.** `bev_x_min` and `bev_x_max` (m ahead of the rear axle) come from the calibration:
  from the nearest ground the camera sees to where one image row covers 1 cm of floor.

The traffic detectors always use the RealSense: they need its depth for distances.

### vision_debug

One image on `/vision/debug_image` with:

- **The lane camera image,** undistorted. The lane is drawn on it: green = lane center, thin yellow and
  white = lane edges (center +/- half the lane width), red = the car's center line.
- **The traffic detector's debug image** (RealSense, boxes around signs and lights) in the top-right
  corner.
- **The path the car is following,** in magenta with a dot every 10 cm, drawn where the car's pose (SLAM
  plus the position correction) says it is. When the pose is right it sits on the green lane centre; a gap
  between them is the pose error, before the car drifts.
- **A panel:**

  | Line | Shows |
  | --- | --- |
  | `LANE` | offset, heading, confidence, which lines were seen (`YW`), measured width |
  | `CORRECTION` | whether the path follower uses the camera, its shift, and the steering command (`steer`) |
  | `POSITION` | the learned position offset and its uncertainty |
  | `BEHAVIOUR` | state, speed factor, reason |
  | `DETECTIONS` | label, distance, confidence |

It reads the homography and camera settings from the lane detector, and draws only while someone
watches:

```bash
ros2 run rqt_image_view rqt_image_view /vision/debug_image
```

### pose_debug

One image on `/pose/debug_image` that shows where a pose source says the car is, and whether that pose is steady.
It works with any localization, with or without the rest of this package. Start it next to whatever you are
running, and open the image in another terminal:

```bash
ros2 run qcar2_autonomy pose_debug
ros2 run rqt_image_view rqt_image_view /pose/debug_image
```

The autonomy launch files start it already, set up for `/slam/pose` on the road map (`use_pose_debug:=false` turns
it off).

**Pose sources**

| Activity | `pose_topic` |
| --- | --- |
| LiDAR SLAM (`qcar2_slam_stream_launch.py`, autonomy) | `/slam/pose` (default) |
| Scan matching (`qcar2_scan_match_launch.py`) | `/pose_estimate` |
| EKF (`ekf_fusor`) | `/ekf_pose_estimate` or `/ekf_odom` |
| Cartographer, Nav2 | `tf` (the transform from `map_frame` to `base_frame`, default `map` to `base_link`) |
| Your own node | any `PoseStamped`, `PoseWithCovarianceStamped` or `Odometry` topic |

Set it at start, or switch while it runs. The message type is found from the topic. While there is no pose, the
image lists the pose topics it can see.

```bash
ros2 run qcar2_autonomy pose_debug --ros-args -p pose_topic:=tf -p path_topic:=/plan
ros2 param set /pose_debug pose_topic /ekf_pose_estimate
```

**Views**

- `map: grid` (default) is a metric grid that grows with the drive and shows everywhere the car has been. Use it
  for any pose that is not in road map coordinates.
- `map: sdcs` is the SDCS road map with its node numbers. Use it when the pose is in road map coordinates
  (`/slam/pose` with a `start_node`). It adds the path follower's route when that node runs.

```bash
ros2 param set /pose_debug map sdcs
```

![Pose debug image with the grid view and a simulated 20 Hz odometry source](docs/images/pose_debug_grid.png)

![Pose debug image with the road map view, a route and simulated poses with 8 mm of noise and one 8 cm jump](docs/images/pose_debug_sdcs.png)

Both examples use simulated poses; the second has 8 mm of noise and one 8 cm jump.

- **Overview (left):** the last 10 s of poses (cyan), the car (orange) and the path or route (magenta).
- **Close-up (top right):** one cyan dot per pose. A steady pose gives an even line of dots; a jittering one
  scatters. The view stays still while the car moves through it and re-centres when the car nears the edge.
- **Jitter graph:** how far each pose is from the smoothed track, sideways and along the car.
- **Numbers:**

  | Line | Shows |
  | --- | --- |
  | `SOURCE` | the pose source, poses per second, and how many of those are new values |
  | `POSE` | position, heading, and the speed and turn rate the poses add up to |
  | `JITTER` | rms and peak over the last 3 s: sideways, along the car, heading. Green up to 1 cm peak, yellow up to 3 cm, red above. Needs at least 5 poses a second. |
  | `jumps` | poses more than 5 cm from where the car's motion puts them. A red cross marks each recent one. |
  | `PATH` or `ROUTE` | metres to go on `path_topic`, or on the path follower's route |
  | `OFFSET`, `BEHAVIOUR` | in the autonomy example: camera position correction and behaviour state |

How to read it:

- **Start with the car parked.** Any scatter then is noise in the pose itself.
- **Scatter along the car but not sideways,** with far fewer new values than poses per second, means the
  localization updates in steps, and the same pose is sent several times between them.
- **Drift is not jitter.** A pose that slides away slowly, or sits a few centimetres off all the time, gives low
  numbers here. In the autonomy example, check that on `/vision/debug_image`, where the path should sit on the
  lane.
- **In the autonomy example the car can sit beside the cyan dots.** The dots are the pose as published. The car is
  drawn at the pose the controller uses, which includes the camera position correction.

The node only listens and draws only while someone watches. Other parameters, all of which can be changed live except
`rate`: `rate` (5 Hz), `trail_seconds` (10.0), `zoom_width` (1.2 m), `graph_range` (0.03 m) and `jump_threshold`
(0.05 m).

### Launch files

`qcar2_autonomy_launch.py` starts the whole stack. The shortcut files fix the platform and perception
mode:

| Launch file | Platform | Perception |
| --- | --- | --- |
| `physical_classical_launch.py` | physical | classical (`traffic_system_detector`) |
| `physical_yolo_launch.py` | physical | YOLO |
| `virtual_classical_launch.py` | virtual | classical |

Arguments (all also work on the shortcut files):

| Argument | Values (default) | Meaning |
| --- | --- | --- |
| `platform` | `physical`, `virtual` (`physical`) | Which car |
| `perception` | `yolo`, `classical` (`yolo`) | Which detector feeds `/detections` |
| `start_node` | node number (`0`) | SDCS node the car starts on: SLAM start pose and the trip planner's first node (must be 0 or more unless `start_pose` is given) |
| `start_pose` | `'x,y,theta'` (empty) | SLAM only: explicit start pose |
| `lane_camera` | `auto`, `csi`, `realsense` (`auto`) | Lane detector camera; `auto`: CSI on physical, RealSense on virtual |
| `far_camera` | (`true`) | With the CSI lane camera, stitch the RealSense into the bird's-eye view for a longer view |
| `bringup` | `true`, `false` (`true`) | Also start the hardware, sensor and SLAM nodes (`qcar2_slam_stream_launch.py`) |
| `use_lane_detector` | (`true`) | Camera lane detector |
| `use_vision_debug` | (`true`) | `/vision/debug_image` |
| `use_pose_debug` | (`true`) | `/pose/debug_image` |
| `use_behaviour_planner` | (`true`) | `false`: the detector's `/motion_enable` stops the car (old behaviour) |
| `use_trip_planner` | (`true`) | `false`: start routes yourself with `ros2 param set` |
| `start_delay` | seconds (`5.0`) | Wait before the trip planner starts driving |
| `path_scale` | `config` or a number (`config`) | Waypoint scale, 0.5 to 1.5; `config` uses `platform_<platform>.yaml` (1.0). Also live. See [Road map scale](#road-map-scale). |
| `steering_controller` | `config`, `stanley`, `pure_pursuit` (`config`) | Path follower steering law; `config` uses `platform_<platform>.yaml` (Stanley on the physical car) |
| `obstacle_avoidance` | `config`, `true`, `false` (`config`) | LiDAR obstacle avoidance in the path follower; `config` uses `platform_<platform>.yaml` (off). Also live. See [Obstacle avoidance](#obstacle-avoidance). |

Parameter files, later ones override earlier ones:

1. `config/lane_detector.yaml`, `config/behaviour_planner.yaml` (common)
2. `config/perception_<perception>.yaml` (detector settings)
3. `config/platform_<platform>.yaml` (per car: road map scale, steering, RealSense homography, focal length)
4. `config/lane_homography_<camera>.yaml` (lane calibrator output: homography, lane width, search window;
   read by the launch and given to the lane detector only)

`autonomy_planner_launch.py` is the original launch (trip planner, path follower and traffic system
detector). It needs `qcar2_slam_stream_launch.py` running first, with the same `start_node`.

## Running examples

Before running anything, source ROS 2 Humble and the workspace in each new terminal:

```bash
source /opt/ros/humble/setup.bash
cd ~/ros2 && source install/setup.bash
```

Run one node per terminal:

```bash
ros2 run <package name> <node name>
ros2 run qcar2_nodes lidar
```

Launch files combine nodes into an application:

```bash
ros2 launch <package name> <launch file>
ros2 launch qcar2_nodes qcar2_manual_drive_launch.py
```

## Self-driving on the physical QCar 2

1. **Place the car** with its rear axle on an SDCS road map node (node 0 here), facing along the road.
2. **Launch** the stack without the trip planner, so you start routes yourself:

   ```bash
   ros2 launch qcar2_autonomy physical_classical_launch.py start_node:=0 use_trip_planner:=false
   ```

   Check the output for:
   - `Connected to the SLAM model`
   - `Lane camera csi (/camera/csi_image), calibration: from config/lane_homography_csi.yaml`
   - no `process has died` lines

3. **Open the debug image** in a second terminal:

   ```bash
   ros2 run rqt_image_view rqt_image_view /vision/debug_image
   ```

4. **Set a route and start driving,** from another terminal. The first node must be the node the car is on.

   ```bash
   ros2 param set /path_follower node_values "[0,10]"
   ros2 param set /path_follower desired_speed "[0.3]"     # optional; default 0.5 m/s
   ros2 param set /path_follower start_path "[true]"
   ```

5. **Stop:**

   ```bash
   ros2 param set /path_follower start_path "[false]"
   ```

   Always stop the car this way before pressing Ctrl+C on the launch. The hardware node has no command
   timeout, so the car can keep moving if the launch dies while it drives.

6. **For the next run,** put the car back on a node and reset SLAM instead of relaunching (see
   [Reset](#lidar-slam-localization)).

To compare with and without the camera:

```bash
ros2 param set /path_follower lane_correction_enable false
ros2 param set /path_follower lane_correction_enable true
```

With the trip planner (`use_trip_planner:=true`, the default), the car drives to the taxi zone and performs
trips by itself after `start_delay` seconds.

## Lane camera calibration

The lane detector needs a ground homography for its camera: from undistorted image pixels to ground metres
in `base_link`. The automatic mode needs no tape marks.

1. **Park the car** straight, in the middle of a **straight** lane. The calibration works out the camera's
   pitch and yaw from where the two lines meet, which is wrong on a curve.
2. **Start the front CSI camera** (no other node may use it):

   ```bash
   ros2 run qcar2_nodes csi --ros-args -p camera_num:=2
   ```

3. **Run the calibrator,** with the lane width measured on your mat, from the middle of the yellow line to
   the black/white road edge:

   ```bash
   ros2 run qcar2_autonomy lane_calibrator --ros-args -p lane_width:=0.27 -p roi_top:=0.55
   ```

   Only rows below the magenta line are used. Move it with `roi_top` so it is below the horizon. The
   fitted lines are drawn in red, with the points behind them (yellow = center line, cyan = road edge).
   Needs a display: run it on the car's desktop or over `ssh -X`.

4. **Press `c`** when both red lines sit on the lane. The calibrator prints the camera pitch, yaw and
   height, and the visible ground range, and opens a bird's-eye preview: the lane lines should be straight,
   parallel and one lane width apart.
5. **Press `s`.** It saves `~/ros2/src/qcar2_autonomy/config/lane_homography_csi.yaml` with the camera, the
   homography, the lane width and the search window, and prints the full path.
6. **Rebuild** `qcar2_autonomy`. The launch then logs
   `calibration: from config/lane_homography_csi.yaml`.

Options:
- `camera_x`: the lens position from the rear axle; default 0.32 m for the CSI camera.
- `camera:=realsense`: calibrate the RealSense instead.
- `mode:=points`: calibrate with measured tape marks instead.

Without a CSI calibration file the lane detector gets no homography, and the lane correction stays off. It
does not use the RealSense homography, which would be wrong for the CSI camera. A calibration file without
a `camera:` entry is treated as a RealSense calibration.

Check it with the car in a straight lane: the debug image should show `lines YW`, an offset within a
centimetre or two, a heading near 0 deg and a width near the measured lane width. Push the car 3 cm to the
left: the offset should read about +3 cm.

## Tuning

All of these can be changed while the stack runs with `ros2 param set`, and set permanently in
`config/platform_physical.yaml`.

### Steering

| Parameter (`/path_follower`) | Default | Effect |
| --- | --- | --- |
| `steering_controller` | `stanley` | `stanley` or `pure_pursuit`; can be switched while driving |
| `stanley_gain` | 3.0 | Cross-track gain k. Raise (4 to 5) if the car still runs wide; lower (2) if it weaves on straights. |
| `stanley_softening` | 0.3 m/s | Added to the speed in `atan(k e / (k_s + v))`; keeps the correction gentle at low speed |
| `stanley_curvature_ff` | 0.0 | Curvature feedforward. Leave at 0: the front-axle heading error already contains the turn, and 1 makes the car cut corners by about 10 cm in simulation. |
| `stanley_ff_preview` | 0.15 m | Length of path ahead of the front axle the feedforward curvature is averaged over |
| `stanley_ff_lead_time` | 0.0 s | Reads the feedforward curvature `speed x lead` further ahead, so the wheels are already turning when a curve arrives. Only acts with `stanley_curvature_ff` above 0. In simulation with a 0.16 s servo, 0.1 s of dead time and a pose 0.1 s late, Stanley alone ran 2 cm inside the curves and never outside; with feedforward it cut inside by 6 to 9 cm. |
| `stanley_lane_preview` | 0.60 m | Where ahead of the rear axle the camera lane is compared with the path |
| `max_steering_angle` | 0.6 rad | Steering limit (where Quanser's QCar drivers clip the command) |
| `steering_yaw_damping` | 0.087 | Damps the difference between the measured yaw rate and the one the path (Stanley) or the steering (pure pursuit) asks for. Raise if the car weaves; lower if it is sluggish. |
| `steering_gain` | 1.2 | Pure pursuit only: multiplies the pure pursuit angle |
| `lookahead_min`, `lookahead_gain`, `lookahead_max` | 0.512 m, 0.5, 0.75 m | Pure pursuit only: lookahead = clip(gain x speed, min, max) |

In simulation (kinematic bicycle, steering lag 0.1 s, SLAM pose at 15 Hz with 80 ms delay), with wheels that
turn only 75% of the command, Stanley stays within about 1 cm of the path in the SDCS turns at 0.3 to 0.6 m/s,
where pure pursuit runs 4 to 5 cm wide.

The debug image's `CORRECTION` line shows the command as `steer`. At +/-0.60 the steering is at its limit,
and no controller can turn tighter: slow down with `desired_speed`. If the car runs wide while `steer` is
well below the limit, the pose is the likely cause (wrong start node, SLAM drift): check `/slam/pose` against
a node the car is stopped on.

### Road map scale

`path_scale` multiplies the x and y of every waypoint about the SDCS map origin, for a mat whose size
differs from `hal`'s `SDCSRoadMap`. Only the waypoints sent to the controller are scaled: the SLAM pose and
the start pose are not. It can be changed while driving; the current route is rescaled at once and the car
keeps its progress along it:

```bash
ros2 param set /path_follower path_scale 0.98
```

Write it as a decimal (`1.0`, not `1`): ROS refuses an integer for a decimal parameter. Values outside 0.5 to
1.5 are refused. It can also be set at launch (`path_scale:=0.98`) or in `config/platform_physical.yaml`.

Because the scale is about the map origin, it also moves where the route starts: a node 3 m from the origin
moves 6 cm at 0.98, while the car (placed on the unscaled node) stays put. The controller then steers onto the
scaled path over the first metre or so.

### Position correction

The SLAM pose is placed on the map from the start pose, so a start placement that is 10 cm off along the road
shifts every pose by 10 cm, and after a turn that becomes a sideways error that no controller can fix. The
position correction measures that error with the camera and adds a learned offset to the pose.

![The camera lane centre and the path the map predicts, compared 0.6 m ahead of the rear axle](docs/images/position_correction.svg)

- **What it measures:** across the road only. A vertical road teaches dx, a horizontal one dy, so a start
  error along the first road is learned only after the first turn: the first turn after a start can still
  run wide; later turns are right. The offset is kept across routes and cleared when SLAM is reset (the pose
  stream pauses).
- **When it trusts the camera:** straight road ahead (1.2 m), both lines seen, confidence 0.6 or more, lane
  width within 3 cm of 27 cm, lane and path directions within 5 deg, the car moving, the error under 25 cm,
  and all of that consistently for 0.5 s. A neighbour lane seen by mistake (27 cm off) is rejected.
- **How fast it acts:** the offset applied to the pose changes by at most 10 cm/s, so a correction never jerks
  the steering.
- **Log:** `position correction: offset dx ... dy ... cm (+/- ...), camera vs map ... cm` once a second while
  it learns. Topic `/path_follower/pose_offset` (x, y, z = uncertainty; z = -1 when off).

```bash
ros2 param set /path_follower pose_correction_enable false
ros2 param set /path_follower pose_correction_enable true
```

Switching it changes nothing else and clears the offset. Every setting is a `pose_correction_*` parameter
(for example `pose_correction_max_rate`, `pose_correction_max_residual`); defaults are in
`autonomy/pose_correction.py`.

If you always start from the same spot, the offset printed after a run can go into the start pose
(`start_pose` = start node pose + offset), so the first turn is right too.

In simulation with a 15 cm start error, the offset converged to within 0.5 cm of the true error on the first
straight across it, and the car then ran within about 1 cm of the lane centre. A false 12 cm camera shift
held for 3 s moved the car by at most that and was forgotten afterwards.

### Obstacle avoidance

The path follower can drive around an object in its lane, using the LiDAR. It is off by default:

```bash
ros2 launch qcar2_autonomy physical_classical_launch.py start_node:=11 obstacle_avoidance:=true
ros2 param set /path_follower obstacle_avoidance_enable true     # or live
```

**How it works** (`autonomy/obstacle_avoidance.py`). Every scan, the LiDAR points are placed on the route:
distance along it and sideways from it. Three or more points within 10 cm of each other in the car's own
lane (13 cm either side of the route), up to 2 m ahead of the front axle, are an obstacle. If the
neighbouring lane is free beside it (no points where the car's body plus 6 cm would be), the route the
controller tracks is shifted by `obstacle_pass_offset` (0.27 m, one SDCS lane, to the left) over a 1 m
cosine ramp. It is fully in the other lane 0.15 m before the obstacle, stays there until 0.40 m past it
(longer if the obstacle turns out longer), and ramps back. The shift is tied to the road, not the car, so it
works on straights and in curves, with either controller. The car drives at `obstacle_speed_factor` (0.6) while
an obstacle is ahead.

![Obstacle pass drawn to scale: 1 m ramp out, 0.15 m before the obstacle, 0.40 m after it, 1 m ramp back](docs/images/obstacle_pass.svg)

The state on `/path_follower/avoidance`:

```mermaid
stateDiagram-v2
    state "CLEAR<br/>full speed" as Clear
    state "APPROACH<br/>speed x 0.6" as Approach
    state "PASSING<br/>speed x 0.6, route shifted" as Passing
    state "BLOCKED<br/>slows down and waits" as Blocked
    [*] --> Clear
    Clear --> Approach: obstacle within 2 m, passing lane free
    Approach --> Passing: time to start the lane change
    Clear --> Blocked: passing lane not free, or too close to pull out
    Approach --> Blocked: passing lane no longer free
    Blocked --> Passing: passing lane free, with room for the lane change
    Passing --> Blocked: something enters the passing lane
    Passing --> Clear: back in its own lane
    Blocked --> Clear: obstacle removed
```

From any state, an object within 0.20 m of the bumper gives `EMERGENCY` (stop at once) until it is gone. An
obstacle that first appears close, with 0.7 to 1.3 m of route left for the lane change, goes from `CLEAR` to
`PASSING` directly.

While passing, the camera lane correction and the position correction are paused (the camera sees the other
lane), and the behaviour planner's camera obstacle stop stands down (`obstacle.ignore_while_avoiding`), since
the object being passed is still in view. The LiDAR keeps checking the passing lane.

**When it does not pass:**

| Situation | What the car does |
| --- | --- |
| Passing lane not free (an object in it, or the obstacle reaches into it) | Slows and stops about 1.15 m before the obstacle, where a lane change still fits, and passes as soon as the lane is free (state `BLOCKED`) |
| Obstacle first seen closer than 0.85 m (front axle) | Stops and waits; it cannot pull out in the room left. Remove the object or move the car back. |
| Something enters the passing lane during the pass | Stops until it leaves, then continues |
| Anything within 0.20 m of the front bumper on the route being driven | Stops at once (state `EMERGENCY`) |

Only static obstacles are assumed: a slow car ahead is passed like a parked one when the other lane is free.
The SDCS roads have one lane each way, so passing on the left means driving in the oncoming lane: keep
`obstacle_pass_side` at `left`. `right` or `auto` (left, else right) only make sense where there is road on
the right.

| Parameter (`/path_follower`) | Default | Effect |
| --- | --- | --- |
| `obstacle_avoidance_enable` | false | Use it |
| `obstacle_pass_side` | left | `left`, `right` or `auto` |
| `obstacle_pass_offset` | 0.27 m | How far over to pass (one SDCS lane) |
| `obstacle_detect_distance` | 2.0 m | How far ahead of the front axle to look |
| `obstacle_corridor_half_width` | 0.13 m | Half width of the car's own lane: objects inside it are obstacles |
| `obstacle_side_clearance` | 0.06 m | Room kept between the body and the obstacle |
| `obstacle_ramp_length` | 1.0 m | Length of the lane change. The steering limit needs about 0.85 m for 0.27 m. |
| `obstacle_min_ramp_length` | 0.7 m | Shortest lane change when the obstacle is already close |
| `obstacle_margin_before`, `obstacle_margin_after` | 0.15 m, 0.40 m | Fully over before the obstacle, and how long to stay over after it |
| `obstacle_emergency_gap` | 0.20 m | Stop at once when something is this close to the bumper |
| `obstacle_speed_factor` | 0.6 | Speed while an obstacle is ahead or being passed |
| `obstacle_min_points` | 3 | LiDAR points needed for an obstacle |
| `obstacle_lidar_x`, `obstacle_lidar_yaw` | 0.115 m, -pi | LiDAR mounting, as in `slam_stream_bridge` |

Topics: `/path_follower/avoidance` (`STATE: reason`, state `CLEAR`, `APPROACH`, `PASSING`, `BLOCKED` or
`EMERGENCY`) and `/path_follower/avoid_offset` (m the route is shifted at the front axle). State changes are
logged: `avoidance: CLEAR -> PASSING (passing on the left, obstacle 1.12 m ahead)`. The debug image shows the
state and reason on its `AVOID:` line, and the magenta path is the shifted route. The scan is processed on the
path follower's thread (every 2nd beam, out to 2.6 m); if it takes over 15 ms the follower logs a warning,
and the debug image says `path late` when the follower's loop falls behind.

In simulation (kinematic car, servo 0.16 s, wheels at 85 % of the command, Stanley, LiDAR ray-cast at 15 Hz with
1 cm noise), a 15 cm box was passed with 9 cm between body and box on straights (0.4 and 0.7 m/s) and 5 to 9 cm
in the 0.89 m curves, and the car was back within 1 to 2 cm of its lane afterwards.

### Lane correction

| Parameter (`/path_follower`) | Default | Effect |
| --- | --- | --- |
| `lane_correction_enable` | true (physical) | Use the camera |
| `lane_correction_gain` | 0.8 | Weight on the camera at full confidence. Lower if the car weaves. |
| `lane_max_disagreement` | 0.15 m | Ignore the camera when it disagrees with the map by more |
| `lane_max_shift` | 0.10 m | Largest sideways shift of the target point |
| `lane_min_confidence` | 0.4 | Ignore weaker estimates |
| `lane_max_path_turn` | 0.35 rad | Ignore the camera when the path turns more than this ahead (intersections) |

Lane detector thresholds (`/lane_detector`) can be tuned live too, for example
`ros2 param set /lane_detector yellow_hsv_low "[15, 60, 90]"` (colour-corrected image) or
`ros2 param set /lane_detector colour_correction none`.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `Package not found` | The terminal is not sourced: `source ~/ros2/install/setup.bash` |
| `Waiting for the SLAM model ... -816` (connection refused) | The model is not running yet; the bridge keeps retrying. Check the `quarc_run` lines in the launch output. |
| `Unable to download model` | A copy of the model was still running. The launch now stops it first; by hand: `quarc_run -q -Q -t tcpip://localhost:17000 LiDAR_SLAM_stream.rt-linux_qcar2` |
| Pose wrong from the start | The car is not on `start_node`, or not facing along the road; or an old model kept its start pose. Reset SLAM on the node. |
| `LANE: no homography` | No `config/lane_homography_<camera>.yaml` for the lane camera, or not rebuilt after adding it |
| `yellow line not found` in the calibrator | Yellow outside the HSV range (lighting, camera colour cast). Tune `yellow_hsv_low`/`yellow_hsv_high`. |
| Nodes die with `Sequence should be of same type` | A parameter list mixes integers and floats (`1` and `1.0`). The launch now converts calibration files; write `1.0` in your own YAML files. |
| The car stops at a corner with `RED_LIGHT_STOP` | A false traffic light. Check the detector inset in the debug image; raise `confirm_time` in `behaviour_planner.yaml` or tune the light thresholds in `perception_classical.yaml`. |
| The car will not move | Check the path follower log: no route started, no fresh pose, no behaviour command, or another node publishing `/cmd_vel_nav` |
| The car runs wide in turns | Read the `turn:` log lines. `achieved` well below `steer cmd`: the wheels turn less than commanded (check the steering linkage and servo, or `steer_bias`). Small `path error` while the car is physically outside the road: the pose or the map is wrong (start node placement, `path_scale`, SLAM). `steer cmd` at 0.60: at the steering limit, slow down. With Stanley the front axle follows the path, so the rear axle sits about L^2/(2r) inside a curve: about 5 cm on the inner lane (r 0.62 m) and 4 cm on the outer lane (r 0.89 m). |
| The car follows the road on the first straight but sits to one side after a turn | A start placement error along the road. Place the rear axle (not the middle of the car) on the start node; check `/slam/pose` reads the node pose after a reset. |
| `PERCEPTION_LOST: no detections received yet` with YOLO, and no `/detections` topic | First start: `yolo_detector` builds its TensorRT engine (log lines from `[TRT]`, 10 to 20 minutes on the Jetson with the stack running; the GPU shows busy in `tegrastats`). The car moves by itself when it finishes if a route is active. Later starts reuse the engine. To build it alone: `ros2 run qcar2_autonomy yolo_detector`. |
| `AVOID: BLOCKED` on the debug image | An object on the route ahead and no room to pass (passing lane not free, or too close). Often a box placed where the route turns. The reason is on the same line and in the `avoidance:` log lines. |
| `path late (> 0.5 s)` on the debug image, or `obstacle avoidance: scan took N ms` | The path follower's loop is falling behind (CPU load). Check `top`; the YOLO engine build is a common cause. |
| `... m from the path: is the pose right` | The front axle is more than 0.5 m off the path: wrong `start_node`, or SLAM lost; stop and reset SLAM on a node |

## What changed

Compared with the original *ROS 2 QCar2* guide:

**Localization**
- New `slam_stream_bridge` node and `qcar2_slam_stream_launch.py`: LiDAR SLAM through the
  `LiDAR_SLAM_stream` model. The autonomy example uses it only, on both cars (Cartographer, the TF pose
  lookup and the road map offsets are gone from it); the virtual car needs the model built for Ubuntu
  x86_64. The virtual car runs the classical detector only (`virtual_yolo_launch.py` was removed).
- Start pose from `start_node` / `start_pose`, so poses are in SDCS road map coordinates.
- The rear axle is the point placed on the start node (`start_point_x` 0; it was base_link, 12.8 cm
  ahead). This removed most of the sideways error after turns.
- Reset through the model's enable input (value 1005): `reset` parameter and `~/reset` service; the
  start node can be changed at runtime.
- The launch stops a leftover model before deploying and stops the model reliably on Ctrl+C.

**Perception**
- One `Detections` message from both detectors; the classical detector also detects traffic lights and
  their colour.
- New `lane_detector`, `lane_calibrator` and `vision_debug` nodes, and `LaneEstimate` message.
- Lane detector colour correction (white balance) and a longer bird's-eye view with the RealSense
  stitched in beyond the CSI camera's range (`far_camera`).
- Lane centering with the front CSI camera, undistorted with the lab guide intrinsics; per-camera yellow
  thresholds; road-edge (black/white boundary) detection.

**Planning and control**
- New `behaviour_planner` and `BehaviourCommand` message; traffic lights need 0.3 s of continuous red or
  yellow.
- Path follower:
  - Stanley controller by default (`steering_controller`), pure pursuit still selectable;
  - no EKF in the path follower: the pose from the localization is used as is;
  - camera position correction of the SLAM pose (`pose_correction_enable`), and the path ahead drawn on the
    debug image;
  - `path_scale` scales the waypoints only, can be changed live and rescales the current route, and is 1.0 on
    both cars (the virtual car used 0.975);
  - reads `/slam/pose` directly;
  - uses the camera lane correction;
  - LiDAR obstacle avoidance: passes objects in the lane when the other lane is free, otherwise stops
    (`obstacle_avoidance`, off by default);
  - has steering gain, limit, yaw-rate-error damping and lookahead parameters;
  - holds the car stopped without a route, a fresh pose or a behaviour command, or when another node
    publishes `/cmd_vel_nav`;
  - default speed 0.5 m/s (`desired_speed`, was 0.4).
- Behaviour planner: the camera obstacle stop stands down while the path follower passes an obstacle.
- Trip planner: `start_node` parameter instead of a fixed start at node 0; rides at `ride_speed` (0.5 m/s)
  instead of a fixed 1.0 m/s.
- Debug image: `AVOID:` line with the obstacle avoidance state, and a note when the path arrives late.
- New `pose_debug` node: car, track and pose jitter for any pose source on `/pose/debug_image`, with the road map
  and the route in the autonomy example (`use_pose_debug`).

**Launch and configuration**
- `qcar2_autonomy_launch.py` with modes, and the three shortcut launch files.
- Configuration split into common, perception and platform files, plus the calibration file.
- `qcar2_launch.py`: `use_csi` and `csi_camera_num` arguments.

**Fixes**
- `rgbd` and `csi` no longer publish an empty image before the first frame (it crashed the detectors);
  `csi` republishes frames as BGR, not mono.
- Nodes no longer print a traceback on Ctrl+C.

## Verification status

Tested on the physical car by the user during development:
- SLAM connection and driving on the SLAM pose, including the accuracy checks under
  [LiDAR SLAM localization](#lidar-slam-localization) and the rear-axle start placement
- the classical detector
- the lane calibrator and the debug image with the CSI camera
- driving through the curves with the Stanley controller at 0.3 m/s (the car drifts outward as the speed
  rises; not yet analysed)
- obstacle avoidance: passing a box on the route and holding where it cannot pass
- the YOLO launch up to the TensorRT engine build (driving with YOLO not yet confirmed)

Tested off the car only, with stubbed ROS modules or synthetic images:
- lane geometry and calibration
- undistortion
- launch argument handling
- start-pose maths
- colour correction (on screenshots from the car) and the stitched CSI plus RealSense view (rendered
  images of straight and curved roads)
- the steering laws, Stanley and pure pursuit (in simulation, and the node's `_stanley_step` in a closed
  loop with ROS stubbed)
- obstacle avoidance in simulation (simulated car and LiDAR; the node with ROS stubbed), before the car tests
- the trip planner's `ride_speed` and the 0.5 m/s default (not run on the car yet)
- `pose_debug`, with simulated poses from every source type (not run on the car yet)

Not compiled on the development machine (no ROS toolchain there):
- the C++ changes in `slam_stream_bridge` (reset) and `csi`. Build them on the car with `colcon build`.

Known limits:
- The CSI intrinsics are the lab guide's reference values. Each camera differs slightly; recalibrate the
  intrinsics if lane lines look bent in the debug image.
- With these coefficients the outer corners of the CSI image cannot be undistorted and stay black; the road
  area is not affected.
