"""Errors shared by the freight billing modules."""


class FreightbillError(Exception):
    """Base class for expected application errors."""

    exit_code = 2

    def __init__(self, message: str, *, exit_code: int | None = None) -> None:
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class ValidationError(FreightbillError):
    """Input did not pass validation."""

    exit_code = 2


class NotFoundError(FreightbillError):
    """A requested record does not exist."""

    exit_code = 3


class ConflictError(FreightbillError):
    """The requested operation conflicts with existing data."""

    exit_code = 3


class MigrationError(FreightbillError):
    """Legacy data could not be migrated atomically."""

    exit_code = 4
