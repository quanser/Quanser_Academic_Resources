'''
Ground-plane homography for the lane detector from one image of a straight lane.

No tape marks needed. Park the car straight, in the middle of a straight lane,
so the yellow center line and the white edge line run away from the camera.
From that image:

  1. both lines are fitted in the lower part of the image;
  2. where they meet (the vanishing point) gives the camera's pitch and yaw;
  3. the known lane width gives the camera height;
  4. with the camera intrinsics and its position on the car this gives the
     homography image pixel -> base_link metres (x forward from the rear axle,
     y to the left), the same convention lane_detector uses.

Assumptions: flat floor, camera roll about zero, car parallel to the lane while
calibrating, intrinsics roughly right (CAMERAS below). camera_x / camera_y (lens
position from the rear axle center) only shift the result and are measured with
a ruler.

Lens distortion: the front CSI camera has a wide-angle lens with strong barrel
distortion, so a homography only holds after undistorting. Undistorter maps raw
camera pixels to an undistorted image with camera matrix K_new; the homography
the calibrator finds, and the lane detector uses, is from THAT undistorted image
to the ground. All three nodes build the same Undistorter from the same
`camera`, `camera_matrix`, `distortion` and `undistort_alpha` parameters.

Pure numpy/OpenCV so it can be tested without ROS.
'''

import numpy as np
import cv2


DEFAULTS = {
    'yellow_hsv_low': [15, 80, 80],
    'yellow_hsv_high': [40, 255, 255],
    'white_hsv_low': [0, 0, 170],
    'white_hsv_high': [179, 60, 255],
    'roi_top': 0.45,        # fraction of image height: only rows below this are used
    'min_line_pixels': 150,
    # 'edge': the lane's right boundary is where the black road meets white
    # (a white area or the inner edge of a white stripe). 'band': middle of a
    # painted white stripe.
    'white_line_mode': 'edge',
}


# Camera presets: intrinsic matrix (row major), OpenCV distortion
# [k1, k2, p1, p2, k3] and the image size they were calibrated at.
CAMERAS = {
    # QCar front CSI camera at 820x410, from the Image Interpretation skills
    # activity lab guide (reference calibration; each camera differs slightly)
    'csi': {
        'camera_matrix': [495.84, 0.0, 408.03,
                          0.0, 454.60, 181.21,
                          0.0, 0.0, 1.0],
        'distortion': [-0.57513, 0.37175, -0.00489, -0.00277, -0.11136],
        'size': (820, 410),
        'topic': '/camera/csi_image',
        # lens position from the rear axle center, from the QCar frame definitions
        # (hal.products.qcar: csi_front 0.193 m ahead of the body center, which is
        # 0.130 m ahead of the rear axle). Measure yours.
        'camera_x': 0.32,
        # Yellow as this camera sees it: its image has a magenta cast, so the
        # yellow dashes come out orange. Measured on the SDCS mat 2026-12-18:
        # hue 9-16, saturation 78-125, value 180-232 (5th-95th percentile); the
        # road is hue 160 / value 74, the white wall saturation 58.
        'yellow_hsv_low': [5, 65, 120],
        'yellow_hsv_high': [30, 255, 255],
    },
    # Intel RealSense D435 colour at 640x480: rectilinear, no undistortion needed
    'realsense': {
        'camera_matrix': [615.0, 0.0, 320.0,
                          0.0, 615.0, 240.0,
                          0.0, 0.0, 1.0],
        'distortion': [0.0, 0.0, 0.0, 0.0, 0.0],
        'size': (640, 480),
        'topic': '/camera/color_image',
        'camera_x': 0.20,
        'yellow_hsv_low': [15, 80, 80],
        'yellow_hsv_high': [40, 255, 255],
    },
}


# Yellow after white balance (WhiteBalance): the same for every camera, since
# the correction removes each camera's colour cast. Measured on CSI images of the
# SDCS mat 2026-12-18 after gray-world balance: the yellow line hue 20-38 (it
# was 9-16 before), saturation 72-250; the road saturation drops from 86 to 16.
CORRECTED_YELLOW = {
    'yellow_hsv_low': [15, 60, 90],
    'yellow_hsv_high': [42, 255, 255],
}


def colour_defaults(camera, corrected=False):
    '''DEFAULTS with the camera's own colour thresholds (yellow per camera), or
    the thresholds for a white-balanced image (corrected=True).'''
    out = dict(DEFAULTS)
    if corrected:
        out.update({k: list(v) for k, v in CORRECTED_YELLOW.items()})
        return out
    for key in ('yellow_hsv_low', 'yellow_hsv_high'):
        if key in CAMERAS.get(camera, {}):
            out[key] = list(CAMERAS[camera][key])
    return out


class WhiteBalance:
    '''Gray-world white balance with slowly adapting gains.

    The ground in front of the car is mostly black road and white mat, both
    neutral, so the average colour of the bird's-eye view should be grey. The
    gains that make it grey remove the camera's colour cast (the CSI camera's
    magenta, which turns the yellow paint orange). Saturated paint, clipped
    pixels and the black border outside the camera's view are left out of the
    average, and the gains follow it slowly (rate per frame) so one frame with a
    lot of yellow does not shift the colours.'''

    def __init__(self, rate=0.2, max_gain=2.0):
        self.rate = float(rate)
        self.max_gain = float(max_gain)
        self.gains = None       # B, G, R

    def reset(self):
        self.gains = None

    def update(self, img, mask=None):
        '''Update the gains from the pixels of img (BGR uint8) where mask is set.'''
        px = img.reshape(-1, 3) if mask is None else img[mask > 0]
        if len(px) < 200:
            return self.gains
        px = px.astype(np.float32)
        hi, lo = px.max(axis=1), px.min(axis=1)
        # not clipped, not the black border, not strongly coloured (paint)
        keep = (hi < 250) & (hi > 15) & ((hi - lo) < 0.5 * hi + 20)
        if keep.sum() < 200:
            return self.gains
        mean = px[keep].mean(axis=0)
        g = np.clip(mean.mean() / np.maximum(mean, 1.0), 1.0 / self.max_gain, self.max_gain)
        self.gains = g if self.gains is None else (1.0 - self.rate) * self.gains + self.rate * g
        return self.gains

    def apply(self, img):
        if self.gains is None:
            return img
        lut = np.clip(np.arange(256, dtype=np.float32)[None, :] * self.gains[:, None], 0, 255).astype(np.uint8)
        out = np.empty_like(img)
        for c in range(3):
            out[..., c] = cv2.LUT(img[..., c], lut[c])
        return out


def source_density(mx, my):
    '''Source image pixels per output pixel (area) for cv2.remap maps; 0 where the
    map is invalid (-1). Used to pick, per BEV pixel, the camera that sees that
    piece of ground in more detail.'''
    mx = mx.astype(np.float64)
    my = my.astype(np.float64)
    dxr, dxc = np.gradient(mx)
    dyr, dyc = np.gradient(my)
    dens = np.abs(dxc * dyr - dxr * dyc)
    invalid = (mx < 0) | (my < 0)
    # gradients next to invalid pixels are meaningless
    invalid = cv2.dilate(invalid.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    dens[invalid] = 0.0
    return dens


def camera_model(camera='csi', camera_matrix=None, distortion=None):
    '''(K 3x3, distortion (5,), calibration size (w, h)) for a preset, with
    optional overrides (empty or [0.0] = use the preset).'''
    if camera not in CAMERAS:
        raise ValueError(f"camera must be one of {sorted(CAMERAS)}, got '{camera}'")
    preset = CAMERAS[camera]
    K = camera_matrix if camera_matrix is not None and len(camera_matrix) == 9 else preset['camera_matrix']
    d = distortion if distortion is not None and len(distortion) in (4, 5) else preset['distortion']
    d = list(d) + [0.0] * (5 - len(d))   # [k1, k2, p1, p2] -> [k1, k2, p1, p2, 0]
    return (np.array(K, dtype=float).reshape(3, 3), np.array(d, dtype=float), tuple(preset['size']))


def _distort_normalized(x, y, d):
    '''OpenCV distortion model on normalized coordinates. Returns (xd, yd, ok):
    ok is False where the radial polynomial has folded over (beyond the lens'
    field of view the model wraps around and would show ghost image content).'''
    k1, k2, p1, p2, k3 = d[:5]
    r2 = x * x + y * y
    radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
    xd = x * radial + 2.0 * p1 * x * y + p2 * (r2 + 2.0 * x * x)
    yd = y * radial + p1 * (r2 + 2.0 * y * y) + 2.0 * p2 * x * y
    # d(r * radial)/dr > 0 while the mapping is still one to one
    slope = 1.0 + 3.0 * k1 * r2 + 5.0 * k2 * r2 * r2 + 7.0 * k3 * r2 * r2 * r2
    ok = (slope > 0.05) & (radial > 0.0)
    return xd, yd, ok


def _monotonic_r2(d):
    '''Largest r^2 (undistorted, normalized) where the radial mapping is one to one.'''
    r2 = np.linspace(0.0, 25.0, 25001)
    k1, k2, _, _, k3 = d[:5]
    slope = 1.0 + 3.0 * k1 * r2 + 5.0 * k2 * r2 * r2 + 7.0 * k3 * r2 * r2 * r2
    bad = np.flatnonzero(slope <= 0.05)
    return float(r2[bad[0]]) if len(bad) else float(r2[-1])


def _undistort_radius(rd, d):
    '''Undistorted normalized radius whose distorted radius is rd (radial terms
    only), within the one-to-one part of the model. Beyond the fold radius the
    model cannot represent the lens; the fold radius is returned.'''
    k1, k2, _, _, k3 = d[:5]
    r_hi = np.sqrt(_monotonic_r2(d))
    f = lambda r: r * (1.0 + k1 * r * r + k2 * r ** 4 + k3 * r ** 6)  # noqa: E731
    if f(r_hi) <= rd:
        return float(r_hi)
    lo, hi = 0.0, r_hi
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if f(mid) < rd else (lo, mid)
    return 0.5 * (lo + hi)


class Undistorter:
    '''Raw camera image -> undistorted image with camera matrix K_new.

    K_new keeps the principal point and scales the focal lengths so the raw
    image's bottom-centre pixel stays on the bottom row (alpha = 1, keeps the
    nearest visible ground) or keeps them (alpha = 0, crops the bottom). Raw
    pixels beyond the lens model's fold radius (the outer corners of the CSI
    image with the reference calibration) cannot be undistorted and stay black. The
    homography is defined on the undistorted image, so every node using it must
    use the same alpha. With zero distortion this is a no-op and K_new = K.'''

    def __init__(self, K, dist, calib_size, alpha=1.0):
        self.K_calib = np.asarray(K, dtype=float)
        self.dist = np.asarray(dist, dtype=float)
        self.calib_size = tuple(int(v) for v in calib_size)
        self.alpha = float(np.clip(alpha, 0.0, 1.0))
        self.identity = not np.any(np.abs(self.dist) > 0)
        self.size = None
        self.K = None        # raw camera matrix at the current image size
        self.K_new = None    # camera matrix of the undistorted image
        self._maps = None

    def setup(self, w, h):
        '''(Re)build for an image size; scales K if the camera runs at another resolution.'''
        if self.size == (w, h):
            return
        sx, sy = w / float(self.calib_size[0]), h / float(self.calib_size[1])
        K = self.K_calib.copy()
        K[0, :] *= sx
        K[1, :] *= sy
        self.K, self.size, self._maps = K, (w, h), None
        if self.identity:
            self.K_new = K.copy()
            return
        # Undistorting pushes the raw image's bottom edge below the bottom row
        # (barrel distortion). Shrink the focal lengths so the bottom-centre raw
        # pixel stays on the bottom row (alpha = 1) and the nearest visible ground
        # is kept; alpha = 0 keeps the focal lengths and crops it.
        rd = (h - 1 - K[1, 2]) / K[1, 1]               # raw normalized radius straight down
        ru = _undistort_radius(rd, self.dist)
        reach = ru / rd if rd > 1e-6 else 1.0
        scale = 1.0 / (1.0 + self.alpha * (max(reach, 1.0) - 1.0))
        K_new = K.copy()
        K_new[0, 0] *= scale
        K_new[1, 1] *= scale
        self.K_new = K_new

    def distort_points(self, pts):
        '''Undistorted pixels (K_new) (N, 2) -> raw pixels, and a validity mask.'''
        pts = np.asarray(pts, dtype=np.float64).reshape(-1, 2)
        if self.identity:
            return pts.copy(), np.ones(len(pts), bool)
        x = (pts[:, 0] - self.K_new[0, 2]) / self.K_new[0, 0]
        y = (pts[:, 1] - self.K_new[1, 2]) / self.K_new[1, 1]
        xd, yd, ok = _distort_normalized(x, y, self.dist)
        raw = np.stack([self.K[0, 0] * xd + self.K[0, 2], self.K[1, 1] * yd + self.K[1, 2]], 1)
        return raw, ok

    def remap_maps(self, und_pixels_x, und_pixels_y):
        '''cv2.remap maps that sample the raw image at the given undistorted pixel
        positions (any shape). Folded or off-image positions map to -1 (black).'''
        shape = np.shape(und_pixels_x)
        pts = np.stack([np.ravel(und_pixels_x), np.ravel(und_pixels_y)], 1)
        raw, ok = self.distort_points(pts)
        w, h = self.size
        ok &= (raw[:, 0] >= 0) & (raw[:, 0] <= w - 1) & (raw[:, 1] >= 0) & (raw[:, 1] <= h - 1)
        raw[~ok] = -1.0
        return (raw[:, 0].reshape(shape).astype(np.float32),
                raw[:, 1].reshape(shape).astype(np.float32))

    def undistort(self, img):
        '''Whole raw image -> undistorted image (same size).'''
        h, w = img.shape[:2]
        self.setup(w, h)
        if self.identity:
            return img
        if self._maps is None:
            u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
            self._maps = self.remap_maps(u, v)
        return cv2.remap(img, self._maps[0], self._maps[1], cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def project_ground(H_img2ground, xs, ys):
    '''Ground points (base_link metres) -> image pixels (u, v, ok). ok is False
    for points behind the camera. A homography's overall sign is arbitrary, so
    "in front" is judged against a point 5 m straight ahead.'''
    G = np.linalg.inv(np.asarray(H_img2ground, dtype=float))
    xs = np.asarray(xs, dtype=float)
    ys = np.asarray(ys, dtype=float)
    p = G @ np.stack([xs.ravel(), ys.ravel(), np.ones(xs.size)])
    ref = np.sign((G @ np.array([5.0, 0.0, 1.0]))[2]) or 1.0
    ok = p[2] * ref > 1e-9
    w = np.where(ok, p[2], 1.0)
    u = np.where(ok, p[0] / w, -1e6).reshape(xs.shape)
    v = np.where(ok, p[1] / w, -1e6).reshape(xs.shape)
    return u, v, ok.reshape(xs.shape)


def visible_range(H_img2ground, w, h, max_m_per_px=0.01):
    '''(x_near, x_far) in metres: ground x seen by the bottom image row at the
    image centre, and the x where one image row covers max_m_per_px of floor.
    Useful defaults for the lane detector's bev_x_min / bev_x_max.'''
    H = np.asarray(H_img2ground, dtype=float)

    def ground_x(v):
        g = H @ np.array([w / 2.0, v, 1.0])
        return g[0] / g[2] if abs(g[2]) > 1e-12 else np.inf

    x_near = ground_x(h - 1)
    x_far = x_near
    for v in np.arange(h - 2, 0, -1):
        x0, x1 = ground_x(v + 1), ground_x(v)
        if not (np.isfinite(x1) and x1 > x0) or x1 - x0 > max_m_per_px:
            break
        x_far = x1
    return float(x_near), float(x_far)


def intrinsics(fx, fy, cx, cy):
    return np.array([[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]])


def camera_rotation(pitch, yaw):
    '''Rotation car frame (x fwd, y left, z up) -> OpenCV camera frame
    (x right, y down, z forward) for a camera pitched down by `pitch` and
    turned left by `yaw` (radians), roll zero.'''
    R0 = np.array([[0.0, -1.0, 0.0], [0.0, 0.0, -1.0], [1.0, 0.0, 0.0]])
    cz, sz = np.cos(yaw), np.sin(yaw)
    cy, sy = np.cos(pitch), np.sin(pitch)
    Rz = np.array([[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]])
    Ry = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]])
    return R0 @ (Rz @ Ry).T


def ground_to_image(K, pitch, yaw, cam_pos):
    '''Homography ground (X, Y, 1) in base_link -> image pixel.'''
    R = camera_rotation(pitch, yaw)
    t = -R @ np.asarray(cam_pos, dtype=float)
    H = K @ np.column_stack([R[:, 0], R[:, 1], t])
    return H / H[2, 2]


def fit_lane_lines(bgr, params=None):  # noqa: C901
    '''Fit the yellow (left) and white (right) lane lines in the lower image.

    Returns (yellow, white, masks) where each line is (vx, vy, x0, y0) in pixels
    or None, and masks is a (yellow_mask, white_mask) pair for display. The
    points used for each fit are in fit_lane_lines.points after the call.'''
    p = dict(DEFAULTS)
    p.update(params or {})
    h, w = bgr.shape[:2]
    top = int(np.clip(p['roi_top'], 0.0, 0.95) * h)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    yellow = cv2.inRange(hsv, np.array(p['yellow_hsv_low'], np.uint8), np.array(p['yellow_hsv_high'], np.uint8))
    white = cv2.inRange(hsv, np.array(p['white_hsv_low'], np.uint8), np.array(p['white_hsv_high'], np.uint8))
    for m in (yellow, white):
        m[:top, :] = 0
    # right-hand traffic: yellow center line on the left half, white edge on the right
    yellow[:, w // 2 + w // 8:] = 0
    white[:, :w // 2 - w // 8] = 0
    white = cv2.bitwise_and(white, cv2.bitwise_not(yellow))

    x_white_min = w // 2 - w // 8

    def band_points(mask):
        # centre of the painted band on each row; rows where the band touches
        # the image edge are cut off on one side and would bias the fit
        pts = []
        for v in range(top, h):
            xs = np.flatnonzero(mask[v])
            if len(xs) < 2 or xs[0] == 0 or xs[-1] == w - 1:
                continue
            runs = np.split(xs, np.flatnonzero(np.diff(xs) > 2) + 1)
            run = max(runs, key=len)
            if len(run) >= 2:
                pts.append((0.5 * (run[0] + run[-1]), v))
        return pts

    def edge_points(mask):
        # first white pixel to the right of the road on each row
        pts = []
        for v in range(top, h):
            xs = np.flatnonzero(mask[v])
            if len(xs) == 0 or xs[0] <= x_white_min:
                continue   # white reaches the search limit: no clear road edge on this row
            if xs[0] >= w - 1:
                continue
            pts.append((float(xs[0]), v))
        return pts

    def fit(mask, points_fn):
        if int(np.count_nonzero(mask)) < p['min_line_pixels']:
            return None, []
        pts = np.array(points_fn(mask), dtype=np.float32)
        if len(pts) < 10:
            return None, []
        # fit, drop outliers (stray marks, the wall behind the mat), fit again
        for _ in range(3):
            vx, vy, x0, y0 = cv2.fitLine(pts, cv2.DIST_HUBER, 0, 0.01, 0.01).flatten()
            resid = np.abs((pts[:, 0] - x0) * vy - (pts[:, 1] - y0) * vx)
            keep = resid < max(4.0, 2.5 * float(np.median(resid)))
            if keep.all() or keep.sum() < 10:
                break
            pts = pts[keep]
        if vy > 0:   # point up the image, away from the car
            vx, vy = -vx, -vy
        return (float(vx), float(vy), float(x0), float(y0)), pts

    y_line, y_pts = fit(yellow, band_points)
    w_line, w_pts = fit(white, edge_points if p['white_line_mode'] == 'edge' else band_points)
    fit_lane_lines.points = (y_pts, w_pts)
    return y_line, w_line, (yellow, white)



def _intersect(l1, l2):
    a = np.array([[l1[0], -l2[0]], [l1[1], -l2[1]]])
    if abs(np.linalg.det(a)) < 1e-9:
        return None
    s = np.linalg.solve(a, np.array([l2[2] - l1[2], l2[3] - l1[3]]))
    return np.array([l1[2] + s[0] * l1[0], l1[3] + s[0] * l1[1]])


def _ground_point(K_inv, R, cam_pos, u, v):
    '''Pixel -> ground (X, Y) for a camera at cam_pos (z = height).'''
    d = R.T @ (K_inv @ np.array([u, v, 1.0]))
    if d[2] >= -1e-9:
        return None   # at or above the horizon
    s = -cam_pos[2] / d[2]
    g = np.asarray(cam_pos) + s * d
    return g[:2]


def homography_from_lane(yellow, white, lane_width, K, camera_x, camera_y, image_height):
    '''Image -> ground homography from two fitted lane lines.

    Returns (H_img2ground, info) or raises ValueError with the reason.'''
    if yellow is None or white is None:
        raise ValueError('both lane lines must be visible (yellow left, white right)')
    vp = _intersect(yellow, white)
    if vp is None:
        raise ValueError('the lines are parallel in the image; is the camera looking at the floor?')
    K_inv = np.linalg.inv(K)
    r = K_inv @ np.array([vp[0], vp[1], 1.0])
    r /= np.linalg.norm(r)
    if r[2] <= 0:
        raise ValueError('vanishing point is behind the camera; check the line fits')
    yaw = float(np.arcsin(np.clip(r[0], -1.0, 1.0)))
    pitch = float(np.arctan2(-r[1], r[2]))
    R = camera_rotation(pitch, yaw)

    # lane width at height 1 m, from several rows on both lines
    rows = np.linspace(max(vp[1] + 0.25 * (image_height - vp[1]), 0), image_height - 1, 8)

    def on_line(line, v):
        vx, vy, x0, y0 = line
        return x0 + (v - y0) * vx / vy

    unit = [camera_x, camera_y, 1.0]
    gl, gr = [], []
    for v in rows:
        a = _ground_point(K_inv, R, unit, on_line(yellow, v), v)
        b = _ground_point(K_inv, R, unit, on_line(white, v), v)
        if a is not None and b is not None:
            gl.append(a)
            gr.append(b)
    if len(gl) < 3:
        raise ValueError('not enough of the lines is below the horizon')
    gl, gr = np.array(gl), np.array(gr)
    # distance between the two (parallel) ground lines
    direction = np.mean(np.diff(gl, axis=0), axis=0)
    direction /= np.linalg.norm(direction)
    if direction[0] < 0:
        direction = -direction        # point forward, away from the car
    normal = np.array([-direction[1], direction[0]])   # points left
    width_at_1m = float(np.mean((gl - gr) @ normal))
    if width_at_1m <= 1e-6:
        raise ValueError('yellow line is not left of the white line on the ground')
    height = lane_width / width_at_1m

    H_g2i = ground_to_image(K, pitch, yaw, [camera_x, camera_y, height])
    H = np.linalg.inv(H_g2i)
    H /= H[2, 2]
    info = {
        'pitch_deg': np.degrees(pitch),
        'yaw_deg': np.degrees(yaw),
        'height_m': height,
        'vanishing_point': vp.tolist(),
    }
    return H, info
