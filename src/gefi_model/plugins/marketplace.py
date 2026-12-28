"""The documents of the specialist marketplace. No command: the connector's evaluation tree makes them."""

from gefi_model.marketplace import Admission, Appeal, AppealView, Comparison, Listing, RunRequest, Shelf
from gefi_model.plugins import Plugin

PLUGIN = Plugin(
    name="marketplace",
    owner="workspace",
    contracts=(Shelf, Listing, RunRequest, Admission, Comparison, Appeal, AppealView),
)
