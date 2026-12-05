
// Board settings: camera/README.md (ESP32 Dev Module, PSRAM on, partition scheme no_fs for OTA).

// Select camera model
// #define CAMERA_MODEL_WROVER_KIT
//#define CAMERA_MODEL_ESP_EYE
//#define CAMERA_MODEL_M5STACK_PSRAM

#define CAMERA_MODEL_M5STACK_WIDE

//#define CAMERA_MODEL_AI_THINKER

#include "CameraWebServer_AP.h"
#include "wifi_secrets.h"

static_assert(sizeof(WIFI_PASSWORD) > 1, "set WIFI_PASSWORD in camera/wifi_secrets.h");
static_assert(sizeof(OTA_TOKEN) > 1, "set OTA_TOKEN in camera/wifi_secrets.h");

#ifndef WIFI_TX_POWER
#define WIFI_TX_POWER WIFI_POWER_13dBm
#endif
#include "camera_pins.h"
#include "esp_system.h"

void startCameraServer();
void CameraWebServer_AP::CameraWebServer_AP_Init(void)
{
  camera_config_t config;
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;
  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sscb_sda = SIOD_GPIO_NUM;
  config.pin_sscb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  config.xclk_freq_hz = 10000000;//20000000
  config.pixel_format = PIXFORMAT_JPEG;
  //init with high specs to pre-allocate larger buffers
  if (psramFound())
  {
    config.frame_size = FRAMESIZE_UXGA;
    config.jpeg_quality = 10;
    config.fb_count = 2;
  }
  else
  {
    config.frame_size = FRAMESIZE_SVGA;
    config.jpeg_quality = 12;
    config.fb_count = 1;
  }

#if defined(CAMERA_MODEL_ESP_EYE)
  pinMode(13, INPUT_PULLUP);
  pinMode(14, INPUT_PULLUP);
#endif
  // camera init. Without a camera (loose ribbon cable, broken sensor) the board still joins the
  // Wi-Fi: driving (relay), firmware updates and UNO flashing do not need it; /status says camera_ok false.
  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK)
  {
    Serial.printf("Camera init failed with error 0x%x\n", err);
  }
  else
  {
    sensor_t *s = esp_camera_sensor_get();
    s->set_framesize(s, FRAMESIZE_SVGA);  // 800x600 (allocated for UXGA above, for /control framesize)
    s->set_vflip(s, 0);                   // the web server flips it (config stream.rotate180)
    s->set_hmirror(s, 0);
  }


  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("Connecting to WiFi ..");
  while (WiFi.status() != WL_CONNECTED) {
    Serial.print('.');
    delay(1000);
  }
  Serial.println(WiFi.localIP());
  // after connecting: before the Wi-Fi is started the core ignores it. Full power (19.5 dBm)
  // draws current peaks that, together with the motors, can reset the board (brownout).
  WiFi.setTxPower(WIFI_TX_POWER);
  Serial.printf("RSSI %d dBm, TX power %.1f dBm\n", WiFi.RSSI(), WiFi.getTxPower() / 4.0);

  startCameraServer();

  Serial.print("Camera Ready! Use 'http://");
  Serial.print(WiFi.localIP());
  Serial.println("' to connect");
}
