#pragma once

#include "avz_pvz_struct.h"
#include <cstring>
#include <vector>

namespace video {
struct Visibility {
    bool hideFog = false;
    bool hideDrops = false;
    bool hideSun = false;

    constexpr bool HideItem(int type) const noexcept {
        // Silver, gold, diamond / normal, small, large sun.
        return (hideDrops && type >= 1 && type <= 3)
            || (hideSun && type >= 4 && type <= 6);
    }
};

// The offline worker owns one board. Reserve before yielding so the draw
// callback never allocates while part of the board is hidden.
class Layers {
    static inline Visibility options;
    static inline std::vector<AItem*> hidden;
    int* fog = nullptr;
    int alpha[9 * 7];

public:
    static bool Prepare(AMainObject* board, Visibility selected) {
        if (!board) return false;
        if (selected.hideDrops || selected.hideSun) {
            if (board->ItemCountMax() < 0 || board->ItemCountMax() > board->ItemLimit())
                return false;
            hidden.reserve(board->ItemCountMax());
        }
        options = selected;
        return true;
    }

    explicit Layers(AMainObject* b) noexcept {
        if (options.hideFog && b->Scene() == 3) {
            fog = b->MVal<int*>(0x4c8);
            std::memcpy(alpha, fog, sizeof alpha);
            std::memset(fog, 0, sizeof alpha);
        }
        if (!options.hideDrops && !options.hideSun) return;
        for (int i = 0; i < b->ItemCountMax(); ++i) {
            auto& item = b->ItemArray()[i];
            if (item.IsDisappeared() || !options.HideItem(item.Type())) continue;
            if (item.MRef<bool>(0x18)) {
                hidden.push_back(&item);
                item.MRef<bool>(0x18) = false;
            }
        }
    }

    Layers(const Layers&) = delete;
    Layers& operator=(const Layers&) = delete;
    ~Layers() {
        for (auto* item : hidden) item->MRef<bool>(0x18) = true;
        hidden.clear();
        if (fog) std::memcpy(fog, alpha, sizeof alpha);
    }
};
} // namespace video
