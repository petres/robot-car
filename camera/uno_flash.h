// Flashing the UNO through this board (the UNO's serial line), without USB:
//
// 1. POST /uno-flash with the OTA token: the relay stops, the serial line switches to the
//    bootloader's 115200 baud and the board keeps sending the bootloader single CRC_EOP bytes (see sync()).
// 2. Press the reset button on the UNO's shield within WAIT_RESET_MS: the bootloader starts,
//    answers the sync and is kept awake from then on (state "ready").
// 3. avrdude -c arduino -P net:<ip>:102 ...: the board passes the data through both ways.
//    At the end avrdude restarts the UNO into the new firmware; the serial line goes back to
//    9600 baud and driving works again.
// GET /uno-flash shows the state. main/bin/flash-wifi.sh does all of it.
// The shield switch must be on "cam" (as for driving).
#ifndef UNO_FLASH_H
#define UNO_FLASH_H

#include <Arduino.h>

namespace unoflash {

const uint16_t PORT = 102;
const unsigned long WAIT_RESET_MS = 60000;   // for the reset button
const unsigned long WAIT_CLIENT_MS = 60000;  // for avrdude, once the bootloader answered
const unsigned long IDLE_MS = 15000;         // no data while flashing: give up

void begin();              // setup(): opens the flash port
bool arm();                // HTTP task: start a session; false if one is running
bool requested();          // relay: stop relaying, a session wants the serial line
void run(void (*led)(bool on));  // loop(): runs a requested session to its end
const char *state();       // idle, waiting (press reset), ready, flashing, done, timeout, lost
void describe(char *buffer, size_t size);  // JSON: state and the bytes seen (diagnostics)

}  // namespace unoflash

#endif
