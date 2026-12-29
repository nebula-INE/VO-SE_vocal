"""Versioned Public Core API for optional Pro/MAX modules."""

from modules.pro_api.host import CoreHost
from modules.pro_api.stub import FreeCoreHost
from modules.pro_api.types import (
    CORE_API_VERSION,
    SUPPORTED_FEATURE_IDS,
    Capability,
    CoreApiError,
    CoreErrorCode,
    JobRequest,
    JobStatus,
    RuntimeInfo,
)

__all__ = [
    "CORE_API_VERSION",
    "SUPPORTED_FEATURE_IDS",
    "Capability",
    "CoreApiError",
    "CoreErrorCode",
    "CoreHost",
    "FreeCoreHost",
    "JobRequest",
    "JobStatus",
    "RuntimeInfo",
]
