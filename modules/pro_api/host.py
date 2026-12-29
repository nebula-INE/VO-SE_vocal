"""Public Core host contract.

Paid implementations depend on this Python contract, not on GUI objects or
C++ implementation details. The Free edition ships a safe unavailable stub.
"""
from __future__ import annotations

from typing import Protocol

from modules.pro_api.types import Capability, JobRequest, JobStatus, RuntimeInfo


class CoreHost(Protocol):
    def get_runtime_info(self) -> RuntimeInfo: ...

    def get_capabilities(self) -> tuple[Capability, ...]: ...

    def initialize(self) -> RuntimeInfo: ...

    def shutdown(self) -> None: ...

    def submit_job(self, request: JobRequest) -> str: ...

    def cancel_job(self, job_id: str) -> bool: ...

    def get_job_status(self, job_id: str) -> JobStatus | None: ...
