#include <WiFi.h>
#include <Wire.h>
#include <Adafruit_AMG88xx.h>
#include <WebSocketsServer.h>

// ============================================================================
// HOTSPOT / WI-FI STATION CONFIGURATION
// Replace with your phone/laptop hotspot SSID and password.
// After flashing, open Serial Monitor (115200 baud) to see the assigned IP.
// ============================================================================
const char* HOTSPOT_SSID = "abhi";
const char* HOTSPOT_PASS = "27112007";

// ESP32-CAM MJPEG stream URL (update with your ESP32-CAM's hotspot IP)
const char* CAM_URL = "http://192.168.1.101:81/stream";

// ============================================================================
// PIN DEFINITIONS (ESP32-S3-DevKitC-1)
// ============================================================================
#define I2C_SDA_PIN 8
#define I2C_SCL_PIN 9
#define FLASH_LED_PIN 4  // Optional external LED/MOSFET trigger for FLASH_ON/OFF

// ============================================================================
// GLOBALS
// ============================================================================
Adafruit_AMG88xx amg;
WebSocketsServer webSocket = WebSocketsServer(81);

float pixels[AMG88xx_PIXEL_ARRAY_SIZE];
unsigned long lastSampleMs = 0;
unsigned long lastSerialPrintMs = 0;
const unsigned long SAMPLE_INTERVAL_MS = 100; // 10 Hz

void onWebSocketEvent(uint8_t num, WStype_t type, uint8_t* payload, size_t length) {
  switch (type) {
    case WStype_CONNECTED: {
      IPAddress ip = webSocket.remoteIP(num);
      Serial.printf("[WS] Client #%u connected from %s\n", num, ip.toString().c_str());
      break;
    }
    case WStype_DISCONNECTED:
      Serial.printf("[WS] Client #%u disconnected\n", num);
      break;
    case WStype_TEXT: {
      String cmd = String((char*)payload).substring(0, length);
      cmd.trim();
      if (cmd == "FLASH_ON") {
        digitalWrite(FLASH_LED_PIN, HIGH);
        Serial.println("[CMD] FLASH_ON");
      } else if (cmd == "FLASH_OFF") {
        digitalWrite(FLASH_LED_PIN, LOW);
        Serial.println("[CMD] FLASH_OFF");
      }
      break;
    }
    default:
      break;
  }
}

void scanI2C() {
  Serial.printf("[I2C] Scanning SDA=GPIO%d, SCL=GPIO%d...\n", I2C_SDA_PIN, I2C_SCL_PIN);
  byte count = 0;
  for (byte addr = 1; addr < 127; addr++) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      Serial.printf("[I2C] Found device at 0x%02X\n", addr);
      count++;
    }
  }
  if (count == 0) {
    Serial.println("[I2C] No I2C devices found. Check wiring (3.3V, GND, SDA, SCL).");
  }
}

void setup() {
  Serial.begin(115200);
  delay(500);

  pinMode(FLASH_LED_PIN, OUTPUT);
  digitalWrite(FLASH_LED_PIN, LOW);

  // Initialize I2C for AMG8833 at 100 kHz (reliable for jumper wires)
  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN);
  Wire.setClock(100000);

  scanI2C();

  // Try both default 0x69 and alternate 0x68 AMG8833 I2C addresses
  bool found = amg.begin(0x69, &Wire);
  if (!found) {
    found = amg.begin(0x68, &Wire);
    if (found) {
      Serial.println("[OK] AMG8833 initialized at alternate address 0x68.");
    }
  } else {
    Serial.println("[OK] AMG8833 initialized at address 0x69.");
  }

  while (!found) {
    Serial.printf("[ERR] AMG8833 not found on SDA=GPIO%d, SCL=GPIO%d! Retrying in 3s...\n",
                  I2C_SDA_PIN, I2C_SCL_PIN);
    delay(3000);
    scanI2C();
    found = amg.begin(0x69, &Wire) || amg.begin(0x68, &Wire);
  }

  // Connect to phone/laptop Hotspot (Station Mode) with Wi-Fi sleep disabled
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(HOTSPOT_SSID, HOTSPOT_PASS);
  Serial.printf("[WIFI] Connecting to %s", HOTSPOT_SSID);
  while (WiFi.status() != WL_CONNECTED) {
    delay(400);
    Serial.print(".");
  }
  Serial.println();
  Serial.print("[WIFI] Connected! ESP32-S3 IP: ");
  Serial.println(WiFi.localIP());

  // Start WebSocket server on port 81
  webSocket.begin();
  webSocket.onEvent(onWebSocketEvent);
  Serial.printf("[WS] Server listening on ws://%s:81/ws\n", WiFi.localIP().toString().c_str());

  delay(100); // Allow AMG8833 sensor to settle
}

void loop() {
  webSocket.loop();

  unsigned long now = millis();
  if (now - lastSampleMs >= SAMPLE_INTERVAL_MS) {
    lastSampleMs = now;

    amg.readPixels(pixels);

    float minT = 999.0f;
    float maxT = -999.0f;
    for (int i = 0; i < 64; i++) {
      if (pixels[i] < minT) minT = pixels[i];
      if (pixels[i] > maxT) maxT = pixels[i];
    }
    // Average of the 4 center pixels (indices 27, 28, 35, 36)
    float centerT = (pixels[27] + pixels[28] + pixels[35] + pixels[36]) * 0.25f;

    // Build compact JSON payload expected by ai_fusion_server.py and ws-client.js
    String json;
    json.reserve(640);
    json += "{\"cam_url\":\"";
    json += CAM_URL;
    json += "\",\"thermal\":[";
    for (int i = 0; i < 64; i++) {
      json += String(pixels[i], 2);
      if (i < 63) json += ',';
    }
    json += "],\"min\":";
    json += String(minT, 2);
    json += ",\"max\":";
    json += String(maxT, 2);
    json += ",\"center\":";
    json += String(centerT, 2);
    json += "}";

    webSocket.broadcastTXT(json);

    // Also print live sensor readings over USB Serial every 500 ms for direct USB testing
    if (now - lastSerialPrintMs >= 500) {
      lastSerialPrintMs = now;
      Serial.printf("[AMG8833 USB] MIN: %.2f C | CENTER: %.2f C | MAX: %.2f C\n", minT, centerT, maxT);
    }
  }
}
