'''
Behaviours for the QCar 2 behaviour planner.

Plain Python with no ROS imports, so the logic can be tested off the car
(see the behaviour planner node for the ROS wiring).

Every cycle the planner builds a Context from the latest sensor data and asks
each behaviour for a Request. A behaviour returns None when it has nothing to
say. The arbiter then combines the requests:

- the state reported is the request with the highest priority,
- the speed factor is the LOWEST factor of all requests (any behaviour can
  slow or stop the car, none can make it go faster than another wants),
- lane correction stays on only if no request turns it off.

When nobody asks for anything the car is in CRUISE: full speed, lane
correction on.

Priorities (higher wins the state name):
  100 PERCEPTION_LOST      detections stopped arriving
   90 MISSION_STOP         path complete: pick-up, drop-off or taxi hub
   80 OBSTACLE_STOP        object in the lane too close
   70 RED_LIGHT_*          red / yellow traffic light
   60 STOP_SIGN_*          full stop at a stop sign
   50 YIELD*               slow down at a yield sign, stop if a car is close
   40 OBSTACLE_FOLLOW      object in the lane ahead, slow down
   20 INTERSECTION         path turns sharply ahead, slow down, lane correction off
    0 CRUISE
'''

from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# data passed in and out
# ---------------------------------------------------------------------------

@dataclass
class DetectedObject:
    label: str
    confidence: float
    distance: float          # metres, 0 = unknown
    x_center: float = 0.5    # 0 left .. 1 right of the image
    light_color: str = ''


@dataclass
class Context:
    t: float                         # seconds, monotonic
    detections: list                 # list[DetectedObject] from the latest frame
    detections_age: float            # seconds since the latest Detections message
    speed: float = 0.0               # measured forward speed, m/s
    turn_ahead: float = 0.0          # heading change of the planned path ahead, rad
    path_complete: bool = False
    avoiding: bool = False           # path follower is driving around an obstacle (LiDAR)


@dataclass
class Request:
    state: str
    priority: int
    speed_factor: float = 1.0
    lane_correction: bool = True
    reason: str = ''


@dataclass
class Decision:
    state: str
    speed_factor: float
    lane_correction: bool
    reason: str
    active: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _nearest(detections, labels, min_conf, max_dist, lane_half_width=None):
    '''Nearest detection with one of `labels`, a known distance <= max_dist and,
    if lane_half_width is given, a box center within that of the image center.'''
    best = None
    for d in detections:
        if d.label not in labels or d.confidence < min_conf:
            continue
        if d.distance <= 0.0 or d.distance > max_dist:
            continue
        if lane_half_width is not None and abs(d.x_center - 0.5) > lane_half_width:
            continue
        if best is None or d.distance < best.distance:
            best = d
    return best


class Behaviour:
    '''Base class. Subclasses set `name`, `defaults` and implement update().'''

    name = 'behaviour'
    defaults = {}

    def __init__(self, params=None):
        self.p = dict(self.defaults)
        if params:
            self.p.update({k: v for k, v in params.items() if k in self.defaults})
        self.state = 'IDLE'
        self.state_t = 0.0

    def set_params(self, params):
        self.p.update({k: v for k, v in params.items() if k in self.defaults})

    def _go(self, state, t):
        self.state = state
        self.state_t = t

    def update(self, ctx):
        raise NotImplementedError


# ---------------------------------------------------------------------------
# behaviours
# ---------------------------------------------------------------------------

class PerceptionWatchdog(Behaviour):
    name = 'perception_watchdog'
    defaults = {
        'required': True,        # stop when the detector goes quiet
        'timeout': 1.0,          # s
        'speed_factor': 0.0,     # what to do when it does (0 = stop)
    }

    def update(self, ctx):
        if self.p['required'] and ctx.detections_age > self.p['timeout']:
            why = ('no detections received yet' if ctx.detections_age > 1e6
                   else f'no detections for {ctx.detections_age:.1f} s')
            return Request('PERCEPTION_LOST', 100, self.p['speed_factor'], True, why)
        return None


class MissionStop(Behaviour):
    '''The path follower has reached the end of its path (pick-up, drop-off or
    hub). The trip planner decides how long to wait and sends the next leg.'''
    name = 'mission_stop'
    defaults = {}

    def update(self, ctx):
        if ctx.path_complete:
            return Request('MISSION_STOP', 90, 0.0, True, 'path complete')
        return None


class ObstacleBehaviour(Behaviour):
    name = 'obstacle'
    defaults = {
        'labels': ['car', 'person'],
        'min_confidence': 0.5,
        'lane_half_width': 0.2,     # |x_center - 0.5| below this counts as in our lane
        'stop_distance': 0.45,      # m
        'slow_distance': 1.0,       # m
        'min_follow_factor': 0.3,
        'clear_time': 1.0,          # s without a blocking object before moving again
        # while the path follower drives around an obstacle in the other lane,
        # the object it passes is still in the camera; its LiDAR check stops
        # the car if the passing lane is blocked
        'ignore_while_avoiding': True,
    }

    def __init__(self, params=None):
        super().__init__(params)
        self.last_block_t = -1e9

    def update(self, ctx):
        p = self.p
        if ctx.avoiding and p['ignore_while_avoiding']:
            if self.state != 'IDLE':
                self._go('IDLE', ctx.t)
            return None
        obj = _nearest(ctx.detections, p['labels'], p['min_confidence'],
                       p['slow_distance'], p['lane_half_width'])

        if self.state == 'STOPPED':
            if obj is not None and obj.distance <= p['stop_distance'] + 0.1:
                self.last_block_t = ctx.t
            if ctx.t - self.last_block_t >= p['clear_time']:
                self._go('IDLE', ctx.t)
            else:
                return Request('OBSTACLE_STOP', 80, 0.0, True, 'object in lane, waiting for it to clear')

        if obj is None:
            return None
        if obj.distance <= p['stop_distance']:
            self.last_block_t = ctx.t
            self._go('STOPPED', ctx.t)
            return Request('OBSTACLE_STOP', 80, 0.0, True,
                           f'{obj.label} {obj.distance:.2f} m ahead')
        span = max(1e-3, p['slow_distance'] - p['stop_distance'])
        factor = (obj.distance - p['stop_distance']) / span
        factor = max(p['min_follow_factor'], min(1.0, factor))
        return Request('OBSTACLE_FOLLOW', 40, factor, True,
                       f'{obj.label} {obj.distance:.2f} m ahead')


class TrafficLightBehaviour(Behaviour):
    name = 'traffic_light'
    defaults = {
        'min_confidence': 0.5,
        'detect_distance': 1.5,         # m, start reacting
        'stop_distance': 0.9,           # m, stop when the light is this close
        'approach_speed_factor': 0.5,
        'yellow_commit_distance': 0.6,  # closer than this on yellow: keep going
        'green_confirm_time': 0.2,      # s of continuous green before moving
        'lost_timeout': 3.0,            # s without seeing the light while stopped: go
        'cooldown_time': 3.0,           # s ignoring lights after passing one
        'confirm_time': 0.3,            # s of continuous red/yellow before reacting,
                                        # so one bad frame cannot stop the car
    }

    def __init__(self, params=None):
        super().__init__(params)
        self.last_seen_t = -1e9
        self.green_since = None
        self.stop_seen_since = None

    def _must_stop(self, light):
        if light.light_color == 'red':
            return True
        if light.light_color == 'yellow':
            return light.distance > self.p['yellow_commit_distance']
        return False

    def update(self, ctx):
        p = self.p
        light = _nearest(ctx.detections, ['traffic light'], p['min_confidence'], p['detect_distance'])
        if light is not None:
            self.last_seen_t = ctx.t

        if self.state == 'COOLDOWN':
            if ctx.t - self.state_t >= p['cooldown_time']:
                self._go('IDLE', ctx.t)
            return None

        if self.state == 'IDLE':
            if light is not None and self._must_stop(light):
                if self.stop_seen_since is None:
                    self.stop_seen_since = ctx.t
                if ctx.t - self.stop_seen_since < p['confirm_time']:
                    return None
                self.stop_seen_since = None
                self._go('STOPPED' if light.distance <= p['stop_distance'] else 'APPROACH', ctx.t)
            else:
                self.stop_seen_since = None
                return None

        if self.state == 'APPROACH':
            if light is not None:
                if light.light_color == 'green':
                    self._go('IDLE', ctx.t)
                    return None
                if self._must_stop(light) and light.distance <= p['stop_distance']:
                    self._go('STOPPED', ctx.t)
            elif ctx.t - self.last_seen_t > p['lost_timeout']:
                self._go('IDLE', ctx.t)
                return None
            if self.state == 'APPROACH':
                return Request('RED_LIGHT_APPROACH', 70, p['approach_speed_factor'], True,
                               'red/yellow light ahead')

        # STOPPED
        if light is not None and light.light_color == 'green':
            if self.green_since is None:
                self.green_since = ctx.t
            if ctx.t - self.green_since >= p['green_confirm_time']:
                self.green_since = None
                self._go('COOLDOWN', ctx.t)
                return None
        elif light is not None:
            self.green_since = None
        if ctx.t - self.last_seen_t > p['lost_timeout']:
            self.green_since = None
            self._go('COOLDOWN', ctx.t)
            return Request('RED_LIGHT_LOST', 70, 1.0, True,
                           'light out of view while stopped, proceeding')
        return Request('RED_LIGHT_STOP', 70, 0.0, True, 'waiting for green')


class StopSignBehaviour(Behaviour):
    name = 'stop_sign'
    defaults = {
        'min_confidence': 0.6,
        'approach_distance': 1.2,       # m, start slowing
        'stop_distance': 0.55,          # m, stop here
        'approach_speed_factor': 0.5,
        'stopped_speed': 0.03,          # m/s, counts as a full stop
        'max_stopping_time': 2.0,       # s, start the hold anyway if speed never reads ~0
        'hold_time': 3.0,               # s of full stop
        'cooldown_time': 4.0,           # s ignoring stop signs after leaving one
        'lost_timeout': 0.6,            # s, sign gone from view while approaching
        'lost_stop_margin': 0.25,       # m, if it vanished this close to stop_distance, stop anyway
    }

    def __init__(self, params=None):
        super().__init__(params)
        self.last_seen_t = -1e9
        self.last_dist = 1e9

    def update(self, ctx):
        p = self.p
        sign = _nearest(ctx.detections, ['stop sign'], p['min_confidence'], p['approach_distance'])

        if self.state == 'COOLDOWN':
            if ctx.t - self.state_t >= p['cooldown_time']:
                self._go('IDLE', ctx.t)
            return None

        if self.state == 'IDLE':
            if sign is None:
                return None
            self._go('APPROACH', ctx.t)

        if self.state == 'APPROACH':
            if sign is not None:
                self.last_seen_t = ctx.t
                self.last_dist = sign.distance
                if sign.distance <= p['stop_distance']:
                    self._go('STOPPING', ctx.t)
            elif ctx.t - self.last_seen_t > p['lost_timeout']:
                # signs leave the camera's view as the car gets close
                if self.last_dist <= p['stop_distance'] + p['lost_stop_margin']:
                    self._go('STOPPING', ctx.t)
                else:
                    self._go('IDLE', ctx.t)
                    return None
            if self.state == 'APPROACH':
                return Request('STOP_SIGN_APPROACH', 60, p['approach_speed_factor'], True,
                               f'stop sign {self.last_dist:.2f} m')

        if self.state == 'STOPPING':
            if ctx.speed <= p['stopped_speed'] or ctx.t - self.state_t >= p['max_stopping_time']:
                self._go('HOLD', ctx.t)
            else:
                return Request('STOP_SIGN_STOPPING', 60, 0.0, True, 'braking for stop sign')

        # HOLD
        if ctx.t - self.state_t >= p['hold_time']:
            self._go('COOLDOWN', ctx.t)
            return None
        return Request('STOP_SIGN_HOLD', 60, 0.0, True,
                       f'full stop {ctx.t - self.state_t:.1f}/{p["hold_time"]:.1f} s')


class YieldBehaviour(Behaviour):
    name = 'yield'
    defaults = {
        'min_confidence': 0.6,
        'detect_distance': 0.9,         # m
        'speed_factor': 0.4,
        'min_time': 1.5,                # s spent yielding at least
        'lost_timeout': 0.6,            # s after the sign leaves view before we are done
        'conflict_labels': ['car'],
        'conflict_distance': 1.0,       # m, a car this close while yielding = stop
        'conflict_clear_time': 0.5,     # s
        'cooldown_time': 4.0,
    }

    def __init__(self, params=None):
        super().__init__(params)
        self.last_seen_t = -1e9
        self.last_conflict_t = -1e9

    def update(self, ctx):
        p = self.p
        sign = _nearest(ctx.detections, ['yield sign'], p['min_confidence'], p['detect_distance'])

        if self.state == 'COOLDOWN':
            if ctx.t - self.state_t >= p['cooldown_time']:
                self._go('IDLE', ctx.t)
            return None

        if self.state == 'IDLE':
            if sign is None:
                return None
            self._go('YIELDING', ctx.t)

        if sign is not None:
            self.last_seen_t = ctx.t
        car = _nearest(ctx.detections, p['conflict_labels'], 0.5, p['conflict_distance'])
        if car is not None:
            self.last_conflict_t = ctx.t

        if ctx.t - self.last_conflict_t < p['conflict_clear_time']:
            return Request('YIELD_WAIT', 50, 0.0, True, 'yielding to traffic')

        if (ctx.t - self.state_t >= p['min_time']
                and ctx.t - self.last_seen_t > p['lost_timeout']):
            self._go('COOLDOWN', ctx.t)
            return None
        return Request('YIELD', 50, p['speed_factor'], True, 'yield sign')


class IntersectionBehaviour(Behaviour):
    name = 'intersection'
    defaults = {
        'turn_threshold': 0.35,   # rad of path heading change ahead
        'speed_factor': 0.75,
    }

    def update(self, ctx):
        if abs(ctx.turn_ahead) > self.p['turn_threshold']:
            # lane lines are missing or misleading while turning through a junction
            return Request('INTERSECTION', 20, self.p['speed_factor'], False,
                           f'path turns {ctx.turn_ahead:.2f} rad ahead')
        return None


ALL_BEHAVIOURS = [
    PerceptionWatchdog,
    MissionStop,
    ObstacleBehaviour,
    TrafficLightBehaviour,
    StopSignBehaviour,
    YieldBehaviour,
    IntersectionBehaviour,
]


# ---------------------------------------------------------------------------
# arbiter
# ---------------------------------------------------------------------------

class BehaviourArbiter:

    def __init__(self, behaviours):
        self.behaviours = list(behaviours)

    def step(self, ctx):
        requests = []
        for b in self.behaviours:
            r = b.update(ctx)
            if r is not None:
                requests.append(r)

        if not requests:
            return Decision('CRUISE', 1.0, True, 'no behaviour active', [])

        winner = max(requests, key=lambda r: r.priority)
        speed = min(r.speed_factor for r in requests)
        lane = all(r.lane_correction for r in requests)
        return Decision(winner.state, max(0.0, min(1.0, speed)), lane, winner.reason,
                        [r.state for r in sorted(requests, key=lambda r: -r.priority)])
