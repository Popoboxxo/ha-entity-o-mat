#!/usr/bin/env python3
"""End-to-end check against a real Home Assistant 2026.11 instance.

Run with the test instance's interpreter (it ships aiohttp):

    /home/hermes/ha-test/venv/bin/python scripts/e2e/run_e2e.py \
        --base-url http://127.0.0.1:8123 \
        --token-file /home/hermes/ha-test/token

What it proves (in order):

1. onboarding + long-lived access token work,
2. ``entity_o_mat.snapshot`` reads real ``states``/``statistics`` rows,
3. ``entity_o_mat.diff`` reports identical content for the same snapshot,
4. ``entity_o_mat.restore`` with ``confirm_write`` writes rows for a new entity,
5. a snapshot of the restored entity diffs identical to the source (I4 at DB level),
6. ``entity_o_mat.undo`` removes exactly the written rows again.

The script is idempotent per run: it always restores into
``sensor.power_a_copy`` and undoes that restore at the end.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp

SOURCE_ENTITY = "sensor.power_a_sensor"
TARGET_ENTITY = "sensor.power_a_copy"
POWER_INPUT = "input_number.power_a"
ENERGY_INPUT = "input_number.energy_a"


class E2EFailure(RuntimeError):
    pass


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Harness:
    def __init__(self, session: aiohttp.ClientSession, base_url: str, token: str) -> None:
        self.session = session
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

    async def get(self, path: str) -> Any:
        async with self.session.get(self.base_url + path, headers=self.headers) as resp:
            body = await resp.text()
            if resp.status >= 400:
                raise E2EFailure(f"GET {path} -> {resp.status}: {body[:400]}")
            return json.loads(body) if body else None

    async def post(self, path: str, payload: Any) -> Any:
        async with self.session.post(
            self.base_url + path, headers=self.headers, json=payload
        ) as resp:
            body = await resp.text()
            if resp.status >= 400:
                raise E2EFailure(f"POST {path} -> {resp.status}: {body[:400]}")
            return json.loads(body) if body else None

    async def call(
        self, domain: str, service: str, data: dict[str, Any], *, response: bool = False
    ) -> Any:
        url = f"/api/services/{domain}/{service}"
        if response:
            url += "?return_response"
        result = await self.post(url, data)
        if response and isinstance(result, dict):
            return result.get("service_response", result)
        return result

    async def ws_call(self, msg_type: str, **payload: Any) -> Any:
        ws_url = (
            self.base_url.replace("https://", "wss://").replace("http://", "ws://")
            + "/api/websocket"
        )
        # A dedicated session keeps the WS independent from the long-lived REST
        # session used for the rest of the run.
        async with aiohttp.ClientSession() as ws_session:
            return await self._ws_call(ws_session, ws_url, msg_type, payload)

    async def _ws_call(
        self,
        session: aiohttp.ClientSession,
        ws_url: str,
        msg_type: str,
        payload: dict[str, Any],
    ) -> Any:
        async with session.ws_connect(ws_url) as ws:
            hello = await ws.receive_json()
            if hello.get("type") != "auth_required":
                raise E2EFailure(f"unexpected WS hello: {hello}")
            await ws.send_json({"type": "auth", "access_token": self.token})
            auth = await ws.receive_json()
            if auth.get("type") != "auth_ok":
                raise E2EFailure(f"WS auth failed: {auth}")
            await ws.send_json({"id": 1, "type": msg_type, **payload})
            result = await ws.receive_json()
            if not result.get("success"):
                raise E2EFailure(f"WS {msg_type} failed: {result}")
            return result.get("result")

    async def asset_status(self, path: str) -> int:
        async with self.session.get(self.base_url + path, headers=self.headers) as resp:
            return resp.status

    async def state(self, entity_id: str) -> dict[str, Any] | None:
        try:
            return await self.get(f"/api/states/{entity_id}")
        except E2EFailure:
            return None

    async def wait_ready(self, timeout_s: int = 180) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                async with self.session.get(self.base_url + "/api/onboarding") as resp:
                    if resp.status < 500:
                        return
            except aiohttp.ClientError:
                pass
            await asyncio.sleep(2)
        raise E2EFailure("Home Assistant did not become ready in time")

    async def ensure_services(self, timeout_s: int = 60) -> None:
        required = {
            "entity_o_mat.snapshot",
            "entity_o_mat.restore",
            "entity_o_mat.diff",
            "entity_o_mat.undo",
        }
        deadline = time.monotonic() + timeout_s
        missing: set[str] = required
        while time.monotonic() < deadline:
            services = await self.get("/api/services")
            names = {
                item["domain"] + "." + service
                for item in services
                for service in item.get("services", {})
            }
            missing = required - names
            if not missing:
                return
            await asyncio.sleep(2)
        raise E2EFailure(f"services not registered: {sorted(missing)}")

    async def ensure_config_entry(self) -> None:
        """Create the config entry through the REST config-flow API."""
        entries = await self.get("/api/config/config_entries/entry?domain=entity_o_mat")
        if entries:
            return

        result = await self.post("/api/config/config_entries/flow", {"handler": "entity_o_mat"})
        if result.get("type") == "form":
            result = await self.post(
                f"/api/config/config_entries/flow/{result['flow_id']}",
                {},
            )
        if result.get("type") not in ("create_entry", "abort"):
            raise E2EFailure(f"config flow did not complete: {result}")
        if result.get("type") == "abort" and result.get("reason") != "already_configured":
            raise E2EFailure(f"config flow aborted: {result.get('reason')}")


async def _token_is_valid(session: aiohttp.ClientSession, base_url: str, token: str) -> bool:
    async with session.get(
        base_url + "/api/", headers={"Authorization": f"Bearer {token}"}
    ) as resp:
        return resp.status == 200


_AUTH_HANDLER_TYPE = "homeassistant"


async def _login_token(session: aiohttp.ClientSession, base_url: str) -> str:
    """Log in with the E2E owner credentials and return an access token."""
    client_id = base_url.rstrip("/") + "/"
    async with session.post(
        base_url + "/auth/login_flow",
        json={
            "client_id": client_id,
            # HA 2026.11 expects the auth handler as a 2-tuple
            # [provider_type, provider_name]; a bare string is rejected with
            # 400 "expected a list at 'handler'".
            "handler": [_AUTH_HANDLER_TYPE, None],
            "redirect_uri": client_id,
        },
    ) as resp:
        body = await resp.text()
        if resp.status >= 400:
            raise E2EFailure(f"login flow start failed: {resp.status} {body[:400]}")
        flow_id = json.loads(body)["flow_id"]

    async with session.post(
        base_url + f"/auth/login_flow/{flow_id}",
        json={
            "client_id": client_id,
            "username": "e2e",
            "password": "entity-o-mat-e2e",
        },
    ) as resp:
        body = await resp.text()
        if resp.status >= 400:
            raise E2EFailure(f"login failed: {resp.status} {body[:400]}")
        auth_code = json.loads(body).get("result")
        if not auth_code:
            raise E2EFailure(f"login flow returned no code: {body[:400]}")

    async with session.post(
        base_url + "/auth/token",
        data={
            "grant_type": "authorization_code",
            "code": auth_code,
            "client_id": client_id,
        },
    ) as resp:
        body = await resp.text()
        if resp.status >= 400:
            raise E2EFailure(f"token exchange failed: {resp.status} {body[:400]}")
        return json.loads(body)["access_token"]


async def create_token(session: aiohttp.ClientSession, base_url: str, token_file: Path) -> str:
    """Return a valid stored token, log in, or complete onboarding once."""
    if token_file.is_file():
        token = token_file.read_text(encoding="utf-8").strip()
        if token and await _token_is_valid(session, base_url, token):
            return token
        if token:
            # Expired access token: refresh by logging in with the E2E owner.
            token = await _login_token(session, base_url)
            token_file.write_text(token + "\n", encoding="utf-8")
            token_file.chmod(0o600)
            return token

    async with session.get(base_url + "/api/onboarding") as resp:
        steps = await resp.json()
    user_step = next((step for step in steps if step.get("step") == "user"), None)
    if user_step is None:
        raise E2EFailure("onboarding endpoint unavailable")

    if user_step.get("done"):
        token = os.environ.get("HA_TOKEN", "").strip()
        if not token:
            raise E2EFailure("instance is already onboarded; pass HA_TOKEN or write the token file")
        token_file.write_text(token + "\n", encoding="utf-8")
        token_file.chmod(0o600)
        return token

    client_id = base_url.rstrip("/") + "/"
    payload = {
        "client_id": client_id,
        "name": "E2E Runner",
        "username": "e2e",
        "password": "entity-o-mat-e2e",
        "language": "de",
    }
    async with session.post(base_url + "/api/onboarding/users", json=payload) as resp:
        body = await resp.text()
        if resp.status >= 400:
            raise E2EFailure(f"onboarding user failed: {resp.status} {body[:400]}")
        auth_code = json.loads(body)["auth_code"]

    form = {
        "grant_type": "authorization_code",
        "code": auth_code,
        "client_id": client_id,
    }
    async with session.post(base_url + "/auth/token", data=form) as resp:
        body = await resp.text()
        if resp.status >= 400:
            raise E2EFailure(f"token exchange failed: {resp.status} {body[:400]}")
        token = json.loads(body)["access_token"]

    token_file.write_text(token + "\n", encoding="utf-8")
    token_file.chmod(0o600)
    return token


async def generate_history(harness: Harness, rounds: int = 45) -> None:
    """Drive two helper entities for ~45s so the recorder has fresh states."""
    for index in range(rounds):
        power = 120 + (index % 10) * 15
        energy = 100.0 + index * 0.05
        await harness.call("input_number", "set_value", {"entity_id": POWER_INPUT, "value": power})
        await harness.call(
            "input_number", "set_value", {"entity_id": ENERGY_INPUT, "value": energy}
        )
        if index % 5 == 0:
            print(f"  history {index + 1}/{rounds}", flush=True)
        await asyncio.sleep(1)


async def import_statistics(harness: Harness, now: datetime) -> None:
    """Seed two hourly statistics rows through the E2E driver component.

    The recorder would only compile hourly statistics at minute :55, which is
    too slow for a repeatable check, so the test driver imports them through
    the official ``async_import_statistics`` API.
    """
    hour = now.replace(minute=0, second=0, microsecond=0)
    points = []
    for offset, mean in ((-2, 118.0), (-1, 124.0), (0, 131.0)):
        start = hour + timedelta(hours=offset)
        points.append(
            {
                "start": _iso(start),
                "mean": mean,
                "min": mean - 8,
                "max": mean + 9,
                "state": mean,
            }
        )
    await harness.call(
        "e2e_driver",
        "import_statistics",
        {
            "entity_id": SOURCE_ENTITY,
            "unit_of_measurement": "W",
            "points": points,
        },
    )
    await asyncio.sleep(3)


async def wait_for_statistics(
    harness: Harness, window_start: datetime, timeout_s: int
) -> dict[str, Any]:
    """Wait until the recorder compiled long-term statistics for the source."""
    deadline = time.monotonic() + timeout_s
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        try:
            result = await harness.call(
                "recorder",
                "get_statistics",
                {
                    "start_time": _iso(window_start),
                    "statistic_ids": [SOURCE_ENTITY],
                    "period": "hour",
                    "types": ["mean", "state"],
                },
                response=True,
            )
        except E2EFailure as err:
            print(f"  statistics probe {attempt}: {err}", flush=True)
            await asyncio.sleep(10)
            continue

        statistics = result.get("statistics", result) if isinstance(result, dict) else None
        rows = statistics.get(SOURCE_ENTITY) if isinstance(statistics, dict) else None
        if rows:
            print(f"  statistics available after {attempt} probes", flush=True)
            return result
        if attempt % 6 == 0:
            print(f"  waiting for statistics ({attempt} probes)", flush=True)
        await asyncio.sleep(10)
    raise E2EFailure(
        f"no long-term statistics for {SOURCE_ENTITY} within {timeout_s}s; "
        "check recorder/statistics in the HA log"
    )


async def run(args: argparse.Namespace) -> None:
    token_file = Path(args.token_file)
    timeout = aiohttp.ClientTimeout(total=300)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        harness = Harness(session, args.base_url, token="")
        await harness.wait_ready()

        token = await create_token(session, args.base_url, token_file)
        harness = Harness(session, args.base_url, token=token)
        await harness.ensure_config_entry()
        await harness.ensure_services()
        print("config entry loaded, services registered", flush=True)

        now = datetime.now(tz=UTC)
        window_start = now - timedelta(minutes=90)
        window_end = now + timedelta(minutes=1)

        print("generating recorder history", flush=True)
        await generate_history(harness)
        await import_statistics(harness, datetime.now(tz=UTC))
        await wait_for_statistics(harness, window_start, args.statistics_timeout)

        snapshot_payload = {
            "entity_id": SOURCE_ENTITY,
            "start": _iso(window_start),
            "end": _iso(window_end),
            "dry_run": False,
        }
        print("snapshot source", flush=True)
        source = await harness.call("entity_o_mat", "snapshot", snapshot_payload, response=True)
        snapshot_id = source["snapshot_id"]
        if not source.get("stored"):
            raise E2EFailure(f"snapshot not stored: {source}")
        if source["counts"]["states"] == 0 or source["counts"]["statistics"] == 0:
            raise E2EFailure(f"snapshot is incomplete: {source['counts']}")
        print(f"  snapshot {snapshot_id[:16]}… {source['counts']}", flush=True)

        same = await harness.call(
            "entity_o_mat",
            "diff",
            {"snapshot_a": snapshot_id, "snapshot_b": snapshot_id},
            response=True,
        )
        if not same.get("identical"):
            raise E2EFailure(f"self diff is not identical: {same}")
        print("self diff identical", flush=True)

        print("clearing target entity", flush=True)
        await harness.call("e2e_driver", "clear_entity", {"entity_id": TARGET_ENTITY})
        # Let the recorder commit its queue before writing rows for the target.
        await asyncio.sleep(3)

        # Safety gate (I3): without confirm_write the restore stays plan-only
        # and must not touch the recorder.
        print("restore without confirm_write stays plan-only", flush=True)
        planned = await harness.call(
            "entity_o_mat",
            "restore",
            {
                "snapshot_id": snapshot_id,
                "entity_id": TARGET_ENTITY,
                "dry_run": False,
                "change_reason": "e2e gate probe",
            },
            response=True,
        )
        if planned.get("recorder_written"):
            raise E2EFailure(f"restore wrote without confirm_write: {planned}")
        probe = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": TARGET_ENTITY,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
            },
            response=True,
        )
        if probe["counts"]["states"] != 0:
            raise E2EFailure(
                f"plan-only restore wrote rows into {TARGET_ENTITY}: {probe['counts']}"
            )

        restore_payload = {
            "snapshot_id": snapshot_id,
            "entity_id": TARGET_ENTITY,
            "dry_run": False,
            "confirm_write": True,
            "change_reason": "e2e clone",
        }
        print("restore into target", flush=True)
        restore = await harness.call("entity_o_mat", "restore", restore_payload, response=True)
        if not restore.get("recorder_written"):
            raise E2EFailure(f"restore did not write: {restore}")
        receipt_id = restore["receipt_id"]
        if not restore["receipt"]["state_row_ids"]:
            raise E2EFailure(f"restore wrote no state rows: {restore['receipt']}")
        print(
            f"  wrote {len(restore['receipt']['state_row_ids'])} states, "
            f"{len(restore['receipt']['statistics_row_ids'])} statistics",
            flush=True,
        )

        # Conflict guard: a second restore into the now-populated window must
        # be refused instead of duplicating the timeline.
        print("second restore into the populated window is refused", flush=True)
        try:
            await harness.call("entity_o_mat", "restore", restore_payload, response=True)
        except E2EFailure:
            pass
        else:
            raise E2EFailure(
                "second restore into a populated window was accepted (duplicated states)"
            )

        copy = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": TARGET_ENTITY,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
            },
            response=True,
        )
        comparison = await harness.call(
            "entity_o_mat",
            "diff",
            {"snapshot_a": snapshot_id, "snapshot_b": copy["snapshot_id"]},
            response=True,
        )
        if not comparison.get("identical"):
            raise E2EFailure(f"restored copy differs from source: {comparison}")
        print("restored copy diffs identical to source (I4 at DB level)", flush=True)

        print("undo restore", flush=True)
        undone = await harness.call(
            "entity_o_mat", "undo", {"receipt_id": receipt_id}, response=True
        )
        if undone["deleted_states"] == 0:
            raise E2EFailure(f"undo deleted no states: {undone}")
        print(f"  deleted {undone['deleted_states']} states", flush=True)

        after = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": TARGET_ENTITY,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
            },
            response=True,
        )
        if after["counts"]["states"] != 0:
            raise E2EFailure(f"undo left states behind: {after['counts']}")
        print("undo verified: target window is empty", flush=True)

        print("websocket + panel asset", flush=True)
        snapshots = await harness.ws_call("entity_o_mat/list_snapshots")
        if not any(item["snapshot_id"] == snapshot_id for item in snapshots):
            raise E2EFailure("snapshot missing from entity_o_mat/list_snapshots")
        preview = await harness.ws_call(
            "entity_o_mat/preview",
            action="analyze",
            data={"entity_id": SOURCE_ENTITY},
        )
        if preview.get("state_count", 0) == 0:
            raise E2EFailure(f"WS analyze preview empty: {preview}")
        timeline = await harness.ws_call(
            "entity_o_mat/timeline", snapshot_id=snapshot_id, max_points=200
        )
        if not timeline.get("points") or timeline.get("total_states", 0) == 0:
            raise E2EFailure(f"WS timeline empty: {timeline}")
        live_timeline = await harness.ws_call(
            "entity_o_mat/timeline",
            entity_id=SOURCE_ENTITY,
            start=_iso(window_start),
            end=_iso(window_end),
            max_points=200,
        )
        if not live_timeline.get("points"):
            raise E2EFailure(f"WS live overlay empty: {live_timeline}")
        asset = await harness.asset_status("/entity_o_mat_static/eom-panel.js")
        if asset != 200:
            raise E2EFailure(f"panel asset not served: HTTP {asset}")
        print(f"  {len(snapshots)} snapshots, analyze states={preview['state_count']}", flush=True)

        print("clone into a fresh entity", flush=True)
        clone_entity = "sensor.power_a_clone"
        await harness.call("e2e_driver", "clear_entity", {"entity_id": clone_entity})
        cloned = await harness.call(
            "entity_o_mat",
            "clone",
            {
                "snapshot_id": snapshot_id,
                "entity_id": clone_entity,
                "dry_run": False,
                "confirm_write": True,
                "change_reason": "e2e clone",
            },
            response=True,
        )
        if not cloned.get("recorder_written"):
            raise E2EFailure(f"clone did not write: {cloned}")
        clone_snapshot = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": clone_entity,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
            },
            response=True,
        )
        clone_diff = await harness.call(
            "entity_o_mat",
            "diff",
            {"snapshot_a": snapshot_id, "snapshot_b": clone_snapshot["snapshot_id"]},
            response=True,
        )
        if not clone_diff.get("identical"):
            raise E2EFailure(f"clone differs from source: {clone_diff}")
        cloned_undo = await harness.call(
            "entity_o_mat", "undo", {"receipt_id": cloned["receipt_id"]}, response=True
        )
        if not cloned_undo.get("removed_registry_entry"):
            raise E2EFailure(f"clone undo left the registry entry: {cloned_undo}")
        left = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": clone_entity,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
            },
            response=True,
        )
        if left["counts"]["states"] != 0:
            raise E2EFailure(f"clone undo left rows: {left['counts']}")
        print("  clone identical, registry removed by undo", flush=True)

        print("splice into a new entity", flush=True)
        splice_entity = "sensor.power_a_splice"
        await harness.call("e2e_driver", "clear_entity", {"entity_id": splice_entity})
        spliced = await harness.call(
            "entity_o_mat",
            "splice",
            {
                "snapshot_id": snapshot_id,
                "entity_id": splice_entity,
                "strategy": "gap_fill",
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
                "confirm_write": True,
            },
            response=True,
        )
        if not spliced.get("recorder_written") or spliced.get("added_states", 0) == 0:
            raise E2EFailure(f"splice wrote nothing: {spliced}")
        splice_snapshot = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": splice_entity,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
            },
            response=True,
        )
        splice_diff = await harness.call(
            "entity_o_mat",
            "diff",
            {"snapshot_a": snapshot_id, "snapshot_b": splice_snapshot["snapshot_id"]},
            response=True,
        )
        if not splice_diff.get("identical"):
            raise E2EFailure(f"splice result differs: {splice_diff}")
        print(f"  spliced {spliced['added_states']} states", flush=True)

        print("sanitize scales the spliced timeline", flush=True)
        sanitized = await harness.call(
            "entity_o_mat",
            "sanitize",
            {
                "entity_id": splice_entity,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "scale": 2.0,
                "dry_run": False,
                "confirm_write": True,
            },
            response=True,
        )
        if not sanitized.get("recorder_written") or sanitized.get("scaled_states", 0) == 0:
            raise E2EFailure(f"sanitize scaled nothing: {sanitized}")
        await harness.call(
            "entity_o_mat", "undo", {"receipt_id": sanitized["receipt_id"]}, response=True
        )
        downsampled = await harness.call(
            "entity_o_mat",
            "sanitize",
            {
                "entity_id": splice_entity,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "downsample_seconds": 300,
                "dry_run": False,
                "confirm_write": True,
            },
            response=True,
        )
        if not downsampled.get("recorder_written") or downsampled.get("downsampled", 0) == 0:
            raise E2EFailure(f"downsample did nothing: {downsampled}")
        await harness.call(
            "entity_o_mat",
            "undo",
            {"receipt_id": downsampled["receipt_id"]},
            response=True,
        )
        restored = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": splice_entity,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
            },
            response=True,
        )
        if restored["counts"]["states"] != splice_snapshot["counts"]["states"]:
            raise E2EFailure(f"sanitize undo did not restore the timeline: {restored['counts']}")
        await harness.call(
            "entity_o_mat", "undo", {"receipt_id": spliced["receipt_id"]}, response=True
        )
        print("  scaled and restored by undo", flush=True)

        print("analyze reports deeper footprint", flush=True)
        deep = await harness.call(
            "entity_o_mat",
            "analyze",
            {
                "entity_id": SOURCE_ENTITY,
                "start": _iso(window_start),
                "end": _iso(window_end),
            },
            response=True,
        )
        if not deep.get("database") or deep["database"].get("states", 0) == 0:
            raise E2EFailure(f"analyze footprint missing: {deep.get('database')}")
        if deep["database"].get("statistics_short_term", 0) == 0:
            raise E2EFailure(f"analyze short-term footprint missing: {deep['database']}")
        if "external_sinks" not in deep:
            raise E2EFailure("analyze did not report external sinks")
        if "energy_dashboard" not in deep:
            raise E2EFailure("analyze did not report Energy Dashboard references")
        energy = await harness.call(
            "entity_o_mat",
            "energy_swap",
            {
                "from_statistic_id": SOURCE_ENTITY,
                "to_statistic_id": "sensor.e2e_energy_target",
            },
            response=True,
        )
        if energy.get("recorder_written"):
            raise E2EFailure(f"energy_swap dry run wrote: {energy}")
        if "changed_paths" not in energy:
            raise E2EFailure(f"energy_swap returned no preview: {energy}")
        print(
            f"  db states={deep['database']['states']}, "
            f"short_term={deep['database']['statistics_short_term']}",
            flush=True,
        )

        print("operations lists the version history", flush=True)
        ops = await harness.call(
            "entity_o_mat",
            "operations",
            {"entity_id": SOURCE_ENTITY, "limit": 50},
            response=True,
        )
        if not ops.get("snapshots") or not ops.get("journal"):
            raise E2EFailure(f"operations history is empty: {ops}")
        if not any(entry.get("action") == "snapshot" for entry in ops["journal"]):
            raise E2EFailure("operations journal has no snapshot entry")
        print(
            f"  {len(ops['snapshots'])} snapshots, {len(ops['journal'])} journal entries",
            flush=True,
        )

        print("restore strategies into a fresh entity", flush=True)
        strategy_entity = "sensor.power_a_strategy"
        await harness.call("e2e_driver", "clear_entity", {"entity_id": strategy_entity})
        first = await harness.call(
            "entity_o_mat",
            "restore",
            {
                "snapshot_id": snapshot_id,
                "entity_id": strategy_entity,
                "strategy": "gap_fill",
                "dry_run": False,
                "confirm_write": True,
                "change_reason": "e2e gap_fill",
            },
            response=True,
        )
        if not first.get("recorder_written") or not first.get("receipt_id"):
            raise E2EFailure(f"gap_fill restore did not write: {first}")
        second = await harness.call(
            "entity_o_mat",
            "restore",
            {
                "snapshot_id": snapshot_id,
                "entity_id": strategy_entity,
                "strategy": "overwrite",
                "dry_run": False,
                "confirm_write": True,
                "change_reason": "e2e overwrite",
                "write_state": False,
            },
            response=True,
        )
        if not second.get("recorder_written"):
            raise E2EFailure(f"overwrite restore was refused: {second}")
        if not second.get("pre_snapshot_id"):
            raise E2EFailure("overwrite restore did not report a pre-snapshot")
        strategy_snapshot = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": strategy_entity,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
            },
            response=True,
        )
        strategy_diff = await harness.call(
            "entity_o_mat",
            "diff",
            {"snapshot_a": snapshot_id, "snapshot_b": strategy_snapshot["snapshot_id"]},
            response=True,
        )
        if not strategy_diff.get("identical"):
            raise E2EFailure(f"overwrite restore differs from source: {strategy_diff}")
        await harness.call(
            "entity_o_mat", "undo", {"receipt_id": second["receipt_id"]}, response=True
        )
        await harness.call(
            "entity_o_mat", "undo", {"receipt_id": first["receipt_id"]}, response=True
        )
        print("  gap_fill + overwrite wrote and undid", flush=True)

        print("commit a sandbox snapshot onto a target", flush=True)
        commit_entity = "sensor.power_a_commit"
        await harness.call("e2e_driver", "clear_entity", {"entity_id": commit_entity})
        committed = await harness.call(
            "entity_o_mat",
            "commit_sandbox",
            {
                "entity_id": commit_entity,
                "snapshot_id": snapshot_id,
                "strategy": "overwrite",
                "dry_run": False,
                "confirm_write": True,
                "change_reason": "e2e sandbox commit",
            },
            response=True,
        )
        if not committed.get("recorder_written"):
            raise E2EFailure(f"commit_sandbox did not write: {committed}")
        committed_snapshot = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": commit_entity,
                "start": _iso(window_start),
                "end": _iso(window_end),
                "dry_run": False,
            },
            response=True,
        )
        commit_diff = await harness.call(
            "entity_o_mat",
            "diff",
            {"snapshot_a": snapshot_id, "snapshot_b": committed_snapshot["snapshot_id"]},
            response=True,
        )
        if not commit_diff.get("identical"):
            raise E2EFailure(f"sandbox commit differs from source: {commit_diff}")
        await harness.call(
            "entity_o_mat", "undo", {"receipt_id": committed["receipt_id"]}, response=True
        )
        print("  sandbox commit identical, undone", flush=True)

        print("sum propagation shifts every later statistics row", flush=True)
        sum_target = "sensor.e2e_sum_target"
        sum_source = "sensor.e2e_sum_source"
        for entity in (sum_target, sum_source):
            await harness.call("e2e_driver", "clear_sum_series", {"entity_id": entity})

        async def seed(entity_id: str, points: list[tuple[str, float]]) -> None:
            await harness.call(
                "e2e_driver",
                "seed_sum_series",
                {
                    "entity_id": entity_id,
                    "points": [{"ts": ts, "sum": total} for ts, total in points],
                },
            )

        await seed(
            sum_target,
            [
                ("2026-11-01T01:00:00Z", 10.0),
                ("2026-11-01T02:00:00Z", 20.0),
                ("2026-11-01T03:00:00Z", 30.0),
                ("2026-11-01T04:00:00Z", 40.0),
            ],
        )
        await seed(
            sum_source,
            [("2026-11-01T01:00:00Z", 10.0), ("2026-11-01T02:00:00Z", 25.0)],
        )
        sum_window = {
            "start": "2026-11-01T01:00:00Z",
            "end": "2026-11-01T02:00:00Z",
        }
        sum_snapshot = await harness.call(
            "entity_o_mat",
            "snapshot",
            {"entity_id": sum_source, **sum_window, "dry_run": False},
            response=True,
        )
        if sum_snapshot["counts"]["statistics"] != 2:
            raise E2EFailure(f"sum seed snapshot wrong: {sum_snapshot['counts']}")
        sum_splice = await harness.call(
            "entity_o_mat",
            "splice",
            {
                "snapshot_id": sum_snapshot["snapshot_id"],
                "entity_id": sum_target,
                "strategy": "overwrite",
                **sum_window,
                "dry_run": False,
                "confirm_write": True,
                "change_reason": "e2e sum propagation",
            },
            response=True,
        )
        if sum_splice.get("sum_shift") != 5.0:
            raise E2EFailure(f"sum delta not propagated: {sum_splice.get('sum_shift')}")
        shifted = await harness.call(
            "e2e_driver", "read_sum_series", {"entity_id": sum_target}, response=True
        )
        hourly = [row["sum"] for row in shifted["statistics"]]
        short = [row["sum"] for row in shifted["short_term"]]
        if hourly != [10.0, 25.0, 35.0, 45.0]:
            raise E2EFailure(f"hourly sums not shifted: {hourly}")
        if short != [10.0, 25.0, 35.0, 45.0]:
            raise E2EFailure(f"short-term sums not shifted: {short}")
        await harness.call(
            "entity_o_mat",
            "undo",
            {"receipt_id": sum_splice["receipt_id"]},
            response=True,
        )
        restored = await harness.call(
            "e2e_driver", "read_sum_series", {"entity_id": sum_target}, response=True
        )
        if [row["sum"] for row in restored["statistics"]] != [
            10.0,
            20.0,
            30.0,
            40.0,
        ]:
            raise E2EFailure(f"sum shift was not reversed: {restored['statistics']}")
        for entity in (sum_target, sum_source):
            await harness.call("e2e_driver", "clear_sum_series", {"entity_id": entity})
        print("  delta +5 propagated and exactly reversed by undo", flush=True)

        print("simulate firmware_spike", flush=True)
        run = await harness.call(
            "entity_o_mat",
            "simulate",
            {
                "action": "start",
                "preset": "firmware_spike",
                "seed": 42,
                "dry_run": False,
                "confirm_write": True,
            },
            response=True,
        )
        if not run.get("recorder_written") or not run.get("entity_ids"):
            raise E2EFailure(f"simulate did not start: {run}")
        sim_entity = run["entity_ids"][0]
        analyzed = await harness.call(
            "entity_o_mat",
            "analyze",
            {
                "entity_id": sim_entity,
                "start": run["window_start"],
                "end": run["window_end"],
            },
            response=True,
        )
        if not any(event["kind"] == "spike" for event in analyzed["detected_events"]):
            raise E2EFailure(f"scanner did not find the injected spike: {analyzed}")
        compared = await harness.call(
            "entity_o_mat",
            "simulate",
            {"action": "compare", "run_id": run["run_id"]},
            response=True,
        )
        if compared.get("hit_rate") != 1.0:
            raise E2EFailure(f"ground truth mismatch: {compared}")
        stopped = await harness.call(
            "entity_o_mat",
            "simulate",
            {"action": "stop", "run_id": run["run_id"]},
            response=True,
        )
        if stopped.get("removed_states", 0) == 0:
            raise E2EFailure(f"simulate stop removed nothing: {stopped}")
        empty = await harness.call(
            "entity_o_mat",
            "snapshot",
            {
                "entity_id": sim_entity,
                "start": run["window_start"],
                "end": run["window_end"],
                "dry_run": False,
            },
            response=True,
        )
        if empty["counts"]["states"] != 0:
            raise E2EFailure(f"simulate stop left rows: {empty['counts']}")
        print(
            f"  spike found, hit_rate=1.0, cleanup ok ({stopped['removed_states']} rows)",
            flush=True,
        )

        print("multi-entity simulation with per-entity toggles", flush=True)
        multi = await harness.call(
            "entity_o_mat",
            "simulate",
            {
                "action": "start",
                "name": "multi_e2e",
                "seed": 7,
                "dry_run": False,
                "confirm_write": True,
                "entities": [
                    {
                        "id": "sensor.multi_power",
                        "type": "sensor",
                        "device_class": "power",
                        "unit": "W",
                        "enabled": True,
                        "behavior": "spike",
                        "signal": {"resolution": "30s", "base": 120, "noise_sigma": 2},
                    },
                    {
                        "id": "binary_sensor.multi_door",
                        "type": "binary_sensor",
                        "enabled": True,
                        "signal": {"resolution": "15s", "on_probability": 0.5},
                    },
                    {
                        "id": "sensor.multi_off",
                        "type": "sensor",
                        "device_class": "power",
                        "unit": "W",
                        "enabled": False,
                        "signal": {"resolution": "30s", "base": 90},
                    },
                ],
            },
            response=True,
        )
        if not multi.get("recorder_written"):
            raise E2EFailure(f"multi simulation did not start: {multi}")
        if len(multi["entity_configs"]) != 3 or len(multi["entity_ids"]) != 2:
            raise E2EFailure(f"enabled/disabled split is wrong: {multi}")
        configs = {config["source_entity_id"]: config for config in multi["entity_configs"]}
        off_id = configs["sensor.multi_off"]["entity_id"]
        if off_id in multi["entity_ids"]:
            raise E2EFailure("disabled entity was materialized")

        enabled = await harness.call(
            "entity_o_mat",
            "simulate",
            {
                "action": "toggle_entity",
                "run_id": multi["run_id"],
                "entity_id": off_id,
                "enabled": True,
            },
            response=True,
        )
        if not enabled.get("recorder_written"):
            raise E2EFailure(f"toggle on wrote nothing: {enabled}")
        on_snapshot = await harness.call(
            "entity_o_mat",
            "snapshot",
            {"entity_id": off_id, "start": multi["window_start"], "end": multi["window_end"]},
            response=True,
        )
        if on_snapshot["counts"]["states"] == 0:
            raise E2EFailure(f"toggled-on entity has no history: {on_snapshot['counts']}")

        disabled = await harness.call(
            "entity_o_mat",
            "simulate",
            {
                "action": "toggle_entity",
                "run_id": multi["run_id"],
                "entity_id": off_id,
                "enabled": False,
            },
            response=True,
        )
        if disabled.get("removed_states", 0) == 0:
            raise E2EFailure(f"toggle off removed nothing: {disabled}")
        off_snapshot = await harness.call(
            "entity_o_mat",
            "snapshot",
            {"entity_id": off_id, "start": multi["window_start"], "end": multi["window_end"]},
            response=True,
        )
        if off_snapshot["counts"]["states"] != 0:
            raise E2EFailure(f"toggled-off entity still has history: {off_snapshot['counts']}")

        compared_multi = await harness.call(
            "entity_o_mat",
            "simulate",
            {"action": "compare", "run_id": multi["run_id"]},
            response=True,
        )
        if compared_multi.get("hit_rate") != 1.0:
            raise E2EFailure(f"multi ground truth mismatch: {compared_multi}")
        stopped_multi = await harness.call(
            "entity_o_mat",
            "simulate",
            {"action": "stop", "run_id": multi["run_id"]},
            response=True,
        )
        if stopped_multi.get("removed_states", 0) == 0:
            raise E2EFailure(f"multi stop removed nothing: {stopped_multi}")
        print(
            "  3 configured, 2 enabled, toggle on/off ok, hit_rate=1.0",
            flush=True,
        )

        print("\nE2E PASS")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8123")
    parser.add_argument("--token-file", default="/home/hermes/ha-test/token")
    parser.add_argument("--statistics-timeout", type=int, default=120)
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except E2EFailure as err:
        print(f"\nE2E FAIL: {err}", file=sys.stderr)
        raise SystemExit(1) from err


if __name__ == "__main__":
    main()
