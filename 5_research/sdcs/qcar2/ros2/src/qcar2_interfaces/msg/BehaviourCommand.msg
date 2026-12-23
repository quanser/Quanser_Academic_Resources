# Output of the behaviour planner, consumed by the path follower.

std_msgs/Header header

string state                 # winning behaviour, e.g. CRUISE, STOP_SIGN_HOLD, RED_LIGHT_STOP
string reason                # short human readable explanation
float32 speed_factor         # 0..1, multiplies the path follower's desired speed; 0 = stop
bool lane_correction         # false = path follower must not use the camera lane correction
string[] active_behaviours   # every behaviour that requested something this cycle
