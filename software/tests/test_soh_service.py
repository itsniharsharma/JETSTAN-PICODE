"""Tests for software.soh.service.

Uses a fake model double throughout - real inference needs TensorFlow +
the SavedModel (see software/soh/model.py's docstring on why that's an
optional, self-healing dependency, not a core one) - these tests only
need to prove the service layer's own math and plumbing, the same
"predictor/model swapped via dependency injection" pattern
software/soc/'s own test suite used.
"""

from __future__ import annotations

from software.soh.config import SOHConfig
from software.soh.scaler import FeatureScaler
from software.soh.schemas import CycleRecord
from software.soh.service import SOHService


class _FakeModel:
    def __init__(self, raw_soh: float) -> None:
        self.raw_soh = raw_soh
        self.calls = []

    def run(self, charging, discharging):
        self.calls.append((charging, discharging))
        return self.raw_soh


def _cycles(n: int = 3) -> list[CycleRecord]:
    return [
        CycleRecord(
            qc=2.0, qd=1.95, ir=0.06, tmax=36.0, tmin=28.0, tavg=32.0,
            chargetime=5100.0, cycle_number=float(i),
            charge_duration_s=5100.0, discharge_duration_s=3200.0,
        )
        for i in range(n)
    ]


def _identity_scaler() -> FeatureScaler:
    from software.soh.config import FEATURE_COUNT

    return FeatureScaler(
        mean=(0.0,) * FEATURE_COUNT, scale=(1.0,) * FEATURE_COUNT, is_calibrated=False, detail="test"
    )


def test_estimate_soh_converts_the_capacity_fraction_to_a_percentage() -> None:
    config = SOHConfig.from_env()
    model = _FakeModel(raw_soh=0.87)
    service = SOHService(config=config, model=model, scaler=_identity_scaler())

    response = service.estimate_soh(_cycles())

    assert response.soh == 87.0
    assert response.unit == "%"
    assert response.model == "OptiCNN-SLSTM"


def test_estimate_soh_clamps_to_0_100() -> None:
    config = SOHConfig.from_env()
    model = _FakeModel(raw_soh=1.5)  # a bogus >100% raw prediction
    service = SOHService(config=config, model=model, scaler=_identity_scaler())

    response = service.estimate_soh(_cycles())

    assert response.soh == 100.0


def test_estimate_soh_reports_calibration_state_from_the_scaler() -> None:
    config = SOHConfig.from_env()
    model = _FakeModel(raw_soh=0.9)
    scaler = _identity_scaler()
    service = SOHService(config=config, model=model, scaler=scaler)

    response = service.estimate_soh(_cycles())

    assert response.is_calibrated == scaler.is_calibrated
    assert response.calibration_detail == scaler.detail


def test_get_latest_returns_none_before_any_prediction() -> None:
    service = SOHService(config=SOHConfig.from_env(), model=_FakeModel(0.9), scaler=_identity_scaler())

    assert service.get_latest() is None


def test_get_latest_returns_the_most_recent_prediction() -> None:
    service = SOHService(config=SOHConfig.from_env(), model=_FakeModel(0.9), scaler=_identity_scaler())

    first = service.estimate_soh(_cycles())

    assert service.get_latest() == first


def test_model_receives_correctly_shaped_charging_and_discharging_tensors() -> None:
    from software.soh.config import CHARGE_LENGTH, DISCHARGE_LENGTH, FEATURE_COUNT

    model = _FakeModel(raw_soh=0.9)
    service = SOHService(config=SOHConfig.from_env(), model=model, scaler=_identity_scaler())

    service.estimate_soh(_cycles(3))

    charging, discharging = model.calls[0]
    assert len(charging) == 3 and len(charging[0]) == CHARGE_LENGTH and len(charging[0][0]) == FEATURE_COUNT
    assert len(discharging) == 3 and len(discharging[0]) == DISCHARGE_LENGTH and len(discharging[0][0]) == FEATURE_COUNT
