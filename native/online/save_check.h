#ifndef AVZ_ONLINE_SAVE_CHECK_H
#define AVZ_ONLINE_SAVE_CHECK_H

#include <array>
#include <bit>
#include <cstdint>
#include <cstdio>
#include <cstring>

namespace avz::en1051 {
// The caller supplies a trusted, read-only input. Check its framing and
// selection boundary before letting the game's loader touch the board.
inline const char* CheckOpening(std::FILE* file, int mode, int sun) {
    static_assert(std::endian::native == std::endian::little);
    constexpr uint32_t header[] = {12, 0xfeeddead, 2, 0xb7eff6a8, 0x564c};
    std::array<unsigned char, 0x5660> prefix;
    uint32_t footer;
    if (std::fread(prefix.data(), 1, prefix.size(), file) != prefix.size()
        || std::memcmp(prefix.data(), header, sizeof(header)) != 0
        || std::fseek(file, -4, SEEK_END) != 0
        || std::fread(&footer, sizeof(footer), 1, file) != 1 || footer != 0xfeeddead)
        return "invalid_save_framing";
    const long length = std::ftell(file);
    if (length < long(prefix.size()) || length > 16 * 1024 * 1024)
        return "invalid_save_framing";

    // EN 1051 serializes Board+0x164 at file offset 0x14.
    auto field = [&](std::size_t offset) {
        int32_t value;
        std::memcpy(&value, prefix.data() + offset, sizeof(value));
        return value;
    };
    if (field(0x5418) != 0 || field(0x542c) != 0 || field(0x5414) != 20)
        return "not_a_card_selection_save";
    if (field(0x53fc) != mode - 11 || (sun >= 0 && field(0x5410) != sun))
        return "root_mismatch";
    return nullptr;
}
}
#endif
