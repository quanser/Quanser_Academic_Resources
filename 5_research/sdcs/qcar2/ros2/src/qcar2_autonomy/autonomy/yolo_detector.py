#! /usr/bin/env python3

# Quanser specific packages
from pit.YOLO.nets import YOLOv8
from pit.YOLO.utils import QCar2DepthAligned


# Generic python packages
import time  # Time library
import numpy as np
import cv2

# ROS specific packages
import rclpy
from rclpy.node import Node
from std_msgs.msg import Bool
from cv_bridge import CvBridge
from sensor_msgs.msg import Image

from qcar2_interfaces.msg import Detection, Detections

'''
Description:

Perception node. Reads aligned RGB and depth from the QCar 2 RealSense, runs
YOLOv8 on the RGB image and publishes:

- /qcar_camera/rgb and /qcar_camera/depth: the aligned images
- /detections (qcar2_interfaces/Detections): every object seen this frame,
  with label, confidence, distance, box position and traffic light colour

Deciding what to do about a detection is the behaviour planner's job. The
old built-in behaviour (stop on stop/yield signs by publishing /motion_enable)
is still here for running without the behaviour planner: set the parameter
publish_motion_enable to true.
'''

class ObjectDetector(Node):

    def __init__(self):
        super().__init__('yolo_detector')
        # Additional parameters
        self.imageWidth  = 640
        self.imageHeight = 480

        # YOLO class ids to keep. 2 car, 9 traffic light, 11 stop sign,
        # 33 yield sign in the Quanser model; add others (e.g. 0 person) here.
        self.declare_parameter('classes', [2, 9, 11, 33])
        self.declare_parameter('confidence', 0.3)
        self.declare_parameter('clipping_distance', 5.0)
        self.declare_parameter('publish_motion_enable', False)
        self.classes = list(self.get_parameter('classes').value)
        self.confidence = float(self.get_parameter('confidence').value)
        self.clipping_distance = float(self.get_parameter('clipping_distance').value)
        self.legacy_motion_enable = bool(self.get_parameter('publish_motion_enable').value)

        self.QCarImg = QCar2DepthAligned()
        self.myYolo  = YOLOv8(
                    # modelPath = 'path/to/model',
                    imageHeight= self.imageHeight,
                    imageWidth = self.imageWidth,
                )
        self.dt = 1/30
        self.timer = self.create_timer(self.dt, self.on_timer)

        self.detections_publisher = self.create_publisher(Detections, '/detections', 10)

        # publish image aligned information
        self.bridge = CvBridge()
        self.publish_rgb = self.create_publisher(Image,'/qcar_camera/rgb',10)
        self.publish_depth = self.create_publisher(Image,'/qcar_camera/depth',10)

        # legacy behaviour: stop for signs on our own
        self.motion_enable = True
        self.detection_cooldown = 10.0
        self.disable_until = 0.0
        self.flag_value = True
        self.t0 = time.time()
        self.sign_detected = False
        if self.legacy_motion_enable:
            self.get_logger().warn(
                'publish_motion_enable is true: this node will stop the car for signs itself. '
                'Do not run it like this together with the behaviour planner.')
            self.motion_publisher = self.create_publisher(Bool,'/motion_enable',1)
            self.publish_motion_flag(True)
            self.timer2 = self.create_timer(1/50, self.flag_publisher)

    def flag_publisher(self):
       self.publish_motion_flag(self.flag_value)

    def on_timer(self):
        # Get aligned RGB and Depth images and publish them
        self.QCarImg.read()
        stamp = self.get_clock().now().to_msg()
        msg_rgb = self.bridge.cv2_to_imgmsg(self.QCarImg.rgb, "bgr8")
        msg_depth = self.bridge.cv2_to_imgmsg(self.QCarImg.depth, "32FC1")
        # stamp the frames so consumers (lane_detector) can judge their age
        msg_rgb.header.stamp = stamp
        msg_rgb.header.frame_id = "camera_rgb"
        msg_depth.header.stamp = stamp
        msg_depth.header.frame_id = "camera_rgb"
        self.publish_rgb.publish(msg_rgb)
        self.publish_depth.publish(msg_depth)

        results = self.run_yolo()
        self.publish_detections(results, stamp)

        if self.legacy_motion_enable:
            self.legacy_sign_logic(results)

    def run_yolo(self):
        rgbProcessed = self.myYolo.pre_process(self.QCarImg.rgb)
        self.myYolo.predict(inputImg = rgbProcessed,
                            classes = self.classes,
                            confidence = self.confidence,
                            half = True,
                            verbose = False
                            )
        return self.myYolo.post_processing(alignedDepth = self.QCarImg.depth,
                                           clippingDistance = self.clipping_distance)

    def publish_detections(self, results, stamp):
        msg = Detections()
        msg.header.stamp = stamp
        msg.header.frame_id = "camera_rgb"
        # post_processing keeps YOLO's box order, so bounding[i] belongs to results[i]
        boxes = getattr(self.myYolo, 'bounding', None)
        for i, obj in enumerate(results):
            d = Detection()
            color = getattr(obj, 'lightColor', None)
            if color is not None:
                d.label = 'traffic light'      # wrapper appends " (red)" to the name
                d.light_color = str(color)
            else:
                d.label = str(obj.name)
            d.confidence = float(obj.conf)
            d.distance = float(obj.distance) if obj.distance is not None else 0.0
            if boxes is not None and i < len(boxes):
                x1, _, x2, _ = boxes[i]
                d.x_center = float(0.5 * (x1 + x2) / self.imageWidth)
                d.width = float((x2 - x1) / self.imageWidth)
            else:
                d.x_center = float(obj.x / self.imageWidth)
            msg.detections.append(d)
        self.detections_publisher.publish(msg)

    def legacy_sign_logic(self, results):
        current_time = time.time()-self.t0
        if not self.sign_detected:
            delay = self.sign_delay(results)
            if delay > 0.0:
              self.sign_detected = True
              self.disable_until= delay
              self.flag_value = False
            else:
              self.flag_value = True
        else:
          if current_time >= self.disable_until:
            if current_time >= self.detection_cooldown:
              self.sign_detected = False
            self.flag_value = True

    def sign_delay(self, results):
        delay = 0.0
        for obj in results:
            labelName = obj.name
            labelConf = obj.conf
            objectDist = obj.distance

            if labelName == 'car' and labelConf > 0.9 and objectDist < 0.45 :
                self.get_logger().info("Car found!")

            elif labelName == "stop sign" and labelConf > 0.9 and objectDist < 0.52:
                self.get_logger().info("Stop Sign Detected!")
                delay = 3.0
                self.t0 = time.time()
                self.detection_cooldown =10.0

            elif labelName == "yield sign" and labelConf > 0.9 and objectDist < 0.52:
                self.get_logger().info("Yield Sign Detected!")
                delay = 1.5
                self.t0 = time.time()
                self.detection_cooldown =10.0
        return delay

    def publish_motion_flag(self, enable:bool):
       msg = Bool()
       msg.data = enable
       self.motion_publisher.publish(msg)

    def terminate(self):
       self.QCarImg.terminate()


def main():

  # Start the ROS 2 Python Client Library
  rclpy.init()

  node = ObjectDetector()
  try:
      rclpy.spin(node)
  except KeyboardInterrupt:
      node.terminate()
      pass

  if rclpy.ok():   # Ctrl+C may have shut the context down already
    rclpy.shutdown()

if __name__ == '__main__':
  main()
