"""Makes text from files safe to show."""

import re
import unicodedata

ADDRESS = re.compile(r"""\b([a-z][a-z0-9+.-]*)://([^\s"'<>]+)""", re.IGNORECASE)
LOGIN = re.compile(r"(?<![\w@/:.-])(?!npm:|workspace:)[^\s:/@]+:[^\s/@]+@(?=[\w.-])")
SECRET = re.compile(
    r"((?:token|key|secret|password|passwd|auth|signature|sig)[^=&\s]*=)[^&#\s]+", re.IGNORECASE
)
TOKEN = re.compile(
    r"\b(?:gh[pousr]_|github_pat_|glpat-|npm_|xox[a-z]-|sk-|pypi-|AKIA)[A-Za-z0-9_-]{8,}"
)
HOST = re.compile(r"[\w.-]*(?::\d+)?|\[[0-9a-f:.]+\](?::\d+)?", re.IGNORECASE)
HIDDEN = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
LONGEST = 300


def shortened(address: re.Match[str]) -> str:
    """Only the host: a password or a token can be in any other part, and be written wrongly."""
    given = address[2].rstrip(".,;:)")
    after = address[2][len(given) :]
    place = re.split(r"[/?#\\]", given, maxsplit=1)[0]
    rest = given[len(place) :]
    host = place.rsplit("@", 1)[-1]
    if "@" in rest or not HOST.fullmatch(host):
        return f"{address[1]}://***{after}"
    return f"{address[1]}://{host}{'/...' if rest.strip('/') else rest}{after}"


def clean(text: str) -> str:
    """One line, with nothing that steers a terminal, hides itself or opens a door."""
    length = len(text)
    text = ADDRESS.sub(shortened, text[: 10 * LONGEST])
    text = LOGIN.sub("***@", text)
    text = SECRET.sub(r"\1***", text)
    text = TOKEN.sub("***", text)
    if len(text) > LONGEST:
        text = f"{text[:LONGEST]}... ({length} characters)"
    return visible(text)


def visible(text: str) -> str:
    """The whole text, with every sign that is not seen or that steers written out."""
    return "".join(
        f"\\u{{{ord(sign):x}}}"
        if unicodedata.category(sign) in HIDDEN or (sign.isspace() and sign != " ")
        else sign
        for sign in text
    )
