# ADR-0001 — Snapshot-Kompression: gzip für Format v1

- **Status:** Accepted
- **Datum:** 2026-12-05
- **Kontext:** Offene Frage 2 aus `docs/architekturkonzept.md` (gzip vs. zstd).

## Kontext

Invariante I4 verlangt bitgleiche Snapshots bei gleichem Inhalt. Der Hash wird
über die gepackten Bytes gebildet. Ein Kompressionsverfahren muss daher

1. deterministisch sein (gleiche Eingabe → gleiche Bytes, gleiche Version),
2. ohne optionale Laufzeit-Abhängigkeit verfügbar sein (HACS-Integration,
   keine `requirements` im Manifest),
3. auf allen von Home Assistant unterstützten Plattformen (auch ARM/HAOS)
   identisch arbeiten.

## Entscheidung

Format v1 nutzt **gzip** aus der Python-Standardbibliothek, mit fixen
Tar-Headern (`mtime=0`, `mode=0644`, keine Owner-Namen) und `compresslevel=9`.
Es wird kein zusätzliches Paket in `manifest.json` aufgenommen.

`zstd` wird **nicht** in v1 verwendet. Eine spätere Migration ist über
`schema_version` im Manifest möglich; sie braucht zuerst einen Benchmark auf
realistischen Snapshots (100k States, 10k Statistics) und einen deterministischen
Encoder, der ohne optionale Systembibliothek auskommt.

## Konsequenzen

- Reproduzierbare Hashes ohne Plattform-/Versionsabhängigkeit von `zstd`.
- Etwas größere Blobs als mit `zstd`; für Phase 1 akzeptabel.
- Ein Wechsel des Verfahrens ist ein Format-Bump, kein stiller Wechsel.
- Benchmark bleibt als offene Aufgabe in Phase 4 (Splicing/Sanitization).
