from datetime import timedelta

import pytest

from conftest import NOW, make_job
from jobbot.filters import (
    build_query,
    experience_overlaps,
    infer_experience_from_title,
    location_matches,
    matches,
    parse_experience,
    parse_locations,
    role_matches,
    split_roles,
)

QUERY = build_query("software engineer", 3, 10, "India or remote", "both")


# ---------------------------------------------------------------- experience overlap


@pytest.mark.parametrize(
    "job_min, job_max, expected",
    [
        (2, 5, True),
        (8, 12, True),
        (3, 10, True),
        (5, None, True),  # "5+ years"
        (0, 1, False),
        (12, 15, False),
        (11, None, False),
        (None, None, True),  # unknown never filters
    ],
)
def test_experience_overlap_3_to_10(job_min, job_max, expected):
    assert experience_overlaps(job_min, job_max, 3, 10) is expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("We need 3-5 years of experience in Python", None),  # Task 2: technology-specific/preferred, not overall mandatory experience.
        ("5+ years of backend development", (5.0, None)),
        ("Minimum 4 years working with Go", None),  # Task 2: technology-specific/preferred, not overall mandatory experience.
        ("2 to 4 years experience", (2.0, 4.0)),
        ("at least 6 yrs in distributed systems", (6.0, None)),
        ("7 years of relevant experience", (7.0, None)),
        ("3+ YOE in backend systems", (3.0, None)),
        ("Must have 4 yrs exp with React", None),  # Task 2: technology-specific/preferred, not overall mandatory experience.
        ("experience of 3-5 years building APIs", (3.0, 5.0)),
        ("experience of 5 years preferred", None),  # Task 2: technology-specific/preferred, not overall mandatory experience.
        ("Requires 2 years of Kotlin", None),  # Task 2: technology-specific/preferred, not overall mandatory experience.
        ("5 years required", (5.0, None)),
        ("Great culture and snacks", None),
        ("", None),
    ],
)
def test_parse_experience(text, expected):
    assert parse_experience(text) == expected


def test_parse_experience_keeps_preferred_separate():
    assert parse_experience("Requires 3-5 years. Bonus: 10+ years leading teams") == (3.0, 5.0)


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Software Engineer II", None),  # Task 2: never fabricate years from a title.
        ("SDE-3", None),  # Task 2: never fabricate years from a title.
        ("Senior Software Engineer", None),  # Task 2: never fabricate years from a title.
        ("Staff Engineer", None),  # Task 2: never fabricate years from a title.
        ("Software Engineering Intern", None),  # Task 2: never fabricate years from a title.
        ("Associate Software Engineer", None),  # Task 2: never fabricate years from a title.
        ("Backend Engineer", None),
    ],
)
def test_title_seniority(title, expected):
    assert infer_experience_from_title(title) == expected


# -------------------------------------------------------------------------- roles


@pytest.mark.parametrize(
    "role, title, expected",
    [
        ("software engineer", "Senior Software Engineer", True),
        ("software engineer", "Software Developer", True),
        ("software engineer", "SDE II", True),
        ("software engineer", "Backend Engineer", True),
        ("software engineer", "Full Stack Developer", True),
        ("software engineer", "Mechanical Engineer", False),
        ("software engineer", "Engineering Manager", False),
        ("software engineer", "Sales Engineer", False),
        ("software engineer", "Technical Support Engineer", False),
        ("data scientist", "Senior Data Scientist", True),
        ("data scientist", "Data Analyst", False),
        ("engineering manager", "Engineering Manager, Platform", True),
    ],
)
def test_role_matches(role, title, expected):
    assert role_matches(role, title) is expected


def test_split_roles():
    assert split_roles("software engineer, backend developer | sde") == (
        "software engineer",
        "backend developer",
        "sde",
    )


# ----------------------------------------------------------------------- locations


def test_parse_locations_india_or_remote():
    assert parse_locations("India or remote") == (["India"], True)
    assert parse_locations("remote") == ([], True)
    assert parse_locations("Bangalore, Hyderabad") == (["Bangalore", "Hyderabad"], False)


def test_build_query_remote_only():
    q = build_query("software engineer", 3, 10, "remote", "both")
    assert q.workplaces == ("remote",)
    assert q.locations == ("India",)


def test_build_query_swaps_reversed_range():
    q = build_query("x", 10, 3, "India", "both")
    assert (q.yoe_min, q.yoe_max) == (3, 10)


def test_city_and_country_matching():
    job = make_job(location="Bengaluru East, Karnataka, India")
    assert location_matches(job, build_query("x", 0, 50, "Bangalore", "onsite"))
    assert location_matches(job, build_query("x", 0, 50, "India", "onsite"))
    assert not location_matches(job, build_query("x", 0, 50, "Mumbai", "onsite"))


def test_remote_region_rules():
    q = build_query("x", 0, 50, "India", "remote")
    assert location_matches(make_job(location="Worldwide", remote=True), q)
    assert not location_matches(make_job(location="Remote", remote=True), q)  # Eligibility unknown.
    assert location_matches(make_job(location="Remote - India", remote=True), q)
    assert not location_matches(make_job(location="US Only", remote=True), q)
    assert not location_matches(make_job(location="Remote - EMEA", remote=True), q)
    assert not location_matches(make_job(location="Bangalore", remote=False), q)


def test_workplace_both_accepts_city_or_remote():
    q = build_query("x", 0, 50, "India", "both")
    assert location_matches(make_job(location="Pune, India", remote=False), q)
    assert not location_matches(make_job(location="Anywhere", remote=True), q)  # No explicit worldwide meaning.
    assert not location_matches(make_job(location="London, UK", remote=False), q)


def test_onsite_rejects_remote_jobs():
    q = build_query("x", 0, 50, "India", "onsite")
    assert not location_matches(make_job(location="India", remote=True), q)
    assert location_matches(make_job(location="Noida, India", remote=False), q)


# ------------------------------------------------------------------------- overall


def test_matches_requires_role_experience_and_location():
    good = make_job(title="Senior Software Engineer", yoe_min=4, yoe_max=8)
    assert matches(good, QUERY, now=NOW)
    assert not matches(make_job(title="Software Engineer", yoe_min=0, yoe_max=1), QUERY, now=NOW)
    assert not matches(make_job(title="Software Engineer Intern"), QUERY, now=NOW)
    assert not matches(make_job(title="Designer"), QUERY, now=NOW)
    assert not matches(make_job(location="Berlin, Germany", remote=False), QUERY, now=NOW)


def test_recency_window():
    window = timedelta(minutes=65)
    recent = make_job(posted_at=NOW - timedelta(minutes=30))
    old = make_job(posted_at=NOW - timedelta(hours=3))
    undated = make_job(posted_at=None)
    assert matches(recent, QUERY, now=NOW, window=window)
    assert not matches(old, QUERY, now=NOW, window=window)
    assert matches(undated, QUERY, now=NOW, window=window)
    assert matches(old, QUERY, now=NOW, window=timedelta(hours=6))


def test_blr_is_bangalore():
    query = build_query("software engineer", 3, 5, "blr", "onsite")
    assert location_matches(make_job(location="Bengaluru, Karnataka"), query)
    assert not location_matches(make_job(location="Pune"), query)


# ------------------------------------------------------------- onsite / hybrid / remote


def _q(workplace, location="India"):
    return build_query("x", 0, 50, location, workplace)


def test_workplace_presets_parse():
    from jobbot.filters import parse_workplaces

    assert parse_workplaces("any") == ("onsite", "hybrid", "remote")
    assert parse_workplaces("both") == ("onsite", "hybrid", "remote")  # saved by older versions
    assert parse_workplaces("") == ("onsite", "hybrid", "remote")
    assert parse_workplaces("hybrid+remote") == ("hybrid", "remote")
    assert parse_workplaces("onsite+hybrid") == ("onsite", "hybrid")
    assert parse_workplaces("on-site") == ("onsite",)


def test_hybrid_only():
    q = _q("hybrid")
    assert location_matches(make_job(location="Pune, India", work_mode="hybrid"), q)
    assert location_matches(make_job(title="Backend Engineer (Hybrid)", location="Pune, India"), q)
    assert not location_matches(make_job(location="Pune, India", work_mode="onsite"), q)
    assert not location_matches(make_job(location="Anywhere", remote=True), q)
    assert not location_matches(make_job(location="London, UK", work_mode="hybrid"), q)


def test_onsite_only_excludes_hybrid_but_keeps_unknown():
    q = _q("onsite")
    assert location_matches(make_job(location="Pune, India", work_mode="onsite"), q)
    assert not location_matches(make_job(location="Pune, India", work_mode="hybrid"), q)
    assert location_matches(make_job(location="Pune, India"), q)  # nothing says how it is worked


def test_unknown_mode_fits_hybrid_search_too():
    assert location_matches(make_job(location="Pune, India"), _q("hybrid"))
    assert not location_matches(make_job(location="Pune, India"), _q("remote"))


def test_any_accepts_every_mode():
    q = _q("any")
    for mode in ("onsite", "hybrid", "remote"):
        assert location_matches(make_job(location="Pune, India", work_mode=mode), q)
    assert location_matches(make_job(location="Worldwide", remote=True), q)
    assert not location_matches(make_job(location="London, UK", work_mode="onsite"), q)


def test_mixed_presets():
    q = _q("onsite+hybrid")
    assert location_matches(make_job(location="Pune, India", work_mode="hybrid"), q)
    assert not location_matches(make_job(location="Worldwide", remote=True), q)
    q = _q("hybrid+remote")
    assert location_matches(make_job(location="Worldwide", remote=True), q)
    assert not location_matches(make_job(location="Pune, India", work_mode="onsite"), q)


def test_remote_in_location_text_adds_remote():
    q = _q("hybrid", "India or remote")
    assert q.workplaces == ("hybrid", "remote")
    assert location_matches(make_job(location="Worldwide", remote=True), q)
    assert _q("onsite", "remote").workplaces == ("remote",)  # "remote" alone means remote only
    assert _q("any", "remote").workplaces == ("remote",)


def test_describe_mentions_work_types():
    assert "onsite, hybrid or remote" in _q("any").describe()
    assert _q("remote").describe().endswith("remote (India)")
    assert _q("hybrid").describe().endswith("India: hybrid")
