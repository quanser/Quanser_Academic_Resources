#! /usr/bin/env python3

'''
Description:

Classical computer vision perception node, the alternative to yolo_detector.

Finds stop signs, yield signs and traffic lights with colour thresholds and
contour shape (autonomy/classical_vision.py) and publishes them on
/detections (qcar2_interfaces/Detections), the same topic and message the
YOLO node uses, so the behaviour planner works with either.

Needs the QCar 2 RGBD node for images (/camera/color_image). It does not
detect cars or people, so the obstacle behaviour has nothing to react to in
this mode.

Topics
  in   image_topic (default /camera/color_image)
  in   depth_topic (default /camera/depth_image, only when distance_source is "depth")
  out  /detections
  out  /traffic_system_detector/debug_image   (boxes, labels, distances, pixel sizes)

Without the behaviour planner, set publish_motion_enable to true to get the
old behaviour of publishing /motion_enable for the path follower.
'''

import time

import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from rcl_interfaces.msg import SetParametersResult
from sensor_msgs.msg import Image
from std_msgs.msg import Bool
from cv_bridge import CvBridge

from qcar2_interfaces.msg import Detection, Detections

from autonomy.classical_vision import ClassicalVision, DEFAULTS


class ObjectDetector(Node):

    def __init__(self):
        super().__init__('traffic_system_detector')

        self.declare_parameter('image_topic', '/camera/color_image')
        self.declare_parameter('depth_topic', '/camera/depth_image')
        self.declare_parameter('publish_debug_image', True)
        self.declare_parameter('publish_motion_enable', False)
        for key, default in DEFAULTS.items():
            self.declare_parameter(key, default)

        self.vision = ClassicalVision({k: self.get_parameter(k).value for k in DEFAULTS})
        self.add_on_set_parameters_callback(self._on_set_parameters)
        self._pending_reload = False

        self.bridge = CvBridge()
        self.depth = None
        self.publish_debug = bool(self.get_parameter('publish_debug_image').value)

        image_topic = self.get_parameter('image_topic').value
        self.create_subscription(Image, image_topic, self.image_callback, qos_profile_sensor_data)
        if self.vision.p['distance_source'] == 'depth':
            self.create_subscription(Image, self.get_parameter('depth_topic').value,
                                     self.depth_callback, qos_profile_sensor_data)

        self.detections_publisher = self.create_publisher(Detections, '/detections', 10)
        self.debug_publisher = self.create_publisher(Image, '/traffic_system_detector/debug_image', 1)

        # legacy: decide motion ourselves, using the same behaviours as the planner
        self.legacy = None
        if bool(self.get_parameter('publish_motion_enable').value):
            from autonomy.behaviours import (BehaviourArbiter, StopSignBehaviour,
                                             TrafficLightBehaviour, YieldBehaviour)
            self.legacy = BehaviourArbiter(
                [TrafficLightBehaviour(), StopSignBehaviour(), YieldBehaviour()])
            self.motion_publisher = self.create_publisher(Bool, '/motion_enable', 1)
            self.t0 = time.monotonic()
            self.get_logger().warn(
                'publish_motion_enable is true: this node stops the car itself. '
                'Do not run it like this together with the behaviour planner.')

        self.get_logger().info(f'Classical traffic detector listening on {image_topic}')

    def _on_set_parameters(self, params):
        self._pending_reload = True
        return SetParametersResult(successful=True)

    def depth_callback(self, msg):
        if msg.width == 0 or msg.height == 0 or len(msg.data) == 0:
            return
        self.depth = self.bridge.imgmsg_to_cv2(msg, desired_encoding='passthrough')

    def image_callback(self, msg):
        if self._pending_reload:
            self._pending_reload = False
            self.vision.set_params({k: self.get_parameter(k).value for k in DEFAULTS})
            self.publish_debug = bool(self.get_parameter('publish_debug_image').value)

        try:
            bgr = self.bridge.imgmsg_to_cv2(msg, desired_encoding='bgr8')
        except Exception as ex:  # noqa: BLE001
            self.get_logger().warn(f'Could not convert image: {ex}', throttle_duration_sec=5.0)
            return
        if bgr is None or bgr.size == 0:
            # the RGBD node can publish an empty image before its first frame
            self.get_logger().warn('Empty camera image, skipping', throttle_duration_sec=5.0)
            return

        depth = self.depth
        if depth is not None and depth.shape[:2] != bgr.shape[:2]:
            depth = None   # different resolutions: fall back to size based distance
        found, debug = self.vision.detect(bgr, depth)

        out = Detections()
        out.header.stamp = msg.header.stamp
        if out.header.stamp.sec == 0 and out.header.stamp.nanosec == 0:
            out.header.stamp = self.get_clock().now().to_msg()
        out.header.frame_id = msg.header.frame_id
        for f in found:
            d = Detection()
            d.label = f.label
            d.confidence = float(f.confidence)
            d.distance = float(f.distance)
            d.x_center = float(f.x_center)
            d.width = float(f.width)
            d.light_color = f.light_color
            out.detections.append(d)
        self.detections_publisher.publish(out)

        if self.publish_debug and self.debug_publisher.get_subscription_count() > 0:
            dbg = self.bridge.cv2_to_imgmsg(debug, 'bgr8')
            dbg.header = msg.header
            self.debug_publisher.publish(dbg)

        if self.legacy is not None:
            from autonomy.behaviours import Context, DetectedObject
            objs = [DetectedObject(f.label, f.confidence, f.distance, f.x_center, f.light_color)
                    for f in found]
            # no speed measurement here: stop signs use max_stopping_time before the hold
            decision = self.legacy.step(Context(time.monotonic() - self.t0, objs, 0.0, speed=1.0))
            self.motion_publisher.publish(Bool(data=decision.speed_factor > 0.01))


def main():
    rclpy.init()
    node = ObjectDetector()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    node.destroy_node()
    if rclpy.ok():   # Ctrl+C may have shut the context down already
        rclpy.shutdown()


if __name__ == '__main__':
    main()
