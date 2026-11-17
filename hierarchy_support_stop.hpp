#ifndef PID_HIERARCHY_SUPPORT_STOP_HPP
#define PID_HIERARCHY_SUPPORT_STOP_HPP

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <vector>

namespace d0::hierarchy_support_stop {

using Mask=std::uint64_t;
constexpr std::size_t max_width=64,max_events=128,max_depth=8;
constexpr unsigned max_passes=128,max_work=8192;
constexpr unsigned max_orbits=64,max_edges=16;
constexpr unsigned min_cached_work=6;
constexpr Mask bit(std::size_t variable){return Mask{1}<<variable;}

enum class Status { declined, found, never };
struct Proof {Status status=Status::declined;unsigned elapsed=0;};
struct Edge {Mask from,to;unsigned work;};
struct Learned {
    std::array<Edge,max_edges> entries;
    unsigned size=0;
};

class Probe {
    struct Instruction {
        Mask required,source,targets;
        std::size_t close;
    };
    std::array<Instruction,max_events> code;
    unsigned work=max_work;

    bool pass(std::size_t from,std::size_t to,Mask& state){
        for(auto pc=from;pc<to;){
            if(!work)return false;
            --work;
            const auto& row=code[pc++];
            const bool active=(state&row.required)==row.required;
            if(row.close){
                if(active){
                    const auto before=state;
                    if(!pass(pc,row.close,state))return false;
                    const auto guard=row.required^row.source;
                    if((state&guard)!=guard)return false;
                    // A positive timer of unknown size takes at least one
                    // pass. Once the child support is fixed with its guard
                    // positive, every possible timer pays in full.
                    if(state!=before){
                        auto next=state;
                        if(!pass(pc,row.close,next)||next!=state)return false;
                    }
                }
                pc=row.close+1;
            }
            if(active)state=(state^row.source)|row.targets;
        }
        return true;
    }

public:
    template<class Read>
    bool prepare(std::size_t count,const Read& read){
        std::array<std::size_t,max_depth> open;
        std::size_t depth=0;
        for(std::size_t pc=0;pc<count;++pc){
            const auto& event=read(pc);
            if(event.kind==2){
                if(!depth)return false;
                code[open[--depth]].close=pc;
                continue;
            }
            const auto& row=event.row;
            if(row.size[0]!=1)return false;
            const auto source=bit(row.variable[0][0]);
            Instruction instruction{source,source,0,0};
            for(unsigned j=0;j<row.size[1];++j)instruction.required|=bit(row.variable[1][j]);
            for(unsigned j=0;j<row.size[2];++j)instruction.targets|=bit(row.variable[2][j]);
            code[pc]=instruction;
            if(event.kind==1){
                if(depth==max_depth)return false;
                open[depth++]=pc;
            }
        }
        return !depth;
    }

    template<class Read>
    Proof date(std::size_t count,Mask state,Mask observer,unsigned limit,
               const Read& read,const std::vector<Edge>* orbit,Learned& learned,unsigned free){
        std::array<Mask,max_passes> visited;
        bool ready=false;
        unsigned hint=0;
        for(unsigned elapsed=0;elapsed<=limit;++elapsed){
            if(!(state&observer))return {Status::found,elapsed};
            const auto end=visited.begin()+elapsed;
            if(std::find(visited.begin(),end,state)!=end)return {Status::never,elapsed};
            if(elapsed==limit)break;
            *end=state;
            if(orbit&&!orbit->empty()){
                const auto* begin=orbit->data();
                const auto* last=begin+orbit->size();
                const auto* edge=hint<orbit->size()&&begin[hint].from==state?begin+hint:
                    std::find_if(begin,last,[&](const auto& pick){return pick.from==state;});
                if(edge!=last){
                    if(edge->work>work)break;
                    work-=edge->work;
                    state=edge->to;
                    hint=static_cast<unsigned>(edge-begin)+1;
                    continue;
                }
            }
            if(!ready){
                if(!prepare(count,read))break;
                ready=true;
            }
            const auto before=state;
            const auto available=work;
            if(!pass(0,count,state))break;
            const auto cost=available-work;
            if(learned.size<free&&(elapsed||orbit||cost>=min_cached_work||
               ((state&observer)&&state!=before)))
                learned.entries[learned.size++]={before,state,cost};
        }
        return {};
    }
};

}
#endif
