// Online EN 1051 command loop. The private mailbox
// is single-producer/single-consumer. Publication uses an atomic rename.
// Only the game thread ever touches the board or a checkpoint.
struct LiveFight {
    int generation = 1, version = 0;
    int serial = 0;
    char instance[80] {};
    char requestId[97] = "root";
    bool blocked = false;
    AMainObject* terminalBoard = nullptr;
    const int startingRounds = AGetMainObject()->CompletedRounds();
    bool roundComplete = false;

    LiveFight() {
        FILETIME created, exited, kernel, user;
        LARGE_INTEGER started;
        require(GetProcessTimes(GetCurrentProcess(),&created,&exited,&kernel,&user) &&
                QueryPerformanceCounter(&started),"instance_identity");
        std::snprintf(instance,sizeof(instance),"%lu-%08lx%08lx-%lld",GetCurrentProcessId(),
                      created.dwHighDateTime,created.dwLowDateTime,static_cast<long long>(started.QuadPart));
    }

    // A read-only challenge is answered between commands, including terminal states.
    // It never consumes a command sequence number or replays the previous action.
    void inspect(const char* nextCommand) {
        // Claim this challenge before reading it. A second controller crash must
        // not let cleanup of an earlier challenge remove the new one.
        if (std::rename("Z:/out/inspect","Z:/out/inspecting")!=0) return;
        FILE* in=std::fopen("Z:/out/inspecting","rb");
        require(in!=nullptr,"inspect_read");
        // A previous owner may have published the command between the first
        // poll and the challenge. Drain that command before answering.
        if (FILE* queued=std::fopen(nextCommand,"rb")) {
            std::fclose(queued);
            std::fclose(in);
            // Keep the newest challenge if the owner changed again.
            if (std::rename("Z:/out/inspecting","Z:/out/inspect")!=0)
                std::remove("Z:/out/inspecting");
            return;
        }
        char nonce[33] {};
        int slot=0,row=0,col=0;
        int ok=std::fscanf(in,"%32[0-9a-f] %d %d %d",nonce,&slot,&row,&col);
        std::fclose(in);
        std::remove("Z:/out/inspecting");
        if (ok<1 || std::strlen(nonce)!=32) return;
        char path[96];
        std::snprintf(path,sizeof(path),"Z:/out/status-%s",nonce);
        FILE* f=trace("Z:/out/status.tmp");
        if (!blocked || terminalBoard || roundComplete)
            record(f,0,"inspect",roundComplete ? startingRounds : -1);
        // A generation fences stale writes. Logical history belongs to the
        // caller and cannot be reconstructed from the number of restores.
        std::fprintf(f,"{\"nonce\":\"%s\",\"instance\":\"%s\",\"last_request\":\"%s\","
                       "\"seq\":%d,\"generation\":%d,\"version\":%d,"
                       "\"blocked\":%s,\"handles\":[",nonce,instance,requestId,serial-1,generation,
                       version,blocked?"true":"false");
        std::fputc(']',f);
        if (ok==4 && !blocked && slot>=1 && slot<=10 && row>=1 && row<=root.rows() && col>=1 && col<=9) {
            auto& card=AGetMainObject()->SeedArray()[slot-1];
            const int type=card.Type()==48 ? card.ImitatorType() : card.Type();
            if (type>=0 && type<48)
                std::fprintf(f,R"(,"plant_reject":%d)",AAsm::GetPlantRejectType(type,row-1,col-1));
        }
        std::fputs("}\n",f);
        require(!std::ferror(f) && !std::fclose(f),"status_write");
        require(std::rename("Z:/out/status.tmp",path)==0,"status_publish");
    }

    APlant* find(int r, int c, int type) {
        auto* b = AGetMainObject();
        for (int i=0;i<b->PlantCountMax();++i) {
            auto& p=b->PlantArray()[i];
            if (!p.IsDisappeared() && !p.IsCrushed() && p.Row()==r-1 &&
                p.Col()==c-1 && p.Type()==type)
                return &p;
        }
        return nullptr;
    }

    const char* collect(uint32_t id) {
        auto* item=AItem::FromId(id);
        if (!item || item->IsDisappeared()) return "item_missing";
        if (item->IsCollected()) return "already_collected";
        // Never trigger level rewards or seed packets as a side effect.
        if (item->Type()<1 || item->Type()>6) return "unsupported_item";
        const int tick=AGetMainObject()->GameClock();
        AAsm::CollectItem(item);
        AFightFpFlags flags;
        require(AClearFightFpFlags(&flags),"fp_after_collect");
        return AGetMainObject()->GameClock()==tick && item->IsCollected()
            ? "ok" : "unconfirmed_action";
    }

    // Select an ordinary plant by instance, never by guessing a layer.
    const char* shovelPlant(uint32_t id) {
        auto* b=AGetMainObject();
        auto* target=APlant::FromId(id);
        if (!target || target->IsDisappeared() || target->IsCrushed())
            return "plant_missing";
        const int row=target->Row(), col=target->Col(), type=target->Type();
        // Pads, pots, shells, coffee, cannons and transforming imitators
        // require their own targeting rules. No fallback to another layer.
        if (row<0 || row>=root.rows() || col<0 || col>=9 || type<0 || type>=47 ||
            type==16 || type==30 || type==33 || type==35)
            return "unsupported_plant";
        std::map<uint32_t,int> others;
        for (int i=0;i<b->PlantCountMax();++i) {
            auto& p=b->PlantArray()[i];
            if (p.IsDisappeared() || &p==target) continue;
            if (p.Row()==row && !p.IsCrushed() &&
                ((p.Col()==col && p.Type()!=16 && p.Type()!=30 && p.Type()!=33) ||
                 (p.Type()==47 && p.Col()+1==col)))
                return "ambiguous_plant";
            others.emplace(p.Id(),p.Hp());
        }
        const int tick=b->GameClock();
        AAsm::ReleaseMouse();
        AAsm::ShovelPlant((col+1)*80,AAsm::GridToOrdinate(row,col)+40);
        AAsm::ReleaseMouse();
        require(AClearFightFpFlags(),"fp_after_shovel_plant");
        if (b->GameClock()!=tick) return "unconfirmed_action";
        for (int i=0;i<b->PlantCountMax();++i) {
            auto& p=b->PlantArray()[i];
            if (p.IsDisappeared()) continue;
            auto it=others.find(p.Id());
            if (it==others.end() || it->second!=p.Hp()) return "unconfirmed_action";
            others.erase(it);
        }
        return others.empty() ? "ok" : "unconfirmed_action";
    }

    int rejectReason=0;
    const char* action(int slot, int row, int col) {
        if (row<1 || row>root.rows() || col<1 || col>9 || slot<0 || slot>10)
            return "invalid_action";
        auto* b=AGetMainObject();
        const int tick=b->GameClock();
        if (slot==0) {
            if (!find(row,col,30)) return "no_pumpkin";
            AAsm::ReleaseMouse();
            AAsm::ShovelPlant(col*80,AAsm::GridToOrdinate(row-1,col-1)+70);
            AAsm::ReleaseMouse();
            AFightFpFlags flags;
            require(AClearFightFpFlags(&flags),"fp_after_shovel");
            std::fprintf(fpLog,"shovel,%d,%u,%u\n",tick,unsigned(flags.x87),flags.mxcsr);
            if (find(row,col,30)) return "unconfirmed_action";
        } else {
            int k=slot-1;
            auto& card=b->SeedArray()[k];
            const bool imitator=card.Type()==48;
            const int type=imitator ? card.ImitatorType() : card.Type();
            if ((imitator ? 49+type : type) != root.deck[k])
                return "unsupported_card";
            if (!AAsm::IsSeedUsable(&card)) return "card_unavailable";
            rejectReason=AAsm::GetPlantRejectType(type,row-1,col-1);
            if (rejectReason) return "invalid_target";
            int before=b->PlantNext();
            AAsm::ReleaseMouse();
            AAsm::PlantCard(col*80,AAsm::GridToOrdinate(row-1,col-1)+40,k);
            AAsm::ReleaseMouse();
            AFightFpFlags flags;
            require(AClearFightFpFlags(&flags),"fp_after_plant");
            std::fprintf(fpLog,"plant,%d,%u,%u\n",tick,unsigned(flags.x87),flags.mxcsr);
            // Transformation is a separate game event after this commit.
            if (before==b->PlantNext() || !find(row,col,imitator ? 48 : type)) return "unconfirmed_action";
        }
        return b->GameClock()==tick ? "ok" : "unconfirmed_action";
    }

    // A response is a sequence of zero or more state rows and one receipt.
    void answer(const char* op, int g, int v, int tick, int x, int y, int z) {
#ifdef PVZ_OFFLINE_VIDEO
        videoSerial = serial;
#endif
        char finalName[96];
        std::snprintf(finalName,sizeof(finalName),"Z:/out/reply-%d",serial);
        FILE* f=trace("Z:/out/reply.tmp");
        const auto start=Clock::now();
        rejectReason=0;
        int steps=0, handle=0;
        size_t bytes=0;
        const char* code="ok";
        auto is=[op](const char* s){ return std::strcmp(op,s)==0; };
        auto* board=AGetMainObject();
        const bool recovering = is("restore") && terminalBoard && board==terminalBoard
            && AGetPvzBase()->GameUi()==AAsm::ZOMBIES_WON;
        if (!board || ((blocked || AGetPvzBase()->GameUi()!=3) && !recovering)) code="worker_blocked";
        else if (g!=generation) code="stale_generation";
        else if (v!=version || tick!=board->GameClock()) code="stale_observation";
        else if (is("advance")) {
            if (x<1 || x>5000) code="invalid_steps";
            while (steps<x && x<=5000) {
                const int before=board->GameClock();
                const bool settling=board->Wave()==board->TotalWave() && board->LevelEndCountdown()==1;
                const bool validFinal=settling && board->TotalWave()==20 &&
                    board->CompletedRounds()==startingRounds && board->Scene()==root.mode-11;
                AFightFpFlags flags {};
                int actual=AAdvanceFight(1,&flags);
                steps+=actual;
                version+=actual;
                std::fprintf(fpLog,"advance,%d,%u,%u\n",steps,unsigned(flags.x87),flags.mxcsr);
                if (actual==1 && AGetPvzBase()->GameUi()==AAsm::ZOMBIES_WON
                    && AGetMainObject()==board) {
                    record(f,steps,"game_lost");
                    code="game_lost";
                    terminalBoard=board;
                    blocked=true;
                    break;
                }
                if (settling) {
                    // AvZ ScriptHook checks the engine's exit transition after
                    // the fight update. It costs no extra tick. Never assume
                    // reaching wave 20 or leaving PLAYING alone means success.
                    if (validFinal && actual==1 && AGetMainObject()==board &&
                            AGetPvzBase()->GameUi()==AAsm::PLAYING)
                        AAsm::CheckFightExit();
                    blocked=true;
                    if (validFinal && actual==1 && AGetMainObject()==board &&
                            AGetPvzBase()->GameUi()==AAsm::LEVEL_INTRO &&
                            board->Scene()==root.mode-11 && board->Wave()==0 &&
                            board->GameClock()==before+1 && board->LevelEndCountdown()==0 &&
                            board->CompletedRounds()==startingRounds+1 && AClearFightFpFlags()) {
                        roundComplete=true;
                        code="round_complete";
                        record(f,steps,code,startingRounds);
                    } else {
                        code="partial_advance";
                    }
                    break;
                }
                if (actual!=1 || AGetPvzBase()->GameUi()!=3 || AGetMainObject()!=board) {
                    code="partial_advance";
                    blocked=true;
                    break;
                }
                record(f,steps,"advance");
            }
        } else if (is("plant") || is("shovel") || is("collect") || is("shovel_plant")) {
            if (is("shovel_plant")) code=shovelPlant(static_cast<uint32_t>(x));
            else if (is("collect")) code=collect(static_cast<uint32_t>(x));
            else code=(is("plant") && x==0) ? "invalid_action" : action(is("shovel") ? 0 : x,y,z);
            if (!std::strcmp(code,"ok")) ++version;
            if (!std::strcmp(code,"unconfirmed_action")) blocked=true;
        } else if (is("capture")) {
            handle=serial;
        } else if (is("release")) {
            // Ownership and retention are journal operations in files-v5.
            handle=x;
        } else if (is("restore")) {
            ALiveCheckpoint saved;
            char path[96];
            std::snprintf(path,sizeof(path),"Z:/out/load-%d",serial);
            auto* in=std::fopen(path,"rb");
            bool loaded=false;
            try { loaded=in && saved.ReadSnapshot(in); }
            catch (const std::bad_alloc&) { loaded=false; }
            if (in) std::fclose(in);
            if (!loaded) code="invalid_snapshot";
            else {
                ++generation;
                version=0;
                ACheckpointAudit audit;
                const bool restored=recovering ? saved.RestoreAfterLoss(terminalBoard, &audit)
                                                : saved.Restore(&audit);
                std::fprintf(logFile,"restore seq=%d stage=%s rng=%d clocks=%d pools=%d fp=%d channels=%u loop_flags=%u\n",
                    serial,audit.stage,int(audit.rngChanged),int(audit.clocksChanged),
                    int(audit.poolsChanged),int(audit.fpChanged),audit.channelMask,audit.loopChanges);
                std::fflush(logFile);
                terminalBoard=nullptr;
                blocked=!restored;
                if (!restored) code="restore_failed";
            }
        } else if (!is("observe")) code="unknown_operation";

        // The operation and its save are separate facts. A failed disk write
        // cannot turn a performed action into a rejection or cause a replay.
        const char* saveStatus=nullptr;
        if (!blocked && !std::strcmp(code,"ok") && (serial==0 || is("plant") ||
            is("collect") || is("shovel") || is("shovel_plant") || is("capture"))) {
            ALiveCheckpoint saved;
            try {
                if (!saved.Capture()) saveStatus="capture_failed";
                else {
                    char path[96];
                    std::snprintf(path,sizeof(path),"Z:/out/save-%d",serial);
                    auto* out=std::fopen(path,"wb");
                    bool ok=out && saved.WriteSnapshot(out);
                    if (out && std::fclose(out)) ok=false;
                    saveStatus=ok ? "ready" : "snapshot_write_failed";
                    bytes=saved.BoardBytes();
                }
            } catch (const std::bad_alloc&) { saveStatus="snapshot_allocation_failed"; }
        }
        if (!blocked && !steps) record(f,0,op);
        const auto elapsed=std::chrono::duration_cast<std::chrono::microseconds>(Clock::now()-start).count();
        std::fputc('{',f);
        if (saveStatus) std::fprintf(f,R"("snapshot":"%s",)",saveStatus);
        if (rejectReason) std::fprintf(f,R"("plant_reject":%d,)",rejectReason);
        if (serial==0) {
            writeChooserTypes(f);
            std::fputs(R"("collect":true,"shovel_plant":true,"durable":true,)",f);
            std::fprintf(f,R"("mode":%d,"scene":%d,"flags":%d,"rows":%d,"sun":%d,)",
                         root.mode, board->Scene(), board->CompletedRounds()*2, root.rows(), board->Sun());
        }
        if (roundComplete)
            std::fprintf(f,R"("previous_flags":%u,"flags":%u,)",
                         2u*startingRounds, 2u*board->CompletedRounds());
        std::fprintf(f,"\"instance\":\"%s\",\"request_id\":\"%s\",",instance,requestId);
        std::fprintf(f,"\"seq\":%d,\"code\":\"%s\",\"generation\":%d,\"version\":%d,"
            "\"executed_ticks\":%d,\"handle\":%d,\"bytes\":%zu,\"worker_us\":%lld,"
            "\"blocked\":%s,\"ui\":%d}\n",serial,code,generation,version,steps,handle,bytes,
            static_cast<long long>(elapsed),blocked?"true":"false",AGetPvzBase()->GameUi());
        require(!std::ferror(f) && !std::fclose(f),"mailbox_write");
        require(std::fflush(fpLog)==0,"fp_log");
        require(std::rename("Z:/out/reply.tmp",finalName)==0,"mailbox_publish");
    }
};

void live() {
    LiveFight fight;
    fight.answer("observe",1,0,AGetMainObject()->GameClock(),0,0,0);
    for (;;) {
        ++fight.serial;
        char file[96];
        std::snprintf(file,sizeof(file),"Z:/out/request-%d",fight.serial);
        FILE* in=nullptr;
        int polls=0;
        while (!(in=std::fopen(file,"rb"))) {
            // Piggyback on the existing sleep loop. Claim by atomic rename
            // only when a read-only challenge actually appears.
            if ((polls++ % 2)==0 && GetFileAttributesA("Z:/out/inspect")!=INVALID_FILE_ATTRIBUTES)
                fight.inspect(file);
            Sleep(5);
        }
        char op[24] {};
        int serial,g,v,tick,x,y,z;
        int n=std::fscanf(in,"%d %23s %d %d %d %d %d %d %96[A-Za-z0-9_.-]",
                          &serial,op,&g,&v,&tick,&x,&y,&z,fight.requestId);
        std::fclose(in);
        require(n==9 && serial==fight.serial,"bad_request");
        if (!std::strcmp(op,"close")) break;
        fight.answer(op,g,v,tick,x,y,z);
    }
    std::fclose(fpLog);
    finish("completed");
}
