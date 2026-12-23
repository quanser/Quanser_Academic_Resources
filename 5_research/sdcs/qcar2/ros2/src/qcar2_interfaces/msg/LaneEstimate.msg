# Lane center estimate from the forward camera, expressed in base_link
# (x forward, y left, metres). base_link is on the rear axle.
#
# The lane center line is   y(x) = c0 + c1*x + c2*x^2   for x in [x_min, x_max].

std_msgs/Header header

bool valid                 # false when no usable lane line was found
float32 confidence         # 0..1, fraction of search windows that found line pixels

float32 c0
float32 c1
float32 c2
float32 x_min              # range of x over which the fit is supported by pixels
float32 x_max

float32 lateral_offset     # signed distance of base_link from lane center, + = car is left of center
float32 heading_error      # car heading relative to lane direction at x = 0, + = car points left of lane
float32 lane_width         # measured lane width when both lines are seen, else nominal width

bool left_line_detected    # yellow center line
bool right_line_detected   # white edge line
