#include "uno_flash.h"

#include <WiFi.h>

namespace unoflash {

// STK500 v1 (the UNO's Optiboot bootloader)
const uint8_t CRC_EOP = 0x20, STK_INSYNC = 0x14, STK_OK = 0x10;
// Optiboot asks for 115200 but a 16 MHz UNO makes 117647 (U2X, 16 MHz / 8 / 17): +2.1 %, enough for
// the odd broken byte while reading the flash back. Match it exactly.
const unsigned long RELAY_BAUD = 9600, BOOTLOADER_BAUD = 117647;

enum State : uint8_t { IDLE, WAITING, READY, FLASHING, DONE, TIMEOUT, LOST };
static const char *NAMES[] = {"idle", "waiting", "ready", "flashing", "done", "timeout", "lost"};

static volatile State current = IDLE;
static volatile bool armed = false;
static WiFiServer server(PORT);

// diagnostics for GET /uno-flash: first bytes in each direction while flashing, last sync answer
struct Trace {
  uint8_t bytes[48];
  uint8_t count;
  uint32_t total;
};
static Trace fromUno, fromClient, syncAnswer;
static uint32_t syncs = 0, syncsOk = 0;

static void record(Trace &t, const uint8_t *data, int n) {
  for (int i = 0; i < n && t.count < sizeof t.bytes; i++) {
    t.bytes[t.count++] = data[i];
  }
  t.total += n;
}

static void hex(char *&p, const char *end, const char *name, const Trace &t) {
  p += snprintf(p, end - p, ",\"%s\":{\"total\":%u,\"first\":\"", name, (unsigned)t.total);
  for (uint8_t i = 0; i < t.count && end - p > 4; i++) {
    p += snprintf(p, end - p, "%02x", t.bytes[i]);
  }
  p += snprintf(p, end - p, "\"}");
}

void begin() { server.begin(); }

bool arm() {
  if (armed) {
    return false;
  }
  current = WAITING;
  fromUno = fromClient = syncAnswer = Trace();
  syncs = syncsOk = 0;
  armed = true;
  return true;
}

bool requested() { return armed; }

const char *state() { return NAMES[current]; }

void describe(char *buffer, size_t size) {
  char *p = buffer, *end = buffer + size;
  p += snprintf(p, end - p, "{\"state\":\"%s\",\"syncs\":%u,\"syncs_ok\":%u", state(), (unsigned)syncs, (unsigned)syncsOk);
  hex(p, end, "sync_answer", syncAnswer);
  hex(p, end, "from_uno", fromUno);
  hex(p, end, "from_client", fromClient);
  snprintf(p, end - p, "}\n");
}

static void drain() {
  while (Serial2.available()) {
    Serial2.read();
  }
}

// INSYNC OK answers arriving within ms
static int answers(unsigned long ms) {
  unsigned long start = millis();
  int count = 0, previous = -1;
  while (millis() - start < ms) {
    if (Serial2.available()) {
      uint8_t c = Serial2.read();
      record(syncAnswer, &c, 1);
      if (previous == STK_INSYNC && c == STK_OK) {
        count++;
      }
      previous = c;
    }
  }
  return count;
}

// Optiboot quits (back to the firmware) when a command is not followed by CRC_EOP. After a reset it
// may hold a stale byte of a GET_SYNC ("0 ") sent while it was flashing its LED, so a GET_SYNC can
// kill it. A lone CRC_EOP cannot: Optiboot takes it as an (unknown) command or as the end of one,
// and answers INSYNC OK to every complete pair. An answer to one byte therefore means it waits for a
// command again: the state avrdude needs. True if the bootloader answered.
static bool sync() {
  syncs++;
  syncAnswer = Trace();
  drain();
  for (int i = 0; i < 2; i++) {
    Serial2.write(CRC_EOP);
    if (answers(10) > 0) {
      syncsOk++;
      return true;
    }
  }
  return false;
}

// waits for the reset button: sync every ~50 ms (Optiboot listens for about 1 s after a reset)
static bool catchBootloader(void (*led)(bool)) {
  unsigned long start = millis();
  while (millis() - start < WAIT_RESET_MS) {
    led((millis() / 250) % 2);
    if (sync()) {
      delay(30);  // stale bytes from the LED flash time are answered by now
      if (sync()) {  // leaves it waiting for a command
        return true;
      }
    }
    delay(20);
  }
  return false;
}

// passes data between avrdude and the bootloader until avrdude leaves
static void bridge(WiFiClient &client, void (*led)(bool)) {
  current = FLASHING;
  led(true);
  client.setNoDelay(true);
  // avrdude waits ~0.5 s after connecting (it toggles DTR, which a network port does not have)
  // before it sends anything: keep the bootloader awake until its first byte arrives
  unsigned long lastSync = 0, connected = millis();
  while (client.connected() && !client.available() && millis() - connected < IDLE_MS) {
    if (millis() - lastSync > 200) {
      lastSync = millis();
      sync();  // waits for the answer, so none is left in flight below
    }
    delay(2);
  }
  drain();
  uint8_t buffer[256];
  unsigned long last = millis();
  while (client.connected() && millis() - last < IDLE_MS) {
    int n = client.available();
    if (n > 0) {
      n = client.read(buffer, min(n, (int)sizeof buffer));
      if (n > 0) {
        record(fromClient, buffer, n);
        Serial2.write(buffer, n);
        last = millis();
      }
    }
    n = Serial2.available();
    if (n > 0) {
      n = Serial2.readBytes(buffer, min(n, (int)sizeof buffer));
      record(fromUno, buffer, n);
      client.write(buffer, n);
      last = millis();
    }
    if (n <= 0) {
      delay(1);
    }
  }
  client.stop();
  current = DONE;
}

// keeps the bootloader awake (each valid command restarts its 1 s timeout) until avrdude connects
static void serve(void (*led)(bool)) {
  current = READY;
  unsigned long start = millis(), lastSync = millis();
  uint8_t failed = 0;
  while (millis() - start < WAIT_CLIENT_MS) {
    led((millis() / 100) % 2);
    WiFiClient client = server.available();
    if (client) {
      bridge(client, led);
      return;
    }
    if (millis() - lastSync > 200) {
      lastSync = millis();
      failed = sync() ? 0 : failed + 1;
      if (failed >= 3) {
        current = LOST;  // the bootloader went back to the firmware
        return;
      }
    }
    delay(5);
  }
  current = TIMEOUT;
}

void run(void (*led)(bool)) {
  if (!armed) {
    WiFiClient stray = server.available();  // no session: nobody gets through to the UNO
    if (stray) {
      stray.stop();
    }
    return;
  }
  Serial.println("[UNO flash: press the reset button on the shield]");
  Serial2.print("{\"N\":100}");  // stop the car
  Serial2.flush();
  delay(50);
  Serial2.updateBaudRate(BOOTLOADER_BAUD);
  drain();
  if (catchBootloader(led)) {
    Serial.println("[UNO flash: bootloader answered, waiting for avrdude]");
    serve(led);
  } else {
    current = TIMEOUT;
  }
  Serial2.flush();
  delay(50);
  Serial2.updateBaudRate(RELAY_BAUD);
  drain();
  Serial.printf("[UNO flash: %s]\n", state());
  led(false);
  armed = false;
}

}  // namespace unoflash
