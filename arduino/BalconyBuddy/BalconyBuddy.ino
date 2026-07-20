#include <Arduino.h>
#include <DHT.h>
#include <Arduino_LED_Matrix.h>

// Balcony Buddy sensor wiring for Arduino UNO Q
// Soil moisture module AO -> A0
// MQ2 module AO           -> A1 (must not exceed the UNO Q 3.3V ADC limit)
// DHT11 DATA/S            -> D2
// All sensor GND          -> GND

constexpr int SOIL_PIN = A0;
constexpr int MQ2_PIN = A1;
constexpr int DHT_PIN = 2;
constexpr int STATUS_LED = LED_BUILTIN;
constexpr int DRY_THRESHOLD = 800;

// Calibrate these two values for the exact probe and soil.
// This common analog module reads LOW in wet soil and HIGH when dry.
constexpr int WET_RAW = 20;
constexpr int DRY_RAW = 1023;

#define DHT_TYPE DHT11
DHT dht(DHT_PIN, DHT_TYPE);
Arduino_LED_Matrix matrix;

// 3 x 5 digits: enough room on the UNO Q's 13 x 8 matrix for 0-100.
const uint8_t DIGITS[10][5] = {
  {0b111, 0b101, 0b101, 0b101, 0b111}, // 0
  {0b010, 0b110, 0b010, 0b010, 0b111}, // 1
  {0b111, 0b001, 0b111, 0b100, 0b111}, // 2
  {0b111, 0b001, 0b111, 0b001, 0b111}, // 3
  {0b101, 0b101, 0b111, 0b001, 0b001}, // 4
  {0b111, 0b100, 0b111, 0b001, 0b111}, // 5
  {0b111, 0b100, 0b111, 0b101, 0b111}, // 6
  {0b111, 0b001, 0b001, 0b001, 0b001}, // 7
  {0b111, 0b101, 0b111, 0b101, 0b111}, // 8
  {0b111, 0b101, 0b111, 0b001, 0b111}  // 9
};

void showNumberOnMatrix(int value) {
  uint8_t pixels[8 * 13] = {0};
  char text[4];
  value = constrain(value, 0, 100);
  snprintf(text, sizeof(text), "%d", value);

  const int digits = strlen(text);
  const int width = digits * 3 + (digits - 1); // one blank column between digits
  const int xStart = (13 - width) / 2;
  const int yStart = 1;

  for (int digitIndex = 0; digitIndex < digits; digitIndex++) {
    const int digit = text[digitIndex] - '0';
    const int xOffset = xStart + digitIndex * 4;
    for (int row = 0; row < 5; row++) {
      for (int col = 0; col < 3; col++) {
        const bool on = (DIGITS[digit][row] >> (2 - col)) & 0x01;
        pixels[(yStart + row) * 13 + xOffset + col] = on ? 1 : 0;
      }
    }
  }

  matrix.loadPixels(pixels, sizeof(pixels));
}

int moisturePercentFromRaw(int raw) {
  raw = constrain(raw, WET_RAW, DRY_RAW);
  // Low raw value = wetter; high raw value = drier.
  return map(raw, DRY_RAW, WET_RAW, 0, 100);
}

void setup() {
  pinMode(STATUS_LED, OUTPUT);
  digitalWrite(STATUS_LED, LOW);

  Serial.begin(115200);
  delay(1500);
  dht.begin();
  matrix.begin();
  matrix.clear();

  Serial.println("BALCONY_BUDDY_SENSOR_TEST");
  Serial.println("Pins: SOIL=A0,MQ2=A1,DHT11=D2");
  Serial.println("UNO Q LED matrix shows soil moisture percent (0=dry, 100=wet).");
  Serial.println("MQ2 is reported as a relative raw signal; allow the sensor to warm up.");
}

void loop() {
  const int soilRaw = analogRead(SOIL_PIN);
  const int mq2Raw = analogRead(MQ2_PIN);
  const int moisturePct = moisturePercentFromRaw(soilRaw);
  const float humidity = dht.readHumidity();
  const float temperatureC = dht.readTemperature();
  const bool soilDry = soilRaw > DRY_THRESHOLD;

  // Real-time soil indicator: LED ON = dry, LED OFF = moisture detected.
  digitalWrite(STATUS_LED, soilDry ? HIGH : LOW);
  // Matrix shows soil moisture percentage. DHT11 values remain in serial output.
  showNumberOnMatrix(moisturePct);

  Serial.print("soil_raw=");
  Serial.print(soilRaw);
  Serial.print(" | moisture_pct=");
  Serial.print(moisturePct);
  Serial.print(" | soil_state=");
  Serial.print(soilDry ? "DRY_LED_ON" : "MOIST_LED_OFF");
  Serial.print(" | mq2_raw=");
  Serial.print(mq2Raw);
  Serial.print(" | temperature_c=");
  if (isnan(temperatureC)) Serial.print("ERROR");
  else Serial.print(temperatureC, 1);
  Serial.print(" | humidity_pct=");
  if (isnan(humidity)) Serial.print("ERROR");
  else Serial.print(humidity, 1);

  if (isnan(temperatureC) || isnan(humidity)) {
    Serial.println(" | dht_status=ERROR_CHECK_VCC_DATA_GND");
  } else {
    Serial.println(" | dht_status=OK");
  }

  delay(2000);
}
