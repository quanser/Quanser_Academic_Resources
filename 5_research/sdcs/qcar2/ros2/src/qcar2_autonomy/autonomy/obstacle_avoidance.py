r'''
LiDAR obstacle avoidance for the QCar 2 path follower (numpy only, testable
without ROS).

The LiDAR points are projected onto the route: every point gets s, the distance
along the route, and d, its sideways distance from it (+ = left). A cluster of
points in the car's own lane ahead is an obstacle. If the passing lane beside it
is free, the route the controller tracks is shifted sideways by `pass_offset`
(one lane, 0.27 m on the SDCS map) over a smooth ramp, held there past the
obstacle and ramped back:

    offset
      D |            ___________________
        |          /                     \
      0 |_________/                       \__________   s (along the route)
                 s0   s1   obstacle   s2   s3
                 ramp  margin      margin  ramp

The shift is a function of s, so it stays fixed on the road while the car
drives through it, and the controller (Stanley or pure pursuit) simply follows
the shifted route. It works on straights and in curves.

If the passing lane is not free, the car stops where it still has room to pull
out (one ramp plus margin before the obstacle) and passes as soon as the lane
clears. An object that appears too close to pass stops the car; it waits until
the object goes away or the passing lane is free and there is room.

Safety stop at any time: points on the route being driven (shifted or not)
within `emergency_gap` of the front bumper stop the car.

Assumes static obstacles. A slow car ahead is treated like a parked one and
passed when the other lane is free.
'''

import numpy as np

DEFAULTS = {
    'detect_distance': 2.0,        # m ahead of the front axle along the route
    'corridor_half_width': 0.13,   # m either side of the route: an object here is in our lane
    'pass_offset': 0.27,           # m sideways to pass (+ = left lane), one SDCS lane
    'car_half_width': 0.10,        # m, QCar 2 body
    'side_clearance': 0.06,        # m kept between the body and the obstacle while passing
    'ramp_length': 1.0,            # m of route for the lane change (needs ~0.85 m at 0.5 rad steering)
    'min_ramp_length': 0.7,        # m, shortest lane change allowed when the obstacle is already close
    'margin_before': 0.15,         # m, fully in the other lane this far before the obstacle
    'margin_after': 0.40,          # m past the obstacle before returning (car length)
    'min_points': 3,               # LiDAR points within 0.10 m of route for an obstacle
    'emergency_gap': 0.20,         # m from the front bumper: stop at once
    'speed_factor': 0.6,           # speed while an obstacle is ahead or passing
    'bumper_ahead_of_front_axle': 0.085,   # m (QCar 2: bumper 0.34 m ahead of the rear axle)
}


def cosine_ramp(u):
    '''0 at u <= 0, 1 at u >= 1, smooth (zero slope) at both ends.'''
    u = np.clip(u, 0.0, 1.0)
    return 0.5 - 0.5 * np.cos(np.pi * u)


class RouteFrame:
    '''Arc length and left normals of a route given as a 2 x N array.'''

    def __init__(self, wp):
        wp = np.asarray(wp, dtype=float)
        self.x = wp[0].copy()
        self.y = wp[1].copy()
        n = len(self.x)
        ds = np.hypot(np.diff(self.x), np.diff(self.y)) if n > 1 else np.zeros(0)
        self.s = np.concatenate([[0.0], np.cumsum(ds)])
        if n > 1:
            hx = np.gradient(self.x)
            hy = np.gradient(self.y)
            norm = np.maximum(np.hypot(hx, hy), 1e-9)
            self.nx, self.ny = -hy / norm, hx / norm
        else:
            self.nx, self.ny = np.zeros(n), np.ones(n)

    def __len__(self):
        return len(self.x)

    def project(self, px, py, i0, i1, step=4, margin=0.6):
        '''s and d of points (px, py) against the route between indices i0..i1.
        Points whose nearest route point is at either end of that window, or
        farther than `margin` from the window's bounding box, get valid = False.
        The nearest point is searched every `step` route points (1 cm apart) and
        refined along the tangent.'''
        px = np.asarray(px, dtype=float)
        py = np.asarray(py, dtype=float)
        n = len(self.x)
        i0 = int(np.clip(i0, 0, n - 1))
        i1 = int(np.clip(i1, i0 + 1, n))
        idx = np.arange(i0, i1, step)
        s_out = np.zeros(len(px))
        d_out = np.zeros(len(px))
        valid = np.zeros(len(px), dtype=bool)
        if len(idx) < 3 or len(px) == 0:
            return s_out, d_out, valid
        wx, wy = self.x[idx], self.y[idx]
        near = (px > wx.min() - margin) & (px < wx.max() + margin) \
            & (py > wy.min() - margin) & (py < wy.max() + margin)
        if not np.any(near):
            return s_out, d_out, valid
        s, d, ok = self._project(px[near], py[near], idx)
        s_out[near], d_out[near], valid[near] = s, d, ok
        return s_out, d_out, valid

    def _project(self, px, py, idx):
        dx = px[:, None] - self.x[idx][None, :]
        dy = py[:, None] - self.y[idx][None, :]
        k = np.argmin(dx * dx + dy * dy, axis=1)
        j = idx[k]
        rx, ry = px - self.x[j], py - self.y[j]
        tx, ty = self.ny[j], -self.nx[j]          # tangent = normal rotated right
        along = rx * tx + ry * ty
        s = self.s[j] + along
        d = rx * self.nx[j] + ry * self.ny[j]
        valid = (k > 0) & (k < len(idx) - 1)
        return s, d, valid


class ObstacleAvoider:
    '''Plans the sideways shift of the route. Call update() with every scan and
    offset(s) from the controller.'''

    def __init__(self, params=None):
        self.p = dict(DEFAULTS)
        if params:
            self.set_params(params)
        self.side = 'left'
        self.reset()

    def set_params(self, params):
        for key, value in params.items():
            if key in DEFAULTS:
                self.p[key] = type(DEFAULTS[key])(value)

    def reset(self):
        self.state = 'CLEAR'       # CLEAR, PASSING, BLOCKED, EMERGENCY
        self.plan = None           # (s0, s1, s2, s3, D)
        self.reason = ''
        self.factor = 1.0
        self.obstacle = None       # (s_start, s_end) of the obstacle being handled

    @property
    def active(self):
        return self.plan is not None

    def offset(self, s):
        '''Sideways shift of the route [m, + = left] at arc length(s) s.'''
        s = np.asarray(s, dtype=float)
        if self.plan is None:
            return np.zeros_like(s)
        s0, s1, s2, s3, D = self.plan
        up = cosine_ramp((s - s0) / max(1e-6, s1 - s0))
        down = 1.0 - cosine_ramp((s - s2) / max(1e-6, s3 - s2))
        return D * np.minimum(up, down)

    # region: helpers
    def _find_obstacle(self, s, d, s_from, s_to, centre):
        '''(s_start, s_end) of the first cluster of points within the corridor
        around `centre` (sideways), between s_from and s_to; None if there is none.'''
        p = self.p
        m = (np.abs(d - centre) < p['corridor_half_width']) & (s >= s_from) & (s <= s_to)
        ss = np.sort(s[m])
        if len(ss) < p['min_points']:
            return None
        n = int(p['min_points'])
        # first point that has n - 1 more points within 0.10 m after it
        ok = np.nonzero(ss[n - 1:] - ss[:len(ss) - n + 1] <= 0.10)[0]
        if len(ok) == 0:
            return None
        k = int(ok[0])
        start, end = ss[k], ss[k]
        for v in ss[k + 1:]:
            if v - end > 0.25:
                break
            end = v
        return float(start), float(end)

    def _band_count(self, s, d, D, s_from, s_to, skip_own_lane=False):
        '''Points in the strip the car's body takes when shifted by D, between s_from and s_to.
        skip_own_lane: leave out points in the car's own lane (the obstacle being passed,
        whose corners project into the strip in curves).'''
        p = self.p
        half = p['car_half_width'] + p['side_clearance']
        m = (np.abs(d - D) < half) & (s >= s_from) & (s <= s_to)
        if skip_own_lane:
            m &= np.abs(d) > p['corridor_half_width'] + 0.03
        return int(np.count_nonzero(m))

    def _sides(self):
        D = abs(self.p['pass_offset'])
        if self.side == 'right':
            return [-D]
        if self.side == 'auto':
            return [D, -D]
        return [D]
    # endregion

    def update(self, s, d, s_front):
        '''s, d: LiDAR points projected on the route (valid ones only).
        s_front: arc length of the front axle. Returns the speed factor (0 = stop).'''
        p = self.p
        s = np.asarray(s, dtype=float)
        d = np.asarray(d, dtype=float)
        s_bumper = s_front + p['bumper_ahead_of_front_axle']
        horizon = s_front + p['detect_distance']

        # emergency: anything on the route being driven right in front of the bumper
        here = self.offset(s)
        near = (np.abs(d - here) < p['car_half_width'] + 0.02) & (s > s_bumper - 0.02) \
            & (s < s_bumper + p['emergency_gap'])
        if np.count_nonzero(near) >= p['min_points']:
            self.state, self.reason, self.factor = 'EMERGENCY', 'object right in front of the car', 0.0
            return self.factor

        if self.plan is not None:
            s0, s1, s2, s3, D = self.plan
            # a longer obstacle than first seen: hold the shifted lane longer
            obs = self._find_obstacle(s, d, s_bumper - 0.5, s2 + 0.3, 0.0)
            if obs is not None and obs[0] <= s2 - p['margin_after'] + 0.30 and obs[1] + p['margin_after'] > s2:
                s2 = obs[1] + p['margin_after']
                s3 = s2 + p['ramp_length']
                self.plan = (s0, s1, s2, s3, D)
            if s_front > s3:
                self.plan, self.obstacle = None, None
                self.state, self.reason, self.factor = 'CLEAR', 'passed', 1.0
                return self.factor
            # something entered the passing lane just ahead (oncoming car): wait
            D_here = float(self.offset(s_front))
            if abs(D_here) > 0.02 and self._band_count(s, d, D, s_bumper - 0.05, s_bumper + 0.6,
                                                    skip_own_lane=True) >= p['min_points']:
                self.state, self.reason, self.factor = 'BLOCKED', 'passing lane blocked ahead', 0.0
                return self.factor
            self.state, self.reason = 'PASSING', f'passing on the {"left" if D > 0 else "right"}'
            self.factor = p['speed_factor']
            return self.factor

        obs = self._find_obstacle(s, d, s_bumper - 0.02, horizon, 0.0)
        if obs is None:
            self.obstacle = None
            self.state, self.reason, self.factor = 'CLEAR', '', 1.0
            return self.factor
        self.obstacle = obs
        start, end = obs
        s1 = start - p['margin_before']
        room = s1 - s_front                        # route left for the lane change
        ramp = min(p['ramp_length'], room)
        for D in self._sides():
            lo = max(s_bumper - 0.05, s1 - ramp)
            hi = end + p['margin_after'] + p['ramp_length']
            if ramp >= p['min_ramp_length'] and self._band_count(s, d, D, lo, hi) < p['min_points']:
                if room > p['ramp_length'] + 0.3:
                    # not yet: keep driving until the lane change has to start
                    self.state = 'APPROACH'
                    self.reason = f'obstacle {start - s_bumper:.2f} m ahead'
                    self.factor = p['speed_factor']
                    return self.factor
                s2 = end + p['margin_after']
                self.plan = (s1 - ramp, s1, s2, s2 + p['ramp_length'], D)
                self.state = 'PASSING'
                self.reason = f'passing on the {"left" if D > 0 else "right"}, obstacle {start - s_bumper:.2f} m ahead'
                self.factor = p['speed_factor']
                return self.factor

        # cannot pass (yet): stop where a full lane change still fits
        self.state = 'BLOCKED'
        if ramp < p['min_ramp_length']:
            self.reason = f'obstacle {start - s_bumper:.2f} m ahead, too close to pass'
            self.factor = 0.0
        else:
            self.reason = f'obstacle {start - s_bumper:.2f} m ahead, passing lane not free'
            spare = room - p['ramp_length']
            self.factor = float(np.clip(spare / 0.4, 0.0, 1.0)) * p['speed_factor']
        return self.factor


def scan_to_car_frame(ranges, angle_min, angle_increment, lidar_x, lidar_yaw,
                      r_min=0.12, r_max=3.0):
    '''LaserScan ranges -> points (x forward, y left) in the rear axle frame.
    Points inside the car's own body are dropped.'''
    r = np.asarray(ranges, dtype=float)
    a = angle_min + angle_increment * np.arange(len(r)) + lidar_yaw
    ok = np.isfinite(r) & (r > r_min) & (r < r_max)
    r, a = r[ok], a[ok]
    x = lidar_x + r * np.cos(a)
    y = r * np.sin(a)
    body = (x > -0.12) & (x < 0.36) & (np.abs(y) < 0.11)
    return x[~body], y[~body]
