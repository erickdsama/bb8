# rl: learning BB-8's drive with reinforcement learning

A small policy that replaces the open-loop PWM in `go/internal/motion`: every 50 ms it reads the
platform IMU, the encoder counts and the battery voltage, and sends `M left right` so the robot
follows a (forward speed, turn rate) command without the platform wobbling or the head falling off.
The agent keeps deciding where to go; this only decides how to get the wheels there.

Plan and reasoning (Spanish): [BB-8: plan de aprendizaje por refuerzo](https://claude.ai/artifact/2pFRjWYg5LaPEZkDT5dJeD).

Status: simulation only. Nothing here has run on the robot; the sphere (Part 6) does not exist yet.

## Layout

| File | What it is |
| --- | --- |
| `bb8_rl/model.py` | MJCF model: hollow shell rolling on the floor + platform hanging from its centre by a ball joint. Sizes from `cad/parametros.scad` |
| `bb8_rl/drive.py` | The firmware and motors in Python: latency, ramp (30 per 10 ms), PI on encoder pulses, tilt reflex (35°/25°), L298N + DC motor with back-EMF |
| `bb8_rl/env.py` | Gymnasium env `BB8-v0`: observations, rewards, curriculum and domain randomization |
| `bb8_rl/train.py` | PPO (Stable-Baselines3) |
| `bb8_rl/evaluate.py` | Scores a policy against today's open-loop drive on the same episodes |
| `bb8_rl/export.py` | Writes the policy as plain JSON for a dependency-free MLP in Go |
| `tests/` | Physics sanity checks (`python -m pytest rl/tests`) |

## Quick start (PC)

```bash
uv pip install -r rl/requirements.txt && uv pip install -e .
python -m pytest rl/tests

python -m bb8_rl.train --task stop    --steps 1e6
python -m bb8_rl.train --task forward --steps 3e6 --init runs/stop
python -m bb8_rl.train --task full    --steps 6e6 --init runs/forward

python -m bb8_rl.evaluate --baseline      --task full
python -m bb8_rl.evaluate --policy runs/full --task full
python -m bb8_rl.evaluate --policy runs/full --task full --view   # MuJoCo viewer
python -m bb8_rl.export runs/full                                 # runs/full/policy.json
```

`--envs` defaults to 8 parallel simulations; set it to your CPU core count. About 1,000 steps/s
on 4 cores, so 1 M steps takes ~15 min.

## The model

```
          head (not modelled yet)
             |
   shell ────●──── ball joint at the sphere centre
             |
          platform, CoM `platform_com_depth` below the centre
```

- The two wheels are not contacts. A wheel's rim speed comes from the platform↔shell relative
  rotation (pitch → both wheels, yaw → difference), and its force goes back as a torque between
  the two bodies. This is the part physics engines simulate worst, so it is kept analytical.
- Wheel contact geometry: 104.5 mm off-centre on a 161 mm inner radius, so 122.5 mm below the
  pitch axis (`Geometry.contact_depth`).
- The policy's action is the `M` value of each wheel (−255…255). The PI in the firmware does the
  rest, so the policy never has to learn the motor.

Observations (15): gravity in the platform frame (3), gyro (3), wheel speed from encoder
counts over the last 50 ms (2), battery, command (v, ω), last two actions (4).

Rewards: speed and turn tracking, small platform angular rates, a soft limit at 20° of tilt
(the head magnets stop being on top beyond ~20–25°), smooth actions, a penalty whenever the
firmware's 35° reflex fires, and −10 if the platform swings past 60° (episode ends).

Randomized every episode: shell and platform mass, CoM depth (60–110 mm), platform inertia,
floor friction and rolling resistance, joint friction, motor stall force and no-load speed,
battery 10.8–12.6 V, L298N drop, `PULSOS_MAX_CICLO`, left/right motor mismatch, latency
10–60 ms, IMU noise and bias, floor slope up to 2°, random shoves.

## System identification (before trusting the sim)

Each of these replaces a guess in `model.py` / `drive.py` (marked MEASURE):

1. Weigh the shell and the finished platform.
2. Hang the platform from the axis it pivots on and time 10 swings: `T = 2π √(I / (m g d))`
   gives the CoM depth `d`.
3. With the base on the floor and no sphere: `M 70`, `M 120`, `M 200` steps, log `E=` every
   20 ms. That gives dead zone, acceleration (stall force) and top speed.
4. Time from sending `M` to the first encoder change: latency.

## Getting it onto the robot

1. **Firmware:** a status stream at 50 Hz with pitch, roll, gyro and encoder counts. `?` only
   carries `T` (max of pitch and roll) and runs at the poll rate. This is a serial protocol change,
   so it follows the `cambiar-protocolo` skill (wiki, `go/internal/protocol`, dummy, firmware).
2. **bb8-body:** a `policy` drive mode in `go/internal/motion` that loads `policy.json` and runs the
   MLP (two 64-unit tanh layers, ~5,000 multiply-adds) every 50 ms. Pure Go, no cgo, so the static
   arm64 build keeps working. `export.forward` is the reference to test it against.
3. **Shadow mode:** compute the policy but keep driving open loop; log both.
4. **Limits:** the policy's output still goes through `motion.Params.Clamp` and the firmware
   reflexes, as every other order does.

## Not done yet

- Head (task 4 in the plan): a magnetically held body on top of the shell.
- Version B of the model, with real wheel contacts, to cross-check version A.
- Port to MuJoCo Playground (MJX) or Isaac Lab + Newton for GPU training. The MJCF is the same;
  the env logic would move to JAX or Warp.
