"""Camera capture at a rail visit: USB webcam (V4L2) or tethered mirrorless
(gphoto2/PTP — Sony a7 II, Canon, Nikon, most bodies gphoto2 lists).

Both backends shell out instead of binding an imaging library. The Pi already
packages ffmpeg and gphoto2, and a subprocess with a hard kill is the only
reliable way to survive a camera that stops answering mid-capture — a tethered
mirrorless does exactly that when its battery dies or it drops to standby.

A capture must NEVER wedge the rail. Every call is bounded by
capture_timeout_sec and the process group is killed on timeout; rail.py turns
any failure into an alarm event and carries on, because a missed photo must not
leave the carriage parked with the probe in the soil.

Full-resolution frames are archived on the Pi under <data_dir>/photos. What
gets uploaded is a downscaled copy (upload_max_px): a 24 MP a7 II JPEG is
~12 MB, over the backend's max_upload_mb, and Gemini downsamples it anyway.
The original stays on disk so the high-res shot is never the thing you lose.
"""

from __future__ import annotations

import asyncio
import ctypes
import fcntl
import logging
import shutil
import time
from abc import ABC, abstractmethod
from pathlib import Path

from .config import CameraCfg

log = logging.getLogger(__name__)

# V4L2 control IDs and the VIDIOC_S_CTRL ioctl, hardcoded rather than pulled
# from a binding: v4l2-ctl is not installed on a stock Pi OS image and the
# python wrappers are unmaintained. struct v4l2_control is {__u32 id; __s32
# value;} — 8 bytes — so _IOWR('V', 28, 8) encodes to the constant below.
_VIDIOC_S_CTRL = 0xC008561C
_VIDIOC_G_CTRL = 0xC008561B
_VIDIOC_QUERYCTRL = 0xC0445624      # _IOWR('V', 36, struct v4l2_queryctrl)
_CID_EXPOSURE_AUTO = 0x009A0901     # menu: 1 = manual, 3 = aperture priority
_CID_EXPOSURE_ABSOLUTE = 0x009A0902  # units of 100us
_CID_GAIN = 0x00980913


class _V4l2Control(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint32), ("value", ctypes.c_int32)]


class _V4l2QueryCtrl(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint32), ("type", ctypes.c_uint32),
                ("name", ctypes.c_char * 32), ("minimum", ctypes.c_int32),
                ("maximum", ctypes.c_int32), ("step", ctypes.c_int32),
                ("default_value", ctypes.c_int32), ("flags", ctypes.c_uint32),
                ("reserved", ctypes.c_uint32 * 2)]


def _control_default(fh, cid: int, fallback: int) -> int:
    """The driver's own default for a control, or `fallback` if it will not
    say. Used to undo a manual override rather than guessing a value."""
    q = _V4l2QueryCtrl(id=cid)
    try:
        fcntl.ioctl(fh, _VIDIOC_QUERYCTRL, q)
    except OSError:
        return fallback
    return q.default_value


def _set_exposure(device: str, cfg: CameraCfg) -> None:
    """Force manual exposure on a UVC webcam before capture.

    Auto-exposure is the wrong default for an unattended rail: gain needs
    ~20 frames to settle, so a short capture yields a near-black frame, and
    a dark frame makes Gemini answer confidently and wrongly rather than
    fail. Pinning exposure makes every visit identical (measured spread of
    ~1 luma level, against ~24 on auto) and lets warmup_frames stay low.

    Re-applied per capture rather than once at startup because unplugging
    the camera resets UVC controls to their defaults, and the agent would
    otherwise keep shooting at whatever the body powered up with.

    'auto' actively restores auto-exposure rather than leaving the camera
    alone. UVC controls persist across open/close and across reboots of this
    process, so a body left in manual by an earlier run — or by a calibration
    session — stays pinned, and 'auto' would silently be a lie.

    Raises CaptureError if the controls will not take: an operator who asked
    for manual exposure must hear that they silently did not get it.
    """
    try:
        with open(device, "rb") as fh:
            if cfg.exposure_mode == "manual":
                # EXPOSURE_AUTO must reach manual first or the absolute set
                # is ignored.
                writes = ((_CID_EXPOSURE_AUTO, 1),
                          (_CID_EXPOSURE_ABSOLUTE, cfg.exposure_time),
                          (_CID_GAIN, cfg.exposure_gain))
            else:
                # 3 = aperture priority, the UVC name for "camera picks the
                # exposure". 0 and 2 are in the spec but most webcams reject
                # them. Gain has to be handed back separately: auto-exposure
                # only governs exposure *time*, so a gain left pinned at the
                # manual value quietly overexposes every auto shot (measured
                # 190/255 against 123 at the driver default).
                writes = ((_CID_EXPOSURE_AUTO, 3),
                          (_CID_GAIN, _control_default(fh, _CID_GAIN, 64)))
            for cid, value in writes:
                try:
                    fcntl.ioctl(fh, _VIDIOC_S_CTRL,
                                _V4l2Control(id=cid, value=value))
                except OSError as exc:
                    raise CaptureError(
                        f"camera.exposure_mode is {cfg.exposure_mode!r} but "
                        f"{device} rejected control 0x{cid:08X}={value} "
                        f"({exc}) — this camera may not support setting it. "
                        "List what it does support with: v4l2-ctl -d "
                        f"{device} --list-ctrls"
                    ) from exc
                # UVC drivers clamp an out-of-range value to the control's
                # limit and report success, so the write succeeding does not
                # mean the camera took what was asked for. Read back and say
                # so — otherwise a typo'd exposure_time is indistinguishable
                # from a working one until someone eyeballs the photos.
                got = _V4l2Control(id=cid, value=0)
                try:
                    fcntl.ioctl(fh, _VIDIOC_G_CTRL, got)
                except OSError:
                    continue        # readback unsupported; the write stands
                if got.value != value:
                    log.warning(
                        "%s clamped control 0x%08X: asked %d, got %d — the "
                        "value is outside the camera's supported range",
                        device, cid, value, got.value)
    except OSError as exc:
        raise CaptureError(
            f"cannot open {device} to set exposure: {exc}") from exc


class CaptureError(RuntimeError):
    """Capture failed. Always carries an operator-actionable message —
    these surface verbatim as alarm detail on the dashboard."""


async def _run(args: list[str], timeout: float) -> tuple[int, str]:
    """Run a command, hard-kill it past `timeout`, return (rc, stderr).

    start_new_session so the kill takes the whole process group: gphoto2
    forks helpers that outlive a plain terminate and then hold the USB claim,
    which makes every subsequent capture fail.
    """
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        import os
        import signal
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        await proc.wait()
        raise CaptureError(
            f"{Path(args[0]).name} did not finish within {timeout:.0f}s — "
            "camera asleep, USB cable, or (mirrorless) a dead battery."
        )
    return proc.returncode, (err or b"").decode("utf-8", "replace").strip()


def _require(binary: str, apt: str) -> str:
    path = shutil.which(binary)
    if path is None:
        raise CaptureError(f"'{binary}' is not installed — sudo apt install {apt}")
    return path


class Camera(ABC):
    """Capture one still to `dest`. Raises CaptureError; never returns a
    path that does not exist."""

    @abstractmethod
    async def capture(self, dest: Path) -> None: ...

    def describe(self) -> str:
        return self.__class__.__name__


class MockCamera(Camera):
    """No hardware. Copies sample_image if configured — point it at a real
    leaf photo to exercise the whole capture -> Gemini -> pending-card flow
    on a laptop — otherwise synthesizes a frame with ffmpeg."""

    def __init__(self, cfg: CameraCfg):
        self._cfg = cfg

    async def capture(self, dest: Path) -> None:
        sample = self._cfg.sample_image
        if sample:
            src = Path(sample).expanduser()
            if not src.is_file():
                raise CaptureError(f"camera.sample_image not found: {src}")
            shutil.copyfile(src, dest)
            return
        ffmpeg = _require("ffmpeg", "ffmpeg")
        rc, err = await _run(
            [ffmpeg, "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", f"testsrc=size={self._cfg.video_size}:rate=1",
             "-frames:v", "1", "-y", str(dest)],
            timeout=self._cfg.capture_timeout_sec,
        )
        if rc != 0 or not dest.exists():
            raise CaptureError(f"mock capture failed: {err or f'rc={rc}'}")


class V4l2Camera(Camera):
    """USB webcam via ffmpeg. Grabs warmup_frames and keeps only the last —
    a UVC webcam's first frames are black or badly exposed while auto-gain
    and white balance settle, and a black frame yields a confident, wrong
    Gemini answer rather than an obvious failure."""

    def __init__(self, cfg: CameraCfg):
        self._cfg = cfg

    async def capture(self, dest: Path) -> None:
        cfg = self._cfg
        ffmpeg = _require("ffmpeg", "ffmpeg")
        if not Path(cfg.device).exists():
            raise CaptureError(
                f"{cfg.device} does not exist — check the webcam is plugged in "
                "(v4l2-ctl --list-devices, or ls /dev/video* if v4l-utils "
                "is not installed)")
        _set_exposure(cfg.device, cfg)

        staging = dest.parent / f".{dest.stem}_warmup"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        try:
            args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "v4l2"]
            if cfg.input_format:
                args += ["-input_format", cfg.input_format]
            args += ["-video_size", cfg.video_size, "-i", cfg.device,
                     "-frames:v", str(cfg.warmup_frames), "-q:v", "2",
                     "-y", str(staging / "f_%03d.jpg")]
            rc, err = await _run(args, timeout=cfg.capture_timeout_sec)

            frames = sorted(staging.glob("f_*.jpg"))
            if not frames:
                hint = ""
                if cfg.input_format and "Invalid argument" in err:
                    hint = (f" — the camera may not support input_format "
                            f"'{cfg.input_format}' at {cfg.video_size}; try "
                            "input_format: null or run "
                            f"`ffmpeg -f v4l2 -list_formats all -i {cfg.device}`")
                raise CaptureError(f"webcam capture produced no frame: "
                                   f"{err or f'rc={rc}'}{hint}")
            shutil.move(str(frames[-1]), dest)
        finally:
            shutil.rmtree(staging, ignore_errors=True)


class Gphoto2Camera(Camera):
    """Tethered mirrorless/DSLR over USB PTP — the a7 II path.

    Sony bodies must be set to USB mode 'PC Remote' (MENU -> Setup -> USB
    Connection) or gphoto2 sees a storage device and cannot trigger. On a
    desktop-flavoured OS the gvfs volume monitor auto-claims the camera the
    instant it enumerates; we detect that specific failure and say so, since
    the raw gphoto2 message sends people down the wrong path.
    """

    def __init__(self, cfg: CameraCfg):
        self._cfg = cfg

    async def capture(self, dest: Path) -> None:
        cfg = self._cfg
        gphoto = _require("gphoto2", "gphoto2")
        args = [gphoto, "--capture-image-and-download",
                "--filename", str(dest), "--force-overwrite"]
        args += cfg.gphoto_extra_args
        rc, err = await _run(args, timeout=cfg.capture_timeout_sec)

        if rc != 0 or not dest.exists():
            low = err.lower()
            if "could not claim" in low or "-53" in err:
                raise CaptureError(
                    "another process holds the camera's USB interface. On a "
                    "desktop OS: systemctl --user stop "
                    "gvfs-gphoto2-volume-monitor (or apt remove "
                    "gvfs-backends on a headless Pi). Raw: " + err)
            if "could not detect any camera" in low:
                raise CaptureError(
                    "no camera detected over USB — check the cable, that the "
                    "body is powered on, and that USB mode is 'PC Remote' "
                    "(Sony) rather than mass storage. Raw: " + err)
            if "out of focus" in low or "focus" in low:
                raise CaptureError(
                    "the body refused to fire because autofocus could not "
                    "lock — switch the lens to MF or prefocus. Raw: " + err)
            raise CaptureError(f"gphoto2 capture failed: {err or f'rc={rc}'}")


def make_camera(cfg: CameraCfg) -> Camera:
    return {"mock": MockCamera, "v4l2": V4l2Camera,
            "gphoto2": Gphoto2Camera}[cfg.backend](cfg)


async def downscale(src: Path, dest: Path, max_px: int, quality: int,
                    timeout: float = 60.0) -> Path:
    """Bound the long edge at max_px for upload, preserving aspect ratio.

    Returns the path to upload — `src` itself if no resize is wanted or
    ffmpeg is unavailable. Never raises: failing to shrink is a reason to
    upload the original and let the backend's size check decide, not a
    reason to lose the visit's photo entirely.
    """
    if max_px <= 0:
        return src
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        log.warning("ffmpeg missing — uploading the full-resolution original; "
                    "it may exceed the backend's max_upload_mb")
        return src
    try:
        rc, err = await _run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(src),
             # min() against the source dimensions so a frame already smaller
             # than max_px is left alone. force_original_aspect_ratio=decrease
             # only fits the source into the box — on its own it happily
             # upscales, which turned every 1920x1080 webcam capture into a
             # larger 2048x1152 upload carrying no extra detail.
             "-vf", f"scale=w='min({max_px},iw)':h='min({max_px},ih)':"
                    "force_original_aspect_ratio=decrease:force_divisible_by=2",
             "-q:v", str(max(2, min(31, 31 - quality * 29 // 100))),
             "-y", str(dest)],
            timeout=timeout)
    except CaptureError as exc:
        log.warning("downscale timed out (%s) — uploading original", exc)
        return src
    if rc != 0 or not dest.exists():
        log.warning("downscale failed (%s) — uploading original", err or rc)
        return src
    return dest


def archive_path(data_dir: str, node_id: str, ext: str = ".jpg") -> Path:
    """<data_dir>/photos/<node_id>/<utc timestamp>.jpg — sorts chronologically
    and never collides across nodes.

    A patrol visits a node minutes apart, but an operator can press "Capture
    now" twice inside the same second; the name is only second-resolution, so
    suffix a counter rather than let the second shot overwrite the first.
    """
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    out = Path(data_dir).expanduser() / "photos" / node_id
    out.mkdir(parents=True, exist_ok=True)
    dest = out / f"{stamp}{ext}"
    n = 1
    while dest.exists():
        dest = out / f"{stamp}_{n}{ext}"
        n += 1
    return dest
