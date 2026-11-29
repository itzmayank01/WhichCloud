"""A budget stated in another currency must never be converted for us.

The field the reader fills is documented "monthly USD". Handed "Budget is
about Rs 45,000 a month" it answered 0 on some runs and 600 on others --
45,000 rupees at a rate nothing in this product has a source for. The 600 is
the one worth a test: an invented figure is indistinguishable from a stated
one once it is in the field, and it decides `within_budget` on every tier.

Both engine paths are covered here because there are two of them and they
read the budget differently: the planner behind /describe gets it from the
model (llm_extract), the phrase reader gets it from a "$" regex.
"""

import pytest

from whichcloud.constraints import Constraints, extract, foreign_budget_note
from whichcloud.llm_extract import _drop_foreign_budget


ASKS = [
    "Budget is about Rs 45,000 a month.",
    "Budget is about 45000 INR a month.",
    "Budget is about ₹45,000 a month.",
    "We can afford 2 lakh a month.",
    "Monthly spend capped at £800.",
    "Budget is 50,000 rupees a month.",
]

#: Each of these states money in two currencies, and the one attached to the
#: word "budget" is already in dollars. Dropping a stated USD budget over a
#: crore of turnover elsewhere in the paragraph would be the worse error.
STAYS = [
    "Budget is about $600 a month.",
    "Budget is 600 USD a month.",
    "We did 2 crore in revenue last year. Budget is $600 a month.",
    "Budget is $600 a month, we did 2 crore in revenue.",
    "We sell sarees for Rs 2,000 each. Budget is $600 a month.",
    "No budget stated. 300 staff, 40 stores.",
    "A startup in Pune, 50k users.",
]


@pytest.mark.parametrize("description", ASKS)
def test_a_budget_in_another_currency_is_asked_about(description):
    assert foreign_budget_note(description) is not None


@pytest.mark.parametrize("description", STAYS)
def test_a_dollar_budget_is_left_alone(description):
    assert foreign_budget_note(description) is None


def test_the_currency_is_read_from_the_budgets_own_sentence():
    """A price in the sentence next door is not the budget's currency.

    Without the sentence window this reads as a dollar budget, because the
    only thing being asked was whether a "$" appeared anywhere.
    """
    assert foreign_budget_note(
        "We charge $9 per seat. Budget is about Rs 45,000 a month."
    ) is not None


def test_within_one_sentence_the_nearer_figure_wins():
    """Two currencies, one sentence: the budget is the figure beside the word."""
    assert foreign_budget_note(
        "Budget is Rs 45,000 and we charge $9 per seat."
    ) is not None
    assert foreign_budget_note(
        "Budget is $600 and we sell sarees for Rs 2,000."
    ) is None


def test_the_note_names_the_currency_it_found():
    note = foreign_budget_note("Budget is about Rs 45,000 a month.")
    assert "rupees" in note
    assert "USD" in note


# ── the planner path: whatever the model returned, the figure goes ──

def test_a_converted_budget_does_not_survive_the_model_returning_it():
    """The regression this file exists for. 600.0 is the invented figure."""
    c = Constraints()
    c.budget_monthly_usd = 600.0
    c.stated.add("budget_monthly_usd")
    c.evidence["budget_monthly_usd"] = "Rs 45,000"

    _drop_foreign_budget("Budget is about Rs 45,000 a month.", c)

    assert c.budget_monthly_usd == 0.0
    assert "budget_monthly_usd" not in c.stated
    assert "budget_monthly_usd" not in c.evidence
    assert c.currency_note


def test_a_budget_the_model_read_as_zero_is_still_asked_about():
    """The other half of the nondeterminism: no figure, but still a question.

    Guarding on "the model returned nothing" would have caught only this
    case and missed the converted one, which is why the guard does not look
    at what came back at all.
    """
    c = Constraints()
    _drop_foreign_budget("Budget is about Rs 45,000 a month.", c)
    assert c.budget_monthly_usd == 0.0
    assert c.currency_note


def test_a_dollar_budget_passes_through_the_planner_untouched():
    c = Constraints()
    c.budget_monthly_usd = 600.0
    c.stated.add("budget_monthly_usd")
    _drop_foreign_budget("Budget is about $600 a month.", c)
    assert c.budget_monthly_usd == 600.0
    assert "budget_monthly_usd" in c.stated
    assert not c.currency_note


# ── the phrase path: no "$", so the figure was never read in the first place ──

def test_the_phrase_reader_asks_instead_of_dropping_it_in_silence():
    c = extract("An online store in india. Budget is about Rs 45,000 a month.")
    assert c.budget_monthly_usd == 0.0
    assert "budget_monthly_usd" not in c.stated
    assert c.currency_note


def test_the_phrase_reader_still_reads_a_dollar_budget():
    c = extract("An online store. Budget is about $600 a month.")
    assert c.budget_monthly_usd == 600.0
    assert "budget_monthly_usd" in c.stated
    assert not c.currency_note
