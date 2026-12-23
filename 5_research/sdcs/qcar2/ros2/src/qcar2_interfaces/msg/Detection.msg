# One object seen by the perception node.

string label            # e.g. "stop sign", "yield sign", "traffic light", "car", "person"
float32 confidence      # 0..1
float32 distance        # metres from the camera, 0 when unknown
float32 x_center        # horizontal box center, 0 = left image edge, 1 = right edge
float32 width           # box width as a fraction of the image width
string light_color      # traffic lights only: "red", "yellow", "green" or "idle"; else empty
