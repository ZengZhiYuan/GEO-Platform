from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.observation_models import ObservationCitation


_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import backfill_observation_citation_url_hash as backfill_script  # noqa: E402


def test_backfill_is_dry_run_by_default_and_only_updates_real_citations(
    db, session_factory, monkeypatch
) -> None:
    real = ObservationCitation(
        id=next_segment_id(),
        observation_id=next_segment_id(),
        citation_no=1,
        url="https://EXAMPLE.com/article#fragment",
        normalized_url="https://example.com/article",
        is_citation=True,
    )
    reference_only = ObservationCitation(
        id=next_segment_id(),
        observation_id=next_segment_id(),
        citation_no=1,
        url="https://example.com/reference",
        normalized_url="https://example.com/reference",
        is_citation=False,
    )
    db.add_all([real, reference_only])
    db.commit()
    real_id = real.id
    reference_id = reference_only.id

    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    dry_run = backfill_script.run(apply=False, batch_size=1)
    assert dry_run["updated_or_updatable"] == 1
    assert dry_run["remaining"] == 1
    with session_factory() as db:
        assert db.get(ObservationCitation, real_id).url_match_hash is None

    applied = backfill_script.run(apply=True, batch_size=1)
    assert applied["updated_or_updatable"] == 1
    assert applied["remaining"] == 0
    with session_factory() as db:
        real_row = db.get(ObservationCitation, real_id)
        reference_row = db.get(ObservationCitation, reference_id)
        assert real_row.url_match_version == 1
        assert real_row.url_match_hash is not None
        assert reference_row.url_match_hash is None
        assert (
            db.scalar(
                select(ObservationCitation.url_match_hash).where(
                    ObservationCitation.id == reference_id
                )
            )
            is None
        )


def test_backfill_includes_normalized_only_historical_citation(
    db, session_factory, monkeypatch
) -> None:
    row = ObservationCitation(
        id=next_segment_id(),
        observation_id=next_segment_id(),
        citation_no=1,
        url=None,
        normalized_url="https://example.com/normalized-only",
        is_citation=True,
    )
    db.add(row)
    db.commit()
    row_id = row.id

    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    dry_run = backfill_script.run(apply=False, batch_size=1)
    assert dry_run["updated_or_updatable"] == 1
    assert dry_run["remaining"] == 1

    applied = backfill_script.run(apply=True, batch_size=1)
    assert applied["updated_or_updatable"] == 1
    assert applied["remaining"] == 0
    with session_factory() as check_db:
        stored = check_db.get(ObservationCitation, row_id)
        assert stored.url_match_version == 1
        assert stored.url_match_hash is not None
