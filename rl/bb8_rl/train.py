"""Train a drive policy with PPO (Stable-Baselines3).

    python -m bb8_rl.train --task stop --steps 1e6
    python -m bb8_rl.train --task forward --steps 3e6 --init runs/stop
    python -m bb8_rl.train --task full --steps 6e6 --init runs/forward

Each run writes runs/<task>/policy.zip and vecnormalize.pkl (observation scaling,
needed to run or export the policy). PPO in SB3 is mostly CPU-bound for a net
this small; --envs should be about the number of CPU cores.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from stable_baselines3 import PPO
from stable_baselines3.common.env_util import make_vec_env
from stable_baselines3.common.vec_env import SubprocVecEnv, VecNormalize

from .env import BB8Env, EnvConfig


def make_env(task: str, envs: int, seed: int = 0):
    return make_vec_env(BB8Env, n_envs=envs, seed=seed, vec_env_cls=SubprocVecEnv if envs > 1 else None,
                        env_kwargs={"config": EnvConfig(task=task)})


def _has_tensorboard() -> bool:
    try:
        import tensorboard  # noqa: F401
    except ImportError:
        return False
    return True


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--task", choices=["stop", "forward", "full"], default="stop")
    ap.add_argument("--steps", type=float, default=1e6)
    ap.add_argument("--envs", type=int, default=8)
    ap.add_argument("--init", type=Path, help="continue from a previous run folder (curriculum)")
    ap.add_argument("--out", type=Path, help="default: runs/<task>")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--device", default="cpu")
    args = ap.parse_args(argv)
    out = args.out or Path("runs") / args.task
    out.mkdir(parents=True, exist_ok=True)

    venv = make_env(args.task, args.envs, args.seed)
    if args.init:
        venv = VecNormalize.load(str(args.init / "vecnormalize.pkl"), venv)
        venv.training = True
        model = PPO.load(args.init / "policy.zip", env=venv, device=args.device)
    else:
        venv = VecNormalize(venv, norm_obs=True, norm_reward=True, clip_obs=10.0)
        model = PPO(
            "MlpPolicy", venv, device=args.device, seed=args.seed, verbose=1,
            n_steps=512, batch_size=2048, n_epochs=5, learning_rate=3e-4, gamma=0.98, gae_lambda=0.95,
            ent_coef=0.002, clip_range=0.2,
            policy_kwargs={"net_arch": [64, 64], "log_std_init": -1.0},
            tensorboard_log=str(out / "tb") if _has_tensorboard() else None,
        )
    model.learn(total_timesteps=int(args.steps), reset_num_timesteps=args.init is None, progress_bar=False)
    model.save(out / "policy.zip")
    venv.save(str(out / "vecnormalize.pkl"))
    print(f"saved {out}/policy.zip and vecnormalize.pkl")


if __name__ == "__main__":
    main()
