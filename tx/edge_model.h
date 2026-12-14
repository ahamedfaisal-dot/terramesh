/*
  On-node movement prediction. Same steps as engine.py + model.py on the PC,
  so the node and the dashboard judge the same way. No Arduino calls here:
  dashboard/tests/test_edge.py compiles it on a PC and compares the two.
*/
#pragma once

#include <math.h>
#include <stdint.h>
#include "edge_weights.h"

namespace edge {

enum State : uint8_t { ZEROING = 0, COLLECTING = 1, READY = 2 };

constexpr int      CAPACITY            = 128;   // holds 60 s of 500 ms reports
constexpr int      BASELINE_SAMPLES    = 20;
constexpr int      SMOOTHING           = 6;
constexpr uint32_t WINDOW_MS           = 60000;
constexpr uint32_t MIN_MS              = 30000;
constexpr uint32_t BLOCK_MS            = 3000;
constexpr float    BASELINE_SPREAD_DEG = 1.5f;
constexpr float    WATCH_DEG           = 1.0f;  // keep equal to config.json
constexpr float    CRITICAL_DEG        = 6.0f;
constexpr uint16_t NO_ETA              = 0xFFFF;

struct Result {
    uint8_t  state;
    uint8_t  label;        // 0 stable, 1 disturbance, 2 slow creep, 3 rapid
    uint8_t  confidence;   // percent
    uint16_t etaMinutes;   // to the critical tilt at the present rate
    float    tiltChange;   // degrees from the node's baseline, NAN while zeroing
};

inline float median(float *v, int n) {   // sorts v
    for (int i = 1; i < n; i++) {
        const float x = v[i];
        int j = i - 1;
        while (j >= 0 && v[j] > x) { v[j + 1] = v[j]; j--; }
        v[j + 1] = x;
    }
    return (n & 1) ? v[n / 2] : 0.5f * (v[n / 2 - 1] + v[n / 2]);
}

inline bool unit(const float in[3], float out[3]) {
    const float n = sqrtf(in[0] * in[0] + in[1] * in[1] + in[2] * in[2]);
    if (!(n > 1e-6f)) return false;
    for (int i = 0; i < 3; i++) out[i] = in[i] / n;
    return true;
}

inline float angleDeg(const float a[3], const float b[3]) {
    // atan2 form: stays accurate in single precision for very small angles
    const float cx = a[1] * b[2] - a[2] * b[1];
    const float cy = a[2] * b[0] - a[0] * b[2];
    const float cz = a[0] * b[1] - a[1] * b[0];
    const float dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    return atan2f(sqrtf(cx * cx + cy * cy + cz * cz), dot) * 57.2957795f;
}

inline void medianVector(const float (*v)[3], int n, float out[3]) {
    float column[BASELINE_SAMPLES];
    for (int axis = 0; axis < 3; axis++) {
        for (int i = 0; i < n; i++) column[i] = v[i][axis];
        out[axis] = median(column, n);
    }
}

// slope per minute of v against t (seconds)
inline void fit(const float *t, const float *v, int n, float &perMinute, float &meanV, float &meanT) {
    float st = 0, sv = 0;
    for (int i = 0; i < n; i++) { st += t[i]; sv += v[i]; }
    meanT = st / n;
    meanV = sv / n;
    float den = 0, num = 0;
    for (int i = 0; i < n; i++) {
        den += (t[i] - meanT) * (t[i] - meanT);
        num += (t[i] - meanT) * (v[i] - meanV);
    }
    perMinute = den > 0 ? 60.0f * num / den : 0.0f;
}

class Predictor {
public:
    float baseline[3] = {0, 0, 0};
    bool  hasBaseline = false;
    bool  baselineChanged = false;   // set when a new one is recorded, for saving

    void setBaseline(const float v[3]) {
        for (int i = 0; i < 3; i++) baseline[i] = v[i];
        hasBaseline = true;
    }

    void rezero() {
        hasBaseline = false;
        calibCount = calibNext = 0;
        head = count = 0;
        haveProbs = false;
    }

    // one call per report: averaged acceleration, vibration flag, peak magnitude
    Result update(uint32_t ms, const float a[3], bool vibration, float magnitude) {
        Result out = {ZEROING, 0, 0, NO_ETA, NAN};
        float check[3];
        if (!unit(a, check)) return out;

        for (int i = 0; i < 3; i++) recent[recentNext][i] = a[i];
        recentNext = (recentNext + 1) % SMOOTHING;
        if (recentCount < SMOOTHING) recentCount++;
        if (!hasBaseline) calibrate(a);
        if (!hasBaseline) return out;

        float smooth[3], current[3], base[3];
        medianVector(recent, recentCount, smooth);
        if (!unit(smooth, current) || !unit(baseline, base)) return out;
        out.tiltChange = angleDeg(current, base);
        out.state = COLLECTING;

        if (count == CAPACITY) drop();
        window[(head + count) % CAPACITY] = {ms, out.tiltChange, magnitude, vibration};
        count++;
        while (ms - window[head].ms > WINDOW_MS) drop();

        float x[EDGE_INPUTS], rate;
        if (!features(x, rate)) return out;

        float p[EDGE_CLASSES];
        forward(x, p);
        int best = 0;
        for (int k = 0; k < EDGE_CLASSES; k++) {
            probs[k] = haveProbs ? 0.85f * probs[k] + 0.15f * p[k] : p[k];
            if (probs[k] > probs[best]) best = k;
        }
        haveProbs = true;
        out.state = READY;
        out.label = best;
        out.confidence = static_cast<uint8_t>(probs[best] * 100.0f + 0.5f);
        if (rate > 0.05f && out.tiltChange >= WATCH_DEG && out.tiltChange < CRITICAL_DEG) {
            const float minutes = (CRITICAL_DEG - out.tiltChange) / rate;
            out.etaMinutes = minutes < 65000.0f ? static_cast<uint16_t>(minutes + 0.5f) : 65000;
        }
        return out;
    }

    float probs[EDGE_CLASSES] = {0};

private:
    struct Sample { uint32_t ms; float tilt, magnitude; bool vibration; };

    float  recent[SMOOTHING][3];
    float  calib[BASELINE_SAMPLES][3];
    Sample window[CAPACITY];
    float  t[CAPACITY], v[CAPACITY], scratch[CAPACITY], medians[CAPACITY];
    int    recentCount = 0, recentNext = 0, calibCount = 0, calibNext = 0, head = 0, count = 0;
    bool   haveProbs = false;

    void drop() { head = (head + 1) % CAPACITY; count--; }

    void calibrate(const float a[3]) {
        for (int i = 0; i < 3; i++) calib[calibNext][i] = a[i];
        calibNext = (calibNext + 1) % BASELINE_SAMPLES;
        if (calibCount < BASELINE_SAMPLES) calibCount++;
        if (calibCount < BASELINE_SAMPLES) return;

        float middle[3], direction[3], u[3];
        medianVector(calib, BASELINE_SAMPLES, middle);
        if (!unit(middle, direction)) return;
        for (int i = 0; i < BASELINE_SAMPLES; i++) {
            if (!unit(calib[i], u) || angleDeg(u, direction) > BASELINE_SPREAD_DEG) return;  // being handled
        }
        setBaseline(middle);
        baselineChanged = true;
    }

    bool features(float *x, float &rate) {
        if (count < 20) return false;
        const uint32_t start = window[head].ms;
        if (window[(head + count - 1) % CAPACITY].ms - start < MIN_MS) return false;

        int blocks = 0, inBlock = 0, vibrations = 0;
        uint32_t block = 0;
        for (int i = 0; i < count; i++) {
            const Sample &s = window[(head + i) % CAPACITY];
            t[i] = (s.ms - start) / 1000.0f;
            v[i] = s.tilt;
            vibrations += s.vibration;
            const uint32_t index = (s.ms - start) / BLOCK_MS;
            if (inBlock && index != block) {
                medians[blocks++] = median(scratch, inBlock);
                inBlock = 0;
            }
            block = index;
            scratch[inBlock++] = s.tilt;
        }
        medians[blocks++] = median(scratch, inBlock);

        float jump = 0, travelled = 0, low = medians[0], high = medians[0];
        for (int i = 1; i < blocks; i++) {
            const float step = fabsf(medians[i] - medians[i - 1]);
            if (step > jump) jump = step;
            travelled += step;
            if (medians[i] < low) low = medians[i];
            if (medians[i] > high) high = medians[i];
        }

        float meanV, meanT, first, second, unusedV, unusedT;
        fit(t, v, count, rate, meanV, meanT);
        const int half = count / 2;
        fit(t, v, half, first, unusedV, unusedT);
        fit(t + half, v + half, count - half, second, unusedV, unusedT);

        float squares = 0;
        for (int i = 0; i < count; i++) {
            const float r = v[i] - meanV - rate / 60.0f * (t[i] - meanT);
            squares += r * r;
        }

        // spread of acceleration in blocks of 6 reports: median and largest
        int spreads = 0;
        for (int i = 0; i + 6 <= count; i += 6) {
            float mean = 0, var = 0;
            for (int j = 0; j < 6; j++) mean += window[(head + i + j) % CAPACITY].magnitude;
            mean /= 6;
            for (int j = 0; j < 6; j++) {
                const float d = window[(head + i + j) % CAPACITY].magnitude - mean;
                var += d * d;
            }
            scratch[spreads++] = sqrtf(var / 6);
        }
        float jitter = 0, peak = 0;
        if (spreads) {
            jitter = median(scratch, spreads);
            peak = scratch[spreads - 1];
        }

        for (int i = 0; i < 6; i++) scratch[i] = v[count - 6 + i];

        x[0] = log1pf(median(scratch, 6));
        x[1] = asinhf(rate * 2);
        x[2] = asinhf(second - first);
        x[3] = log1pf(jump * 4);
        x[4] = jump / (high - low + 0.15f);
        x[5] = (medians[blocks - 1] - medians[0]) / (travelled + 0.15f);
        x[6] = log1pf(sqrtf(squares / count) * 10);
        x[7] = static_cast<float>(vibrations) / count;
        x[8] = log1pf((jitter + 0.3f * peak) * 20);
        return true;
    }

    static void forward(const float *x, float *p) {
        float hidden[EDGE_HIDDEN];
        for (int j = 0; j < EDGE_HIDDEN; j++) {
            float sum = EDGE_B1[j];
            for (int i = 0; i < EDGE_INPUTS; i++) sum += EDGE_W1[j][i] * (x[i] - EDGE_MEAN[i]) / EDGE_STD[i];
            hidden[j] = tanhf(sum);
        }
        float top = -1e30f, total = 0;
        for (int k = 0; k < EDGE_CLASSES; k++) {
            float sum = EDGE_B2[k];
            for (int j = 0; j < EDGE_HIDDEN; j++) sum += EDGE_W2[k][j] * hidden[j];
            p[k] = sum;
            if (sum > top) top = sum;
        }
        for (int k = 0; k < EDGE_CLASSES; k++) { p[k] = expf(p[k] - top); total += p[k]; }
        for (int k = 0; k < EDGE_CLASSES; k++) p[k] /= total;
    }
};

}  // namespace edge
