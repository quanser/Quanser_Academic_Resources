'''
Camera-based position correction for the path follower (numpy only, testable
without ROS).

The SLAM pose is placed in SDCS road map coordinates from the start pose, so an
error in where the car was placed at the start (or slow SLAM drift) shifts every
pose by the same amount. On a straight road the camera measures that shift
directly: it sees where the lane center really is relative to the car, and the
map says where the path should be relative to the car. Their difference, across
the road, is the position error.

This module keeps a 2D offset (dx, dy) in map coordinates that the path follower
adds to the SLAM pose. A small Kalman filter estimates it:

    state       x = (dx, dy), covariance P
    prediction  P += q^2 * distance driven         (slow drift allowed)
    measurement z = n . x                           n = the road's left normal
                    (the camera only sees across the road, so a vertical road
                    teaches dx and a horizontal one dy)

The offset that is applied moves toward the estimate at a limited rate, so a
correction never jerks the steering. A measurement is used only when it is
trustworthy (straight road, both lines, sane width and heading, consistent
for a while); see LaneAnchoredOffset.update for the list.
'''

import numpy as np


DEFAULTS = {
    'x_measure': 0.60,          # m ahead of the rear axle where lane and path are compared
    'min_confidence': 0.6,
    'nominal_width': 0.27,      # m, lane width on the mat
    'width_tolerance': 0.03,    # m
    'max_heading_diff': 0.087,  # rad (5 deg) between the camera's lane direction and the path's
    'max_path_turn': 0.08,      # rad of path heading change over the next straight_length
    'straight_length': 1.2,     # m of path ahead that must be straight
    'max_residual': 0.25,       # m; larger = probably the wrong line
    'min_speed': 0.1,           # m/s
    'consistent_time': 0.5,     # s of accepted measurements in a row before updating
    'consistent_std': 0.03,     # m, their spread must be below this
    'meas_sigma': 0.05,         # m, per measurement (frames are correlated, so not 2 cm)
    'drift_sigma': 0.01,        # m per sqrt(m driven)
    'initial_sigma': 0.15,      # m, start placement uncertainty
    'min_sigma': 0.02,          # m, the estimate never becomes more certain than this,
                                # so it keeps adapting (and recovers from a bad stretch)
    'max_offset': 0.30,         # m, limit on the offset
    'max_rate': 0.10,           # m/s, how fast the applied offset may change
}


def path_in_car_frame(wpx, wpy, i0, p, th, length, step=0.05):
    '''Path points from index i0 forward over `length` metres, every `step`
    metres, in the car frame (x forward from the rear axle, y left).'''
    n = len(wpx)
    if n < 2 or i0 >= n - 1:
        return np.zeros(0), np.zeros(0)
    seg_x = np.asarray(wpx[i0:], dtype=float)
    seg_y = np.asarray(wpy[i0:], dtype=float)
    s = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(seg_x), np.diff(seg_y)))])
    s_q = np.arange(0.0, min(length, s[-1]) + 1e-9, step)
    mx = np.interp(s_q, s, seg_x)
    my = np.interp(s_q, s, seg_y)
    c, si = np.cos(th), np.sin(th)
    dx, dy = mx - p[0], my - p[1]
    return c * dx + si * dy, -si * dx + c * dy


class LaneAnchoredOffset:

    def __init__(self, params=None):
        self.p = dict(DEFAULTS)
        if params:
            self.set_params(params)
        self.reset()

    def set_params(self, params):
        self.p.update({k: float(v) for k, v in params.items() if k in DEFAULTS})

    def reset(self):
        self.x = np.zeros(2)                       # estimated offset
        self.P = np.eye(2) * self.p['initial_sigma'] ** 2
        self.applied = np.zeros(2)                 # offset currently added to the pose
        self.buffer = []                           # (time, residual) of consecutive good measurements
        self.updates = 0
        self.last_residual = 0.0
        self.last_reason = 'no measurement yet'

    @property
    def sigma(self):
        return float(np.sqrt(max(self.P[0, 0], self.P[1, 1])))

    def predict(self, distance):
        if distance > 0.0:
            self.P += np.eye(2) * self.p['drift_sigma'] ** 2 * distance

    def step_applied(self, dt):
        '''Move the applied offset toward the estimate at max_rate.'''
        d = self.x - self.applied
        dist = float(np.hypot(*d))
        lim = self.p['max_rate'] * max(dt, 0.0)
        self.applied = self.x.copy() if dist <= lim else self.applied + d * (lim / dist)

    def _reject(self, reason):
        self.buffer.clear()
        self.last_reason = reason
        return False, reason

    def update(self, est, wpx, wpy, i_near, p_corrected, th, speed, now):
        '''One lane estimate. p_corrected is the SLAM pose plus self.applied (the
        pose the controller uses), i_near a path index near the car.
        Returns (updated, reason).'''
        q = self.p
        if est is None or not est.valid:
            return self._reject('no lane')
        if not (est.left_line_detected and est.right_line_detected):
            return self._reject('one line only')
        if est.confidence < q['min_confidence']:
            return self._reject('low confidence')
        if abs(est.lane_width - q['nominal_width']) > q['width_tolerance']:
            return self._reject(f'lane width {100 * est.lane_width:.0f} cm')
        if abs(speed) < q['min_speed']:
            return self._reject('not moving')
        xm = q['x_measure']
        if not est.x_min <= xm <= est.x_max:
            return self._reject('measure point outside the camera range')

        # the path near the car, in the car frame, starting a little behind it
        i0 = max(0, int(i_near) - 30)
        cx, cy = path_in_car_frame(wpx, wpy, i0, p_corrected, th, q['straight_length'] + 0.6)
        ahead = cx >= -0.05
        cx, cy = cx[ahead], cy[ahead]
        if len(cx) < 5 or cx[-1] < xm + 0.1:
            return self._reject('path ends')
        # straight road: heading change along the path ahead
        h = np.arctan2(np.diff(cy), np.diff(cx))
        n_straight = max(2, int(q['straight_length'] / 0.05))
        hs = np.unwrap(h[:n_straight])
        if np.ptp(hs) > q['max_path_turn']:
            return self._reject('path turns')
        if np.any(np.diff(cx) <= 0):
            return self._reject('path not ahead')
        y_path = float(np.interp(xm, cx, cy))
        k = int(np.clip(np.searchsorted(cx, xm), 1, len(cx) - 1))
        dir_path = float(np.arctan2(cy[k] - cy[k - 1], cx[k] - cx[k - 1]))
        dir_lane = float(np.arctan(est.c1 + 2.0 * est.c2 * xm))
        if abs(dir_lane - dir_path) > q['max_heading_diff']:
            return self._reject(f'heading differs {np.degrees(dir_lane - dir_path):+.0f} deg')
        y_lane = float(est.c0 + est.c1 * xm + est.c2 * xm * xm)
        r = y_lane - y_path            # + = the lane is left of where the map says
        if abs(r) > q['max_residual']:
            return self._reject(f'residual {100 * r:+.0f} cm (wrong line?)')

        # consistency over consistent_time
        self.buffer = [(t, v) for t, v in self.buffer if now - t <= q['consistent_time'] + 0.2]
        self.buffer.append((now, r))
        span = now - self.buffer[0][0]
        if span < q['consistent_time'] or len(self.buffer) < 5:
            self.last_reason = 'checking consistency'
            return False, self.last_reason
        if np.std([v for _, v in self.buffer]) > q['consistent_std']:
            self.buffer = self.buffer[-1:]
            return self._reject('measurements inconsistent')

        # Kalman update along the ROAD's left normal (map frame; the lane and the
        # path are parallel, so their distance is measured across the road, not
        # across the car). Using the car's heading instead leaks a few degrees of
        # the unobserved along-road direction into the update, which the filter
        # then uses to explain the residual and runs away. If the car is really
        # d to the left of the corrected pose, the lane appears d to the right:
        # r = -d. Measurement of the total offset along n:
        road = th + dir_path
        n = np.array([-np.sin(road), np.cos(road)])
        z = float(n @ self.applied) - r
        S = float(n @ self.P @ n) + q['meas_sigma'] ** 2
        K = (self.P @ n) / S
        self.x = self.x + K * (z - float(n @ self.x))
        self.P = (np.eye(2) - np.outer(K, n)) @ self.P
        self.P = 0.5 * (self.P + self.P.T)
        floor = self.p['min_sigma'] ** 2
        if float(n @ self.P @ n) < floor:      # keep adapting across the road
            self.P += np.outer(n, n) * (floor - float(n @ self.P @ n))
        norm = float(np.hypot(*self.x))
        if norm > q['max_offset']:
            self.x *= q['max_offset'] / norm
        self.updates += 1
        self.last_residual = r
        self.last_reason = 'updated'
        return True, 'updated'
