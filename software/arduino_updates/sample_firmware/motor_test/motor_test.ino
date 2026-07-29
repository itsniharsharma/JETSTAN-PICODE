/*
 * motor_test.ino
 *
 * Minimal validation firmware for the jetstan-deploy -> Raspberry Pi ->
 * Arduino OTA flashing pipeline. It does nothing except drive a motor
 * driver's RPWM/LPWM inputs at a fixed ~20% duty cycle from boot -
 * no serial commands, no telemetry. If the motor is turning slowly and
 * steadily after a flash, the pipeline worked end-to-end.
 */

const int RPWM_PIN = 5;
const int LPWM_PIN = 6;

// 20% of the 8-bit analogWrite() range (0-255), rounded to the nearest int.
const int DUTY_CYCLE_20_PERCENT = 51;

void setup() {
  pinMode(RPWM_PIN, OUTPUT);
  pinMode(LPWM_PIN, OUTPUT);

  analogWrite(RPWM_PIN, DUTY_CYCLE_20_PERCENT);
  analogWrite(LPWM_PIN, 0);
}

void loop() {
  // Nothing to do: the PWM output configured in setup() holds on its own.
}
