"""Gymnasium environment: BB-8 follows a (forward speed, turn rate) command.

The policy plays the role of bb8-body's motion loop: every 50 ms it reads what
the Pi can read (IMU on the platform, encoder counts, battery voltage) and sends
`M left right`. Everything under that (latency, ramp, PI, tilt reflex, motors)
is in `bb8_rl.drive`.

Curriculum (`task`):
  - "stop":    starts rolling, command is always 0. Learn to stop without wobble.
  - "forward": forward/backward speed commands, no turning.
  - "full":    speed and turn-rate commands.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import gymnasium as gym
import mujoco
import numpy as np

from .drive import Firmware, MotorParams
from .model import ModelSpec, load, shell_inertia

CONTROL_DT = 0.050  # bb8-body motion loop
M_DEADBAND = 15     # |M| below this is sent as 0 (the firmware's brake), so "stop" is reachable


def to_m(a: np.ndarray) -> tuple[int, int]:
    """Policy action in [-1, 1] → the two integers of `M left right`. bb8-body must do the same."""
    m = np.round(np.clip(a, -1, 1) * 255).astype(int)
    m[np.abs(m) < M_DEADBAND] = 0
    return int(m[0]), int(m[1])


@dataclass
class EnvConfig:
    task: str = "full"
    episode_s: float = 10.0
    randomize: bool = True
    max_speed: float = 0.8          # m/s, command range forward
    max_reverse: float = 0.3        # m/s, command range backward
    max_turn: float = 1.5           # rad/s
    tilt_limit_deg: float = 20.0    # soft limit; head magnets stop being on top beyond ~20–25°
    flip_deg: float = 60.0          # episode ends
    push_prob: float = 0.02         # chance per step of a shove on the shell


class BB8Env(gym.Env):
    metadata = {"render_modes": ["rgb_array"], "render_fps": int(1 / CONTROL_DT)}

    OBS_SIZE = 15

    def __init__(self, config: EnvConfig | None = None, spec: ModelSpec | None = None,
                 render_mode: str | None = None):
        self.cfg = config or EnvConfig()
        if self.cfg.task == "stop":
            self.cfg = replace(self.cfg, episode_s=min(self.cfg.episode_s, 4.0))
        self.spec = spec or ModelSpec()
        self.model = load(self.spec)
        self.data = mujoco.MjData(self.model)
        self.render_mode = render_mode
        self._renderer = None

        m = self.model
        self.platform = m.body("platform").id
        self.shell = m.body("shell").id
        j = m.joint("platform")
        self.ball_qpos = int(j.qposadr[0])
        self.ball_dof = int(j.dofadr[0])
        self.gyro_adr = int(m.sensor("gyro").adr[0])
        self.shell_geoms = [m.geom("shell").id, m.geom("floor").id]
        self.substeps = int(round(CONTROL_DT / m.opt.timestep))
        self.nominal = dict(
            body_mass=m.body_mass.copy(), body_ipos=m.body_ipos.copy(),
            body_inertia=m.body_inertia.copy(), geom_friction=m.geom_friction.copy(),
            dof_frictionloss=m.dof_frictionloss.copy(), dof_damping=m.dof_damping.copy(),
        )

        self.motor = MotorParams()
        self.fw = Firmware(self.spec.geometry, self.motor)
        self.action_space = gym.spaces.Box(-1.0, 1.0, (2,), np.float32)
        self.observation_space = gym.spaces.Box(-np.inf, np.inf, (self.OBS_SIZE,), np.float32)
        self.max_steps = int(self.cfg.episode_s / CONTROL_DT)

    # ------------------------------------------------------------------ helpers
    def _platform_R(self) -> np.ndarray:
        return self.data.xmat[self.platform].reshape(3, 3)

    def tilt_deg(self) -> float:
        return math.degrees(math.acos(float(np.clip(self._platform_R()[2, 2], -1, 1))))

    def _rel_rates(self) -> tuple[float, float]:
        """Platform angular velocity relative to the shell, in the platform frame (x, z)."""
        w = self.data.qvel[self.ball_dof:self.ball_dof + 3]
        return float(w[0]), float(w[2])

    def body_motion(self) -> tuple[float, float]:
        """True forward speed along the platform heading and yaw rate (for rewards and logs)."""
        R = self._platform_R()
        heading = R[:2, 1]
        n = np.linalg.norm(heading)
        heading = heading / n if n > 1e-6 else np.array([0.0, 1.0])
        v = float(self.data.qvel[0:2] @ heading)
        gyro = self.data.sensordata[self.gyro_adr:self.gyro_adr + 3]
        yaw_rate = float((R @ gyro)[2])
        return v, yaw_rate

    # ------------------------------------------------------------ randomization
    def _randomize(self, rng: np.random.Generator) -> None:
        m, nom = self.model, self.nominal
        for k, v in nom.items():
            getattr(m, k)[:] = v
        self.motor = MotorParams()
        self.imu_bias = np.zeros(3)
        self.imu_noise = 0.0
        self.grav_noise = 0.0
        m.opt.gravity[:] = (0, 0, -9.81)
        if not self.cfg.randomize:
            self.fw = Firmware(self.spec.geometry, self.motor)
            return
        u = rng.uniform
        r = self.spec.geometry.shell_r
        shell_mass = u(0.6, 1.0)
        m.body_mass[self.shell] = shell_mass
        m.body_inertia[self.shell] = shell_inertia(shell_mass, r)
        m.body_mass[self.platform] = u(1.0, 1.6)
        m.body_ipos[self.platform][2] = -u(0.06, 0.11)
        m.body_inertia[self.platform] = nom["body_inertia"][self.platform] * u(0.7, 1.3, 3)
        for g in self.shell_geoms:
            m.geom_friction[g] = (u(0.6, 1.1), 0.005, u(0.0005, 0.005))
        dofs = slice(self.ball_dof, self.ball_dof + 3)
        m.dof_frictionloss[dofs] = u(0.005, 0.05)
        m.dof_damping[dofs] = u(0.005, 0.03)
        slope = math.radians(u(0, 2))
        az = u(0, 2 * math.pi)
        m.opt.gravity[:] = 9.81 * np.array([math.sin(slope) * math.cos(az),
                                            math.sin(slope) * math.sin(az), -math.cos(slope)])
        self.motor = MotorParams(
            no_load_speed=u(0.95, 1.15), stall_force=u(6.0, 14.0), battery_v=u(10.8, 12.6),
            l298n_drop_v=u(1.5, 2.5), pulses_max_cycle=u(30, 38), latency_ticks=int(rng.integers(1, 7)),
            gain_left=u(0.9, 1.1), gain_right=u(0.9, 1.1),
        )
        self.fw = Firmware(self.spec.geometry, self.motor)
        self.imu_bias = u(-0.03, 0.03, 3)
        self.imu_noise = 0.02
        self.grav_noise = 0.02

    # ---------------------------------------------------------------- commands
    def _sample_command(self) -> None:
        rng = self.np_random
        c = self.cfg
        if c.task == "stop" or rng.random() < 0.15:
            self.cmd = np.zeros(2)
        else:
            v = rng.uniform(-c.max_reverse, c.max_speed)
            w = rng.uniform(-c.max_turn, c.max_turn) if c.task == "full" else 0.0
            self.cmd = np.array([v, w])
        self.cmd_steps_left = int(rng.uniform(2.0, 4.0) / CONTROL_DT)

    # -------------------------------------------------------------- gym API
    def reset(self, *, seed: int | None = None, options: dict | None = None):
        super().reset(seed=seed)
        rng = self.np_random
        self._randomize(rng)
        d = self.data
        mujoco.mj_resetData(self.model, d)
        r = self.spec.geometry.shell_r
        yaw = rng.uniform(-math.pi, math.pi)
        pitch = rng.uniform(-0.05, 0.05)
        q = np.zeros(4)
        mujoco.mju_euler2Quat(q, np.array([pitch, 0.0, yaw]), "xyz")
        d.qpos[self.ball_qpos:self.ball_qpos + 4] = q
        v0 = 0.0
        if self.cfg.task == "stop":
            v0 = rng.uniform(0.2, 0.8) * rng.choice([1.0, 1.0, 1.0, -0.5])
            d.qpos[self.ball_qpos:self.ball_qpos + 4] = _quat_mul(
                q, _axis_quat([1, 0, 0], math.copysign(rng.uniform(0.0, 0.15), v0)))
        heading = np.array([-math.sin(yaw), math.cos(yaw), 0.0])
        vel = v0 * heading
        d.qvel[0:3] = vel
        d.qvel[3:6] = np.cross([0, 0, 1], vel) / r      # rolling without slip (shell frame = world)
        mujoco.mj_forward(self.model, d)

        self.fw.reset()
        self.steps = 0
        self.last_action = np.zeros(2)
        self.prev_action = np.zeros(2)
        self.enc_prev = np.zeros(2)
        self.enc_total = np.zeros(2)
        self._sample_command()
        return self._obs(), {}

    def _obs(self) -> np.ndarray:
        rng = self.np_random
        R = self._platform_R()
        grav = R.T @ np.array([0.0, 0.0, -1.0])
        grav = grav + rng.normal(0, self.grav_noise, 3)
        gyro = self.data.sensordata[self.gyro_adr:self.gyro_adr + 3] + self.imu_bias
        gyro = gyro + rng.normal(0, self.imu_noise, 3)
        wheel_v = (self.enc_total - self.enc_prev) / self.motor.pulses_per_m / CONTROL_DT
        batt = (self.motor.battery_v - 11.7) / 0.9
        return np.concatenate([grav, gyro, wheel_v, [batt], self.cmd, self.last_action,
                               self.prev_action]).astype(np.float32)

    def step(self, action):
        a = np.clip(np.asarray(action, dtype=float), -1, 1)
        self.fw.command(*to_m(a))
        d, m = self.data, self.model
        push = None
        if self.cfg.randomize and self.np_random.random() < self.cfg.push_prob:
            ang = self.np_random.uniform(0, 2 * math.pi)
            push = self.np_random.uniform(5, 20) * np.array([math.cos(ang), math.sin(ang), 0.0])
        self.enc_prev = self.enc_total.copy()
        braked = False
        for i in range(self.substeps):
            rx, rz = self._rel_rates()
            wheel_v = self.fw.wheel_speeds(rx, rz)
            force = self.fw.step(m.opt.timestep, wheel_v, self.tilt_deg())
            drive, turn = self.fw.torques(force)
            d.ctrl[0], d.ctrl[1] = drive, turn
            d.xfrc_applied[self.shell, :3] = push if (push is not None and i < 5) else 0.0
            mujoco.mj_step(m, d)
            braked |= self.fw.braking
        d.xfrc_applied[self.shell, :3] = 0.0
        self.enc_total = self.fw.count.copy()

        self.prev_action = self.last_action
        self.last_action = a
        self.steps += 1
        self.cmd_steps_left -= 1
        reward, info = self._reward(a, braked)
        tilt = self.tilt_deg()
        terminated = tilt > self.cfg.flip_deg or not np.all(np.isfinite(d.qpos))
        if terminated:
            reward -= 10.0
        truncated = self.steps >= self.max_steps
        if self.cmd_steps_left <= 0 and self.cfg.task != "stop":
            self._sample_command()
        return self._obs(), float(reward), bool(terminated), bool(truncated), info

    def _reward(self, a: np.ndarray, braked: bool) -> tuple[float, dict]:
        v, yaw_rate = self.body_motion()
        gyro = self.data.sensordata[self.gyro_adr:self.gyro_adr + 3]
        tilt = math.radians(self.tilt_deg())
        over = max(0.0, tilt - math.radians(self.cfg.tilt_limit_deg))
        terms = {
            "track_v": math.exp(-(v - self.cmd[0]) ** 2 / 0.05),
            "track_w": 0.5 * math.exp(-(yaw_rate - self.cmd[1]) ** 2 / 0.1),
            "calm": -0.05 * float(gyro[0] ** 2 + gyro[1] ** 2),
            "tilt": -2.0 * over ** 2 * 10,
            "smooth": -0.1 * float(np.sum((a - self.last_action) ** 2)),
            "reflex": -1.0 if braked else 0.0,
        }
        if not np.any(self.cmd):
            terms["still"] = 0.5 * math.exp(-float(gyro[0] ** 2 + gyro[1] ** 2))
        info = {"v": v, "yaw_rate": yaw_rate, "tilt_deg": math.degrees(tilt), "cmd_v": self.cmd[0],
                "cmd_w": self.cmd[1], **{f"r_{k}": x for k, x in terms.items()}}
        return sum(terms.values()), info

    def render(self):
        if self._renderer is None:
            self._renderer = mujoco.Renderer(self.model, 480, 640)
            self._cam = mujoco.MjvCamera()
            self._cam.distance, self._cam.elevation = 1.4, -20
        self._cam.lookat[:] = self.data.xpos[self.shell]
        self._renderer.update_scene(self.data, self._cam)
        return self._renderer.render()

    def close(self):
        if self._renderer is not None:
            self._renderer.close()
            self._renderer = None


def _axis_quat(axis, angle: float) -> np.ndarray:
    q = np.zeros(4)
    mujoco.mju_axisAngle2Quat(q, np.asarray(axis, dtype=float), angle)
    return q


def _quat_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    out = np.zeros(4)
    mujoco.mju_mulQuat(out, a, b)
    return out


gym.register(id="BB8-v0", entry_point="bb8_rl.env:BB8Env")
