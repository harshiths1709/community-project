/*
  Smart Waste Management - dustbin sensor (DB1)
  Board  : Arduino UNO R4 WiFi
  Sensor : HC-SR04 ultrasonic sensor

  The Arduino measures the distance to the garbage, converts it to a
  fill percentage and sends it to the Flask server every few seconds:
      http://<SERVER_IP>:5000/update?id=DB1&level=30

  Wiring:
      Sensor Vcc  -> 5V
      Sensor Trig -> D9
      Sensor Echo -> D10
      Sensor Gnd  -> GND
*/

#include <WiFiS3.h>

// =====================  SETTINGS - CHANGE THESE  =====================
const char WIFI_SSID[]     = "Harshith";      // must be a 2.4 GHz network
const char WIFI_PASSWORD[] = "Nothing.";

const char SERVER_IP[]  = "10.214.148.57";          // laptop IP from ipconfig (IPv4)
const int  SERVER_PORT  = 5000;

const char BIN_ID[] = "DB1";                        // must match the ID in app.py

// Distances in cm, measured from the sensor:
const int EMPTY_CM = 40;   // distance to the bottom when the dustbin is EMPTY (0%)
const int FULL_CM  = 5;    // distance when the dustbin is FULL (100%). Keep it 5 or more.

const unsigned long SEND_EVERY_MS = 3000;          // send every 3 seconds
// =====================================================================

const int TRIG_PIN = 9;
const int ECHO_PIN = 10;


// Measures the distance once. Returns -1 if no echo came back.
float readDistanceOnce() {
  digitalWrite(TRIG_PIN, LOW);
  delayMicroseconds(2);
  digitalWrite(TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG_PIN, LOW);

  unsigned long duration = pulseIn(ECHO_PIN, HIGH, 30000UL);   // wait max 30 ms
  if (duration == 0) {
    return -1;
  }
  return duration * 0.0343 / 2.0;                              // sound speed: 0.0343 cm per microsecond
}


// Takes 5 readings and returns the middle one, so one wrong reading does not matter.
// Returns -1 if fewer than 3 readings were good.
float readDistanceCm() {
  float values[5];
  int count = 0;

  for (int i = 0; i < 5; i++) {
    float d = readDistanceOnce();
    if (d > 0) {
      values[count] = d;
      count++;
    }
    delay(60);
  }

  if (count < 3) {
    return -1;
  }

  // sort the good readings (small list, so a simple sort is enough)
  for (int i = 0; i < count - 1; i++) {
    for (int j = i + 1; j < count; j++) {
      if (values[j] < values[i]) {
        float temp = values[i];
        values[i] = values[j];
        values[j] = temp;
      }
    }
  }

  return values[count / 2];
}


// Converts the distance to a fill percentage (0 to 100).
int distanceToPercent(float cm) {
  float level = (EMPTY_CM - cm) * 100.0 / (EMPTY_CM - FULL_CM);
  if (level < 0) level = 0;
  if (level > 100) level = 100;
  return (int)(level + 0.5);
}


void connectWiFi() {
  if (WiFi.status() == WL_NO_MODULE) {
    Serial.println("WiFi module not found.");
    while (true) {
      delay(1000);
    }
  }

  while (WiFi.status() != WL_CONNECTED) {
    Serial.print("Connecting to WiFi: ");
    Serial.println(WIFI_SSID);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    delay(10000);
  }

  Serial.print("WiFi connected. Arduino IP: ");
  Serial.println(WiFi.localIP());
}


// Sends the level to the Flask server. Returns true if the server said OK.
bool sendLevel(int level) {
  WiFiClient client;

  if (!client.connect(SERVER_IP, SERVER_PORT)) {
    Serial.println("Could not reach the server. Is app.py running? Is the IP correct?");
    return false;
  }

  client.print("GET /update?id=");
  client.print(BIN_ID);
  client.print("&level=");
  client.print(level);
  client.println(" HTTP/1.1");
  client.print("Host: ");
  client.println(SERVER_IP);
  client.println("Connection: close");
  client.println();

  // wait up to 3 seconds for the reply
  unsigned long start = millis();
  while (client.connected() && !client.available() && millis() - start < 3000) {
    delay(10);
  }

  String statusLine = client.readStringUntil('\n');   // for example: HTTP/1.1 200 OK
  client.stop();

  Serial.print("Server replied: ");
  Serial.println(statusLine);

  return statusLine.indexOf("200") > 0;
}


void setup() {
  Serial.begin(115200);
  delay(1000);

  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);

  connectWiFi();
}


void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    connectWiFi();
  }

  float cm = readDistanceCm();

  if (cm < 0) {
    Serial.println("No echo from the sensor. Check the wiring.");
  } else {
    int level = distanceToPercent(cm);

    Serial.print("Distance: ");
    Serial.print(cm);
    Serial.print(" cm   Level: ");
    Serial.print(level);
    Serial.println(" %");

    sendLevel(level);
  }

  delay(SEND_EVERY_MS);
}