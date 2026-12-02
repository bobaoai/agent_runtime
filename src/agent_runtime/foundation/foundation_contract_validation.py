"""Validate identifiers used by owned workspaces and archive receipts."""
import re


def validate_id(label, value):
    if type(value) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,127}", value):
        raise ValueError(f"invalid {label}: bounded identifier required")
