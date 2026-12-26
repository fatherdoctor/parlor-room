"""Mask well-known access token shapes before tool text is shown."""

import re

MASKED = "[token hidden]"

# A complete token can occupy a whole transcript detail. At the bound, require
# the end of the tail so a replacement never creates a new edge inside it.
_MAX_PART = 256 * 1024

# Word edge, JSON escape (\\n, \\t, \\r, \\b, \\f, \\uXXXX), or stripped CSI color tail ([31m, [01;31m, [K).
_EDGE = rf"(\\(?:[ntrbf]|u[0-9a-fA-F]{{4}})|\[[0-9;]{{0,{_MAX_PART}}}+[mK]|(?<!\w))"

_SHAPES = (
    # GitHub stateless app installation tokens (ghs_APPID_JWT), before the shorter ghs_ shape below:
    # https://github.blog/changelog/2026-05-15-github-app-installation-tokens-per-request-override-header
    # The short limits on the app ID and the JWT header keep near misses cheap.
    rf"ghs_[A-Za-z0-9]{{1,40}}+_eyJ[A-Za-z0-9_-]{{4,1024}}+"
    rf"\.eyJ[A-Za-z0-9_-]{{4,{_MAX_PART}}}+\.[A-Za-z0-9_-]{{8,{_MAX_PART}}}+(?![A-Za-z0-9_-])",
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
)

# JSON Web Tokens (three dot-separated base64url parts, first two starting with eyJ):
# https://datatracker.ietf.org/doc/html/rfc7519
_JWT_PART = re.compile(rf"[A-Za-z0-9_-]{{1,{_MAX_PART}}}+")
_JWT_SUFFIX = re.compile(
    rf"\.eyJ[A-Za-z0-9_-]{{4,{_MAX_PART}}}+\.[A-Za-z0-9_-]{{8,{_MAX_PART}}}+(?![A-Za-z0-9_-])"
)

# Shapes that ordinary words cannot make: these are found directly after a letter, a digit or "_" too.
# Two shapes keep the word edge, because ordinary words can make them:
#   ghs_     "highs_" or "boroughs_" with a hash or a long camelCase name behind it
#   sk-ant-  "task-ant-colony-optimization-for-routing"
# The tails have no upper limit: a tail that is too long would fail at each prefix inside it, and cost
# quadratic time.
_SHAPES_WITHOUT_EDGE = (
    # A "_" behind the tail means a snake_case name, and a tail without a digit a camelCase name such as
    # "load_ghp_returnsNothingWhenTheTokenFileIsMissing" (about 1 real token in 500 has no digit).
    # A "_" or "-" behind the tail also occurs inside base64url data, where chance can make this short prefix.
    r"gh[pour]_(?=[A-Za-z]*+[0-9])[A-Za-z0-9]{36,}+(?![_-])",
    # The full form, 22 characters, "_" and 59 characters, so names such as
    # "rotate_github_pat_expiration_reminder_days" stay.
    r"github_pat_[A-Za-z0-9]{22}_[A-Za-z0-9]{59}[A-Za-z0-9_]*+",
    # A capital in the first 20 characters, so slugs such as "rotate_glpat-expiration-reminder-for-2026" stay
    # (about 1 real token in 30,000 has none). The limit of 20 keeps a run of prefixes linear.
    r"glpat-(?=[a-z0-9_-]{0,19}+[A-Z])[A-Za-z0-9_-]{20,}+",
)
_TOKEN_RE = re.compile(
    _EDGE + r"(?:" + "|".join(_SHAPES) + r"|(?P<jwt>eyJ))|" + "|".join(_SHAPES_WITHOUT_EDGE)
)


def mask_text(text):
    """Replace well-known token shapes in text with MASKED in one pass."""
    if not isinstance(text, str) or not text:
        return text

    parts = []
    copied = position = header_end = 0
    suffix = None
    while candidate := _TOKEN_RE.search(text, position):
        position = candidate.end()
        if candidate.group("jwt"):
            # Prefixes in the same base64url run share its end and suffix.
            # Cache both so repeated near misses only scan that run once.
            if position > header_end:
                header_end = position
                while part := _JWT_PART.match(text, header_end):
                    length = part.end() - header_end
                    header_end = part.end()
                    if length < _MAX_PART:
                        break
                suffix = _JWT_SUFFIX.match(text, header_end)
            if suffix is None or not 4 <= header_end - position <= _MAX_PART:
                continue
            position = suffix.end()
        # Without an edge, end(1) is -1 and the token begins at the match itself.
        parts.extend((text[copied:max(candidate.start(), candidate.end(1))], MASKED))
        copied = position
    return "".join(parts) + text[copied:] if parts else text
