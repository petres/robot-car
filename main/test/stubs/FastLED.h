#pragma once
#include "Arduino.h"
struct CRGB {
  enum Code : uint32_t { Black = 0, Red = 0xFF0000, Green = 0x008000, Blue = 0x0000FF, Violet = 0xEE82EE };
  uint32_t value;
  CRGB(uint32_t v = 0) : value(v) {}
};
template <uint8_t PIN> class NEOPIXEL {};
namespace fake { extern uint32_t ledColour; extern uint8_t ledLevel; }
struct FakeFastLED {
  CRGB *leds = nullptr;
  template <template <uint8_t> class T, uint8_t PIN> void addLeds(CRGB *l, int) { leds = l; }
  void setBrightness(uint8_t b) { fake::ledLevel = b; }
  void show() { fake::ledColour = leds[0].value; }
};
extern FakeFastLED FastLED;
