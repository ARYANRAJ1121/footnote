from decimal import Decimal
from pathlib import Path

import pytest

from footnote.document import load_or_build
from footnote.engine import Component, Proposal, ask, verify
from footnote.units import find_unit_statements, group_indian, humanize_rupees, parse_number

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def idx():
    return load_or_build(ROOT / "data/pdfs/arvind-smartspaces-ar-2023-24.pdf", ROOT / "data/index")


def test_indian_numbers():
    assert parse_number("1,13,667.82") == Decimal("113667.82")
    assert parse_number("(9,369.20)") == Decimal("-9369.20")
    assert parse_number("-") == 0
    assert parse_number("Particulars") is None
    assert group_indian(11366782000) == "11,36,67,82,000"
    assert humanize_rupees(Decimal("1505000")) == "₹15.05 lakh"


def test_unit_statements():
    assert [u.unit for u in find_unit_statements("(Amount in Rs. Lac, unless stated otherwise)")] == ["lakh"]
    assert [u.unit for u in find_unit_statements("(₹ in Crores)")] == ["crore"]
    assert [u.unit for u in find_unit_statements("(` in lakhs)")] == ["lakh"]
    # narrative money is not a unit statement
    assert find_unit_statements("Company has availed Rs. 1,500 Lac overdraft") == []


def test_15_05_lakh_is_not_15_rupees(idx):
    a = ask(idx, "How much is owed to suppliers for more than a year?", engine="table")
    assert a.status == "verified"
    assert Decimal(a.value_rupees) == Decimal("6973000")
    assert a.page == 182


def test_made_up_number_is_rejected(idx):
    fake = Proposal(engine="test", answerable=True, page=182, unit="lakh",
                    components=[Component("4,321.00", "Trade payables", "2024")])
    checks, _ = verify(idx, fake)
    assert not next(c for c in checks if c.name == "figure_on_page").passed


def test_wrong_unit_is_rejected(idx):
    wrong = Proposal(engine="test", answerable=True, page=182, unit="crore",
                     components=[Component("3,079.90", "Total", "Total")])
    checks, _ = verify(idx, wrong)
    assert not next(c for c in checks if c.name == "unit_stated").passed


def test_rupee_claim_without_per_share_row_is_rejected(idx):
    sneaky = Proposal(engine="claude", answerable=True, page=182, unit="rupees", unit_reason="trust me",
                      components=[Component("3,079.90", "Trade payables", "Total")])
    checks, _ = verify(idx, sneaky)
    assert not next(c for c in checks if c.name == "unit_stated").passed


def test_wrong_page_is_rejected(idx):
    p = Proposal(engine="test", answerable=True, page=10, unit="lakh",
                 components=[Component("3,079.90", "Trade payables", "Total")])
    checks, _ = verify(idx, p)
    assert not all(c.passed for c in checks)


def test_unanswerable_says_unsure(idx):
    assert ask(idx, "What was the company's revenue from its Dubai operations?", engine="table").status == "unsure"


def test_misaligned_column_is_rejected(idx):
    # Real failure seen from an LLM: 2,965.08 is the "Less than 1 year" figure, claimed as "More than 3 years".
    p = Proposal(engine="groq", answerable=True, page=182, unit="lakh", operation="sum", components=[
        Component("7.70", "Total outstanding dues of creditors other than MSME", "1-2 years"),
        Component("16.16", "Total outstanding dues of creditors other than MSME", "2-3 years"),
        Component("2,965.08", "Total outstanding dues of creditors other than MSME", "More than 3 years"),
    ])
    checks, _ = verify(idx, p)
    assert not next(c for c in checks if c.name == "cell_alignment").passed


def test_correct_columns_pass_alignment(idx):
    p = Proposal(engine="groq", answerable=True, page=182, unit="lakh", operation="sum", components=[
        Component("45.87", "Total", "1-2 years"),
        Component("7.70", "Total", "2-3 years"),
        Component("16.16", "Total", "More than 3 years"),
    ])
    checks, total = verify(idx, p)
    assert all(c.passed for c in checks) and str(total) == "69.73"


def test_question_scope_rejects_partial_bucket(idx):
    # Real failure seen from an LLM: "more than a year" answered with only the ">3 years" bucket.
    from footnote.engine import scope_check
    from footnote.query import parse_query
    q = parse_query("How much is owed to suppliers for more than a year?")
    partial = Proposal(engine="groq", answerable=True, page=182, unit="lakh",
                       components=[Component("16.16", "Total", "More than 3 years")])
    assert not scope_check(idx, q, partial).passed
    full = Proposal(engine="groq", answerable=True, page=182, unit="lakh", operation="sum", components=[
        Component("45.87", "Total", "1-2 years"), Component("7.70", "Total", "2-3 years"),
        Component("16.16", "Total", "More than 3 years")])
    assert scope_check(idx, q, full).passed
