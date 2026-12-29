"""Contract tests for the Free-side Public Core API stub."""
import pytest

from modules.pro_api import (
    CORE_API_VERSION,
    SUPPORTED_FEATURE_IDS,
    CoreApiError,
    CoreErrorCode,
    FreeCoreHost,
    JobRequest,
)


@pytest.mark.unit
def test_free_host_initializes_and_shuts_down_without_paid_modules():
    host = FreeCoreHost()

    before = host.get_runtime_info()
    assert before.core_api_version == CORE_API_VERSION
    assert before.edition == "free"
    assert before.initialized is False
    assert before.loaded_modules == ()

    initialized = host.initialize()
    assert initialized.initialized is True
    assert initialized.loaded_modules == ()

    host.shutdown()
    assert host.get_runtime_info().initialized is False


@pytest.mark.unit
def test_free_host_reports_all_paid_features_as_unavailable():
    capabilities = FreeCoreHost().get_capabilities()

    assert tuple(item.feature_id for item in capabilities) == SUPPORTED_FEATURE_IDS
    assert all(item.available is False for item in capabilities)
    assert all(
        item.reason is CoreErrorCode.MODULE_NOT_INSTALLED
        for item in capabilities
    )


@pytest.mark.unit
def test_free_host_rejects_paid_jobs_with_stable_error_code():
    host = FreeCoreHost()

    with pytest.raises(CoreApiError) as error:
        host.submit_job(JobRequest(feature_id="ai.tuning.suggest"))

    assert error.value.code is CoreErrorCode.MODULE_NOT_INSTALLED


@pytest.mark.unit
def test_free_host_has_no_jobs_to_cancel_or_inspect():
    host = FreeCoreHost()

    assert host.cancel_job("unknown-job") is False
    assert host.get_job_status("unknown-job") is None


@pytest.mark.unit
def test_free_host_lifecycle_is_idempotent():
    host = FreeCoreHost()

    assert host.initialize().initialized is True
    assert host.initialize().initialized is True
    host.shutdown()
    host.shutdown()

    assert host.get_runtime_info().initialized is False
