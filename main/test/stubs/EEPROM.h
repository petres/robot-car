#pragma once
#include "Arduino.h"
namespace fake { extern uint8_t eeprom[1024]; }
struct FakeEEPROM {
  uint8_t read(int a) { return fake::eeprom[a]; }
  void update(int a, uint8_t v) { fake::eeprom[a] = v; }
};
extern FakeEEPROM EEPROM;
