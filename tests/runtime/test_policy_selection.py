from dataclasses import replace

import pytest

from duplexcua.api import PlatformProfile
from duplexcua.simulator.policies import policies_for
from duplexcua.simulator.termination import WebTermination
from duplexcua.simulator.triggers import StatePollTrigger, validate_triggers


PROFILE = PlatformProfile("test", "unused")


def test_default_policies_are_independent_of_suite_name():
    policies = policies_for(PROFILE)
    assert policies.trigger is StatePollTrigger
    assert policies.validate is validate_triggers
    assert policies.termination is WebTermination


@pytest.mark.parametrize("part,field", [("trigger", "policy"), ("reminder", "policy"), ("termination", "finish")])
def test_unknown_policy_is_an_error(part, field):
    setting = replace(getattr(PROFILE, part), **{field: "undefined"})
    with pytest.raises(ValueError, match="undefined"):
        policies_for(replace(PROFILE, **{part: setting}))
