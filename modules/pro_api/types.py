"""Stable, Python-level contracts shared by the Free host and paid modules.

This module deliberately has no GUI, audio-engine, or native-library imports.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


CORE_API_VERSION = "1.0"
SUPPORTED_FEATURE_IDS = (
    "ai.singing.generate",
    "ai.ust.analyze",
    "ai.tuning.suggest",
    "ai.harmony.generate",
    "ai.agent.inspect",
    "ai.agent.propose_operations",
)


class CoreErrorCode(str, Enum):
    MODULE_NOT_INSTALLED = "MODULE_NOT_INSTALLED"
    LICENSE_REQUIRED = "LICENSE_REQUIRED"
    LICENSE_EXPIRED = "LICENSE_EXPIRED"
    SIGNATURE_INVALID = "SIGNATURE_INVALID"
    MANIFEST_INVALID = "MANIFEST_INVALID"
    API_INCOMPATIBLE = "API_INCOMPATIBLE"
    MODEL_MISSING = "MODEL_MISSING"
    MODEL_INCOMPATIBLE = "MODEL_INCOMPATIBLE"
    RESOURCE_EXHAUSTED = "RESOURCE_EXHAUSTED"
    JOB_CANCELLED = "JOB_CANCELLED"
    PROCESSING_FAILED = "PROCESSING_FAILED"


class CoreApiError(RuntimeError):
    """Expected, machine-readable error raised at the paid-module boundary."""

    def __init__(self, code: CoreErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RuntimeInfo:
    core_api_version: str = CORE_API_VERSION
    edition: str = "free"
    initialized: bool = False
    loaded_modules: tuple[str, ...] = ()


@dataclass(frozen=True)
class Capability:
    feature_id: str
    available: bool
    reason: CoreErrorCode | None = None


@dataclass(frozen=True)
class JobRequest:
    feature_id: str
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class JobStatus:
    job_id: str
    state: str
    progress: float = 0.0
    result: Mapping[str, Any] | None = None
    error_code: CoreErrorCode | None = None
    message: str | None = None
