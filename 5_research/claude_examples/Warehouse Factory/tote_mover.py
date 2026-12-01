"""Moves each QBot's tote at a steady rate on a background thread.

Moving the totes from the control loop made them shake: that loop also makes
blocking QLabs calls, so updates arrived in uneven bursts and rattled the
parts. This thread owns a separate QLabs connection (opened before the robot
RT models start; QLabs ignores connections opened after) and updates every
tote at a fixed rate from each QBot's commanded, ramped speeds.
"""

import threading
import time

from qvl.basic_shape import QLabsBasicShape

RATE = 60.0             # Hz


class ToteMover(threading.Thread):

    def __init__(self, qlabs, shuttles):
        super().__init__(daemon=True)
        self._qlabs = qlabs
        self._stop = threading.Event()
        # handles bound to this thread's connection, one per tote piece
        self._jobs = []
        for s in shuttles:
            pieces = []
            for shape, *_ in s.tote:
                h = QLabsBasicShape(qlabs)
                h.actorNumber = shape.actorNumber
                pieces.append((h,))
            self._jobs.append((s, pieces))

    def run(self):
        period = 1.0 / RATE
        last = time.time()
        next_tick = last
        while not self._stop.is_set():
            now = time.time()
            dt = min(now - last, 0.1)
            last = now
            for s, pieces in self._jobs:
                for shape, location, rotation, scale in s.step_tote(dt):
                    shape_h = pieces[shape][0]
                    shape_h.set_transform(location=location, rotation=rotation, scale=scale,
                                          waitForConfirmation=False)
            # QLabs acknowledges every transform; read them so they never back up
            try:
                self._qlabs.flush_receive()
            except Exception:
                pass
            next_tick += period
            time.sleep(max(0.0, next_tick - time.time()))
            if time.time() - next_tick > 0.5:      # fell far behind: resynchronise rather than burst
                next_tick = time.time()

    def stop(self):
        self._stop.set()
        self.join(timeout=1.0)
        self._qlabs.close()
