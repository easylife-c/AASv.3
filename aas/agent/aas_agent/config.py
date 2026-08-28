"""Typed configuration. A wrong config should crash at startup, never mid-dose.

Final hardware (decided by the team):
  - 10 fluids (water, N, P, K, Mg, Mn, Fe, Zn, S, Ca), each with its OWN dedicated
    peristaltic pump and a float switch — the pump picks the fluid.
  - 2 routing solenoid valves, one per node — the valve picks the destination.
  - A dose = open node valve -> run fluid pump -> stop pump -> close valve.
  - Soil 7-in-1 probe is read by the Pi over an RS485-USB adapter (NOT the
    Arduino), on a timer, wherever it is physically seated — see ProbePollCfg.
    The rail's motion system is retired; only its air/lux sensors are still
    read, over the read-only #SENSE command (sense_link.py).
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

FLUIDS = ("water", "N", "P", "K", "Mg", "Mn", "Fe", "Zn", "S", "Ca")


class SerialCfg(BaseModel):
    port: str = "/dev/ttyACM0"      # Arduino over USB. Motion is retired;
                                    # this link is now read-only air/lux.
    baud: int = 115200
    frame_timeout_sec: float = 20.0


class SoilProbeCfg(BaseModel):
    port: str = "/dev/ttyUSB0"      # RS485-USB adapter
    baud: int = 4800                 # JXCT-style default; some units use 9600
    slave_addr: int = 1
    read_retries: int = 3
    retry_delay_sec: float = 1.0


class MqttCfg(BaseModel):
    host: str = "localhost"
    port: int = 1883
    username: str | None = None
    password: str | None = None


class FluidCfg(BaseModel):
    """One fluid = one tank = one dedicated peristaltic pump + one float.
    A stopped peristaltic pump occludes its own tube, so every tank is
    always isolated — no valves needed on the tank side, and no failure
    mode can cross-contaminate stock solutions."""
    pump_pin: int                    # relay channel for this fluid's pump
    float_pin: int | None = None     # Pi GPIO, tank-empty float switch.
    # ^ null = no float fitted for this tank. Dosing then rests entirely on
    #   the software level (gate 6) and the daily caps, with no hardware
    #   ground truth: refill without tank_set, or a pump_flow_ml_per_sec
    #   that is off, and the agent will keep dosing from an empty tank
    #   believing it is full. Fit floats before running unattended.
    tank_ml: float = Field(default=1000.0, gt=0)   # initial software level
    pump_flow_ml_per_sec: float = Field(gt=0.05, lt=50)
    # ^ REQUIRED and per-pump: measure each of the 10 pumps into a cup for
    #   60 s. Even identical models drift a few percent with tubing wear.


class PlumbingCfg(BaseModel):
    """shared_line: all 10 pump outputs merge into one line before the node
    valves, so different fluids MEET in that shared segment — all dosing
    farm-wide is serialized while true. Only set false if you ever plumb
    fully separate per-node paths."""
    shared_line: bool = True


class ManifoldCfg(BaseModel):
    valve_settle_sec: float = Field(default=0.5, ge=0, le=5)
    flush_ml: float = Field(default=30.0, gt=0)    # water pushed between nutrients


class SafetyCfg(BaseModel):
    max_pump_seconds: float = Field(default=120.0, gt=0, le=600)
    max_dose_ml: float = Field(default=500.0, gt=0)
    daily_cap_ml: dict[str, float]   # per fluid, applied PER NODE per local day
    min_seconds_between_doses: float = Field(default=3600.0, ge=0)


class VpdCfg(BaseModel):
    """VPD-based irrigation modulation. Bands in kPa; multipliers scale the
    base irrigation interval (>1 = water less often, <1 = more often).
    ALL VALUES TUNE WITH ADVISOR — durian-specific comfort band is roughly
    0.4-0.8 kPa but verify for your microclimate."""
    enabled: bool = True
    low_band_kpa: float = Field(default=0.4, gt=0)
    mid_band_kpa: float = Field(default=0.8, gt=0)
    high_band_kpa: float = Field(default=1.5, gt=0)
    low_multiplier: float = Field(default=1.5, gt=0, le=5)     # humid -> less
    mid_multiplier: float = Field(default=0.75, gt=0, le=5)    # moderate -> more
    high_multiplier: float = Field(default=0.5, gt=0, le=5)    # hot/dry -> more
    night_lux_threshold: float = Field(default=1000.0, ge=0)
    night_multiplier: float = Field(default=1.5, gt=0, le=5)
    min_interval_hours: float = Field(default=2.0, gt=0)       # VPD can't beat this


class IrrigationCfg(BaseModel):
    """Schedule-with-skip: water each node every interval_hours, but skip if
    the probe's last reading for that node is recent and already wet."""
    interval_hours: float = Field(default=6.0, gt=0)
    dose_ml: float = Field(default=100.0, gt=0)
    check_interval_sec: float = Field(default=600.0, ge=10)
    skip_if_moist_above_pct: float = Field(default=55.0, ge=0, le=100)
    reading_max_age_hours: float = Field(default=6.0, gt=0)


class RailCfg(BaseModel):
    """Rail geometry. The MOTION system is retired — nothing in startup reads
    the four timing fields below any more (they belong to rail.py, which is
    dormant). node_count is still live: it bounds every node's rail_idx, and
    rail_idx is the index the read-only #SENSE command takes."""

    node_count: int = Field(ge=1)    # MUST match NODE_COUNT in the firmware
    # -- dormant: only rail.py reads these, and rail.py is not wired in ------
    patrol_dwell_sec: float = Field(default=10.0, gt=0)
    patrol_interval_sec: float = Field(default=1800.0, gt=0)
    dock_timeout_sec: float = Field(default=120.0, gt=0)
    sample_timeout_sec: float = Field(default=60.0, gt=0)  # sampling with no soil read


class ProbePollCfg(BaseModel):
    """Standalone probe sampling — THE way soil is read.

    Read the soil probe on a timer and attribute every reading to one node.
    The Pi owns the RS485 line directly, so soil chemistry never depended on
    the carriage; only the *choice of pot* did, and that is `node_id`. Since
    the rail's motion system was retired this is the only soil path there is —
    it is not a fallback for a dock cycle, it replaced one.

    Readings land in exactly the place a visit used to put them, so telemetry,
    irrigation, and the node card see no difference. What it does NOT do is
    record a rail visit — the rail strip keeps saying "not yet visited", which
    stays true.

    `air` extends the same idea to the carriage's own SHT31/BH1750: each tick
    also sends #SENSE, a read-only firmware command that returns one air/lux
    frame without moving anything (sense_link.py). It feeds VPD-modulated
    irrigation. Needs the Arduino connected with the rail firmware flashed;
    harmless when it is not — air stays blank and irrigation falls back to the
    plain schedule.

    Turning this off leaves the agent with no soil data at all: irrigation
    drops to a pure clock and the moisture skip check can never fire.
    """

    enabled: bool = True
    node_id: str | None = None       # must name a configured node when enabled
    interval_sec: float = Field(default=15.0, ge=5)
    air: bool = True                 # also poll the Arduino for air/lux


class CameraCfg(BaseModel):
    """On-demand capture from a camera wired to the Pi.

    The rail is retired, so nothing triggers a photo automatically any more —
    the only trigger left is `nodes/<id>/cmd/capture`. The routine path the
    advisor asked for is a phone: a person photographs the tree and posts it
    to /api/nodes/<id>/analyze from the dashboard, reaching the same Gemini
    pipeline without the agent at all. This config is for the wired-camera
    fallback; `enabled: false` is a perfectly normal setting now.

    backend picks the hardware path:
      mock     — no camera; copies sample_image (or an ffmpeg test pattern)
      v4l2     — USB webcam through ffmpeg
      gphoto2  — tethered mirrorless/DSLR over USB PTP (Sony a7 II, etc.)

    Uploading is what costs money (one Gemini call per photo), so
    min_interval_sec throttles per node independently of patrol cadence.
    """
    enabled: bool = False
    backend: str = "mock"
    device: str = "/dev/video0"            # v4l2 only
    video_size: str = "1920x1080"          # v4l2/mock; ignored by gphoto2
    input_format: str | None = "mjpeg"     # v4l2; null lets ffmpeg choose
    warmup_frames: int = Field(default=20, ge=1, le=30)
    exposure_mode: str = "auto"            # v4l2: auto | manual
    exposure_time: int = Field(default=1200, ge=1)   # manual only, units 100us
    exposure_gain: int = Field(default=128, ge=0)    # manual only
    capture_timeout_sec: float = Field(default=30.0, gt=0, le=300)
    gphoto_extra_args: list[str] = Field(default_factory=list)
    sample_image: str | None = None        # mock backend
    keep_originals: bool = True            # archive full-res under data_dir/photos
    upload_max_px: int = Field(default=2048, ge=0)   # 0 = upload untouched
    upload_quality: int = Field(default=90, ge=1, le=100)
    min_interval_sec: float = Field(default=3600.0, ge=0)   # per node — TUNE
    min_lux: float | None = None           # skip capture below this (null = off)
    upload: bool = True                    # false = archive on the Pi only
    backend_url: str = "http://localhost:8000"
    username: str | None = None            # service account, operator role
    password: str | None = None
    upload_timeout_sec: float = Field(default=180.0, gt=0)

    @field_validator("backend")
    @classmethod
    def known_backend(cls, v: str) -> str:
        if v not in ("mock", "v4l2", "gphoto2"):
            raise ValueError(f"camera.backend must be mock|v4l2|gphoto2, got {v!r}")
        return v

    @field_validator("exposure_mode")
    @classmethod
    def known_exposure_mode(cls, v: str) -> str:
        if v not in ("auto", "manual"):
            raise ValueError(
                f"camera.exposure_mode must be auto|manual, got {v!r}")
        return v

    def model_post_init(self, __context) -> None:
        if self.enabled and self.upload and not (self.username and self.password):
            raise ValueError(
                "camera.upload is true but username/password are unset — give "
                "the agent its service account (POST /api/auth/admin-register, "
                "role: operator), or set camera.upload: false to archive "
                "photos on the Pi without analysing them")


class NodeConfig(BaseModel):
    node_id: str
    rail_idx: int = Field(ge=0)      # dock position index on the belt axis
    valve_pin: int                   # relay channel for this node's routing
                                     # solenoid (sits on the PRESSURE side of
                                     # the pumps, where cheap solenoids open)


class AgentConfig(BaseModel):
    mock_hardware: bool = True
    data_dir: str = "./data"
    serial: SerialCfg = SerialCfg()
    soil_probe: SoilProbeCfg = SoilProbeCfg()
    mqtt: MqttCfg = MqttCfg()
    fluids: dict[str, FluidCfg]
    plumbing: PlumbingCfg = PlumbingCfg()
    manifold: ManifoldCfg = ManifoldCfg()
    safety: SafetyCfg
    irrigation: IrrigationCfg = IrrigationCfg()
    vpd: VpdCfg = VpdCfg()
    camera: CameraCfg = CameraCfg()
    rail: RailCfg
    probe_poll: ProbePollCfg = ProbePollCfg()
    nodes: list[NodeConfig]

    @field_validator("fluids")
    @classmethod
    def fluids_complete(cls, v: dict[str, FluidCfg]) -> dict[str, FluidCfg]:
        missing = set(FLUIDS) - set(v)
        extra = set(v) - set(FLUIDS)
        if missing:
            raise ValueError(f"fluids missing: {missing} (need all of {FLUIDS})")
        if extra:
            raise ValueError(f"unknown fluids: {extra}")
        return v

    @field_validator("nodes")
    @classmethod
    def nodes_valid(cls, v: list[NodeConfig]) -> list[NodeConfig]:
        if not v:
            raise ValueError("at least one node must be configured")
        ids = [n.node_id for n in v]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate node_id")
        idxs = [n.rail_idx for n in v]
        if len(idxs) != len(set(idxs)):
            raise ValueError("duplicate rail_idx")
        return v

    def model_post_init(self, __context) -> None:
        # One shared GPIO namespace: valve relays + floats + pump relays.
        # float_pin is None for a tank with no float fitted; those claim no
        # pin at all, so they are skipped rather than colliding with each
        # other as a pile of duplicate Nones.
        pins = [f.pump_pin for f in self.fluids.values()]
        pins += [f.float_pin for f in self.fluids.values()
                 if f.float_pin is not None]
        pins += [n.valve_pin for n in self.nodes]
        if len(pins) != len(set(pins)):
            dupes = sorted({p for p in pins if pins.count(p) > 1})
            raise ValueError(f"GPIO pin(s) reused: {dupes} — every pump, "
                             "float, and valve needs its own pin")
        missing = set(self.fluids) - set(self.safety.daily_cap_ml)
        if missing:
            raise ValueError(f"safety.daily_cap_ml missing fluids: {missing}")
        for n in self.nodes:
            if n.rail_idx >= self.rail.node_count:
                raise ValueError(f"{n.node_id}: rail_idx out of range")
        pp = self.probe_poll
        if pp.enabled:
            if pp.node_id is None:
                raise ValueError(
                    "probe_poll.enabled is true but probe_poll.node_id is unset "
                    "— name the node whose pot the probe is actually sitting in; "
                    "every polled reading is attributed to it")
        else:
            # Not fatal: a pumps-only bench run is legitimate. But this is the
            # only soil source there is now, so say so out loud rather than
            # letting irrigation quietly become a bare clock.
            import warnings
            warnings.warn(
                "probe_poll.enabled is false — the agent has NO soil data "
                "source (rail sampling is retired). Irrigation will run on "
                "the plain schedule and can never skip a wet pot.",
                stacklevel=2)
            if self.node(pp.node_id) is None:
                raise ValueError(
                    f"probe_poll.node_id {pp.node_id!r} is not a configured node")
        if self.safety.min_seconds_between_doses == 0:
            # Legitimate for a supervised demo (deploy/demo-mode.sh), dangerous
            # if left on. Warn on EVERY start so it cannot be forgotten: with
            # no cooldown and no tank floats fitted, the per-day cap is the
            # only thing standing between a repeated command and a flooded pot.
            import warnings
            warnings.warn(
                "safety.min_seconds_between_doses is 0 — the per-node/fluid "
                "dose COOLDOWN IS DISABLED. Fine for a supervised demo; do not "
                "leave the farm unattended like this. Restore with "
                "./deploy/demo-mode.sh off",
                stacklevel=2)

        v = self.vpd
        if not (v.low_band_kpa < v.mid_band_kpa < v.high_band_kpa):
            raise ValueError("vpd bands must be strictly increasing: "
                             "low < mid < high")

    def node(self, node_id: str) -> NodeConfig | None:
        for n in self.nodes:
            if n.node_id == node_id:
                return n
        return None

    def node_by_rail_idx(self, idx: int) -> NodeConfig | None:
        for n in self.nodes:
            if n.rail_idx == idx:
                return n
        return None


def load_config(path: str | Path = "config.yaml") -> AgentConfig:
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return AgentConfig.model_validate(raw)
