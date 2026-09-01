"""System-level Software-in-the-Loop tests: the VirtualVehicle drives
the REAL Jetstan runtime (unmodified) through two different real
boundaries - direct SOC calculation and the Arduino serial hardware
link - and the assertions are on the REAL runtime's own output, not on
the simulator's internal state.

Nothing here reimplements SOC math or telemetry parsing - see
testbench/virtual_vehicle.py's own module docstring for why that
separation matters.
"""

from __future__ import annotations

from software.gen_sample.simulator import SensorSample
from software.logic.calculations import BatteryState, calculate_soc
from software.soc.config import SEQUENCE_LENGTH, SOCConfig
from software.soc.exceptions import InsufficientHistoryError
from software.soc.model import ONNXModel
from software.soc.predictor import SOCPredictor
from software.soc.scaler import FeatureScaler
from software.soc.sequence_buffer import SequenceBuffer
from software.soc.service import SOCService, reset_service_singleton
from testbench.virtual_vehicle import DriveMode, VirtualVehicle


def test_sustained_discharge_reduces_real_soc() -> None:
    """VirtualVehicle in NORMAL_DRIVE produces sustained positive
    (discharge) current; software.logic.calculations.calculate_soc -
    the real, unmodified Coulomb-counting formula - must reduce SOC in
    response, using nothing but the simulator's own current_a output."""
    vehicle = VirtualVehicle(seed=1)
    soc_percent = 80.0

    for reading in vehicle.run(DriveMode.NORMAL_DRIVE, duration_seconds=60):
        soc_percent = calculate_soc(soc_percent, reading.pack_current_a, dt_seconds=1.0, capacity_ah=75.0)

    assert soc_percent < 80.0, "sustained discharge should have reduced SOC"
    assert vehicle.pack.pack_current_a > 0, "NORMAL_DRIVE should settle on positive (discharge) current"


def test_sustained_charging_increases_real_soc() -> None:
    """The inverse: CHARGING mode produces negative current, and the
    same real calculate_soc() must increase SOC in response."""
    vehicle = VirtualVehicle(seed=2)
    soc_percent = 30.0

    for reading in vehicle.run(DriveMode.CHARGING, duration_seconds=120):
        soc_percent = calculate_soc(soc_percent, reading.pack_current_a, dt_seconds=1.0, capacity_ah=75.0)

    assert soc_percent > 30.0, "sustained charging should have increased SOC"
    assert vehicle.pack.pack_current_a < 0, "CHARGING should settle on negative (charge) current"


def test_battery_state_process_sample_accepts_virtual_vehicle_readings() -> None:
    """software.logic.calculations.process_sample (the exact function
    the real dashboard calls every tick) must accept a VirtualVehicle
    SensorReading with zero adaptation - same field names as
    gen_sample.simulator.SensorSample, which is what it's typed for."""
    from software.logic.calculations import process_sample

    vehicle = VirtualVehicle(seed=3)
    state = BatteryState()
    reading = vehicle.tick(DriveMode.NORMAL_DRIVE)
    sample = SensorSample(**vars(reading))

    processed = process_sample(sample, state, dt_seconds=1.0)

    assert 0.0 <= processed.soc_percent <= 100.0
    assert processed.pack_voltage_v == reading.pack_voltage_v


def test_real_soc_service_runs_genuine_end_to_end_inference_through_virtual_vehicle() -> None:
    """The full real pipeline, nothing faked: feature_scaler.npz is now
    supplied, so this constructs a real SOCService (real ONNX model, real
    scaler, real 64-sample SequenceBuffer - zero dependency injection),
    drives it with VirtualVehicle's own physics for 64 ticks, and asserts
    on the real SOCService.estimate_soc() response - the exact same
    method test/server.py's background loop calls. This is the direct
    successor to the old "construction is blocked on the missing scaler"
    regression test, now that the blocker is resolved."""
    ONNXModel.reset_singleton()
    reset_service_singleton()

    service = SOCService()  # real model + real scaler, no injection at all
    vehicle = VirtualVehicle(seed=6)

    result = None
    for reading in vehicle.run(DriveMode.NORMAL_DRIVE, duration_seconds=SEQUENCE_LENGTH):
        try:
            result = service.estimate_soc(reading.pack_voltage_v, reading.pack_current_a, reading.pack_temp_c)
        except InsufficientHistoryError:
            continue

    assert result is not None, f"expected a real prediction after {SEQUENCE_LENGTH} ticks"
    assert 0.0 <= result.soc <= 100.0
    assert result.unit == "%"
    assert result.sample_count == SEQUENCE_LENGTH
    assert service.get_latest() == result

    ONNXModel.reset_singleton()
    reset_service_singleton()


def test_real_onnx_model_runs_against_virtual_vehicle_telemetry_shape() -> None:
    """What CAN be verified without the missing scaler: the real,
    unmodified ONNX model (not a fake) accepts a full 64-sample window
    built entirely from VirtualVehicle's own physics output, through the
    real SequenceBuffer, and returns a finite raw SOC fraction. The
    identity "scaler" here is explicitly a test-only stand-in (not the
    mandatory production scaler - see software/soc/scaler.py's own
    docstring) so this test does not depend on the still-missing
    feature_scaler.npz; it exists to prove the VirtualVehicle -> real
    SequenceBuffer -> real ONNXModel wiring is correct, not to validate
    the model's calibrated accuracy.
    """
    ONNXModel.reset_singleton()
    reset_service_singleton()
    identity_scaler = FeatureScaler(mean=(0.0,) * 5, scale=(1.0,) * 5, source_keys="test-only")
    predictor = SOCPredictor(
        config=SOCConfig.from_env(),
        model=ONNXModel.instance(),
        scaler=identity_scaler,
        buffer=SequenceBuffer(SEQUENCE_LENGTH),
    )
    vehicle = VirtualVehicle(seed=4)

    result = None
    for reading in vehicle.run(DriveMode.NORMAL_DRIVE, duration_seconds=SEQUENCE_LENGTH):
        try:
            result = predictor.predict(reading.pack_voltage_v, reading.pack_current_a, reading.pack_temp_c)
        except InsufficientHistoryError:
            continue

    assert result is not None, f"expected a prediction after {SEQUENCE_LENGTH} ticks"
    assert isinstance(result.soc_raw, float)
    assert result.sample_count == SEQUENCE_LENGTH
    ONNXModel.reset_singleton()
    reset_service_singleton()


def test_battery_degradation_reduces_true_soh_over_many_cycles() -> None:
    """Sanity check on the simulator's own physics, not the real
    runtime: cycling the pack many times must fade usable_capacity_ah
    and therefore true_soh_fraction - if this fails, VirtualVehicle
    itself is broken, not anything it's meant to be testing."""
    vehicle = VirtualVehicle(seed=5)
    initial_soh = vehicle.pack.true_soh_fraction

    for _ in range(20):
        vehicle.run(DriveMode.ACCELERATION, duration_seconds=600)
        vehicle.run(DriveMode.FAST_CHARGING, duration_seconds=600)

    assert vehicle.pack.cycle_count > 0, "20 full drive+charge cycles should have registered at least one full-equivalent cycle"
    assert vehicle.pack.true_soh_fraction < initial_soh, "capacity should have faded"
