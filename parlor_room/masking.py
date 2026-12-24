"""Mask well-known access token shapes before tool text is shown."""

import re

MASKED = "[token hidden]"

# Word edge, JSON escape (\\n, \\t, \\r, \\b, \\f, \\uXXXX), or stripped CSI color tail ([31m, [01;31m, [K).
_EDGE = r"(\\(?:[ntrbf]|u[0-9a-fA-F]{4})|\[[0-9;]{0,16}[A-Za-z]|(?<![A-Za-z0-9_]))"

_SHAPES = (
    # GitHub classic, OAuth, app, refresh, and fine-grained tokens:
    # https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/about-authentication-to-github
    r"gh[pousr]_[A-Za-z0-9_]{30,255}",
    r"github_pat_[A-Za-z0-9_]{20,255}",
    # GitLab personal access tokens:
    # https://docs.gitlab.com/security/tokens/
    r"glpat-[A-Za-z0-9_-]{20,255}",
    # Slack API tokens (xoxb-, xoxp-, xoxa-, xoxr-, xoxs-, etc.):
    # https://api.slack.com/authentication/token-types
    r"xox[A-Za-z]-[A-Za-z0-9-]{10,255}",
    # Anthropic API keys:
    # https://docs.anthropic.com/en/api/getting-started
    r"sk-ant-[A-Za-z0-9_-]{20,255}",
    # OpenAI project and legacy secret keys:
    # https://platform.openai.com/docs/api-reference/authentication
    r"sk-proj-[A-Za-z0-9_-]{20,255}",
    r"sk-[A-Za-z0-9_-]{32,255}",
    # Google API keys:
    # https://cloud.google.com/docs/authentication/api-keys
    r"AIza[A-Za-z0-9_-]{32,100}",
    # AWS IAM access key IDs (long-term AKIA, temporary ASIA):
    # https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_identifiers.html
    r"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])",
    # Stripe live secret and restricted keys:
    # https://docs.stripe.com/keys
    r"(?:sk|rk)_live_[A-Za-z0-9]{24,255}",
    # npm access tokens:
    # https://docs.npmjs.com/about-access-tokens
    r"npm_[A-Za-z0-9]{30,255}",
    # PyPI API tokens:
    # https://pypi.org/help/#apitoken
    r"pypi-[A-Za-z0-9_-]{32,255}",
    # Hugging Face access tokens:
    # https://huggingface.co/docs/hub/security-tokens
    r"hf_[A-Za-z0-9]{30,255}",
    # JSON Web Tokens (three dot-separated base64url parts, first two starting with eyJ):
    # https://datatracker.ietf.org/doc/html/rfc7519
    r"eyJ[A-Za-z0-9_-]{4,512}\.eyJ[A-Za-z0-9_-]{4,512}\.[A-Za-z0-9_-]{8,512}",
)

_TOKEN_RE = re.compile(_EDGE + r"(?:" + "|".join(_SHAPES) + r")")
_REPLACEMENT = r"\1" + MASKED


def mask_text(text):
    """Replace well-known token shapes in text with MASKED in one pass."""
    if not isinstance(text, str) or not text:
        return text
    return _TOKEN_RE.sub(_REPLACEMENT, text)
