// A normalized root is immutable for one isolated process. Always validate
// before calling the engine, even for input already checked by the daemon.
struct Root {
    struct Cell {
        int row, col, type, pad, shell;
    };
    int mode, flags, sun, count;
    int deck[10];
    Cell layout[6*9];

    bool saved() const { return count == -1; }
    int rows() const { return mode==13 || mode==14 ? 6 : 5; }

    void read() {
        auto* f=std::fopen("Z:/scenario/root.txt", "rb");
        require(f, "missing_root");
        auto number = [f](int low, int high) {
            char buf[16];
            int value = 0;
            require(std::fscanf(f,"%15s",buf)==1, "incomplete_root");
            const auto end = buf + std::strlen(buf);
            auto result = std::from_chars(buf, end, value);
            require(result.ec == std::errc{} && result.ptr==end && value>=low && value<=high,
                    "invalid_root");
            return value;
        };
        number(1,1);
        mode = number(11,15);
        flags = number(-1,0x7ffffffe);
        sun = number(-1,9990);
        count = number(-1,rows()*9);
        require((flags==-1 ? saved() : flags%2==0) && (sun>=0 || saved()),"root_values");
        bool selected[89]{};
        bool imitator=false;
        for (int& card:deck) {
            card = number(0,88);
            require(card!=48 && !selected[card] && (card<49 || !imitator), "invalid_deck");
            selected[card]=true;
            if (card>=49) imitator=true;
        }
        bool occupied[6][9]{};
        for (int i=0;i<count;++i) {
            auto& cell=layout[i];
            cell={number(1,rows()),number(1,9),number(0,47),number(0,1),number(0,1)};
            auto& used = occupied[cell.row-1][cell.col-1];
            require(!used && (!cell.pad || (rows()==6 && (cell.row==3 || cell.row==4)
                    && cell.type!=16)) && (!cell.shell || cell.type!=30),"invalid_cell");
            used=true;
        }
        char extra;
        require(std::fscanf(f," %c",&extra)==EOF && std::feof(f), "extra_root_input");
        std::fclose(f);
    }
};

Root root{};

void seedGlobalMT() {
    unsigned localSeed=seed;
    asm volatile("movl $0x75a910, %%eax; movl $0x5a9890, %%edx; call *%%edx"
        : "+c"(localSeed) : : "eax","edx","cc","memory");
}

void setup(AMainObject* b) {
    if (root.saved()) {
        constexpr char path[] = "Z:/scenario/game.dat";
        auto* file = std::fopen(path, "rb");
        require(file != nullptr, "missing_save");
        const auto* error = avz::en1051::CheckOpening(file, root.mode, root.sun);
        std::fclose(file);
        require(error == nullptr, error);
        uint8_t pvzStr[28] = {};
        void* tmpPtr = pvzStr;
        AAsm::MakePvzString(path, &pvzStr);
        int loaded=0;
        // EnterGame created a fresh board with a live card chooser. Use the
        // engine's file reader from AAsm::LoadGame, omitting its board
        // replacement, resume, and script-queue updates: those would skip
        // selection. The caller provided a read-only save for this mode.
        asm volatile(
            "pushl %[tmpPtr];"
            "movl 0x6a9ec0, %%ecx;"
            "movl 0x768(%%ecx), %%ecx;"
            "movl $0x481fe0, %%eax;"
            "call *%%eax;"
            "addl $0x4, %%esp;"
            "movzbl %%al, %%eax;"
            : "=a"(loaded)
            : [tmpPtr] "rm"(tmpPtr)
            : "ebx", "ecx", "edx", "edi", "esi", "memory", "cc");
        AAsm::FreePvzString(&pvzStr);
        // Wave zero alone also occurs in continued fights. Such saves may
        // contain a live card bank and must not re-enter the chooser.
        require(loaded==1 && AGetMainObject()==b && b->SelectCardUi_m() &&
                b->GameClock()==0 && b->Wave()==0 && b->ZombieCount()==0 && b->TotalWave()==20,
                "not_a_card_selection_save");
        AGetPvzBase()->GameUi()=AAsm::LEVEL_INTRO;
    } else {
        b->CompletedRounds()=root.flags/2;
        b->Sun()=root.sun;
    }
    std::fprintf(logFile, "mode=%d scene=%d rounds=%d sun=%d wave=%d plants=%d tick=%d\n",
                 root.mode,b->Scene(),b->CompletedRounds(),b->Sun(),b->Wave(),b->PlantCount(),b->GameClock());
    require(b->Scene()==root.mode-11 && b->CompletedRounds()>=0 && b->CompletedRounds()<=0x3fffffff &&
            (root.flags<0 || b->CompletedRounds()*2==root.flags) &&
            (root.sun<0 || b->Sun()==root.sun),"root_mismatch");

    // EN 1051: seed board, global MT and thread-local CRT before generating
    // the survival wave table, exactly once per root. Never reseed a checkout.
    b->MRef<unsigned>(0x561c)=seed;
    seedGlobalMT();
    require(AWriteEngineCrtRand(seed)==seed, "crt_seed");
    auto* board=b;
    asm volatile("movl $0x40abb0, %%edx; call *%%edx"
        : "+a"(board) : : "edx","ecx","cc","memory");
    require(b->TotalWave()==20, "wave_count");
    if (root.saved()) return;

    int expected=0;
    for (int i=0; i<root.count; ++i) {
        auto [r,c,k,pad,shell]=root.layout[i];
        if (pad) AAsm::PutPlant(r-1,c-1,APlantType(16));
        AAsm::PutPlant(r-1,c-1,APlantType(k));
        if (shell) AAsm::PutPlant(r-1,c-1,APlantType(30));
        expected+=1+pad+shell;
    }
    require(b->PlantCount()==expected, "plant_count");
}
