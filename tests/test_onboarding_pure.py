"""The onboarding template: loads, renders from CRM fields only, refuses what it cannot fill."""

from __future__ import annotations

import pytest

from ai_sales_pipeline.followups import FollowupError
from ai_sales_pipeline.onboarding import OnboardingError
from ai_sales_pipeline.onboarding.templates import load_template, parse_template, render

CTX = {"contact": {"full_name": "Bo Lee", "first_name": "Bo", "email": "bo@example.com"},
       "organization": {"name": "Acme Ltd"}, "deal": {"title": "Portal for Acme"}, "sender": "owner-a"}


def test_the_default_template_renders_every_item_and_the_welcome_email():
    t = load_template("default")
    r = render(t, CTX)
    assert len(r.items) >= 5 and all(i.title.strip() and i.due_days >= 0 for i in r.items)
    assert "{{" not in r.subject + r.body + "".join(i.title for i in r.items)
    assert "Bo" in r.body and "Portal for Acme" in r.subject + r.body


def test_an_unknown_template_name_is_refused():
    with pytest.raises(OnboardingError):
        load_template("nope")


def test_a_template_field_that_does_not_exist_is_refused_not_blanked():
    t = parse_template('name="x"\n[welcome]\nsubject="Hi {{ nobody }}"\nbody="b"\n[[checklist]]\ntitle="t"\ndue_days=1\n')
    with pytest.raises(FollowupError):
        render(t, CTX)


@pytest.mark.parametrize("raw", [
    'name="x"\n[welcome]\nsubject="s"\nbody="b"\n',                                   # no checklist
    'name="x"\n[[checklist]]\ntitle="t"\ndue_days=1\n',                                # no welcome email
    'name="x"\n[welcome]\nsubject="s"\nbody="b"\n[[checklist]]\ntitle="t"\ndue_days=-1\n',   # due in the past
    'name="x"\n[welcome]\nsubject="s"\nbody="b"\n[[checklist]]\ndue_days=1\n',         # item without a title
])
def test_a_malformed_template_is_refused_when_loaded(raw):
    with pytest.raises(OnboardingError):
        parse_template(raw)
