/*
  XIAO ESP32S3 Sense -- does two jobs at once:

  1. Camera: captures JPEG frames and streams them over UART (D6/TX =
     GPIO43) to the CYD display's IO22. One-directional -- this board
     never receives anything back from the display, so it just free-runs,
     paced to a rate the display can actually decode+draw.

  2. Mic: captures the onboard PDM microphone and streams raw 16kHz 16-bit
     mono PCM over WiFi directly to the Pi (separate link from the camera's
     UART -- audio and video don't share bandwidth or timing this way).

  Wire format per camera frame (resync-able framing over a raw byte
  stream): 0xAA 0x55 sync, 4-byte big-endian length, then that many JPEG
  bytes. Repeat forever.

  Camera wiring: XIAO D6/TX (GPIO43) -> CYD IO22, XIAO GND -> CYD GND.
  Power: XIAO on its own USB-C supply (recommended -- see chat notes).
*/
#include <Arduino.h>
#include <WiFi.h>
#include <ESPmDNS.h>
#include <driver/i2s.h>
#include "esp_camera.h"
#include "wifi_config.h"

// ---- Camera pins (fixed on this board's Sense expansion) ----
#define PWDN_GPIO_NUM -1
#define RESET_GPIO_NUM -1
#define XCLK_GPIO_NUM 10
#define SIOD_GPIO_NUM 40
#define SIOC_GPIO_NUM 39
#define Y9_GPIO_NUM 48
#define Y8_GPIO_NUM 11
#define Y7_GPIO_NUM 12
#define Y6_GPIO_NUM 14
#define Y5_GPIO_NUM 16
#define Y4_GPIO_NUM 18
#define Y3_GPIO_NUM 17
#define Y2_GPIO_NUM 15
#define VSYNC_GPIO_NUM 38
#define HREF_GPIO_NUM 47
#define PCLK_GPIO_NUM 13

// ---- Mic pins (onboard PDM mic on the Sense expansion) ----
#define I2S_PDM_CLK_PIN 42
#define I2S_PDM_DATA_PIN 41
const uint32_t MIC_SAMPLE_RATE = 16000;
const uint16_t MIC_TCP_PORT = 5555;

const uint32_t UART_BAUD = 921600;  // reliable over jumper wires; 3Mbps caused frame corruption

WiFiClient micClient;
uint32_t lastMicConnectMs = 0;

bool initCamera() {
  camera_config_t config = {};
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
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;
  // HQVGA (240x176) captured natively -- nearly fills the display's content
  // area without needing to upscale (QQVGA 2x-upscaled looked blurry/blocky
  // since there's no real detail to recover, and pushed 4x the SPI data
  // besides). This is a middle ground: more pixels than QQVGA, still well
  // under full QVGA's decode+SPI cost.
  config.frame_size = FRAMESIZE_HQVGA;
  config.jpeg_quality = 16;            // 0-63, lower = better quality/bigger file
  config.fb_count = 2;
  config.fb_location = CAMERA_FB_IN_PSRAM;
  config.grab_mode = CAMERA_GRAB_LATEST;

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("camera init failed: 0x%x\n", err);
    return false;
  }
  return true;
}

void sendFrame(camera_fb_t *fb) {
  uint8_t header[6];
  header[0] = 0xAA;
  header[1] = 0x55;
  uint32_t len = fb->len;
  header[2] = (len >> 24) & 0xFF;
  header[3] = (len >> 16) & 0xFF;
  header[4] = (len >> 8) & 0xFF;
  header[5] = len & 0xFF;
  Serial1.write(header, 6);
  Serial1.write(fb->buf, fb->len);
}

bool initMic() {
  i2s_config_t i2s_config = {
      .mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX | I2S_MODE_PDM),
      .sample_rate = MIC_SAMPLE_RATE,
      .bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT,
      .channel_format = I2S_CHANNEL_FMT_ONLY_LEFT,
      .communication_format = I2S_COMM_FORMAT_STAND_I2S,
      .intr_alloc_flags = ESP_INTR_FLAG_LEVEL1,
      .dma_buf_count = 4,
      .dma_buf_len = 256,
      .use_apll = false,
  };
  i2s_pin_config_t pin_config = {
      .mck_io_num = I2S_PIN_NO_CHANGE,
      .bck_io_num = I2S_PIN_NO_CHANGE,
      .ws_io_num = I2S_PDM_CLK_PIN,
      .data_out_num = I2S_PIN_NO_CHANGE,
      .data_in_num = I2S_PDM_DATA_PIN,
  };
  if (i2s_driver_install(I2S_NUM_0, &i2s_config, 0, NULL) != ESP_OK) return false;
  if (i2s_set_pin(I2S_NUM_0, &pin_config) != ESP_OK) return false;
  return true;
}

bool connectWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) {
    delay(300);
    Serial.print(".");
  }
  Serial.println();
  return WiFi.status() == WL_CONNECTED;
}

void micTask(void *param);

// Resolves the Pi's current IP via mDNS (falls back to the hardcoded IP if
// that ever goes stale -- e.g. after switching networks) instead of trusting
// a compiled-in address that breaks silently on the next network change.
String piIp = PI_IP_FALLBACK;
uint32_t lastPiResolveMs = 0;

void refreshPiIp(bool force) {
  if (!force && lastPiResolveMs != 0 && millis() - lastPiResolveMs < 20000) return;
  lastPiResolveMs = millis();
  IPAddress ip = MDNS.queryHost("akash", 1500);
  if (ip != IPAddress(0, 0, 0, 0)) {
    piIp = ip.toString();
    Serial.printf("pi: mDNS akash -> %s\n", piIp.c_str());
  } else {
    Serial.printf("pi: mDNS miss, using fallback %s\n", piIp.c_str());
  }
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("XIAO camera+mic starting...");

  // D6=GPIO43 (TX), D7=GPIO44 (RX, unused -- link is one-directional).
  Serial1.begin(UART_BAUD, SERIAL_8N1, 44, 43);

  if (!initCamera()) {
    Serial.println("camera init FAILED -- halting");
    while (true) delay(1000);
  }
  Serial.println("camera ready, streaming over UART...");

  if (!initMic()) {
    Serial.println("mic init FAILED (camera still runs)");
  } else {
    Serial.println("mic ready");
  }

  if (!connectWifi()) {
    Serial.println("WiFi FAILED -- mic streaming will keep retrying; camera unaffected");
  } else {
    Serial.println("WiFi OK: " + WiFi.localIP().toString());
    MDNS.begin("xiao-cam");
    refreshPiIp(true);
  }

  // Mic runs on its own FreeRTOS task on the other core -- a bounded
  // write() timeout (above) caps how bad a single stall can be, but a
  // genuinely separate task means a network hiccup on the mic side can't
  // starve the camera's loop() at all, not just "not for too long".
  xTaskCreatePinnedToCore(micTask, "mic", 4096, NULL, 1, NULL, 0);
}

// The display side decodes+draws each JPEG over SPI, which is much slower
// than this board can capture+send -- with no return channel to ask it to
// wait, sending flat-out just overflows its UART buffer mid-frame and
// corrupts the image. Pacing to a rate it can actually keep up with is the
// fix; raise FRAME_INTERVAL_MS later once the display side proves it can
// go faster (see chat notes).
// HQVGA (240x176, native -- no upscaling) is more pixels than QQVGA was but
// well under the failed 2x-upscaled-QQVGA experiment's SPI cost. Starting
// point; tighten (lower) once confirmed stable, loosen if it glitches again.
const uint32_t FRAME_INTERVAL_MS = 180;  // ~5-6 fps
uint32_t lastFrameMs = 0;

void serviceCamera() {
  uint32_t now = millis();
  if (now - lastFrameMs < FRAME_INTERVAL_MS) return;
  lastFrameMs = now;

  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) {
    Serial.println("frame capture failed");
    return;
  }
  sendFrame(fb);
  esp_camera_fb_return(fb);
}

// Runs on its own core (see xTaskCreatePinnedToCore in setup()) -- entirely
// independent of the camera's loop(), so a mic-side network stall can't
// delay or freeze camera frames the way it did when both shared one loop.
void micTask(void *param) {
  for (;;) {
    if (WiFi.status() != WL_CONNECTED) {
      if (millis() - lastMicConnectMs > 5000) {
        lastMicConnectMs = millis();
        connectWifi();
      }
      vTaskDelay(200 / portTICK_PERIOD_MS);
      continue;
    }

    if (!micClient.connected()) {
      if (millis() - lastMicConnectMs > 3000) {
        lastMicConnectMs = millis();
        refreshPiIp(false);
        Serial.printf("mic: connecting to Pi at %s...\n", piIp.c_str());
        // Bounds both this connect() call and every write() below so a
        // network hiccup can't block this task indefinitely.
        micClient.setTimeout(150);
        if (!micClient.connect(piIp.c_str(), MIC_TCP_PORT)) {
          Serial.println("mic: connect failed, retrying");
          refreshPiIp(true);  // force a fresh mDNS lookup next time
        } else {
          Serial.println("mic: connected, streaming");
        }
      }
      vTaskDelay(50 / portTICK_PERIOD_MS);
      continue;
    }

    static int16_t buf[512];
    size_t bytesRead = 0;
    i2s_read(I2S_NUM_0, buf, sizeof(buf), &bytesRead, 20 / portTICK_PERIOD_MS);
    if (bytesRead > 0) {
      size_t sent = micClient.write((uint8_t *)buf, bytesRead);
      if (sent < bytesRead) {
        // A slow/stuck socket -- drop this chunk and reconnect next pass
        // rather than let write() keep blocking.
        Serial.println("mic: write stalled, dropping connection");
        micClient.stop();
      }
    }
  }
}

void loop() {
  serviceCamera();
}
