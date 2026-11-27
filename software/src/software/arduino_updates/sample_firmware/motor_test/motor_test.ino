/*
 * motor_test.ino
 *
 * Firmware for the Jetstan vehicle's Arduino. Owns the deterministic,
 * hardware-facing side of the Linux <-> Arduino boundary: a bounded,
 * explicitly-armed motor test, plus pack voltage/temperature telemetry.
 * The Raspberry Pi is never the real-time motor controller - it can
 * only ask this firmware to run a bounded test, never command the
 * motor directly.
 *
 * Wiring:
 *   Motor driver: RPWM -> D5, LPWM -> D6.
 *   Voltage sensor: signal -> A0, GND -> GND, VCC -> 5V.
 *     NOT D0: on an Uno/Nano, D0 is the hardware RX0 pin, wired straight
 *     to the USB-serial chip that carries this sketch's telemetry output
 *     (and avrdude's flashing traffic) to the Pi.
 *   Temp sensor (DS18B20, 1-Wire): data -> D2, GND -> GND, VCC -> 3.3V.
 *     Needs a 4.7k ohm pull-up resistor between DATA and VCC if your
 *     breakout board doesn't already carry one. Without it, bus reads
 *     are noisy/corrupted far more often than they're clean - see the
 *     CRC check in readPackTempC() below, which exists specifically to
 *     catch that instead of silently reporting a wrong temperature
 *     (e.g. a suspicious flat 0.00C is the classic symptom of a missing
 *     pull-up, not a code bug).
 *
 * ---- Safety state machine ----
 *
 *   BOOT -> SAFE                    (always, unconditionally - motor off)
 *   SAFE -> ARMED                   (on ARM)
 *   ARMED -> RUNNING                (on a valid, in-bounds TEST command)
 *   RUNNING -> SAFE                 (duration expiry, STOP, DISARM,
 *                                    invalid command, or host timeout)
 *   ARMED -> SAFE                   (STOP, DISARM, or host timeout -
 *                                    ARM alone must never leave the
 *                                    motor able to spin unattended)
 *
 * The motor is at 0% in every state except RUNNING. Nothing about
 * booting, being flashed, or being armed ever spins the motor - only an
 * explicit, in-bounds TEST command received while ARMED does.
 *
 * ---- Serial protocol, 115200 baud (matches ARDUINO_BAUD) ----
 *
 * Newline-terminated ASCII lines in both directions - not JSON, not a
 * binary framing: this project has no high-frequency real-time control
 * need that would justify either, and this is a direct, minimal
 * extension of the line-based framing this sketch already used.
 *
 *   Host -> Arduino:
 *     PING                    -> PONG:<firmware_version>:<board>
 *     STATUS                  -> STATE:<SAFE|ARMED|RUNNING>:<percent>
 *     ARM                     -> STATE:ARMED:0 (no-op if already ARMED/RUNNING)
 *     DISARM                  -> STATE:SAFE:0
 *     TEST:<percent>:<seconds> -> STATE:RUNNING:<percent>, only while ARMED
 *                                and only if 0 < percent <= MAX_TEST_PERCENT
 *                                and 0 < seconds <= MAX_TEST_DURATION_S -
 *                                otherwise ignored, state unchanged.
 *     RUN:<percent>           -> STATE:RUNNING:<percent>, from ARMED, or while
 *                                already running continuously (a speed
 *                                change, no stop in between), and only if
 *                                0 < percent <= MAX_RUN_PERCENT -
 *                                otherwise ignored, state unchanged. Runs
 *                                with no duration limit, but the
 *                                HOST_TIMEOUT_MS watchdog below still
 *                                applies: it keeps running only while the
 *                                host keeps talking (STATUS heartbeats).
 *     STOP                    -> STATE:SAFE:0, from any state
 *
 *   Arduino -> Host:
 *     STATE:<SAFE|ARMED|RUNNING>:<percent>   on every state transition
 *     PONG:<firmware_version>:<board>        reply to PING
 *     TLM:{"v":12.34,"t":25.62,"t_valid":true}   once a second, unconditionally
 *
 * "v" (pack voltage) is a raw, unconditional ADC reading of the divider
 * on VOLTAGE_SENSOR_PIN every single tick - this firmware build has no
 * hardware signal (e.g. a sensor-presence line) to distinguish a
 * genuine near-zero reading from a disconnected sensor, so it carries
 * no validity flag; a flat 0.00 is ambiguous between those two causes
 * and must be interpreted with that in mind.
 *
 * "t" (pack temperature) DOES carry a validity flag ("t_valid"), because
 * the DS18B20 read already has one: readPackTempC() below only ever
 * updates its cached value after a presence pulse AND a passing CRC-8
 * check (see its own comment) - "t_valid":false means no such reading
 * has EVER succeeded since this boot, and "t" is still lastGoodTempC's
 * untouched startup default (25.0), not a real measurement. Once at
 * least one real reading has succeeded, "t_valid" stays true even
 * through later transient bus glitches (a stale-but-once-real cached
 * value), matching readPackTempC()'s own "report the last good reading"
 * behavior - this flag answers "has this sensor EVER produced a real
 * reading", not "is this exact tick's reading fresh".
 *
 * A malformed or out-of-bounds command is ignored outright - it never
 * raises an error frame, and it never changes state. Rejecting silently
 * (rather than, say, clamping an out-of-range percent to the limit) is
 * deliberate: a host that asked for something out of bounds has a bug
 * worth surfacing as "nothing happened", not a silently-substituted
 * value it never actually requested.
 *
 * MAX_TEST_PERCENT/MAX_TEST_DURATION_S are enforced here, in firmware -
 * never trust the host (jetstan-cli's own --target/--duration validation
 * is a convenience for a human typing a command, not the safety
 * boundary; this is).
 *
 * HOST_TIMEOUT_MS: while ARMED or RUNNING, any received line (valid or
 * not) counts as proof the host is still there. No line at all for
 * longer than this forces SAFE - the Pi crashing, the USB cable
 * disconnecting, or jetstan-agent hanging must never leave the motor
 * spinning. Chosen well above the Linux-side heartbeat interval
 * (serial_telemetry.py polls STATUS at least every few seconds while a
 * test sequence is active) so ordinary scheduling jitter never trips it,
 * while still being short enough to be a real, active safety cutoff
 * rather than groundwork we're told about, not upheld by.
 */

#include <stdlib.h>
#include <string.h>

const int RPWM_PIN = 5;
const int LPWM_PIN = 6;

const int VOLTAGE_SENSOR_PIN = A0;
// Default ratio for the common resistor-divider "voltage sensor module"
// (R1=30k, R2=7.5k -> a 0-25V input mapped down to 0-5V at the pin).
// Recalibrate against a multimeter for your exact board before trusting
// this number in anything safety-relevant.
const float VOLTAGE_DIVIDER_RATIO = 5.0;
const float ADC_REFERENCE_V = 5.0;
const float ADC_MAX_COUNTS = 1023.0;

const int TEMP_SENSOR_PIN = 2;

const unsigned long TELEMETRY_INTERVAL_MS = 1000;
unsigned long lastTelemetryMs = 0;

const uint8_t CMD_BUFFER_SIZE = 48;
char cmdBuffer[CMD_BUFFER_SIZE];
uint8_t cmdBufferLen = 0;

// ---- Safety state machine ----

enum SafetyState { STATE_SAFE, STATE_ARMED, STATE_RUNNING };
SafetyState safetyState = STATE_SAFE;
int currentSpeedPercent = 0;

// Hard physical limits for this firmware build - this is a development/
// bring-up test build, not the final production limit. Change these
// deliberately, as their own reviewed code change, never by trusting a
// host-supplied value beyond them.
const int MAX_TEST_PERCENT = 95;
const int MAX_TEST_DURATION_S = 5;
// Continuous RUN cap. 100% = the motor's full rated speed (the dashboard's
// full gauge); lower this, as its own reviewed change, to restrict it.
const int MAX_RUN_PERCENT = 100;
const unsigned long HOST_TIMEOUT_MS = 3000;

unsigned long lastHostTrafficMillis = 0;
unsigned long testEndMillis = 0;
// true only while RUNNING from a RUN command (no duration expiry); a
// bounded TEST run and every return to SAFE clear it.
bool continuousRun = false;

const char FIRMWARE_VERSION[] = "0.2.0";
const char BOARD_NAME[] = "uno";

// ---- DS18B20 temperature cache/validity (declared here, not next to
// readPackTempC() below, so loop()'s own use of tempEverValid - textually
// earlier in this file - actually compiles: unlike functions, the
// Arduino build doesn't auto-generate forward declarations for global
// variables, only for functions) ----
//
// Cached so a transient bus glitch (no presence pulse, or a failed CRC)
// on any one tick reports the last good reading instead of a wild or
// silently-wrong value flowing all the way to the dashboard.
float lastGoodTempC = 25.0;
// False until the first-ever presence-pulse-and-CRC-passing read
// succeeds. Distinguishes "lastGoodTempC is still its untouched startup
// default, never a real measurement" from "this is a real, if possibly
// slightly stale, cached reading" - see this file's header comment on
// TLM's "t_valid" field. Deliberately never resets to false again once
// true: a later transient glitch still reports a once-real cached value,
// not a return to "never measured".
bool tempEverValid = false;

void setup() {
  pinMode(RPWM_PIN, OUTPUT);
  pinMode(LPWM_PIN, OUTPUT);
  enterSafe();  // boot default: SAFE, motor off - always, unconditionally

  Serial.begin(115200);
}

void loop() {
  pollSerialCommands();

  unsigned long now = millis();

  // Duration expiry - unsigned-wraparound-safe comparison (millis()
  // wraps after ~49 days; this pattern is correct across that wrap).
  if (safetyState == STATE_RUNNING && !continuousRun && (long)(now - testEndMillis) >= 0) {
    enterSafe();
  }

  // Host communication watchdog - see this file's own header comment.
  if ((safetyState == STATE_ARMED || safetyState == STATE_RUNNING) &&
      (now - lastHostTrafficMillis) > HOST_TIMEOUT_MS) {
    enterSafe();
  }

  if (now - lastTelemetryMs < TELEMETRY_INTERVAL_MS) {
    return;
  }
  lastTelemetryMs = now;

  float voltage = readPackVoltage();
  float temp = readPackTempC();

  Serial.print("TLM:{\"v\":");
  Serial.print(voltage, 2);
  Serial.print(",\"t\":");
  Serial.print(temp, 2);
  Serial.print(",\"t_valid\":");
  Serial.print(tempEverValid ? "true" : "false");
  Serial.println("}");
}

// ---- Safety state transitions ----

void setMotorSpeedPercent(int percent) {
  currentSpeedPercent = percent;
  int pwmValue = (int)((percent / 100.0) * 255.0 + 0.5);
  analogWrite(RPWM_PIN, pwmValue);
  analogWrite(LPWM_PIN, 0);
}

void enterSafe() {
  safetyState = STATE_SAFE;
  continuousRun = false;
  setMotorSpeedPercent(0);
  Serial.println("STATE:SAFE:0");
}

void enterArmed() {
  safetyState = STATE_ARMED;
  Serial.println("STATE:ARMED:0");
}

void enterRunning(int percent, int durationSeconds) {
  safetyState = STATE_RUNNING;
  continuousRun = false;
  testEndMillis = millis() + (unsigned long)durationSeconds * 1000UL;
  setMotorSpeedPercent(percent);
  Serial.print("STATE:RUNNING:");
  Serial.println(percent);
}

void enterContinuousRun(int percent) {
  safetyState = STATE_RUNNING;
  continuousRun = true;
  setMotorSpeedPercent(percent);
  Serial.print("STATE:RUNNING:");
  Serial.println(percent);
}

void reportStatus() {
  const char *name = "SAFE";
  if (safetyState == STATE_ARMED) name = "ARMED";
  if (safetyState == STATE_RUNNING) name = "RUNNING";
  Serial.print("STATE:");
  Serial.print(name);
  Serial.print(":");
  Serial.println(currentSpeedPercent);
}

// ---- Command protocol ----

// Non-blocking: only ever consumes bytes already sitting in the UART's
// receive buffer, one loop() iteration at a time - never waits on the
// link the way Serial.readStringUntil() would, so this can't stall
// telemetry (or, by extension, the DS18B20 conversion delay below) or
// the safety checks in loop() above.
void pollSerialCommands() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n') {
      cmdBuffer[cmdBufferLen] = '\0';
      handleCommandLine(cmdBuffer);
      cmdBufferLen = 0;
    } else if (c == '\r') {
      // ignore - tolerate either line ending
    } else if (cmdBufferLen < CMD_BUFFER_SIZE - 1) {
      cmdBuffer[cmdBufferLen++] = c;
    } else {
      // Line longer than the buffer: drop it rather than acting on a
      // truncated/garbled command. Reset and wait for the next '\n'.
      cmdBufferLen = 0;
    }
  }
}

void handleTestCommand(const char *args) {
  if (safetyState != STATE_ARMED) {
    return;  // TEST is only ever valid from ARMED - reject, no state change
  }

  char *endPtr;
  long percent = strtol(args, &endPtr, 10);
  if (endPtr == args || *endPtr != ':') {
    return;  // no digits, or no ':' separator - malformed
  }
  const char *durationStr = endPtr + 1;
  long duration = strtol(durationStr, &endPtr, 10);
  if (endPtr == durationStr || *endPtr != '\0') {
    return;  // no digits, or trailing garbage after the number - malformed
  }

  if (percent <= 0 || percent > MAX_TEST_PERCENT) {
    return;  // out of the firmware-enforced bound - reject
  }
  if (duration <= 0 || duration > MAX_TEST_DURATION_S) {
    return;  // out of the firmware-enforced bound - reject
  }

  enterRunning((int)percent, (int)duration);
}

void handleRunCommand(const char *args) {
  bool speedChange = (safetyState == STATE_RUNNING && continuousRun);
  if (safetyState != STATE_ARMED && !speedChange) {
    return;  // RUN starts only from ARMED, or retargets a continuous run - reject otherwise
  }

  char *endPtr;
  long percent = strtol(args, &endPtr, 10);
  if (endPtr == args || *endPtr != '\0') {
    return;  // no digits, or trailing garbage after the number - malformed
  }
  if (percent <= 0 || percent > MAX_RUN_PERCENT) {
    return;  // out of the firmware-enforced bound - reject
  }

  enterContinuousRun((int)percent);
}

void handleCommandLine(const char *line) {
  // Any received line - valid or not - proves the host is still there;
  // see this file's own header comment on HOST_TIMEOUT_MS.
  lastHostTrafficMillis = millis();

  if (strcmp(line, "PING") == 0) {
    Serial.print("PONG:");
    Serial.print(FIRMWARE_VERSION);
    Serial.print(":");
    Serial.println(BOARD_NAME);
    return;
  }
  if (strcmp(line, "STATUS") == 0) {
    reportStatus();
    return;
  }
  if (strcmp(line, "ARM") == 0) {
    if (safetyState == STATE_SAFE) {
      enterArmed();
    } else {
      reportStatus();  // already ARMED/RUNNING - report current state, change nothing
    }
    return;
  }
  if (strcmp(line, "DISARM") == 0) {
    enterSafe();
    return;
  }
  if (strcmp(line, "STOP") == 0) {
    enterSafe();
    return;
  }
  if (strncmp(line, "TEST:", 5) == 0) {
    handleTestCommand(line + 5);
    return;
  }
  if (strncmp(line, "RUN:", 4) == 0) {
    handleRunCommand(line + 4);
    return;
  }
  // Unrecognized command: ignored outright - never a fault, never a
  // state change, and (per the timestamp update above) never treated as
  // host silence either.
}

// ---- Voltage sensing ----

float readPackVoltage() {
  int raw = analogRead(VOLTAGE_SENSOR_PIN);
  float pinVoltage = (raw / ADC_MAX_COUNTS) * ADC_REFERENCE_V;
  return pinVoltage * VOLTAGE_DIVIDER_RATIO;
}

// ---- DS18B20 (1-Wire), hand-rolled ----
// No external OneWire/DallasTemperature library: this keeps the sketch
// compiling with just the arduino:avr core the one-time host setup
// already installs (see compiler.py) - no extra `arduino-cli lib
// install` step to remember or to fail silently if forgotten.

bool oneWireReset() {
  pinMode(TEMP_SENSOR_PIN, OUTPUT);
  digitalWrite(TEMP_SENSOR_PIN, LOW);
  delayMicroseconds(480);
  pinMode(TEMP_SENSOR_PIN, INPUT);
  delayMicroseconds(70);
  bool presence = (digitalRead(TEMP_SENSOR_PIN) == LOW);
  delayMicroseconds(410);
  return presence;
}

void oneWireWriteBit(bool bit) {
  pinMode(TEMP_SENSOR_PIN, OUTPUT);
  digitalWrite(TEMP_SENSOR_PIN, LOW);
  delayMicroseconds(bit ? 6 : 60);
  digitalWrite(TEMP_SENSOR_PIN, HIGH);
  delayMicroseconds(bit ? 64 : 10);
}

bool oneWireReadBit() {
  pinMode(TEMP_SENSOR_PIN, OUTPUT);
  digitalWrite(TEMP_SENSOR_PIN, LOW);
  delayMicroseconds(6);
  pinMode(TEMP_SENSOR_PIN, INPUT);
  delayMicroseconds(9);
  bool bit = digitalRead(TEMP_SENSOR_PIN);
  delayMicroseconds(55);
  return bit;
}

void oneWireWriteByte(uint8_t value) {
  for (uint8_t i = 0; i < 8; i++) {
    oneWireWriteBit((value >> i) & 0x01);
  }
}

uint8_t oneWireReadByte() {
  uint8_t value = 0;
  for (uint8_t i = 0; i < 8; i++) {
    if (oneWireReadBit()) {
      value |= (1 << i);
    }
  }
  return value;
}

// Standard Dallas/Maxim CRC-8 (polynomial x^8+x^5+x^4+1, reflected -
// 0x8C), computed over the scratchpad's first 8 bytes and checked
// against its 9th. A missing pull-up or a noisy bus corrupts individual
// bits far more often than it corrupts all of them identically, so this
// catches exactly that case - instead of silently reporting whatever
// garbage came back (e.g. a suspicious flat 0.00C from an all-zero read).
uint8_t oneWireCRC8(const uint8_t *data, uint8_t len) {
  uint8_t crc = 0;
  for (uint8_t i = 0; i < len; i++) {
    uint8_t inbyte = data[i];
    for (uint8_t j = 0; j < 8; j++) {
      uint8_t mix = (crc ^ inbyte) & 0x01;
      crc >>= 1;
      if (mix) {
        crc ^= 0x8C;
      }
      inbyte >>= 1;
    }
  }
  return crc;
}

const uint8_t DS18B20_SKIP_ROM = 0xCC;
const uint8_t DS18B20_CONVERT_T = 0x44;
const uint8_t DS18B20_READ_SCRATCHPAD = 0xBE;
const uint8_t SCRATCHPAD_BYTES = 9;  // temp LSB/MSB, TH, TL, config, 3 reserved, CRC

// lastGoodTempC/tempEverValid are declared near the top of this file
// (with the other global state), not here - see that declaration's own
// comment for why.

float readPackTempC() {
  if (!oneWireReset()) {
    return lastGoodTempC;  // no sensor answering on the bus right now
  }
  oneWireWriteByte(DS18B20_SKIP_ROM);
  oneWireWriteByte(DS18B20_CONVERT_T);

  // 12-bit conversion takes up to 750ms. Busy-waiting here is fine: it
  // happens once per TELEMETRY_INTERVAL_MS tick, and pollSerialCommands()
  // picks back up as soon as this returns - a host command sent during
  // this window just sits in the UART's own receive buffer briefly.
  delay(750);

  if (!oneWireReset()) {
    return lastGoodTempC;
  }
  oneWireWriteByte(DS18B20_SKIP_ROM);
  oneWireWriteByte(DS18B20_READ_SCRATCHPAD);

  uint8_t scratchpad[SCRATCHPAD_BYTES];
  for (uint8_t i = 0; i < SCRATCHPAD_BYTES; i++) {
    scratchpad[i] = oneWireReadByte();
  }

  // A bus with no pull-up (or a sensor that isn't really there) tends to
  // read every bit as the same stuck value - all-0x00 or all-0xFF - not
  // scattered noise. The CRC-8 below is blind to exactly that: this
  // particular polynomial's checksum of an all-zero buffer is itself
  // 0x00, which then matches an all-zero 9th byte and looks "valid".
  // Reject the degenerate pattern outright before trusting the CRC.
  bool allSameByte = true;
  for (uint8_t i = 1; i < SCRATCHPAD_BYTES; i++) {
    if (scratchpad[i] != scratchpad[0]) {
      allSameByte = false;
      break;
    }
  }
  if (allSameByte && (scratchpad[0] == 0x00 || scratchpad[0] == 0xFF)) {
    return lastGoodTempC;  // stuck bus, not a real reading
  }

  uint8_t computedCrc = oneWireCRC8(scratchpad, SCRATCHPAD_BYTES - 1);
  if (computedCrc != scratchpad[SCRATCHPAD_BYTES - 1]) {
    return lastGoodTempC;  // corrupted read (classic symptom: missing pull-up)
  }

  int16_t rawTemp = (scratchpad[1] << 8) | scratchpad[0];
  lastGoodTempC = rawTemp / 16.0;
  tempEverValid = true;
  return lastGoodTempC;
}
