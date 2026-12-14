/*
============================================================
                 TERRA-MESH
          ESP32 SENSOR NODE - LORA TRANSMITTER

  Hardware: ESP32 Dev Module, SX1278 433 MHz, ADXL345,
            BMP180, DHT11, SW-420, sound and soil sensors

  Sensor task (core 1) samples every 20 ms and summarises
  each report window into one packet:
    acceleration  average of the window (steady tilt)
    magnitude     the sample furthest from usual (keeps shocks)
    sound         largest peak-to-peak swing heard
    vibration     pulses counted by interrupt
  It then predicts on the node (edge_model.h): stable,
  disturbance, slow creep or rapid movement, plus minutes
  to the critical tilt. Hold BOOT for 2 s to re-zero.

  Radio task (core 0) sends own packets and, for the mesh,
  relays packets heard from other nodes.
============================================================
*/

#include <Arduino.h>
#include <SPI.h>
#include <LoRa.h>
#include <Wire.h>
#include <Adafruit_Sensor.h>
#include <Adafruit_ADXL345_U.h>
#include <Adafruit_BMP085.h>
#include <DHT.h>
#include <Preferences.h>
#include <math.h>
#include "edge_model.h"

// ---------------- settings ----------------

#define NODE_ID       1     // give every node its own number
#define NODE_COUNT    1     // nodes in this network; same value on every node
#define MESH_RELAY    1     // repeat other nodes' packets toward the gateway
#define MAX_HOPS      3
#define REZERO_PIN    0     // BOOT button
#define DEBUG_SERIAL  1     // one short line per packet on USB

#define LORA_SS       5
#define LORA_RST      14
#define LORA_DIO0     26
#define LORA_SCK      18
#define LORA_MISO     19
#define LORA_MOSI     23
#define LORA_FREQUENCY 433E6

#define I2C_SDA       21
#define I2C_SCL       22
#define DHT_PIN       4
#define DHT_TYPE      DHT11
#define SW420_PIN     27
#define SOUND_PIN     34
#define SOIL_PIN      35

constexpr uint32_t SAMPLE_MS        = 20;
// Longer gaps with more nodes, so their transmissions collide less.
// The on-node model needs 20 reports a minute, hence the 3 s ceiling.
constexpr uint32_t REPORT_MS        = NODE_COUNT <= 1 ? 500 : (NODE_COUNT == 2 ? 2000 : 3000);
constexpr uint32_t ENVIRONMENT_MS   = 2000;  // DHT11 is slow
constexpr uint32_t SOUND_WINDOW_US  = 4000;
constexpr uint32_t VIB_DEBOUNCE_US  = 5000;
constexpr uint32_t VIB_MIN_PULSES   = 3;     // raise if it still trips when still
constexpr uint16_t VIB_MIN_HIGH     = 5;     // or output held high for 100 ms

constexpr float TILT_THRESHOLD  = 15.0f;
constexpr int   SOUND_THRESHOLD = 2500;      // peak-to-peak ADC counts
constexpr float TEMP_MIN = 0.0f,  TEMP_MAX = 50.0f;
constexpr float ACCEL_MIN = 7.5f, ACCEL_MAX = 12.5f;

// ---------------- packet (must match rx.ino) ----------------

struct __attribute__((packed)) Node1Telemetry {
    int32_t node_id;
    uint32_t timestamp_ms;
    float temperature, humidity, pressure, altitude;
    float ax, ay, az;
    int32_t vibration, sound;
    float soil;
    float latitude, longitude;
    int32_t satellites;
    float tilt_angle, acceleration_magnitude;
    char classification[12];
    int32_t tilt_anomaly, vibration_anomaly, sound_anomaly,
            temperature_anomaly, acceleration_anomaly;
};

static_assert(sizeof(Node1Telemetry) == 100, "Telemetry packet must be 100 bytes");

// Added after the telemetry: the node's own prediction and the mesh path
struct __attribute__((packed)) EdgeTrailer {
    uint8_t edge_state, edge_class, edge_confidence;
    uint8_t hops, via, reserved;
    uint16_t edge_eta_min;
    float edge_tilt_change;
};

struct __attribute__((packed)) Frame {
    Node1Telemetry data;
    EdgeTrailer edge;
};

static_assert(sizeof(Frame) == 112, "Frame must be 112 bytes");

// ---------------- globals ----------------

static Adafruit_ADXL345_Unified accel(12345);
static Adafruit_BMP085 bmp;
static DHT dht(DHT_PIN, DHT_TYPE);
static bool bmpAvailable = false;
static QueueHandle_t packetQueue = nullptr;
static uint32_t bootTime = 0;
static edge::Predictor predictor;
static Preferences store;

static volatile uint32_t vibrationPulses = 0;
static portMUX_TYPE vibrationMux = portMUX_INITIALIZER_UNLOCKED;

// Everything gathered between two packets
struct Window {
    float sumX = 0, sumY = 0, sumZ = 0;
    float peakMagnitude = 0, peakDeviation = -1;
    uint32_t soilSum = 0;
    uint16_t samples = 0, soundSwing = 0, vibrationHigh = 0;
};

// ---------------- sensor helpers ----------------

void IRAM_ATTR onVibration() {
    static uint32_t last = 0;
    const uint32_t now = micros();
    if (now - last < VIB_DEBOUNCE_US) return;
    last = now;
    portENTER_CRITICAL_ISR(&vibrationMux);
    vibrationPulses = vibrationPulses + 1;
    portEXIT_CRITICAL_ISR(&vibrationMux);
}

static uint32_t takeVibrationPulses() {
    portENTER_CRITICAL(&vibrationMux);
    const uint32_t pulses = vibrationPulses;
    vibrationPulses = 0;
    portEXIT_CRITICAL(&vibrationMux);
    return pulses;
}

// A microphone output swings around a middle value, so one reading says
// nothing about loudness. Measure the swing over a short burst instead.
static uint16_t soundPeakToPeak() {
    uint16_t low = 4095, high = 0;
    const uint32_t start = micros();
    do {
        const uint16_t value = analogRead(SOUND_PIN);
        if (value < low) low = value;
        if (value > high) high = value;
    } while (micros() - start < SOUND_WINDOW_US);
    return high - low;
}

static void classify(Node1Telemetry &p) {
    p.tilt_angle = atan2f(sqrtf(p.ax * p.ax + p.ay * p.ay), fabsf(p.az)) * 180.0f / PI;

    p.tilt_anomaly         = p.tilt_angle > TILT_THRESHOLD;
    p.vibration_anomaly    = p.vibration == 1;
    p.sound_anomaly        = p.sound > SOUND_THRESHOLD;
    p.temperature_anomaly  = p.temperature < TEMP_MIN || p.temperature > TEMP_MAX;
    p.acceleration_anomaly = p.acceleration_magnitude < ACCEL_MIN ||
                             p.acceleration_magnitude > ACCEL_MAX;

    const bool abnormal = p.tilt_anomaly || p.vibration_anomaly || p.sound_anomaly ||
                          p.temperature_anomaly || p.acceleration_anomaly;
    strlcpy(p.classification, abnormal ? "abnormal" : "normal", sizeof(p.classification));
}

// ---------------- on-node prediction ----------------

static void loadBaseline() {
    float saved[3];
    if (store.getBytes("baseline", saved, sizeof(saved)) == sizeof(saved)) predictor.setBaseline(saved);
}

// BOOT held for 2 s: forget the baseline (use after moving the node)
static void checkRezeroButton(uint32_t now) {
    static uint32_t pressedAt = 0;
    static bool done = false;
    if (digitalRead(REZERO_PIN) == HIGH) {
        pressedAt = 0;
        done = false;
        return;
    }
    if (pressedAt == 0) pressedAt = now;
    if (!done && now - pressedAt >= 2000) {
        predictor.rezero();
        store.remove("baseline");
        done = true;
        Serial.println("[EDGE] Baseline cleared. Keep the node still.");
    }
}

static EdgeTrailer predict(const Node1Telemetry &p, uint32_t now) {
    const float a[3] = {p.ax, p.ay, p.az};
    const edge::Result r = predictor.update(now, a, p.vibration == 1, p.acceleration_magnitude);
    if (predictor.baselineChanged) {
        predictor.baselineChanged = false;
        store.putBytes("baseline", predictor.baseline, sizeof(predictor.baseline));
    }
    EdgeTrailer e = {};
    e.edge_state = r.state;
    e.edge_class = r.label;
    e.edge_confidence = r.confidence;
    e.edge_eta_min = r.etaMinutes;
    e.edge_tilt_change = r.tiltChange;
    return e;
}

// ---------------- mesh ----------------

static void transmit(const Frame &frame) {
    LoRa.beginPacket();
    LoRa.write(reinterpret_cast<const uint8_t *>(&frame), sizeof(frame));
    const bool sent = LoRa.endPacket() == 1;

#if DEBUG_SERIAL
    Serial.printf("%s %s node=%ld t=%lu tilt=%.2f change=%.2f model=%u/%u%% vib=%ld sound=%ld %s\n",
                  frame.edge.hops ? "RELAY" : "TX", sent ? "ok" : "FAILED",
                  static_cast<long>(frame.data.node_id), static_cast<unsigned long>(frame.data.timestamp_ms),
                  frame.data.tilt_angle, frame.edge.edge_tilt_change,
                  frame.edge.edge_class, frame.edge.edge_confidence,
                  static_cast<long>(frame.data.vibration), static_cast<long>(frame.data.sound),
                  frame.data.classification);
#endif
}

#if MESH_RELAY
constexpr int SEEN = 16, WAITING = 4;

// true the first time a packet is heard, so each one is repeated only once
static bool firstTime(int32_t node, uint32_t timestamp) {
    static struct { int32_t node; uint32_t timestamp; } seen[SEEN];
    static int next = 0;
    for (int i = 0; i < SEEN; i++) {
        if (seen[i].node == node && seen[i].timestamp == timestamp) return false;
    }
    seen[next] = {node, timestamp};
    next = (next + 1) % SEEN;
    return true;
}

static struct { bool used; uint32_t due; Frame frame; } waiting[WAITING];

static void listen() {
    const int size = LoRa.parsePacket();
    if (size == 0) return;

    Frame frame;
    if (size != sizeof(frame) ||
        LoRa.readBytes(reinterpret_cast<uint8_t *>(&frame), sizeof(frame)) != sizeof(frame)) {
        while (LoRa.available()) LoRa.read();
        return;
    }
    if (frame.data.node_id == NODE_ID || frame.edge.hops >= MAX_HOPS) return;
    if (!firstTime(frame.data.node_id, frame.data.timestamp_ms)) return;

    for (auto &slot : waiting) {
        if (slot.used) continue;
        frame.edge.hops++;
        frame.edge.via = NODE_ID;
        slot = {true, millis() + static_cast<uint32_t>(random(20, 200)), frame};  // random gap
        return;
    }
}

static void sendWaiting() {
    for (auto &slot : waiting) {
        if (slot.used && static_cast<int32_t>(millis() - slot.due) >= 0) {
            transmit(slot.frame);
            slot.used = false;
        }
    }
}
#endif

// ---------------- tasks ----------------

static void sensorTask(void *) {
    Window window;
    // NAN = not measured yet (the receiver sends it on as null)
    float temperature = NAN, humidity = NAN, pressure = NAN, altitude = NAN;
    float usualMagnitude = 9.81f;
    uint32_t lastReport = millis();
    uint32_t lastEnvironment = lastReport - ENVIRONMENT_MS;
    TickType_t wake = xTaskGetTickCount();

    for (;;) {
        vTaskDelayUntil(&wake, pdMS_TO_TICKS(SAMPLE_MS));

        checkRezeroButton(millis());

        sensors_event_t event;
        accel.getEvent(&event);
        const float x = event.acceleration.x, y = event.acceleration.y, z = event.acceleration.z;
        const float magnitude = sqrtf(x * x + y * y + z * z);

        window.sumX += x;
        window.sumY += y;
        window.sumZ += z;
        window.samples++;
        if (fabsf(magnitude - usualMagnitude) > window.peakDeviation) {
            window.peakDeviation = fabsf(magnitude - usualMagnitude);
            window.peakMagnitude = magnitude;
        }
        const uint16_t swing = soundPeakToPeak();
        if (swing > window.soundSwing) window.soundSwing = swing;
        if (digitalRead(SW420_PIN) == HIGH) window.vibrationHigh++;
        window.soilSum += analogRead(SOIL_PIN);

        const uint32_t now = millis();

        if (now - lastEnvironment >= ENVIRONMENT_MS) {
            lastEnvironment = now;
            const float t = dht.readTemperature();
            const float h = dht.readHumidity();
            if (!isnan(t)) temperature = t;
            if (!isnan(h)) humidity = h;
            if (bmpAvailable) {
                pressure = bmp.readPressure();
                // from the same reading; readAltitude() would measure a second time
                altitude = 44330.0f * (1.0f - powf(pressure / 101325.0f, 0.1903f));
            }
        }

        if (now - lastReport < REPORT_MS) continue;
        lastReport += REPORT_MS;

        Frame frame = {};
        Node1Telemetry &packet = frame.data;   // latitude, longitude, satellites stay 0: no GPS
        packet.node_id = NODE_ID;
        packet.timestamp_ms = now - bootTime;
        packet.temperature = temperature;
        packet.humidity = humidity;
        packet.pressure = pressure;
        packet.altitude = altitude;
        packet.ax = window.sumX / window.samples;
        packet.ay = window.sumY / window.samples;
        packet.az = window.sumZ / window.samples;
        packet.acceleration_magnitude = window.peakMagnitude;
        packet.vibration = takeVibrationPulses() >= VIB_MIN_PULSES ||
                           window.vibrationHigh >= VIB_MIN_HIGH;
        packet.sound = window.soundSwing;
        packet.soil = static_cast<float>(window.soilSum) / window.samples;
        classify(packet);

        usualMagnitude = sqrtf(packet.ax * packet.ax + packet.ay * packet.ay + packet.az * packet.az);
        frame.edge = predict(packet, now);
        xQueueOverwrite(packetQueue, &frame);
        window = Window();
    }
}

static void radioTask(void *) {
    Frame frame;
    for (;;) {
#if MESH_RELAY
        if (xQueueReceive(packetQueue, &frame, 0) == pdPASS) transmit(frame);
        listen();
        sendWaiting();
        vTaskDelay(pdMS_TO_TICKS(2));
#else
        if (xQueueReceive(packetQueue, &frame, portMAX_DELAY) == pdPASS) transmit(frame);
#endif
    }
}

// ---------------- setup ----------------

static void halt(const char *message) {
    Serial.println(message);
    for (;;) delay(1000);
}

void setup() {
    Serial.begin(115200);
    delay(1000);
    Serial.printf("\nTERRA-MESH NODE %d\n", NODE_ID);

    pinMode(SW420_PIN, INPUT);
    pinMode(SOUND_PIN, INPUT);
    pinMode(SOIL_PIN, INPUT);
    pinMode(REZERO_PIN, INPUT_PULLUP);
    store.begin("teramesh", false);
    loadBaseline();
    analogReadResolution(12);
    analogSetPinAttenuation(SOUND_PIN, ADC_11db);
    analogSetPinAttenuation(SOIL_PIN, ADC_11db);

    Wire.begin(I2C_SDA, I2C_SCL);
    if (!accel.begin()) halt("[ERROR] ADXL345 not detected");
    accel.setRange(ADXL345_RANGE_2_G);
    bmpAvailable = bmp.begin();
    if (!bmpAvailable) Serial.println("[WARNING] BMP180 not detected");
    dht.begin();

    SPI.begin(LORA_SCK, LORA_MISO, LORA_MOSI, LORA_SS);
    LoRa.setPins(LORA_SS, LORA_RST, LORA_DIO0);
    if (!LoRa.begin(LORA_FREQUENCY)) halt("[ERROR] SX1278 initialisation failed");
    // must match rx.ino
    LoRa.setSpreadingFactor(7);
    LoRa.setSignalBandwidth(125E3);
    LoRa.setCodingRate4(5);
    LoRa.enableCrc();
    LoRa.setTxPower(17);

    packetQueue = xQueueCreate(1, sizeof(Frame));
    if (packetQueue == nullptr) halt("[ERROR] Queue creation failed");

    attachInterrupt(digitalPinToInterrupt(SW420_PIN), onVibration, RISING);
    bootTime = millis();

    if (xTaskCreatePinnedToCore(sensorTask, "sensor", 8192, nullptr, 2, nullptr, 1) != pdPASS ||
        xTaskCreatePinnedToCore(radioTask, "radio", 8192, nullptr, 2, nullptr, 0) != pdPASS) {
        halt("[ERROR] Task creation failed");
    }
    Serial.println("[SYSTEM] Ready");
}

void loop() {
    vTaskDelete(nullptr);   // all work happens in the two tasks
}
