"""Release guard: the pushed tag must be exactly v + anidash.__version__. Usage: check_tag.py <tag>"""
import pathlib
import re
import sys

src = pathlib.Path(__file__).resolve().parents[1] / "src" / "anidash" / "__init__.py"


def version() -> str:
    return re.search(r'__version__ = "([^"]+)"', src.read_text())[1]


def check(tag: str, ver: str) -> str | None:
    """None when they match, else the error to print."""
    return None if tag == f"v{ver}" else f"tag {tag!r} doesn't match __version__ {ver!r}: expected 'v{ver}'"


if __name__ == "__main__":
    err = check(sys.argv[1], version())
    print(err or f"tag {sys.argv[1]} matches __version__")
    sys.exit(1 if err else 0)
