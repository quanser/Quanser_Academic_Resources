'''
Classical (non learning) detection of stop signs, yield signs and traffic
lights for the QCar 2, using colour thresholds and contour shape.

Plain Python + OpenCV with no ROS imports so it can be tested off the car;
the traffic_system_detector node wraps it.

Distances
---------
The RGBD node's depth image is not aligned with its colour image, so by
default distance comes from the object's size in pixels with a pinhole model:

    distance = focal_length_px * real_size_m / size_px

Calibrate once per camera: put a sign at a known distance D, read its pixel
height h from the debug image (/traffic_system_detector/debug_image), then
either set focal_length_px = D * h / real_size or adjust the real size.
Set distance_source to "depth" to use the median depth inside the box instead
(needs depth_scale in metres per depth unit; 0.001 for the physical RealSense).
'''

from dataclasses import dataclass

import numpy as np
import cv2


@dataclass
class Found:
    label: str
    confidence: float
    distance: float
    x_center: float          # 0..1 of image width
    width: float             # 0..1 of image width
    light_color: str
    box: tuple               # x, y, w, h in pixels
    size_px: float           # pixel size used for the distance estimate


DEFAULTS = {
    # camera
    'focal_length_px': 615.0,           # RealSense D435 colour at 640x480 is about 615
    'distance_source': 'size',          # "size" or "depth"
    'depth_scale': 0.001,               # metres per depth unit when distance_source is "depth"

    # real object sizes in metres (measure yours)
    'stop_sign_height': 0.075,          # octagon flat-to-flat
    'yield_sign_height': 0.075,         # triangle height
    'light_lens_diameter': 0.022,       # one lit lamp

    # signs: red shapes in this part of the image (fractions of width / height)
    'sign_roi': [0.40, 1.0, 0.0, 0.85],  # x_min, x_max, y_min, y_max
    'sign_min_area': 250.0,             # px, at 640x480
    'red_hsv_low_1': [0, 110, 70],
    'red_hsv_high_1': [10, 255, 255],
    'red_hsv_low_2': [170, 110, 70],    # OpenCV hue wraps at 180
    'red_hsv_high_2': [179, 255, 255],

    # traffic lights: small bright round blobs in this part of the image
    'light_roi': [0.20, 0.80, 0.0, 0.55],
    'light_min_area': 12.0,
    'light_max_area': 900.0,
    'light_min_circularity': 0.55,
    'light_red_hsv_low_1': [0, 120, 180],
    'light_red_hsv_high_1': [10, 255, 255],
    'light_red_hsv_low_2': [170, 120, 180],
    'light_red_hsv_high_2': [179, 255, 255],
    'light_yellow_hsv_low': [18, 100, 180],
    'light_yellow_hsv_high': [35, 255, 255],
    'light_green_hsv_low': [45, 100, 180],
    'light_green_hsv_high': [90, 255, 255],
}


def _roi(shape, frac):
    h, w = shape[:2]
    x0, x1, y0, y1 = frac
    return int(x0 * w), int(x1 * w), int(y0 * h), int(y1 * h)


def _circularity(cnt):
    area = cv2.contourArea(cnt)
    perim = cv2.arcLength(cnt, True)
    return 0.0 if perim <= 0 else 4.0 * np.pi * area / (perim * perim)


class ClassicalVision:

    def __init__(self, params=None):
        self.p = dict(DEFAULTS)
        if params:
            self.set_params(params)
        self._kernel = np.ones((3, 3), np.uint8)

    def set_params(self, params):
        self.p.update({k: v for k, v in params.items() if k in DEFAULTS})

    def _range(self, hsv, lo, hi):
        return cv2.inRange(hsv, np.array(self.p[lo], np.uint8), np.array(self.p[hi], np.uint8))

    def _distance(self, real_size, size_px, box, depth):
        p = self.p
        if p['distance_source'] == 'depth' and depth is not None:
            x, y, w, h = box
            # inner half of the box, ignore holes (0) in the depth image
            patch = depth[y + h // 4: y + 3 * h // 4 + 1, x + w // 4: x + 3 * w // 4 + 1]
            vals = patch[patch > 0]
            if vals.size >= 5:
                return float(np.median(vals)) * float(p['depth_scale'])
        return float(p['focal_length_px']) * real_size / max(size_px, 1.0)

    # ------------------------------------------------------------------
    def detect(self, bgr, depth=None):
        '''Returns (list of Found, debug image).'''
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        found = self._detect_signs(hsv, depth) + self._detect_lights(hsv, depth)
        return found, self._debug(bgr, found)

    def _detect_signs(self, hsv, depth):
        p = self.p
        img_h, img_w = hsv.shape[:2]
        x0, x1, y0, y1 = _roi(hsv.shape, p['sign_roi'])
        sub = hsv[y0:y1, x0:x1]
        mask = (self._range(sub, 'red_hsv_low_1', 'red_hsv_high_1')
                | self._range(sub, 'red_hsv_low_2', 'red_hsv_high_2'))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self._kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, self._kernel, iterations=2)

        out = []
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area < p['sign_min_area']:
                continue
            x, y, w, h = cv2.boundingRect(cnt)
            aspect = w / float(h)
            if not 0.6 <= aspect <= 1.6:
                continue
            hull = cv2.convexHull(cnt)
            approx = cv2.approxPolyDP(hull, 0.04 * cv2.arcLength(hull, True), True)
            sides = len(approx)
            fill = area / float(w * h)

            if sides == 3:
                label, real, expected_fill = 'yield sign', p['yield_sign_height'], 0.5
            elif 6 <= sides <= 10 and _circularity(hull) > 0.75:
                label, real, expected_fill = 'stop sign', p['stop_sign_height'], 0.83
            else:
                continue
            conf = float(np.clip(1.0 - abs(fill - expected_fill) / 0.35, 0.0, 1.0))
            conf = 0.5 + 0.5 * conf
            box = (x + x0, y + y0, w, h)
            out.append(Found(label, conf, self._distance(real, h, box, depth),
                             (box[0] + w / 2.0) / img_w, w / float(img_w), '', box, float(h)))
        return out

    def _detect_lights(self, hsv, depth):
        p = self.p
        img_w = hsv.shape[1]
        x0, x1, y0, y1 = _roi(hsv.shape, p['light_roi'])
        sub = hsv[y0:y1, x0:x1]
        masks = {
            'red': (self._range(sub, 'light_red_hsv_low_1', 'light_red_hsv_high_1')
                    | self._range(sub, 'light_red_hsv_low_2', 'light_red_hsv_high_2')),
            'yellow': self._range(sub, 'light_yellow_hsv_low', 'light_yellow_hsv_high'),
            'green': self._range(sub, 'light_green_hsv_low', 'light_green_hsv_high'),
        }
        best = None
        for color, mask in masks.items():
            # no morphological opening here: lamps are only ~10 px across at
            # 1.5 m and opening would eat their edges (and the distance)
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in contours:
                area = cv2.contourArea(cnt)
                if not p['light_min_area'] <= area <= p['light_max_area']:
                    continue
                circ = _circularity(cnt)
                if circ < p['light_min_circularity']:
                    continue
                if best is None or area > best[1]:
                    best = (color, area, circ, cv2.boundingRect(cnt),
                            2.0 * cv2.minEnclosingCircle(cnt)[1])
        if best is None:
            return []
        color, area, circ, (x, y, w, h), size = best
        size = float(size)
        box = (x + x0, y + y0, w, h)
        conf = float(np.clip(0.4 + 0.6 * circ, 0.0, 1.0))
        return [Found('traffic light', conf, self._distance(p['light_lens_diameter'], size, box, depth),
                      (box[0] + w / 2.0) / img_w, w / float(img_w), color, box, size)]

    def _debug(self, bgr, found):
        vis = bgr.copy()
        for roi_key, col in (('sign_roi', (0, 0, 200)), ('light_roi', (0, 200, 200))):
            x0, x1, y0, y1 = _roi(vis.shape, self.p[roi_key])
            cv2.rectangle(vis, (x0, y0), (x1 - 1, y1 - 1), col, 1)
        for f in found:
            x, y, w, h = f.box
            cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 255, 0), 2)
            text = f'{f.label} {f.light_color} {f.distance:.2f}m {f.size_px:.0f}px'
            cv2.putText(vis, text, (x, max(12, y - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1)
        return vis
