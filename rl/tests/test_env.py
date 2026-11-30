"""Physics sanity checks for the BB-8 model. Run: python -m pytest rl/tests"""

import math

import numpy as np
import pytest

from bb8_rl.drive import Firmware, MotorParams
from bb8_rl.env import BB8Env, EnvConfig
from bb8_rl.model import Geometry


def nominal(task="full"):
    env = BB8Env(EnvConfig(task=task, randomize=False))
    env.reset(seed=0)
    env.cmd = np.zeros(2)
    return env


def test_geometry_matches_cad():
    g = Geometry()
    # cad/parametros.scad: wheel axle at z ≈ −90 mm, wall under the wheel at ≈ 40°
    assert g.contact_depth - g.wheel_r == pytest.approx(0.090, abs=0.002)
    assert math.degrees(math.asin(g.wheel_contact_x / g.inner_r)) == pytest.approx(40.5, abs=0.5)


def test_platform_hangs_still():
    env = nominal()
    for _ in range(40):
        _, _, term, _, info = env.step(np.zeros(2))
    assert not term
    assert info["tilt_deg"] < 2
    assert abs(info["v"]) < 0.01


def test_forward_command_rolls_forward():
    env = nominal()
    for _ in range(60):
        _, _, _, _, info = env.step(np.array([0.4, 0.4]))
    assert 0.3 < info["v"] < 0.8
    assert abs(info["yaw_rate"]) < 0.1


def test_differential_command_turns():
    env = nominal()
    for _ in range(40):
        _, _, _, _, info = env.step(np.array([-0.4, 0.4]))
    assert info["yaw_rate"] > 0.3     # right wheel forward → turns left (+z)


def test_firmware_ramp_and_latency():
    fw = Firmware(Geometry(), MotorParams(latency_ticks=2))
    fw.command(255, 255)
    for _ in range(3):
        fw._tick(np.zeros(2), 0.0)
    assert np.all(fw.ramp == 30)      # delivered after 2 ticks, then one ramp step
    fw._tick(np.zeros(2), 40.0)
    assert fw.braking and np.all(fw.ramp == 0)
    fw._tick(np.zeros(2), 30.0)
    assert fw.braking                 # hysteresis: releases below 25°
    fw._tick(np.zeros(2), 20.0)
    assert not fw.braking


def test_randomized_episodes_are_stable():
    env = BB8Env(EnvConfig(task="full"))
    for seed in range(5):
        env.reset(seed=seed)
        for _ in range(40):
            obs, r, term, trunc, _ = env.step(env.action_space.sample() * 0.3)
            assert np.all(np.isfinite(obs)) and math.isfinite(r)


def test_export_matches_policy(tmp_path):
    pytest.importorskip("stable_baselines3")
    from stable_baselines3 import PPO
    from stable_baselines3.common.vec_env import DummyVecEnv, VecNormalize

    from bb8_rl.evaluate import PolicyRunner
    from bb8_rl.export import export, forward

    venv = VecNormalize(DummyVecEnv([lambda: BB8Env()]))
    venv.obs_rms.mean[:] = np.linspace(-1, 1, BB8Env.OBS_SIZE)
    venv.obs_rms.var[:] = np.linspace(0.5, 2, BB8Env.OBS_SIZE)
    PPO("MlpPolicy", venv, policy_kwargs={"net_arch": [64, 64]}, device="cpu").save(tmp_path / "policy.zip")
    venv.save(str(tmp_path / "vecnormalize.pkl"))
    runner, net = PolicyRunner(tmp_path), export(tmp_path)
    obs = np.random.default_rng(0).normal(size=BB8Env.OBS_SIZE).astype(np.float32)
    np.testing.assert_allclose(forward(net, obs), np.clip(runner(obs), -1, 1), atol=1e-5)
