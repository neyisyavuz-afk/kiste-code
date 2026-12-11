"""contacts - import messy contact exports into normalized records."""

from .model import Contact, FileSummary, MergeResult, ParseResult, RowIssue
from .parser import ContactsParseError, parse_file, parse_files, parse_text

__all__ = [
    "Contact",
    "ContactsParseError",
    "FileSummary",
    "MergeResult",
    "ParseResult",
    "RowIssue",
    "parse_file",
    "parse_files",
    "parse_text",
]

__version__ = "0.5.0"
