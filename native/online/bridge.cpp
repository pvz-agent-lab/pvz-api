// EN 1051 online game-thread bridge. The caller supplies the complete root at runtime.
#include <charconv>
#include "avz_asm.h"
#include "avz_branch.h"
#ifdef PVZ_OFFLINE_VIDEO
#include "../video/replay.h"
#endif
#include "save_check.h"
#include <array>
#include <bit>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>

namespace {
using Clock = std::chrono::steady_clock;
unsigned seed;
bool exportSave = false;
FILE* logFile;
FILE* fpLog;
int previousUi = -1;
bool finished = false;

void finish(const char* status) {
    finished = true;
    std::fprintf(logFile, "result %s\n", status);
    std::fflush(logFile);
    if (auto* f = std::fopen("Z:/out/finished", "w")) {
        std::fprintf(f, "%s\n", status);
        std::fclose(f);
    }
}
void require(bool ok, const char* reason) {
    if (!ok) {
        finish(reason);
        ExitProcess(2);
    }
}

#include "scenario.inc"
#ifdef PVZ_OFFLINE_VIDEO
#include "../video/present.inc"
#endif

// At card selection, type flags can include non-displayed types, while
// preview objects can include extra display models such as the ducky tube.
using TypeMask = std::array<bool, AGIGA_GARGANTUAR + 1>;
TypeMask chooserTypes{}, previewOnlyTypes{};

void captureChooserTypes(AMainObject* board) {
    const bool* types=board->ZombieTypeList();
    TypeMask visible{};
    std::fputs("chooser preview", logFile);
    for (int i=0; i<board->ZombieCountMax(); ++i) {
        auto& z=board->ZombieArray()[i];
        if (z.IsDisappeared()) continue;
        int type=z.Type();
        if (type>=0 && type<=AGIGA_GARGANTUAR) {
            visible[type]=true;
            std::fprintf(logFile, " %d", type);
        }
    }
    std::fputc('\n', logFile);
    std::fputs("chooser types ", logFile);
    for (size_t i=0; i<chooserTypes.size(); ++i) {
        chooserTypes[i]=visible[i] && types[i];
        previewOnlyTypes[i]=visible[i] && !types[i];
        std::fputc(types[i] ? '1' : '0', logFile);
    }
    std::fputc('\n', logFile);
}

void writeTypeList(FILE* f, const TypeMask& mask) {
    std::fputc('[', f);
    bool comma=false;
    for (size_t i=0; i<mask.size(); ++i) {
        if (!mask[i]) continue;
        std::fprintf(f, "%s%u", comma ? "," : "", unsigned(i));
        comma=true;
    }
    std::fputs("],", f);
}

void writeChooserTypes(FILE* f) {
    std::fputs(R"("zombie_types":)", f);
    writeTypeList(f, chooserTypes);
    std::fputs(R"("preview_only_types":)", f);
    writeTypeList(f, previewOnlyTypes);
}

// Save full MT words, not a cursor or a short board digest. Each line is one
// ordered boundary. Float coordinates use IEEE bits to avoid decimal rounding.
void record(FILE* f, int n, const char* event, int previousRounds=-1) {
#ifdef PVZ_OFFLINE_VIDEO
    presentBoundary(n);
#endif
    auto* b = AGetMainObject();
    const auto s = AFightSideState::Read();
    require(s.x87Control==0x027f && s.mxcsr==0x1f80,"fp_boundary");
    std::fprintf(f, R"({"n":%d,"event":"%s","ui":%d,"tick":%d,"wave":%d,"refresh":%d,"sun":%d,)",
        n,event,AGetPvzBase()->GameUi(),b->GameClock(),b->Wave(),b->RefreshCountdown(),b->Sun());
    if (previousRounds>=0)
        std::fprintf(f, R"("previous_flags":%u,"flags":%u,)", 2u*previousRounds,2u*b->CompletedRounds());
    std::fprintf(f, R"("mj":%d,"app":%d,"x87":%u,"mxcsr":%u,"crt":%u,"cursor":%u,"mt":")",
        s.mj,s.appUpdates,unsigned(s.x87Control),s.mxcsr,s.crt,s.mt.cursor);
    static constexpr char hex[] = "0123456789abcdef";
    char buf[8*AMTRand::WORD_COUNT];
    auto* next = buf;
    for (auto value : s.mt.words)
        for (int shift = 28; shift >= 0; shift -= 4) *next++ = hex[(value >> shift) & 15];
    std::fwrite(buf, 1, sizeof(buf), f);
    std::fputs(R"(","poolKeys":[)",f);
    for (unsigned i=0;i<s.poolKeys.size();i++)
        std::fprintf(f,"%s%u",i?",":"",s.poolKeys[i]);
    std::fputs(R"(],"cards":[)", f);
    for (int i=0; i<10; ++i) {
        auto& c = b->SeedArray()[i];
        const bool active=AGetPvzBase()->GameUi()==3 && c.Type()>=0 && c.Type()<=48;
        const int cost=active ? AAsm::GetSeedSunVal(c.Type(),c.ImitatorType()) : -1;
        std::fprintf(f,"%s[%d,%d,%d,%d,%d,%d,%d]",i?",":"",c.Type(),c.ImitatorType(),
            c.Cd(),c.InitialCd(),int(c.IsUsable()),cost,int(active && AAsm::IsSeedUsable(&c)));
    }
    std::fputs(R"(],"plants":[)", f);
    bool comma = false;
    for (int i=0; i<b->PlantCountMax(); ++i) {
        auto& p = b->PlantArray()[i];
        if (p.IsDisappeared()) continue;
        std::fprintf(f,"%s[%u,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d]",comma?",":"",p.Id(),p.Row()+1,p.Col()+1,
            p.Type(),p.Hp(),p.State(),p.StateCountdown(),p.ShootCountdown(),p.ExplodeCountdown(),int(p.IsCrushed()),int(p.IsSleeping()));
        comma=true;
    }
    std::fputs(R"(],"zombies":[)", f);
    comma = false;
    for (int i=0; i<b->ZombieCountMax(); ++i) {
        auto& z=b->ZombieArray()[i];
        if (z.IsDisappeared()) continue;
        std::fprintf(f,"%s[%u,%d,%d,%u,%u,%u,%d,%d,%d,%d,%d,%d,%d,%d,%d]",comma?",":"",z.Id(),z.Row()+1,z.Type(),
            std::bit_cast<uint32_t>(z.Abscissa()),std::bit_cast<uint32_t>(z.Ordinate()),std::bit_cast<uint32_t>(z.Speed()),
            z.Hp(),z.OneHp(),z.TwoHp(),z.State(),z.StateCountdown(),z.FreezeCountdown(),z.SlowCountdown(),z.FixationCountdown(),int(z.IsEat()));
        comma=true;
    }
    std::fputs(R"(],"projectiles":[)",f);
    comma=false;
    for (int i=0; i<b->ProjectileCountMax(); ++i) {
        auto& p=b->ProjectileArray()[i];
        if (p.IsDisappeared()) continue;
        std::fprintf(f,"%s[%u,%d,%d]",comma?",":"",p.Id(),p.Type(),p.ExistTime());
        comma=true;
    }
    // EN 1051 Board::mLawnMowers DataArray live count, not its allocation key.
    std::fprintf(f,R"(],"mower_count":%d,"grid_items":[)",b->MRef<int>(0x110));
    comma=false;
    for (int i=0; i<b->PlaceItemCountMax(); ++i) {
        auto& g=b->PlaceItemArray()[i];
        if (g.IsDisappeared()) continue;
        std::fprintf(f,"%s[%u,%d,%d,%d,%d]",comma?",":"",g.Id(),g.Type(),g.Row()+1,g.Col()+1,g.Value());
        comma=true;
    }
    std::fputs(R"(],"items":[)",f);
    comma=false;
    for (int i=0; i<b->ItemCountMax(); ++i) {
        auto& item=b->ItemArray()[i];
        if (item.IsDisappeared()) continue;
        std::fprintf(f,"%s[%u,%d,%u,%u,%d]",comma?",":"",item.Id(),item.Type(),
            std::bit_cast<uint32_t>(item.Abscissa()),std::bit_cast<uint32_t>(item.Ordinate()),int(item.IsCollected()));
        comma=true;
    }
    std::fputs("]}\n",f);
}

FILE* trace(const char* path) {
    auto* f=std::fopen(path,"wb");
    require(f!=nullptr,"open_trace");
    return f;
}
#include "live.inc"

void startFight() {

    auto* b=AGetMainObject();
    for (int i=0;i<10;i++) {
        auto& card=b->SeedArray()[i];
        require((card.Type()==48 ? 49+card.ImitatorType() : card.Type())==root.deck[i],"deck");
    }
    // Establish clocks and floating-point state once at the initial boundary.
    auto initial=AFightSideState::Read();
    initial.mj=10000;
    initial.appUpdates=10000;
    initial.x87Control=0x027f;
    initial.mxcsr=0x1f80;
    require(initial.Restore(),"clock_fp_anchor");
    require(AClearFightFpFlags(),"fp_anchor");
    fpLog=trace("Z:/out/raw-fp.csv");
    std::fputs("event,index,x87_flags,mxcsr_flags\nprefix,0,0,0\n",fpLog);
    auto* list=trace("Z:/out/waves.bin");
    require(std::fwrite(b->ZombieList(),sizeof(uint32_t),1000,list)==1000 && !std::fclose(list),"wave_io");

#ifdef PVZ_OFFLINE_VIDEO
    if (startVideo()) return;
#endif
    live();
}

void update() {
    static int selecting=-1;
    static bool entered=false;
    auto* app=AGetPvzBase();
    int ui=app->GameUi();
    if(ui!=previousUi){
        std::fprintf(logFile,"UI %d\n",ui);
        previousUi=ui;
    }
    if (!entered && ui==AAsm::MENU && app->MPtr(0x82c)) {
        entered=true;
        app->TickMs()=1;
        // Day layouts draw the first sun timer during board creation, before
        // setup() anchors the wave and fight streams. Keep the native draw.
        // A native save supplies its own pre-existing board and timers.
        if (!root.saved()) seedGlobalMT();
        AAsm::EnterGame(root.mode);
        return;
    }
    auto* board=AGetMainObject();
    if (!entered || !board) return;
    if (ui==AAsm::LEVEL_INTRO) {
        if (selecting<0) {
            setup(board);
            selecting=0;
            if (exportSave) {
                require(board->ZombieCount()==0,"exporting_after_spawn");
                AAsm::SaveBoardFile("Z:/out/game.dat");
                finish("completed");
                return;
            }
        }
        if(board->Words()->DisappearCountdown() || board->SelectCardUi_m()->OrizontalScreenOffset()!=4250)return;
        if(selecting==0) captureChooserTypes(board);
        if(selecting<10) {
            int k=root.deck[selecting++];
            if(k>=49)AAsm::ChooseImitatorCard(k-49);
            else AAsm::ChooseCard(k);
        } else if(selecting==10){AAsm::PickRandomSeeds();selecting++;}
    }
    if (ui==AAsm::PLAYING) {
        require(selecting==11, "not_a_card_selection_save");
        require(board->Scene()==root.mode-11 && board->TotalWave()==20 && board->Wave()==0,
                "wrong_battle_root");
        startFight();
    }
}
}

extern "C" void __cdecl onlineStep() {
    if(!logFile) {
        logFile=std::fopen("Z:/out/probe.log","w");
        if(!logFile)ExitProcess(3);
        std::setvbuf(logFile,nullptr,_IONBF,0);
        auto* f=std::fopen("config.txt","r");
        require(f && std::fscanf(f,"%u",&seed)==1 && seed && seed<=0x7fffffffu,"seed");
        std::fclose(f);
        exportSave = std::getenv("PVZ_EXPORT_ROOT")!=nullptr;
        root.read();
        require(!exportSave || !root.saved(),"export_existing_save");
        require(AIsRngLayoutValid(),"rng_layout");
    }
    if(finished)return;
#ifdef PVZ_OFFLINE_VIDEO
    if (drawing.Active()) {
        require(drawing.Resume(), "resume_failed");
        return;
    }
#endif
    update();
#ifdef PVZ_OFFLINE_VIDEO
    if (drawing.Active()) return;
#endif
    if(!finished) AAsm::GameTotalLoop();
}

BOOL APIENTRY DllMain(HINSTANCE,DWORD reason,LPVOID) {
    if(reason==DLL_PROCESS_ATTACH){
        auto* slot=reinterpret_cast<uintptr_t*>(0x667bc0);
        DWORD old;
        if(*slot!=0x452650 || !VirtualProtect(slot,sizeof(*slot),PAGE_READWRITE,&old))return FALSE;
        *slot=reinterpret_cast<uintptr_t>(&onlineStep);
        VirtualProtect(slot,sizeof(*slot),old,&old);
    }
    return TRUE;
}
