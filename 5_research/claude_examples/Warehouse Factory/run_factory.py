"""Run the manufacturing cell.

Parts drop from the dispenser tube onto the conveyor and pass the inspection
gantry. QArm A shreds defective parts. Good parts ride to the end stop, where
QArm B loads them into the tote of the QBot at the dock (a defect that slipped
past QArm A goes to the QC shredder instead). A full QBot drives to the
put-away station, where QArm C moves its parts onto the stepped rack. When the
rack is full, the oldest part is shipped out (shredded) to make room. The QBot
then loops back to staging while the other QBot takes the dock.

Open QLabs in Open World > Warehouse first, then:

    python run_factory.py                  # run until Ctrl+C
    python run_factory.py --duration 300   # stop cleanly after 300 s
"""

import argparse
import math
import os
import random
import time

import layout as L
import scene
from build_scene import setup
from parts import parse_tag, spawn_part
from robots import QArmStation, QBotShuttle, stop_rt_models
from tote_mover import ToteMover

LOOP_RATE = 50.0               # arm I/O (their own RT models, not QLabs); QBots and beams are throttled
SENSOR_PERIOD = 1 / 20         # s between beam-sensor polls; QLabs traffic is kept low
SETTLE_TIME = 0.4              # wait after stopping the belt before picking
DOCK_DRIFT = 0.05              # m a docked QBot may be pushed before it re-docks
LAMP_OFF = [0.2, 0.2, 0.2]
PART_Z = L.BELT_TOP_Z + L.PART_SIZE / 2


class Factory:

    def __init__(self, qlabs, handles, robotsDict):
        self.qlabs = qlabs
        self.conveyor = handles["conveyor"]
        self.sensors = handles["sensors"]
        self.lamp = handles["lamp"]

        self.arm_reject = QArmStation("reject", robotsDict["QA_0"]["hilPort"])
        self.arm_load = QArmStation("load", robotsDict["QA_1"]["hilPort"])
        self.arm_putaway = QArmStation("putaway", robotsDict["QA_2"]["hilPort"])
        self.arms = [self.arm_reject, self.arm_load, self.arm_putaway]
        self.shuttles = [QBotShuttle(qlabs, i) for i in range(len(L.QBOT_SPAWNS))]
        for s, tote in zip(self.shuttles, handles.get("totes", [])):
            s.attach_tote(tote)
        self.tote_mover = None
        if handles.get("tote_qlabs") is not None:
            self.tote_mover = ToteMover(handles["tote_qlabs"], self.shuttles)
            self.tote_mover.start()

        self.parts = {}
        self.next_id = 1
        self.counts = {"made": 0, "rejected": 0, "loaded": 0, "stored": 0, "shipped": 0}

        self.belt_speed = None
        self.belt_time = 0.0
        self.hold = {"reject": None, "load": None}     # part waiting at a station
        self.hold_since = {"reject": 0.0, "load": 0.0}
        self.lamp_off_at = None
        self.last_sensors = 0.0

        # count requests to QLabs so the status line shows our share of its load
        self.qlabs_requests = 0
        self.last_requests = (time.time(), 0)
        if qlabs is not None:
            send = qlabs.send_container

            def counted(container):
                self.qlabs_requests += 1
                return send(container)
            qlabs.send_container = counted

        self.rack_slots = L.putaway_slots()
        self.rack = [None] * len(self.rack_slots)      # part in each slot
        self.rack_order = []                            # filled slot indices, oldest first
        self.putaway_jobs = []

        # shuttle 0 starts on the dock, shuttle 1 waits at staging
        self.dock_owner = self.shuttles[0]
        self.putaway_owner = None
        for s in self.shuttles:
            s.cargo = []
            s.reserved = 0           # parts the load arm is carrying toward this tote
            s.state = "waiting"
        first = self.shuttles[0]
        first.state = "to_dock"
        first.drive([L.DOCK], L.DOCK_HEADING)

    # ------------------------------------------------------------ belt and parts

    def set_belt(self, speed):
        if speed != self.belt_speed:
            self.conveyor.set_speed(speed)
            self.belt_speed = speed

    def dispense(self, dt):
        if self.belt_speed == 0:
            return
        self.belt_time += dt
        if self.belt_time < L.DISPENSE_INTERVAL:
            return
        self.belt_time = 0.0
        part = spawn_part(self.qlabs, self.next_id, L.DISPENSE_POINT, random.random() < L.DEFECT_RATE)
        self.parts[part.id] = part
        self.next_id += 1
        self.counts["made"] += 1

    def beam_part(self, name):
        """Part currently in a station's beam, and the beam hit distance."""
        ok, hit, distance, _, _, properties = self.sensors[name].test_beam_hit_widget()
        if ok and hit:
            part = self.parts.get(parse_tag(properties))
            if part:
                return part, distance
        return None, 0.0

    def belt_pick_point(self, beam, distance):
        """Rough centre of a part stopped by a beam: just upstream of it, across-belt from the hit distance."""
        loc = beam["location"]
        uy = math.sin(math.radians(beam["yaw"]))
        y = loc[1] + uy * (distance + L.PART_SIZE / 2)
        return [loc[0] - L.PART_SIZE * 0.4, y, PART_Z]

    def locate(self, beam, part):
        """Sweep the probe beam along the belt to find a stopped part's centre to a few millimetres.

        The arms only grip within about +-1.5 cm of the right point, which one beam hit cannot give.
        """
        loc, yaw = beam["location"], beam["yaw"]
        uy = math.sin(math.radians(yaw))
        probe = self.sensors["probe"]
        xs, dists = [], []
        for k in range(-10, 4):             # 1 cm steps: 14 requests, centre good to ~5 mm
            x = loc[0] + k * 0.01
            probe.set_transform_degrees(location=[x, loc[1], loc[2]], rotation=[0, 0, yaw], scale=[1, 1, 1])
            ok, hit, distance, _, _, properties = probe.test_beam_hit_widget()
            if ok and hit and parse_tag(properties) == part.id:
                xs.append(x)
                dists.append(distance)
        probe.set_transform_degrees(location=L.PROBE_PARK, rotation=[0, 0, 0], scale=[1, 1, 1])
        if not xs:
            return None
        # the nearest face along the beam is where the beam crosses the cylinder's middle
        return [(xs[0] + xs[-1]) / 2, loc[1] + uy * (min(dists) + L.PART_SIZE / 2), PART_Z]

    def shredded(self, part, state, count=None):
        part.state = state
        self.parts.pop(part.id, None)
        if count:
            self.counts[count] += 1

    # ------------------------------------------------------------ line stations

    def inspect(self, now):
        part, _ = self.beam_part("inspect")
        if part and not part.inspected:
            part.inspected = True
            self.lamp.set_material_properties(color=[0.9, 0.1, 0.05] if part.defective else [0.1, 0.9, 0.2])
            self.lamp_off_at = now + 1.0
            print(f"part {part.id}: {'DEFECT' if part.defective else 'pass'}")
        if self.lamp_off_at and now > self.lamp_off_at:
            self.lamp.set_material_properties(color=LAMP_OFF)
            self.lamp_off_at = None

    def station(self, name, beam, now, wants, ready, start):
        """Stop the belt for a part at a station beam, then start the arm once it settles."""
        if self.hold[name] is None:
            part, distance = self.beam_part(name)
            if part and part.state == "belt" and wants(part):
                self.hold[name] = part
                self.hold_since[name] = now
                part.pick = self.belt_pick_point(beam, distance)
        part = self.hold[name]
        if part and part.state == "belt" and ready(part) and now - self.hold_since[name] > SETTLE_TIME:
            found = self.locate(beam, part)
            if found:
                part.pick = found
            part.state = "picking"
            start(part)

    def check_grasp(self, name, part):
        """After the lift: if the beam still sees the part, the pick missed and the station retries."""
        def grasped():
            still, _ = self.beam_part(name)
            if still is part:
                part.missed = True
                print(f"[{name}] missed part {part.id}, retrying")
            else:
                self.hold[name] = None
        return grasped

    def unless_missed(self, part, released, on_miss=None):
        def done():
            if getattr(part, "missed", False):
                part.missed = False
                part.state = "belt"
                if on_miss:
                    on_miss()
            else:
                released()
        return done

    def start_reject(self, part):
        self.arm_reject.pick_and_place(part.pick, L.drop_point(L.SCRAP_SHREDDER),
                                       on_grasped=self.check_grasp("reject", part),
                                       on_released=self.unless_missed(
                                           part, lambda: self.shredded(part, "scrap", "rejected")))

    def docked_shuttle(self):
        s = self.dock_owner
        if s and s.state == "docked" and s.tote_synced and len(s.cargo) + s.reserved < L.TOTE_CAPACITY                 and math.hypot(s.x - L.DOCK[0], s.y - L.DOCK[1]) <= DOCK_DRIFT:
            return s
        return None

    def load_ready(self, part):
        return self.arm_load.idle and (part.defective or self.docked_shuttle() is not None)

    def start_load(self, part):
        if part.defective:
            print(f"part {part.id}: defect reached the load station, sent to QC")
            self.arm_load.pick_and_place(part.pick, L.drop_point(L.QC_SHREDDER),
                                         on_grasped=self.check_grasp("load", part),
                                         on_released=self.unless_missed(part, lambda: self.shredded(part, "qc")))
            return

        shuttle = self.docked_shuttle()
        slot = shuttle.tote_to_world(L.TOTE_SLOTS[len(shuttle.cargo) + shuttle.reserved])
        shuttle.reserved += 1

        def released():
            part.state = "tote"
            shuttle.reserved -= 1
            shuttle.cargo.append(part)
            self.counts["loaded"] += 1

        def missed():
            shuttle.reserved -= 1

        self.arm_load.pick_and_place(part.pick, [slot[0], slot[1], self.tote_part_z()],
                                     on_grasped=self.check_grasp("load", part),
                                     on_released=self.unless_missed(part, released, missed))

    def tote_part_z(self):
        """Where the load arm places a part (centre height); it drops the rest of the way into its pocket."""
        return scene.tote_floor_z() + L.PART_SIZE / 2 + L.TOTE_DROP_HEIGHT

    # ------------------------------------------------------------ put-away

    def locate_in_tote(self, shuttle, k):
        """Probe down along tote slot k to find its part's centre; None if the pocket is empty.

        Parts shift by a centimetre or two in their pockets while the QBot drives
        and brakes, which is enough for QArm C to miss.
        """
        slot = L.TOTE_SLOTS[k]
        probe = self.sensors["probe"]
        xs, ys = [], []
        for j in (-1, 0, 1):                    # three rows 1 cm apart, in case the part shifted sideways
            for i in range(-8, 9):              # 5 mm steps along the pocket
                lx, ly = slot[0] + i * 0.005, slot[1] + j * 0.01
                w = shuttle.tote_to_world([lx, ly])
                probe.set_transform_degrees(location=[w[0], w[1], 0.7], rotation=[0, 90, 0], scale=[1, 1, 1])
                ok, hit, _, _, _, _ = probe.test_beam_hit_widget()
                if ok and hit:
                    xs.append(lx)
                    ys.append(ly)
        probe.set_transform_degrees(location=L.PROBE_PARK, rotation=[0, 0, 0], scale=[1, 1, 1])
        self.qlabs_requests += 2 * 51 + 1
        if not xs:
            return None
        xy = shuttle.tote_to_world([(min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2])
        return [xy[0], xy[1], scene.tote_floor_z() + shuttle.tote_lift + L.PART_SIZE / 2 + L.TOTE_PICK_Z_ADJUST]

    def plan_putaway(self, shuttle):
        """Queue QArm C moves for every part in the tote, shipping the oldest stored part when full."""
        for k, part in enumerate(list(shuttle.cargo)):
            tote_point = self.locate_in_tote(shuttle, k)
            if tote_point is None:
                # the scan can miss a part that is there, so fall back to the slot rather than skip it
                print(f"part {part.id}: not seen in its tote pocket, picking at the slot position")
                xy = shuttle.tote_to_world(L.TOTE_SLOTS[k])
                tote_point = [xy[0], xy[1], scene.tote_floor_z() + shuttle.tote_lift + L.PART_SIZE / 2 + L.TOTE_PICK_Z_ADJUST]
            if None in self.rack:
                slot = self.rack.index(None)
            else:
                slot = self.rack_order.pop(0)
                old = self.rack[slot]
                self.rack[slot] = None
                self.putaway_jobs.append((lambda slot=slot: self.locate_on_rack(slot), L.drop_point(L.OUTBOUND_SHREDDER),
                                          lambda old=old: self.shredded(old, "shipped", "shipped")))
            self.rack[slot] = part                      # reserve now so later parts pick other slots
            self.rack_order.append(slot)
            self.putaway_jobs.append((tote_point, self.rack_slots[slot],
                                      lambda part=part, shuttle=shuttle: self.stored(part, shuttle)))

    def stored(self, part, shuttle):
        part.state = "rack"
        shuttle.cargo.remove(part)
        self.counts["stored"] += 1

    def locate_on_rack(self, slot):
        """Probe down across a rack slot to find the stored part's centre; the nominal slot if not seen.

        Parts settle a little off their slot when released, enough for the
        shipping pick to miss.
        """
        x0, y0, z = self.rack_slots[slot]
        probe = self.sensors["probe"]

        def sweep(points):
            found = []
            for x, y in points:
                probe.set_transform_degrees(location=[x, y, 0.9], rotation=[0, 90, 0], scale=[1, 1, 1])
                ok, hit, _, _, _, _ = probe.test_beam_hit_widget()
                if ok and hit:
                    found.append((x, y))
            return found
        steps = [k * 0.005 for k in range(-6, 7)]
        xs = [p[0] for p in sweep([(x0 + d, y0) for d in steps])]
        x = (min(xs) + max(xs)) / 2 if xs else x0
        ys = [p[1] for p in sweep([(x, y0 + d) for d in steps])]
        y = (min(ys) + max(ys)) / 2 if ys else y0
        probe.set_transform_degrees(location=L.PROBE_PARK, rotation=[0, 0, 0], scale=[1, 1, 1])
        self.qlabs_requests += 2 * 2 * len(steps) + 1
        if not xs:
            print(f"rack slot {slot}: part not seen, picking at the slot position")
        return [x, y, z]

    def update_putaway(self):
        if self.putaway_jobs and self.arm_putaway.idle:
            pick, place, done = self.putaway_jobs.pop(0)
            if callable(pick):                  # located when the job starts, e.g. a part on the rack
                pick = pick()
            self.arm_putaway.pick_and_place(pick, place, on_released=done)

    # ------------------------------------------------------------ fleet

    def update_shuttle(self, s):
        if s.state == "docked" and self.arm_load.idle and                 math.hypot(s.x - L.DOCK[0], s.y - L.DOCK[1]) > DOCK_DRIFT:
            print(f"QBot {s.actorNumber} was pushed off the dock to ({s.x:.2f}, {s.y:.2f}), re-docking")
            s.drive([L.DOCK], L.DOCK_HEADING)
            s.state = "to_dock"
        if s.state == "to_dock" and s.arrived:
            s.state = "docked"
            s.led = [0, 1, 0.2]
        elif s.state == "docked" and len(s.cargo) == L.TOTE_CAPACITY and self.arm_load.idle:
            s.set_tote_mode("transport")            # raise the separators before moving off
            s.state = "closing"
        elif s.state == "closing" and s.tote_settled:
            s.drive([L.p(L.DOCK[0] + 0.4, L.LANE_Y), L.PUTAWAY_APPROACH], 0)
            s.state = "to_approach"
            s.led = [0, 0.4, 1]
            self.dock_owner = None
        elif s.state == "to_approach" and s.arrived and self.putaway_owner is None:
            self.putaway_owner = s
            s.drive([L.PUTAWAY_DOCK], 0)
            s.state = "to_putaway"
        elif s.state == "to_putaway" and s.arrived:
            s.set_tote_mode("unloading")            # separators down, tote up within QArm C's reach
            s.slide_tote(-L.TOTE_SLIDE)
            s.state = "opening"
        elif s.state == "opening" and s.tote_settled and s.tote_synced:
            s.state = "unloading"
            self.plan_putaway(s)
        elif s.state == "unloading" and not s.cargo and self.arm_putaway.idle and not self.putaway_jobs:
            s.set_tote_mode("loading")              # lower the empty tote again before leaving
            s.slide_tote(0.0)
            s.state = "recentring"
        elif s.state == "recentring" and s.tote_settled:
            s.drive([L.p(L.LOOP_EAST_X, L.LANE_Y), L.p(L.LOOP_EAST_X, L.RETURN_Y), L.STAGING])
            s.state = "to_staging"
            s.led = [1, 0.8, 0]
            self.putaway_owner = None
        elif s.state == "to_staging" and s.arrived:
            s.state = "waiting"
        elif s.state == "waiting" and self.dock_owner is None:
            self.dock_owner = s
            s.drive([L.p(L.STAGING[0], L.LANE_Y), L.DOCK], L.DOCK_HEADING)
            s.state = "to_dock"

    # ------------------------------------------------------------ main loop

    def step(self, now, dt):
        if now - self.last_sensors >= SENSOR_PERIOD:
            self.last_sensors = now
            self.inspect(now)
            self.station("reject", L.REJECT_BEAM, now, wants=lambda p: p.defective,
                         ready=lambda p: self.arm_reject.idle, start=self.start_reject)
            self.station("load", L.LOAD_BEAM, now, wants=lambda p: True, ready=self.load_ready,
                         start=self.start_load)
        self.set_belt(0 if any(self.hold.values()) else L.BELT_SPEED)
        self.dispense(dt)
        self.update_putaway()

        for arm in self.arms:
            arm.update()
        for s in self.shuttles:
            s.update()
            self.update_shuttle(s)

    def report(self):
        c = self.counts
        states = ", ".join(f"QBot {s.actorNumber}: {s.state} at ({s.x:.2f}, {s.y:.2f}, {math.degrees(s.yaw):.0f} deg)"
                           f"{' -> ' + str([[round(v, 2) for v in w] for w in s.path]) if s.path else ''}"
                           for s in self.shuttles)
        t, n = self.last_requests
        now = time.time()
        rate = (self.qlabs_requests - n) / max(now - t, 1e-6)
        self.last_requests = (now, self.qlabs_requests)
        print(f"made {c['made']}  rejected {c['rejected']}  loaded {c['loaded']}  stored {c['stored']}  "
              f"shipped {c['shipped']}  |  QLabs requests {rate:.0f}/s  |  {states}")

    def run(self, duration=None):
        period = 1.0 / LOOP_RATE
        start = last = last_report = time.time()
        print("Production running. Ctrl+C to stop.")
        while duration is None or time.time() - start < duration:
            now = time.time()
            self.step(now, now - last)
            last = now
            if now - last_report > 10:
                last_report = now
                self.report()
            time.sleep(max(0.0, period - (time.time() - now)))

    def shutdown(self):
        self.set_belt(0)
        for s in self.shuttles:
            s.stop()
        if self.tote_mover:
            time.sleep(0.2)                  # let the totes settle with their stopped QBots
            self.tote_mover.stop()
        for arm in self.arms:
            arm.terminate()
        # free QLabs for other scripts (it ignores new connections while these run)
        stop_rt_models()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--duration", type=float, help="stop cleanly after this many seconds")
    args = parser.parse_args()

    os.system("cls")
    qlabs, handles, robotsDict = setup()
    factory = Factory(qlabs, handles, robotsDict)
    try:
        factory.run(args.duration)
    except KeyboardInterrupt:
        print("Stopping line...")
    finally:
        factory.report()
        factory.shutdown()
        qlabs.close()
        print("Done!")


if __name__ == "__main__":
    main()
