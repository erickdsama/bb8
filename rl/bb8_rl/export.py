"""Export a trained policy to plain JSON for bb8-body (Go, no dependencies).

    python -m bb8_rl.export runs/full -o runs/full/policy.json

The file holds everything the Pi needs to turn its 15 observations into `M left right`:

    {
      "obs": ["grav_x", ...],                  # order, see bb8_rl.env.BB8Env._obs
      "obs_mean": [...], "obs_std": [...], "obs_clip": 10,
      "layers": [{"w": [[...]], "b": [...], "act": "tanh"}, ..., {"act": "none"}],
      "action_scale": 255, "control_dt": 0.05
    }

    x = clip((obs - obs_mean) / obs_std, ±obs_clip)
    for each layer: x = act(w · x + b)          # w is [out][in]
    M = round(clip(x, −1, 1) · action_scale); |M| < m_deadband → 0
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from .env import CONTROL_DT, M_DEADBAND

OBS_NAMES = ["grav_x", "grav_y", "grav_z", "gyro_x", "gyro_y", "gyro_z", "wheel_v_left", "wheel_v_right",
             "battery", "cmd_v", "cmd_w", "last_left", "last_right", "prev_left", "prev_right"]


def export(folder: Path) -> dict:
    from .evaluate import PolicyRunner

    runner = PolicyRunner(folder)
    policy = runner.model.policy
    layers = []
    for module in list(policy.mlp_extractor.policy_net) + [policy.action_net]:
        if hasattr(module, "weight"):
            layers.append({"w": module.weight.detach().cpu().numpy().tolist(),
                           "b": module.bias.detach().cpu().numpy().tolist(), "act": "none"})
        else:
            layers[-1]["act"] = type(module).__name__.lower()   # tanh / relu
    return {
        "obs": OBS_NAMES,
        "obs_mean": runner.mean.tolist(),
        "obs_std": np.sqrt(runner.var + runner.eps).tolist(),
        "obs_clip": float(runner.clip),
        "layers": layers,
        "action_scale": 255,
        "m_deadband": M_DEADBAND,
        "control_dt": CONTROL_DT,
    }


def forward(net: dict, obs: np.ndarray) -> np.ndarray:
    """Reference implementation of what bb8-body must compute (used by the tests)."""
    x = np.clip((obs - np.array(net["obs_mean"])) / np.array(net["obs_std"]), -net["obs_clip"], net["obs_clip"])
    for layer in net["layers"]:
        x = np.array(layer["w"]) @ x + np.array(layer["b"])
        x = {"tanh": np.tanh, "relu": lambda v: np.maximum(v, 0), "none": lambda v: v}[layer["act"]](x)
    return np.clip(x, -1, 1)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("-o", "--out", type=Path)
    args = ap.parse_args(argv)
    out = args.out or args.folder / "policy.json"
    out.write_text(json.dumps(export(args.folder)))
    print(f"wrote {out} ({out.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
