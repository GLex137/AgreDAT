"""Typed domain failures; HTTP status codes belong to the transport adapter."""


class InvalidInput(ValueError):
    """The requested content violates a domain invariant."""


class AccessDenied(PermissionError):
    """The actor cannot read or change the owner's object."""


class VersionConflict(Exception):
    """The submitted base version is no longer current."""
