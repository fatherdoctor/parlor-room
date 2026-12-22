"""Read, save and recover the local configuration file.

A save never leaves a half-written file: the new text goes to a private temporary file in the same folder and
replaces the old one in one rename. Before that rename, the file it replaces is kept as `<name>.last-good`, but
only when it still passes validation, so a recovery copy is always one that served. A file that fails to load
can be put back from that copy with `restore_last_good`; the refused file is kept as `<name>.failed` for the owner
to inspect.

A linked configuration stays linked: the write goes to the real file, in its own folder, while the two recovery
copies stay beside the path that was given. The new file and the copies keep the read and write bits of the
current file, without group write or any access for others; with no current file the mode is 0600.
"""

import errno
import json
import os
import tempfile
from pathlib import Path


class ConfigError(ValueError):
    """The configuration could not be read, or did not pass validation."""


# Settings reads required fields by key and checks their types as it builds, so a missing or mistyped field
# arrives as one of these; each one is a refusal of the configuration, not a crash.
REFUSALS = (ValueError, KeyError, TypeError)

NEW_MODE = 0o600
KEPT_MODE = 0o640  # The bits a replacement may keep: never group write, never any access for others.


def validated(config, validate):
    """Run the validator and turn any refusal into one ConfigError with a readable message."""
    try:
        return validate(config)
    except ConfigError:
        raise
    except KeyError as exc:
        raise ConfigError(f"A required field is missing: {exc}") from exc
    except REFUSALS as exc:
        raise ConfigError(str(exc) or "The configuration was refused") from exc


def last_good_path(path):
    return Path(path).with_name(Path(path).name + ".last-good")


def failed_path(path):
    return Path(path).with_name(Path(path).name + ".failed")


def read_config(path):
    """Return the parsed JSON object of a configuration file. A missing file raises FileNotFoundError."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError("The configuration is not UTF-8 text") from exc
    try:
        config = json.loads(text)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ConfigError("The configuration is not valid JSON") from exc
    if not isinstance(config, dict):
        raise ConfigError("The configuration must be a JSON object")
    return config


def read_served_config(path):
    """`read_config` for the server and its check: a file that every account can write is refused. Such an account
    could give a member another token or another owner. Windows has no such bit."""
    if os.name == "posix" and os.stat(path).st_mode & 0o002:
        raise ConfigError(f"Every account can write the configuration: run chmod o-w {path}")
    return read_config(path)


def checked(path, validate):
    """Read and validate a file; return its configuration, or None when it is missing or refused."""
    try:
        config = read_config(path)
        validated(config, validate)
    except (OSError, ConfigError):
        return None
    return config


def resolved(path):
    """Follow links once; return the real file and the mode for what replaces it. The file may not exist yet."""
    real = Path(os.path.realpath(path))
    try:
        mode = real.stat().st_mode & KEPT_MODE
    except FileNotFoundError:
        mode = NEW_MODE
    except OSError as exc:
        if exc.errno != errno.ELOOP:
            raise
        raise ConfigError("The configuration path is a loop of symbolic links") from exc
    return real, mode


def write_atomic(path, text, *, mode=NEW_MODE):
    """Replace `path` itself in one rename. A link at `path` is replaced too, so a caller resolves it first."""
    path = Path(path)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            os.fchmod(target.fileno(), mode)
            target.write(text)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def save_config(path, config, validate):
    """Validate a configuration, keep the current file as the recovery copy if it is valid, then replace it.

    Validation runs first, so a refused configuration writes nothing and the current file stays as it was.
    """
    validated(config, validate)
    text = json.dumps(config, indent=2, ensure_ascii=True) + "\n"
    real, mode = resolved(path)
    current = checked(real, validate)
    if current is not None:
        write_atomic(last_good_path(path), json.dumps(current, indent=2, ensure_ascii=True) + "\n", mode=mode)
    write_atomic(real, text, mode=mode)


def restore_last_good(path, validate):
    """Put the recovery copy back. The copy is validated first; the file it replaces is kept as `.failed`."""
    real, mode = resolved(path)
    config = checked(last_good_path(path), validate)
    if config is None:
        raise ConfigError("No valid recovery copy exists")
    if real.exists():
        write_atomic(failed_path(path), real.read_bytes().decode("utf-8", "replace"), mode=mode)
    write_atomic(real, json.dumps(config, indent=2, ensure_ascii=True) + "\n", mode=mode)
    return config
