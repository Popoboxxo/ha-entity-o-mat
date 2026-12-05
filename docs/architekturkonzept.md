# ha-entity-o-mat — Architekturkonzept

**Home Assistant Entity Toolbox · Chatverlauf & Architekturkonzept**

| | |
|---|---|
| Stand | 2026-11-25 |
| Status | Entwurf / Diskussionsgrundlage |
| Repo | `ha-entity-o-mat` (Greenfield) |
| Zielplattform | Home Assistant Custom Integration (HACS), ab HA 2024.x |

---

## 0. Warum dieses Papier

Der ursprüngliche Gedanke: Home Assistant behandelt die Historie einer Entität wie
gegossenen Beton. Sobald ein Wert im Recorder liegt, kommt man als Normalnutzer nur
noch mit rohem SQL an ihn heran — mit dem Risiko, sich Langzeitstatistiken, Energie-
Dashboard und Utility-Meter zu zerschießen. Die Bordmittel (Entwicklerwerkzeuge,
`recorder.purge`, Registry-Services, Spook) decken das nicht ab.

Dieses Papier sortiert die Ideen aus dem Chat in eine tragfähige Architektur, prüft die
Machbarkeit, benennt die Kooperationspartner im HA-Core und ergänzt als fünfte Säule
den **Entity-Simulator**, der im originalen Chat noch fehlte.

**Leitidee / Namensmetapher:** Der *O-Mat* ist eine Werkbank mit klarer Ein- und
Ausgangsschnittstelle:

```
Entität + Zeitfenster  ──[ O-MAT ]──▶  Snapshot | Klon | Migration | Analyse | Simulation
```

Alles, was die Toolbox tut, ist *revisionierbar*, *dry-run-fähig* und *rückführbar*.

---

## 1. Ausgangslage: Was liegt überhaupt auf dem Tisch?

### 1.1 Die vier Daten-Ebenen einer Entität

| Ebene | Ort | Inhalt | Veränderlichkeit |
|---|---|---|---|
| **Identität & Config** | `.storage/core.entity_registry` | `entity_id`, `unique_id`, Name, Icon, Area, Labels, `unit_of_measurement`, `device_class`, `suggested_display_precision` | selten, aber sensibel |
| **Restore-State** | `.storage/core.restore_state` | letzter Zustand + Attribute, den HA beim Start lädt, bevor die Integration neue Werte liefert | bei jedem Start |
| **Kurzzeit-Historie** | SQLite `states` + `states_meta` + `attributes` | jeder einzelne State-Change, inkl. deduplizierter Attribute und `old_state_id`-Kette | hochfrequent |
| **Langzeit-Statistik** | SQLite `statistics`, `statistics_short_term`, `statistics_meta` | 5-Minuten- und Stunden-Aggregate: `mean`, `min`, `max`, `state`, `sum` | aggregiert, langlebig |

> **Wichtig:** `states` und `statistics` sind *nicht* synchron. Ein Energiezähler kann in
> `states` einen anderen Wert haben als in `statistics.sum`. Jede Toolbox-Operation
> muss explizit sagen, welche Ebene sie meint.

### 1.2 Sortierte Gedanken aus dem Chat (die vier Original-Säulen)

- **A — Entity Time Machine:** Single-Entity-Snapshots, versionierter Undo-Stack, Sandbox-Cloning.
- **B — Timeline-Splicing & Migration:** Hardware-Austausch A → B, Konfliktstrategien
  (Overwrite / Gap-Fill / Additiv).
- **C — Daten-Modulation & Sanitization:** Monotonic-Sum-Recalculation, Spike-/Drop-Eliminator,
  retroaktive Skalierung, Downsampling.
- **D — Entitäts-Forensik & Diagnose:** DB-Footprint-Analyzer, Anomalie-Scanner.
- **neu E — Entity-Simulator:** deterministische Synthetic-Entitäten als Quelle, Ziel und
  Referenz für alles oben Genannte (siehe Kapitel 6).

### 1.3 Technische Fallstricke (aus dem Chat, geschärft)

1. **Recorder-Thread-Safety:** Kein DB-Zugriff aus dem Event Loop. Alle Jobs laufen über
   `recorder.get_instance(hass).async_add_executor_job()`. Schreibvorgänge zusätzlich
   mit dem Recorder-Commit-Zyklus synchronisieren (`async_block_till_done()` bzw.
   Recorder-Backup-API), sonst race conditions mit laufenden Writes.
2. **Normalisierte Metadaten:** `metadata_id` (Statistics) und `attributes_id` /
   `state_id`-Verkettung (States) müssen beim Import neu aufgelöst werden. Ein
   Naiv-`INSERT INTO states` mit fremden IDs erzeugt einen unbrauchbaren Graphen.
3. **Dry-Run vor Commit:** Jede mutierende Aktion liefert zuerst einen Preview-Diff
   (Anzahl Zeilen, betroffene Zeitfenster, Konflikte), erst danach den echten Commit.
4. **Split-Brain vermeiden:** Recorder-DB ändern, aber `StateMachine` / `RestoreStateData`
   im RAM unverändert lassen → HA überschreibt den „reparierten" Wert beim nächsten
   Neustart. Beides muss zusammen gedacht werden.

---

## 2. Machbarkeits-Check

Gesamtbewertung als Custom Integration: **~85–90 % realistisch** (HACS-fähig, kein Core-Patch nötig).

| Teilbereich | Machbarkeit | Begründung |
|---|---|---|
| Single-Entity Backup & Restore | **9.5 / 10** | reine Lese-/Schreibzugriffe auf bekannte Tabellen |
| Splicing & Merge in `statistics` | **9 / 10** | Aggregate sind replizierbar, Meta-IDs lösbar |
| Monotonic-`sum`-Recalculation | **9 / 10** | deterministische Neuberechnung aus `state`/`mean` |
| Sandbox-Cloning | **8 / 10** | neue `unique_id` nötig, Registry + RAM-State müssen mitgezogen werden |
| Splicing in `states` (Kurzzeit) | **5.5 / 10** | `old_state_id`-Kette und `attributes_id`-Dedup erschweren verlustfreies Einfügen |
| **Entity-Simulator (neu)** | **9 / 10** | reine Erzeugung, kein Eingriff in fremde Daten; hauptsächlich Recorder-Write-Performance beachten |

**Konsequenz für die Roadmap:** Phase 1 konzentriert sich auf `statistics` und das
Snapshot-Format; `states`-Splicing wird bewusst später und mit „Gap-Fill" statt
„Overwrite" angegangen.

---

## 3. Kooperationspartner (HA-Core & extern)

| Partner | Warum | Wie |
|---|---|---|
| **Recorder** | Gatekeeper zur DB | `async_add_executor_job`, `async_block_till_done`, Backup-/Purge-APIs |
| **StateMachine** | RAM-Split-Brain verhindern | `async_set()` nach Restore; Restore-State-Validierung |
| **RestoreStateData** | Neustart-Verhalten | Synch des `.storage/core.restore_state` nach Mutation |
| **entity_registry / device_registry** | Identität klonen, Area/Labels übernehmen | `er.async_get`, `er.async_register`/`async_update_entity` |
| **utility_meter** (`calibrate`) | Summenzähler nach Korrektur neu einpendeln | gezielter Service-Call nach `sum`-Recalc |
| **integration** (Riemann) | abgeleitete Energiesensoren | Re-Trigger evaluiieren, nichtbereichnete Werte vermeiden |
| **Energy-Manager / energy-Dashboard** | Zuordnung der Statistiken | `statistics_meta` `statistic_id` stabil halten |
| **WebSocket API** | Custom Panel ↔ Backend | `async_register_command` für Preview/Progress |
| **InfluxDB / Prometheus (optional)** | externe Zeitreihen-Sinks | Export-Adapter als Option, nicht im MVP |

---

## 4. Schichtarchitektur

```mermaid
flowchart TB
    UI["Custom Sidebar-Panel<br/>(Zeitstrahl, Preview, Aktionen)"]
    WS["WebSocket Commands"]
    ACT["HA Actions / Services<br/>entity_o_mat.*"]
    CORE["Toolbox Core Engine<br/>(Plan → Dry-Run → Commit → Journal)"]
    SIM["Entity Simulator<br/>(Signal-Generatoren, Szenarien)"]
    SNAP["Snapshot Store<br/>(manifest.json, *.jsonl, sha256)"]
    JOUR["Undo-/Audit-Journal"]
    ADP["HA Adapter Layer"]
    REC["Recorder DB<br/>(states, statistics)"]
    RAM["StateMachine / RestoreState"]
    REG["Entity- / Device-Registry"]
    EXT["Optionale Sinks<br/>(InfluxDB, Prometheus)"]

    UI --> WS --> CORE
    ACT --> CORE
    CORE --> SIM
    CORE --> SNAP
    CORE --> JOUR
    CORE --> ADP
    ADP --> REC
    ADP --> RAM
    ADP --> REG
    CORE --> EXT
```

**Regel:** Die Core Engine kennt keine SQL-Strings. Sie arbeitet mit einem
normalisierten **Timeline-Modell** (`Instant {ts, state, attributes, stats?}`). Die
HA-spezifischen Adapter übersetzen zwischen diesem Modell und dem Recorder-Schema.
Das macht die Engine testbar — und lässt den Simulator als *zweiten Adapter* auftreten.

---

## 5. Service-/Action-Katalog (Auszug)

Alle mutierenden Aktionen haben einen Parameter `dry_run: bool = True`.

| Action | Zweck |
|---|---|
| `entity_o_mat.snapshot` | Entität + Zeitfenster → Snapshot-ID |
| `entity_o_mat.restore` | Snapshot → Zielentität (mit Konfliktstrategie) |
| `entity_o_mat.clone` | Entität inkl. Historie → neue Sandbox-Entität |
| `entity_o_mat.splice` | Zeitraum von A nach B migrieren (`overwrite`/`gap_fill`/`additive`) |
| `entity_o_mat.analyze` | Forensik: Footprint, Anomalien, Statistik-Lücken |
| `entity_o_mat.sanitize` | Spikes/Drops/Skalierung/Summen-Rekalibration |
| `entity_o_mat.diff` | Zwei Snapshots oder Snapshot ↔ Live vergleichen |
| `entity_o_mat.simulate` | Szenario starten / stoppen / abfragen (siehe Kap. 6) |

WebSocket-Kommandos für das Panel: `entity_o_mat/preview`, `entity_o_mat/subscribe_progress`,
`entity_o_mat/list_snapshots`.

---

## 6. Der Entity-Simulator — die fünfte Säule

### 6.1 Zweck

Der Simulator erzeugt **deterministische synthetische Entitäten verschiedenen Typs**.
Er ist nicht nur Spielerei, sondern die testbare Grundlage der ganzen Toolbox:

1. **Round-Trip-Tests:** Snapshot → Restore → erneuter Snapshot muss bitgleich sein
   (Invariante I4). Ohne kontrollierte Eingangsdaten ist das nicht prüfbar.
2. **Sandbox-Ziele:** Klon- und Migrations-Scenarien lassen sich ohne echte Hardware
   und ohne Produktionsdaten demonstrieren.
3. **Ground Truth für Anomalie-Scanner:** Der Simulator *injiziert* gezielt einen Spike,
   einen Dropout oder einen Zähler-Reset — der Scanner muss ihn finden. Das ist ein
   reproduzierbarer Test, kein „schaut gut aus".
4. **Randfall-Training:** DST-Umstellung, Einheitenwechsel, `sum`-Rollover, Flapping
   bei `binary_sensor`, `unknown`/`unavailable`-Lücken.
5. **Performance-Tests:** 100.000 States + 10.000 Statistics in definierter Zeit.

**Kernprinzip:** Der Simulator schreibt genau in dieselben Strukturen wie der Recorder
und wird anschließend von derselben Toolbox verarbeitet. Er ist *Quelle* und *Ziel*
zugleich — das macht die gesamte Kette Ende-zu-Ende testbar.

### 6.2 Entity-Typen-Matrix

| Typ | Simulierte Größe | Signalmodell | Besonderheit / Fallstrick |
|---|---|---|---|
| `sensor` (Temperatur, Luftfeuchte) | Float + UoM + device_class | Baseline + Tageszyklus + Rauschen | `suggested_display_precision`, Einheitenwechsel |
| `sensor` (Power, W) | Float | Lastprofil mit Spikes | Spike-Injektion mit definierter Breite |
| `sensor` (Energy, kWh) | Monotone Summe | Integration des Power-Signals | **Reset-Ereignisse**, `sum`-Konsistenz |
| `binary_sensor` | on/off | Zustandsmaschine mit Min/Max-Dwell | Flapping, `unknown` |
| `switch` / `light` / `fan` | on/off, brightness, color | Scripted State-Sequenz | Attribute-Dedup (`attributes_id`) |
| `climate` | `current_temperature`, `target_temperature`, `hvac_mode` | Regelkreis mit Hysterese | mehrere Attribute pro State |
| `cover` | `current_position` 0–100 | Open/Close mit Laufzeit | Prozent vs. `open`/`closed` |
| `number` / `input_number` | setzbarer Float | Kalibrier-Sequenz | Trainingsdaten für `calibrate` |
| `counter` | inkrementeller Integer | Event-getrieben | Reset bei Neustart |
| `device_tracker` / `person` | `home`/`not_home` | Zeitmuster + Zonen | person ↔ device_tracker-Kopplung |
| statistics-only | `mean/min/max/state/sum` | direkt in `statistics_meta` | Muß mit `statistic_id` konsistent sein |

### 6.3 Signalmodell

Für kontinuierliche Signale:

```
value(t) = base
         + trend(t)                     # linear / stufenweise
         + seasonal(t)                  # Tag / Woche
         + noise(t, seed)               # normalverteilt, reproduzierbar
         + events(t)                    # Spikes, Dropouts, Resets
         → quantize(precision)          # wie HA es tun würde
         → state_string(value, uom)     # Exakte String-Repräsentation
```

Für diskrete Signale eine kleine **Zustandsmaschine** mit `min_dwell`, `max_dwell`,
`flip_probability` und erzwungenen Events aus dem Szenario.

**Entscheidend:** Der Simulator muss *dieselbe String-Repräsentation* erzeugen wie HA
(`42.0`, `on`, `unavailable`, `None`). Sonst ist der Round-Trip-Test wertlos.

### 6.4 Szenarien (YAML)

```yaml
scenario: hardware_swap
seed: 42                      # deterministisch
window: [2026-11-01T00:00:00Z, 2026-11-10T00:00:00Z]
resolution:
  states: 10s
  statistics: 5min
entities:
  - id: sensor.power_a
    type: sensor
    device_class: power
    unit: W
    signal:
      base: 120
      daily_amplitude: 60
      noise_sigma: 3
      spikes:
        - at: 2026-11-04T09:12:00Z
          value: 4200
          width: 30s
      dropouts:
        - from: 2026-11-07T02:00:00Z
          to:   2026-11-07T05:00:00Z
  - id: sensor.energy_b
    type: sensor
    device_class: energy
    signal:
      integrate: sensor.power_a     # monotone Summe aus power_a
      reset_at: [2026-11-06T00:00:00Z]
```

Vorgesehene Basisszenarien: `hardware_swap`, `firmware_spike`, `meter_reset`,
`dst_transition`, `flapping_sensor`, `load_test`.

### 6.5 Interne Architektur des Simulators

| Komponente | Aufgabe |
|---|---|
| `SimClock` | abstrakte Zeit: `realtime` / `virtual` / `scripted ticks`; Treat-over-Speed |
| `SignalGenerator` | ein Generator pro Typ (superposition / Zustandsmaschine) |
| `Scenario` | YAML-Parser + Validierung (Seed, Fenster, Entity-Liste) |
| `EntityDriver` | registriert temporäre Entitäten mit `unique_id` im Namespace `sim_<...>` |
| `RecorderWriter` | Bulk-Insert in `states`/`statistics` **über Executor-Job**, in Chunks |
| `StateWriter` | optional zusätzlich `hass.states.async_set()` für RAM-Parität |
| `SimRegistry` | Aufräumen: Entitäten + DB-Zeilen nach Lauf entfernen, Journal-Eintrag |
| `GroundTruth` | speichert injizierte Events, damit der Anomalie-Scanner vergleichen kann |

### 6.6 Integrationspunkte in die Toolbox

```mermaid
sequenceDiagram
    participant S as Simulator
    participant R as Recorder DB
    participant T as Toolbox
    participant J as GroundTruth

    S->>R: Bulk-Write synthetic states/statistics
    S->>J: injiziere Events (Spike@09:12, Reset@11-06)
    T->>R: analyze(sensor.power_a) → findet Spike
    T->>J: compare(found, injected) → Trefferquote
    T->>R: snapshot(sensor.power_a) → bundle
    S->>R: simulate(sensor.energy_c) als Ziel
    T->>R: splice(sensor.energy_b → sensor.energy_c)
    T->>R: snapshot(sensor.energy_c)
    T->>T: diff(bundle_b, bundle_c) == 0 ?
```

### 6.7 MARKIERUNG & Sicherheitsregeln

- Simulierte Entitäten tragen immer `unique_id: sim_<scenario>_<n>` und das Attribut
  `entity_o_mat_simulated: true`.
- Ein globaler Guard verhindert, dass Toolbox-Operationen auf `sim_*`-Entitäten
  versehentlich als Produktionsdaten journalisiert werden.
- `SimRegistry.cleanup()` ist idempotent und läuft auch bei Abbruch (finally-Block).

---

## 7. Snapshot-Format (Entwurf v1)

Deterministisch gepacktes `tar.gz`, damit der Hash stabil bleibt (Invariante I4):

```
snapshot_<id>/
├── manifest.json          # schema_version, entity_id, window, counts, hashes
├── meta.json              # Registry-Identität (entity_id, unique_id, name, area, uom, device_class)
├── restore_state.json     # letzter State + Attribute
├── states.jsonl           # {ts, state, attributes_id}
├── attributes.json        # attributes_id → Attribut-Dict (dedupliziert)
├── statistics.jsonl       # {ts, mean, min, max, state, sum}
├── statistics_meta.json   # statistic_id, metadata_id, unit, has_sum, source
└── checksums.sha256
```

Ablage: Index in `.storage/entity_o_mat/`, Blobs unter `entity_o_mat/snapshots/`
(konfigurierbar; große Blobs nicht in `.storage`).

---

## 8. Invarianten & Qualitätsregeln

| ID | Invariante |
|---|---|
| **I1** | Kein DB-Zugriff außerhalb eines `async_add_executor_job()` |
| **I2** | Jede Mutation ist transaktional **und** im Journal hinterlegt (Undo-Möglichkeit) |
| **I3** | `dry_run=true` ist Default; Preview vor jedem Commit Pflicht |
| **I4** | Round-Trip-Identität: `hash(snapshot(restore(snapshot(x)))) == hash(snapshot(x))` |
| **I5** | StateMachine/RestoreState und Recorder-DB bleiben konsistent (kein Split-Brain) |
| **I6** | Simulator-Daten sind immer als `sim_*` markiert und nie mit Produktionsdaten vermischt |
| **I7** | `statistics.sum` bleibt monoton, sofern kein expliziter Reset im Szenario definiert ist |

---

## 9. Roadmap (geschärft)

| Phase | Inhalt | Exit-Kriterium |
|---|---|---|
| **1 — Engine & Actions** | Snapshot/Restore/Diff auf `statistics`, klagoses Snapshot-Format, Dry-Run, Journal | Round-Trip-Test (I4) grün mit Simulator-Daten |
| **2 — Simulator** | Signal-Generatoren, Szenarien, Ground-Truth-Vergleich für Scanner | `firmware_spike` wird vom Anomalie-Scanner zu 100 % gefunden |
| **3 — Sandbox-Cloning** | Neue `unique_id`, Registry + RAM-Parität, visueller Test | Klon verhält sich in HA wie Original |
| **4 — Splicing & Sanitization** | `statistics`-Merge, Sum-Rekalibration, Gap-Fill in `states` | Hardware-Swap-Szenario ohne Datenverlust |
| **5 — Custom Panel** | WebSocket + interaktiver Zeitstrahl, Preview-Diff, Progress | Bedienbar ohne YAML/Developer-Tools |

> Der Simulator rutscht bewusst **vor** das Sandbox-Cloning: Er liefert die
> Referenzdaten, mit denen die späteren Phasen automatisiert verifiziert werden.

---

## 10. Offene Fragen / nächste Schritte

1. ~~Ziel-HA-Version festlegen~~ — **entschieden: 2026.11** (Recorder-Schema v53; `db_schema.States/StateAttributes/StatesMeta/Statistics/StatisticsMeta`, Session via `session_scope(hass=..., read_only=True)`).
2. ~~Snapshot-Kompression: `gzip` vs. `zstd`~~ — **entschieden: gzip** (stdlib, deterministisch), siehe [`adr/0001-snapshot-compression.md`](adr/0001-snapshot-compression.md).
3. ~~`states`-Splicing: Gap-Fill oder `old_state_id`-Rekonstruktion?~~ — **entschieden: Gap-Fill ohne Kettenrekonstruktion**, siehe [`adr/0002-restore-gap-fill.md`](adr/0002-restore-gap-fill.md).
4. ~~Simulator: Test-Suite oder UI-Feature?~~ — **entschieden: Test-Suite zuerst, UI-Demo mit Phase 5**, siehe [`adr/0003-simulator-role.md`](adr/0003-simulator-role.md).
5. ~~Konzept zusätzlich in ReqogniLoom erfassen?~~ — **entschieden: vorerst nein**, ADRs liegen im Repo, siehe [`adr/0004-loom-capture.md`](adr/0004-loom-capture.md).
