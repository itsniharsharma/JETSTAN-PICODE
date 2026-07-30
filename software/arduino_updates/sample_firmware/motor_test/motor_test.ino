/*
 * motor_test.ino
 *
 * Firmware for the Jetstan vehicle's Arduino. Drives a motor driver's
 * RPWM/LPWM inputs (5 and 6), remotely adjustable from the Pi dashboard,
 * and reports the vehicle's real pack voltage and pack temperature over
 * serial once a second - all over the same USB-serial link already used
 * for OTA flashing.
 *
 * Wiring:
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
 * Serial protocol, 115200 baud (matches ARDUINO_BAUD), newline-terminated
 * lines in both directions:
 *   Arduino -> Pi (once a second): TLM:{"v":12.34,"t":25.62}
 *     Read by software/sensors/serial_telemetry.py.
 *   Pi -> Arduino (whenever the dashboard's speed slider changes):
 *     CMD:{"speed":42}   (0-100, motor duty cycle percent)
 *     Written by software/sensors/serial_telemetry.py, on behalf of
 *     software/test/server.py's POST /motor/speed endpoint.
 */

#include <stdlib.h>
#include <string.h>

const int RPWM_PIN = 5;
const int LPWM_PIN = 6;

// Duty cycle as a percent (0-100), scaled to analogWrite()'s 0-255 range.
// 20% is the original fixed startup value this sketch always drove
// before remote speed control existed - kept as the boot default so a
// board with no Pi/dashboard attached yet still behaves the same way.
int currentSpeedPercent = 20;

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
const char CMD_PREFIX[] = "CMD:";

void setup() {
  pinMode(RPWM_PIN, OUTPUT);
  pinMode(LPWM_PIN, OUTPUT);
  setMotorSpeedPercent(currentSpeedPercent);

  Serial.begin(115200);
}

void loop() {
  pollSerialCommands();

  unsigned long now = millis();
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
  Serial.println("}");
}

// ---- Motor speed control ----

void setMotorSpeedPercent(int percent) {
  currentSpeedPercent = percent;
  int pwmValue = (int)((percent / 100.0) * 255.0 + 0.5);
  analogWrite(RPWM_PIN, pwmValue);
  analogWrite(LPWM_PIN, 0);
}

// Non-blocking: only ever consumes bytes already sitting in the UART's
// receive buffer, one loop() iteration at a time - never waits on the
// link the way Serial.readStringUntil() would, so this can't stall
// telemetry (or, by extension, the DS18B20 conversion delay below).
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

void handleCommandLine(const char *line) {
  if (strncmp(line, CMD_PREFIX, strlen(CMD_PREFIX)) != 0) {
    return;  // not a command frame - ignore
  }
  int speed = extractSpeedPercent(line + strlen(CMD_PREFIX));
  if (speed < 0 || speed > 100) {
    return;  // unparsable or out of range - ignore, keep current speed
  }
  setMotorSpeedPercent(speed);
}

int extractSpeedPercent(const char *payload) {
  const char *key = "\"speed\":";
  const char *pos = strstr(payload, key);
  if (pos == nullptr) {
    return -1;
  }
  return atoi(pos + strlen(key));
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

// Cached so a transient bus glitch (no presence pulse, or a failed CRC)
// on any one tick reports the last good reading instead of a wild or
// silently-wrong value flowing all the way to the dashboard.
float lastGoodTempC = 25.0;

float readPackTempC() {
  if (!oneWireReset()) {
    return lastGoodTempC;  // no sensor answering on the bus right now
  }
  oneWireWriteByte(DS18B20_SKIP_ROM);
  oneWireWriteByte(DS18B20_CONVERT_T);

  // 12-bit conversion takes up to 750ms. Busy-waiting here is fine: it
  // happens once per TELEMETRY_INTERVAL_MS tick, and pollSerialCommands()
  // picks back up as soon as this returns - a motor command sent during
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
  return lastGoodTempC;
}
