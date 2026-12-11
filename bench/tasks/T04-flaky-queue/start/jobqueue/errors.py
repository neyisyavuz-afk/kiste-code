"""Exceptions for the durable queue."""


class QueueError(Exception):
    """Base class for queue errors."""


class QueueClosedError(QueueError):
    """The queue no longer accepts new jobs."""


class JobNotFoundError(QueueError):
    """The requested job id does not exist."""


class LeaseExpiredError(QueueError):
    """The caller no longer owns the job (wrong token or expired lease)."""


class InvalidJobError(QueueError):
    """A job definition is invalid."""
