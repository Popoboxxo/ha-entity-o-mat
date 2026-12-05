# HA Entity-O-Mat

**Home Assistant Entity Toolbox** — eine Custom Integration zum Analysieren, Sichern,
Klonen, Migrieren und Simulieren einzelner Home-Assistant-Entitäten inklusive ihrer
Historie (Kurzzeit-`states` und Langzeit-`statistics`).

> Der Name ist Programm: Das *Entity-O-Mat* ist die Werkbank, in die man eine Entität
> hineingibt und aus der Analyse, Snapshot, Klon, Migration oder Simulation wieder
> herauskommt.

## Status

Konzeptphase mit lauffähigem HACS-Grundgerüst. Diskussionsgrundlage:
[`docs/architekturkonzept.md`](docs/architekturkonzept.md).

## Installation (HACS)

1. HACS → Integrationen → „Explore & Download Repositories"
2. Repository `Popoboxxo/ha-entity-o-mat` hinzufügen (Kategorie: Integration)
3. Integration „HA Entity-O-Mat" herunterladen und Home Assistant neu starten
4. Einstellungen → Geräte & Dienste → Integration hinzufügen → „Entity-O-Mat"

Minimale HA-Version: **2026.8.0** (siehe `hacs.json`).

## Struktur

```
custom_components/entity_o_mat/
├── __init__.py          # Setup/Unload, Domain-Services
├── const.py             # DOMAIN, Service-Keys
├── config_flow.py       # Single Config Entry (VERSION = 1)
├── strings.json         # Übersetzungs-Master
├── translations/en.json
├── services.yaml        # UI-Beschreibung der Services
└── manifest.json
tests/                   # HA-freie Unit-Tests (Fake-Package in conftest.py)
docs/architekturkonzept.md
.meta-config/project.yaml
.agent-meta/              # agent-meta v2.0.0-beta.9 (Git-Submodule, Tag gepinnt)
```

Aktuell registriert die Integration einen `entity_o_mat.ping`-Service als
Liveness-Check. Die eigentliche Engine folgt der Roadmap im Architekturkonzept.

## Entwicklung

```bash
# Unit-Tests (kein Home Assistant nötig)
python3 -m pip install -r tests/requirements.txt
python3 -m pytest tests/ -q

# Lint
uvx ruff@0.16.3 check .
uvx ruff@0.16.3 format --check .

# agent-meta Agenten/Rules generieren
python3 .agent-meta/scripts/sync.py --config .meta-config/project.yaml
```

## Dokumente

- [`docs/architekturkonzept.md`](docs/architekturkonzept.md) — sortierte Gedanken,
  Machbarkeit, Kooperationspartner, Schichtarchitektur, die fünf Funktionssäulen,
  Snapshot-Format, Invarianten, Roadmap und den **Entity-Simulator**.
