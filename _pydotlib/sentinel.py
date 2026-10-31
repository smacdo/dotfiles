END_OF_CONFIG_SENTINEL = "### end of config - there should be no lines below this one! ###"
END_OF_CONFIG_FILES = [".bashrc", ".zshrc"]


def lines_after_sentinel(text: str, sentinel: str = END_OF_CONFIG_SENTINEL) -> list[tuple[int, str]]:
    """Returns (1-based line number, text) for each non-empty line after the last sentinel line.

    Returns a single (0, message) entry when the sentinel is absent.
    """
    lines = text.split("\n")

    sentinel_index = None
    for i, line in enumerate(lines):
        if line.strip() == sentinel:
            sentinel_index = i

    if sentinel_index is None:
        return [(0, f"sentinel not found: {sentinel!r}")]

    return [(i, line.rstrip()) for i, line in enumerate(lines[sentinel_index + 1 :], start=sentinel_index + 2) if line.strip()]
