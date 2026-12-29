// Offline builds only. One bounded queue inside the disposable worker.
// The consumer verifies the corresponding state rows independently.
void live();
video::ReplayLoop drawing;
int videoSerial = 0, plannedSerial = -1, plannedIndex, plannedTick, media = 0;
FILE* schedule = nullptr;
bool copyPixels = false;
video::Visibility layers;

void nextPresentation() {
    int read = std::fscanf(schedule, "%d %d %d", &plannedSerial, &plannedIndex, &plannedTick);
    if (read == EOF && std::feof(schedule)) plannedSerial = -1;
    else require(read == 3, "bad_frame_plan");
}

void reportReturn(int tick, AFightFpFlags raw) {
    std::fprintf(fpLog, "return,%d,%u,%u\n", tick, unsigned(raw.x87), raw.mxcsr);
}

void presentBoundary(int index) {
    while (plannedSerial == videoSerial && plannedIndex == index) {
        int tick = AGetMainObject()->GameClock();
        std::fprintf(logFile, "present %d seq=%d index=%d tick=%d\n", media, videoSerial, index, tick);
        require(tick == plannedTick, "wrong_frame_tick");
        // The first presentation can still expose the pre-replay client
        // surface under Wine. Prime it without advancing or writing a frame.
        if (media == 0)
            require(drawing.Present(tick, reportReturn, layers), "prime_failed");
        bool drawn = drawing.Present(tick, reportReturn, layers);
        std::fflush(fpLog);
        require(drawn, "draw_failed");
        if (copyPixels) {
            static unsigned char pixels[800 * 600 * 4];
            require(video::readPixels(tick, pixels), "pixel_copy_failed");
            AFightFpFlags raw{};
            bool ok = AFinishFightFp(raw);
            std::fprintf(fpLog,"copy,%d,%u,%u\n",tick,unsigned(raw.x87),raw.mxcsr);
            require(ok, "copy_fp_boundary");
            char path[64];
            std::snprintf(path, sizeof(path), "Z:/out/frame-%d", media % 8);
            DWORD start = GetTickCount();
            while (GetFileAttributesA(path) != INVALID_FILE_ATTRIBUTES) {
                require(GetTickCount() - start < 15000, "recorder_stalled");
                Sleep(1);
            }
            auto* out = std::fopen("Z:/out/frame.tmp", "wb");
            require(out && std::fwrite(pixels, 1, sizeof pixels, out) == sizeof pixels
                    && !std::fclose(out) && !std::rename("Z:/out/frame.tmp", path), "frame_write");
        }
        ++media;
        nextPresentation();
    }
}

bool startVideo() {
    const char* mode = std::getenv("PVZ_PRESENT");
    if (!mode || !std::strcmp(mode, "logic")) return false;
    copyPixels = !std::strcmp(mode, "video");
    require(copyPixels || !std::strcmp(mode, "loop"), "bad_video_mode");
    schedule = std::fopen("Z:/out/plan", "rb");
    require(schedule != nullptr, "missing_plan");
    int mask;
    require(std::fscanf(schedule, "layers %d", &mask) == 1 && mask >= 0 && mask <= 7, "bad_layers");
    layers = {bool(mask & 1), bool(mask & 2), bool(mask & 4)};
    nextPresentation();
    require(drawing.Start(live), "draw_start_failed");
    return true;
}
