// Offline test of the exact AvZ preflight. No game or game calls.
// Arguments: trusted RF01 C/P, A/readback, C/upgrade, pool C/root.
#include "avz_slots_1051.h"
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>

using namespace avz::en1051::slots;
using Bytes = std::vector<uint8_t>;

void Check(bool ok, const char* message) {
    if (!ok) {
        std::cerr << message << '\n';
        std::exit(1);
    }
}

struct Record {
    Bytes data;
    Roots roots;
    std::array<size_t,12> start {};
    size_t graph;

    explicit Record(const char* name) {
        std::ifstream in(name, std::ios::binary);
        Bytes bytes((std::istreambuf_iterator<char>(in)), {});
        Check(bytes.size() > 3102 && Read(bytes.data()) == 0x315a5650, "input");
        size_t pos = 2650+9ull*Read(bytes.data()+8);
        Check(pos+452+Read(bytes.data()+4) == bytes.size()
              && Read(bytes.data()+pos) == 0x31304652, "format");
        std::memcpy(roots.data(), bytes.data()+pos+4, sizeof(roots));
        data.assign(bytes.begin()+pos+452, bytes.end());
        auto before = data;
        Check(Bind(data, roots) && data == before, "positive preflight");
        graph = 4+0x564c;
        for (auto& slot : start) {
            slot = graph+16;
            graph = slot+Read(data.data()+graph+12);
        }
    }

    void Reject(size_t pos, Word bad) const {
        auto scratch = data;
        Check(pos+4 <= data.size() && Read(data.data()+pos) != bad, "bad fixture");
        std::memcpy(scratch.data()+pos, &bad, 4);
        Check(!Bind(scratch, roots), "accepted corruption");
    }
};

int main(int argc, char** argv) {
    Check(argc == 5, "arguments");
    Record p(argv[1]), a(argv[2]), active(argv[3]), pool(argv[4]);
    auto z = p.start[0], s = p.start[6], e = p.start[7];
    p.Reject(z+4, 0);                         // missing Board
    p.Reject(z+4, p.roots[App]);              // wrong local object
    p.Reject(z+344, 0);                       // self-loop
    p.Reject(z+344, 0x10001);                 // free slot tagged as live, wrong index
    p.Reject(p.start[1]+4, 0);                // occupied owner's Board
    p.Reject(s+4, p.roots[Definitions]+8);    // valid member, wrong kind
    p.Reject(s+8, 0);                         // holder
    p.Reject(s+12, 1);                        // stale list endpoint
    p.Reject(e, Read(p.data.data()+e)+1);     // interior, not a definition
    p.Reject(e+4, p.roots[Systems]+1);        // interior, not parent storage
    p.Reject(e+20, p.roots[Holder]+104);      // other allocator
    p.Reject(p.start[8], 0);                  // particle storage
    auto child = active.graph+12;
    active.Reject(child, Read(active.data.data()+child)^65536); // older generation
    active.Reject(child, 0);                  // low half alone is not an ID
    active.Reject(child+4, 65535);            // invalid live emitter index
    auto bad = p.roots;
    bad[Arrays+52] = bad[Arrays];
    Check(!Bind(p.data,bad), "overlapping arrays");
    auto truncated = p.data;
    truncated.pop_back();
    Check(!Bind(truncated,p.roots), "truncated");
    auto scratch = p.data;
    Check(Bind(scratch,p.roots,&a.roots), "scratch");
    // In this fixture these three pools are entirely free.
    for (int k : {0,6,7,8}) {
        size_t begin = p.start[k]-16, stop = p.start[k+1]-16;
        Check(std::equal(scratch.begin()+begin,scratch.begin()+stop,a.data.begin()+begin),
              "rebound payload differs from the actual game");
    }
    auto same = p.data;
    Check(Bind(same,p.roots,&p.roots) && same==p.data, "identity");
    std::cout << "4 real inputs, 17 rejected faults, scratch and identity passed\n";
}
