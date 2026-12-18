"""The cost of an application is its sessions' Cost metric, not its tokens at a flat price."""

import pytest

from scope.client.applications import _application_cost_dollars
from scope.client.constants import COST_PER_TOKEN


class FakeDB:
    def __init__(self, rows=None, error=None):
        self.rows, self.error, self.asked = rows, error, []

    def execute(self, stmt, params=None):
        self.asked.append((stmt, params))
        if self.error:
            raise self.error
        return self.rows


def test_the_application_cost_is_the_sum_of_the_cost_its_sessions_reported():
    db = FakeDB(
        [
            {"session_id": "a", "cost": 0.775, "tokens": 6_307_844.0},
            {"session_id": "b", "cost": 0.5, "tokens": 10.0},
        ]
    )
    assert _application_cost_dollars(db, ["a", "b"], 6_307_854) == pytest.approx(1.275)
    assert db.asked[0][1] == {"session_ids": ["a", "b"]}


def test_a_session_with_no_cost_result_is_estimated_from_its_tokens():
    db = FakeDB(
        [
            {"session_id": "a", "cost": 0.5, "tokens": 1000.0},
            {"session_id": "b", "cost": None, "tokens": 2000.0},
        ]
    )
    assert _application_cost_dollars(db, ["a", "b"], 3000) == pytest.approx(
        0.5 + 2000 * COST_PER_TOKEN
    )


def test_a_cost_of_zero_is_a_cost_not_a_missing_one():
    db = FakeDB([{"session_id": "a", "cost": 0.0, "tokens": 5000.0}])
    assert _application_cost_dollars(db, ["a"], 5000) == 0.0


def test_the_whole_application_is_estimated_when_the_query_fails_or_finds_nothing():
    assert _application_cost_dollars(
        FakeDB(error=RuntimeError("down")), ["a"], 4000
    ) == pytest.approx(4000 * COST_PER_TOKEN)
    assert _application_cost_dollars(FakeDB([]), ["a"], 4000) == pytest.approx(
        4000 * COST_PER_TOKEN
    )
