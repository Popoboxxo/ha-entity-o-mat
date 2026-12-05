# ADR-0004 — Konzept bleibt Repo-Dokument, Loom-Erfassung später

- **Status:** Accepted
- **Datum:** 2026-12-05
- **Kontext:** Offene Frage 5 aus `docs/architekturkonzept.md`.

## Kontext

Das Architekturkonzept liegt als Markdown im Repo. Alternativ könnte es als
Needs/Requirements/ADRs in einem ReqogniLoom-Workspace gepflegt werden.

## Entscheidung

Bis auf Weiteres bleibt **das Repo die Quelle der Wahrheit**:

- `docs/architekturkonzept.md` beschreibt das Gesamtbild,
- `docs/adr/` hält die getroffenen Entscheidungen fest (dieses Verzeichnis),
- `README.md` beschreibt den Umsetzungsstand.

Eine Loom-Erfassung erfolgt, sobald ein dedizierter Workspace für dieses
Projekt existiert und der Aufwand für die Trace-Pflege (Needs → Requirements →
Architektur → Tests) einen konkreten Nutzen hat. Ein automatischer Import ohne
Workspace-Zuordnung würde nur eine zweite, driftende Quelle erzeugen.

## Konsequenzen

- Kein doppeltes Pflegen von Anforderungen in Phase 1/2.
- ADRs sind versioniert und im selben Review wie der Code.
- Bei einem späteren Loom-Onboarding können Needs/Requirements aus dem Konzept
  abgeleitet werden; die ADRs bleiben als Historie referenziert.
