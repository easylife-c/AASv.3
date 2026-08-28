"""Ships rail-visit photos to the backend's analysis endpoint.

The agent normally speaks only MQTT, but images are the one payload that has
no business on a broker: multi-megabyte retained messages wedge Mosquitto and
the backend already owns the upload -> Gemini -> pending-card flow behind
POST /api/nodes/{id}/analyze. So this is a deliberate second channel — plain
HTTPS to the same API the dashboard uses.

Auth reuses the existing JWT stack rather than inventing an agent-only secret:
the agent logs in as a dedicated service account (operator role) and caches the
token until a 401 forces a refresh. Create it once, as an admin:

    POST /api/auth/admin-register  {"username": "rail-agent",
                                    "password": "...", "role": "operator"}

Analysis results still land as *pending* cards. Auto-capture changes who
presses the shutter, not who approves a dose — nothing here can actuate a pump.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Awaitable, Callable

from .camera import Camera, CaptureError, archive_path, downscale
from .config import CameraCfg

log = logging.getLogger(__name__)

EmitFn = Callable[[dict], Awaitable[None]]


class BackendClient:
    """Minimal authenticated client for the analysis endpoint."""

    def __init__(self, cfg: CameraCfg):
        self._cfg = cfg
        self._client = None
        self._token: str | None = None
        self._lock = asyncio.Lock()

    def _http(self):
        import httpx
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._cfg.backend_url.rstrip("/"),
                timeout=self._cfg.upload_timeout_sec)
        return self._client

    async def _login(self) -> str:
        r = await self._http().post(
            "/api/auth/login",
            data={"username": self._cfg.username, "password": self._cfg.password},
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        if r.status_code == 401:
            raise RuntimeError(
                f"backend rejected the service account '{self._cfg.username}' — "
                "create it with POST /api/auth/admin-register (role: operator)")
        r.raise_for_status()
        return r.json()["access_token"]

    async def _auth_header(self, force: bool = False) -> dict[str, str]:
        async with self._lock:
            if force or self._token is None:
                self._token = await self._login()
        return {"Authorization": f"Bearer {self._token}"}

    async def analyze(self, node_id: str, image: Path) -> dict:
        """Upload one photo. Returns the created Analysis row."""
        import httpx

        for attempt in (0, 1):
            headers = await self._auth_header(force=attempt == 1)
            with image.open("rb") as fh:
                files = {"file": (image.name, fh, "image/jpeg")}
                r = await self._http().post(
                    f"/api/nodes/{node_id}/analyze", files=files, headers=headers)
            if r.status_code == 401 and attempt == 0:
                continue        # token expired mid-patrol — re-login once
            if r.status_code == 502:
                # Backend persisted the row but Gemini was unreachable. The
                # photo is safe and visible; say so precisely.
                raise RuntimeError(
                    f"photo stored but analysis unavailable: {_detail(r)}")
            try:
                r.raise_for_status()
            except httpx.HTTPStatusError:
                raise RuntimeError(f"upload failed ({r.status_code}): {_detail(r)}")
            return r.json()
        raise RuntimeError("upload failed: token refused twice")

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def _detail(r) -> str:
    try:
        d = r.json().get("detail")
        return d if isinstance(d, str) else str(d)
    except Exception:
        return r.text[:200]


class PhotoPipeline:
    """capture -> archive -> downscale -> upload, per rail visit.

    Capture is awaited by the caller because the carriage has to still be
    parked at the node; upload is fired into a background task because the
    backend calls Gemini synchronously and 10-30s of inference must not eat
    the patrol dwell. `capture_now` is the exception — see below.
    """

    def __init__(self, cfg: CameraCfg, camera: Camera, data_dir: str,
                 emit_event: EmitFn, client: BackendClient | None):
        self._cfg = cfg
        self._camera = camera
        self._data_dir = data_dir
        self._emit = emit_event
        self._client = client                      # None = capture/archive only
        self._last: dict[str, float] = {}          # node_id -> monotonic
        self._tasks: set[asyncio.Task] = set()
        # One camera, two callers (the patrol and the dashboard's Capture now
        # button). Two ffmpeg processes on the same /dev/video0 — or two
        # gphoto2 tethers — fail with a device-busy error that reads like a
        # broken camera, so serialize the shutter rather than the whole
        # pipeline: uploads still overlap freely.
        self._shutter = asyncio.Lock()

    def _due(self, node_id: str) -> bool:
        if self._cfg.min_interval_sec <= 0:
            return True
        last = self._last.get(node_id)
        now = asyncio.get_event_loop().time()
        return last is None or (now - last) >= self._cfg.min_interval_sec

    async def on_visit(self, node_id: str, lux: float | None = None) -> None:
        """Called from rail.py once the probe is out of the soil. Swallows
        every failure into an alarm event — a camera fault must never
        propagate into the rail's sampling task."""
        if not self._due(node_id):
            log.debug("photo skipped for %s — inside min_interval_sec", node_id)
            return

        # A patrol runs at night too. Gemini reads an underexposed frame as
        # "too dark to identify" at full price, so gate on the lux the rail
        # already measured rather than paying to be told it is dark.
        floor = self._cfg.min_lux
        if floor is not None and lux is not None and lux < floor:
            await self._emit({"type": "photo_skipped", "node_id": node_id,
                              "detail": f"{lux:.0f} lux is below camera.min_lux "
                                        f"({floor:.0f}) — too dark to analyse"})
            return

        try:
            dest = await self._capture(node_id)
        except CaptureError as exc:
            await self._emit({"type": "alarm", "code": "photo_capture_failed",
                              "node_id": node_id, "detail": str(exc)})
            return
        except Exception as exc:                      # unexpected — still isolated
            log.exception("camera backend raised")
            await self._emit({"type": "alarm", "code": "photo_capture_failed",
                              "node_id": node_id, "detail": repr(exc)})
            return

        task = asyncio.get_event_loop().create_task(self._upload_bg(node_id, dest))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def capture_now(self, node_id: str) -> dict:
        """Shoot this node on demand, ignoring min_interval_sec and min_lux.

        A person pressing "Capture now" has already decided the photo is
        worth taking — the interval guard exists to stop an unattended patrol
        from spending Gemini calls, not to argue with an operator.

        Unlike on_visit this awaits the upload and *raises* on failure, so the
        caller's cmd_ack carries the analysis id (the dashboard opens straight
        onto the new pending card) or the reason there isn't one. Nothing here
        touches the rail, so it works with the carriage parked or dead.
        """
        dest = await self._capture(node_id)
        if self._client is None:
            return {"path": str(dest), "uploaded": False,
                    "detail": "camera.upload is false — archived on the Pi only"}
        row = await self._upload(node_id, dest)
        return {"path": str(dest), "uploaded": True,
                "analysis_id": row.get("id"), "species": row.get("species"),
                "deficiencies": row.get("deficiencies") or [],
                "status": row.get("status")}

    async def _capture(self, node_id: str) -> Path:
        """One still to the archive. Raises CaptureError."""
        dest = archive_path(self._data_dir, node_id)
        async with self._shutter:
            await self._camera.capture(dest)
        self._last[node_id] = asyncio.get_event_loop().time()
        await self._emit({"type": "photo_captured", "node_id": node_id,
                          "path": str(dest)})
        return dest

    async def _upload_bg(self, node_id: str, original: Path) -> None:
        """on_visit's upload arm: every failure becomes an alarm event, since
        there is no caller left to tell."""
        if self._client is None:
            return
        try:
            await self._upload(node_id, original)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._emit({"type": "alarm", "code": "photo_upload_failed",
                              "node_id": node_id, "detail": str(exc)})

    async def _upload(self, node_id: str, original: Path) -> dict:
        send = original
        try:
            scaled = original.with_name(original.stem + "_upload.jpg")
            send = await downscale(original, scaled, self._cfg.upload_max_px,
                                   self._cfg.upload_quality)
            row = await self._client.analyze(node_id, send)
        finally:
            if send is not original:
                send.unlink(missing_ok=True)
            if not self._cfg.keep_originals:
                original.unlink(missing_ok=True)
        await self._emit({
            "type": "photo_analyzed", "node_id": node_id,
            "analysis_id": row.get("id"),
            "detail": f"{row.get('species', 'unknown')} — "
                      f"{', '.join(row.get('deficiencies') or []) or 'no deficiencies'}"
                      " (pending human approval)",
        })
        return row

    async def stop(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
