"""events - aggregate JSONL event logs."""

from .aggregate import Report, aggregate_file, aggregate_files

__all__ = ["Report", "aggregate_file", "aggregate_files"]

__version__ = "0.3.0"
