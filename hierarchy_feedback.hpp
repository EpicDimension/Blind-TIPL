#ifndef PID_HIERARCHY_FEEDBACK_HPP
#define PID_HIERARCHY_FEEDBACK_HPP

#include "d0.hpp"
#include "hierarchy_lower.hpp"

namespace d0::hierarchy_feedback {

constexpr std::size_t max_events=256,max_rows=512;
constexpr unsigned max_quota=32;
constexpr unsigned long payload_horizon=384;

struct Cone {
    std::vector<std::size_t> exact,guards;
    // Bits 0/1 retain each destination. Bit 2 retains the instruction.
    std::vector<unsigned char> keep;
    bool payload_only=false;
};

template<class Events>
std::optional<Cone> cone(const Events& events,bool allow_payload,bool& payload_pending){
    payload_pending=false;
    if(events.size()>max_events)return std::nullopt;
    using hierarchy_lower::footprint;
    hierarchy_lower::Bits live;
    for(const auto& event:events)if(event.kind==1){
        const auto atom=footprint(event.row);
        live|=atom.sources|atom.guards;
    }
    bool changed;
    do{
        const auto old=live;
        for(const auto& event:events)if(!event.kind){
            const auto atom=footprint(event.row);
            if(((atom.sources|atom.targets)&live).any())live|=atom.sources|atom.guards;
        }
        changed=old!=live;
    }while(changed);
    Cone plan;
    plan.keep.resize(events.size());
    hierarchy_lower::Bits exact,guards;
    bool feedback=false;
    unsigned depth=0;
    for(std::size_t pc=0;pc<events.size();++pc){
        const auto& event=events[pc];
        if(event.kind==2){--depth;continue;}
        const auto& row=event.row;
        const auto atom=footprint(row);
        if(event.kind||((atom.sources|atom.targets)&live).any()){
            auto& keep=plan.keep[pc];
            keep=4;
            for(unsigned i=0;i<row.size[2];++i)
                if(live[row.variable[2][i]])keep|=static_cast<unsigned char>(1u<<i);
            exact|=atom.sources;
            guards|=atom.guards;
            feedback|=depth!=0&&(!event.kind||(atom.targets&live).any());
        }
        if(event.kind==1)++depth;
    }
    if(!feedback){
        if(!allow_payload){
            payload_pending=true;
            return std::nullopt;
        }
        hierarchy_lower::Atom controller,earlier,body;
        unsigned level=0;
        for(const auto& event:events){
            if(event.kind==2)--level;
            else{
                if(!level)controller.merge(footprint(event.row));
                if(event.kind==1)++level;
            }
        }
        const auto conflicts=[](const auto& a,const auto& b){
            return (((a.sources|a.targets)&(b.sources|b.guards))|
                    ((a.sources|a.guards)&(b.sources|b.targets))).any();
        };
        for(const auto& event:events){
            if(event.kind==2){
                if(!--level){
                    if(conflicts(body,controller)||conflicts(body,earlier)){
                        feedback=true;
                        break;
                    }
                    earlier.merge(body);
                    body={};
                }
            }else{
                if(level)body.merge(footprint(event.row));
                if(event.kind==1)++level;
            }
        }
        if(!feedback)return std::nullopt;
        plan.payload_only=true;
    }
    for(std::size_t v=0;v<exact.size();++v){
        if(exact[v])plan.exact.push_back(v);
        else if(guards[v])plan.guards.push_back(v);
    }
    return plan;
}

struct Action {
    std::uint16_t pc=0;
    unsigned char partial=0;
};
struct Trace {
    std::size_t prefix=0;
    std::vector<std::vector<Action>> passes;
};

template<class Events,class Step>
std::optional<Trace> trace(const Cone& cone,const Events& events,const std::vector<std::size_t>& next,
                          const Vector& input,mpz_srcptr horizon,Step&& step){
    Vector state(input.size());
    for(auto v:cone.exact)state[v]=input[v];
    for(auto v:cone.guards)mpz_set_ui(state[v].v,mpz_sgn(input[v].v)?1:0);
    auto checkpoint=state;
    const auto same=[&](){
        for(auto v:cone.exact)if(mpz_cmp(state[v].v,checkpoint[v].v))return false;
        for(auto v:cone.guards)if(mpz_sgn(state[v].v)!=mpz_sgn(checkpoint[v].v))return false;
        return true;
    };
    Trace result;
    unsigned power=1,work=8192;
    const auto pass=[&](auto&& self,std::size_t first,std::size_t last,std::vector<Action>& actions)->bool{
        for(auto pc=first;pc<last;++pc){
            if(!work||actions.size()==max_rows)return false;
            --work;
            const auto& event=events[pc];
            const auto& row=event.row;
            const auto keep=cone.keep[pc];
            if(!event.kind){
                if(keep){
                    auto projected=row;
                    projected.size[2]=0;
                    for(unsigned i=0;i<row.size[2];++i)if(keep&(1u<<i))
                        projected.variable[2][projected.size[2]++]=row.variable[2][i];
                    step(projected,state);
                }
                actions.push_back({static_cast<std::uint16_t>(pc),0});
                continue;
            }
            const auto end=next[pc];
            const auto guard=row.size[1]?row.variable[1][0]:hierarchy_lower::no_variable;
            auto& timer=state[row.variable[0][0]];
            const auto active=[&](){return guard==hierarchy_lower::no_variable||mpz_sgn(state[guard].v);};
            if(mpz_sgn(timer.v)&&active()){
                unsigned count=0;
                do{
                    if(count==max_quota||!self(self,pc+1,end-1,actions))return false;
                    ++count;
                }while(mpz_cmp_ui(timer.v,count)>0&&active());
                if(actions.size()==max_rows)return false;
                const auto partial=mpz_cmp_ui(timer.v,count)>0?static_cast<unsigned char>(count):0;
                actions.push_back({static_cast<std::uint16_t>(pc),static_cast<unsigned char>(partial)});
                mpz_sub_ui(timer.v,timer.v,count);
                if(keep&1u)mpz_add_ui(state[row.variable[2][0]].v,state[row.variable[2][0]].v,count);
            }
            pc=end-1;
        }
        return true;
    };
    for(unsigned long at=0;at<128&&mpz_cmp_ui(horizon,at)>0;++at){
        for(auto v:cone.exact)if(mpz_sizeinbase(state[v].v,2)>1024)return std::nullopt;
        result.passes.emplace_back();
        if(!pass(pass,0,events.size(),result.passes.back()))return std::nullopt;
        if(same())return result;
        if(at+1-result.prefix==power){
            for(auto v:cone.exact)checkpoint[v]=state[v];
            for(auto v:cone.guards)mpz_set_ui(checkpoint[v].v,mpz_sgn(state[v].v)?1:0);
            result.prefix=at+1;
            power*=2;
        }
        for(auto v:cone.guards)mpz_set_ui(state[v].v,mpz_sgn(state[v].v)?1:0);
    }
    if(mpz_cmp_ui(horizon,static_cast<unsigned long>(result.passes.size())))return std::nullopt;
    result.prefix=result.passes.size();
    return result;
}

struct Macro {
    std::vector<std::vector<pid_row>> passes;
    std::vector<unsigned> constants;
    std::size_t prefix=0;
};

template<class Events>
std::optional<Macro> lower(const Events& events,const Trace& trace,std::size_t width){
    Macro macro;
    macro.prefix=trace.prefix;
    std::array<std::size_t,max_quota+1> constants{};
    const auto scratch=width;
    std::size_t total=0;
    for(const auto& actions:trace.passes){
        auto& rows=macro.passes.emplace_back();
        for(const auto& action:actions){
            const auto& event=events[action.pc];
            auto row=event.row;
            if(event.kind){
                row.size[1]=0;
                if(action.partial){
                    auto& unit=constants[action.partial];
                    if(!unit){
                        macro.constants.push_back(action.partial);
                        unit=width+macro.constants.size();
                    }
                    row.variable[0][row.size[0]++]=static_cast<unsigned long>(unit);
                    row.variable[2][row.size[2]++]=static_cast<unsigned long>(scratch);
                    rows.push_back(row);
                    row=hierarchy_lower::row({scratch},{},{unit});
                }
            }
            rows.push_back(row);
        }
        if(rows.size()>max_rows)return std::nullopt;
        total+=rows.size();
        if(total>8192)return std::nullopt;
    }
    return macro;
}

inline void project(Macro& macro,std::size_t width,std::size_t stop){
    std::vector<bool> live(width);
    live[stop]=true;
    const auto writes=[&](const pid_row& row){
        for(auto role:{0u,2u})for(unsigned i=0;i<row.size[role];++i)if(live[row.variable[role][i]])return true;
        return false;
    };
    bool changed;
    do{
        changed=false;
        for(const auto& pass:macro.passes)for(const auto& row:pass)if(writes(row))
            for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i){
                const auto v=row.variable[role][i];
                if(!live[v]){live[v]=true;changed=true;}
            }
    }while(changed);
    for(auto& pass:macro.passes){
        std::size_t at=0;
        for(auto row:pass)if(writes(row)){
            unsigned targets=0;
            for(unsigned i=0;i<row.size[2];++i)if(live[row.variable[2][i]])
                row.variable[2][targets++]=row.variable[2][i];
            row.size[2]=targets;
            pass[at++]=row;
        }
        pass.resize(at);
    }
}

} // namespace d0::hierarchy_feedback

#endif
