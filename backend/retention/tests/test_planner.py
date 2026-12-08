#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import pytest

from scope_retention import RetentionPolicy, SessionInfo, plan

DAY = 86400.0
NOW = 100 * DAY


def sessions(*ages_days, undated=()):
    """Sessions s0, s1, ... with the given ages in days (s0 is the first given)."""
    out = [SessionInfo(f"s{i}", NOW - age * DAY) for i, age in enumerate(ages_days)]
    return out + [SessionInfo(u, None) for u in undated]


def ids(planned):
    return [p.session.id for p in planned]


def test_disabled_policy_removes_nothing():
    assert not RetentionPolicy().enabled
    assert plan(sessions(1, 1000), RetentionPolicy(), NOW) == []


def test_max_age():
    policy = RetentionPolicy.from_days(7)
    planned = plan(sessions(1, 8, 30, 6.9), policy, NOW)
    assert ids(planned) == ["s2", "s1"]  # oldest first
    assert all(p.reasons == ("age",) for p in planned)


def test_max_sessions_removes_the_oldest_beyond_the_limit():
    planned = plan(sessions(5, 1, 9, 3, 7), RetentionPolicy(max_sessions=3), NOW)
    assert ids(planned) == ["s2", "s4"] and planned[0].reasons == ("count",)


def test_age_and_count_together_list_each_session_once_with_its_reasons():
    planned = plan(sessions(30, 20, 1, 2), RetentionPolicy.from_days(10, max_sessions=3), NOW)
    assert ids(planned) == ["s0", "s1"]
    assert planned[0].reasons == ("age", "count") and planned[1].reasons == ("age",)


def test_min_sessions_is_a_floor_over_both_limits():
    policy = RetentionPolicy.from_days(1, max_sessions=1, min_sessions=2)
    assert ids(plan(sessions(30, 20, 10, 40), policy, NOW)) == ["s3", "s0"]  # the 2 newest (s2, s1) stay
    assert plan(sessions(30, 20), policy, NOW) == []


def test_sessions_without_a_time_are_kept_and_count_as_the_newest():
    policy = RetentionPolicy(max_sessions=2)
    # 4 sessions, limit 2: the two oldest dated go; the undated one is never chosen
    assert ids(plan(sessions(9, 5, 1, undated=["u"]), policy, NOW)) == ["s0", "s1"]
    assert plan(sessions(undated=["a", "b", "c"]), policy, NOW) == []
    # undated sessions use up floor places
    floor = RetentionPolicy.from_days(1, min_sessions=2)
    assert ids(plan(sessions(30, 20, undated=["u"]), floor, NOW)) == ["s0"]


def test_protected_sessions_stay_but_take_a_place():
    planned = plan(sessions(9, 5, 1), RetentionPolicy(max_sessions=1), NOW, protected={"s0"})
    assert ids(planned) == ["s1"]  # s0 is protected, 2 had to go, only s1 can


def test_max_delete_per_run_keeps_the_oldest_first():
    planned = plan(sessions(30, 50, 40, 1), RetentionPolicy.from_days(7, max_delete_per_run=2), NOW)
    assert ids(planned) == ["s1", "s2"]


def test_the_boundary_is_not_removed():
    assert plan(sessions(7), RetentionPolicy.from_days(7), NOW) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_age_seconds": 0},
        {"max_age_seconds": -1},
        {"max_sessions": 0},
        {"min_sessions": -1},
        {"max_delete_per_run": 0},
    ],
)
def test_invalid_policies_are_refused(kwargs):
    with pytest.raises(ValueError):
        RetentionPolicy(**kwargs)
