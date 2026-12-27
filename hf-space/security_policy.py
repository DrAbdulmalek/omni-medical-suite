"""Fail-closed Hugging Face export policy helpers for the HF Space."""

def hf_dataset_is_private(value: str | None) -> bool:
    """Only the exact explicit literal ``false`` opts into a public dataset.

    Unset, empty, malformed, numeric, and case-variant values stay private.
    """
    return not (isinstance(value, str) and value.strip() == "false")


def has_explicit_hf_token(value: str | None) -> bool:
    """Require an explicit non-empty token; cached credentials are insufficient."""
    return isinstance(value, str) and bool(value.strip())
