"""Session 4: published authority contracts."""

from gefi_model.plugins import Plugin
from gefi_model.policy.grants import Approval, Grant

PLUGIN = Plugin(name="isolation", owner="session-4", contracts=(Grant, Approval))
