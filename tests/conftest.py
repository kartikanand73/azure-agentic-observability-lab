import logging

import pytest

from claimslab import telemetry
from tests.fakes import DurableLab, Lab


@pytest.fixture(autouse=True)
def fault_injection(monkeypatch):
    monkeypatch.setenv("FAULT_INJECTION", "enabled")


@pytest.fixture
def lab():
    return Lab()


@pytest.fixture
def durable_lab():
    return DurableLab()


@pytest.fixture(params=["scheduled", "durable"])
def either(request):
    """The same test in both workflow modes."""
    return Lab() if request.param == "scheduled" else DurableLab()


@pytest.fixture
def events(caplog):
    """Every event, as the fields that would reach Application Insights."""
    caplog.set_level(logging.INFO, logger=telemetry.LOGGER_NAME)

    def read(name=None):
        found = []
        for record in caplog.records:
            if record.name != telemetry.LOGGER_NAME:
                continue
            fields = {k: v for k, v in vars(record).items() if k in telemetry.SAFE_FIELDS} | {
                k: getattr(record, k, None) for k in ("job_id", "correlation_id")
            }
            if name in (None, record.getMessage()):
                found.append({"event": record.getMessage(), **fields})
        return found

    return read
