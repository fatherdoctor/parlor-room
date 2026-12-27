"""The commands of the first install (docs/designs/first-install.md)."""


def commands():
    """The modules of the new commands, in the order of `--help`. A new command is a file here and one line below.

    Each module has `add_arguments(commands)`, which adds one or more parsers, and `run(args)`, which returns the exit
    status. Import a module inside this function: `first_setup` uses this package too.
    """
    from . import attend, claude_permissions, doctor, join, start_agent, units, wizard
    from .. import show

    return wizard, start_agent, join, claude_permissions, attend, units, doctor, show
