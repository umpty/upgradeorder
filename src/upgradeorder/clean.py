"""Makes text from files safe to show."""

import re
import unicodedata

CREDENTIALS = re.compile(r"(?<=://)[^/@\s]+@")
SECRET = re.compile(
    r"((?:token|key|secret|password|passwd|auth|signature|sig)[^=&\s]*=)[^&#\s]+", re.IGNORECASE
)
TOKEN = re.compile(
    r"\b(?:gh[pousr]_|github_pat_|glpat-|npm_|xox[a-z]-|sk-|pypi-|AKIA)[A-Za-z0-9_-]{8,}"
)
HIDDEN = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
LONGEST = 300


def clean(text: str) -> str:
    """One line, with nothing that steers a terminal, hides itself or opens a door."""
    length = len(text)
    text = CREDENTIALS.sub("***@", text[: 10 * LONGEST])
    text = SECRET.sub(r"\1***", text)
    text = TOKEN.sub("***", text)
    if len(text) > LONGEST:
        text = f"{text[:LONGEST]}... ({length} characters)"
    return "".join(
        f"\\u{{{ord(sign):x}}}"
        if unicodedata.category(sign) in HIDDEN or (sign.isspace() and sign != " ")
        else sign
        for sign in text
    )
