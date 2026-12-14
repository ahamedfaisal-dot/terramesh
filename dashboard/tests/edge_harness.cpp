// Feeds reports from stdin through the node's predictor and prints what it decides.
#include <cstdio>
#include "../../tx/edge_model.h"

int main() {
    static edge::Predictor predictor;
    unsigned long ms;
    float a[3], magnitude;
    int vibration;
    while (std::scanf("%lu %f %f %f %d %f", &ms, &a[0], &a[1], &a[2], &vibration, &magnitude) == 6) {
        const edge::Result r = predictor.update(static_cast<uint32_t>(ms), a, vibration != 0, magnitude);
        std::printf("%u %u %u %u %.5f", r.state, r.label, r.confidence, r.etaMinutes,
                    r.state == edge::ZEROING ? -1.0f : r.tiltChange);
        for (int k = 0; k < EDGE_CLASSES; k++) std::printf(" %.6f", predictor.probs[k]);
        std::printf("\n");
    }
}
