"""Read, save and recover the local configuration file.

A save never leaves a half-written file: the new text goes to a private temporary file in the same folder and
replaces the old one in one rename. Before that rename, the file it replaces is kept as `<name>.last-good`, but
only when it still passes validation, so a recovery copy is always one that served. A file that fails to load
can be put back from that copy with `restore_last_good`; the refused file is kept as `<name>.failed` for the owner
to inspect.
"""

import json
import os
import tempfile
from pathlib import Path


class ConfigError(ValueError):
    """The configuration could not be read, or did not pass validation."""


# Settings reads required fields by key and checks their types as it builds, so a missing or mistyped field
# arrives as one of these; each one is a refusal of the configuration, not a crash.
REFUSALS = (ValueError, KeyError, TypeError)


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


def checked(path, validate):
    """Read and validate a file; return its configuration, or None when it is missing or refused."""
    try:
        config = read_config(path)
        validated(config, validate)
    except (OSError, ConfigError):
        return None
    return config


def write_atomic(path, text):
    path = Path(path)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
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
    current = checked(path, validate)
    if current is not None:
        write_atomic(last_good_path(path), json.dumps(current, indent=2, ensure_ascii=True) + "\n")
    write_atomic(path, text)


def restore_last_good(path, validate):
    """Put the recovery copy back. The copy is validated first; the file it replaces is kept as `.failed`."""
    backup = last_good_path(path)
    config = checked(backup, validate)
    if config is None:
        raise ConfigError("No valid recovery copy exists")
    path = Path(path)
    if path.exists():
        write_atomic(failed_path(path), path.read_bytes().decode("utf-8", "replace"))
    write_atomic(path, json.dumps(config, indent=2, ensure_ascii=True) + "\n")
    return config
