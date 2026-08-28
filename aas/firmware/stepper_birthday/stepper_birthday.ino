/*
 * Happy Birthday, played on a single NEMA17 stepper (the X axis).
 *
 * A stepper sings because the STEP pulse rate IS the tone: pulse the driver
 * at 440 Hz and the rotor's magnetic detents beat the air at 440 Hz. So the
 * whole "synth" is a square wave on the STEP pin at the note's frequency.
 *
 * Uses only the X motor: STEP D2, DIR D3, EN D4, home switch D9 — the same
 * pinout as rail_controller_mega.ino, so it drops onto the same board. The Z
 * driver is never touched; leave it powered down or wired as-is.
 *
 * BEFORE YOU RUN IT — the motor really does turn while playing:
 *   - Set the DRV8825 microstep jumpers to 1/16 or 1/32. Pitch is unchanged
 *     (it follows the pulse rate), but travel per note shrinks 16-32x. At
 *     full step the carriage would walk ~150 mm on the long final note.
 *   - Each note picks its direction to walk back toward where the song
 *     started, so drift stays bounded instead of accumulating.
 *   - It also refuses to drive into the home switch on D9.
 *   - Safest of all: run it with the belt off, or park the carriage mid-rail.
 *   - Volume comes from the frame, not the motor. Bolted to the rail it is
 *     loud; loose on a bench it is quiet.
 *
 * Plays once at power-up. Send any character over serial to play it again.
 */

// ---- pins (match the rail controller's X axis) -----------------------------
#define X_STEP 2
#define X_DIR  3
#define X_EN   4
#define X_HOME_SWITCH 9

#define HOST_BAUD 115200

// ---- musical settings ------------------------------------------------------
#define TEMPO_BPM     112
#define NOTE_GAP_MS   28          // silence between notes so repeats separate
#define SIXTEENTH_MS  (60000UL / TEMPO_BPM / 4)

// Equal-tempered frequencies, Hz. Halve them all to drop the song an octave.
#define G4   392
#define A4   440
#define B4   494
#define C5   523
#define D5   587
#define E5   659
#define F5   698
#define G5   784

// Durations are in sixteenths: 1=sixteenth, 3=dotted eighth, 4=quarter,
// 8=half, 12=dotted half.
struct Note { uint16_t freq; uint8_t len; };

const Note SONG[] = {
  // Hap-py birth- day   to     you
  {G4, 3}, {G4, 1}, {A4, 4}, {G4, 4}, {C5, 4}, {B4, 8},
  // Hap-py birth- day   to     you
  {G4, 3}, {G4, 1}, {A4, 4}, {G4, 4}, {D5, 4}, {C5, 8},
  // Hap-py birth- day   dear   so-      me-      one
  {G4, 3}, {G4, 1}, {G5, 4}, {E5, 4}, {C5, 4}, {B4, 4}, {A4, 8},
  // Hap-py birth- day   to     you
  {F5, 3}, {F5, 1}, {E5, 4}, {C5, 4}, {D5, 4}, {C5, 12},
};
const uint8_t SONG_LEN = sizeof(SONG) / sizeof(SONG[0]);

// ---- square-wave voice on the X motor --------------------------------------
unsigned long halfUs = 0;         // half period; 0 = silent
unsigned long nextToggleUs = 0;
bool     stepLevel = false;
long     netSteps = 0;            // signed distance from where the song started
int8_t   dirSign = 1;

void setNote(uint16_t freq) {
  if (freq == 0) {                // rest: hold position, stay quiet
    halfUs = 0;
    stepLevel = false;
    digitalWrite(X_STEP, LOW);
    return;
  }
  // Walk back toward the starting point so the song doesn't creep down the rail.
  dirSign = (netSteps > 0) ? -1 : 1;
  if (digitalRead(X_HOME_SWITCH) == LOW) dirSign = 1;   // on the switch: only go away
  digitalWrite(X_DIR, dirSign > 0 ? HIGH : LOW);
  delayMicroseconds(2);           // DRV8825 DIR setup time

  halfUs = 500000UL / freq;
  stepLevel = false;
  digitalWrite(X_STEP, LOW);
  nextToggleUs = micros() + halfUs;
}

void serviceVoice() {
  if (halfUs == 0) return;
  unsigned long now = micros();
  if ((long)(now - nextToggleUs) < 0) return;

  stepLevel = !stepLevel;
  digitalWrite(X_STEP, stepLevel);
  if (stepLevel) netSteps += dirSign;    // driver steps on the rising edge

  nextToggleUs += halfUs;
  // If something stalled us for longer than a half period, resync rather than
  // spitting out a burst of catch-up edges (which would sound like a click).
  if ((long)(now - nextToggleUs) > 0) nextToggleUs = now + halfUs;
}

// ---- playback --------------------------------------------------------------
void playNote(uint16_t freq, uint8_t sixteenths) {
  unsigned long dur = (unsigned long)sixteenths * SIXTEENTH_MS;
  unsigned long sound = (dur > NOTE_GAP_MS) ? dur - NOTE_GAP_MS : dur;

  setNote(freq);
  unsigned long t0 = millis();
  while (millis() - t0 < sound) serviceVoice();

  setNote(0);                     // short gap so repeated notes separate
  delay(dur - sound);
}

void playSong() {
  digitalWrite(X_EN, LOW);        // DRV8825: LOW = coils energized
  netSteps = 0;

  for (uint8_t i = 0; i < SONG_LEN; i++) playNote(SONG[i].freq, SONG[i].len);

  setNote(0);
  digitalWrite(X_EN, HIGH);

  Serial.print(F("done. net drift: "));
  Serial.print(netSteps);
  Serial.println(F(" microsteps"));
}

void setup() {
  Serial.begin(HOST_BAUD);
  pinMode(X_HOME_SWITCH, INPUT_PULLUP);
  pinMode(X_STEP, OUTPUT);
  pinMode(X_DIR, OUTPUT);
  pinMode(X_EN, OUTPUT);
  digitalWrite(X_STEP, LOW);
  digitalWrite(X_EN, HIGH);       // coils off until we play

  Serial.println(F("Happy Birthday on NEMA17 (X axis). Send any character to replay."));
  delay(500);                     // let the driver settle after reset
  playSong();
}

void loop() {
  if (Serial.available()) {
    while (Serial.available()) Serial.read();
    playSong();
  }
}
