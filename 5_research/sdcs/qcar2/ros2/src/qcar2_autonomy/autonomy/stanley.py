'''
Stanley path tracking controller for the QCar 2 (numpy only, testable without ROS).

Reference: G. M. Hoffmann, C. J. Tomlin, M. Montemerlo, S. Thrun, "Autonomous
Automobile Trajectory Tracking for Off-Road Driving: Controller Design,
Experimental Validation and Racing", American Control Conference, 2007.

The steering angle is computed at the FRONT axle, from the path point nearest
to it:

    delta = (theta_path - theta)                  heading error
          + atan(-k * e / (k_soft + v))           cross-track error
          + ff * atan(L * kappa)                  optional curvature feedforward

    e      signed distance of the front axle from the path, + = left of it
    kappa  path curvature just ahead, + = turning left
    v      measured speed [m/s]

Because the heading error is measured at the front axle, it already contains
the turn: on a circle of radius r, the path heading at the front axle leads the
car's heading by about L / r, which is the steering angle the turn needs. So the
plain law steers into a turn without first building up an error, and the
feedforward is off by default (ff = 0). With ff = 1 the turn is counted twice
and the car cuts the inside of curves (by about 10 cm on the SDCS map in
simulation).

The cross-track term keeps correcting until the front axle is back on the path,
so wheels that turn less than commanded only cost a small error (about 1 cm in
simulation with wheels at 75 % of the command, against about 5 cm for the pure
pursuit controller).

The caller adds yaw-rate damping and the steering limit.
'''

import numpy as np


def wrap(a):
    return (a + np.pi) % (2.0 * np.pi) - np.pi


def path_heading(wpx, wpy, i, half_window=5):
    '''Heading of the path at index i, from the points half_window either side.'''
    n = len(wpx)
    a = max(0, i - half_window)
    b = min(n - 1, i + half_window)
    if b == a:
        a, b = max(0, b - 1), min(n - 1, a + 1)
    return float(np.arctan2(wpy[b] - wpy[a], wpx[b] - wpx[a]))


def index_ahead(wpx, wpy, i, length):
    """First index whose arc length from index i is at least `length` metres."""
    n = len(wpx)
    if i >= n - 1 or length <= 0.0:
        return min(i, n - 1)
    seg = np.hypot(np.diff(wpx[i:]), np.diff(wpy[i:]))
    s = np.cumsum(seg)
    k = int(np.searchsorted(s, length))
    return min(n - 1, i + 1 + k)


def path_curvature(wpx, wpy, i, length):
    """Mean signed curvature [1/m] over the next `length` metres after index i
    (heading change divided by arc length)."""
    j = index_ahead(wpx, wpy, i, length)
    if j - i < 2:
        return 0.0
    h0 = path_heading(wpx, wpy, i, 2)
    h1 = path_heading(wpx, wpy, j, 2)
    s = float(np.sum(np.hypot(np.diff(wpx[i:j + 1]), np.diff(wpy[i:j + 1]))))
    return float(wrap(h1 - h0) / s) if s > 1e-6 else 0.0


def nearest_index(wpx, wpy, x, y, i_prev, back=20, forward=200):
    '''Index of the path point nearest (x, y), searched in a window around the
    previous index so the car never jumps to another part of a path that
    passes close to itself.'''
    n = len(wpx)
    a = max(0, i_prev - back)
    b = min(n, i_prev + forward)
    d2 = (wpx[a:b] - x) ** 2 + (wpy[a:b] - y) ** 2
    return int(a + np.argmin(d2))


def cross_track(wpx, wpy, i, x, y, heading):
    '''Signed distance of (x, y) from the path at index i, + = left of it.'''
    dx, dy = x - wpx[i], y - wpy[i]
    return float(-np.sin(heading) * dx + np.cos(heading) * dy)


def stanley_angle(heading_error, cross_track_error, speed, curvature, wheelbase,
                  gain, softening, curvature_ff):
    '''Stanley steering angle [rad] before damping, gain and limits.'''
    ff = curvature_ff * np.arctan(wheelbase * curvature)
    fb = np.arctan2(-gain * cross_track_error, softening + abs(speed))
    return float(ff + wrap(heading_error) + fb)
