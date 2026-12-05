# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and the project uses
[Semantic Versioning](https://semver.org/).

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
