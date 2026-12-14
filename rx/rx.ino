/*
  TERRA-MESH gateway: ESP8266 NodeMCU + SX1278.
  Turns each LoRa packet into one line of JSON on USB for the dashboard.
*/

#include <Arduino.h>
#include <SPI.h>
#include <LoRa.h>
#include <math.h>

#define SS    D1
#define RST   D0
#define DIO0  D2

// Must match tx.ino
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

static_assert(sizeof(Node1Telemetry) == 100, "TX/RX structure mismatch!");

// Sent after the telemetry: the node's own prediction and the mesh path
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

static_assert(sizeof(Frame) == 112, "TX/RX structure mismatch!");

static void key(const __FlashStringHelper *name) {
    Serial.print(F(",\""));
    Serial.print(name);
    Serial.print(F("\":"));
}

static void number(const __FlashStringHelper *name, long value) {
    key(name);
    Serial.print(value);
}

static void decimal(const __FlashStringHelper *name, float value, int digits) {
    key(name);
    if (isfinite(value)) Serial.print(value, digits);
    else Serial.print(F("null"));   // "nan" would not be valid JSON
}

static void printJSON(const Node1Telemetry &d, const EdgeTrailer *edge) {
    Serial.print(F("{\"node_id\":"));
    Serial.print(d.node_id);
    key(F("timestamp_ms"));
    Serial.print(d.timestamp_ms);

    decimal(F("temperature"), d.temperature, 2);
    decimal(F("humidity"), d.humidity, 2);
    decimal(F("pressure"), d.pressure, 2);
    decimal(F("altitude"), d.altitude, 2);
    decimal(F("ax"), d.ax, 3);
    decimal(F("ay"), d.ay, 3);
    decimal(F("az"), d.az, 3);
    decimal(F("tilt_angle"), d.tilt_angle, 2);
    decimal(F("acceleration_magnitude"), d.acceleration_magnitude, 3);
    number(F("vibration"), d.vibration);
    number(F("sound"), d.sound);
    decimal(F("soil"), d.soil, 2);
    decimal(F("latitude"), d.latitude, 6);
    decimal(F("longitude"), d.longitude, 6);
    number(F("satellites"), d.satellites);

    key(F("classification"));
    Serial.print('"');
    Serial.print(d.classification);
    Serial.print('"');

    number(F("tilt_anomaly"), d.tilt_anomaly);
    number(F("vibration_anomaly"), d.vibration_anomaly);
    number(F("sound_anomaly"), d.sound_anomaly);
    number(F("temperature_anomaly"), d.temperature_anomaly);
    number(F("acceleration_anomaly"), d.acceleration_anomaly);
    if (edge) {
        number(F("edge_state"), edge->edge_state);
        if (edge->edge_state == 2) {
            number(F("edge_class"), edge->edge_class);
            number(F("edge_confidence"), edge->edge_confidence);
        }
        if (edge->edge_eta_min != 0xFFFF) number(F("edge_eta_min"), edge->edge_eta_min);
        decimal(F("edge_tilt_change"), edge->edge_tilt_change, 2);
        number(F("hops"), edge->hops);
        if (edge->hops) number(F("via"), edge->via);
    }
    number(F("rssi"), LoRa.packetRssi());
    decimal(F("snr"), LoRa.packetSnr(), 2);
    Serial.println('}');
}

void setup() {
    Serial.begin(115200);
    delay(1000);

    SPI.begin();
    LoRa.setPins(SS, RST, DIO0);

    if (!LoRa.begin(433E6)) {
        Serial.println(F("LORA_INIT_FAILED"));
        for (;;) delay(1000);
    }

    // Same radio settings as tx.ino
    LoRa.setSpreadingFactor(7);
    LoRa.setSignalBandwidth(125E3);
    LoRa.setCodingRate4(5);
    LoRa.enableCrc();

    Serial.println(F("LORA_RECEIVER_READY"));
}

void loop() {
    const int size = LoRa.parsePacket();
    if (size == 0) return;

    // 112 bytes from current nodes, 100 from nodes without prediction
    Frame frame = {};
    if ((size != sizeof(Frame) && size != sizeof(Node1Telemetry)) ||
        LoRa.readBytes(reinterpret_cast<uint8_t *>(&frame), size) != static_cast<size_t>(size)) {
        while (LoRa.available()) LoRa.read();
        return;
    }

    Node1Telemetry &data = frame.data;
    if (data.node_id < 1 || data.node_id > 254) return;
    data.classification[sizeof(data.classification) - 1] = '\0';
    printJSON(data, size == sizeof(Frame) ? &frame.edge : nullptr);
}
