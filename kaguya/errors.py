"""Exceptions raised when a safety boundary refuses an operation."""


class KaguyaError(Exception):
    """Base class for all Kaguya errors."""


class SecretaryModeOff(KaguyaError):
    """A source read was attempted while secretary mode is off."""


class SourceNotApproved(KaguyaError):
    """A path is not inside an approved, enabled source."""


class PathExcluded(KaguyaError):
    """A path matched a default or source-specific exclusion."""


class ApprovalRequired(KaguyaError):
    """A record was offered for persistence without explicit owner approval."""


class SecretsScanUnavailable(KaguyaError):
    """Content was offered for onward use but no secrets scanner is configured."""


class SecretsDetected(KaguyaError):
    """A secrets scanner flagged content. ``rules`` names the matching rules."""

    def __init__(self, message: str, rules=()):
        super().__init__(message)
        self.rules = sorted(set(rules))


class AuditIntegrityError(KaguyaError):
    """The audit log was modified, reordered or truncated."""


class UnsafeOverride(KaguyaError):
    """An allow pattern would lift a locked exclusion or match everything."""


class UnsafeSource(KaguyaError):
    """A folder is too broad to approve as a source (for example, the home folder)."""


class ReviewError(KaguyaError):
    """A review-queue item was not found or cannot take the requested decision."""


class LockTimeout(KaguyaError):
    """Another process held the data-directory lock for too long."""


class RecordNotFound(KaguyaError):
    """No single memory record or exception matches the given reference."""


class ConfirmationRequired(KaguyaError):
    """A destructive action was requested without explicit confirmation."""
