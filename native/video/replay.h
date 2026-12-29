#pragma once

#include "avz_draw.h"
#include "layers.h"

namespace video {
// Suspend only the offline replay. The ordinary bridge never owns a fiber.
class ReplayLoop {
    using Draw = AFightDraw<Layers>;
    void* mainFiber = nullptr;
    void* fightFiber = nullptr;
    void (*run)() = nullptr;
    uint32_t initialCrt = 0;
    bool crtReady = false;

    static void WINAPI Fight(void* data) {
        auto* self = static_cast<ReplayLoop*>(data);
        // Wine can allocate a fresh CRT data block for the new fiber.
        self->crtReady = AWriteEngineCrtRand(self->initialCrt) == self->initialCrt;
        if (self->crtReady) self->run();
        self->run = nullptr;
        SwitchToFiber(self->mainFiber);
    }

public:
    ReplayLoop() = default;
    ReplayLoop(const ReplayLoop&) = delete;
    ReplayLoop& operator=(const ReplayLoop&) = delete;
    bool Active() const { return run != nullptr; }

    // Called instead of the ordinary update while replay owns this thread.
    bool Resume() {
        if (!run || GetCurrentFiber() != mainFiber) return false;
        SwitchToFiber(fightFiber);
        if (run) return true;
        DeleteFiber(fightFiber);
        bool ok = Draw::Uninstall();
        return ConvertFiberToThread() && ok && crtReady;
    }

    bool Start(void (*entry)()) {
        if (run || !entry) return false;
        initialCrt = AGetEngineCrtRand();
        mainFiber = ConvertThreadToFiber(nullptr);
        if (!mainFiber) return false;
        // No FLOAT_SWITCH: the fight must see flags raised by the game loop.
        fightFiber = CreateFiber(0, Fight, this);
        if (!fightFiber || !Draw::Install()) {
            if (fightFiber) DeleteFiber(fightFiber);
            ConvertFiberToThread();
            return false;
        }
        run = entry;
        return Resume();
    }

    bool Present(int tick, void (*report)(int, AFightFpFlags), Visibility options) {
        if (!run || GetCurrentFiber() != fightFiber || !Layers::Prepare(AGetMainObject(), options))
            return false;
        DWORD start = GetTickCount();
        do {
            AFightFpFlags raw{};
            auto result = Draw::Poll(tick, [this] { SwitchToFiber(mainFiber); }, raw);
            report(tick, raw);
            if (result != Draw::Result::Pending) return result == Draw::Result::Drawn;
        } while (GetTickCount() - start < 2000);
        return false;
    }
};

// Client coordinates only. Caller supplies an 800*600*4 byte BGRA buffer.
inline bool readPixels(int tick, unsigned char (&bgra)[800 * 600 * 4]) {
    if (!AGetMainObject() || AGetMainObject()->GameClock() != tick) return false;
    HWND window = AGetPvzBase()->Hwnd();
    RECT rect;
    if (!window || !GetClientRect(window, &rect) || rect.right != 800 || rect.bottom != 600)
        return false;
    HDC source = GetDC(window);
    if (!source) return false;
    HDC dest = CreateCompatibleDC(source);
    BITMAPINFO info{};
    info.bmiHeader = {sizeof(BITMAPINFOHEADER), 800, -600, 1, 32, BI_RGB, 0, 0, 0, 0, 0};
    void* bits = nullptr;
    HBITMAP bitmap = CreateDIBSection(source, &info, DIB_RGB_COLORS, &bits, nullptr, 0);
    HGDIOBJ old = bitmap && dest ? SelectObject(dest, bitmap) : nullptr;
    bool ok = old && old != HGDI_ERROR && BitBlt(dest, 0, 0, 800, 600, source, 0, 0, SRCCOPY)
        && GdiFlush() && AGetMainObject()->GameClock() == tick;
    if (ok) std::memcpy(bgra, bits, sizeof bgra);
    if (old && old != HGDI_ERROR) SelectObject(dest, old);
    if (bitmap) DeleteObject(bitmap);
    if (dest) DeleteDC(dest);
    ReleaseDC(window, source);
    return ok;
}
} // namespace video
