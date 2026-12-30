"""Where the browser of the person is, and what `setup` says about the sign-in link there
(docs/designs/first-install.md, section 2, "The sign-in, last").

It only reads variables and prints. It binds nothing, connects to nothing and opens no browser.
"""

import ipaddress
import os
import shlex
import socket


WORDS = {
    "here": "Open this link in your browser here. It works once.",
    "elsewhere": "Your browser is on another computer. In a terminal on THAT computer run:\n"
                 "  {line}\n"
                 "and leave it open. It carries the page through your SSH sign-in; nothing is opened to the network.\n"
                 "If that command ends at once, port {port} is taken on THAT computer: free the port there and "
                 "run it again.",
    "enter": "Then press Enter here. ",
    "there": "Open it in the browser of your own computer. It works once.",
}
SSH = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
DESKTOP = ("DISPLAY", "WAYLAND_DISPLAY")
SSH_PORT = 22


def is_here(environ=os.environ):
    """Whether the person sits at this computer: a desktop session, and no SSH."""
    return not any(environ.get(name) for name in SSH) and any(environ.get(name) for name in DESKTOP)


def reached_by(environ=os.environ):
    """The address and the port by which SSH reached this computer. Without them its name, as a guess."""
    try:
        _, _, address, port = environ.get("SSH_CONNECTION", "").split()
        return str(ipaddress.ip_address(address)), int(port)
    except ValueError:
        return socket.gethostname(), SSH_PORT


def account():
    import pwd  # Not on Windows, where `setup` stops before.
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:  # An account of a container can have no name.
        return os.environ.get("USER") or "USER"


def ssh_line(port, environ=os.environ):
    """The line for the other computer. The port is the same on both sides: the page answers only to its own address.
    It asks SSH to end at once when the forward cannot be set there, which setup says before it waits and makes the
    link; with `--yes` it says it where no Enter comes."""
    host, ssh_port = reached_by(environ)
    other = [] if ssh_port == SSH_PORT else ["-p", str(ssh_port)]
    return shlex.join(["ssh", "-N", "-o", "ExitOnForwardFailure=yes", *other, "-L", f"{port}:127.0.0.1:{port}",
                       f"{account()}@{host}"])


def show_link(port, make_link, wait=True):
    """Print the link in the words of this place. It is made last: it lasts for some minutes only, and the SSH line comes
    before it."""
    if is_here():
        print(WORDS["here"])
        print(make_link(), flush=True)
        return
    print(WORDS["elsewhere"].format(line=ssh_line(port), port=port), flush=True)
    if wait:
        input(WORDS["enter"])
    print(make_link())
    print(WORDS["there"], flush=True)
