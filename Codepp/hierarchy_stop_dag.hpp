#ifndef PID_HIERARCHY_STOP_DAG_HPP
#define PID_HIERARCHY_STOP_DAG_HPP

#include "hierarchy_lower.hpp"

namespace d0::hierarchy_stop_dag {

constexpr unsigned max_atoms=64,max_events=256,max_bound=4096;

struct Bound {
    unsigned passes=0;
    bool single_row_children=true;
};

struct Atom {
    std::array<unsigned long,4> gates{};
    unsigned count=0;
    hierarchy_lower::Bits reset;
};

using Dependencies=std::array<std::uint64_t,max_atoms>;

template<bool count_actions>
unsigned schedule(const Dependencies& predecessors,unsigned count){
    std::array<unsigned,max_atoms> bounds{};
    std::uint64_t seen=0;
    unsigned result=0,remaining=count;
    while(remaining){
        const auto before=seen;
        for(unsigned i=0;i<count;++i){
            const auto bit=std::uint64_t{1}<<i;
            const auto inputs=predecessors[i];
            if((seen&bit)||(inputs&~seen))continue;
            unsigned bound=1;
            for(unsigned j=0;j<count;++j)if(inputs&(std::uint64_t{1}<<j)){
                if constexpr(count_actions)bound+=bounds[j];
                else bound=std::max(bound,bounds[j]+(j>i));
            }
            bounds[i]=bound;
            if constexpr(count_actions)result+=bound;
            else result=std::max(result,bound);
            if(result>max_bound)return 0;
            seen|=bit;
            --remaining;
        }
        if(seen==before)return 0;
    }
    return result;
}

template<class Event>
Bound prove(std::size_t width,const std::vector<Event>& events,const std::vector<std::size_t>& next){
    if(width>hierarchy_lower::max_width||events.size()>max_events)return {};
    std::array<Atom,max_atoms> atoms;
    std::array<std::uint64_t,hierarchy_lower::max_width> producers{};
    unsigned count=0;
    Bound proof;
    for(std::size_t pc=0;pc<events.size();){
        if(count==max_atoms)return {};
        const auto& event=events[pc];
        const auto row=hierarchy_lower::footprint(event.row);
        const auto id=std::uint64_t{1}<<count;
        auto& atom=atoms[count++];
        atom.reset=row.sources;
        for(unsigned role=0;role<2;++role)for(unsigned i=0;i<event.row.size[role];++i)
            atom.gates[atom.count++]=event.row.variable[role][i];
        for(unsigned i=0;i<event.row.size[2];++i)producers[event.row.variable[2][i]]|=id;
        if(!event.kind){
            if((row.sources&row.targets).any())return {};
            ++pc;
            continue;
        }
        const auto end=next[pc];
        proof.single_row_children&=end-pc==3;
        // A call returns with its timer or its guard at zero. Only a guard
        // the body can consume belongs to the set of possible exhausted gates.
        for(auto child=pc+1;child<end-1;++child){
            if(events[child].kind==2)continue;
            const auto& body=events[child].row;
            for(unsigned i=0;i<body.size[0];++i){
                const auto v=body.variable[0][i];
                if(row.sources[v]||row.targets[v])return {};
                if(row.guards[v])atom.reset.set(v);
            }
            for(unsigned i=0;i<body.size[2];++i){
                const auto v=body.variable[2][i];
                if(row.sources[v]||row.targets[v])return {};
                producers[v]|=id;
            }
        }
        pc=end;
    }
    Dependencies arrival{},reload{};
    for(unsigned i=0;i<count;++i){
        const auto& atom=atoms[i];
        const auto own=std::uint64_t{1}<<i;
        for(unsigned gate=0;gate<atom.count;++gate){
            const auto v=atom.gates[gate];
            const auto writers=producers[v]&~own;
            arrival[i]|=writers;
            if(atom.reset[v])reload[i]|=writers;
        }
        for(unsigned j=0;j<i;++j)
            if((reload[i]&(std::uint64_t{1}<<j))&&(reload[j]&own))return {};
    }
    // An ordered dependency can arrive in the same pass if the producer
    // comes first. Otherwise bound the total number of effective actions.
    proof.passes=schedule<false>(arrival,count);
    if(!proof.passes&&arrival!=reload)proof.passes=schedule<true>(reload,count);
    return proof;
}

}
#endif
