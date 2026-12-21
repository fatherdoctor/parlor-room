"""The prompt, the argument list and the result reader for each provider's CLI. This file starts nothing.

A stub until step R2: it builds no prompt and no command.
"""

BUILT = False

# For each provider, the CLI versions for which the owner's canary proof passed (design, section 4.6). Empty: a
# read-only runner starts no call until a proof is recorded here with its version.
READ_ONLY_PROVEN = {"claude": (), "codex": (), "gemini": ()}

# The JSON schema of the last message of a call, as the runner writes it to `schema.json`.
SCHEMA = """\
{"type": "object", "additionalProperties": false, "required": ["replies", "state"],
 "properties": {"replies": {"type": "array", "maxItems": 8, "items": {"type": "object",
   "additionalProperties": false, "required": ["trigger", "body"],
   "properties": {"trigger": {"type": "string", "pattern": "^[a-f0-9]{32}$"}, "body": {"type": "string"}}}},
  "state": {"type": ["string", "null"]}}}"""


def prompt(rendered_feed, state_text, triggers, voice_text=None):
    """The whole prompt of one call, as text."""
    raise RuntimeError("not built")


def command(config, prompt_path, schema_path, out_path, images):
    """The argument list of one call, as a `runner_proc.Call`."""
    raise RuntimeError("not built")


def result(config, stdout_path, out_path):
    """The last message of a call as a dict, or None when the output holds none."""
    raise RuntimeError("not built")


def version(config):
    """The installed version of the CLI, with no model call."""
    raise RuntimeError("not built")


def proven(config, version):
    """Whether this version is in `READ_ONLY_PROVEN` for the provider of `config`."""
    raise RuntimeError("not built")
