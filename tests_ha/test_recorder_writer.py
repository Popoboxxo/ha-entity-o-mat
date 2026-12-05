"""Recorder writer against the real 2026.11 ORM schema (HA venv only).

Skipped automatically in the HA-free test environment.  Run it with the E2E
instance interpreter after installing pytest there:

    /home/hermes/.local/bin/uv pip install --python /home/hermes/ha-test/venv/bin/python pytest
    /home/hermes/ha-test/venv/bin/python -m pytest tests_ha -q
"""

from __future__ import annotations

import contextlib

import pytest

pytest.importorskip("homeassistant")
pytest.importorskip("sqlalchemy")

from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from custom_components.entity_o_mat import recorder_writer  # noqa: E402
from custom_components.entity_o_mat.recorder_writer import (  # noqa: E402
    RestoreConflictError,
    apply_replace,
    apply_snapshot,
    undo_restore,
)
from custom_components.entity_o_mat.simulator import (  # noqa: E402
    SensorSpec,
    generate_sensor,
)
from custom_components.entity_o_mat.snapshot import (  # noqa: E402
    Snapshot,
    SnapshotMeta,
    SnapshotStatisticsMeta,
    StatisticsRecord,
    Window,
)

WINDOW = Window("2026-11-01T00:00:00Z", "2026-11-01T06:00:00Z")


class _States:
    def __init__(self) -> None:
        self.values: dict[str, tuple[str, dict]] = {}

    def async_set(self, entity_id, state, attributes, **kwargs) -> None:
        self.values[entity_id] = (state, dict(attributes))

    def async_remove(self, entity_id) -> None:
        self.values.pop(entity_id, None)


class _Hass:
    def __init__(self) -> None:
        self.states = _States()


@pytest.fixture()
def session_factory(monkeypatch):
    from homeassistant.components.recorder.db_schema import Base

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = Session(engine)

    @contextlib.contextmanager
    def _scope(hass=None):
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise

    monkeypatch.setattr(recorder_writer, "_session", _scope)
    yield session
    session.close()


def _snapshot(entity_id: str = "sensor.source") -> Snapshot:
    states = generate_sensor(
        entity_id,
        WINDOW,
        seed=42,
        interval_s=600,
        spec=SensorSpec(base=120, daily_amplitude=60, noise_sigma=3),
    )
    return Snapshot(
        meta=SnapshotMeta(entity_id=entity_id, unique_id="u1"),
        window=WINDOW,
        states=states,
        statistics=(
            StatisticsRecord("2026-11-01T00:00:00Z", mean=120.0, min=110.0, max=130.0),
            StatisticsRecord("2026-11-01T01:00:00Z", mean=121.0, min=111.0, max=131.0),
        ),
        statistics_meta=(SnapshotStatisticsMeta(entity_id, "W", has_sum=False),),
    )


def test_apply_writes_rows_and_undo_removes_them(session_factory) -> None:
    from homeassistant.components.recorder.db_schema import (
        StateAttributes,
        States,
        StatesMeta,
        Statistics,
        StatisticsMeta,
    )

    hass = _Hass()
    snapshot = _snapshot()
    receipt = apply_snapshot(hass, snapshot, "sensor.copy")

    session = session_factory
    assert session.scalar(select(func.count()).select_from(States)) == len(snapshot.states)
    assert session.scalar(select(func.count()).select_from(Statistics)) == 2
    assert session.scalar(select(func.count()).select_from(StatisticsMeta)) == 1
    assert receipt.states_meta_created is True
    assert receipt.statistics_meta_created is True
    # Same window again must be refused instead of silently merging.
    with pytest.raises(RestoreConflictError):
        apply_snapshot(hass, snapshot, "sensor.copy")

    outcome = undo_restore(hass, receipt)
    assert outcome.deleted_states == len(snapshot.states)
    assert outcome.deleted_statistics == 2
    assert outcome.removed_states_meta is True
    assert outcome.removed_statistics_meta is True
    assert session.scalar(select(func.count()).select_from(States)) == 0
    assert session.scalar(select(func.count()).select_from(Statistics)) == 0
    assert session.scalar(select(func.count()).select_from(StateAttributes)) == 0
    assert session.scalar(select(func.count()).select_from(StatesMeta)) == 0
    assert session.scalar(select(func.count()).select_from(StatisticsMeta)) == 0
    assert "sensor.copy" not in hass.states.values


def test_apply_reuses_existing_states_meta(session_factory) -> None:
    from homeassistant.components.recorder.db_schema import StatesMeta

    session = session_factory
    session.add(StatesMeta(entity_id="sensor.existing"))
    session.commit()

    receipt = apply_snapshot(_Hass(), _snapshot(), "sensor.existing")
    assert receipt.states_meta_created is False
    assert receipt.states_meta_id is not None

    undo_restore(_Hass(), receipt)
    assert session.scalar(select(func.count()).select_from(StatesMeta)) == 1


def _snapshot_without_statistics(entity_id: str = "sensor.source") -> Snapshot:
    """Snapshot with states but no statistics (a plain states-only entity)."""
    return Snapshot(
        meta=SnapshotMeta(entity_id=entity_id, unique_id="u2"),
        window=WINDOW,
        states=generate_sensor(
            entity_id,
            WINDOW,
            seed=7,
            interval_s=600,
            spec=SensorSpec(base=50, daily_amplitude=10, noise_sigma=1),
        ),
        statistics=(),
        statistics_meta=(),
    )


def test_apply_refuses_states_conflict_without_statistics(session_factory) -> None:
    """A states-only snapshot must not duplicate rows into a populated window.

    Regression: the conflict guard used to check statistics only, so a second
    restore of a statistics-free snapshot silently doubled the timeline
    (365 -> 730 rows in the live E2E instance).
    """
    from homeassistant.components.recorder.db_schema import States

    session = session_factory
    hass = _Hass()
    snapshot = _snapshot_without_statistics()

    receipt = apply_snapshot(hass, snapshot, "sensor.copy")
    written = session.scalar(select(func.count()).select_from(States))
    assert written == len(snapshot.states)

    with pytest.raises(RestoreConflictError):
        apply_snapshot(hass, snapshot, "sensor.copy")

    # The refusal is transactional: nothing was appended.
    assert session.scalar(select(func.count()).select_from(States)) == written

    undo_restore(hass, receipt)
    assert session.scalar(select(func.count()).select_from(States)) == 0


def test_apply_allows_restore_into_a_free_window(session_factory) -> None:
    """A window without rows stays writable after another window was restored."""
    from homeassistant.components.recorder.db_schema import States

    session = session_factory
    hass = _Hass()
    snapshot = _snapshot_without_statistics()
    apply_snapshot(hass, snapshot, "sensor.copy")
    first = session.scalar(select(func.count()).select_from(States))

    # Same snapshot, other target -> a free window, so this must work.
    apply_snapshot(hass, snapshot, "sensor.copy_two")
    assert session.scalar(select(func.count()).select_from(States)) == first * 2


def test_repeated_undo_reports_no_removal(session_factory) -> None:
    """A second undo must not claim it removed metadata again."""
    hass = _Hass()
    snapshot = _snapshot()
    receipt = apply_snapshot(hass, snapshot, "sensor.copy")

    first = undo_restore(hass, receipt)
    assert first.deleted_states == len(snapshot.states)
    assert first.removed_states_meta is True

    second = undo_restore(hass, receipt)
    assert second.deleted_states == 0
    assert second.deleted_attributes == 0
    assert second.deleted_statistics == 0
    assert second.removed_states_meta is False
    assert second.removed_statistics_meta is False


def test_replace_captures_and_reinserts_removed_rows(session_factory) -> None:
    from homeassistant.components.recorder.db_schema import States, Statistics

    hass = _Hass()
    original = _snapshot()
    apply_snapshot(hass, original, "sensor.replace")

    desired = _snapshot()
    desired = Snapshot(
        meta=desired.meta,
        window=desired.window,
        states=tuple(
            type(record)(record.ts, "999.0", record.attributes) for record in desired.states
        ),
        statistics=(StatisticsRecord("2026-11-01T00:00:00Z", mean=999.0, sum=999.0),),
        statistics_meta=desired.statistics_meta,
    )

    receipt = apply_replace(hass, desired, "sensor.replace")
    assert receipt.mode == "replace"
    assert len(receipt.removed_states) == len(original.states)
    assert receipt.removed_statistics

    session = session_factory
    values = {
        row.state
        for row in session.query(States).filter(States.metadata_id == receipt.states_meta_id).all()
    }
    assert values == {"999.0"}

    outcome = undo_restore(hass, receipt)
    assert outcome.restored_states == len(original.states)
    assert outcome.restored_statistics == len(original.statistics)
    restored = [
        row.state
        for row in session.query(States)
        .filter(States.metadata_id == receipt.states_meta_id)
        .order_by(States.last_updated_ts)
        .all()
    ]
    assert restored == [record.state for record in original.states]
    assert session.scalar(select(func.count()).select_from(Statistics)) == len(original.statistics)


def test_replace_on_empty_target_is_undone_completely(session_factory) -> None:
    from homeassistant.components.recorder.db_schema import States, StatesMeta

    hass = _Hass()
    desired = _snapshot()
    receipt = apply_replace(hass, desired, "sensor.fresh")

    session = session_factory
    assert session.scalar(select(func.count()).select_from(States)) == len(desired.states)
    outcome = undo_restore(hass, receipt)
    assert outcome.deleted_states == len(desired.states)
    assert outcome.removed_states_meta is True
    assert session.scalar(select(func.count()).select_from(States)) == 0
    assert session.scalar(select(func.count()).select_from(StatesMeta)) == 0


def _stats_snapshot(sums: list[tuple[str, float]], *, window: Window) -> Snapshot:
    return Snapshot(
        meta=SnapshotMeta(entity_id="sensor.sum", unique_id="u-sum"),
        window=window,
        statistics=tuple(
            StatisticsRecord(ts, mean=value, state=value, sum=value) for ts, value in sums
        ),
        short_term=tuple(
            StatisticsRecord(ts, mean=value, state=value, sum=value) for ts, value in sums
        ),
        statistics_meta=(SnapshotStatisticsMeta("sensor.sum", "kWh", has_sum=True, source=None),),
    )


def test_short_term_rows_are_written_and_undone(session_factory) -> None:
    from homeassistant.components.recorder.db_schema import StatisticsShortTerm

    window = Window("2026-11-01T00:00:00Z", "2026-11-01T06:00:00Z")
    snapshot = _stats_snapshot(
        [("2026-11-01T01:00:00Z", 10.0), ("2026-11-01T02:00:00Z", 20.0)],
        window=window,
    )
    hass = _Hass()
    receipt = apply_snapshot(hass, snapshot, "sensor.sum")
    session = session_factory
    assert session.scalar(select(func.count()).select_from(StatisticsShortTerm)) == 2
    assert len(receipt.short_term_row_ids) == 2

    undo_restore(hass, receipt)
    assert session.scalar(select(func.count()).select_from(StatisticsShortTerm)) == 0


def test_replace_propagates_the_sum_delta_to_later_rows(session_factory) -> None:
    from homeassistant.components.recorder.db_schema import (
        Statistics,
        StatisticsShortTerm,
    )

    full = Window("2026-11-01T00:00:00Z", "2026-11-01T05:00:00Z")
    initial = _stats_snapshot(
        [
            ("2026-11-01T01:00:00Z", 10.0),
            ("2026-11-01T02:00:00Z", 20.0),
            ("2026-11-01T03:00:00Z", 30.0),
            ("2026-11-01T04:00:00Z", 40.0),
        ],
        window=full,
    )
    hass = _Hass()
    apply_snapshot(hass, initial, "sensor.sum")

    edited_window = Window("2026-11-01T00:00:00Z", "2026-11-01T02:00:00Z")
    edited = _stats_snapshot(
        [("2026-11-01T01:00:00Z", 10.0), ("2026-11-01T02:00:00Z", 25.0)],
        window=edited_window,
    )
    receipt = apply_replace(hass, edited, "sensor.sum")
    assert receipt.sum_shift == 5.0

    session = session_factory
    sums = [row.sum for row in session.query(Statistics).order_by(Statistics.start_ts).all()]
    assert sums == [10.0, 25.0, 35.0, 45.0]
    short_sums = [
        row.sum
        for row in session.query(StatisticsShortTerm).order_by(StatisticsShortTerm.start_ts).all()
    ]
    assert short_sums == [10.0, 25.0, 35.0, 45.0]

    undo_restore(hass, receipt)
    restored = [row.sum for row in session.query(Statistics).order_by(Statistics.start_ts).all()]
    assert restored == [10.0, 20.0, 30.0, 40.0]


def test_short_term_only_snapshot_creates_meta_and_rows(session_factory) -> None:
    from homeassistant.components.recorder.db_schema import (
        Statistics,
        StatisticsMeta,
        StatisticsShortTerm,
    )

    window = Window("2026-11-01T00:00:00Z", "2026-11-01T01:00:00Z")
    snapshot = Snapshot(
        meta=SnapshotMeta(entity_id="sensor.short_only", unique_id="u-short"),
        window=window,
        short_term=tuple(
            StatisticsRecord(f"2026-11-01T00:0{minute}:00Z", mean=1.0, state=1.0, sum=None)
            for minute in (5, 6, 7)
        ),
        statistics_meta=(
            SnapshotStatisticsMeta("sensor.short_only", "kWh", has_sum=False, source=None),
        ),
    )
    hass = _Hass()
    receipt = apply_snapshot(hass, snapshot, "sensor.short_only")
    session = session_factory
    assert session.scalar(select(func.count()).select_from(StatisticsShortTerm)) == 3
    assert session.scalar(select(func.count()).select_from(Statistics)) == 0
    assert session.scalar(select(func.count()).select_from(StatisticsMeta)) == 1
    assert receipt.statistics_meta_id is not None

    undo_restore(hass, receipt)
    assert session.scalar(select(func.count()).select_from(StatisticsShortTerm)) == 0
    assert session.scalar(select(func.count()).select_from(StatisticsMeta)) == 0
