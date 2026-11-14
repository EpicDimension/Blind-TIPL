#ifndef PID_HIERARCHY_LOWER_HPP
#define PID_HIERARCHY_LOWER_HPP

#include "pid.h"
#include <algorithm>
#include <array>
#include <bitset>
#include <cstdint>
#include <initializer_list>
#include <limits>
#include <numeric>
#include <vector>

namespace d0::hierarchy_lower {

constexpr std::size_t no_variable=std::numeric_limits<std::size_t>::max();
constexpr std::size_t max_width=128,max_input=256,max_output=512,max_private=48;
constexpr unsigned max_passes=4;

using Bits=std::bitset<max_width>;
struct Atom {
    Bits sources,guards,targets,trigger;
    void merge(const Atom& other){sources|=other.sources;guards|=other.guards;targets|=other.targets;}
    Bits touches()const{return sources|guards|targets;}
};

inline Atom footprint(const pid_row& row){
    Atom out;
    for(unsigned i=0;i<row.size[0];++i)out.sources.set(row.variable[0][i]);
    for(unsigned i=0;i<row.size[1];++i)out.guards.set(row.variable[1][i]);
    for(unsigned i=0;i<row.size[2];++i)out.targets.set(row.variable[2][i]);
    out.trigger=out.sources;
    return out;
}

inline unsigned firing_bound(const std::vector<Atom>& atoms){
    const auto count=atoms.size();
    if(count<=1)return 1;
    Bits reads,writes;
    for(const auto& atom:atoms){reads|=atom.sources|atom.guards;writes|=atom.sources|atom.targets;}
    const auto mutable_variables=reads&writes;
    std::vector<std::size_t> parents(count),queue;
    std::iota(parents.begin(),parents.end(),0);
    const auto find=[&](std::size_t i){while(parents[i]!=i){parents[i]=parents[parents[i]];i=parents[i];}return i;};
    std::vector<unsigned> indegree(count),firings(count,1),passes(count);
    for(std::size_t i=0;i<count;++i)for(std::size_t j=0;j<count;++j)if(i!=j){
        if(i<j&&(atoms[i].touches()&atoms[j].touches()&mutable_variables).any())parents[find(i)]=find(j);
        if((atoms[i].targets&atoms[j].trigger).any())++indegree[j];
    }
    for(std::size_t i=0;i<count;++i)if(!indegree[i])queue.push_back(i);
    unsigned bound=1;
    for(std::size_t at=0;at<queue.size();++at){
        const auto i=queue[at];
        auto& component=passes[find(i)];
        component+=firings[i];
        if(component>max_passes)return 0;
        bound=std::max(bound,component);
        for(std::size_t j=0;j<count;++j)if(i!=j&&(atoms[i].targets&atoms[j].trigger).any()){
            firings[j]=std::min(max_passes+1,firings[j]+firings[i]);
            if(!--indegree[j])queue.push_back(j);
        }
    }
    return queue.size()==count?bound:0;
}

struct Contract {
    unsigned passes=0;
    bool full=false, stable_guard=false;
    std::size_t quota=no_variable;
};

struct Quota {std::size_t timer,counter;};
struct Proofs {std::vector<Contract> calls;std::vector<Quota> quotas;};

// A D0 face is a nonnegative linear map on the positive coordinates.
// Comparing the whole map proves settling for all magnitudes in that face.
template<class Event>
Contract symbolic(const std::vector<Event>& events,std::size_t begin,std::size_t end,
                  const Atom& body,std::size_t guard,bool stable_guard){
    if(end-begin>32)return {};
    for(auto pc=begin;pc<end;++pc)if(events[pc].kind||events[pc].row.size[0]!=1)return {};
    const auto used=body.touches();
    const bool guarded=body.guards.any();
    const auto width=used.count();
    if(width>(guarded?6u:16u))return {};
    std::array<std::size_t,max_width> local{};
    local.fill(no_variable);
    for(std::size_t v=0,i=0;v<max_width;++v)if(used[v])local[v]=i++;
    const auto observed=guard==no_variable?no_variable:local[guard];
    const auto limit=std::uint32_t{1}<<width;
    Contract result{1,true,stable_guard,no_variable};
    for(auto mask=guarded?std::uint32_t{0}:limit-1;mask<limit;++mask){
        if(observed!=no_variable&&!(mask&(std::uint32_t{1}<<observed)))continue;
        std::array<std::uint64_t,16*16> state{};
        auto support=mask;
        for(std::size_t i=0;i<width;++i)if(mask&(std::uint32_t{1}<<i))state[i*width+i]=1;
        bool completed=false;
        for(unsigned pass=1;pass<=max_passes+1;++pass){
            const auto previous=state;
            for(auto pc=begin;pc<end;++pc){
                const auto& row=events[pc].row;
                const auto source=local[row.variable[0][0]];
                auto required=std::uint32_t{1}<<source;
                for(unsigned i=0;i<row.size[1];++i)required|=std::uint32_t{1}<<local[row.variable[1][i]];
                if((support&required)!=required)continue;
                support^=std::uint32_t{1}<<source;
                for(unsigned i=0;i<row.size[2];++i){
                    const auto target=local[row.variable[2][i]];
                    support|=std::uint32_t{1}<<target;
                    for(std::size_t j=0;j<width;++j){
                        auto& term=state[target*width+j];
                        const auto amount=state[source*width+j];
                        if(amount>std::numeric_limits<std::uint64_t>::max()-term)return {};
                        term+=amount;
                    }
                }
                std::fill_n(state.begin()+static_cast<std::ptrdiff_t>(source*width),width,0);
            }
            if(observed!=no_variable){
                if(!(support&(std::uint32_t{1}<<observed))){
                    if(pass>max_passes)return {};
                    result.passes=std::max(result.passes,pass);
                    result.full=false;
                    completed=true;
                    break;
                }
                if(!guarded&&!state[observed*width+observed])result.full=false;
            }
            if(state==previous){result.passes=std::max(result.passes,pass-1);completed=true;break;}
        }
        if(!completed)return {};
    }
    return result;
}

template<class Event>
bool bounded_pair(const std::vector<Event>& events,std::size_t call,std::size_t timer,std::size_t counter){
    const auto inside=[&](std::size_t v){return v==timer||v==counter;};
    for(std::size_t pc=0;pc<events.size();++pc)if(pc!=call&&events[pc].kind!=2){
        const auto& row=events[pc].row;
        unsigned supplied=0,consumed=0;
        for(unsigned i=0;i<row.size[2];++i)supplied+=inside(row.variable[2][i]);
        if(!supplied)continue;
        if(events[pc].kind)return false;
        for(unsigned i=0;i<row.size[0];++i)consumed+=inside(row.variable[0][i]);
        if(supplied>consumed)return false;
    }
    return true;
}

template<class Event>
Proofs inspect(const std::vector<Event>& events){
    struct Frame {std::size_t header;std::vector<Atom> atoms;};
    Proofs proofs;
    proofs.calls.resize(events.size());
    Bits produced;
    for(const auto& event:events)if(event.kind!=2)produced|=footprint(event.row).targets;
    std::vector<Frame> stack{{0,{}}};
    for(std::size_t pc=0;pc<events.size();++pc){
        const auto& event=events[pc];
        if(!event.kind){stack.back().atoms.push_back(footprint(event.row));continue;}
        if(event.kind==1){stack.push_back({pc,{}});continue;}
        const auto body=std::move(stack.back());
        stack.pop_back();
        Atom effects;
        for(const auto& atom:body.atoms)effects.merge(atom);
        const auto& header=events[body.header].row;
        const auto guard=header.size[1]?header.variable[1][0]:no_variable;
        const bool stable_guard=guard==no_variable||!effects.sources[guard];
        auto& contract=proofs.calls[body.header];
        contract={firing_bound(body.atoms),stable_guard,stable_guard,no_variable};
        if(contract.passes!=1||!contract.full){
            auto simpler=symbolic(events,body.header+1,pc,effects,guard,stable_guard);
            if(simpler.passes&&(!contract.passes||simpler.passes<contract.passes||simpler.full))contract=simpler;
        }
        if(!contract.passes&&proofs.quotas.size()<64){
            const auto timer=header.variable[0][0];
            if(!produced[timer]){
                contract.quota=proofs.quotas.size();
                proofs.quotas.push_back({timer,no_variable});
            }else if(header.size[2]&&bounded_pair(events,body.header,timer,header.variable[2][0])){
                contract.quota=proofs.quotas.size();
                proofs.quotas.push_back({timer,header.variable[2][0]});
            }
        }
        auto enclosing=footprint(header);
        enclosing.trigger|=enclosing.guards;
        enclosing.merge(effects);
        stack.back().atoms.push_back(std::move(enclosing));
    }
    return proofs;
}

inline pid_row row(std::initializer_list<std::size_t> sources,std::initializer_list<std::size_t> guards,
                   std::initializer_list<std::size_t> targets){
    pid_row result{};
    const std::array<std::initializer_list<std::size_t>,3> roles{sources,guards,targets};
    for(unsigned role=0;role<3;++role)for(auto v:roles[role])
        result.variable[role][result.size[role]++]=static_cast<unsigned long>(v);
    return result;
}

template<class Event>
struct Lowered {std::vector<Event> events;std::vector<std::size_t> units;std::size_t width=0;};

template<class Event>
bool macro(std::vector<Event>& out,const std::vector<Event>& body,const pid_row& header,Contract contract,
           Lowered<Event>& lowered,std::size_t original_width){
    const auto timer=header.variable[0][0];
    const auto guard=header.size[1]?header.variable[1][0]:no_variable;
    const bool pure=contract.passes==1&&contract.full;
    std::vector<Event> rows;
    auto transfer=header;
    const auto emit=[&](const pid_row& instruction){rows.push_back({0,instruction});};
    if(pure&&contract.stable_guard){
        bool direct=true;
        for(const auto& event:body){
            auto instruction=event.row;
            auto add_guard=[&](std::size_t v){
                if(v==no_variable)return true;
                for(unsigned i=0;i<instruction.size[1];++i)if(instruction.variable[1][i]==v)return true;
                if(instruction.size[1]==2)return false;
                for(auto role:{0u,2u})for(unsigned i=0;i<instruction.size[role];++i)
                    if(instruction.variable[role][i]==v)return false;
                instruction.variable[1][instruction.size[1]++]=static_cast<unsigned long>(v);
                return true;
            };
            if(!add_guard(timer)||!add_guard(guard)){direct=false;break;}
            emit(instruction);
        }
        if(direct){
            emit(transfer);
            if(out.size()+rows.size()>max_output)return false;
            out.insert(out.end(),rows.begin(),rows.end());
            return true;
        }
        rows.clear();
    }

    const auto unit=lowered.width,back=unit+1,flag=unit+2,temp=unit+3;
    if(unit+4-original_width>max_private)return false;
    std::size_t pass_rows=3;
    for(const auto& event:body)pass_rows+=event.row.size[1]==2?3:1;
    const auto needed=contract.passes*pass_rows+(contract.quota==no_variable);
    if(out.size()+needed>max_output)return false;
    rows.reserve(needed);
    const auto gated_body=[&](){
        for(const auto& event:body){
            auto instruction=event.row;
            if(instruction.size[1]<2){
                instruction.variable[1][instruction.size[1]++]=static_cast<unsigned long>(flag);
                emit(instruction);
            }else{
                emit(row({flag},{instruction.variable[1][0],instruction.variable[1][1]},{temp}));
                instruction.size[1]=1;
                instruction.variable[1][0]=static_cast<unsigned long>(temp);
                emit(instruction);
                emit(row({temp},{},{flag}));
            }
        }
    };
    if(pure){
        emit(guard==no_variable?row({unit},{timer},{back,flag}):row({unit},{timer,guard},{back,flag}));
        emit(row({back},{},{unit}));
        gated_body();
        emit(row({flag},{},{}));
    }else{
        for(unsigned pass=0;pass<contract.passes;++pass){
            emit(guard==no_variable?row({timer,unit},{},{back,flag}):row({timer,unit},{guard},{back,flag}));
            emit(row({back},{},{unit}));
            gated_body();
            auto count=row({flag},{},{});
            if(header.size[2]){count.size[2]=1;count.variable[2][0]=header.variable[2][0];}
            emit(count);
        }
    }
    if(contract.quota==no_variable)emit(transfer);
    lowered.units.push_back(unit);
    lowered.width+=4;
    out.insert(out.end(),rows.begin(),rows.end());
    return true;
}

template<class Event>
Lowered<Event> build(const std::vector<Event>& events,std::size_t width,const Proofs& proofs,std::uint64_t quota){
    struct Frame {std::size_t header;std::vector<Event> events;bool calls=false;};
    std::vector<Frame> stack{{0,{},false}};
    Lowered<Event> lowered{{},{},width};
    bool changed=false;
    for(std::size_t pc=0;pc<events.size();++pc){
        const auto& event=events[pc];
        if(!event.kind){stack.back().events.push_back(event);continue;}
        if(event.kind==1){stack.push_back({pc,{},false});continue;}
        auto body=std::move(stack.back());
        stack.pop_back();
        auto& outer=stack.back();
        auto proof=proofs.calls[body.header];
        if(proof.quota!=no_variable&&(quota>>proof.quota&1))proof.passes=max_passes;
        if(!body.calls&&proof.passes&&macro(outer.events,body.events,events[body.header].row,proof,lowered,width)){
            changed=true;
        }else{
            outer.calls=true;
            outer.events.push_back(events[body.header]);
            outer.events.insert(outer.events.end(),body.events.begin(),body.events.end());
            outer.events.push_back(event);
        }
        if(outer.events.size()>max_output)return {};
    }
    if(changed&&stack.back().events.size()<=max_output)lowered.events=std::move(stack.back().events);
    return lowered;
}

} // namespace d0::hierarchy_lower

#endif
