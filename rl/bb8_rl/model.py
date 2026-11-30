"""MJCF model of BB-8 for reinforcement learning ("version A", reduced).

The shell is a hollow sphere that rolls on the floor. The inner platform (motors,
LiPo, ballast, post) hangs from the shell's centre through a ball joint. The two
wheels pressing on the inner wall are not simulated as contacts: their effect is
a torque between platform and shell, computed by `bb8_rl.drive` from the wheel
speed targets, like the firmware's PI loop would.

Frames follow cad/parametros.scad: origin at the sphere centre, +x right (wheel
axis), +y forward, +z up.

Numbers marked MEASURE are estimates until they are measured on the robot
(see rl/README.md, "System identification").
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import mujoco


@dataclass
class Geometry:
    """Fixed geometry, from cad/parametros.scad."""

    shell_d: float = 0.330          # esfera_d
    shell_wall: float = 0.004       # pared
    wheel_d: float = 0.065          # rueda_d
    wheel_contact_x: float = 0.1045  # x_contacto: wheel contact distance from the centre, along x

    @property
    def shell_r(self) -> float:
        return self.shell_d / 2

    @property
    def inner_r(self) -> float:
        return self.shell_r - self.shell_wall

    @property
    def wheel_r(self) -> float:
        return self.wheel_d / 2

    @property
    def contact_depth(self) -> float:
        """Distance from the pitch axis (x through the centre) to the wheel contact."""
        return math.sqrt(self.inner_r**2 - self.wheel_contact_x**2)


@dataclass
class Physical:
    """Masses and friction. Nominal values; `randomize` perturbs them per episode."""

    shell_mass: float = 0.80         # MEASURE: printed PLA shell, both halves
    platform_mass: float = 1.30      # MEASURE: MDF + motors + LiPo + ballast + post (1–1.5 kg)
    platform_com_depth: float = 0.085  # MEASURE: centre of mass below the sphere centre (pendulum test)
    platform_inertia: tuple[float, float, float] = (0.0075, 0.0060, 0.0080)  # about the CoM, x y z
    floor_friction: float = 0.9      # shell on floor (sliding)
    rolling_friction: float = 0.002  # rolling resistance, m
    joint_friction: float = 0.02     # N·m, ball transfers and wheel scrub
    joint_damping: float = 0.01      # N·m·s/rad


@dataclass
class ModelSpec:
    geometry: Geometry = field(default_factory=Geometry)
    physical: Physical = field(default_factory=Physical)
    timestep: float = 0.002


def shell_inertia(mass: float, r: float) -> float:
    """Thin spherical shell."""
    return 2.0 / 3.0 * mass * r * r


def build_xml(spec: ModelSpec | None = None) -> str:
    spec = spec or ModelSpec()
    g, p = spec.geometry, spec.physical
    i_shell = shell_inertia(p.shell_mass, g.shell_r)
    ix, iy, iz = p.platform_inertia
    d = p.platform_com_depth
    axle_z = -(g.contact_depth - g.wheel_r)  # wheel axle height (z_eje in the CAD, ≈ −90 mm)
    post_top = g.inner_r - 0.012
    return f"""
<mujoco model="bb8">
  <compiler angle="radian" inertiafromgeom="false"/>
  <option timestep="{spec.timestep}" integrator="implicitfast" cone="elliptic"/>
  <visual><global offwidth="1280" offheight="720"/></visual>
  <asset>
    <texture name="grid" type="2d" builtin="checker" rgb1=".85 .83 .78" rgb2=".75 .72 .66" width="512" height="512"/>
    <material name="floor" texture="grid" texrepeat="10 10"/>
    <material name="shell" rgba=".95 .92 .86 .35"/>
    <material name="orange" rgba=".91 .47 .17 1"/>
    <material name="steel" rgba=".36 .40 .44 1"/>
    <material name="battery" rgba=".18 .43 .84 1"/>
  </asset>
  <worldbody>
    <light pos="0 0 3" dir="0 0 -1" directional="true"/>
    <geom name="floor" type="plane" size="0 0 0.05" material="floor"
          friction="{p.floor_friction} 0.005 {p.rolling_friction}" condim="6"/>
    <body name="shell" pos="0 0 {g.shell_r}">
      <freejoint name="shell"/>
      <inertial pos="0 0 0" mass="{p.shell_mass}" diaginertia="{i_shell} {i_shell} {i_shell}"/>
      <geom name="shell" type="sphere" size="{g.shell_r}" material="shell"
            friction="{p.floor_friction} 0.005 {p.rolling_friction}" condim="6"/>
      <geom name="band_a" type="cylinder" size="{g.shell_r * 1.001} 0.004" euler="0 1.5708 0"
            material="orange" contype="0" conaffinity="0"/>
      <geom name="band_b" type="cylinder" size="{g.shell_r * 1.001} 0.004" euler="1.5708 0 0"
            material="orange" contype="0" conaffinity="0"/>
      <body name="platform" pos="0 0 0">
        <joint name="platform" type="ball" damping="{p.joint_damping}" frictionloss="{p.joint_friction}"/>
        <inertial pos="0 0 {-d}" mass="{p.platform_mass}" diaginertia="{ix} {iy} {iz}"/>
        <site name="imu" pos="0 0 {axle_z + 0.03}"/>
        <geom name="deck" type="cylinder" size="0.105 0.003" pos="0 0 {axle_z + 0.02}"
              material="steel" contype="0" conaffinity="0" mass="0"/>
        <geom name="battery" type="box" size="0.022 0.069 0.016" pos="0 0 {axle_z - 0.025}"
              material="battery" contype="0" conaffinity="0" mass="0"/>
        <geom name="post" type="capsule" fromto="0 0 {axle_z + 0.02} 0 0 {post_top}" size="0.0125"
              material="steel" contype="0" conaffinity="0" mass="0"/>
        <geom name="wheel_l" type="cylinder" size="{g.wheel_r} 0.0125" euler="0 1.5708 0"
              pos="{-g.wheel_contact_x + 0.012} 0 {axle_z}" material="orange" contype="0" conaffinity="0" mass="0"/>
        <geom name="wheel_r" type="cylinder" size="{g.wheel_r} 0.0125" euler="0 1.5708 0"
              pos="{g.wheel_contact_x - 0.012} 0 {axle_z}" material="orange" contype="0" conaffinity="0" mass="0"/>
      </body>
    </body>
  </worldbody>
  <actuator>
    <!-- Torque of the platform on the shell, in the platform frame: x = drive (pitch), z = turn (yaw).
         bb8_rl.drive sets ctrl in N·m; the reaction acts on the shell. -->
    <motor name="drive" joint="platform" gear="1 0 0" ctrlrange="-5 5"/>
    <motor name="turn" joint="platform" gear="0 0 1" ctrlrange="-5 5"/>
  </actuator>
  <sensor>
    <gyro name="gyro" site="imu"/>
    <accelerometer name="accel" site="imu"/>
  </sensor>
</mujoco>
"""


def load(spec: ModelSpec | None = None) -> mujoco.MjModel:
    return mujoco.MjModel.from_xml_string(build_xml(spec))
