def first_line(text: object) -> str:
    """The first line of an error or provider message: enough to act on, without a whole
    response body or stack of detail in the command's one-line failure."""
    lines = str(text).strip().splitlines()
    return lines[0] if lines else "no details"
