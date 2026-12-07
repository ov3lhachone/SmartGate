#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7735.h>
#include <Arduino.h>
#include <Keypad.h>
#include <ESP32Servo.h>
#include <LiquidCrystal_I2C.h>
#include <Wire.h>
#include <WiFi.h>
#include <WebServer.h>
#include <HTTPClient.h>

struct User {
  String name;          // Must match the photo filename in Python (e.g., Lucas.jpg -> "Lucas")
  unsigned long pin;
};

User users[] = {
  {.name = "Antonio", .pin = 1234}
};

const int NUM_USERS = sizeof(users) / sizeof(users[0]);

String currentDetectedUser = "";              // Updated by Python via HTTP
unsigned long userDetectedUntil = 0;          // Expires if the person leaves
const unsigned long USER_VALID_MS = 10000;    // Recognized face stays active for 10s

WebServer server(80);

// ---------- Config ----------

const char* CAM_IP = "192.168.4.2";
bool camWanted = false;
bool camSynced = false;
unsigned long camLastTry = 0;

const char* ssid = "ESP32_Network";
const char* pass = "esp32esp32";
const unsigned long VALID_PIN = 1234;
const int  SERVO_PIN    = 2;
const int  SERVO_CLOSED = 45;
const int  SERVO_OPEN   = 135;
const unsigned long OPEN_MS = 5000;           // how long the gate stays unlocked

const int TRIG_PIN = 4;
const int ECHO_PIN = 3;                      // through a 1k/2k voltage divider!
const unsigned long DIST_INTERVAL_MS = 100;
const unsigned long LCD_INTERVAL_MS  = 250;

const float PRESENCE_CM = 100;                // closer than this = person present (tune it)
const unsigned long IDLE_TIMEOUT_MS = 10000;  // nobody near for 10 s -> standby
const byte WAKE_READINGS = 3; // consecutive close readings needed to wake
const int TFT_CS   = 7;
const int TFT_DC   = 14;
const int TFT_RST  = 5;
const int TFT_SCK  = 12;
const int TFT_MOSI = 13;
const unsigned long TFT_RESULT_MS = 2000; // how long Correct/Incorrect stays on screen    

// ---------- Camera ----------
void setCam(bool on) {          // call this instead of digitalWrite
  camWanted = on;
  camSynced = false;
  camLastTry = 0;               // send on the next loop pass

void syncCam() {
  unsigned long retryMs = camSynced ? 5000 : 1000;   // heartbeat when OK, retry fast when not
  if (millis() - camLastTry < retryMs) return;
  camLastTry = millis();
  if (WiFi.softAPgetStationNum() == 0) { camSynced = false; return; }

  HTTPClient http;
  http.setConnectTimeout(300);
  http.setTimeout(300);
  http.begin(String("http://") + CAM_IP + "/active?val=" + (camWanted ? "1" : "0"));
  camSynced = (http.GET() == 200);
  http.end();
}
}
}
// ---------- Keypad ----------
const byte ROWS = 4, COLS = 4;
char keys[ROWS][COLS] = {
  {'1','2','3','A'},
  {'4','5','6','B'},
  {'7','8','9','C'},
  {'*','0','#','D'}
};
byte rowPins[ROWS] = {23, 22, 21, 20};
byte colPins[COLS] = {19, 18, 15, 9};
Keypad keypad = Keypad(makeKeymap(keys), rowPins, colPins, ROWS, COLS);

// ---------- State ----------
Servo gate;
LiquidCrystal_I2C lcd(0x27, 16, 2);  // address, columns, rows

bool gateOpen = false;                        // servo unlocked
unsigned long openedAt = 0;

unsigned long total = 0;
byte digitCount = 0;
bool entryComplete = false;

float distanceCm = -1;                        // -1 = no valid reading
unsigned long lastValidDist = 0;
bool doorClosed = true;

bool systemActive = false;                    // false = standby (screen off)
unsigned long lastPresence = 0;
byte presenceCount = 0;

String message;                               // temporary text for LCD line 2
unsigned long messageUntil = 0;

Adafruit_ST7735 tft = Adafruit_ST7735(&SPI, TFT_CS, TFT_DC, TFT_RST);
enum TftMode { TFT_DOTS, TFT_CORRECT, TFT_INCORRECT };
TftMode tftMode = TFT_DOTS;
unsigned long tftResultUntil = 0;
unsigned long tftLastStep = 0;
byte tftDotStep = 0;

// ---------- LCD helpers ----------
void lcdLine(uint8_t row, String s) {
  if (s.length() > 16) s = s.substring(0, 16);
  while (s.length() < 16) s += ' ';           // pad instead of clear() to avoid flicker
  lcd.setCursor(0, row);
  lcd.print(s);
}

void showMessage(const String& m, unsigned long ms = 2000) {
  message = m;
  messageUntil = millis() + ms;
}

void updateLcd() {
  static unsigned long last = 0;
  if (millis() - last < LCD_INTERVAL_MS) return;
  last = millis();

  if (currentDetectedUser != "" && millis() < userDetectedUntil) {
    lcdLine(0, "User: " + currentDetectedUser);
  } else {
    currentDetectedUser = ""; // Expired
    char buf[24];
    if (distanceCm < 0) snprintf(buf, sizeof buf, "Dist: --- cm");
    else                snprintf(buf, sizeof buf, "Dist: %3d cm", (int)distanceCm);
    lcdLine(0, buf);
  }

  if (millis() < messageUntil) {
    lcdLine(1, message);
  } else if (digitCount > 0) {
    String s = "PIN: ";
    for (byte i = 0; i < digitCount; i++) s += '*';
    lcdLine(1, s);
  } else {
    char buf[24];
    snprintf(buf, sizeof buf, "Door:%-6s %s",
             doorClosed ? "CLOSED" : "OPEN", gateOpen ? "UNLK" : "LOCK");
    lcdLine(1, buf);
  }
}

void handleSetUser() {
  if (server.hasArg("name")) {
    String name = server.arg("name");
    
    // Check if the user exists in our struct list
    bool knownUser = false;
    for (int i = 0; i < NUM_USERS; i++) {
      if (users[i].name.equalsIgnoreCase(name)) {
        currentDetectedUser = users[i].name;
        userDetectedUntil = millis() + USER_VALID_MS;
        knownUser = true;
        break;
      }
    }

    if (knownUser) {
      Serial.println("[HTTP] Face recognized: " + currentDetectedUser);
      if (systemActive) {
        showMessage("Enter PIN, " + currentDetectedUser, 2000);
      }
      server.send(200, "text/plain", "OK: User set to " + currentDetectedUser);
    } else {
      currentDetectedUser = "";
      server.send(404, "text/plain", "User not registered on ESP32");
    }
  } else {
    server.send(400, "text/plain", "Missing 'name' parameter");
  }
}
// ---------- TFT helpers ----------
void tftDots(byte step) {
  tft.fillScreen(ST77XX_BLACK);
  int cx = tft.width() / 2, cy = tft.height() / 2;
  for (byte i = 0; i < 3; i++) {
    tft.fillCircle(cx + (i - 1) * 30, cy, 8, i == step ? ST77XX_WHITE : 0x4208);
  }
}

void tftResult(bool ok) {
  tftMode = ok ? TFT_CORRECT : TFT_INCORRECT;
  tftResultUntil = millis() + TFT_RESULT_MS;
  tft.fillScreen(ok ? ST77XX_GREEN : ST77XX_RED);
  tft.setTextColor(ST77XX_WHITE);
  tft.setTextSize(2);
  const char* t = ok ? "CORRECT" : "INCORRECT";
  int16_t x1, y1; uint16_t w, h;
  tft.getTextBounds(t, 0, 0, &x1, &y1, &w, &h);
  tft.setCursor((tft.width() - w) / 2, (tft.height() - h) / 2);
  tft.print(t);
}

void updateTft() {
  if (tftMode != TFT_DOTS) {
    if (millis() < tftResultUntil) return;
    tftMode = TFT_DOTS;
    tftLastStep = 0;                          // force immediate redraw of the dots
  }
  if (millis() - tftLastStep < 400) return;
  tftLastStep = millis();
  tftDotStep = (tftDotStep + 1) % 3;
  tftDots(tftDotStep);
}


// ---------- Power modes ----------
void wakeUp() {
    systemActive = true;
  lastPresence = millis();
  lcd.display();
  lcd.backlight();
  showMessage("Welcome", 1500);
  Serial.println("System ON");
  tftLastStep = 0;
  setCam(true);
}

void goToStandby() {
  systemActive = false;
  presenceCount = 0;

  // reset system state
  total = 0; digitCount = 0; entryComplete = false;
  message = ""; messageUntil = 0;
  gate.write(SERVO_CLOSED);
  gateOpen = false;

  // screen off
  lcd.clear();
  lcd.noBacklight();
  lcd.noDisplay();
  Serial.println("System OFF (standby)");
    tftMode = TFT_DOTS;
  tft.fillScreen(ST77XX_BLACK);
  setCam(false);
}

// ---------- Sensors ----------
float readDistanceCm() {
  digitalWrite(TRIG_PIN, LOW);  delayMicroseconds(2);
  digitalWrite(TRIG_PIN, HIGH); delayMicroseconds(10);
  digitalWrite(TRIG_PIN, LOW);
  unsigned long us = pulseIn(ECHO_PIN, HIGH, 25000);   // timeout ~4 m
  if (us == 0) return -1;
  return us * 0.0343f / 2.0f;
}

void updateSensors() {
  static unsigned long last = 0;
  if (millis() - last < DIST_INTERVAL_MS) return;
  last = millis();

  float d = readDistanceCm();
  if (d > 0) { distanceCm = d; lastValidDist = millis(); }
  else if (millis() - lastValidDist > 1000) distanceCm = -1;   // stale -> show ---

  bool present = (d > 0 && d <= PRESENCE_CM);
  if (present) {
    lastPresence = millis();
    if (!systemActive && ++presenceCount >= WAKE_READINGS) wakeUp();
  } else if (!systemActive && d > 0) {
    presenceCount = 0;                        // wake-up needs consecutive readings
  }
  if (gateOpen==false)
    doorClosed = true; 
  else 
    doorClosed = false;
}

// ---------- Gate control ----------
void openGate(const String& source, const String& lcdText) {
  Serial.println("Gate OPEN (" + source + ")");
  gate.write(SERVO_OPEN);
  gateOpen = true;
  openedAt = millis();
  showMessage(lcdText, OPEN_MS);
}

void updateGate() {
  if (gateOpen && millis() - openedAt >= OPEN_MS) {
    gate.write(SERVO_CLOSED);
    gateOpen = false;
    Serial.println("Gate CLOSED");
  }
}

void verify(unsigned long pin) {
// 1. Check if a user was recognized by the camera
  if (currentDetectedUser == "" || millis() >= userDetectedUntil) {
    Serial.println("No face recognized! Cannot verify PIN.");
    showMessage("Face not verified");
    tftResult(false);
    return;
  }

  // 2. Find the recognized user and verify their specific PIN
  for (int i = 0; i < NUM_USERS; i++) {
    if (users[i].name == currentDetectedUser) {
      if (pin == users[i].pin) {
        openGate(currentDetectedUser, "Hi " + currentDetectedUser + "!");
        tftResult(true);
        currentDetectedUser = ""; // Clear after successful entry
      } else {
        Serial.println("Wrong PIN for " + currentDetectedUser);
        showMessage("Wrong PIN!");
        tftResult(false);
      }
      return;
    }
  }
}

// ---------- Keypad ----------
void readKeypad(byte maxDigits) {
  char key = keypad.getKey();
  if (!key) return;

  if (key == '#') { entryComplete = true; digitCount = 0; Serial.println(); return; }

  if (key == '*' && digitCount > 0) {
    total /= 10; digitCount--;
    Serial.print("\ndigit deleted. The number entered is now : ");
    Serial.println(total);
  } else if (key == 'C' && digitCount > 0) {
    total = 0; digitCount = 0;
    Serial.println("\nPIN reset.");
  }

  if (digitCount == maxDigits) return;

  if (key >= '0' && key <= '9') {
    total = total * 10 + (key - '0');
    digitCount++;
    Serial.println(total);
  }
}
//needs to be removed when we get he screens up and running or maybe it could be an extra information on the website
void instructions() {
  Serial.println("Use the keypad to enter the PIN up to 4 characters MAX:");
  Serial.println("When entry is complete for the PIN click '#' on the keypad\n");
  Serial.println("To delete the last digit entered click '*' on the keypad");
  Serial.println("To reset the whole PIN click 'C' on the keypad");
}

// ---------- Setup / loop ----------
void setup() {
  Serial.begin(115200);
  pinMode(CAM_PIN, OUTPUT);
  WiFi.mode(WIFI_AP);
  WiFi.softAP(ssid,pass);

  Serial.print("AP IP address: ");
  Serial.println(WiFi.softAPIP()); // Usually 192.168.4.1

  // Setup HTTP route and start server
  server.on("/set_user", HTTP_GET, handleSetUser);
  server.begin();

  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);

  Wire.begin(8, 6);
  
  lcd.init();
  
  lcd.backlight();
  lcdLine(0, "SmartGate");
  lcdLine(1, "Starting...");

  gate.attach(SERVO_PIN);
  gate.write(SERVO_CLOSED);
  delay(1000);

    SPI.begin(TFT_SCK, -1, TFT_MOSI, TFT_CS);
  tft.initR(INITR_BLACKTAB);                  // try INITR_GREENTAB / INITR_REDTAB if colors or edges look off
  tft.setRotation(0);
  tft.fillScreen(ST77XX_BLACK);

  instructions();
  goToStandby();                              // start with the screen off
}

void loop() {
  server.handleClient(); // Always listen for Python HTTP requests
  updateSensors();
  updateGate();
  syncCam();

  if (!systemActive) return;                  // standby: only the sensor is watched

  if (millis() - lastPresence >= IDLE_TIMEOUT_MS) {
    goToStandby();                            // 10 s with nobody near -> off + reset
    return;
  }

  entryComplete = false;
  readKeypad(4);
  if (entryComplete) {
    Serial.print("Verifying... ");
    verify(total);
    total = 0;
  }

  updateLcd();
  updateTft();
}
