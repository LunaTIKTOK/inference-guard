from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest

from crewai.memory.analyze import QueryAnalysis
from crewai.memory.recall_flow import RecallFlow
from crewai.memory.types import MemoryConfig, MemoryRecord


def _embed(texts: list[str]) -> list[list[float]]:
    return [[1.0, 0.0] for _ in texts]


@pytest.mark.parametrize(
    ("time_filter", "time_cutoff"),
    [
        pytest.param("2025-01-15T12:00:00Z", None, id="llm-utc-z"),
        pytest.param("2025-01-15T17:30:00+05:30", None, id="llm-positive-offset"),
        pytest.param("2025-01-15T05:00:00-07:00", None, id="llm-negative-offset"),
        pytest.param("2025-01-15T12:00:00", None, id="llm-naive-utc"),
        pytest.param(
            None,
            datetime(2025, 1, 15, 12, tzinfo=timezone.utc),
            id="explicit-aware-utc",
        ),
        pytest.param(
            None,
            datetime(2025, 1, 15, 17, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            id="explicit-positive-offset",
        ),
        pytest.param(
            None,
            datetime(2025, 1, 15, 12),
            id="explicit-naive-utc",
        ),
    ],
)
def test_recall_flow_time_cutoff(
    time_filter: str | None, time_cutoff: datetime | None
) -> None:
    """Recall includes the exact UTC boundary and excludes earlier records."""
    boundary = datetime(2025, 1, 15, 12)
    delta = timedelta(microseconds=1)
    before = MemoryRecord(content="before", created_at=boundary - delta)
    at = MemoryRecord(content="at", created_at=boundary)
    after = MemoryRecord(content="after", created_at=boundary + delta)

    storage = Mock()
    storage.list_scopes.return_value = ["/"]
    storage.search.return_value = [(before, 0.99), (at, 0.95), (after, 0.90)]
    llm = Mock()
    query = "Recall recent project updates"
    analysis = QueryAnalysis(
        keywords=[],
        suggested_scopes=["/"],
        complexity="simple",
        recall_queries=[query],
        time_filter=time_filter,
    )
    flow = RecallFlow(
        storage=storage,
        llm=llm,
        embedder=_embed,
        config=MemoryConfig(query_analysis_threshold=0, exploration_budget=0),
    )

    with patch(
        "crewai.memory.recall_flow.analyze_query", return_value=analysis
    ) as analyze:
        flow.kickoff(inputs={"query": query, "time_cutoff": time_cutoff})

    analyze.assert_called_once_with(query, ["/"], None, llm)
    storage.search.assert_called_once()
    matches = flow.state.final_results
    assert len(matches) == 2
    assert {match.record.id for match in matches} == {at.id, after.id}
    assert at.created_at == boundary
    assert after.created_at == boundary + delta
    if time_cutoff is not None:
        assert flow.state.time_cutoff == time_cutoff
