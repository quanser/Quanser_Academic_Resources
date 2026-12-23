# Everything the perception node saw in one camera frame. An empty list
# still means "the detector is alive and saw nothing".

std_msgs/Header header
Detection[] detections
