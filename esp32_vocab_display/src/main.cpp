/*
  ESP32-2432S032 vocab satellite display (ILI9341 — verified working).

  VS Code / PlatformIO:
    1. Open this folder (esp32_vocab_display) in VS Code / Cursor
    2. Edit include/wifi_config.h  → 2.4 GHz SSID + password
    3. PlatformIO: Build → Upload → Monitor (115200)

  Pi must be on the SAME 2.4 GHz Wi-Fi and running vocab_app.py :5001
*/

#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <ESPmDNS.h>
#include <ArduinoOTA.h>
#include <esp_task_wdt.h>
#include <string.h>
#include <TFT_eSPI.h>
#include <SPI.h>
#include <XPT2046_Touchscreen.h>
#include <TJpg_Decoder.h>
#include <driver/i2s.h>
#include "AudioFileSourceHTTPStream.h"
#include "AudioFileSourceBuffer.h"
#include "AudioGeneratorWAV.h"
#include "AudioOutputI2S.h"
#include <time.h>  // NTP clock for Learning Mode's idle screen
// FreeSans fonts (including FreeSansBold24pt7b, used for the splash logo)
// come bundled via TFT_eSPI's own gfxfont.h when LOAD_GFXFF is enabled --
// an explicit #include here causes a duplicate-definition build error.

#include "wifi_config.h"

// Fast poll so live captions of the user's speech feel real-time.
const uint32_t POLL_INTERVAL_MS = 60;
const uint32_t WIFI_TIMEOUT_MS = 25000;
const uint32_t TOUCH_DEBOUNCE_MS = 280;
const size_t CAMERA_JPEG_MAX = 20 * 1024;

// Touch controller (XPT2046). NOTE: its SPI clock is GPIO 25, which is also
// DAC channel 1 — audio is therefore restricted to DAC channel 2 (GPIO 26,
// the speaker) and touch SPI is re-initialised after each playback.
#define XPT2046_CS 33
#define XPT2046_IRQ 36
#define XPT2046_SCK 25
#define XPT2046_MOSI 32
#define XPT2046_MISO 39

TFT_eSPI tft = TFT_eSPI();
TFT_eSprite contentSpr = TFT_eSprite(&tft);  // off-screen buffer → no caption blink
bool contentSprOk = false;
SPIClass touchSPI = SPIClass(VSPI);
XPT2046_Touchscreen touch(XPT2046_CS, XPT2046_IRQ);
uint32_t lastTouchMs = 0;

String lastText = "";
String lastState = "";
uint32_t lastSpeakSeq = 0;
bool usingFallbackIp = false;
bool buttonsDrawn = false;
bool onHotspot = false;  // joined the Pi's own hotspot instead of the router
bool lastRecording = false;
String lastButtonLabel = "";
String cachedPiHost = PI_IP_FALLBACK;  // updated via mDNS after join (IP changes on hotspot)
uint32_t lastPiResolveMs = 0;
bool cameraMode = false;
// Set false when the XIAO isn't wired in -- grays out and disables the
// Camera button instead of letting it open to a dead/blank feed.
bool cameraAvailable = false;

// Boot flow: splash logo -> Learning/Testing picker -> whichever mode was
// chosen. Splash and mode-select run synchronously inside setup(), before
// WiFi ever connects (both are pure on-device UI) -- loop() only ever sees
// SCREEN_TESTING or SCREEN_LEARNING.
enum AppScreen { SCREEN_SPLASH, SCREEN_MODE_SELECT, SCREEN_TESTING, SCREEN_LEARNING };
AppScreen currentScreen = SCREEN_SPLASH;

// Mode-select card geometry, set by drawModeSelectScreen() and read back by
// waitForModeSelection() to hit-test taps.
int modeCardX = 0, modeCardW = 0, modeCardH = 0;
int modeLearningY = 0, modeTestingY = 0;
uint8_t *cameraJpegBuf = nullptr;  // camera frames now arrive over UART (IO22) from a XIAO ESP32S3

bool servoTesting = false;  // true while waiting on the Pi's /test_servo call

AudioGeneratorWAV *gWav = nullptr;
AudioFileSourceHTTPStream *gHttp = nullptr;
AudioFileSourceBuffer *gBuff = nullptr;
AudioOutputI2S *gOut = nullptr;
uint32_t speechStartMs = 0;
const uint32_t SPEECH_MAX_MS = 30000;  // no clip is longer; bail out if stuck

const uint16_t COLOR_BG = TFT_BLACK;
const uint16_t COLOR_TEXT = TFT_WHITE;
const uint16_t COLOR_IDLE = tft.color565(60, 60, 60);
const uint16_t COLOR_THINKING = tft.color565(150, 150, 150);
const uint16_t COLOR_ERROR = tft.color565(255, 120, 120);
const uint16_t COLOR_PASS = tft.color565(80, 255, 120);
const uint16_t COLOR_FAIL = tft.color565(255, 180, 60);
const uint16_t COLOR_REVIEW = tft.color565(120, 180, 255);

// Layout — keep text inside safe area; wrap whole words only.
const int PAD_X = 14;
const int PAD_Y = 12;
const int HEADER_BODY_GAP = 8;
const int BTN_MARGIN = 6;
const int BTN_BAR_H = 50;
const int BODY_LINE_H = 28;
const int BODY_BASELINE = 22;
const int MAX_CAPTION_LINES = 60;   // history the user can scroll through
const int MAX_VISIBLE_LINES = 5;
const uint32_t CAPTION_MIN_MS = 100;
const int DRAG_THRESH_PX = 14;

String pendingCaption = "";
uint16_t pendingCaptionColor = COLOR_TEXT;
bool pendingCaptionDirty = false;
uint32_t lastCaptionPushMs = 0;

// Scrollable caption history (wrapped lines).
String captionLines[MAX_CAPTION_LINES];
int captionLineCount = 0;
int scrollOffset = 0;      // 0 = pinned to latest; higher = scrolled up into older text
bool followLatest = true;  // auto-stick to bottom while new words arrive

// Touch tracking (drag vs tap).
bool touchDown = false;
bool touchDragged = false;
int touchStartX = 0, touchStartY = 0, touchLastY = 0;

bool ensureContentSprite() {
  if (contentSprOk) return true;
  int h = tft.height() - BTN_BAR_H;
  if (h < 40) h = 40;
  contentSpr.setColorDepth(8);
  if (!contentSpr.createSprite(tft.width(), h)) {
    Serial.printf("sprite: alloc failed (need %dx%d)\n", tft.width(), h);
    return false;
  }
  contentSprOk = true;
  Serial.printf("sprite: %dx%d ok\n", tft.width(), h);
  return true;
}

void useBodyFontOn(TFT_eSPI &d) {
  d.setFreeFont(&FreeSans12pt7b);
  d.setTextDatum(TL_DATUM);
  d.setTextWrap(false);
}

void useButtonFont() {
  // Same FreeSans family as body, smaller size — Listen/Stop stay identical.
  tft.setFreeFont(&FreeSans9pt7b);
  tft.setTextDatum(MC_DATUM);
  tft.setTextWrap(false);
}

int contentWidth() {
  return tft.width() - (PAD_X * 2);
}

int visibleLineCapacity() {
  if (!ensureContentSprite()) return MAX_VISIBLE_LINES;
  int y0 = PAD_Y + BODY_BASELINE;
  int cap = (contentSpr.height() - y0) / BODY_LINE_H;
  if (cap > MAX_VISIBLE_LINES) cap = MAX_VISIBLE_LINES;
  if (cap < 1) cap = 1;
  return cap;
}

int buildWrappedLines(TFT_eSPI &d, const String &text, int maxW, String *outLines, int maxOut) {
  useBodyFontOn(d);
  int count = 0;
  int start = 0;
  while (start <= (int)text.length() && count < maxOut) {
    int nl = text.indexOf('\n', start);
    String paragraph = (nl < 0) ? text.substring(start) : text.substring(start, nl);
    start = (nl < 0) ? (int)text.length() + 1 : nl + 1;

    if (paragraph.length() == 0) {
      if (count < maxOut) outLines[count++] = "";
      continue;
    }

    int ws = 0;
    String line = "";
    while (ws < (int)paragraph.length() && count < maxOut) {
      while (ws < (int)paragraph.length() && paragraph[ws] == ' ') ws++;
      if (ws >= (int)paragraph.length()) break;
      int we = paragraph.indexOf(' ', ws);
      if (we < 0) we = paragraph.length();
      String word = paragraph.substring(ws, we);
      ws = (we < (int)paragraph.length()) ? we + 1 : we;

      String trial = line.length() ? line + " " + word : word;
      if (d.textWidth(trial) <= maxW) {
        line = trial;
      } else {
        if (line.length() > 0 && count < maxOut) {
          outLines[count++] = line;
          line = "";
        }
        while (d.textWidth(word) > maxW && word.length() > 1 && count < maxOut) {
          int cut = word.length();
          while (cut > 1 && d.textWidth(word.substring(0, cut)) > maxW) cut--;
          outLines[count++] = word.substring(0, cut);
          word = word.substring(cut);
        }
        line = word;
      }
    }
    if (line.length() > 0 && count < maxOut) {
      outLines[count++] = line;
    }
  }
  return count;
}

void rebuildCaptionLines(const String &text) {
  TFT_eSPI &d = contentSprOk ? (TFT_eSPI &)contentSpr : tft;
  if (contentSprOk) useBodyFontOn(contentSpr);
  else useBodyFontOn(tft);
  captionLineCount = buildWrappedLines(d, text, contentWidth(), captionLines, MAX_CAPTION_LINES);
  int vis = visibleLineCapacity();
  int maxScroll = captionLineCount - vis;
  if (maxScroll < 0) maxScroll = 0;
  if (followLatest) {
    scrollOffset = 0;
  } else if (scrollOffset > maxScroll) {
    scrollOffset = maxScroll;
  }
}

void paintCaptionToSprite(const String &text, uint16_t color) {
  if (!ensureContentSprite()) {
    tft.fillRect(0, 0, tft.width(), tft.height() - BTN_BAR_H, COLOR_BG);
    useBodyFontOn(tft);
    tft.setTextColor(color, COLOR_BG);
    tft.setCursor(PAD_X, PAD_Y + BODY_BASELINE);
    tft.print(text.substring(0, 80));
    return;
  }

  rebuildCaptionLines(text);

  contentSpr.fillSprite(TFT_BLACK);
  useBodyFontOn(contentSpr);
  contentSpr.setTextColor(color, TFT_BLACK);

  int vis = visibleLineCapacity();
  int maxScroll = captionLineCount - vis;
  if (maxScroll < 0) maxScroll = 0;
  if (scrollOffset > maxScroll) scrollOffset = maxScroll;
  if (scrollOffset < 0) scrollOffset = 0;

  // first = start of window; scrollOffset 0 pins to the end (latest lines).
  int first = captionLineCount - vis - scrollOffset;
  if (first < 0) first = 0;

  int y0 = PAD_Y + BODY_BASELINE;
  int cy = y0;
  int end = first + vis;
  if (end > captionLineCount) end = captionLineCount;
  for (int i = first; i < end; i++) {
    contentSpr.setCursor(PAD_X, cy);
    contentSpr.print(captionLines[i]);
    cy += BODY_LINE_H;
  }

  // Subtle scroll affordance when more text exists above/below.
  contentSpr.setTextFont(2);
  contentSpr.setTextColor(tft.color565(120, 120, 120), TFT_BLACK);
  contentSpr.setTextDatum(TR_DATUM);
  if (first > 0) {
    contentSpr.drawString("^", contentSpr.width() - 6, 4);
  }
  if (scrollOffset > 0) {
    contentSpr.drawString("v", contentSpr.width() - 6, contentSpr.height() - 14);
  }
  contentSpr.setTextDatum(TL_DATUM);

  contentSpr.pushSprite(0, 0);
}

void flushPendingCaption(bool force = false) {
  if (!pendingCaptionDirty) return;
  uint32_t now = millis();
  if (!force && (now - lastCaptionPushMs) < CAPTION_MIN_MS) return;
  pendingCaptionDirty = false;
  lastCaptionPushMs = now;
  paintCaptionToSprite(pendingCaption, pendingCaptionColor);
}

void queueCaption(const String &text, uint16_t color) {
  // New live text: if user hasn't scrolled away, keep following the latest lines.
  if (followLatest) scrollOffset = 0;
  pendingCaption = text;
  pendingCaptionColor = color;
  pendingCaptionDirty = true;
  flushPendingCaption(false);
}

void repaintCaptionNow() {
  if (pendingCaption.length() == 0 && lastText.length() > 0) {
    paintCaptionToSprite(lastText, pendingCaptionColor);
  } else if (pendingCaption.length() > 0) {
    paintCaptionToSprite(pendingCaption, pendingCaptionColor);
  }
}

int drawWordWrapped(int x, int y, int maxW, const String &text, uint16_t color) {
  (void)x; (void)y; (void)maxW;
  followLatest = true;
  scrollOffset = 0;
  paintCaptionToSprite(text, color);
  return y + MAX_VISIBLE_LINES * BODY_LINE_H;
}

void drawMessage(const String &text, uint16_t color, const String &state);
void drawButtons();
void pollDisplayState();
void handleTouch();
void pollAudio();
void initAudio();
void initTouch();
void setupOta();
void stopSpeech();
void playSpeechFromPi();
void fireListenButton();
void fireCameraButton();
void fireServoButton();
void fireHomeButton();
bool readNextCameraFrame();
void drawCameraDebugOverlay();
bool tjpgOutput(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t *bitmap);
String extractJsonString(const String &json, const String &key);
int extractJsonInt(const String &json, const String &key);
String piBaseUrl();
bool refreshPiAddress(bool force = false);
bool connectWifi();
void runSplashScreen();
void drawModeSelectScreen();
AppScreen waitForModeSelection();
bool readTap(int &outX, int &outY);
void enterTestingMode();
void enterLearningMode();
void goHome();
void serviceLearningMode();
void setupNtp();
void drawClock();

void forceBacklightOn() {
  // Verified on this board: backlight FET on GPIO 27; some CYDs also use 21.
  pinMode(27, OUTPUT);
  digitalWrite(27, HIGH);
  pinMode(21, OUTPUT);
  digitalWrite(21, HIGH);
}

// ============================================================================
// Boot flow: splash logo -> Learning/Testing picker
// ============================================================================

// Returns true exactly once, on the frame a tap (press then release, no
// drag) completes, with the release coordinates in outX/outY. Reuses the
// same touchDown/touchDragged/touchStartX/Y tracking as testing mode's
// handleTouch() -- safe since only one screen's touch handling ever runs
// per loop() iteration (or, here, per blocking wait loop in setup()).
bool readTap(int &outX, int &outY) {
  bool pressed = touch.touched();
  if (!pressed) {
    bool wasTap = touchDown && !touchDragged;
    if (wasTap) {
      outX = touchStartX;
      outY = touchStartY;
    }
    touchDown = false;
    touchDragged = false;
    return wasTap;
  }

  TS_Point p = touch.getPoint();
  int x = map(p.x, 200, 3700, 0, tft.width());
  int y = map(p.y, 240, 3800, 0, tft.height());
  x = constrain(x, 0, tft.width() - 1);
  y = constrain(y, 0, tft.height() - 1);

  if (!touchDown) {
    touchDown = true;
    touchDragged = false;
    touchStartX = x;
    touchStartY = y;
    touchLastY = y;
    return false;
  }

  // Much more tolerant than DRAG_THRESH_PX (14): nothing on the screens
  // that use readTap() is draggable, so there's no drag gesture to protect
  // -- the only thing this threshold can do here is REJECT real taps.
  // Resistive panels jitter well past 14px during an ordinary press, which
  // is why the speaker button felt dead and then randomly worked. Testing
  // Mode's button bar already needed the same treatment (3x) for the same
  // reason.
  const int TAP_JITTER_PX = 45;
  if (abs(x - touchStartX) >= TAP_JITTER_PX || abs(y - touchStartY) >= TAP_JITTER_PX) {
    touchDragged = true;
  }
  return false;
}

const uint32_t SPLASH_DURATION_MS = 5000;
// Second attempt -- the first version (whole-word color pulse, redrawn at
// ~25fps) came out flickery/glitchy in practice, most likely the SPI link
// not cleanly finishing each frame's transfer before the next one started.
// This version redraws far less per frame (one small letter cell instead
// of the whole word) and at a much lower rate, trading animation speed for
// something that should actually finish each frame cleanly.
const uint32_t SPLASH_FRAME_MS = 70;      // ~14fps -- deliberately conservative
const int SPLASH_BOUNCE_AMPLITUDE = 6;    // px, gentle rather than showy
const float SPLASH_BOUNCE_SPEED = 3.2f;   // radians/sec
const float SPLASH_BOUNCE_PHASE_STEP = 0.55f;  // stagger between letters -- the "wave"

const char *SPLASH_WORD = "Vocabot";

// Bounces each letter of the logo on its own phase-shifted sine wave,
// creating a wave-like ripple through the word rather than the whole
// thing moving as one block or flashing as one color. Blocking for
// SPLASH_DURATION_MS -- a fixed one-time boot sequence, consistent with
// how connectWifi()/tryNetwork() already block elsewhere in this file.
void runSplashScreen() {
  tft.fillScreen(COLOR_BG);
  tft.setFreeFont(&FreeSansBold24pt7b);
  tft.setTextDatum(TL_DATUM);

  int n = strlen(SPLASH_WORD);
  if (n > 16) n = 16;
  int charW[16];
  int charX[16];
  int totalW = 0;
  for (int i = 0; i < n; i++) {
    char buf[2] = {SPLASH_WORD[i], 0};
    charW[i] = tft.textWidth(buf);
    totalW += charW[i];
  }
  int th = tft.fontHeight();
  int x = (tft.width() - totalW) / 2;
  for (int i = 0; i < n; i++) {
    charX[i] = x;
    x += charW[i];
  }
  int baseY = tft.height() / 2 - th / 2;
  int cellTop = baseY - SPLASH_BOUNCE_AMPLITUDE - 1;
  int cellH = th + SPLASH_BOUNCE_AMPLITUDE * 2 + 2;

  // Compose every frame off-screen and blit it in ONE push. The previous
  // version erased each letter's cell and immediately redrew it directly
  // on the panel, which leaves the glyph genuinely absent for part of
  // every frame -- that gap is the per-letter blinking. Double-buffering
  // removes the gap entirely: the panel only ever shows complete frames.
  TFT_eSprite spr = TFT_eSprite(&tft);
  spr.setColorDepth(16);
  bool sprOk = spr.createSprite(totalW + 2, cellH) != nullptr;
  if (sprOk) {
    spr.setFreeFont(&FreeSansBold24pt7b);
    spr.setTextDatum(TL_DATUM);
  }

  uint32_t start = millis();
  uint32_t lastFrame = 0;
  bool firstFrame = true;
  while (millis() - start < SPLASH_DURATION_MS) {
    esp_task_wdt_reset();
    forceBacklightOn();
    // Safe to call even before OTA has begun (first boot, pre-WiFi) --
    // ArduinoOTA no-ops until begin() has run. Without this, the device
    // is unreachable for OTA pushes for the device's ENTIRE time on this
    // screen despite being online and pingable -- found the hard way
    // while iterating on this very animation.
    ArduinoOTA.handle();
    uint32_t now = millis();
    if (firstFrame || now - lastFrame >= SPLASH_FRAME_MS) {
      firstFrame = false;
      lastFrame = now;
      float t = (now - start) / 1000.0f;
      if (sprOk) {
        spr.fillSprite(COLOR_BG);
        spr.setTextColor(TFT_WHITE, COLOR_BG);
        for (int i = 0; i < n; i++) {
          float phase = t * SPLASH_BOUNCE_SPEED - i * SPLASH_BOUNCE_PHASE_STEP;
          int y = baseY - (int)(SPLASH_BOUNCE_AMPLITUDE * sinf(phase));
          char buf[2] = {SPLASH_WORD[i], 0};
          spr.drawString(buf, charX[i] - charX[0], y - cellTop);
        }
        spr.pushSprite(charX[0], cellTop);
      } else {
        // Low-memory fallback: the old erase-then-draw path. Blinks, but
        // only if the sprite couldn't be allocated at all.
        tft.setTextColor(TFT_WHITE, COLOR_BG);
        for (int i = 0; i < n; i++) {
          float phase = t * SPLASH_BOUNCE_SPEED - i * SPLASH_BOUNCE_PHASE_STEP;
          int y = baseY - (int)(SPLASH_BOUNCE_AMPLITUDE * sinf(phase));
          tft.fillRect(charX[i], cellTop, charW[i] + 1, cellH, COLOR_BG);
          char buf[2] = {SPLASH_WORD[i], 0};
          tft.drawString(buf, charX[i], y);
        }
      }
    }
    delay(1);  // yield -- a tight busy-loop here would starve the idle task
  }
  if (sprOk) spr.deleteSprite();

  // End settled, all letters level, at rest.
  tft.fillRect(charX[0], cellTop, totalW + 1, cellH, COLOR_BG);
  tft.setTextColor(TFT_WHITE, COLOR_BG);
  for (int i = 0; i < n; i++) {
    char buf[2] = {SPLASH_WORD[i], 0};
    tft.drawString(buf, charX[i], baseY);
  }
  tft.setTextDatum(TL_DATUM);
  delay(200);
}

void drawModeSelectScreen() {
  tft.fillScreen(COLOR_BG);

  modeCardW = tft.width() - 40;
  modeCardH = 70;
  modeCardX = 20;
  const int gap = 20;
  const int totalH = modeCardH * 2 + gap;
  const int startY = (tft.height() - totalH) / 2;
  modeLearningY = startY;
  modeTestingY = startY + modeCardH + gap;

  tft.setFreeFont(&FreeSans12pt7b);
  tft.setTextDatum(MC_DATUM);

  uint16_t learnColor = tft.color565(60, 130, 200);
  tft.fillRoundRect(modeCardX, modeLearningY, modeCardW, modeCardH, 10, learnColor);
  tft.setTextColor(TFT_WHITE, learnColor);
  tft.drawString("Learning Mode", tft.width() / 2, modeLearningY + modeCardH / 2);

  uint16_t testColor = tft.color565(90, 90, 90);
  tft.fillRoundRect(modeCardX, modeTestingY, modeCardW, modeCardH, 10, testColor);
  tft.setTextColor(TFT_WHITE, testColor);
  tft.drawString("Testing Mode", tft.width() / 2, modeTestingY + modeCardH / 2);

  tft.setTextDatum(TL_DATUM);
}

// Blocking until the user picks one of the two cards. No timeout by design
// -- unlike the splash, this genuinely needs to wait for a human decision.
AppScreen waitForModeSelection() {
  drawModeSelectScreen();
  touchDown = false;
  touchDragged = false;

  while (true) {
    esp_task_wdt_reset();
    forceBacklightOn();
    ArduinoOTA.handle();  // see the note in runSplashScreen() -- same issue here,
                          // worse even, since this loop has no timeout at all
    int x, y;
    if (readTap(x, y)) {
      bool inX = x >= modeCardX && x < modeCardX + modeCardW;
      if (inX && y >= modeLearningY && y < modeLearningY + modeCardH) {
        touchDown = false;
        touchDragged = false;
        return SCREEN_LEARNING;
      }
      if (inX && y >= modeTestingY && y < modeTestingY + modeCardH) {
        touchDown = false;
        touchDragged = false;
        return SCREEN_TESTING;
      }
    }
    delay(15);
  }
}

// Testing mode's "ready" screen -- assumes WiFi is already connected.
void enterTestingMode() {
  currentScreen = SCREEN_TESTING;
  buttonsDrawn = false;
  lastText = "";
  lastState = "";
  drawMessage("Connected!\nGetting ready...", TFT_CYAN, "idle");
}

// ============================================================================
// LEARNING MODE
// ============================================================================
// A clock that periodically turns into a short vocabulary-practice
// sequence: show a word (with synonyms + an example) -> speak it on tap ->
// countdown -> listen to a practice sentence -> quick feedback -> back to
// the clock. Talks to the Pi's /learning/* endpoints (see vocab_app.py).
//
// Every phase here is either touch-driven or timer-driven with a bounded
// timeout -- deliberately, after LP_CLOCK's predecessor (the old "Coming
// soon" placeholder) turned out to be a dead end with no way off it except
// a power cycle. No phase in this state machine should be able to hang
// forever.

enum LearnPhase {
  LP_CLOCK,          // idle; polls the Pi for the next word
  LP_WORD_BIG,       // word alone, huge, centered -- brief beat before settling
  LP_WORD_SETTLED,   // word top-left + synonyms + example + speaker icon
  LP_SPEAKING,       // TTS playing; then a pause; then the countdown
  LP_LISTENING,      // recording the practice sentence, live captions
  LP_FEEDBACK,       // pass/fail feedback shown
};
LearnPhase learnPhase = LP_CLOCK;
uint32_t learnPhaseStartMs = 0;
bool learnRetryPending = false;  // true = LP_CLOCK is a 2min retry wait, not idle polling
uint32_t learnClockDwellMs = 0;  // min time on the clock before the next word

String learnWordId, learnWord, learnPos, learnSyn1, learnSyn2, learnExample;
String learnFeedbackText;
bool learnFeedbackPassed = false;
String learnHeardText;  // live captions during LP_LISTENING

const uint32_t LEARN_WORD_POLL_MS = 2000;       // idle-clock: how often to check for a word
// How long the clock stays up before a word may appear. Two different
// values by design: entering the mode should surface a word quickly (demo
// requirement: within ~10s), but after finishing a practice round the
// clock should actually be the resting state for a while instead of
// immediately serving the next word.
const uint32_t LEARN_FIRST_WORD_DWELL_MS = 5000;
const uint32_t LEARN_POST_FEEDBACK_DWELL_MS = 30000;
const uint32_t LEARN_FORCE_EXTRA_MS = 3000;     // ...then force one if none is due yet
const uint32_t LEARN_RETRY_MS = 120000;         // 2min: word-screen<->clock nag loop
// Long enough for the user to actually read the word and start forming a
// sentence before the rest of the screen arrives.
const uint32_t LEARN_BIG_WORD_MS = 7000;
const uint32_t LEARN_POST_SPEECH_WAIT_MS = 13000;
const uint32_t LEARN_COUNTDOWN_STEP_MS = 800;
const uint32_t LEARN_PRE_FEEDBACK_WAIT_MS = 3500;
const uint32_t LEARN_FEEDBACK_HOLD_MS = 10000;
// Hard ceiling on a single listening turn, independent of what the Pi
// reports. LP_LISTENING previously waited forever for a "done"/"no_speech"
// status, so any status it didn't recognise (notably "idle", which is what
// the Pi reports after its service restarts) stranded the screen with no
// way out but a power cycle.
const uint32_t LEARN_LISTEN_MAX_MS = 45000;
// Universal safety net -- no phase except the resting clock may hold the
// screen indefinitely, whatever goes wrong upstream.
const uint32_t LEARN_PHASE_MAX_MS = 180000;

// Fixed UTC+3 (EEST, matching this deployment) -- no automatic DST
// transition. Simplest reliable option for a single known location;
// revisit with configTzTime() and a POSIX TZ string if this robot ever
// travels across time zones.
void setupNtp() {
  configTime(3 * 3600, 0, "pool.ntp.org", "time.nist.gov");
}

void drawClock() {
  tft.fillScreen(COLOR_BG);
  tft.setTextDatum(MC_DATUM);
  struct tm ti;
  if (getLocalTime(&ti, 200)) {
    char buf[6];
    snprintf(buf, sizeof(buf), "%02d:%02d", ti.tm_hour, ti.tm_min);
    // Font 8: a real 75px digits-only face, drawn at native size. The
    // previous approach (24pt GFX font + setTextSize(2)) doubled the
    // bitmap by pixel replication, which is what made the digits look
    // blocky -- scaling a bitmap font can't invent edge detail.
    tft.setTextFont(8);
    tft.setTextSize(1);
    tft.setTextColor(TFT_WHITE, COLOR_BG);
    tft.drawString(buf, tft.width() / 2, tft.height() / 2);
    tft.setTextFont(1);
  } else {
    tft.setFreeFont(&FreeSans12pt7b);
    tft.setTextColor(tft.color565(140, 140, 140), COLOR_BG);
    tft.drawString("--:--", tft.width() / 2, tft.height() / 2);
  }
  tft.setTextDatum(TL_DATUM);
}

// Small, targeted JSON array parser -- extractJsonString/extractJsonInt
// only handle scalar values; synonyms comes back as a ["a","b"] array.
// Fine for short strings with no escaped quotes, which is all this needs.
int extractJsonStringArray(const String &json, const String &key, String *out, int maxOut) {
  String needle = "\"" + key + "\":[";
  int start = json.indexOf(needle);
  if (start < 0) return 0;
  start += needle.length();
  int end = json.indexOf(']', start);
  if (end < 0) return 0;
  String body = json.substring(start, end);
  int count = 0, pos = 0;
  while (count < maxOut) {
    int q1 = body.indexOf('"', pos);
    if (q1 < 0) break;
    int q2 = body.indexOf('"', q1 + 1);
    if (q2 < 0) break;
    out[count++] = body.substring(q1 + 1, q2);
    pos = q2 + 1;
  }
  return count;
}

String urlEncodeLearn(const String &s) {
  String out;
  char buf[4];
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (isalnum((unsigned char)c) || c == '-' || c == '_' || c == '.' || c == '~') {
      out += c;
    } else if (c == ' ') {
      out += '+';
    } else {
      snprintf(buf, sizeof(buf), "%%%02X", (unsigned char)c);
      out += buf;
    }
  }
  return out;
}

// force=1 bypasses the Pi's normal pacing (CYCLE_INTERVAL_SEC) and hands
// back the next undelivered word immediately -- used as a fallback so
// entering Learning Mode reliably shows a word within ~10s, rather than
// only the very first time this Pi's progress.json is ever used.
bool fetchLearningWord(bool force) {
  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(1500);
  String url = piBaseUrl() + "/learning/word";
  if (force) url += "?force=1";
  http.begin(url);
  int code = http.GET();
  if (code != 200) {
    http.end();
    return false;
  }
  String body = http.getString();
  http.end();
  if (body.indexOf("\"ok\":true") < 0) return false;

  learnWordId = extractJsonString(body, "word_id");
  learnWord = extractJsonString(body, "word");
  learnPos = extractJsonString(body, "part_of_speech");
  learnExample = extractJsonString(body, "example");
  String syns[2];
  int n = extractJsonStringArray(body, "synonyms", syns, 2);
  learnSyn1 = n > 0 ? syns[0] : "";
  learnSyn2 = n > 1 ? syns[1] : "";
  return learnWordId.length() > 0;
}

// Ask the Pi to render this word's audio NOW, in the background, so it's
// already on disk by the time the speaker button is tapped. Returns
// immediately (the Pi answers before synthesis finishes) -- without this,
// synthesis only started on tap and the speaker felt several seconds slow.
void prepareLearningSpeech() {
  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(1200);
  http.begin(piBaseUrl() + "/learning/speak");
  http.addHeader("Content-Type", "application/x-www-form-urlencoded");
  http.POST("word_id=" + learnWordId + "&prepare=1");
  http.end();
}

String capFirst(const String &s);

void drawWordBig() {
  tft.fillScreen(COLOR_BG);
  tft.setFreeFont(&FreeSansBold24pt7b);
  tft.setTextDatum(MC_DATUM);
  tft.setTextColor(TFT_WHITE, COLOR_BG);
  tft.drawString(capFirst(learnWord), tft.width() / 2, tft.height() / 2);
  tft.setTextDatum(TL_DATUM);
}

// Slides the (still-large) word from center toward the top-left corner,
// then the caller swaps to the smaller settled layout in one clean redraw.
// TFT_eSPI's fonts are fixed-size bitmaps -- there's no continuous font
// *size* interpolation possible, only position -- so this is the honest
// version of "smooth shrink": smooth slide, then a single discrete size
// swap at the end, timed to land right as the motion settles rather than
// as a jarring mid-flight jump.
void animateWordToCorner() {
  String shown = capFirst(learnWord);
  tft.setFreeFont(&FreeSansBold24pt7b);
  int tw = tft.textWidth(shown);
  int th = tft.fontHeight();
  int startX = tft.width() / 2 - tw / 2;
  int startY = tft.height() / 2 - th / 2;
  int endX = PAD_X;
  int endY = 12;   // matches drawWordSettled's resting position
  int bw = tw + 2, bh = th + 2;

  // Render the word ONCE into a sprite, then just move it. The previous
  // version did a full fillScreen() every frame and redrew the text --
  // 76800 pixels of erase per step, with the glyph fully absent for part
  // of each frame, which is exactly the flashing that made this
  // unpleasant to look at. Now the glyph is never erased at all: each
  // step pushes it at its new spot first, then clears only the L-shaped
  // trail it just vacated.
  TFT_eSprite spr = TFT_eSprite(&tft);
  spr.setColorDepth(16);
  bool sprOk = spr.createSprite(bw, bh) != nullptr;
  if (sprOk) {
    spr.fillSprite(COLOR_BG);
    spr.setFreeFont(&FreeSansBold24pt7b);
    spr.setTextDatum(TL_DATUM);
    spr.setTextColor(TFT_WHITE, COLOR_BG);
    spr.drawString(shown, 0, 0);
  }

  const int steps = 16;
  int prevX = startX, prevY = startY;
  for (int i = 0; i <= steps; i++) {
    esp_task_wdt_reset();
    ArduinoOTA.handle();
    float t = (float)i / steps;
    float e = 1.0f - (1.0f - t) * (1.0f - t);  // ease-out -- settles, doesn't overshoot
    int x = startX + (int)((endX - startX) * e);
    int y = startY + (int)((endY - startY) * e);

    if (sprOk) {
      spr.pushSprite(x, y);
      int dx = prevX - x;   // motion is up-and-left, so both are >= 0
      int dy = prevY - y;
      if (dx > 0) tft.fillRect(x + bw, y, dx, dy + bh, COLOR_BG);
      if (dy > 0) tft.fillRect(x, y + bh, dx + bw, dy, COLOR_BG);
    } else {
      // Sprite alloc failed -- fall back to erase-then-draw. Flickers, but
      // only on a low-memory path that shouldn't normally happen.
      tft.fillRect(prevX, prevY, bw, bh, COLOR_BG);
      tft.setTextDatum(TL_DATUM);
      tft.setTextColor(TFT_WHITE, COLOR_BG);
      tft.drawString(shown, x, y);
    }
    prevX = x;
    prevY = y;
    delay(25);
  }
  if (sprOk) spr.deleteSprite();
}

// Redrawn: the first version's two overlapping triangles didn't read as a
// speaker cone at all. This is the conventional silhouette -- a small
// rectangular neck plus a proper trapezoidal cone -- with two sound arcs so
// its purpose is obvious without a text label.
void drawSpeakerIcon(int cx, int cy, uint16_t color) {
  // Body: neck + cone, shifted left to leave room for the arcs.
  int bx = cx - 6;
  tft.fillRect(bx - 8, cy - 4, 6, 8, color);                                  // neck
  tft.fillTriangle(bx - 2, cy - 4, bx - 2, cy + 4, bx + 6, cy - 11, color);   // cone (upper)
  tft.fillTriangle(bx - 2, cy + 4, bx + 6, cy - 11, bx + 6, cy + 11, color);  // cone (lower)
  // Sound arcs -- drawn as partial circles so they read as waves.
  for (int r = 7; r <= 12; r += 5) {
    for (int a = -50; a <= 50; a += 6) {
      float rad = a * DEG_TO_RAD;
      int px = bx + 8 + (int)(cosf(rad) * r);
      int py = cy + (int)(sinf(rad) * r);
      tft.fillCircle(px, py, 1, color);
    }
  }
}

// Real button (rounded rect + icon), matching Testing Mode's button bar --
// a bare floating icon didn't read as tappable and its hit box was too
// small to hit reliably.
const int LEARN_SPK_W = 60;
const int LEARN_SPK_H = 44;
int learnSpeakerBtnX() { return tft.width() - LEARN_SPK_W - 8; }
int learnSpeakerBtnY() { return 8; }
int learnSpeakerX() { return learnSpeakerBtnX() + LEARN_SPK_W / 2; }
int learnSpeakerY() { return learnSpeakerBtnY() + LEARN_SPK_H / 2; }

void drawSpeakerButton(bool pressed) {
  uint16_t fill = pressed ? tft.color565(20, 60, 110) : tft.color565(30, 90, 160);
  tft.fillRoundRect(learnSpeakerBtnX(), learnSpeakerBtnY(), LEARN_SPK_W, LEARN_SPK_H, 8, fill);
  drawSpeakerIcon(learnSpeakerX(), learnSpeakerY(), TFT_WHITE);
}

// Bitmap fonts have no built-in casing control, and the word bank stores
// everything lowercase -- capitalize for display only.
String capFirst(const String &s) {
  if (s.length() == 0) return s;
  String out = s;
  out.setCharAt(0, toupper(out.charAt(0)));
  return out;
}

void drawWordSettled() {
  tft.fillScreen(COLOR_BG);
  // 18pt, not the 24pt used while it's centered -- this is the settled
  // reference position, so it should sit back and leave the synonyms and
  // example room. The step down from 24pt also lands right as the slide
  // animation finishes, which is what sells the "shrink into the corner".
  tft.setFreeFont(&FreeSansBold18pt7b);
  tft.setTextDatum(TL_DATUM);
  tft.setTextColor(TFT_WHITE, COLOR_BG);
  tft.drawString(capFirst(learnWord), PAD_X, 14);

  drawSpeakerButton(false);

  int y = 74;
  tft.setFreeFont(&FreeSans12pt7b);
  tft.setTextColor(tft.color565(140, 180, 255), COLOR_BG);
  String synLine = capFirst(learnSyn1);
  if (learnSyn2.length()) {
    synLine += (synLine.length() ? "   " : "") + capFirst(learnSyn2);
  }
  if (synLine.length()) tft.drawString(synLine, PAD_X, y);

  y += 34;
  tft.setTextColor(TFT_WHITE, COLOR_BG);
  // Was capped at 2 lines, which silently truncated longer examples --
  // the speaker would read a sentence whose ending was never on screen.
  // MAX_EX_LINES is set from the space actually available: the example
  // starts at y and each line is EX_LINE_H tall, so cap at whatever fits
  // above the bottom edge rather than at an arbitrary number.
  const int EX_LINE_H = 25;
  const int MAX_EX_LINES = 5;
  String lines[MAX_EX_LINES];
  int fits = (tft.height() - 6 - y) / EX_LINE_H;
  if (fits > MAX_EX_LINES) fits = MAX_EX_LINES;
  if (fits < 1) fits = 1;
  int n = buildWrappedLines(tft, learnExample, contentWidth(), lines, fits);
  tft.setTextDatum(TL_DATUM);  // buildWrappedLines resets the datum -- restore it
  for (int i = 0; i < n; i++) {
    tft.drawString(lines[i], PAD_X, y);
    y += EX_LINE_H;
  }
}

// Speaker-tap: ask the Pi to synthesize (word + example), then WAIT for
// speak_seq to actually advance before playing.
//
// The previous version just slept 1800ms and played /speech.wav blind. If
// Piper hadn't finished yet (it usually hadn't), that fetched whatever
// clip was still on disk from the previous cycle -- which right after a
// practice round is the feedback line, so tapping the speaker would say
// "Great work!" instead of the word. Polling the sequence number fixes
// that at the source rather than by lengthening the guess.
void learnSpeakWord() {
  // /learning/speak is synchronous on the Pi -- it doesn't respond until
  // Piper has finished writing the WAV. So a 200 here means the file is
  // genuinely ready and we can just play it.
  //
  // This replaces a speak_seq polling scheme that had a real race: if the
  // pre-POST sequence read failed it returned 0, and then ANY successful
  // read afterwards compared unequal to 0 and looked like "synthesis
  // done", so playback fired immediately on the previous round's stale
  // clip. Confirmed in the Pi's access log -- the CYD fetched
  // /speech.wav ~4s after requesting it, while synthesis takes ~6s.
  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(25000);   // must exceed worst-case Piper synthesis time
  http.begin(piBaseUrl() + "/learning/speak");
  http.addHeader("Content-Type", "application/x-www-form-urlencoded");
  int code = http.POST("word_id=" + learnWordId);
  http.end();

  if (code == 200) {
    playSpeechFromPi();
  } else {
    Serial.printf("learning: /learning/speak failed (HTTP %d)\n", code);
  }
}

// "Let's practice..." + cinematic 3-2-1. Blocking (~3.5s total) -- a short
// one-time beat, not a repeating animation, so this doesn't carry the same
// SPI-pacing risk the splash screen's continuous pulse ran into.
void runLearningCountdown() {
  tft.fillScreen(COLOR_BG);
  tft.setFreeFont(&FreeSans12pt7b);
  tft.setTextDatum(MC_DATUM);
  tft.setTextColor(TFT_WHITE, COLOR_BG);
  tft.drawString("Let's practice by", tft.width() / 2, tft.height() / 2 - 50);
  tft.drawString("creating a sentence", tft.width() / 2, tft.height() / 2 - 20);
  esp_task_wdt_reset();
  ArduinoOTA.handle();
  delay(900);
  for (int n = 3; n >= 1; n--) {
    esp_task_wdt_reset();
    ArduinoOTA.handle();
    tft.fillRect(0, tft.height() / 2, tft.width(), tft.height() / 2 - 10, COLOR_BG);
    tft.setFreeFont(&FreeSansBold24pt7b);
    tft.setTextColor(TFT_WHITE, COLOR_BG);
    tft.drawString(String(n), tft.width() / 2, tft.height() / 2 + 40);
    delay(LEARN_COUNTDOWN_STEP_MS);
  }
  tft.setTextDatum(TL_DATUM);
}

void startLearningListen() {
  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(1000);
  http.begin(piBaseUrl() + "/learning/listen/start");
  http.addHeader("Content-Type", "application/x-www-form-urlencoded");
  http.POST("word_id=" + learnWordId);
  http.end();
}

// Best-effort: always paired with leaving LP_LISTENING so the Pi never
// keeps a recording session open after the screen has moved on.
void stopLearningListen() {
  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(800);
  http.begin(piBaseUrl() + "/learning/listen/stop");
  http.addHeader("Content-Type", "application/x-www-form-urlencoded");
  http.POST("");
  http.end();
}

// Updates learnHeardText as a side effect; returns "listening" | "no_speech"
// | "done" | "" (poll failed -- caller should just try again next tick).
String pollLearningListen() {
  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(600);
  http.begin(piBaseUrl() + "/learning/listen/status");
  int code = http.GET();
  if (code != 200) {
    http.end();
    return "";
  }
  String body = http.getString();
  http.end();
  learnHeardText = extractJsonString(body, "text");
  return extractJsonString(body, "status");
}

// Blends two RGB565 colors. Used for every soft fade in this firmware --
// hard on/off toggles read as glitchy flicker rather than as animation.
uint16_t lerpColor565(uint16_t c1, uint16_t c2, float t) {
  if (t <= 0.0f) return c1;
  if (t >= 1.0f) return c2;
  int r1 = (c1 >> 11) & 0x1F, g1 = (c1 >> 5) & 0x3F, b1 = c1 & 0x1F;
  int r2 = (c2 >> 11) & 0x1F, g2 = (c2 >> 5) & 0x3F, b2 = c2 & 0x1F;
  return (uint16_t)((((int)(r1 + (r2 - r1) * t)) << 11) |
                    (((int)(g1 + (g2 - g1) * t)) << 5) |
                    ((int)(b1 + (b2 - b1) * t)));
}

// Static text stays put; only the dot's COLOR changes, eased smoothly
// between background and green. Nothing is erased and redrawn, so there's
// no flicker -- the dot just breathes. `phase` is 0..1 through one cycle.
void drawListeningDot(float phase) {
  // Cosine gives an inherently ease-in/ease-out curve (slow at both
  // extremes, fastest through the middle) -- no easing function needed.
  float t = (1.0f - cosf(phase * 2.0f * PI)) / 2.0f;
  uint16_t dim = tft.color565(12, 40, 20);   // never fully off; it's a pulse, not a blink
  uint16_t bright = tft.color565(80, 255, 120);
  tft.fillCircle(tft.width() / 2 + 68, 28, 6, lerpColor565(dim, bright, t));
}

void drawListeningFrame() {
  tft.fillRect(0, 0, tft.width(), 55, COLOR_BG);
  tft.setTextDatum(MC_DATUM);
  tft.setFreeFont(&FreeSans12pt7b);
  tft.setTextColor(TFT_WHITE, COLOR_BG);
  tft.drawString("Listening...", tft.width() / 2 - 10, 28);
  tft.setTextDatum(TL_DATUM);
  drawListeningDot(0.0f);
}

void drawListeningText(const String &text) {
  tft.fillRect(0, 60, tft.width(), tft.height() - 60 - BTN_BAR_H, COLOR_BG);
  useBodyFontOn(tft);
  tft.setTextColor(TFT_WHITE, COLOR_BG);
  String lines[5];
  int n = buildWrappedLines(tft, text, contentWidth(), lines, 5);
  int y = 90;
  for (int i = 0; i < n; i++) {
    tft.drawString(lines[i], PAD_X, y);
    y += 26;
  }
}

void drawThinking() {
  tft.fillScreen(COLOR_BG);
  tft.setTextDatum(MC_DATUM);
  tft.setFreeFont(&FreeSans12pt7b);
  tft.setTextColor(COLOR_THINKING, COLOR_BG);
  tft.drawString("Thinking...", tft.width() / 2, tft.height() / 2);
  tft.setTextDatum(TL_DATUM);
}

// Retried, unlike the other calls: this is the one request whose failure
// throws away something the user actually produced. A single dropped
// connection here showed up as "couldn't reach the Pi" right after they'd
// spoken a sentence, which is the worst possible moment to lose.
void submitLearningPractice(const String &attempt) {
  String body = "word_id=" + learnWordId + "&attempt=" + urlEncodeLearn(attempt);

  for (int attemptNo = 0; attemptNo < 3; attemptNo++) {
    esp_task_wdt_reset();
    ArduinoOTA.handle();

    HTTPClient http;
    http.setConnectTimeout(3000);
    http.setTimeout(8000);
    http.begin(piBaseUrl() + "/learning/submit");
    http.addHeader("Content-Type", "application/x-www-form-urlencoded");
    int code = http.POST(body);
    String resp = (code > 0) ? http.getString() : String();
    http.end();

    if (code == 200) {
      learnFeedbackText = extractJsonString(resp, "feedback");
      learnFeedbackPassed = resp.indexOf("\"passed\":true") >= 0;
      if (learnFeedbackText.length() > 0) return;
    }
    Serial.printf("learning: submit try %d failed (HTTP %d)\n", attemptNo + 1, code);
    // Re-resolve in case the Pi came back on a different address.
    refreshPiAddress(true);
    delay(400);
  }

  learnFeedbackText = "I couldn't reach the robot's brain just now. Your next try will still count.";
  learnFeedbackPassed = false;
}

void drawLearningFeedback() {
  tft.fillScreen(COLOR_BG);
  String lines[4];
  // Wrap FIRST: buildWrappedLines() calls useBodyFontOn(), which resets the
  // datum to TL_DATUM. Setting MC_DATUM before it (as this used to) meant
  // the centering was silently undone, so every line drew left-aligned
  // starting at screen center -- i.e. running off the right-hand side.
  int n = buildWrappedLines(tft, learnFeedbackText, tft.width() - 40, lines, 4);
  tft.setFreeFont(&FreeSans12pt7b);
  tft.setTextDatum(MC_DATUM);
  tft.setTextColor(learnFeedbackPassed ? COLOR_PASS : COLOR_FAIL, COLOR_BG);
  int y = tft.height() / 2 - (n - 1) * 14;
  for (int i = 0; i < n; i++) {
    tft.drawString(lines[i], tft.width() / 2, y);
    y += 28;
  }
  tft.setTextDatum(TL_DATUM);
}

// Returns to the idle clock from wherever we are, closing any open
// recording session first.
void learnReturnToClock(uint32_t now, uint32_t dwellMs) {
  if (learnPhase == LP_LISTENING) stopLearningListen();
  learnPhase = LP_CLOCK;
  learnPhaseStartMs = now;
  learnClockDwellMs = dwellMs;
  learnHeardText = "";
  drawClock();
}

void serviceLearningMode() {
  uint32_t now = millis();

  // --- Safety net -------------------------------------------------------
  // No phase but the resting clock may hold the screen indefinitely. This
  // exists because LP_LISTENING genuinely did strand the UI in practice:
  // it only recognised "done"/"no_speech" from the Pi, so an unexpected
  // status (e.g. "idle" after the Pi's service restarts) left it waiting
  // forever with no way out but a power cycle.
  if (learnPhase != LP_CLOCK && now - learnPhaseStartMs > LEARN_PHASE_MAX_MS) {
    Serial.println("learning: phase watchdog fired -> clock");
    learnReturnToClock(now, LEARN_POST_FEEDBACK_DWELL_MS);
    return;
  }

  // --- Universal escape -------------------------------------------------
  // Every phase is tappable to get out. LP_WORD_SETTLED handles its own
  // taps (the speaker button lives there) and LP_CLOCK handles its own, so
  // they're excluded here; everything else exits to the clock on any tap.
  if (learnPhase != LP_CLOCK && learnPhase != LP_WORD_SETTLED) {
    int ex, ey;
    if (readTap(ex, ey)) {
      learnReturnToClock(now, LEARN_POST_FEEDBACK_DWELL_MS);
      return;
    }
  }

  switch (learnPhase) {
    case LP_CLOCK: {
      static int lastMinute = -1;
      struct tm ti;
      int curMinute = getLocalTime(&ti, 50) ? (ti.tm_hour * 60 + ti.tm_min) : -1;
      if (curMinute != lastMinute) {
        lastMinute = curMinute;
        drawClock();
      }

      // Tap the clock to go Home -- the one manual escape hatch in this
      // whole flow; every other phase below is timer-driven so it can
      // never hang, but the idle clock has no natural timeout of its own.
      int x, y;
      if (readTap(x, y)) {
        goHome();
        return;
      }

      if (learnRetryPending) {
        if (now - learnPhaseStartMs > LEARN_RETRY_MS) {
          learnRetryPending = false;
          learnPhase = LP_WORD_SETTLED;
          learnPhaseStartMs = now;
          drawWordSettled();
        }
        return;
      }

      // Let the clock actually BE the resting state for a while before
      // the next word interrupts it.
      if (now - learnPhaseStartMs < learnClockDwellMs) break;

      static uint32_t lastPoll = 0;
      if (now - lastPoll > LEARN_WORD_POLL_MS) {
        lastPoll = now;
        bool force = (now - learnPhaseStartMs) > (learnClockDwellMs + LEARN_FORCE_EXTRA_MS);
        if (fetchLearningWord(force)) {
          learnPhase = LP_WORD_BIG;
          learnPhaseStartMs = now;
          drawWordBig();
          // Kick off TTS now; the word sits on screen for LEARN_BIG_WORD_MS
          // (7s) plus however long the user reads, which is ample cover for
          // synthesis, so the speaker button responds instantly later.
          prepareLearningSpeech();
        }
      }
      break;
    }

    case LP_WORD_BIG:
      if (now - learnPhaseStartMs > LEARN_BIG_WORD_MS) {
        animateWordToCorner();
        drawWordSettled();
        learnPhase = LP_WORD_SETTLED;
        learnPhaseStartMs = now;
      }
      break;

    case LP_WORD_SETTLED: {
      int x, y;
      if (readTap(x, y)) {
        // Hit box is deliberately padded well beyond the drawn button --
        // resistive touch coordinates are noisy, and there is nothing else
        // tappable on this screen for a generous target to conflict with.
        const int PAD = 22;
        int bx = learnSpeakerBtnX(), by2 = learnSpeakerBtnY();
        bool hit = x >= bx - PAD && x <= bx + LEARN_SPK_W + PAD &&
                   y >= by2 - PAD && y <= by2 + LEARN_SPK_H + PAD;
        if (hit) {
          drawSpeakerButton(true);   // immediate visual ack -- it never felt like it registered
          learnSpeakWord();
          learnPhase = LP_SPEAKING;
          learnPhaseStartMs = now;
        } else if (y > tft.height() / 2) {
          // Tap well below the speaker button = "get me out of here".
          // Restricted to the lower half so a near-miss on the button
          // can't accidentally quit the word.
          learnReturnToClock(now, LEARN_POST_FEEDBACK_DWELL_MS);
          return;
        }
      }
      // No tap in time -- nag loop: clock for 2min, then re-show this same
      // word, repeating until it's actually engaged with.
      if (now - learnPhaseStartMs > LEARN_RETRY_MS) {
        learnRetryPending = true;
        learnPhase = LP_CLOCK;
        learnPhaseStartMs = now;
      }
      break;
    }

    case LP_SPEAKING: {
      // pollAudio() elsewhere in loop() drives gWav; wait for it to finish,
      // then hold LEARN_POST_SPEECH_WAIT_MS before moving on.
      static uint32_t finishedAt = 0;
      if (!(gWav && gWav->isRunning())) {
        if (finishedAt == 0) finishedAt = now;
        if (now - finishedAt > LEARN_POST_SPEECH_WAIT_MS) {
          finishedAt = 0;
          runLearningCountdown();
          learnHeardText = "";
          startLearningListen();
          drawListeningFrame();
          learnPhase = LP_LISTENING;
          learnPhaseStartMs = now;
        }
      }
      break;
    }

    case LP_LISTENING: {
      static uint32_t lastPoll = 0;
      static uint32_t lastPulse = 0;
      static String lastShownText;
      // ~15fps color-only update: smooth breathing rather than a toggle.
      if (now - lastPulse > 65) {
        lastPulse = now;
        const uint32_t PULSE_PERIOD_MS = 1600;
        drawListeningDot((float)(now % PULSE_PERIOD_MS) / PULSE_PERIOD_MS);
      }
      // Independent of anything the Pi says -- a listening turn is bounded.
      if (now - learnPhaseStartMs > LEARN_LISTEN_MAX_MS) {
        Serial.println("learning: listen turn timed out -> word screen");
        stopLearningListen();
        lastShownText = "";
        drawWordSettled();
        learnPhase = LP_WORD_SETTLED;
        learnPhaseStartMs = now;
        break;
      }

      if (now - lastPoll > 400) {
        lastPoll = now;
        String status = pollLearningListen();
        if (learnHeardText != lastShownText) {
          lastShownText = learnHeardText;
          drawListeningText(learnHeardText);
        }
        // Anything that isn't an active session ends the turn. Matching
        // only the two "expected" values was the actual stranding bug:
        // "idle" (the Pi's state after a service restart) and "" (a failed
        // poll) both fell through and waited forever.
        if (status == "no_speech" || status == "idle") {
          // Per spec: back to the same word+synonyms+example screen, not
          // the big-word intro -- the user already knows the word, they
          // just didn't say anything.
          lastShownText = "";
          drawWordSettled();
          learnPhase = LP_WORD_SETTLED;
          learnPhaseStartMs = now;
        } else if (status == "done") {
          lastShownText = "";
          drawThinking();
          esp_task_wdt_reset();
          ArduinoOTA.handle();
          delay(LEARN_PRE_FEEDBACK_WAIT_MS);
          submitLearningPractice(learnHeardText);
          drawLearningFeedback();
          learnPhase = LP_FEEDBACK;
          learnPhaseStartMs = now;
        }
      }
      break;
    }

    case LP_FEEDBACK:
      if (now - learnPhaseStartMs > LEARN_FEEDBACK_HOLD_MS) {
        learnPhase = LP_CLOCK;
        learnPhaseStartMs = now;
        learnClockDwellMs = LEARN_POST_FEEDBACK_DWELL_MS;
        drawClock();
      }
      break;
  }
}

// Entry point into Learning Mode -- resets its state machine to the idle
// clock. (Was a "Coming soon" placeholder; superseded now that the real
// flow is built -- see the LEARNING MODE section above.)
void enterLearningMode() {
  currentScreen = SCREEN_LEARNING;
  learnPhase = LP_CLOCK;
  learnPhaseStartMs = millis();
  learnRetryPending = false;
  learnClockDwellMs = LEARN_FIRST_WORD_DWELL_MS;
  learnHeardText = "";
  drawClock();
}

void setup() {
  // Reboot automatically if the main loop ever wedges (e.g. a dead audio
  // stream) — the board must recover on its own, it has no reset button
  // within reach once mounted.
  esp_task_wdt_init(45, true);
  esp_task_wdt_add(NULL);

  Serial.begin(115200);
  delay(300);
  Serial.println();
  Serial.println("=== CYD vocab display ===");
  Serial.printf("WiFi SSID target: %s\n", WIFI_SSID);
  Serial.println("Note: ESP32 is 2.4 GHz only (not 5 GHz).");

  // XIAO ESP32S3 camera feed arrives here -- receive-only, TX pin unused
  // (this board never sends anything back).
  Serial2.begin(921600, SERIAL_8N1, 22, -1);  // reliable over jumper wires; 3Mbps caused frame corruption

  forceBacklightOn();

  tft.init();
  tft.setRotation(3);  // was 1 -- flipped 180° per user report of upside-down display
  forceBacklightOn();

  // Short splash (less current spike than long full-bright fills)
  tft.fillScreen(TFT_RED);
  delay(200);
  tft.fillScreen(TFT_GREEN);
  delay(200);
  tft.fillScreen(COLOR_BG);
  ensureContentSprite();
  forceBacklightOn();

  TJpgDec.setJpgScale(1);
  TJpgDec.setSwapBytes(true);
  TJpgDec.setCallback(tjpgOutput);
  if (cameraJpegBuf == nullptr) {
    cameraJpegBuf = (uint8_t *)malloc(CAMERA_JPEG_MAX);
  }

  initTouch();

  if (String(WIFI_SSID).startsWith("FILL_ME_IN")) {
    drawMessage("Wi-Fi isn't set up yet\n\nAdd your network details,\nthen update me.", COLOR_ERROR, "error");
    Serial.println("ERROR: fill in include/wifi_config.h before use");
    return;
  }

  // Boot experience: logo splash, then Learning/Testing picker. Both are
  // pure on-device UI -- runs before WiFi so the robot feels alive the
  // instant it's powered on, not after a 25s connect timeout.
  runSplashScreen();
  // Set immediately (not just on WiFi success) so loop()'s reconnect-retry
  // path already knows which mode's "ready" screen to draw once it does
  // eventually connect.
  currentScreen = waitForModeSelection();

  drawMessage("Hello!\nConnecting to Wi-Fi...", TFT_CYAN, "idle");

  if (connectWifi()) {
    Serial.println("WiFi OK: " + WiFi.localIP().toString());
    MDNS.begin("esp32-vocab-display");
    refreshPiAddress(true);
    setupOta();
    initAudio();
    setupNtp();
    forceBacklightOn();
    if (currentScreen == SCREEN_LEARNING) {
      enterLearningMode();
    } else {
      enterTestingMode();
    }
  } else {
    Serial.println("WiFi FAILED");
    drawMessage("I can't reach Wi-Fi\n\nCheck the network,\nI'll keep trying.", COLOR_ERROR, "error");
  }
}

void loop() {
  esp_task_wdt_reset();

  // Keep backlight asserted; some boards drop it after WiFi radio activity.
  static uint32_t lastBl = 0;
  if (millis() - lastBl > 2000) {
    lastBl = millis();
    forceBacklightOn();
  }

  if (WiFi.status() != WL_CONNECTED) {
    static uint32_t lastAttempt = 0;
    if (millis() - lastAttempt > 8000) {
      lastAttempt = millis();
      drawMessage("Reconnecting\nto Wi-Fi...", TFT_YELLOW, "thinking");
      if (connectWifi()) {
        Serial.println("WiFi OK: " + WiFi.localIP().toString());
        MDNS.begin("esp32-vocab-display");
        setupOta();
        initAudio();
        setupNtp();
        forceBacklightOn();
        usingFallbackIp = false;
        if (currentScreen == SCREEN_LEARNING) {
          enterLearningMode();
        } else {
          enterTestingMode();
        }
      } else {
        drawMessage("Wi-Fi trouble\n\nCheck my power cable,\nI'll keep trying.", COLOR_ERROR, "error");
      }
    }
    delay(200);
    return;
  }

  // While speaking, dedicate the loop to audio — a blocking HTTP poll or
  // screen redraw here starves the DAC and causes crackling.
  if (gWav && gWav->isRunning()) {
    if (millis() - speechStartMs > SPEECH_MAX_MS) {
      Serial.println("audio: playback watchdog fired, stopping");
      stopSpeech();
    } else {
      pollAudio();
      return;
    }
  }

  ArduinoOTA.handle();

  if (currentScreen == SCREEN_LEARNING) {
    serviceLearningMode();
    return;
  }

  // --- Testing mode: the original full debug/sensor-check flow, untouched ---

  // Touch first — never let a slow display poll make the button feel dead.
  handleTouch();

  if (cameraMode) {
    // The XIAO free-runs over UART regardless of mode; just decode+draw
    // whatever's arrived on IO22.
    readNextCameraFrame();
    drawCameraDebugOverlay();  // TEMP -- remove once the feed is confirmed working
    return;
  }

  flushPendingCaption(false);

  static uint32_t lastPoll = 0;
  uint32_t now = millis();
  if (now - lastPoll >= POLL_INTERVAL_MS) {
    lastPoll = now;
    pollDisplayState();
  }
  flushPendingCaption(false);
  pollAudio();
}

bool tryNetwork(const char *ssid, const char *password, uint32_t timeoutMs) {
  Serial.printf("wifi: trying %s\n", ssid);
  WiFi.disconnect(true, true);
  delay(200);
  WiFi.begin(ssid, password);
  uint32_t startMs = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startMs < timeoutMs) {
    delay(300);
    Serial.print(".");
    forceBacklightOn();
  }
  Serial.println();
  return WiFi.status() == WL_CONNECTED;
}

bool connectWifi() {
  // Let 5V rail settle (important when powered from Pi USB).
  delay(1500);

  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  // Lower TX power reduces brownouts on weak USB supplies.
  WiFi.setTxPower(WIFI_POWER_11dBm);

  // 1) iPhone hotspot (Akash-2G)  2) Pi's own VocabRobot AP when offline
  const uint32_t slice = WIFI_TIMEOUT_MS / 2;
  if (tryNetwork(WIFI_SSID, WIFI_PASSWORD, slice)) {
    onHotspot = false;
    return true;
  }
  if (tryNetwork(HOTSPOT_SSID, HOTSPOT_PASSWORD, slice)) {
    onHotspot = true;
    Serial.println("wifi: connected to Pi hotspot");
    return true;
  }
  return false;
}

bool refreshPiAddress(bool force) {
  if (onHotspot) {
    cachedPiHost = HOTSPOT_PI_IP;
    usingFallbackIp = false;
    return true;
  }
  // Cache the resolved IP so every poll stays fast; re-resolve periodically
  // (and on demand) so roaming to an iPhone hotspot still finds the Pi.
  if (!force && cachedPiHost.length() > 0 && (millis() - lastPiResolveMs) < 20000) {
    return true;
  }
  lastPiResolveMs = millis();

  IPAddress ip = MDNS.queryHost("akash", 1500);
  if (ip != IPAddress(0, 0, 0, 0)) {
    cachedPiHost = ip.toString();
    usingFallbackIp = false;
    Serial.printf("pi: mDNS akash -> %s\n", cachedPiHost.c_str());
    return true;
  }

  if (cachedPiHost.length() == 0) {
    cachedPiHost = PI_IP_FALLBACK;
  }
  usingFallbackIp = true;
  Serial.printf("pi: mDNS miss, using %s\n", cachedPiHost.c_str());
  return false;
}

String piBaseUrl() {
  refreshPiAddress(false);
  return "http://" + cachedPiHost + ":" + String(PI_PORT);
}

void initAudio() {
  if (gOut) return;
  gOut = new AudioOutputI2S(0, AudioOutputI2S::INTERNAL_DAC);
  gOut->SetGain(1.0);
  gWav = new AudioGeneratorWAV();
  Serial.println("audio: internal DAC, speaker on GPIO 26");
}

void initTouch() {
  touchSPI.end();
  touchSPI.begin(XPT2046_SCK, XPT2046_MISO, XPT2046_MOSI, XPT2046_CS);
  touch.begin(touchSPI);
  touch.setRotation(3);  // kept in sync with tft.setRotation(3) above
}

void setupOta() {
  ArduinoOTA.setHostname("esp32-vocab-display");
  ArduinoOTA.onStart([]() {
    stopSpeech();
    drawMessage("Updating\nmy software...", TFT_YELLOW, "thinking");
  });
  ArduinoOTA.onEnd([]() {
    drawMessage("All updated!\nRestarting...", COLOR_PASS, "idle");
  });
  ArduinoOTA.onProgress([](unsigned int, unsigned int) {
    esp_task_wdt_reset();  // flashing takes longer than the watchdog window
  });
  ArduinoOTA.onError([](ota_error_t error) {
    Serial.printf("OTA error: %u\n", error);
    drawMessage("Update didn't finish\n\nI'll keep working\nas I was.", COLOR_ERROR, "error");
  });
  ArduinoOTA.begin();
  Serial.println("OTA ready (esp32-vocab-display.local)");
}

void stopSpeech() {
  if (gWav && gWav->isRunning()) gWav->stop();
  if (gBuff) {
    delete gBuff;
    gBuff = nullptr;
  }
  if (gHttp) {
    delete gHttp;
    gHttp = nullptr;
  }
  initTouch();
}

void playSpeechFromPi() {
  stopSpeech();
  String url = piBaseUrl() + "/speech.wav";
  Serial.println("audio: fetch " + url);
  gHttp = new AudioFileSourceHTTPStream(url.c_str());
  gBuff = new AudioFileSourceBuffer(gHttp, 16384);
  speechStartMs = millis();
  if (!gWav->begin(gBuff, gOut)) {
    Serial.println("audio: WAV begin failed");
    stopSpeech();
    initTouch();
    return;
  }
  // Keep DAC channel 1 (GPIO 25) free — it's the touch controller's SPI clock.
  i2s_set_dac_mode(I2S_DAC_CHANNEL_LEFT_EN);
}

void pollAudio() {
  if (gWav && gWav->isRunning()) {
    if (!gWav->loop()) {
      gWav->stop();
      if (gBuff) {
        delete gBuff;
        gBuff = nullptr;
      }
      if (gHttp) {
        delete gHttp;
        gHttp = nullptr;
      }
      initTouch();  // GPIO 25 was in DAC mode during playback
    }
  }
}

void pollDisplayState() {
  HTTPClient http;
  // Deliberately short, unlike the one-shot Learning Mode calls: this runs
  // ~16x/sec and blocks the main loop, so a long connect timeout would
  // freeze the UI whenever the Pi is briefly unreachable. It self-retries
  // constantly, so a dropped poll costs nothing.
  http.setConnectTimeout(600);
  http.setTimeout(500);
  String url = piBaseUrl() + "/display_state";
  http.begin(url);
  int code = http.GET();

  if (code != 200) {
    http.end();
    // Pi may have a new DHCP address after switching networks.
    static uint32_t lastFailResolve = 0;
    if (millis() - lastFailResolve > 5000) {
      lastFailResolve = millis();
      refreshPiAddress(true);
    }
    return;
  }

  String body = http.getString();
  http.end();

  String text = extractJsonString(body, "text");
  String state = extractJsonString(body, "state");
  bool recording = extractJsonInt(body, "recording") != 0;
  int speakSeq = extractJsonInt(body, "speak_seq");
  if (speakSeq > (int)lastSpeakSeq) {
    lastSpeakSeq = (uint32_t)speakSeq;
    playSpeechFromPi();
  } else if (speakSeq < (int)lastSpeakSeq) {
    // Pi app restarted and its counter reset — resync without playing.
    lastSpeakSeq = (uint32_t)speakSeq;
  }

  if (recording != lastRecording) {
    lastRecording = recording;
    drawButtons();
  }

  if (text == lastText && state == lastState) return;

  lastText = text;
  lastState = state;

  uint16_t color = COLOR_TEXT;
  if (state == "idle") color = COLOR_IDLE;
  else if (state == "thinking") color = COLOR_THINKING;
  else if (state == "error") color = COLOR_ERROR;
  else if (state == "pass") color = COLOR_PASS;
  else if (state == "fail") color = COLOR_FAIL;
  else if (state == "review") color = COLOR_REVIEW;
  else if (state == "new") color = COLOR_REVIEW;
  else if (state == "heard") color = tft.color565(100, 200, 255);
  else if (state == "live") color = tft.color565(100, 200, 255);

  drawMessage(text, color, state);
}

String extractJsonString(const String &json, const String &key) {
  String needle = "\"" + key + "\":\"";
  int start = json.indexOf(needle);
  if (start < 0) return "";
  start += needle.length();
  int end = json.indexOf("\"", start);
  if (end < 0) return "";
  String value = json.substring(start, end);
  value.replace("\\n", "\n");
  value.replace("\\\"", "\"");
  return value;
}

int extractJsonInt(const String &json, const String &key) {
  String needle = "\"" + key + "\":";
  int start = json.indexOf(needle);
  if (start < 0) return 0;
  start += needle.length();
  while (start < (int)json.length() && json[start] == ' ') start++;
  int end = start;
  while (end < (int)json.length() && (isDigit(json[end]) || json[end] == '-')) end++;
  if (end == start) return 0;
  return json.substring(start, end).toInt();
}

// Hand-drawn vector icons (basic shape primitives only -- no image assets
// to manage). Each draws centered on (cx, cy); bg is the button's own fill
// color, used for cut-out details like the camera lens hole.
enum ButtonIcon { ICON_MIC, ICON_CAMERA, ICON_ROTATE, ICON_HOME };

// v2 -- first pass looked weak/unclear at this size (thin 1px lines,
// gear teeth reading as noise). Redrawn bolder: thick filled shapes
// throughout, fewer small details, one clear distinguishing feature per
// icon (mic's thick stem+base, home's door cutout, rotate's arrowhead)
// instead of many fiddly ones.
void drawButtonIcon(ButtonIcon icon, int cx, int cy, uint16_t fg, uint16_t bg) {
  switch (icon) {
    case ICON_MIC:
      tft.fillRoundRect(cx - 6, cy - 13, 12, 18, 6, fg);  // capsule (bigger, rounder)
      tft.fillRect(cx - 2, cy + 5, 4, 7, fg);             // stem (thick, not a hairline)
      tft.fillRect(cx - 7, cy + 11, 14, 3, fg);           // base (thick)
      break;
    case ICON_CAMERA:
      tft.fillRoundRect(cx - 12, cy - 7, 24, 16, 3, fg);  // body
      tft.fillRect(cx - 5, cy - 11, 10, 5, fg);           // viewfinder bump
      tft.fillCircle(cx, cy + 1, 6, bg);                  // lens (cut-out)
      tft.drawCircle(cx, cy + 1, 6, fg);
      tft.drawCircle(cx, cy + 1, 5, fg);                  // thicker ring (two radii)
      break;
    case ICON_ROTATE:
      // Sweep/rotation symbol for the servo test -- a thick ring broken by
      // one arrowhead, reading as "spins/sweeps" without gear-tooth clutter.
      tft.drawCircle(cx, cy, 9, fg);
      tft.drawCircle(cx, cy, 8, fg);  // thicken the ring
      tft.fillTriangle(cx + 10, cy - 7, cx + 15, cy - 1, cx + 4, cy - 2, fg);  // arrowhead
      break;
    case ICON_HOME:
      tft.fillTriangle(cx - 11, cy - 1, cx, cy - 12, cx + 11, cy - 1, fg);  // roof (bigger)
      tft.fillRect(cx - 8, cy - 1, 16, 12, fg);                            // walls (bigger)
      tft.fillRect(cx - 3, cy + 3, 6, 8, bg);                              // door cutout
      break;
  }
}

void drawButtons() {
  // Clear the FULL bar first -- individual button fillRoundRect() calls
  // only ever painted their own rect, never the bar's background, so any
  // pixels in the gaps/margins around them (or from a previous layout,
  // e.g. the old 3-button bar before Home was added) were never actually
  // overwritten and stayed visible as stray color behind the buttons.
  int barTop = tft.height() - BTN_BAR_H;
  tft.fillRect(0, barTop, tft.width(), BTN_BAR_H, COLOR_BG);

  bool recording = lastRecording;
  int by = tft.height() - BTN_BAR_H + BTN_MARGIN;
  int bh = BTN_BAR_H - (BTN_MARGIN * 2);
  if (by + bh > tft.height() - 2) bh = tft.height() - 2 - by;
  if (bh < 26) bh = 26;
  int gap = 6;
  int bw = (tft.width() - (BTN_MARGIN * 2) - gap * 3) / 4;

  // 1st: Listen / Stop (disabled look while camera is open)
  uint16_t leftFill = cameraMode      ? tft.color565(45, 45, 45)
                       : recording    ? tft.color565(160, 50, 50)
                                      : tft.color565(30, 90, 160);
  tft.fillRoundRect(BTN_MARGIN, by, bw, bh, 8, leftFill);
  drawButtonIcon(ICON_MIC, BTN_MARGIN + bw / 2, by + bh / 2, TFT_WHITE, leftFill);

  // 2nd: Camera / Close (grayed out and inert when the XIAO isn't wired in)
  uint16_t midFill = !cameraAvailable ? tft.color565(45, 45, 45)
                      : cameraMode    ? tft.color565(160, 50, 50)
                                      : tft.color565(40, 120, 70);
  int mx = BTN_MARGIN + bw + gap;
  tft.fillRoundRect(mx, by, bw, bh, 8, midFill);
  drawButtonIcon(ICON_CAMERA, mx + bw / 2, by + bh / 2, TFT_WHITE, midFill);

  // 3rd: Servo test (disabled look while camera is open or mid-test)
  uint16_t rightFill = (cameraMode || servoTesting) ? tft.color565(45, 45, 45)
                                                     : tft.color565(150, 110, 30);
  int rx = mx + bw + gap;
  tft.fillRoundRect(rx, by, bw, bh, 8, rightFill);
  drawButtonIcon(ICON_ROTATE, rx + bw / 2, by + bh / 2, TFT_WHITE, rightFill);

  // 4th: Home -- always available, even mid-camera or mid-servo-test, so
  // there's always a way out back to the Learning/Testing picker.
  uint16_t homeFill = tft.color565(90, 60, 130);
  int hx = rx + bw + gap;
  tft.fillRoundRect(hx, by, bw, bh, 8, homeFill);
  drawButtonIcon(ICON_HOME, hx + bw / 2, by + bh / 2, TFT_WHITE, homeFill);

  tft.setTextDatum(TL_DATUM);
  lastButtonLabel = "mic/camera/gear/home";  // Serial-log only, nothing on screen now
  buttonsDrawn = true;
}

// The XIAO now sends HQVGA (240x176) natively -- close enough to the
// display's content area that no software upscaling is needed. (2x-
// upscaling a smaller QQVGA source was tried and looked blocky/blurry
// with no real detail gained, plus cost 4x the SPI push time.)
bool tjpgOutput(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t *bitmap) {
  // Keep decoded tiles inside the content area (above the button bar).
  int maxY = tft.height() - BTN_BAR_H;
  if (y >= maxY) return 1;
  if ((int)y + (int)h > maxY) {
    h = (uint16_t)(maxY - y);
  }
  if (h == 0 || w == 0) return 1;
  tft.pushImage(x, y, w, h, bitmap);
  return 1;
}

// Reads one JPEG frame from the XIAO ESP32S3 over UART (IO22). Wire format:
// 0xAA 0x55 sync, 4-byte big-endian length, then that many JPEG bytes.
// The XIAO free-runs continuously (this link is one-directional -- there's
// no way to tell it to start/stop), so this just hunts for the sync marker
// and drains whatever's arrived. If more frames are already queued up by
// the time one finishes, we're behind real-time -- skip those and jump to
// the freshest one instead of letting display lag grow, bounded so a big
// backlog can't starve other loop() work.
// TEMP diagnostics -- shown on-screen in camera mode so we can see what's
// happening without a USB/serial connection to this board.
uint32_t camDbgBytes = 0;
uint32_t camDbgFrames = 0;
uint32_t camDbgErrors = 0;
String camDbgLastErr = "none yet";

bool readNextCameraFrame() {
  if (cameraJpegBuf == nullptr) return false;

  const int MAX_SKIP = 3;
  size_t got = 0;
  for (int skip = 0; skip <= MAX_SKIP; skip++) {
    uint32_t start = millis();
    int syncState = 0;
    while (syncState < 2) {
      if (millis() - start > 1500) {
        camDbgErrors++;
        camDbgLastErr = "sync timeout (no bytes)";
        return false;  // nothing arriving
      }
      if (!Serial2.available()) {
        delay(1);
        continue;
      }
      uint8_t b = Serial2.read();
      camDbgBytes++;
      if (syncState == 0) {
        syncState = (b == 0xAA) ? 1 : 0;
      } else {
        syncState = (b == 0x55) ? 2 : (b == 0xAA ? 1 : 0);
      }
    }

    uint8_t lenBytes[4];
    size_t lenGot = 0;
    start = millis();
    while (lenGot < 4) {
      if (millis() - start > 1000) {
        camDbgErrors++;
        camDbgLastErr = "length-byte timeout";
        return false;
      }
      if (Serial2.available()) {
        lenBytes[lenGot++] = Serial2.read();
        camDbgBytes++;
      } else {
        delay(1);
      }
    }
    uint32_t frameLen = ((uint32_t)lenBytes[0] << 24) | ((uint32_t)lenBytes[1] << 16) |
                        ((uint32_t)lenBytes[2] << 8) | lenBytes[3];
    if (frameLen == 0 || frameLen > CAMERA_JPEG_MAX) {
      camDbgErrors++;
      camDbgLastErr = "bad length " + String(frameLen);
      Serial.printf("camera: bad frame length %u -- resyncing\n", (unsigned)frameLen);
      continue;  // hunt for the next sync marker instead of bailing out
    }

    got = 0;
    start = millis();
    while (got < frameLen) {
      if (millis() - start > 2000) {
        camDbgErrors++;
        camDbgLastErr = "payload timeout " + String(got) + "/" + String(frameLen);
        return false;
      }
      size_t avail = Serial2.available();
      if (avail) {
        size_t n = Serial2.readBytes(cameraJpegBuf + got, min(avail, (size_t)frameLen - got));
        got += n;
        camDbgBytes += n;
      } else {
        delay(1);
      }
    }

    if (skip < MAX_SKIP && Serial2.available() > 512) {
      continue;  // already behind -- discard this one, grab the next
    }
    break;
  }

  camDbgFrames++;
  TJpgDec.drawJpg(0, 0, cameraJpegBuf, got);
  return true;
}

// Only draws when frames aren't coming through -- during normal operation
// this cost nothing extra (the SPI text draw was itself slow enough to
// disrupt the UART timing when it ran every frame).
void drawCameraDebugOverlay() {
  if (camDbgFrames > 0) return;  // it's working -- stay out of the way
  static uint32_t lastDrawMs = 0;
  if (millis() - lastDrawMs < 500) return;
  lastDrawMs = millis();
  String line1 = "bytes:" + String(camDbgBytes) + " frames:" + String(camDbgFrames) +
                 " err:" + String(camDbgErrors);
  tft.fillRect(0, 0, tft.width(), 34, TFT_BLACK);
  tft.setTextDatum(TL_DATUM);
  tft.setFreeFont(&FreeSans9pt7b);
  tft.setTextColor(TFT_YELLOW, TFT_BLACK);
  tft.setCursor(4, 4);
  tft.drawString(line1, 4, 4);
  tft.drawString(camDbgLastErr, 4, 18);
}

void fireCameraButton() {
  if (!cameraAvailable) return;  // XIAO not wired in -- button is inert
  static uint32_t lastCamBtnMs = 0;
  if (millis() - lastCamBtnMs < 400) return;
  lastCamBtnMs = millis();

  if (cameraMode) {
    cameraMode = false;
    drawButtons();
    drawMessage("Ready\n\nTap Listen\nto speak", COLOR_IDLE, "idle");
    lastText = "";
    lastState = "";
    return;
  }

  // Entering camera mode — stop listening first if needed.
  if (lastRecording) {
    lastRecording = false;
    HTTPClient httpStop;
    httpStop.setConnectTimeout(3000);
    httpStop.setTimeout(600);
    httpStop.begin(piBaseUrl() + "/stop_listen");
    httpStop.POST("");
    httpStop.end();
  }
  stopSpeech();

  // Video now comes straight from the XIAO ESP32S3 over UART (IO22) --
  // it free-runs continuously, so there's nothing to start/stop on the Pi.
  cameraMode = true;
  camDbgBytes = 0;
  camDbgFrames = 0;
  camDbgErrors = 0;
  camDbgLastErr = "none yet";
  pendingCaptionDirty = false;
  tft.fillRect(0, 0, tft.width(), tft.height() - BTN_BAR_H, COLOR_BG);
  drawButtons();
}

// The SG90 is wired to the Pi's GPIO, not this board -- so the Servo button
// just asks the Pi to run its sweep test and reports back what happened,
// the same pattern as the Camera button's /start_camera call.
void fireServoButton() {
  static uint32_t lastServoBtnMs = 0;
  if (millis() - lastServoBtnMs < 400 || servoTesting) return;
  lastServoBtnMs = millis();
  servoTesting = true;
  drawButtons();

  drawMessage("Servo test\n\nAsking the Pi to sweep\nthe servo (GPIO18)...", COLOR_THINKING, "thinking");

  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(4000);
  http.begin(piBaseUrl() + "/test_servo");
  int code = http.POST("");
  String body = http.getString();
  http.end();
  Serial.printf("touch: Servo -> HTTP %d: %s\n", code, body.c_str());

  if (code == 200) {
    drawMessage(
        "Servo test done\n\nDid the arm move?\nWired to Pi GPIO18",
        COLOR_PASS, "pass");
  } else {
    drawMessage(
        "Servo test failed\n\nCheck the Pi's servo_control\nmodule / GPIO18 wiring.",
        COLOR_ERROR, "error");
  }
  delay(1800);
  servoTesting = false;
  drawButtons();
  drawMessage("Ready\n\nTap Listen\nto speak", COLOR_IDLE, "idle");
  lastText = "";
  lastState = "";
}

// Escape hatch back to the Learning/Testing picker. Works from any testing-
// mode state, including mid-camera -- cleans up whatever was active first
// (stop an in-progress listen session, close the camera feed, stop any
// speech), then reuses waitForModeSelection() (already blocking-safe, same
// function setup() calls at boot). WiFi is already connected at this point
// so there's no need to redo that part, just route straight to whichever
// mode's "ready" screen was picked.
void fireHomeButton() {
  static uint32_t lastHomeBtnMs = 0;
  if (millis() - lastHomeBtnMs < 400) return;
  lastHomeBtnMs = millis();

  if (lastRecording) {
    lastRecording = false;
    HTTPClient httpStop;
    httpStop.setConnectTimeout(3000);
    httpStop.setTimeout(600);
    httpStop.begin(piBaseUrl() + "/stop_listen");
    httpStop.POST("");
    httpStop.end();
  }
  cameraMode = false;
  stopSpeech();
  goHome();
}

// Same sequence as the initial boot: logo splash, then the picker -- Home
// is meant to feel like going back to the start, not just to the picker
// screen.
void goHome() {
  runSplashScreen();
  AppScreen chosen = waitForModeSelection();
  if (chosen == SCREEN_LEARNING) {
    enterLearningMode();
  } else {
    enterTestingMode();
  }
}

void fireListenButton() {
  static uint32_t lastBtnMs = 0;
  if (millis() - lastBtnMs < 400) return;
  lastBtnMs = millis();

  if (cameraMode) return;  // Listen disabled while streaming

  bool stopping = lastRecording;
  lastRecording = !stopping;
  drawButtons();
  if (stopping) {
    followLatest = true;
    scrollOffset = 0;
    drawMessage("Stopping...", COLOR_REVIEW, "live");
  } else {
    followLatest = true;
    scrollOffset = 0;
    drawMessage("Listening...", COLOR_REVIEW, "live");
  }
  lastText = "";
  lastState = "live";

  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(600);
  http.begin(piBaseUrl() + (stopping ? "/stop_listen" : "/start_listen"));
  int code = http.POST("");
  http.end();
  Serial.printf("touch: %s -> HTTP %d\n", stopping ? "Stop" : "Listen", code);

  if (!stopping && code != 200) {
    lastRecording = false;
    drawButtons();
    drawMessage("Ready\n\nTap Listen\nto speak", COLOR_IDLE, "idle");
    lastText = "";
  }
}

void handleTouch() {
  bool pressed = touch.touched();
  if (!pressed) {
    if (touchDown && !touchDragged) {
      // Tap (not a drag): button bar — Listen | Camera | Servo | Home, quarters.
      if (touchStartY >= (int)tft.height() - BTN_BAR_H - 8) {
        int quarter = tft.width() / 4;
        if (touchStartX < quarter) {
          fireListenButton();
        } else if (touchStartX < quarter * 2) {
          fireCameraButton();
        } else if (touchStartX < quarter * 3) {
          fireServoButton();
        } else {
          fireHomeButton();
        }
      }
    }
    touchDown = false;
    touchDragged = false;
    return;
  }

  TS_Point p = touch.getPoint();
  int x = map(p.x, 200, 3700, 0, tft.width());
  int y = map(p.y, 240, 3800, 0, tft.height());
  x = constrain(x, 0, tft.width() - 1);
  y = constrain(y, 0, tft.height() - 1);

  if (!touchDown) {
    touchDown = true;
    touchDragged = false;
    touchStartX = x;
    touchStartY = y;
    touchLastY = y;
    return;
  }

  // Button-bar taps don't compete with any drag gesture (only the caption
  // area above scrolls), and resistive touch panels are noisy enough near
  // the screen edges that ordinary finger jitter during a tap can exceed a
  // tight threshold and get misclassified as a drag -- which then
  // suppresses the button press entirely. Much more tolerance there.
  bool startedInButtonBar = touchStartY >= (int)tft.height() - BTN_BAR_H - 8;
  int dragThresh = startedInButtonBar ? DRAG_THRESH_PX * 3 : DRAG_THRESH_PX;

  int totalDy = y - touchStartY;
  if (abs(totalDy) >= dragThresh || abs(x - touchStartX) >= dragThresh) {
    touchDragged = true;
  }

  // Drag on the caption area to scroll history (not in camera mode).
  if (!cameraMode && touchDragged && touchStartY < (int)tft.height() - BTN_BAR_H) {
    int dy = y - touchLastY;
    if (abs(dy) >= BODY_LINE_H / 2) {
      int steps = dy / (BODY_LINE_H / 2);
      // Finger moves down → reveal older lines above → increase scrollOffset.
      scrollOffset += steps;
      int vis = visibleLineCapacity();
      int maxScroll = captionLineCount - vis;
      if (maxScroll < 0) maxScroll = 0;
      if (scrollOffset < 0) scrollOffset = 0;
      if (scrollOffset > maxScroll) scrollOffset = maxScroll;
      followLatest = (scrollOffset == 0);
      touchLastY = y;
      repaintCaptionNow();
    }
  }
}

void drawMessage(const String &text, uint16_t color, const String &state) {
  forceBacklightOn();

  // Live captions: compose off-screen, blit once (no blink).
  if (state == "live" || state == "pass" || state == "heard") {
    queueCaption(text, color);
    if (!buttonsDrawn) drawButtons();
    return;
  }

  // Non-live screens: still use the sprite so Ready/errors don't flash either.
  pendingCaptionDirty = false;
  followLatest = true;
  scrollOffset = 0;
  String shown = text;
  int split = text.indexOf("\n\n");
  if (split > 0) {
    // Prefer the body for Ready-style two-part messages; keep header+body.
    shown = text;
  }
  paintCaptionToSprite(shown, color);
  drawButtons();  // always redraw button after sprite (sprite covers content only)
}
