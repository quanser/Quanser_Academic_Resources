# Warehouse Factory

A manufacturing cell in the QLabs **Open World > Warehouse** scene, built with the
`qvl` QLabs SDK. The QArms are spawned through `qvl.multi_agent.MultiAgent`; the QBots
are spawned directly and driven through the QLabs API, with no RT models.

## What is in the cell

```
  y=2.0   STAGING  <---------------------- return lane ----------------------+
             |                                                               |
  y=1.0   DOCK [QBot] ---- approach ---- PUT-AWAY DOCK [QBot] -------------->+
             [QArm B] [QC]                   [QArm C] [outbound]
                              [ rack ]     [stepped rack]     [ rack ]
  y=0.0   tube -> gantry -> reject pick -> load pick -> end stop
                             [QArm A] [scrap]
          [operator desk]
          x=-2 ............ x=0 ......................................... x=5.3
```

| Station | What happens |
|---|---|
| Dispenser | Delivery tube drops a part (widget) on the belt every few seconds of belt time. 25% are defective (orange; good parts are blue). |
| Inspection gantry | Beam sensor reads the part; the lamp on the gantry turns green or red. |
| Reject station | QArm A stops the belt for defective parts and drops them in the red scrap shredder. |
| Load station | Good parts stop at the load beam; QArm B places them in the tote on the docked QBot. A defect that slipped past QArm A goes to the white QC shredder. |
| Fleet | Two QBot Platforms alternate. A full QBot drives to the put-away dock (waiting at the approach line if it is busy), then loops back to staging. |
| Put-away | QArm C moves the tote's parts onto a two-tier stepped rack (10 slots). When the rack is full, the oldest part is shipped (green outbound shredder) to make room. |
| Storage dressing | Two racks of boxes either side of the put-away station. |

## Running

Open QLabs in **Open World > Warehouse**, then:

```
python build_scene.py                  # cell and idle robots (good for screenshots)
python build_scene.py --dress          # adds parts on the belt and the put-away rack
python run_factory.py                  # build and run production; Ctrl+C to stop
python run_factory.py --duration 300   # stop cleanly after 300 s
python set_view.py line                # overview | line | storage
python calibrate_arm.py                # measure where a QArm grips; see below
```

Uses the `qvl`, `pal` and `hal` libraries from the Quanser SDK and the RT models in `RTMODELS_DIR`.

## Files

| File | Purpose |
|---|---|
| `layout.py` | Every coordinate and tuning value. Move things here, not in the logic. `CELL_OFFSET` shifts the whole cell. |
| `scene.py` | Static scene: conveyor, tube, gantry, beam sensors, shredders, pedestals, racks, floor tape, desk, cameras, QBot totes. |
| `robots.py` | QArm spawn through MultiAgent, `stop_rt_models`, `QArmStation` (queued pick-and-place in world coordinates), `QBotShuttle` (waypoint driving with ramped QLabs wheel commands; each reply carries the pose; owns its tote's motion and modes). Also patches qvl's shared receive buffers. |
| `tote_mover.py` | Background thread that moves every tote at a steady 60 Hz on its own QLabs connection. |
| `parts.py` | Parts are widgets tagged `id:defect` in their properties string. |
| `run_factory.py` | Production loop and the station / fleet / put-away state machines. |
| `build_scene.py` | Builds everything without running production. |
| `calibrate_arm.py` | Spawns one QArm, finds its gripper with beam sensors and tests a widget pick. |

## Things learned the hard way

**QLabs connections**
- qvl keeps `QuanserInteractiveLabs` receive buffers on the class, and `+=` grows the shared bytearray, so two connections in one process corrupt each other's replies. `robots.py` gives each instance its own buffers.
- With QArm RT models running, QLabs stopped acting on QBot workspace models: the drivers and simulated wheels ran but the QBots never moved. Driving the QBots with `command_and_request_state` instead works alongside the arms, and drops seven RT models to three.
- Keep QLabs traffic batched and modest. Requests sent without `waitForConfirmation` are packed together; the loop polls beams at 20 Hz and QBots at 10 Hz (2 Hz parked), with QLabs capped at 100 fps.
- QLabs ignores connections opened while robot RT models are running: they connect but never get an answer, so every call fails silently. Setup stops leftover models first and keeps one connection open through MultiAgent; shutdown stops the models again.
- `QLabsRealTime().terminate_all_real_time_models()` returns immediately and does not always stop a QBot workspace. `stop_rt_models()` repeats the stop until the processes are gone. A surviving workspace keeps its port, and the next run's QBot then never moves.
- Force-killing a script mid-run seemed to leave QLabs in a bad state; use `--duration` or Ctrl+C.

**Conveyors and parts**
- Conveyors only carry widgets. Basic shapes sit still on a running belt. `set_speed` is in m/s, and widgets resume after the belt stops and restarts.
- Widgets cannot be addressed after spawning, so the loop tracks parts itself, beams read the tag back, and shredders are the only way to remove individual parts.
- A beam at belt top + 0.03 m passes under widgets; + 0.05 m works.

**QArm**
- The IK frame is rotated +90 deg from the actor yaw. The installed IK is the same as Southampton's (same link lengths and equations).
- A part is gripped only when the IK target is 0.01-0.04 m beyond it radially, -0.02..+0.01 m to the side, and at or above its centre (`GRIP_*_OFFSET`). The Southampton pick point has the same bias.
- Approach from 0.22 m above. From 0.12 m the open gripper sweeps in at an angle and knocks the part away.
- The open gripper spreads about 0.08 m either side of the part, across the reach direction. It hit the conveyor end stop and the tote's short walls until the load pick moved back and the tote slots were turned to run along the reach.
- At long, low reach the arm sags about 0.08 rad, so steps also finish when the joints stop moving. Gripper steps end on time, because the joints do not move.

**Carrying parts on a QBot** (fixed properly in the QLabs 3 vehicle models)
- QLabs does not carry widgets by friction: not on a tote parented to the QBot, not even on the QBot's own top plate. Parts stay put until a wall shoves them.
- A tote parented to the QBot passed every one of those shoves into the QBot, so it bumped around. The tote is now separate shapes moved by `tote_mover.py`.
- Moving the tote from the control loop made it shake, because that loop's blocking QLabs calls made updates bursty. The mover runs on its own thread and connection at 60 Hz, and dead-reckons from the commanded speeds rather than following the QBot's 10 Hz pose replies (which made it lurch). It eases back onto the QBot only while parked.
- QBot speeds ramp at 0.4 m/s^2, so the QBot and its tote start and stop together.
- "Bento" pockets keep each part in place, with three modes: loading (2.2 cm separators), transport (separators raised to 5.2 cm before driving off) and unloading (separators down and the whole tote lifted 5 cm at the put-away dock).
- The lift matters: QArm C stands on a 0.3 m pedestal, and the QLabs QArm cannot reach much below its own base at half a metre out (the shoulder stalls near 50 deg), so without the lift its grasp stayed too high.
- QArm C probes each pocket before picking and aims where the part actually is.

**QBot Platform**
- The top plate is at 0.19 m, but a centreline fitting rises to 0.21 m. The tote sits at 0.215 m.
- `command_and_request_state` replies with y negated and the heading mirrored relative to `get_world_transform`; `QBotShuttle.command` flips them back.
- QLabs keeps the last wheel speeds until told otherwise, so shutdown sends zero speeds.

## Known issues

- Picks from the belt still miss more often than picks from the floor. The grip offsets were measured with the part on the floor, and they likely change with height. Re-run `calibrate_arm.py` with the arm on a pedestal at belt height.
- QLabs's debug window sometimes keeps counting one client after a run has disconnected everything; possibly MultiAgent's spawn connection.
- The probe scans that locate a stopped part on the belt (14 requests) or in a tote pocket (up to 51) briefly stall the control loop; the tote mover is unaffected.
- A part occasionally tips over in its pocket; QArm C still picks the upright ones.

## Ideas for next iterations

- **QArm Research:** replace `QArmStation` with a class that has the same `pick_and_place` / `update` / `idle` / `terminate` methods.
- **Real inspection:** use the QArm RealSense (`QArmRealSense`) or a free camera over the gantry, and classify by colour instead of the ground-truth tag.
- **QBot navigation:** line following on floor tape, or lidar localisation, instead of QLabs pose feedback. That would need the QBot RT models back, so it waits on the agent-load issue. Traffic rules at the dock for more QBots.
- **More process steps:** multiple part types sorted to different racks, a weigh-scale check, outbound orders pulled from storage.
- **Dashboards:** throughput, reject rate, QBot utilisation.
