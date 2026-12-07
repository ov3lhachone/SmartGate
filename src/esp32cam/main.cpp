// ESP32-CAM (AI Thinker) - MJPEG streaming over Wi-Fi
//   http://<ip>/capture            -> single JPEG
//   http://<ip>/control?var=X&val=N -> change camera settings
//   http://<ip>:81/stream          -> live MJPEG video
// Serial Monitor (115200): type "help" to see the commands.

#include "esp_camera.h"
#include <WiFi.h>
#include "esp_http_server.h"
#include "soc/soc.h"
#include "soc/rtc_cntl_reg.h"

const char* WIFI_SSID = "ESP32_Network";
const char* WIFI_PASS = "esp32esp32";

// AI Thinker ESP32-CAM pins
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


#define PART_BOUNDARY "123456789000000000000987654321"
static const char* STREAM_CONTENT_TYPE = "multipart/x-mixed-replace;boundary=" PART_BOUNDARY;
static const char* STREAM_BOUNDARY     = "\r\n--" PART_BOUNDARY "\r\n";
static const char* STREAM_PART         = "Content-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n";

httpd_handle_t control_httpd = NULL;
httpd_handle_t stream_httpd  = NULL;

// ---------- Camera settings (shared by HTTP and Serial) ----------
// returns 0 on success
int applySetting(const String& name, int val) {
  sensor_t* s = esp_camera_sensor_get();
  if (!s) return -1;
  if (name == "framesize")  return s->set_framesize(s, (framesize_t)val);  // 0..13, e.g. 5=QVGA? see tutorial
  if (name == "quality")    return s->set_quality(s, val);                 // 4 (best) .. 63 (worst)
  if (name == "brightness") return s->set_brightness(s, val);              // -2..2
  if (name == "contrast")   return s->set_contrast(s, val);                // -2..2
  if (name == "vflip")      return s->set_vflip(s, val);                   // 0/1
  if (name == "hmirror")    return s->set_hmirror(s, val);                 // 0/1
  return -1;
}

// ---------- HTTP handlers ----------
static esp_err_t active_handler(httpd_req_t* req) {
  char query[32], val[4] = {0};
  if (httpd_req_get_url_query_str(req, query, sizeof(query)) != ESP_OK ||
      httpd_query_key_value(query, "val", val, sizeof(val)) != ESP_OK) {
    httpd_resp_send_404(req);
    return ESP_FAIL;
  }
  camActive = (val[0] == '1');
  return httpd_resp_send(req, "OK", 2);
}

static esp_err_t capture_handler(httpd_req_t* req) {
  camera_fb_t* fb = esp_camera_fb_get();
  if (!fb) { httpd_resp_send_500(req); return ESP_FAIL; }
  httpd_resp_set_type(req, "image/jpeg");
  esp_err_t res = httpd_resp_send(req, (const char*)fb->buf, fb->len);
  esp_camera_fb_return(fb);
  return res;
}

static esp_err_t stream_handler(httpd_req_t* req) {
  esp_err_t res = httpd_resp_set_type(req, STREAM_CONTENT_TYPE);
  if (res != ESP_OK) return res;
  char part[64];
  while (true) {
    if (!camActive) return ESP_FAIL;
    camera_fb_t* fb = esp_camera_fb_get();
    if (!fb) { res = ESP_FAIL; }
    else {
      size_t hlen = snprintf(part, sizeof(part), STREAM_PART, (unsigned)fb->len);
      res = httpd_resp_send_chunk(req, STREAM_BOUNDARY, strlen(STREAM_BOUNDARY));
      if (res == ESP_OK) res = httpd_resp_send_chunk(req, part, hlen);
      if (res == ESP_OK) res = httpd_resp_send_chunk(req, (const char*)fb->buf, fb->len);
      esp_camera_fb_return(fb);
    }
    if (res != ESP_OK) break;   // client disconnected
  }
  return res;
}

static esp_err_t control_handler(httpd_req_t* req) {
  char query[64], var[32] = {0}, val[16] = {0};
  if (httpd_req_get_url_query_str(req, query, sizeof(query)) != ESP_OK ||
      httpd_query_key_value(query, "var", var, sizeof(var)) != ESP_OK ||
      httpd_query_key_value(query, "val", val, sizeof(val)) != ESP_OK) {
    httpd_resp_send_404(req);
    return ESP_FAIL;
  }
  if (applySetting(String(var), atoi(val)) != 0) {
    httpd_resp_send_500(req);
    return ESP_FAIL;
  }
  return httpd_resp_send(req, "OK", 2);
}

void startServers() {
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.server_port = 80;

  httpd_uri_t capture_uri = { "/capture", HTTP_GET, capture_handler, NULL };
  httpd_uri_t control_uri = { "/control", HTTP_GET, control_handler, NULL };
  httpd_uri_t stream_uri  = { "/stream",  HTTP_GET, stream_handler,  NULL };

  if (httpd_start(&control_httpd, &config) == ESP_OK) {
    httpd_uri_t active_uri = { "/active", HTTP_GET, active_handler, NULL };
    httpd_register_uri_handler(control_httpd, &active_uri);
    httpd_register_uri_handler(control_httpd, &capture_uri);
    httpd_register_uri_handler(control_httpd, &control_uri);
  }
  config.server_port += 1;       // 81
  config.ctrl_port   += 1;
  if (httpd_start(&stream_httpd, &config) == ESP_OK) {
    httpd_register_uri_handler(stream_httpd, &stream_uri);
  }
}

// ---------- Serial commands ----------
void printHelp() {
  Serial.println(F("Commands:"));
  Serial.println(F("  help                 show this list"));
  Serial.println(F("  ip                   show IP and stream URL"));
  Serial.println(F("  framesize <0-13>     resolution (5=QVGA 320x240, 8=VGA 640x480, 9=SVGA 800x600)"));
  Serial.println(F("  quality <4-63>       JPEG quality (lower = better/bigger)"));
  Serial.println(F("  brightness <-2..2>"));
  Serial.println(F("  contrast <-2..2>"));
  Serial.println(F("  vflip <0|1>          flip vertically"));
  Serial.println(F("  hmirror <0|1>        mirror horizontally"));
  Serial.println(F("  reboot"));
}

void handleSerial() {
  if (!Serial.available()) return;
  String line = Serial.readStringUntil('\n');
  line.trim();
  if (line.length() == 0) return;

  if (line == "help")        { printHelp(); return; }
  if (line == "ip")          { Serial.printf("Stream: http://%s:81/stream\n", WiFi.localIP().toString().c_str()); return; }
  if (line == "reboot")      { ESP.restart(); return; }

  int sp = line.indexOf(' ');
  if (sp < 0) { Serial.println("Unknown command. Type: help"); return; }
  String name = line.substring(0, sp);
  int val = line.substring(sp + 1).toInt();
  Serial.println(applySetting(name, val) == 0 ? "OK" : "ERROR");
}

// ---------- Setup / loop ----------
void setup() {
  WRITE_PERI_REG(RTC_CNTL_BROWN_OUT_REG, 0);  // avoid brownout resets on weak USB power
  Serial.begin(115200);
  Serial.setDebugOutput(false);
  

  camera_config_t config;
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer   = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;  config.pin_d7 = Y9_GPIO_NUM;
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
  config.grab_mode = CAMERA_GRAB_LATEST;

  if (psramFound()) {
    config.frame_size = FRAMESIZE_VGA;     // 640x480
    config.jpeg_quality = 12;
    config.fb_count = 2;
    config.fb_location = CAMERA_FB_IN_PSRAM;
  } else {
    config.frame_size = FRAMESIZE_QVGA;    // 320x240
    config.jpeg_quality = 15;
    config.fb_count = 1;
    config.fb_location = CAMERA_FB_IN_DRAM;
  }

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("Camera init failed: 0x%x\n", err);
    return;
  }
  WiFi.config(IPAddress(192,168,4,2), IPAddress(192,168,4,1), IPAddress(255,255,255,0));
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  WiFi.setSleep(false);                    // lower latency
  Serial.print("Connecting to Wi-Fi");
  while (WiFi.status() != WL_CONNECTED) { delay(400); Serial.print("."); }
  Serial.println();

  startServers();
  Serial.printf("Ready! Stream: http://%s:81/stream\n", WiFi.localIP().toString().c_str());
  printHelp();
}

void loop() {
  handleSerial();
  delay(10);
}
