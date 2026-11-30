"""Score a trained policy, or the current open-loop drive, on the same episodes.

    python -m bb8_rl.evaluate --policy runs/stop --task stop
    python -m bb8_rl.evaluate --baseline --task stop
    python -m bb8_rl.evaluate --policy runs/full --task full --view     # MuJoCo viewer (needs a display)

The baseline is what bb8-body does today: PWM proportional to the wanted speed,
no use of the IMU (go/internal/motion).
"""

from __future__ import annotations

import argparse
import math
import time
from pathlib import Path

import numpy as np

from .env import CONTROL_DT, BB8Env, EnvConfig

SHELL_SPEED_AT_255 = 1.2   # m/s with the PI at pulses_max_cycle, nominal model


def baseline_action(env: BB8Env) -> np.ndarray:
    v, w = env.cmd
    g = env.spec.geometry
    rim = v * g.contact_depth / g.shell_r
    diff = w * g.wheel_contact_x
    pwm_per_mps = 255 / (SHELL_SPEED_AT_255 * g.contact_depth / g.shell_r)
    return np.clip(np.array([rim - diff, rim + diff]) * pwm_per_mps / 255, -1, 1)


class PolicyRunner:
    """A saved SB3 policy plus its observation scaling, deterministic."""

    def __init__(self, folder: Path):
        from stable_baselines3 import PPO
        from stable_baselines3.common.vec_env import DummyVecEnv, VecNormalize

        self.model = PPO.load(folder / "policy.zip", device="cpu")
        norm = VecNormalize.load(str(folder / "vecnormalize.pkl"), DummyVecEnv([lambda: BB8Env()]))
        self.mean, self.var, self.clip, self.eps = norm.obs_rms.mean, norm.obs_rms.var, norm.clip_obs, norm.epsilon

    def __call__(self, obs: np.ndarray) -> np.ndarray:
        x = np.clip((obs - self.mean) / np.sqrt(self.var + self.eps), -self.clip, self.clip)
        action, _ = self.model.predict(x.astype(np.float32), deterministic=True)
        return action


def run(act, task: str, episodes: int, seed: int, view: bool = False) -> dict:
    env = BB8Env(EnvConfig(task=task))
    stats = {"return": [], "speed_err": [], "turn_err": [], "max_tilt": [], "flips": 0, "reflex_s": [],
             "settle_s": []}
    viewer = None
    if view:
        import mujoco.viewer
        viewer = mujoco.viewer.launch_passive(env.model, env.data)
    for ep in range(episodes):
        obs, _ = env.reset(seed=seed + ep)
        total, verr, werr, tilt, reflex, settle = 0.0, [], [], 0.0, 0, None
        for t in range(env.max_steps):
            a = baseline_action(env) if act is None else act(obs)
            obs, r, term, trunc, info = env.step(a)
            total += r
            verr.append(abs(info["v"] - info["cmd_v"]))
            werr.append(abs(info["yaw_rate"] - info["cmd_w"]))
            tilt = max(tilt, info["tilt_deg"])
            reflex += info["r_reflex"] < 0
            still = abs(info["v"]) < 0.03 and abs(obs[3]) < 0.1 and info["tilt_deg"] < 3
            settle = None if not still else (settle if settle is not None else t * CONTROL_DT)
            if viewer is not None:
                viewer.sync()
                time.sleep(CONTROL_DT)
            if term:
                stats["flips"] += 1
                break
            if trunc:
                break
        stats["return"].append(total)
        stats["speed_err"].append(float(np.mean(verr)))
        stats["turn_err"].append(float(np.mean(werr)))
        stats["max_tilt"].append(tilt)
        stats["reflex_s"].append(reflex * CONTROL_DT)
        stats["settle_s"].append(settle if settle is not None else math.nan)
    return stats


def summary(stats: dict) -> str:
    m = lambda k: float(np.nanmean(stats[k]))
    return (f"return {m('return'):.1f} · speed error {m('speed_err'):.3f} m/s · turn error {m('turn_err'):.3f} rad/s"
            f" · max tilt {m('max_tilt'):.1f}° · tilt-reflex {m('reflex_s'):.2f} s/ep"
            f" · settled after {m('settle_s'):.2f} s · flips {stats['flips']}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--policy", type=Path)
    who.add_argument("--baseline", action="store_true")
    ap.add_argument("--task", choices=["stop", "forward", "full"], default="full")
    ap.add_argument("--episodes", type=int, default=50)
    ap.add_argument("--seed", type=int, default=1000)
    ap.add_argument("--view", action="store_true")
    args = ap.parse_args(argv)
    act = None if args.baseline else PolicyRunner(args.policy)
    print(summary(run(act, args.task, args.episodes, args.seed, args.view)))


if __name__ == "__main__":
    main()
