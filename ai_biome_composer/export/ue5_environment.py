"""Reference scene extent, independent of timing and quality profiles."""

ISOLATED = "isolated_reference"
FULL = "full_environment"


def environment_mode(record):
    """Pre-4G reference recipes and promoted reports describe isolated tiles."""
    mode = record.get("environment_mode", ISOLATED)
    if mode not in (ISOLATED, FULL):
        raise ValueError(f"Unknown reference environment_mode {mode!r}")
    return mode
