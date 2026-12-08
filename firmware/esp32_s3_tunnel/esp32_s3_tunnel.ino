#include <WiFi.h>
#include <Wire.h>
#include <ESPAsyncWebServer.h>
#include <esp32tunnel.h>
#include <Adafruit_AMG88xx.h>
#include <ArduinoJson.h>

// ============================================================================
// WI-FI HOTSPOT / ROUTER CONFIGURATION (2.4 GHz)
// ============================================================================
const char* WIFI_SSID = "abhi";
const char* WIFI_PASS = "27112007";

// ============================================================================
// PIN DEFINITIONS (ESP32-S3-DevKitC-1)
// ============================================================================
#define I2C_SDA_PIN   8
#define I2C_SCL_PIN   9
#define FLASH_LED_PIN 4  // Optional external LED / MOSFET trigger

AsyncWebServer server(80);
Adafruit_AMG88xx amg;
float pixels[AMG88xx_PIXEL_ARRAY_SIZE];

void setup() {
  Serial.begin(115200);
  delay(300);

  pinMode(FLASH_LED_PIN, OUTPUT);
  digitalWrite(FLASH_LED_PIN, LOW);

  // Initialize I2C for AMG8833 (try 0x69 and alternate 0x68)
  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN);
  Wire.setClock(100000);
  if (!amg.begin(0x69, &Wire) && !amg.begin(0x68, &Wire)) {
    Serial.println("[ERR] AMG8833 not found! Check SDA=GPIO8, SCL=GPIO9, 3.3V, GND.");
    while (1) delay(500);
  }
  Serial.println("[OK] AMG8833 initialized.");

  // Connect Wi-Fi with power sleep disabled for lowest latency
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("[WIFI] Connecting to %s", WIFI_SSID);
  while (WiFi.status() != WL_CONNECTED) {
    delay(400);
    Serial.print(".");
  }
  Serial.println();
  Serial.print("[WIFI] Local IP: ");
  Serial.println(WiFi.localIP());

  // Global CORS headers for public tunnel access
  DefaultHeaders::Instance().addHeader("Access-Control-Allow-Origin", "*");
  DefaultHeaders::Instance().addHeader("Access-Control-Allow-Methods", "GET, OPTIONS");
  DefaultHeaders::Instance().addHeader("Access-Control-Allow-Headers", "*");
  DefaultHeaders::Instance().addHeader("Cache-Control", "no-store");

  // GET /thermal -> { thermal: [64 floats], min, max, center }
  server.on("/thermal", HTTP_GET, [](AsyncWebServerRequest* request) {
    amg.readPixels(pixels);

    float minT = 999.0f;
    float maxT = -999.0f;
    for (int i = 0; i < 64; i++) {
      if (pixels[i] < minT) minT = pixels[i];
      if (pixels[i] > maxT) maxT = pixels[i];
    }
    float centerT = (pixels[27] + pixels[28] + pixels[35] + pixels[36]) * 0.25f;

    JsonDocument doc;
    JsonArray arr = doc["thermal"].to<JsonArray>();
    for (int i = 0; i < 64; i++) {
      arr.add(roundf(pixels[i] * 100.0f) / 100.0f);
    }
    doc["min"] = roundf(minT * 100.0f) / 100.0f;
    doc["max"] = roundf(maxT * 100.0f) / 100.0f;
    doc["center"] = roundf(centerT * 100.0f) / 100.0f;

    String out;
    serializeJson(doc, out);
    request->send(200, "application/json", out);
  });

  // GET /flash?state=1 or state=0
  server.on("/flash", HTTP_GET, [](AsyncWebServerRequest* request) {
    if (request->hasParam("state")) {
      String st = request->getParam("state")->value();
      bool on = (st == "1" || st == "true" || st == "on");
      digitalWrite(FLASH_LED_PIN, on ? HIGH : LOW);
      request->send(200, "application/json", on ? "{\"flash\":1}" : "{\"flash\":0}");
      return;
    }
    request->send(400, "application/json", "{\"error\":\"Missing state param\"}");
  });

  server.begin();
  Serial.printf("[LOCAL] Thermal JSON ready at http://%s/thermal\n", WiFi.localIP().toString().c_str());

  // Start public tunnel via esp32-tunnel (OPENPORT)
  Serial.println("[TUNNEL] Starting OPENPORT tunnel...");
  tunnelSetup(OPENPORT);
}

void loop() {
  tunnelLoop();
  static bool shown = false;
  static unsigned long lastWaitMs = 0;

  if (!shown && tunnelReady()) {
    shown = true;
    Serial.print("PUBLIC S3 THERMAL URL: ");
    Serial.print(tunnelURL());
    Serial.println("/thermal");
  } else if (!shown && millis() - lastWaitMs >= 3000) {
    lastWaitMs = millis();
    Serial.printf("[TUNNEL] Connecting to OPENPORT... (Local fallback: http://%s/thermal)\n",
                  WiFi.localIP().toString().c_str());
  }
}
