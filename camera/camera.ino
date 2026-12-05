/*
 * Camera module of the ELEGOO Smart Robot Car V4.0 (based on ELEGOO's 2020 firmware):
 * - camera web server (app_httpd.cpp): stream on :81, settings/status/update on :80
 * - relay (port 100): passes {...} messages between one TCP client and the UNO
 *   (Serial2, 9600 baud) and keeps a heartbeat with the client
 * - UNO flashing over Wi-Fi (uno_flash.cpp, port 102)
 */
#include "CameraWebServer_AP.h"
#include <WiFi.h>
#include "esp_camera.h"
#include "uno_flash.h"

#define RXD2 33
#define TXD2 4
#define LED_PIN 13 // status LED, on at LOW: blinks while waiting for a client, on while one is connected
#define STOP "{\"N\":100}"

WiFiServer server(100);
CameraWebServer_AP CameraWebServerAP;

static void led(bool on)
{
  digitalWrite(LED_PIN, on ? LOW : HIGH);
}

// Serves one client until it leaves or misses more than 3 heartbeats, then stops the car.
// Messages are {...}; a message longer than MAX_MESSAGE is dropped (garbage must not fill the RAM).
static const size_t MAX_MESSAGE = 256;

static void relay(WiFiClient &client)
{
  Serial.println("[Client connected]");
  led(true);
  String readBuff;
  String sendBuff;
  uint8_t heartbeat_missed = 0;
  bool heartbeat_seen = false;
  bool in_message = false;
  unsigned long heartbeat_time = millis();
  while (client.connected() && !unoflash::requested())
  {
    bool busy = false;
    while (client.available())  // client -> UNO
    {
      busy = true;
      char c = client.read();
      if (c == '{')
      {
        in_message = true;
        readBuff = "";  // a new message: drop an unfinished one
      }
      if (!in_message || c == ' ')
      {
        continue;
      }
      readBuff += c;
      if (c == '}')
      {
        in_message = false;
        if (readBuff.equals("{Heartbeat}"))
        {
          heartbeat_seen = true;
        }
        // heartbeats too: the UNO stops driving when they stop coming, and answers with the battery voltage
        Serial2.print(readBuff);
        readBuff = "";
      }
      else if (readBuff.length() > MAX_MESSAGE)
      {
        in_message = false;
        readBuff = "";
      }
    }
    while (Serial2.available())  // UNO -> client, a message at a time
    {
      busy = true;
      char c = Serial2.read();
      sendBuff += c;
      if (c == '}')
      {
        client.print(sendBuff);
        sendBuff = "";
      }
      else if (sendBuff.length() > MAX_MESSAGE)
      {
        sendBuff = "";  // noise without an end (e.g. the bootloader's after a reset)
      }
    }
    if (millis() - heartbeat_time > 1000)
    {
      client.print("{Heartbeat}");
      heartbeat_missed = heartbeat_seen ? 0 : heartbeat_missed + 1;
      heartbeat_seen = false;
      if (heartbeat_missed > 3)
      {
        Serial.println("[Client lost: no heartbeat]");
        break;
      }
      heartbeat_time = millis();
    }
    if (!busy)
    {
      delay(1);  // instead of spinning at full speed: less current, fewer brownouts, time for the Wi-Fi task
    }
  }
  Serial2.print(STOP);
  client.stop();
  Serial.println("[Client disconnected]");
}

void setup()
{
  Serial.begin(9600);
  Serial2.setRxBufferSize(4096);  // flashing the UNO reads its flash at 115200 baud: Wi-Fi stalls must not lose bytes
  Serial2.begin(9600, SERIAL_8N1, RXD2, TXD2);
  pinMode(LED_PIN, OUTPUT);
  led(false);
  CameraWebServerAP.CameraWebServer_AP_Init();
  server.begin();
  unoflash::begin();
  Serial.printf("reset reason: %d\n", (int)esp_reset_reason());
  Serial2.print(STOP); // after a restart the UNO may still be running the last command
}

void loop()
{
  unoflash::run(led);
  WiFiClient client = server.available();
  if (client)
  {
    relay(client);
  }
  static unsigned long blink_time = 0;
  static bool blink_on = false;
  if (millis() - blink_time > 100)
  {
    blink_on = !blink_on;
    led(blink_on);
    blink_time = millis();
  }
  delay(5);  // no client: nothing urgent (a new client waits in the TCP backlog)
}
