/*
 * AAS v2 — Arduino Mega 2560 rail controller (two-axis, final hardware)
 *
 * Axes:
 *   X (belt, NEMA17 #1):  travels the carriage between node docks.
 *   Z (lead screw, NEMA17 #2): plunges/retracts the 7-in-1 soil probe.
 *
 * The BOM has exactly TWO limit switches, so:
 *   - X homes to one switch at the zero end; NODE positions are CALIBRATED
 *     absolute step counts (NODE_POS_STEPS below — measure once, hardcode).
 *   - Z homes to a TOP switch; the plunge is a fixed step count downward.
 *   If you later see docking drift from belt slack, add per-node switches
 *   and stop on-switch instead — the Pi side needs no change.
 *
 * Visit cycle (soil is read BY THE PI over RS485-USB, not by this Arduino):
 *   #GOTO:i -> raise Z if needed -> X to NODE_POS_STEPS[i] -> Z plunge
 *           -> state "sampling" + send one air/lux frame
 *           -> Pi reads soil, then sends #RAISE -> Z up to top switch
 *           -> state "docked". #HOME raises Z first, then homes X.
 *
 * Commands in:  #HOME  #GOTO:<idx>  #RAISE  #STOP  #SENSE:<idx>
 *               (newline-terminated)
 *   #SENSE:<idx> is read-only — one air/lux frame, no motion, any state. It
 *   exists so air/light still reach the dashboard when the rail cannot run.
 * Frames out:   $<json>*HH\n  (XOR checksum; two shapes: rail status, sensor)
 *
 * Wiring:
 *   X driver (DRV8825): STEP D2, DIR D3, ENABLE D4 (LOW = enabled)
 *   Z driver (DRV8825): STEP D5, DIR D6, ENABLE D7
 *   X home switch: D9   |   Z top switch: D10   (NO switches to GND, pull-ups)
 *   SHT31 + BH1750: I2C — ON THE MEGA THIS IS PIN 20 (SDA) / PIN 21 (SCL).
 *     NOT A4/A5 (that's the Uno). Both are 3.3V parts: power from the
 *     Mega's 3.3V pin, never 12V.
 *   100uF electrolytic across each driver's VMOT/GND, heatsinks fitted.
 *
 * Libraries: AccelStepper, Adafruit SHT31, BH1750, ArduinoJson (v6).
 *
 * CALIBRATE before trusting motion:
 *   NODE_POS_STEPS  — jog to each dock, record positions after homing.
 *   Z_PLUNGE_STEPS  — steps from top switch to "probe seated in soil".
 *   X_MAX_STEPS     — generous ceiling; exceeding it without reaching the
 *                     target faults out (runaway/jam guard).
 */

#include <AccelStepper.h>
#include <Wire.h>
#include <Adafruit_SHT31.h>
#include <BH1750.h>
#include <ArduinoJson.h>

// ---- pins ------------------------------------------------------------------
#define X_STEP 2
#define X_DIR  3
#define X_EN   4
#define Z_STEP 5
#define Z_DIR  6            
#define Z_EN   7
#define X_HOME_SWITCH 9
#define Z_TOP_SWITCH  10

// ---- motion calibration (MEASURE THESE ON YOUR RAIL) -----------------------
#define NODE_COUNT 2
const long NODE_POS_STEPS[NODE_COUNT] = {4000L, 12000L};  // CALIBRATE
#define X_MAX_STEPS        20000L    // CALIBRATE: > rail length in steps
#define Z_PLUNGE_STEPS     3000L     // CALIBRATE: top switch -> probe seated
#define Z_MAX_HOME_STEPS   6000L     // fault guard while raising to switch
#define X_SPEED            800.0
#define X_ACCEL            400.0
#define Z_SPEED            500.0
#define Z_ACCEL            300.0
#define HOMING_SPEED       300.0
#define SETTLE_MS          400       // vibration settle before sampling frame
#define LIMIT_DEBOUNCE_MS  20
#define HOST_BAUD          115200

// ---- devices ------------------------------------------------------------------
AccelStepper xAxis(AccelStepper::DRIVER, X_STEP, X_DIR);
AccelStepper zAxis(AccelStepper::DRIVER, Z_STEP, Z_DIR);
Adafruit_SHT31 sht31;
BH1750 luxMeter;

bool shtOk = false, luxOk = false;
uint32_t seqNum = 0;

// ---- state machine ----------------------------------------------------------------
enum RailState { ST_BOOT, ST_HOMING_Z, ST_HOMING_X, ST_IDLE, ST_RAISE_FIRST,
                 ST_MOVING, ST_PLUNGING, ST_SAMPLING, ST_RAISING, ST_DOCKED,
                 ST_FAULT };
RailState state = ST_BOOT;
int8_t targetNode = -1;
unsigned long stateSince = 0;
bool airFrameSent = false;

// ---- helpers ----------------------------------------------------------------------
bool switchPressed(uint8_t pin) {
  if (digitalRead(pin) != LOW) return false;
  delay(LIMIT_DEBOUNCE_MS);
  return digitalRead(pin) == LOW;
}

void sendFrame(JsonDocument &doc) {
  char buf[384];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  uint8_t cksum = 0;
  for (size_t i = 0; i < n; i++) cksum ^= (uint8_t)buf[i];
  Serial.print('$');
  Serial.print(buf);
  Serial.print('*');
  if (cksum < 0x10) Serial.print('0');
  Serial.println(cksum, HEX);
}

void sendRailStatus(const char *stateName, const char *detail = nullptr) {
  StaticJsonDocument<192> doc;
  doc["type"] = "rail";
  doc["state"] = stateName;
  if (targetNode >= 0) doc["node_idx"] = targetNode;
  else doc["node_idx"] = nullptr;
  if (detail) doc["detail"] = detail;
  sendFrame(doc);
}

// idx is passed in rather than read from targetNode so #SENSE can report for a
// node the carriage is not at (and is not moving to) without disturbing motion
// state. The plunged-at-a-dock caller passes targetNode as before.
void sendAirFrame(int idx) {
  StaticJsonDocument<256> doc;
  doc["type"] = "sensor";
  doc["node_idx"] = idx;
  doc["seq"] = seqNum++;
  JsonArray err = doc.createNestedArray("err");

  if (shtOk) {
    float t = sht31.readTemperature(), h = sht31.readHumidity();
    if (!isnan(t) && !isnan(h)) {
      JsonObject a = doc.createNestedObject("air");
      a["temp"] = t; a["rh"] = h;
    } else err.add("sht31");
  } else err.add("sht31_init");

  if (luxOk) {
    float lx = luxMeter.readLightLevel();
    if (lx >= 0) doc["lux"] = lx; else err.add("bh1750");
  } else err.add("bh1750_init");

  sendFrame(doc);
}

void enterFault(const char *why) {
  state = ST_FAULT;
  xAxis.stop(); zAxis.stop();
  xAxis.disableOutputs(); zAxis.disableOutputs();
  sendRailStatus("fault", why);
}
                             
void enterState(RailState s) {
  state = s;
  stateSince = millis();
}

bool zIsUp()   { return switchPressed(Z_TOP_SWITCH); }

void startRaise(RailState nextAfter) {
  // Raise Z toward the top switch; nextAfter continues the sequence.
  zAxis.enableOutputs();
  // On the homing path only, clear a position latched by an earlier fault. The
  // ST_HOMING_Z guard compares currentPosition() against Z_MAX_HOME_STEPS, so a
  // stale value trips it on the first loop pass and every #HOME retry faults
  // instantly without moving. setCurrentPosition() also zeroes speed, so it has
  // to come before setSpeed(). ST_RAISING is left alone: it legitimately starts
  // from a plunged position that the guard needs to see.
  if (nextAfter == ST_HOMING_X) zAxis.setCurrentPosition(0);
  zAxis.setSpeed(-HOMING_SPEED);        // negative = up (flip DIR if wrong)
  enterState(nextAfter == ST_HOMING_X ? ST_HOMING_Z : ST_RAISING);
}

// ---- command parsing -----------------------------------------------------------------
void handleCommand(const String &line) {
  if (line == "#HOME") {
    targetNode = -1;
    if (zIsUp()) {
      xAxis.enableOutputs();
      xAxis.setCurrentPosition(0);      // same fault-latch guard as Z, vs X_MAX_STEPS
      xAxis.setSpeed(-HOMING_SPEED);
      enterState(ST_HOMING_X);
    } else {
      startRaise(ST_HOMING_X);          // raise probe FIRST, always
    }
    sendRailStatus("homing");

  } else if (line.startsWith("#GOTO:")) {
    if (state != ST_IDLE && state != ST_DOCKED) {
      sendRailStatus(state == ST_FAULT ? "fault" : "moving",
                     "busy: not idle/docked");
      return;
    }
    int idx = line.substring(6).toInt();
    if (idx < 0 || idx >= NODE_COUNT) {
      sendRailStatus("idle", "unknown node index");
      return;
    }
    targetNode = idx;
    airFrameSent = false;
    if (zIsUp()) {
      xAxis.enableOutputs();
      xAxis.moveTo(NODE_POS_STEPS[idx]);
      enterState(ST_MOVING);
    } else {
      enterState(ST_RAISE_FIRST);       // retract before any X travel
      zAxis.enableOutputs();
      zAxis.setSpeed(-HOMING_SPEED);
    }
    sendRailStatus("moving");

  } else if (line == "#RAISE") {
    if (state == ST_SAMPLING || state == ST_PLUNGING) {
      zAxis.enableOutputs();
      zAxis.setSpeed(-HOMING_SPEED);
      enterState(ST_RAISING);
    } else {
      sendRailStatus("idle", "raise ignored: probe not down");
    }

  } else if (line.startsWith("#SENSE:")) {
    // Read-only: one air/lux frame for <idx>, from ANY state, with no motion
    // and no state change. The SHT31 and BH1750 ride on the carriage but do
    // not need it to move to be read, so this is what puts air temperature,
    // humidity and light on the dashboard while the rail is parked (dead
    // limit switches, or a bench demo). Safe to call mid-motion: it touches
    // no stepper, no target, and not airFrameSent.
    String arg = line.substring(7);
    if (arg.length() == 0 || !isDigit(arg[0])) return;
    int idx = arg.toInt();
    if (idx >= 0 && idx < NODE_COUNT) sendAirFrame(idx);

  } else if (line == "#STOP") {
    xAxis.stop(); zAxis.stop();
    xAxis.disableOutputs(); zAxis.disableOutputs();
    targetNode = -1;
    enterState(ST_IDLE);
    sendRailStatus("idle", "stopped by command");
  }
}

void pollSerialCommands() {
  static String buf;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      buf.trim();
      if (buf.length() > 0) handleCommand(buf);
      buf = "";
    } else if (buf.length() < 32) {
      buf += c;
    }
  }
}

// ---- setup / loop ---------------------------------------------------------------------
void setup() {
  pinMode(X_HOME_SWITCH, INPUT_PULLUP);
  pinMode(Z_TOP_SWITCH, INPUT_PULLUP);

  Serial.begin(HOST_BAUD);
  Wire.begin();
  shtOk = sht31.begin(0x44);
  luxOk = luxMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE);

  xAxis.setMaxSpeed(X_SPEED);  xAxis.setAcceleration(X_ACCEL);
  zAxis.setMaxSpeed(Z_SPEED);  zAxis.setAcceleration(Z_ACCEL);
  xAxis.setEnablePin(X_EN);    xAxis.setPinsInverted(false, false, true);
  // Z direction inverted 2026-08-07: the rail drove DOWN on the homing raise.
  // Inverting here mirrors both the raise and the plunge together, so
  // Z_PLUNGE_STEPS keeps its sign. If Z ever raises when it should plunge,
  // this first argument is the one to put back to false.
  zAxis.setEnablePin(Z_EN);    zAxis.setPinsInverted(true, false, true);
  xAxis.disableOutputs();      zAxis.disableOutputs();

  enterState(ST_IDLE);
  sendRailStatus("idle", "boot complete, send #HOME");
}

void loop() {
  pollSerialCommands();

  switch (state) {
    case ST_HOMING_Z:                    // raising Z on the way to homing X
    case ST_RAISE_FIRST:                 // raising Z on the way to a GOTO
      if (zIsUp()) {
        zAxis.stop();
        zAxis.setCurrentPosition(0);
        zAxis.disableOutputs();
        if (state == ST_HOMING_Z) {
          xAxis.enableOutputs();
          xAxis.setCurrentPosition(0);
          xAxis.setSpeed(-HOMING_SPEED);
          enterState(ST_HOMING_X);
        } else {
          xAxis.enableOutputs();
          xAxis.moveTo(NODE_POS_STEPS[targetNode]);
          enterState(ST_MOVING);
        }
      } else if (abs(zAxis.currentPosition()) > Z_MAX_HOME_STEPS) {
        enterFault("Z top switch not found");
      } else {
        zAxis.runSpeed();
      }
      break;

    case ST_HOMING_X:
      if (switchPressed(X_HOME_SWITCH)) {
        xAxis.stop();
        xAxis.setCurrentPosition(0);
        xAxis.disableOutputs();
        targetNode = -1;
        enterState(ST_IDLE);
        sendRailStatus("idle", "homed");
      } else if (abs(xAxis.currentPosition()) > X_MAX_STEPS) {
        enterFault("X home switch not found");
      } else {
        xAxis.runSpeed();
      }
      break;

    case ST_MOVING:
      if (xAxis.distanceToGo() == 0) {
        xAxis.disableOutputs();
        zAxis.enableOutputs();
        zAxis.setCurrentPosition(0);
        zAxis.moveTo(Z_PLUNGE_STEPS);    // positive = down (flip DIR if wrong)
        enterState(ST_PLUNGING);
      } else if (abs(xAxis.currentPosition()) > X_MAX_STEPS) {
        enterFault("X travel exceeded limit");
      } else {
        xAxis.run();
      }
      break;

    case ST_PLUNGING:
      if (zAxis.distanceToGo() == 0) {
        zAxis.disableOutputs();
        enterState(ST_SAMPLING);
        sendRailStatus("sampling");      // Pi reads soil now, then #RAISE
      } else {
        zAxis.run();
      }
      break;

    case ST_SAMPLING:
      if (!airFrameSent && millis() - stateSince >= SETTLE_MS) {
        sendAirFrame(targetNode);
        airFrameSent = true;
      }
      break;                              // waits for #RAISE

    case ST_RAISING:
      if (zIsUp()) {
        zAxis.stop();
        zAxis.setCurrentPosition(0);
        zAxis.disableOutputs();
        enterState(ST_DOCKED);
        sendRailStatus("docked");
      } else if (abs(zAxis.currentPosition()) > Z_MAX_HOME_STEPS + Z_PLUNGE_STEPS) {
        enterFault("Z top switch not found while raising");
      } else {
        zAxis.runSpeed();
      }
      break;

    case ST_IDLE:
    case ST_DOCKED:
    case ST_BOOT:
    case ST_FAULT:
    default:
      break;
  }
}
