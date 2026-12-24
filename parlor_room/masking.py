"""Mask well-known access token shapes before tool text is shown."""

import re

MASKED = "[token hidden]"

# Word edge, JSON escape (\\n, \\t, \\r, \\b, \\f, \\uXXXX), or stripped CSI color tail ([31m, [01;31m, [K).
_EDGE = r"(\\(?:[ntrbf]|u[0-9a-fA-F]{4})|\[[0-9;]{0,64}[A-Za-z]|(?<!\w))"

# A complete token can occupy a whole transcript detail. At the bound, require
# the end of the tail so a replacement never creates a new edge inside it.
_MAX_PART = 256 * 1024

_SHAPES = (
    # GitHub classic, OAuth, app, refresh, and fine-grained tokens:
    # https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/about-authentication-to-github
    rf"gh[pousr]_[A-Za-z0-9_]{{30,{_MAX_PART}}}+(?![A-Za-z0-9_])",
    rf"github_pat_[A-Za-z0-9_]{{20,{_MAX_PART}}}+(?![A-Za-z0-9_])",
    # GitLab personal access tokens:
    # https://docs.gitlab.com/security/tokens/
    rf"glpat-[A-Za-z0-9_-]{{20,{_MAX_PART}}}+(?![A-Za-z0-9_-])",
    # Slack API tokens (xoxb-, xoxp-, xoxa-, xoxr-, xoxs-, etc.):
    # https://api.slack.com/authentication/token-types
    rf"xox[A-Za-z]-[A-Za-z0-9-]{{10,{_MAX_PART}}}+(?![A-Za-z0-9-])",
    # Anthropic API keys:
    # https://docs.anthropic.com/en/api/getting-started
    rf"sk-ant-[A-Za-z0-9_-]{{20,{_MAX_PART}}}+(?![A-Za-z0-9_-])",
    # OpenAI project and legacy secret keys:
    # https://platform.openai.com/docs/api-reference/authentication
    rf"sk-proj-[A-Za-z0-9_-]{{20,{_MAX_PART}}}+(?![A-Za-z0-9_-])",
    rf"sk-[A-Za-z0-9_-]{{32,{_MAX_PART}}}+(?![A-Za-z0-9_-])",
    # Google API keys:
    # https://cloud.google.com/docs/authentication/api-keys
    rf"AIza[A-Za-z0-9_-]{{32,{_MAX_PART}}}+(?![A-Za-z0-9_-])",
    # AWS IAM access key IDs (long-term AKIA, temporary ASIA):
    # https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_identifiers.html
    r"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])",
    # Stripe live secret and restricted keys:
    # https://docs.stripe.com/keys
    rf"(?:sk|rk)_live_[A-Za-z0-9]{{24,{_MAX_PART}}}+(?![A-Za-z0-9])",
    # npm access tokens:
    # https://docs.npmjs.com/about-access-tokens
    rf"npm_[A-Za-z0-9]{{30,{_MAX_PART}}}+(?![A-Za-z0-9])",
    # PyPI API tokens:
    # https://pypi.org/help/#apitoken
    rf"pypi-[A-Za-z0-9_-]{{32,{_MAX_PART}}}+(?![A-Za-z0-9_-])",
    # Hugging Face access tokens:
    # https://huggingface.co/docs/hub/security-tokens
    rf"hf_[A-Za-z0-9]{{30,{_MAX_PART}}}+(?![A-Za-z0-9])",
    # JSON Web Tokens (three dot-separated base64url parts, first two starting with eyJ):
    # https://datatracker.ietf.org/doc/html/rfc7519
    # The first part stops before another "-eyJ", itself a possible start. Without
    # that, many such starts would each scan the whole run (quadratic time).
    rf"eyJ(?:[A-Za-z0-9_]|-(?!eyJ)){{4,{_MAX_PART}}}+\.eyJ[A-Za-z0-9_-]{{4,{_MAX_PART}}}+\.[A-Za-z0-9_-]{{8,{_MAX_PART}}}+(?![A-Za-z0-9_-])",
)

_TOKEN_RE = re.compile(_EDGE + r"(?:" + "|".join(_SHAPES) + r")")
_REPLACEMENT = r"\1" + MASKED


def mask_text(text):
    """Replace well-known token shapes in text with MASKED in one pass."""
    if not isinstance(text, str) or not text:
        return text
    return _TOKEN_RE.sub(_REPLACEMENT, text)
