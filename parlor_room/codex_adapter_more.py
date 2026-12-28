"""Codex setting choices and permission profile comparisons."""

# Seconds without a new try after a list of choices did not come.
LIST_RETRY = 600
# What a user can change: the call that lists the choices, and the name in `thread/settings/update`.
SETTINGS = {"model": ("model/list", "model"), "permission_mode": ("permissionProfile/list", "permissions")}
# The built-in permissions of Codex, from the narrowest to the widest. Nothing is known about any other one.
PROFILES = {
    ":read-only": ("Read only", "The agent can read files."),
    ":workspace": ("Workspace", "The agent can also change the files of its workspace."),
    ":danger-full-access": ("Full access", "The agent can reach every file and the network."),
}
# What the page says before a change to full access, or to a profile that can be that. The permissions are what the
# agent can reach; when it asks first is a setting of its own.
FULL_WARNING = "The agent can then reach every file and the network. Its approval setting stays as it is."
OWN_WARNING = "What this profile allows is not known here. It can be full access. Its approval setting stays as it is."


def short_line(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable() and len(value) <= 120


def is_wider(profile, now):
    """Whether `profile` can allow more than `now`, the ID of the present one or None. A doubt counts as wider."""
    order = list(PROFILES)
    return profile != now and not (profile in order and now in order and order.index(profile) < order.index(now))
