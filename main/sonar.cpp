#include "sonar.h"

#define PIN_TRIG 13
#define PIN_ECHO 12  // PB4, pin change interrupt PCINT4

namespace sonar {

const unsigned long PING_MS = 60;         // the sensor's own advice: 60 ms between pings (no late echoes)
const unsigned long START_US = 10000;     // the echo pulse starts within ~0.5 ms; none after 10 ms: no sensor
const unsigned long RANGE_US = 25000;     // pulse longer than this (> ~4.3 m): nothing within range
const uint8_t MISSES_NO_SENSOR = 5;       // pings without any echo pulse in a row: say "no sensor"
const float US_PER_CM = 58.0;             // there and back at 343 m/s

static volatile unsigned long riseUs = 0, fallUs = 0;
static volatile bool rose = false, fell = false;

static unsigned long pingedUs = 0, pingedMs = 0;
static bool waiting = false;
static uint8_t misses = MISSES_NO_SENSOR;  // "no sensor" until the first echo
static int history[3] = {0, 0, 0};          // newest first
static uint16_t count = 0;

ISR(PCINT0_vect) {
  unsigned long now = micros();
  if (PINB & _BV(PB4)) {
    riseUs = now;
    rose = true;
  } else if (rose) {
    fallUs = now;
    fell = true;
  }
}

void init() {
  pinMode(PIN_TRIG, OUTPUT);
  digitalWrite(PIN_TRIG, LOW);
  pinMode(PIN_ECHO, INPUT);
  PCMSK0 |= _BV(PCINT4);
  PCICR |= _BV(PCIE0);
}

static void finish(int value) {
  history[2] = history[1];
  history[1] = history[0];
  history[0] = value;
  count++;
  waiting = false;
}

void update() {
  if (waiting) {
    unsigned long now = micros();
    noInterrupts();
    bool r = rose, f = fell;
    unsigned long rise = riseUs, fall = fallUs;
    interrupts();
    if (f) {
      misses = 0;
      unsigned long width = fall - rise;
      finish(width > RANGE_US ? 0 : max(1, (int)(width / US_PER_CM + 0.5)));
    } else if (r && now - rise > RANGE_US) {
      misses = 0;
      finish(0);  // still high: nothing came back; the next ping waits until the pulse has ended
    } else if (!r && now - pingedUs > START_US) {
      if (misses < MISSES_NO_SENSOR) {
        misses++;
      }
      finish(misses >= MISSES_NO_SENSOR ? -1 : 0);
    }
    return;
  }
  if (millis() - pingedMs < PING_MS || (PINB & _BV(PB4))) {  // (the echo of a far ping can still be high)
    return;
  }
  noInterrupts();
  rose = fell = false;
  interrupts();
  digitalWrite(PIN_TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(PIN_TRIG, LOW);
  pingedUs = micros();
  pingedMs = millis();
  waiting = true;
}

int cm() { return misses >= MISSES_NO_SENSOR ? -1 : history[0]; }

uint8_t closer(int limit) {
  uint8_t n = 0;
  while (n < 3 && history[n] > 0 && history[n] < limit) {
    n++;
  }
  return n;
}

uint16_t readings() { return count; }

}  // namespace sonar
