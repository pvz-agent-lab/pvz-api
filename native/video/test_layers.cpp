#include "layers.h"

static bool checkLayers() {
    for (int mask = 0; mask < 8; ++mask) {
        video::Visibility options{bool(mask & 1), bool(mask & 2), bool(mask & 4)};
        for (int type = 0; type < 20; ++type) {
            const bool expected = (type >= 1 && type <= 3 && (mask & 2))
                || (type >= 4 && type <= 6 && (mask & 4));
            if (options.HideItem(type) != expected) return false;
        }
    }
    return true;
}

int main() {
    return checkLayers() ? 0 : 1;
}
