# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.0.4] — 2026-12-05

### Added

- **Tabbed panel** — each toolbox now has its own tab: Snapshot, Restore,
  Splice, Sanitize, Clone, Analyze, Simulation and Operations. The SVG
  timeline, range selection, live overlay and output stay shared.
- **Multi-entity simulations** — `simulate start` accepts an `entities` list
  with one config per simulated entity: id, type, unit, device class, enabled,
  behavior (`spike`, `reset`, `dropout`, `flapping`) and signal parameters
  (base, amplitude, resolution, ...).
- **Per-entity on/off** — `simulate` action `toggle_entity` enables or disables
  one entity of a running simulation. Disabling removes its live entity,
  registry entry and rows; enabling regenerates it deterministically from the
  stored config and seed.
- **`simulate` action `presets`** — exposes the built-in presets as editable
  entity configurations for the panel.
- Simulation runs persist their `entity_configs`, so the panel can show and
  toggle every entity individually after a restart.

### Changed

- `SimulationRun` stores per-entity configs and only counts enabled entities
  in `entity_ids`/`state_counts`.
- Ground-truth comparison ignores entities that are currently disabled.

## [0.0.3] — 2026-12-05

### Added

- **Short-term statistics** (`statistics_short_term`, 5-minute rows) are now
  read, written, diffed, spliced, sanitized and undone alongside the hourly
  rows, so 5-minute graphs and energy details stay consistent.
- **Sum propagation after the edited window** — changing the last `sum` in a
  window shifts every later hourly and short-term `sum` row by the delta.
  Undo reverses the shift exactly. This is the feature that makes marker
  corrections survive into all following statistics.
- **Automatic pre-snapshot** before every recorder mutation; the snapshot id
  is stored on the receipt/journal entry and returned as `pre_snapshot_id`.
- **`entity_o_mat.operations`** — lists receipts, journal entries and snapshots
  (the version/undo history) for one entity.
- **Restore strategies** — `strict` (default, old behaviour), `gap_fill`,
  `overwrite` and `additive`, mirroring splice.
- **`entity_o_mat.commit_sandbox`** — merge a sandbox snapshot or live sandbox
  entity back onto a target, optionally removing the sandbox afterwards.
- **Unit conversion** for known pairs (W/kW/MW, Wh/kWh/MWh, Pa/hPa) during
  splice (`convert_units`), plus warnings for unknown unit and `state_class`
  mismatches.
- **Downsampling** (`downsample_seconds`) in sanitize — aggregate noisy states
  into numeric buckets.
- **Forensic depth** — exact state/attribute footprint, short-term counts,
  negative `sum` deltas, unit conflicts, orphan `statistics_meta` detection and
  detection of active InfluxDB/Prometheus sinks.
- **Panel range selection** — drag a range on the chart and run remove-spikes,
  scale, downsample, splice, commit-sandbox or open the operations history.
- **Live overlay** in the panel: the stored snapshot is compared against the
  current entity timeline (WebSocket `timeline` now accepts `entity_id`).
- **`entity_o_mat.energy_swap`** — replace a statistic id in the Energy
  Dashboard preferences (A→B) with `dry_run`/`confirm_write`; analyze reports
  the current Energy Dashboard references.
- **Fuller registry identity** in `meta.json`: `original_name`, `icon`,
  `device_id`, `entity_category`, `disabled_by`, `hidden_by`, `platform`,
  `config_entry_id`, `labels`, `capabilities`, and `state_class`.

### Changed

- `gap_fill` now also replaces `unavailable`/`unknown` values, not just missing
  timestamps.
- Delete/purge paths include short-term statistics rows.
- `splice` reports the applied `sum_shift`, and restore/sanitize/sandbox writes
  perform best-effort post-mutation updates for `utility_meter`/template/
  integration platforms.

## [0.0.2] — 2026-12-05

### Fixed

- `simulate` now creates live entities by default (`write_state` default was
  still `false` in the service schema, although the YAML said `true`).
- Simulation registry entries are created with the integration's config entry,
  so the `sensor`/`binary_sensor` platform links them to the live entity.
- Persisted simulation runs are loaded off the event loop at startup (removes
  a blocking-I/O warning during `simulate query/stop`).

### Added

- Panel: simulation section with preset picker, start, stop-latest and
  compare-latest, plus a table of active runs.

## [0.0.1] — 2026-12-05 — first technical preview

First public release. This is an **early preview**, not production-ready.
Take a snapshot before mutating real recorder data.

### Added

- **Snapshot / Restore / Diff / Undo**
  - deterministic snapshot format v1 (tar.gz + SHA-256, content addressed)
  - restore gated behind `confirm_write`, conflict detection for populated windows
  - exact undo receipts, including re-insertion of replaced rows
- **Splice** — `gap_fill`, `overwrite` and `additive` (weighted statistics means)
- **Sanitize** — spike/dropout removal, scaling, monotonic `sum` recalibration
- **Analyze** — footprint, state gaps, missing statistics hours, anomaly scan
- **Clone** — new registry identity (`eom_clone_*`), live entity on the
  `sensor`/`binary_sensor` platform, undo removes entity + history
- **Entity simulator**
  - runtime `start` / `stop` / `query` / `compare` with ground truth
  - presets: `firmware_spike`, `meter_reset`, `hardware_swap`,
    `dst_transition`, `flapping_sensor`, `load_test`
  - entity types: sensor, binary_sensor, light, switch, fan, climate, cover,
    number/input_number, counter, device_tracker/person
  - `sim_*` namespace, `entity_o_mat_simulated: true`, live entities
- **Panel + WebSocket**
  - sidebar panel with snapshot list, SVG timeline chart, restore diff table
  - commands: `list_snapshots`, `timeline`, `preview`, `subscribe_progress`
- ADRs for compression, restore semantics, simulator role and Loom capture
- E2E harness against Home Assistant 2026.11 and HA-free unit tests

### Requirements

- Home Assistant **2026.8.0+** (`hacs.json`), developed against **2026.11**
- Recorder integration enabled

### Known limitations

- Clones and simulated entities have no device association yet.
- `statistics_only` is not modelled as a simulator entity type.
- The panel has no zoom/tooltip; the chart is intentionally dependency-free SVG.
- Undo for clones/simulations uses the recorder's purge service; large
  histories make it slower.
- Direct recorder writes are coordinated with the recorder executor and purge,
  but this is an early preview: validate on a test instance first.
- No options flow, diagnostics or UI translations beyond English yet.

[0.0.1]: https://github.com/Popoboxxo/ha-entity-o-mat/releases/tag/v0.0.1
