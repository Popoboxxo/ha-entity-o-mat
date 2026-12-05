# HA Entity-O-Mat

**Home Assistant Entity Toolbox** — eine Custom Integration zum Analysieren, Sichern,
Klonen, Migrieren und Simulieren einzelner Home-Assistant-Entitäten inklusive ihrer
Historie (Kurzzeit-`states` und Langzeit-`statistics`).

> Der Name ist Programm: Das *Entity-O-Mat* ist die Werkbank, in die man eine Entität
> hineingibt und aus der Analyse, Snapshot, Klon, Migration oder Simulation wieder
> herauskommt.

## Status

Lauffähige Integration mit vollständiger Engine, Live-Entitäten, Simulator und
Sidebar-Panel. Zielplattform ist **Home Assistant 2026.11**. Diskussionsgrundlage:
[`docs/architekturkonzept.md`](docs/architekturkonzept.md).

Seit **0.0.3** sind zusätzlich Short-term-Statistics, Summen-Propagation ab dem
bearbeiteten Fenster, automatische Pre-Snapshots, Restore-Strategien,
Sandbox-Commit, Einheiten-Konvertierung, Downsampling und eine tiefere Forensik
enthalten.

Der Kern ist HA-frei und deshalb ohne laufende Home-Assistant-Instanz testbar:

| Modul | Inhalt |
|---|---|
| `snapshot.py` | Deterministisches Snapshot-Format v1 (tar.gz, SHA-256, Content-Addressing) |
| `recorder_adapter.py` | Recorder-Zeilen → normalisiertes Modell; DB-Zugriff nur im Executor (I1) |
| `simulator.py` | Deterministische synthetische Sensoren inkl. Spike/Dropout/Reset (Phase-1-Seed) |
| `engine.py` | Plan → Dry-Run → Commit → Journal, `diff_snapshots`, Invariante I4 |
| `storage.py` | Snapshot-Index + Append-only-JSONL-Journal in `.storage/entity_o_mat/` |
| `services.py` | `entity_o_mat.snapshot` / `restore` / `diff` |
| `scenario.py` | Szenario-YAML → Timelines + Ground Truth (Phase 2) |
| `analysis.py` | Forensik: Footprint, Lücken, Spike-/Dropout-/Reset-Scanner |
| `merge.py` | Splice-Strategien `gap_fill` / `overwrite` / `additive`, Einheiten-Konvertierung |
| `sanitize.py` | Spike-/Dropout-Entfernung, Skalierung, Downsampling, monotone Summen |
| `clone.py` | Registry-Identität für Sandbox-Klone |
| `recorder_writer.py` | Insert/Replace/Undo inkl. Short-term-Statistics und Summen-Propagation |
| `simulation.py` | Szenario-Laufzeit: Start/Stop/Compare, `sim_*`-Namespace |
| `ws_api.py` | `list_snapshots`, `preview`, `subscribe_progress` |
| `panel.py` + `frontend/` | Sidebar-Panel mit SVG-Zeitstrahl und Diff-Tabelle |
| `runtime.py` / `runtime_manager.py` | Live-Specs für Klone/Simulationen (persistiert) |
| `entity.py` / `sensor.py` / `binary_sensor.py` | Entity-Plattform, die Klone und Simulationen als echte HA-Entitäten bedient |
| `maintenance.py` | Recorder-koordinierter Purge für Clone-Undo und Sim-Stop |

**Services**

- `entity_o_mat.snapshot` — liest `states` + `statistics` über den Recorder,
  baut den Snapshot und legt ihn (nur bei `dry_run: false`) als Blob + Index +
  Journal-Eintrag ab.
- `entity_o_mat.restore` — lädt einen Snapshot und plant die Wiederherstellung.
  Schreibt nur mit `confirm_write: true` und `dry_run: false` in den Recorder
  und legt vorher automatisch einen Pre-Snapshot an. Konfliktstrategien:
  `strict` (Standard), `gap_fill`, `overwrite`, `additive`.
- `entity_o_mat.diff` — vergleicht zwei gespeicherte Snapshots (auch klon-übergreifend).
- `entity_o_mat.clone` — legt eine neue Sandbox-Entität mit frischer `unique_id` an.
- `entity_o_mat.splice` — Zeitraum aus einem Snapshot übernehmen (`gap_fill`/`overwrite`/`additive`),
  inklusive `convert_units` für bekannte Einheitenpaare.
- `entity_o_mat.sanitize` — Spikes/Dropouts entfernen, skalieren, `sum` monoton
  rekalibrieren, mit `downsample_seconds` aggregieren.
- `entity_o_mat.commit_sandbox` — Sandbox-Snapshot oder Sandbox-Entität zurück
  auf ein Ziel übernehmen, optional Sandbox entfernen.
- `entity_o_mat.operations` — Receipts, Journal und Snapshots einer Entität
  auflisten (Undo-/Versionshistorie).
- `entity_o_mat.energy_swap` — eine Statistik-ID in den Energy-Dashboard-
  Einstellungen von A nach B tauschen (dry-run + confirm_write).
- `entity_o_mat.analyze` — Footprint, Zustandslücken, Statistik-Löcher,
  Anomalien, negative Summen-Deltas, Einheitenkonflikte, Energy-Dashboard-
  Referenzen und externe Sinks.
- `entity_o_mat.simulate` — Szenario starten/stoppen/abfragen/bewerten (Ground Truth).
- `entity_o_mat.undo` — letzte Mutation anhand des Receipts exakt rückgängig machen,
  inklusive Summen-Rückrechnung.

Dazu ein Sidebar-Panel (`Entity-O-Mat`) mit **je einem Tab pro Werkzeug**
(Snapshot, Restore, Splice, Sanitize, Clone, Analyze, Simulation, Operations),
SVG-Zeitstrahl, Maus-Zeitraumauswahl, Live-Overlay und Diff-Tabelle.

Die **Simulation** konfiguriert mehrere Entitäten gleichzeitig: pro Zeile
Entitäts-ID, Typ, Verhalten (`spike`/`reset`/`dropout`/`flapping`), Einheit,
Device-Class, Basiswert, Amplitude und Auflösung. Jede Zeile lässt sich über
die Checkbox **an/aus** schalten – vor dem Start und während eines Laufs
(`simulate` action `toggle_entity`). Deaktivieren entfernt Live-Entität,
Registry-Eintrag und Historie; Aktivieren erzeugt sie deterministisch neu.
Voreinstellungen liefert `simulate` action `presets`.

WebSocket-Kommandos:
`entity_o_mat/list_snapshots`, `entity_o_mat/preview`,
`entity_o_mat/timeline` (Snapshot oder Live-Entität), `entity_o_mat/subscribe_progress`.

Beispiel-Szenarien liegen unter [`docs/scenarios/`](docs/scenarios/).

## Installation (HACS)

1. HACS → Integrationen → „Explore & Download Repositories"
2. Repository `Popoboxxo/ha-entity-o-mat` hinzufügen (Kategorie: Integration)
3. Integration „HA Entity-O-Mat" herunterladen und Home Assistant neu starten
4. Einstellungen → Geräte & Dienste → Integration hinzufügen → „Entity-O-Mat"

Minimale HA-Version: **2026.8.0** (siehe `hacs.json`); Zielversion ist **2026.11**. Manifest-Version: **0.0.4**.

## Struktur

```
custom_components/entity_o_mat/
├── __init__.py          # Setup/Unload, Domain-Services
├── const.py             # DOMAIN, Service-Keys
├── config_flow.py       # Single Config Entry (VERSION = 1)
├── snapshot.py          # Snapshot-Format v1 (deterministisch, I4)
├── recorder_adapter.py  # Recorder-Zeilen ↔ Timeline, 2026.11-Reader (I1)
├── simulator.py         # Deterministische synthetische Entitäten
├── engine.py            # Plan/Dry-Run/Commit/Journal, Diff
├── storage.py           # Snapshot-Index + Journal
├── services.py          # snapshot/restore/diff-Handler + Registrierung
├── scenario.py          # Szenario-YAML + Ground Truth (Phase 2)
├── analysis.py          # Forensik + Spike-/Dropout-/Reset-Scanner
├── merge.py             # Splice-Strategien
├── sanitize.py          # Spike/Dropout/Scale/Sum-Recalibration
├── clone.py             # Registry-Identität für Klone
├── simulation.py        # Simulator-Laufzeit (start/stop/compare)
├── ws_api.py            # WebSocket-Kommandos für das Panel
├── panel.py             # Panel-Registrierung
├── frontend/eom-panel.js
├── recorder_writer.py   # Insert/Replace/Undo mit Receipt
├── strings.json         # Übersetzungs-Master
├── translations/en.json
├── services.yaml        # UI-Beschreibung der Services
└── manifest.json
tests/                   # HA-freie Unit-Tests (Fake-Package in conftest.py)
docs/architekturkonzept.md
docs/scenarios/          # Beispiel-Szenarien (firmware_spike, meter_reset)
.meta-config/project.yaml
.agent-meta/              # agent-meta v2.0.0-beta.9 (Git-Submodule, Tag gepinnt)
```

Neben den drei Engine-Services bleibt `entity_o_mat.ping` als Liveness-Check bestehen.

## Entwicklung

```bash
# Unit-Tests (kein Home Assistant nötig)
python3 -m pip install -r tests/requirements.txt
python3 -m pytest tests/ -q

# Recorder-ORM-Tests (HA-venv, echte 2026.11-Modelle)
/home/hermes/ha-test/venv/bin/python -m pytest tests_ha -q

# E2E gegen eine echte HA-2026.11-Instanz (Recorder, Restore, Undo)
scripts/e2e/setup_instance.sh
/home/hermes/ha-test/venv/bin/hass --config /home/hermes/ha-test/config \
  --skip-pip --ignore-os-check
/home/hermes/ha-test/venv/bin/python scripts/e2e/run_e2e.py

# Lint
uvx ruff@0.16.3 check .
uvx ruff@0.16.3 format --check .

# agent-meta Agenten/Rules generieren
python3 .agent-meta/scripts/sync.py --config .meta-config/project.yaml
```

## Dokumente

- [`docs/adr/`](docs/adr/) — getroffene Entscheidungen (Kompression, Restore-Semantik, Simulator, Loom)
- [`docs/architekturkonzept.md`](docs/architekturkonzept.md) — sortierte Gedanken,
  Machbarkeit, Kooperationspartner, Schichtarchitektur, die fünf Funktionssäulen,
  Snapshot-Format, Invarianten, Roadmap und den **Entity-Simulator**.
