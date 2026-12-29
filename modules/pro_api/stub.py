"""Free-edition implementation of the optional paid-module host API."""
from __future__ import annotations

from modules.pro_api.host import CoreHost
from modules.pro_api.types import (
    SUPPORTED_FEATURE_IDS,
    Capability,
    CoreApiError,
    CoreErrorCode,
    JobRequest,
    JobStatus,
    RuntimeInfo,
)


class FreeCoreHost:
    """A no-op host that keeps all existing Free functionality independent."""

    def __init__(self) -> None:
        self._initialized = False

    def get_runtime_info(self) -> RuntimeInfo:
        return RuntimeInfo(initialized=self._initialized)

    def get_capabilities(self) -> tuple[Capability, ...]:
        return tuple(
            Capability(
                feature_id=feature_id,
                available=False,
                reason=CoreErrorCode.MODULE_NOT_INSTALLED,
            )
            for feature_id in SUPPORTED_FEATURE_IDS
        )

    def initialize(self) -> RuntimeInfo:
        # Intentionally does not search for, import, or load private modules.
        self._initialized = True
        return self.get_runtime_info()

    def shutdown(self) -> None:
        self._initialized = False

    def submit_job(self, request: JobRequest) -> str:
        del request
        raise CoreApiError(
            CoreErrorCode.MODULE_NOT_INSTALLED,
            "This feature is not installed in the Free edition.",
        )

    def cancel_job(self, job_id: str) -> bool:
        del job_id
        return False

    def get_job_status(self, job_id: str) -> JobStatus | None:
        del job_id
        return None


__all__ = ["FreeCoreHost", "CoreHost"]
