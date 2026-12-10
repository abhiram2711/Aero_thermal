#include "esp_camera.h"
#include "esp_http_server.h"
#include <WiFi.h>

// ============================================================================
// HOTSPOT CONFIGURATION (Match your phone/laptop 2.4 GHz hotspot)
// ============================================================================
const char* HOTSPOT_SSID = "abhi";
const char* HOTSPOT_PASS = "27112007";

// ============================================================================
// AI-THINKER ESP32-CAM PINOUT
// ============================================================================
#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27
#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22
#define FLASH_LED_GPIO     4

#define PART_BOUNDARY "123456789000000000000987654321"
static const char* _STREAM_CONTENT_TYPE = "multipart/x-mixed-replace;boundary=" PART_BOUNDARY;
static const char* _STREAM_BOUNDARY = "\r\n--" PART_BOUNDARY "\r\n";
static const char* _STREAM_PART = "Content-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n";

httpd_handle_t stream_httpd = NULL;

static esp_err_t stream_handler(httpd_req_t* req) {
  camera_fb_t* fb = NULL;
  esp_err_t res = ESP_OK;
  char part_buf[64];

  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  res = httpd_resp_set_type(req, _STREAM_CONTENT_TYPE);
  if (res != ESP_OK) return res;

  while (true) {
    fb = esp_camera_fb_get();
    if (!fb) {
      Serial.println("[CAM] Frame capture failed");
      res = ESP_FAIL;
    } else {
      size_t hlen = snprintf(part_buf, sizeof(part_buf), _STREAM_PART, fb->len);
      res = httpd_resp_send_chunk(req, _STREAM_BOUNDARY, strlen(_STREAM_BOUNDARY));
      if (res == ESP_OK) res = httpd_resp_send_chunk(req, part_buf, hlen);
      if (res == ESP_OK) res = httpd_resp_send_chunk(req, (const char*)fb->buf, fb->len);
      esp_camera_fb_return(fb);
    }
    if (res != ESP_OK) break;
  }
  return res;
}

static esp_err_t flash_handler(httpd_req_t* req) {
  char query[32];
  char state_val[8];
  bool on = false;
  if (httpd_req_get_url_query_str(req, query, sizeof(query)) == ESP_OK) {
    if (httpd_query_key_value(query, "state", state_val, sizeof(state_val)) == ESP_OK) {
      on = (strcmp(state_val, "1") == 0 || strcmp(state_val, "true") == 0);
    }
  }
  digitalWrite(FLASH_LED_GPIO, on ? HIGH : LOW);
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  httpd_resp_set_type(req, "application/json");
  return httpd_resp_sendstr(req, on ? "{\"flash\":1}" : "{\"flash\":0}");
}

void startStreamServer() {
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.server_port = 81;

  httpd_uri_t stream_uri = {
    .uri       = "/stream",
    .method    = HTTP_GET,
    .handler   = stream_handler,
    .user_ctx  = NULL
  };

  httpd_uri_t flash_uri = {
    .uri       = "/flash",
    .method    = HTTP_GET,
    .handler   = flash_handler,
    .user_ctx  = NULL
  };

  httpd_uri_t res_uri = {
    .uri       = "/res",
    .method    = HTTP_GET,
    .handler   = [](httpd_req_t* req) -> esp_err_t {
      char query[32], val[16];
      framesize_t fs = FRAMESIZE_HD;
      if (httpd_req_get_url_query_str(req, query, sizeof(query)) == ESP_OK &&
          httpd_query_key_value(query, "size", val, sizeof(val)) == ESP_OK) {
        if (strcmp(val, "vga") == 0) fs = FRAMESIZE_VGA;
        else if (strcmp(val, "svga") == 0) fs = FRAMESIZE_SVGA;
        else if (strcmp(val, "xga") == 0) fs = FRAMESIZE_XGA;
        else if (strcmp(val, "hd") == 0) fs = FRAMESIZE_HD;
        else if (strcmp(val, "uxga") == 0) fs = FRAMESIZE_UXGA;
      }
      sensor_t* s = esp_camera_sensor_get();
      int rc = s ? s->set_framesize(s, fs) : -1;
      httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
      httpd_resp_set_type(req, "application/json");
      return httpd_resp_sendstr(req, rc == 0 ? "{\"ok\":true}" : "{\"ok\":false}");
    },
    .user_ctx  = NULL
  };

  if (httpd_start(&stream_httpd, &config) == ESP_OK) {
    httpd_register_uri_handler(stream_httpd, &stream_uri);
    httpd_register_uri_handler(stream_httpd, &flash_uri);
    httpd_register_uri_handler(stream_httpd, &res_uri);
    Serial.printf("[CAM] MJPEG stream ready at http://%s:81/stream\n", WiFi.localIP().toString().c_str());
  } else {
    Serial.println("[ERR] Failed to start HTTP stream server");
  }
}

void setup() {
  Serial.begin(115200);
  delay(300);

  pinMode(FLASH_LED_GPIO, OUTPUT);
  digitalWrite(FLASH_LED_GPIO, LOW);

  camera_config_t config;
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer   = LEDC_TIMER_0;
  config.pin_d0       = Y2_GPIO_NUM;
  config.pin_d1       = Y3_GPIO_NUM;
  config.pin_d2       = Y4_GPIO_NUM;
  config.pin_d3       = Y5_GPIO_NUM;
  config.pin_d4       = Y6_GPIO_NUM;
  config.pin_d5       = Y7_GPIO_NUM;
  config.pin_d6       = Y8_GPIO_NUM;
  config.pin_d7       = Y9_GPIO_NUM;
  config.pin_xclk     = XCLK_GPIO_NUM;
  config.pin_pclk     = PCLK_GPIO_NUM;
  config.pin_vsync    = VSYNC_GPIO_NUM;
  config.pin_href     = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn     = PWDN_GPIO_NUM;
  config.pin_reset    = RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;
  config.frame_size   = FRAMESIZE_HD;  // 1280x720 (use /res?size=xga|svga|vga to adjust)
  config.jpeg_quality = 14;
  config.fb_count     = 2;
  config.grab_mode    = CAMERA_GRAB_LATEST;

  if (esp_camera_init(&config) != ESP_OK) {
    Serial.println("[ERR] Camera init failed! Check ribbon cable and AI-Thinker board selection.");
    while (true) delay(1000);
  }

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(HOTSPOT_SSID, HOTSPOT_PASS);
  Serial.printf("[WIFI] Connecting to %s", HOTSPOT_SSID);
  while (WiFi.status() != WL_CONNECTED) {
    delay(400);
    Serial.print(".");
  }
  Serial.println();
  Serial.print("[WIFI] ESP32-CAM IP: ");
  Serial.println(WiFi.localIP());

  startStreamServer();
}

void loop() {
  delay(1000);
}
