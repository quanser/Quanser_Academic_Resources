#! /usr/bin/env python3

'''
Description:

Behaviour planner for the QCar 2.

Sits between perception and the path follower. The trip planner decides
WHERE to drive (legs and LEDs), the path follower decides HOW to steer along
the path, and this node decides HOW TO BEHAVE on the way: cruise, slow for an
intersection, stop at a stop sign, wait at a red light, yield, follow or stop
for an obstacle, stay stopped at the end of a leg, or stop when perception
fails.

Inputs
  /detections                 qcar2_interfaces/Detections   (yolo_detector)
  /qcar2_joint                sensor_msgs/JointState        (measured speed)
  /path_status                std_msgs/Bool                 (path follower: path complete)
  /path_follower/turn_ahead   std_msgs/Float32              (path follower: rad of turn ahead)
  /path_follower/avoidance    std_msgs/String               (path follower: LiDAR avoidance state)

Outputs
  /behaviour/command          qcar2_interfaces/BehaviourCommand
  /behaviour/state            std_msgs/String  (state name, handy for `ros2 topic echo`)

The behaviours and the arbitration rule are in autonomy/behaviours.py.
Their parameters are ROS parameters named <behaviour>.<parameter>, for example
`ros2 param set /behaviour_planner stop_sign.hold_time 3.5`.
'''

import time

import numpy as np

import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data, QoSProfile, DurabilityPolicy
from rcl_interfaces.msg import SetParametersResult
from sensor_msgs.msg import JointState
from std_msgs.msg import Bool, Float32, String

from qcar2_interfaces.msg import BehaviourCommand, Detections

from autonomy.behaviours import ALL_BEHAVIOURS, BehaviourArbiter, Context, DetectedObject


class BehaviourPlanner(Node):

    def __init__(self):
        super().__init__('behaviour_planner')

        self.declare_parameter('rate', 20.0)

        self.behaviours = []
        for cls in ALL_BEHAVIOURS:
            params = {}
            for key, default in cls.defaults.items():
                name = f'{cls.name}.{key}'
                self.declare_parameter(name, default)
                params[key] = self.get_parameter(name).value
            self.behaviours.append(cls(params))
        self.arbiter = BehaviourArbiter(self.behaviours)
        self.add_on_set_parameters_callback(self._on_set_parameters)
        self._pending_reload = False

        self.detections = []
        self.detections_t = None
        self.speed = 0.0
        self.path_complete = False
        self.turn_ahead = 0.0
        self.turn_ahead_t = 0.0
        self.avoid_state = ''
        self.avoid_state_t = 0.0
        self.t0 = time.monotonic()
        self.last_state = None

        self.create_subscription(Detections, '/detections', self._on_detections, 10)
        self.create_subscription(JointState, '/qcar2_joint', self._on_joint, qos_profile_sensor_data)
        self.create_subscription(Bool, '/path_status', self._on_path_status, 1)
        self.create_subscription(Float32, '/path_follower/turn_ahead', self._on_turn_ahead, 10)
        self.create_subscription(String, '/path_follower/avoidance', self._on_avoidance, 10)

        self.command_pub = self.create_publisher(BehaviourCommand, '/behaviour/command', 10)
        # latched, so `ros2 topic echo` started later still shows the current state
        self.state_pub = self.create_publisher(
            String, '/behaviour/state', QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))

        rate = float(self.get_parameter('rate').value)
        self.create_timer(1.0 / rate, self._step)
        self.get_logger().info(
            'Behaviour planner running: ' + ', '.join(b.name for b in self.behaviours))

    # region: inputs
    def _on_detections(self, msg):
        self.detections = [
            DetectedObject(d.label, d.confidence, d.distance, d.x_center, d.light_color)
            for d in msg.detections]
        self.detections_t = time.monotonic()

    def _on_joint(self, msg):
        if msg.velocity:
            # encoder counts/s -> m/s, same conversion as the path follower
            self.speed = (msg.velocity[0]/(720.0*4.0))*((13.0*19.0)/(70.0*37.0))*(2.0*np.pi)*0.033

    def _on_path_status(self, msg):
        self.path_complete = bool(msg.data)

    def _on_turn_ahead(self, msg):
        self.turn_ahead = float(msg.data)
        self.turn_ahead_t = time.monotonic()

    def _on_avoidance(self, msg):
        self.avoid_state = msg.data
        self.avoid_state_t = time.monotonic()
    # endregion

    def _on_set_parameters(self, params):
        # values are stored after this returns; apply them on the next step
        self._pending_reload = True
        return SetParametersResult(successful=True)

    def _reload(self):
        for b in self.behaviours:
            b.set_params({key: self.get_parameter(f'{b.name}.{key}').value for key in b.defaults})

    def _step(self):
        if self._pending_reload:
            self._pending_reload = False
            self._reload()

        now = time.monotonic()
        det_age = 1e9 if self.detections_t is None else now - self.detections_t
        # an old detection list must not keep a stop sign "visible"
        detections = self.detections if det_age < 0.5 else []
        turn = self.turn_ahead if now - self.turn_ahead_t < 0.5 else 0.0
        avoiding = self.avoid_state.split(':')[0] == 'PASSING' and now - self.avoid_state_t < 0.5

        ctx = Context(t=now - self.t0, detections=detections, detections_age=det_age,
                      speed=abs(self.speed), turn_ahead=turn, path_complete=self.path_complete,
                      avoiding=avoiding)
        decision = self.arbiter.step(ctx)

        cmd = BehaviourCommand()
        cmd.header.stamp = self.get_clock().now().to_msg()
        cmd.state = decision.state
        cmd.reason = decision.reason
        cmd.speed_factor = float(decision.speed_factor)
        cmd.lane_correction = bool(decision.lane_correction)
        cmd.active_behaviours = list(decision.active)
        self.command_pub.publish(cmd)

        if decision.state != self.last_state:
            self.get_logger().info(
                f'{self.last_state} -> {decision.state} ({decision.reason}), '
                f'speed x{decision.speed_factor:.2f}')
            self.last_state = decision.state
            self.state_pub.publish(String(data=decision.state))


def main():
    rclpy.init()
    node = BehaviourPlanner()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    node.destroy_node()
    if rclpy.ok():   # Ctrl+C may have shut the context down already
        rclpy.shutdown()


if __name__ == '__main__':
    main()
