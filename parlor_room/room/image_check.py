"""The type of an image from its bytes, its pixels from its header, and the clean copy. Pure functions.

A stub until step R1: no image passes. The real calls raise `ValueError` with one of the words `type`, `invalid`
and `too_large`.
"""

from dataclasses import dataclass


BUILT = False


@dataclass(frozen=True)
class Image:
    type: str
    width: int
    height: int


def inspect(data):
    """The `Image` of these bytes. The stub reads nothing."""
    raise RuntimeError("not built")


def clean(data):
    """The same image as bytes without its metadata. The stub gives nothing back."""
    raise RuntimeError("not built")
