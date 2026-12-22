"""Parlor Room, a private window on existing agent sessions."""


def client_version():
    """Return the installed version, or "unknown" in a checkout that was never installed."""
    # Imported here so start-up does not pay for it.
    from importlib import metadata

    try:
        return metadata.version("parlor-room")
    except metadata.PackageNotFoundError:
        return "unknown"
