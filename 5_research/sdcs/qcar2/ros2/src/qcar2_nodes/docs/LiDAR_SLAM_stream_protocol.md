# LiDAR_SLAM_stream: stream protocol and ROS bridge

`LiDAR_SLAM_stream.slx` runs LiDAR SLAM with an Ackermann error-state Kalman filter as a QUARC
real-time model on the QCar 2. It does not read sensors itself. The ROS node
`slam_stream_bridge` (package `qcar2_nodes`) sends it the LiDAR scan and odometry over a Quanser
stream and publishes the pose it returns. With this pose, cartographer and the path follower's
EKF are not needed.

Everything below was read from the model file (`scripts/LiDAR_SLAM_stream.slx` in
`qcar2_autonomy`). Items marked **unverified** are assumptions that have not been checked on a
running car.

## Connection

| Item | Value (from the Stream Server block) |
| --- | --- |
| Role | model = Stream Server, ROS node = client |
| URI | `tcpip://localhost:18999` |
| Byte order | little endian |
| I/O mode | blocking I/O in a separate thread |
| Send / receive | most recent data |
| Send / receive buffer size | 1460 / 1460 bytes (see "Open issues") |
| FIFO size | 10 |
| Default output before the first packet | zeros(1005, 1): enable is 0, so SLAM starts when the bridge connects |
| Data type | inherited (double assumed, **unverified**) |
| Sample time | `qc_get_step_size` (model base rate, 500 Hz per the model comments) |

The bridge uses the persistent stream API (`quanser/quanser_persistent_stream.h`), the same API
and options as Quanser's `qbot_platform_driver_interface`: `PSTREAM_FLAG_MULTITHREADED`,
`MINIMIZE_LATENCY`, `SEND_MOST_RECENT`, `RECEIVE_MOST_RECENT`, plus `PSTREAM_FLAG_LITTLE_ENDIAN`.
A persistent stream reconnects by itself, so the model and the bridge can start in any order and
the model can be restarted while the bridge runs.

## Client to model: 1005 doubles

Sent as one atomic packet of 1005 x 8 = 8040 bytes, at `send_rate` (100 Hz by default).
`reset_input: false` sends the older 1004-value layout, for a model built before the enable input.
Indices are 0-based here; the model's Selector indices are 1-based.

| Index (0-based) | Model Selector | Content | Unit |
| --- | --- | --- | --- |
| 0 to 499 | 1:500 | ranges | m |
| 500 to 999 | 501:1000 | angles | rad |
| 1000 | 1001 | count: number of valid points at the front of the two arrays | |
| 1001 | 1002 | speed: signed longitudinal speed from the motor encoder | m/s |
| 1002 | 1003 | steering angle | rad |
| 1003 | 1004 | gyro z (yaw rate) | rad/s |
| 1004 | 1005 | enable: 1 = run, 0 = hold | |

Value 1005 drives the enable ports of the model's `Ackermann ESKF` and `LiDAR SLAM System`
subsystems (directly and through a rate transition to the 15 Hz SLAM rate). Both ports have
*States when enabling* set to *reset*, so going from 0 back to 1 restarts the filter and the map
from `init_pose`: the car's pose becomes the start pose again. While enable is 0 the pose output
holds its last value.

Ranges come before angles.

Scan conventions (model parameters `ackloc_params`):

- Angles are counter-clockwise in the car frame, zero pointing forward (`LIDAR_TH = 0`,
  `ANGLE_SIGN = +1`). The LiDAR's position on the car (`LIDAR_X = 0.11538`,
  `LIDAR_Y = -0.00045` m from the rear axle) is applied inside the model, so only the rotation is
  removed here.
- Valid ranges are 0.2 to 10 m (`R_MIN`, `R_MAX`). The bridge drops everything else and packs the
  valid points at the front; `count` says how many there are. Unused entries are 0.
- 500 points per revolution (`PTS_PER_REV`). The bridge picks 500 beams evenly from `/scan`
  whatever its size.
- The SLAM step runs at about 15 Hz and treats the latest scan as new each time. When `/scan` is
  older than `scan_timeout` the bridge sends `count = 0` and the filter carries on with odometry
  only.

Where the inputs come from:

| Input | ROS source | Conversion |
| --- | --- | --- |
| ranges, angles | `/scan` (LaserScan from `lidar`, frame `base_scan`) | car angle = scan angle + `lidar_yaw` (-pi, the `base_link` to `base_scan` yaw), wrapped to [-pi, pi]. Beams are read in RPLidar capture order (`reverse_capture_order`). |
| speed | `/qcar2_joint` velocity[0] (encoder counts/s) | x `encoder_to_mps` = (1/(720x4)) x (13x19)/(70x37) x 2 pi x 0.033 |
| steering | `/qcar2_motor_speed_cmd`, `steering_angle` | commanded value (the hardware does not report measured steering), clamped to +/- `max_steering` |
| gyro z | `/qcar2_imu` angular_velocity.z | x `gyro_scale` (1.0, rad/s assumed, **unverified**) |

## Model to client: 3 doubles

| Index | Content | Unit |
| --- | --- | --- |
| 0 | x | m |
| 1 | y | m |
| 2 | theta (heading) | rad |

The pose is of the point `P.OUT_X = 0.12765` m ahead of the rear axle, in the SLAM frame. The
model starts that point at (0, 0, 0) (`init_pose = [0, 0, 0]`), so the SLAM frame is relative to
where the car started.

### Start pose: SLAM frame to SDCS road map coordinates

The bridge publishes poses in SDCS road map coordinates (the frame `SDCSRoadMap` and the path
follower's waypoints use), so the car can start on any road map node:

- `start_pose` [x, y, theta]: SDCS pose of the point of the car placed on the start node. The
  launch files fill it from `start_node` with `SDCSRoadMap().get_node_pose(start_node)`, in metres
  (the path follower's `path_scale` applies to its waypoints only).
- `start_point_x`: which point of the car sits on the node, in metres ahead of the rear axle.
  The default 0 means the rear axle sits on the node: the rear axle is the point the whole stack
  tracks, and `/slam/pose` after a reset reads the node pose itself. Place the car with the
  centre of its rear axle over the node, pointing along the node heading.

At start the rear axle is at (-OUT_X, 0, 0) in the SLAM frame and at
start_pose o (-start_point_x, 0, 0) in the SDCS frame, so the bridge applies the fixed transform

    T = start_pose o (OUT_X - start_point_x, 0, 0)
    rear_slam = pose_out o (-OUT_X, 0, 0)
    published = T o rear_slam        (o = 2D pose composition)

`start_pose = [0, 0, 0]` with `start_point_x = OUT_X` publishes the raw start-relative frame.

When the pose is in SDCS coordinates the path follower runs with `rotation_offset [0.0]` and
`translation_offset [0.0, 0.0]` (the autonomy launch sets these), and the trip planner's first
route starts at the same `start_node`.

## ROS interface of slam_stream_bridge

| Direction | Topic | Type |
| --- | --- | --- |
| publishes | `/slam/pose` | geometry_msgs/PoseStamped, frame `map`, pose of `base_link` |
| publishes | TF `map` to `base_link` | when `publish_tf` is true |
| subscribes | `/scan` | sensor_msgs/LaserScan |
| subscribes | `/qcar2_joint` | sensor_msgs/JointState |
| subscribes | `/qcar2_imu` | sensor_msgs/Imu |
| subscribes | `/qcar2_motor_speed_cmd` | qcar2_interfaces/MotorCommands |
| service | `/slam_stream_bridge/reset` | std_srvs/Trigger: reset SLAM |

Parameters are in `config/slam_stream_bridge.yaml`.

### Reset

Stop the car on a road map node, then:

    ros2 param set /slam_stream_bridge reset true
    # or
    ros2 service call /slam_stream_bridge/reset std_srvs/srv/Trigger

The bridge sends enable = 0 for `reset_hold` (0.3 s, several 15 Hz SLAM steps), then 1, and
publishes no pose until `reset_settle` (0.2 s) after that. The path follower sees its pose go
stale and holds the car stopped. `reset` goes back to false by itself.

If the car is on a different node than at launch, set the new start pose first; it is used from
the next reset on:

    ros2 param set /slam_stream_bridge start_node 22
    ros2 param set /slam_stream_bridge start_pose "[x, y, theta]"   # or an explicit pose

`start_node` needs `node_poses`, the SDCS road map node poses the launch file passes in.

Do not run cartographer at the same time: both would publish a transform to `base_link`.

## Failure handling

- The bridge never commands the car.
- If the model is not running, the bridge keeps retrying and logs a warning every 5 s. It
  publishes no pose until the model answers.
- If the model stops answering, the bridge stops publishing and warns after `pose_timeout`.
- The path follower (`pose_source: topic`) sets enable to 0 whenever its last pose is older than
  its own `pose_timeout` (0.5 s), and before the first pose arrives.
- Poses with NaN or Inf values are dropped.

## Running

    ros2 launch qcar2_nodes qcar2_slam_stream_launch.py start_node:=0

or, for the whole stack (SLAM is the default on the physical car):

    ros2 launch qcar2_autonomy physical_yolo_launch.py
    ros2 launch qcar2_autonomy qcar2_autonomy_launch.py platform:=physical localization:=slam
    ros2 launch qcar2_autonomy physical_yolo_launch.py start_node:=10
    ros2 launch qcar2_autonomy physical_yolo_launch.py start_pose:="0.0,0.13,-1.5708"

`start_node` (default 0, where the trip planner's first route starts) sets both the SLAM
offset and the trip planner's first node. `start_pose` overrides the SLAM offset only.
`start_node:=-1` keeps the start-relative frame, and the path follower's offsets from
`platform_physical.yaml` apply as with cartographer.

`qcar2_slam_stream_launch.py` deploys `rt_models/LiDAR_SLAM_stream.rt-linux_qcar2` with
`quarc_run -r -t tcpip://localhost:17000 <model> -d /tmp` and stops it on shutdown with
`quarc_run -q -Q -t tcpip://localhost:17000 LiDAR_SLAM_stream.rt-linux_qcar2`. Pass
`deploy_slam_model:=false` to start the model yourself (from Simulink, for example).
After rebuilding the model, copy the new `.rt-linux_qcar2` into `qcar2_nodes/rt_models/` and
rebuild the package.

## Open issues (check these first on the car)

1. **Receive buffer size in the model.** The Stream Server block's receive buffer is 1460 bytes,
   and one client packet is 8032 bytes. If the block receives the 1004 doubles as one atomic
   array, a buffer smaller than the packet may stop any data from getting through. If the pose
   never moves, set the block's receive buffer size to 16384 (or anything of at least 8032) and
   rebuild the model.
2. **Rebuild the model.** The enable input (value 1005) exists in `LiDAR_SLAM_stream.slx` from
   18 December on. The `.rt-linux_qcar2` built before that takes 1004 values: rebuild it and
   copy it into `qcar2_nodes/rt_models/`, or set `reset_input: false` to use the old one.
3. **Data type.** The Stream Server's data type is inherited. The bridge assumes double.
4. **Gyro units.** `/qcar2_imu` is assumed to be rad/s. If the heading drifts in the wrong
   proportion while turning, check `gyro_scale`.
5. **Angle convention.** Check with the car standing still: a wall 1 m in front should appear in
   the bridge's packet at angle 0 and range about 0.9 m, and a wall to the left at +pi/2.
   If the scan is rotated, adjust `lidar_yaw`. `reverse_capture_order` only changes the order the
   beams are sent in, not their angles.
6. **Steering.** The model gets the commanded steering. The car's real steering lags the command,
   so the filter may be slightly off in fast turns.
