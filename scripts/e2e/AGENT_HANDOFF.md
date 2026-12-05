# Handoff: E2E-Instanz für andere Agenten

Dieses Dokument ist die kompakte Übergabe. Es enthält einen Copy-&-Paste-Auftrag
für den anderen Agenten und darunter alle Fakten, die er braucht.

## Copy & Paste für den Agenten

> Du arbeitest am Projekt `ha-entity-o-mat` in
> `/home/hermes/repos/ha-entity-o-mat`. Eine laufende Home-Assistant-
> 2026.11-E2E-Instanz liegt unter `/home/hermes/ha-test` (Config:
> `/home/hermes/ha-test/config`, venv: `/home/hermes/ha-test/venv`).
> Die REST-API erreichst du unter `http://127.0.0.1:8123`, den Bearer-Token
> unter `/home/hermes/ha-test/token` (nicht committen, nicht in Ausgaben
> kopieren). Lies zuerst `scripts/e2e/README.md` und `scripts/e2e/AGENT_HANDOFF.md`.
>
> Nützliche Befehle:
> - Unit-Tests: `.venv/bin/python -m pytest tests/ -q`
> - ORM-Tests gegen echtes 2026.11-Schema:
>   `/home/hermes/ha-test/venv/bin/python -m pytest tests_ha -q`
> - Voller E2E-Lauf:
>   `/home/hermes/ha-test/venv/bin/python scripts/e2e/run_e2e.py`
> - Services prüfen:
>   `curl -s -H "Authorization: Bearer $(cat /home/hermes/ha-test/token)" http://127.0.0.1:8123/api/services`
>
> Wenn die Instanz nicht läuft, starte sie mit:
> `/home/hermes/ha-test/venv/bin/hass --config /home/hermes/ha-test/config --skip-pip --ignore-os-check --log-file /home/hermes/ha-test/ha.log --log-no-color`
>
> Fasse Änderungen am Integrationscode nur in
> `custom_components/entity_o_mat/` an. `e2e_driver` ist reine Testinfrastruktur.

## Fakten

| Punkt | Wert |
|---|---|
| Repo | `/home/hermes/repos/ha-entity-o-mat` |
| Instanz | `/home/hermes/ha-test` |
| HA-Version | 2026.11.0 (Python 3.14.4 im Instanz-venv) |
| API | `http://127.0.0.1:8123` |
| Token | `/home/hermes/ha-test/token` (chmod 600, vom Runner erzeugt) |
| Log | `/home/hermes/ha-test/ha.log` |
| Recorder-DB | `/home/hermes/ha-test/config/home-assistant_v2.db` |
| Integration | `config/custom_components/entity_o_mat` → Symlink ins Repo |
| Test-Treiber | `config/custom_components/e2e_driver` (Kopie aus `scripts/e2e/driver_component`) |
| Config-Entry | wird vom Runner über den REST-Config-Flow angelegt |

## Services der Integration

Alle mutierenden Services haben `dry_run=true` als Default.

| Service | Zweck |
|---|---|
| `entity_o_mat.snapshot` | `entity_id`, optional `start`/`end`/`statistic_id`; schreibt Blob + Index + Journal bei `dry_run: false` |
| `entity_o_mat.restore` | `snapshot_id`, optional `entity_id`, `dry_run`, `confirm_write`; schreibt nur mit `confirm_write: true` |
| `entity_o_mat.diff` | `snapshot_a`, `snapshot_b` |
| `entity_o_mat.undo` | `receipt_id` (Default: letzter Restore) |
| `entity_o_mat.ping` | Liveness |

Beispiel:

```bash
TOKEN=$(cat /home/hermes/ha-test/token)
curl -s -X POST \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  "http://127.0.0.1:8123/api/services/entity_o_mat/snapshot?return_response" \
  -d '{"entity_id":"sensor.power_a_sensor","dry_run":false}'
```

Antworten stehen unter `service_response`. Snapshots liegen unter
`/home/hermes/ha-test/config/entity_o_mat/snapshots/`, Index/Journal unter
`/home/hermes/ha-test/config/.storage/entity_o_mat/`.

## Testdaten

- `input_number.power_a` / `input_number.energy_a` plus die Template-Sensoren
  `sensor.power_a_sensor` (measurement) und `sensor.energy_a_sensor`
  (total_increasing) sind in der Config angelegt.
- Der Runner erzeugt ~45 s History und importiert danach zwei Stundenwerte
  über `e2e_driver.import_statistics` (offizielle
  `async_import_statistics`-API). Ohne Treiber würden Stundenstatistiken erst
  zur Minute :55 des Stundenlaufs entstehen.

## Gotchas

1. **Recovery Mode:** Ohne `home-assistant-frontend` startet HA im Recovery
   Mode und lädt keine Custom-Integrationen. Das Setup-Skript installiert es.
2. **Kein `pip` für Python 3.14:** `ensurepip` fehlt; das Setup nutzt `uv`
   (`~/.local/bin/uv`).
3. **Token nicht committen.** Die Datei liegt außerhalb des Repos.
4. **`/api/services` kann 500 liefern**, wenn optionale Pakete der
   Basis-Komponenten fehlen. Das Setup-Skript installiert die nötigen Pakete
   (`numpy`, `hassil`, `gazetteer-matcher`, `ha-ffmpeg`, `av`,
   `pymonocle`… siehe Skript).
5. **Config-Entry:** `entity_o_mat:` in `configuration.yaml` reicht nicht;
   der Runner legt den Entry per REST-Config-Flow an.
6. **Reset:** HA stoppen, `config/.storage`, `config/home-assistant_v2.db*`,
   `token` löschen. Danach ist Onboarding wieder offen.

## Stand

Der komplette E2E-Lauf ist am 2026-12-05 grün durchgelaufen: Snapshot →
Self-Diff → Restore auf `sensor.power_a_copy` → Diff identisch → Undo → leer,
danach Clone (+Undo), Splice, Sanitize (+Undo), Simulator
(`firmware_spike`, `hit_rate=1.0`, Cleanup), WebSocket und Panel-Asset.

## Verifikation in einem Rutsch

```bash
cd /home/hermes/repos/ha-entity-o-mat
.venv/bin/python -m pytest tests/ -q
/home/hermes/ha-test/venv/bin/python -m pytest tests_ha -q
/home/hermes/ha-test/venv/bin/python scripts/e2e/run_e2e.py
```
