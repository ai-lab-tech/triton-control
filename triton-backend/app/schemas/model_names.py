"""Triton repository names are preserved separately from release labels."""

import re
from typing import Annotated

from pydantic import Field

# A leading underscore is valid, but punctuation alone cannot identify a model.
_PATTERN = r"^(_[_.-]*)?[A-Za-z0-9][A-Za-z0-9_.-]*$"
_MAX_LENGTH = 128
TritonModelName = Annotated[str, Field(max_length=_MAX_LENGTH, pattern=_PATTERN)]


def valid_model_name(name: str) -> bool:
    return len(name) <= _MAX_LENGTH and re.fullmatch(_PATTERN, name) is not None
