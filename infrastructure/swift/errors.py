"""Sanitized failures shared by Swift adapters and their consumers."""


class ServiceAuthenticationRequired(RuntimeError):
    """Credentials expired or were rejected; stop without DLQ or offset commit."""
