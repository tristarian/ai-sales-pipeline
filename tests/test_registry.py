from __future__ import annotations

import pytest

from ai_sales_pipeline.workflows import default_registry
from ai_sales_pipeline.workflows.base import RegistryError, Trigger, Workflow, approve
from ai_sales_pipeline.workflows.registry import Registry


def _wf(name="w1", event="thing.happened"):
    return Workflow(
        name=name, trigger=Trigger(event, {"id": str}), reads=lambda c, p: {},
        ai_step=None, review=lambda ctx: approve(), output=lambda c, ctx: {},
    )


def test_register_and_lookup():
    r = Registry()
    r.register(_wf("a", "x.y"))
    r.register(_wf("b", "x.y"))
    assert r.get("a").name == "a"
    assert [w.name for w in r.workflows_for("x.y")] == ["a", "b"]
    assert r.workflows_for("nope") == []
    assert r.events() == {"x.y"}


@pytest.mark.parametrize("name,event", [("", "x.y"), ("Bad Name", "x.y"), ("ok", ""), ("ok", "no dots here")])
def test_bad_definitions_are_refused(name, event):
    with pytest.raises(RegistryError):
        Registry().register(_wf(name, event))


def test_duplicate_name_refused():
    r = Registry()
    r.register(_wf("a"))
    with pytest.raises(RegistryError, match="already registered"):
        r.register(_wf("a", "other.event"))


def test_unknown_workflow_lookup_raises():
    with pytest.raises(RegistryError):
        Registry().get("ghost")


def test_default_registry_has_the_sample_workflow_registered_in_one_place():
    r = default_registry()
    assert r.get("deal_stage_followup").trigger.event == "deal.stage_changed"
    assert default_registry() is not r  # fresh instance each call
