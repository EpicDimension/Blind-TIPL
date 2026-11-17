#ifndef PID_HIERARCHY_ACCEL_HPP
#define PID_HIERARCHY_ACCEL_HPP

#include "d0.hpp"
#include <algorithm>
#include <array>
#include <limits>
#include <numeric>
#include <set>
#include <utility>

namespace d0 { namespace hierarchy_accel {

constexpr auto missing=std::numeric_limits<std::size_t>::max();

struct Support {
    std::size_t prefix=0;
    std::vector<bool> zero;
};

struct Controls {
    std::size_t reserve=missing,unit=missing,timer=missing,scratch=missing;
    std::size_t guard=missing,counter=missing;
};

struct SharedClocks {
    std::vector<Controls> controls;
    std::vector<std::size_t> changing_guards;
};

using TransferMap=std::array<unsigned char,17>;

struct OrderedClocks {
    struct Step {
        TransferMap map{};
        std::size_t timer=missing,counter=missing,guard=missing;
    };
    std::vector<std::size_t> indices,changing_guards;
    std::vector<Step> steps;
};

struct Plan : Controls {
    enum class Kind { none, rearmed, recharge, shared_clock };
    Kind kind=Kind::none;
    std::vector<pid_row> rows;
    std::vector<std::pair<std::size_t,std::size_t>> controls;
    std::vector<std::size_t> consumed,rearm_guards;
    bool flat=true,mutable_guard=false;
    std::unique_ptr<Plan> nested;
    std::unique_ptr<SharedClocks> clocks;
    std::unique_ptr<OrderedClocks> ordered;
};

inline bool transfer(const pid_row& row,std::size_t from,std::size_t to){
    return row.size[0]==1&&row.variable[0][0]==from&&!row.size[1]&&
        row.size[2]==1&&row.variable[2][0]==to;
}

inline std::optional<Controls> load_controls(const pid_row& header,const pid_row& loader,const pid_row& restore){
    if(loader.size[0]!=2||loader.size[1]||loader.size[2]!=2||
       restore.size[0]!=1||restore.size[1]||restore.size[2]!=1)return std::nullopt;
    Controls control;
    control.timer=header.variable[0][0];
    control.unit=restore.variable[2][0];
    control.scratch=restore.variable[0][0];
    if(header.size[1])control.guard=header.variable[1][0];
    if(header.size[2])control.counter=header.variable[2][0];
    const auto left=loader.variable[0][0],right=loader.variable[0][1];
    if(control.unit==left)control.reserve=right;
    else if(control.unit==right)control.reserve=left;
    const auto a=loader.variable[2][0],b=loader.variable[2][1];
    if(control.reserve==missing||!((a==control.timer&&b==control.scratch)||
                                  (b==control.timer&&a==control.scratch)))return std::nullopt;
    return control;
}

inline bool same_row(const pid_row& left,const pid_row& right){
    for(unsigned role=0;role<3;++role){
        if(left.size[role]!=right.size[role]||
           !std::equal(left.variable[role],left.variable[role]+left.size[role],right.variable[role]))return false;
    }
    return true;
}

inline TransferMap identity_transfer(){
    TransferMap map;
    std::iota(map.begin(),map.end(),static_cast<unsigned char>(0));
    return map;
}

template<class Events,class Atoms>
std::unique_ptr<OrderedClocks> recognize_ordered(const Plan& plan,const Events& events,const Atoms& atoms){
    std::set<std::size_t> variables,targets;
    for(const auto& row:plan.rows){
        if(row.size[0]!=1||row.size[1]||row.size[2]>1)return {};
        variables.insert(row.variable[0][0]);
        if(row.size[2]){
            variables.insert(row.variable[2][0]);
            targets.insert(row.variable[2][0]);
        }
        if(variables.size()>=TransferMap{}.size())return {};
    }
    auto result=std::make_unique<OrderedClocks>();
    result->indices.assign(variables.begin(),variables.end());
    for(auto guard:plan.rearm_guards)if(targets.count(guard))result->changing_guards.push_back(guard);
    const auto local=[&](std::size_t variable){
        return static_cast<unsigned char>(std::lower_bound(result->indices.begin(),result->indices.end(),variable)-
                                          result->indices.begin());
    };
    const auto transfer_map=[&](std::size_t begin,std::size_t end){
        auto map=identity_transfer();
        while(end>begin){
            const auto& row=events[--end].row;
            map[local(row.variable[0][0])]=row.size[2]?map[local(row.variable[2][0])]:
                static_cast<unsigned char>(result->indices.size());
        }
        return map;
    };
    for(std::size_t at=0;at<atoms.size();){
        const auto& atom=atoms[at];
        if(atom.call){
            const auto& header=events[atom.begin].row;
            result->steps.push_back({transfer_map(atom.begin+1,atom.end-1),
                header.variable[0][0],header.variable[2][0],header.size[1]?header.variable[1][0]:missing});
            at+=2;
        }else{
            const auto begin=at++;
            while(at<atoms.size()&&!atoms[at].call)++at;
            result->steps.push_back({transfer_map(atoms[begin].begin,atoms[at-1].end)});
        }
    }
    return result;
}

template<class Events,class Atoms>
Plan recognize_shared(const Events& events,const Atoms& atoms){
    Plan plan;
    SharedClocks clocks;
    std::set<std::size_t> controls,guards,consumed;
    for(std::size_t at=0;at<atoms.size();){
        const bool fixed=atoms[at].call;
        const auto call=at+!fixed;
        if(call+1>=atoms.size()||!atoms[call].call||!atoms[call].flat||atoms[call+1].call)return {};
        const auto& body=atoms[call];
        const auto& header=events[body.begin].row;
        const auto& restore=events[atoms[call+1].begin].row;
        Controls control;
        if(fixed){
            control.timer=header.variable[0][0];
            if(header.size[1])control.guard=header.variable[1][0];
            if(!header.size[2])return {};
            control.counter=header.variable[2][0];
            if(!transfer(restore,control.counter,control.timer))return {};
        }else{
            auto loader=load_controls(header,events[atoms[at].begin].row,restore);
            if(!loader)return {};
            control=*loader;
        }
        for(auto v:{control.reserve,control.unit,control.timer,control.scratch,control.counter})
            if(v!=missing&&!controls.insert(v).second)return {};
        if(control.guard!=missing&&control.guard!=control.reserve&&
           control.guard!=control.unit&&control.guard!=control.scratch)guards.insert(control.guard);
        if(clocks.controls.empty()){
            for(auto i=body.begin+1;i<body.end-1;++i)plan.rows.push_back(events[i].row);
        }else{
            if(body.end-body.begin-2!=plan.rows.size())return {};
            for(std::size_t i=0;i<plan.rows.size();++i)
                if(!same_row(plan.rows[i],events[body.begin+1+i].row))return {};
        }
        clocks.controls.push_back(control);
        at=call+2;
    }
    if(clocks.controls.empty()||(clocks.controls.size()==1&&clocks.controls.front().reserve!=missing))return {};
    for(auto guard:guards)if(controls.count(guard))return {};
    for(const auto& row:plan.rows){
        for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i){
            const auto variable=row.variable[role][i];
            if(controls.count(variable))return {};
            if(!role){
                if(guards.count(variable))return {};
                consumed.insert(variable);
            }
            if(role==2&&guards.count(variable))clocks.changing_guards.push_back(variable);
        }
    }
    plan.consumed.assign(consumed.begin(),consumed.end());
    auto& changing=clocks.changing_guards;
    std::sort(changing.begin(),changing.end());
    changing.erase(std::unique(changing.begin(),changing.end()),changing.end());
    plan.kind=Plan::Kind::shared_clock;
    plan.clocks=std::make_unique<SharedClocks>(std::move(clocks));
    return plan;
}

template<class Events>
Plan recognize_range(const Events& events,std::size_t begin_at,std::size_t end_at,bool allow_nested){
    struct Atom {std::size_t begin,end;bool call,flat;};
    std::vector<Atom> atoms;
    for(auto at=begin_at;at<end_at;){
        const auto begin=at++;
        const bool call=events[begin].kind==1;
        bool flat=true;
        if(call){
            std::size_t depth=1;
            while(depth&&at<end_at){
                if(events[at].kind==1){++depth;flat=false;}
                else if(events[at].kind==2)--depth;
                ++at;
            }
            if(depth||at-begin<3)return {};
        }else if(events[begin].kind)return {};
        atoms.push_back({begin,at,call,flat});
    }

    if(atoms.size()==3&&!atoms[0].call&&atoms[1].call&&!atoms[2].call){
        const auto& loader=events[atoms[0].begin].row;
        const auto& header=events[atoms[1].begin].row;
        const auto& restore=events[atoms[2].begin].row;
        if(loader.size[0]==2&&!loader.size[1]&&loader.size[2]==2&&
           restore.size[0]==1&&!restore.size[1]&&restore.size[2]==1){
            Plan plan;
            plan.timer=header.variable[0][0];
            plan.unit=restore.variable[2][0];
            plan.scratch=restore.variable[0][0];
            if(header.size[1])plan.guard=header.variable[1][0];
            if(header.size[2])plan.counter=header.variable[2][0];
            const auto left=loader.variable[0][0],right=loader.variable[0][1];
            if(plan.unit==left)plan.reserve=right;
            else if(plan.unit==right)plan.reserve=left;
            const auto a=loader.variable[2][0],b=loader.variable[2][1];
            if(plan.reserve!=missing&&((a==plan.timer&&b==plan.scratch)||
                                       (b==plan.timer&&a==plan.scratch))){
                const std::set<std::size_t> controls{plan.reserve,plan.unit,plan.timer,plan.scratch,plan.counter};
                if(controls.size()!=5||plan.guard==plan.timer||
                   (plan.guard!=missing&&plan.guard==plan.counter))return {};
                plan.flat=atoms[1].flat;
                for(auto at=atoms[1].begin+1;at<atoms[1].end-1;++at){
                    if(events[at].kind==2)continue;
                    const auto& row=events[at].row;
                    for(unsigned role=0;role<3;++role)for(unsigned k=0;k<row.size[role];++k){
                        const auto variable=row.variable[role][k];
                        if(controls.count(variable))return {};
                        if(role==0)plan.consumed.push_back(variable);
                        if(role!=1&&variable==plan.guard)plan.mutable_guard=true;
                    }
                    if(plan.flat)plan.rows.push_back(row);
                }
                std::sort(plan.consumed.begin(),plan.consumed.end());
                plan.consumed.erase(std::unique(plan.consumed.begin(),plan.consumed.end()),plan.consumed.end());
                plan.kind=Plan::Kind::recharge;
                if(allow_nested&&!plan.flat&&plan.guard==missing){
                    auto body=recognize_range(events,atoms[1].begin+1,atoms[1].end-1,false);
                    if(body.kind==Plan::Kind::recharge&&body.flat)
                        plan.nested=std::make_unique<Plan>(std::move(body));
                }
                return plan;
            }
        }
    }

    auto shared=recognize_shared(events,atoms);
    if(shared.kind!=Plan::Kind::none)return shared;
    Plan plan;
    std::set<std::size_t> controls;
    for(std::size_t i=0;i<atoms.size();++i){
        const auto& atom=atoms[i];
        if(!atom.call){plan.rows.push_back(events[atom.begin].row);continue;}
        const auto& header=events[atom.begin].row;
        if(!atom.flat||header.size[2]!=1||i+1==atoms.size()||atoms[i+1].call)return {};
        const auto timer=header.variable[0][0],counter=header.variable[2][0];
        if(!transfer(events[atoms[i+1].begin].row,counter,timer)||
           !controls.insert(timer).second||!controls.insert(counter).second)return {};
        plan.controls.emplace_back(timer,counter);
        if(header.size[1])plan.rearm_guards.push_back(header.variable[1][0]);
        for(auto at=atom.begin+1;at<atom.end-1;++at)plan.rows.push_back(events[at].row);
        ++i;
    }
    if(plan.controls.empty())return {};
    for(const auto& row:plan.rows){
        for(unsigned role=0;role<3;++role)for(unsigned k=0;k<row.size[role];++k)
            if(controls.count(row.variable[role][k]))return {};
        for(unsigned k=0;k<row.size[0];++k)plan.consumed.push_back(row.variable[0][k]);
    }
    std::sort(plan.consumed.begin(),plan.consumed.end());
    plan.consumed.erase(std::unique(plan.consumed.begin(),plan.consumed.end()),plan.consumed.end());
    for(auto guard:plan.rearm_guards)if(controls.count(guard)||
        std::binary_search(plan.consumed.begin(),plan.consumed.end(),guard))return {};
    plan.kind=Plan::Kind::rearmed;
    plan.ordered=recognize_ordered(plan,events,atoms);
    return plan;
}

template<class Events>
Plan recognize(const Events& events){return recognize_range(events,0,events.size(),true);}

inline Z number(mpz_srcptr value){Z result;mpz_set(result.v,value);return result;}
inline bool positive(const Z& value){return mpz_sgn(value.v)>0;}

struct Clock {
    Z first{1ul},start,stride,cap;

    void clip(mpz_srcptr limit){
        if(mpz_cmp(cap.v,limit)>0)mpz_set(cap.v,limit);
    }

    Z at(mpz_srcptr root)const{
        if(mpz_cmp(root,first.v)<0||!positive(cap))return Z();
        if(!positive(stride)||mpz_cmp(start.v,cap.v)>=0)return cap;
        Z tick,offset;
        mpz_sub(offset.v,root,first.v);
        tick=start;
        mpz_addmul(tick.v,stride.v,offset.v);
        return mpz_cmp(tick.v,cap.v)>0?cap:std::move(tick);
    }

    std::optional<Z> root_for(mpz_srcptr tick)const{
        if(mpz_sgn(tick)<=0||mpz_cmp(tick,cap.v)>0)return std::nullopt;
        const bool last=mpz_cmp(tick,cap.v)==0;
        if(last&&mpz_cmp(start.v,tick)>=0)return first;
        if(!positive(stride)||mpz_cmp(tick,start.v)<0)return std::nullopt;
        Z distance;
        mpz_sub(distance.v,tick,start.v);
        if(last)mpz_cdiv_q(distance.v,distance.v,stride.v);
        else{
            if(!mpz_divisible_p(distance.v,stride.v))return std::nullopt;
            mpz_divexact(distance.v,distance.v,stride.v);
        }
        mpz_add(distance.v,distance.v,first.v);
        return distance;
    }

    std::optional<Z> reaches(mpz_srcptr tick)const{
        if(mpz_sgn(tick)<=0||mpz_cmp(tick,cap.v)>0)return std::nullopt;
        if(mpz_cmp(start.v,tick)>=0)return first;
        if(!positive(stride))return std::nullopt;
        Z distance;
        mpz_sub(distance.v,tick,start.v);
        mpz_cdiv_q(distance.v,distance.v,stride.v);
        mpz_add(distance.v,distance.v,first.v);
        return distance;
    }
};

inline void earlier(std::optional<Z>& best,std::optional<Z> date,mpz_srcptr horizon){
    if(date&&mpz_cmp(date->v,horizon)<=0&&(!best||mpz_cmp(date->v,best->v)<0))best=std::move(date);
}

/* Test the cap endpoint separately, then intersect the strict affine part
   of the clock with each periodic zero residue of the exact child orbit. */
inline std::optional<Z> sampled_zero(const Clock& clock,const Support& support,mpz_srcptr horizon){
    const auto period=static_cast<unsigned long>(support.zero.size()-support.prefix);
    const auto prefix=static_cast<unsigned long>(support.prefix);
    std::optional<Z> best;
    const auto last=clock.root_for(clock.cap.v);
    if(last&&mpz_cmp(last->v,horizon)<=0){
        const auto index=mpz_cmp_ui(clock.cap.v,prefix)<0?mpz_get_ui(clock.cap.v):
            prefix+(mpz_fdiv_ui(clock.cap.v,period)+period-prefix%period)%period;
        if(support.zero[index])best=*last;
    }
    if(!positive(clock.stride)||mpz_cmp(clock.start.v,clock.cap.v)>=0)return best;
    for(unsigned long tick=1;tick<prefix;++tick)if(support.zero[tick]){
        const Z date(tick);
        earlier(best,clock.root_for(date.v),horizon);
    }

    const auto step=mpz_fdiv_ui(clock.stride.v,period);
    const auto divisor=std::gcd(step,period),modulus=period/divisor;
    const auto origin=mpz_fdiv_ui(clock.start.v,period);
    unsigned long inverse=0;
    if(modulus>1){
        const Z coefficient(step/divisor),mod(modulus);
        Z value;
        if(!mpz_invert(value.v,coefficient.v,mod.v))return best;
        inverse=mpz_get_ui(value.v);
    }
    auto offset=std::numeric_limits<unsigned long>::max();
    for(auto tick=prefix;tick<prefix+period;++tick){
        if(!support.zero[tick])continue;
        const auto difference=(tick%period+period-origin)%period;
        if(difference%divisor)continue;
        auto candidate=static_cast<unsigned long>(
            (static_cast<std::uint64_t>(difference/divisor)*inverse)%modulus);
        if(mpz_cmp_ui(clock.start.v,tick)<0){
            const auto distance=tick-mpz_get_ui(clock.start.v);
            const auto lower=mpz_cmp_ui(clock.stride.v,distance)>=0?1ul:
                1+(distance-1)/mpz_get_ui(clock.stride.v);
            if(candidate<lower)candidate+=((lower-candidate-1)/modulus+1)*modulus;
        }
        offset=std::min(offset,candidate);
    }
    if(offset!=std::numeric_limits<unsigned long>::max()){
        Z root=clock.first;
        mpz_add_ui(root.v,root.v,offset);
        if(!last||mpz_cmp(root.v,last->v)<0)earlier(best,std::move(root),horizon);
    }
    return best;
}

inline bool consumes(const Plan& plan,std::size_t variable){
    return std::binary_search(plan.consumed.begin(),plan.consumed.end(),variable);
}

inline std::optional<Z> exhaustion(const Z& reserve,const Z& unit,const Z& stride){
    if(mpz_cmp(reserve.v,unit.v)<=0)return Z(1ul);
    if(!positive(stride))return std::nullopt;
    Z date;
    mpz_sub(date.v,reserve.v,unit.v);
    mpz_cdiv_q(date.v,date.v,stride.v);
    mpz_add_ui(date.v,date.v,1);
    return date;
}

inline Z loaded(const Z& reserve,const Z& unit,const Z& stride,mpz_srcptr root){
    Z out=unit,offset;
    mpz_sub_ui(offset.v,root,1);
    mpz_addmul(out.v,offset.v,stride.v);
    return mpz_cmp(out.v,reserve.v)>0?reserve:std::move(out);
}

inline Clock recharge_clock(const Controls& plan,const Vector& input,const Z& stride,
                            const std::optional<Z>& empty){
    const auto& reserve=input[plan.reserve];
    const auto& unit=input[plan.unit];
    const auto& scratch=input[plan.scratch];
    const auto& timer=input[plan.timer];
    Clock clock;
    clock.stride=stride;
    mpz_add(clock.start.v,timer.v,unit.v);
    mpz_add(clock.cap.v,timer.v,reserve.v);
    if(!positive(stride))clock.clip(clock.start.v);
    if(plan.guard==plan.reserve){
        if(empty){
            if(mpz_cmp_ui(empty->v,1)==0)mpz_set_ui(clock.cap.v,0);
            else{
                Z available=*empty;
                mpz_sub_ui(available.v,available.v,1);
                auto cap=loaded(reserve,unit,stride,available.v);
                mpz_add(cap.v,cap.v,timer.v);
                clock.clip(cap.v);
            }
        }
    }else if(plan.guard==plan.unit){
        if(mpz_cmp(unit.v,reserve.v)<=0){
            if(!positive(stride))mpz_set_ui(clock.cap.v,0);
            else{
                mpz_sub(clock.first.v,reserve.v,unit.v);
                mpz_fdiv_q(clock.first.v,clock.first.v,stride.v);
                mpz_add_ui(clock.first.v,clock.first.v,2);
            }
        }
        clock.start=clock.cap;
        mpz_set_ui(clock.stride.v,0);
    }else if(plan.guard==plan.scratch){
        if(!positive(scratch)&&(!positive(unit)||!positive(reserve)))mpz_set_ui(clock.cap.v,0);
    }else if(plan.guard!=missing&&!positive(input[plan.guard]))mpz_set_ui(clock.cap.v,0);
    return clock;
}

/* Both clocks have one affine segment and one possible partial final step.
   The second clock starts at the first sampled boundary at or above its
   first active date; the outer stride may skip that date itself. */
inline Clock compose(const Clock& outer,const Clock& inner){
    Clock result;
    const auto first=outer.reaches(inner.first.v);
    if(!first||!positive(inner.cap))return result;
    result.first=*first;
    Z origin,offset;
    mpz_sub(offset.v,result.first.v,outer.first.v);
    origin=outer.start;
    mpz_addmul(origin.v,outer.stride.v,offset.v);
    mpz_sub(origin.v,origin.v,inner.first.v);
    result.start=inner.start;
    mpz_addmul(result.start.v,inner.stride.v,origin.v);
    mpz_mul(result.stride.v,outer.stride.v,inner.stride.v);
    result.cap=inner.at(outer.cap.v);
    return result;
}

template<class FirstZero>
bool clip_guard(const Plan& plan,const Vector& input,mpz_srcptr horizon,Clock& clock,
                std::optional<Z>& freeze,FirstZero&& first_zero){
    if(!plan.mutable_guard)return true;
    const auto limit=clock.at(horizon);
    if(!positive(limit))return true;
    if(!plan.flat)return false;
    const auto hit=first_zero(plan.rows,input,limit.v,plan.guard);
    if(!hit)return false;
    if(hit->status==BoundedStatus::found){freeze=hit->steps;clock.clip(freeze->v);}
    return true;
}

template<class FirstZero,class GetSupport>
bool payload_stop(const Plan& plan,const Vector& input,mpz_srcptr horizon,std::size_t stop,
                  const Clock& clock,const std::optional<Z>& freeze,std::optional<Z>& date,
                  FirstZero&& first_zero,GetSupport&& support){
    const auto end=clock.at(horizon);
    if(!positive(end))return true;
    if(freeze&&stop==plan.guard){
        earlier(date,clock.root_for(freeze->v),horizon);
        return true;
    }
    if(!plan.flat)return false;
    const auto& orbit=support(plan.rows,input,stop);
    if(orbit){
        if(orbit->prefix>=orbit->zero.size()||orbit->zero.size()>(1u<<20))return false;
        earlier(date,sampled_zero(clock,*orbit,horizon),horizon);
        return true;
    }
    const bool sparse=mpz_cmp_ui(clock.start.v,1)>0||mpz_cmp_ui(clock.stride.v,1)!=0;
    const auto hit=first_zero(plan.rows,input,end.v,stop,sparse);
    if(!hit)return false;
    if(hit->status==BoundedStatus::found){
        auto root=clock.root_for(hit->steps.v);
        if(!root)return false;
        earlier(date,std::move(root),horizon);
    }
    return true;
}

/* The sum is affine between changes in the first differences of the
   individual clocks. A final partial stride and a delayed first sample
   each add at most two such changes. */
template<class Sample>
bool sample_clocks(const std::vector<Clock>& clocks,mpz_srcptr horizon,Sample&& sample){
    struct Change { Z at,delta; };
    std::vector<Change> changes;
    changes.reserve(5*clocks.size()+1);
    const auto change=[&](const Z& at,const Z& delta){
        if(mpz_sgn(delta.v)&&mpz_cmp(at.v,horizon)<=0)changes.push_back({at,delta});
    };
    const auto next=[](const Z& at){
        Z result;
        mpz_add_ui(result.v,at.v,1);
        return result;
    };
    for(const auto& clock:clocks){
        auto base=clock.at(clock.first.v);
        if(positive(base)){
            change(clock.first,base);
            mpz_neg(base.v,base.v);
            change(next(clock.first),base);
            mpz_neg(base.v,base.v);
        }
        if(!positive(clock.stride)||mpz_cmp(base.v,clock.cap.v)>=0)continue;
        auto last=clock.root_for(clock.cap.v);
        Z previous,tick,delta;
        mpz_sub_ui(previous.v,last->v,1);
        tick=clock.at(previous.v);
        mpz_sub(tick.v,clock.cap.v,tick.v);
        change(next(clock.first),clock.stride);
        mpz_sub(delta.v,tick.v,clock.stride.v);
        change(*last,delta);
        mpz_neg(tick.v,tick.v);
        change(next(*last),tick);
    }
    changes.push_back({next(number(horizon)),Z()});
    std::sort(changes.begin(),changes.end(),[](const auto& left,const auto& right){
        return mpz_cmp(left.at.v,right.at.v)<0;
    });
    Z start(1ul),ticks,stride;
    for(const auto& event:changes){
        if(mpz_cmp(event.at.v,start.v)>0){
            Z length,end;
            mpz_sub(length.v,event.at.v,start.v);
            mpz_sub_ui(end.v,event.at.v,1);
            Clock segment;
            segment.first=start;
            segment.stride=stride;
            mpz_add(segment.start.v,ticks.v,stride.v);
            mpz_addmul(ticks.v,length.v,stride.v);
            segment.cap=ticks;
            if(positive(ticks)&&!sample(segment,end.v))return false;
            start=event.at;
        }
        mpz_add(stride.v,stride.v,event.delta.v);
    }
    return true;
}

template<class Apply,class FirstZero,class GetSupport>
std::optional<ExactEvaluation> run_shared(const Plan& plan,const Vector& input,mpz_srcptr horizon,
                                          std::optional<std::size_t> stop,bool dates_only,
                                          Apply&& apply,FirstZero&& first_zero,GetSupport&& support){
    const auto& controls=plan.clocks->controls;
    for(auto guard:plan.clocks->changing_guards)if(!positive(input[guard]))return std::nullopt;
    std::vector<Clock> clocks;
    std::vector<Z> strides;
    clocks.reserve(controls.size());
    strides.reserve(controls.size());
    std::optional<Z> date;
    for(const auto& control:controls){
        const auto& timer=input[control.timer];
        Z stride;
        Clock clock;
        if(control.reserve==missing){
            mpz_add(stride.v,timer.v,input[control.counter].v);
            if(control.guard==missing||positive(input[control.guard])){
                clock.start=timer;
                clock.stride=stride;
                mpz_sub_ui(clock.cap.v,horizon,1);
                mpz_mul(clock.cap.v,clock.cap.v,stride.v);
                mpz_add(clock.cap.v,clock.cap.v,timer.v);
            }
            if(stop==control.counter)date=Z(1ul);
        }else{
            const auto& reserve=input[control.reserve];
            const auto& unit=input[control.unit];
            mpz_add(stride.v,unit.v,input[control.scratch].v);
            const auto empty=exhaustion(reserve,unit,stride);
            clock=recharge_clock(control,input,stride,empty);
            if(stop==control.reserve)earlier(date,empty,horizon);
            else if(stop==control.scratch)date=Z(1ul);
            else if(stop==control.timer){
                const Z one(1ul);
                auto at=clock.reaches(one.v);
                if(at&&mpz_cmp(at->v,horizon)<=0){
                    auto available=loaded(reserve,unit,stride,at->v);
                    mpz_add(available.v,available.v,timer.v);
                    if(mpz_cmp(available.v,clock.at(at->v).v)==0)date=std::move(at);
                }
            }
        }
        strides.push_back(std::move(stride));
        clocks.push_back(std::move(clock));
    }
    if(stop&&consumes(plan,*stop)){
        std::optional<Support> orbit;
        bool prepared=false,unsupported=false;
        const auto cached=[&](const auto& rows,const Vector& state,std::size_t variable)->const std::optional<Support>&{
            if(!prepared){orbit=support(rows,state,variable);prepared=true;}
            return orbit;
        };
        const auto sample=[&](const Clock& clock,mpz_srcptr end){
            const auto limit=clock.at(end);
            if(!positive(limit))return true;
            if(mpz_cmp_ui(clock.stride.v,1)==0&&mpz_cmp_ui(clock.start.v,1)<=0){
                const auto hit=first_zero(plan.rows,input,limit.v,*stop);
                if(!hit)unsupported=true;
                else if(hit->status==BoundedStatus::found)earlier(date,clock.reaches(hit->steps.v),end);
            }else if(!payload_stop(plan,input,end,*stop,clock,std::nullopt,date,first_zero,cached))unsupported=true;
            return !date&&!unsupported;
        };
        if(clocks.size()==1)sample(clocks.front(),horizon);
        else sample_clocks(clocks,horizon,sample);
        if(unsupported)return std::nullopt;
    }
    ExactEvaluation result;
    result.steps=date?*date:number(horizon);
    if(date){result.first_zero=*date;result.has_first_zero=result.terminated=true;}
    if(dates_only)return result;
    Z total;
    for(const auto& clock:clocks){
        auto tick=clock.at(result.steps.v);
        mpz_add(total.v,total.v,tick.v);
    }
    result.values=positive(total)?apply(plan.rows,input,total.v):input;
    for(std::size_t i=0;i<controls.size();++i){
        const auto& control=controls[i];
        auto& output=result.values;
        if(control.reserve==missing){
            output[control.timer]=std::move(strides[i]);
            mpz_set_ui(output[control.counter].v,0);
            continue;
        }
        const auto& reserve=input[control.reserve];
        const auto& unit=input[control.unit];
        auto amount=loaded(reserve,unit,strides[i],result.steps.v);
        const auto tick=clocks[i].at(result.steps.v);
        mpz_sub(output[control.reserve].v,reserve.v,amount.v);
        output[control.unit]=std::move(strides[i]);
        mpz_set_ui(output[control.scratch].v,0);
        mpz_add(output[control.timer].v,input[control.timer].v,amount.v);
        mpz_sub(output[control.timer].v,output[control.timer].v,tick.v);
        if(control.counter!=missing)mpz_add(output[control.counter].v,input[control.counter].v,tick.v);
    }
    return result;
}

inline TransferMap transfer_power(TransferMap map,mpz_srcptr exponent,std::size_t size){
    if(mpz_cmp_ui(exponent,1)==0)return map;
    auto result=identity_transfer();
    if(mpz_cmp_ui(exponent,static_cast<unsigned long>(size))<=0){
        for(auto n=mpz_get_ui(exponent);n;){
            if(n&1)for(std::size_t i=0;i<size;++i)result[i]=map[result[i]];
            n>>=1;
            if(n){
                auto square=map;
                for(std::size_t i=0;i<size;++i)square[i]=map[map[i]];
                map=square;
            }
        }
        return result;
    }
    for(std::size_t i=0;i<size;++i){
        TransferMap path,seen;
        seen.fill(255);
        unsigned long length=0;
        auto at=static_cast<unsigned char>(i);
        while(seen[at]==255){
            seen[at]=static_cast<unsigned char>(length);
            path[length++]=at;
            at=map[at];
        }
        const unsigned long start=seen[at],period=length-start;
        result[i]=path[start+(mpz_fdiv_ui(exponent,period)+period-start%period)%period];
    }
    return result;
}

inline std::optional<ExactEvaluation> run_ordered(const OrderedClocks& plan,const Vector& input,
                                                   mpz_srcptr horizon,std::optional<std::size_t> stop,
                                                   bool dates_only){
    for(auto guard:plan.changing_guards)if(!positive(input[guard]))return std::nullopt;
    const auto sink=plan.indices.size(),size=sink+1;
    auto first=identity_transfer(),steady=first;
    std::optional<Z> date;
    for(const auto& step:plan.steps){
        auto enter=step.map,repeat=step.map;
        if(step.timer!=missing){
            if(stop==step.counter)date=Z(1ul);
            if(step.guard!=missing&&!positive(input[step.guard]))continue;
            enter=transfer_power(enter,input[step.timer].v,size);
            if(positive(input[step.counter])){
                Z credit;
                mpz_add(credit.v,input[step.timer].v,input[step.counter].v);
                repeat=transfer_power(repeat,credit.v,size);
            }else repeat=enter;
        }
        for(std::size_t i=0;i<size;++i){
            first[i]=enter[first[i]];
            steady[i]=repeat[steady[i]];
        }
    }
    if(stop){
        const auto found=std::find(plan.indices.begin(),plan.indices.end(),*stop);
        if(found!=plan.indices.end()){
            unsigned long mask=0;
            for(std::size_t i=0;i<sink;++i)if(positive(input[plan.indices[i]]))mask|=1ul<<first[i];
            const auto observed=1ul<<static_cast<unsigned long>(found-plan.indices.begin());
            // A STOP on a cycle is safe forever once its first period is
            // occupied. Every other STOP is empty by the (sink+1)-st sample.
            for(unsigned long at=1;at<=size&&mpz_cmp_ui(horizon,at)>=0;++at){
                if(!(mask&observed)){date=Z(at);break;}
                unsigned long next=0;
                for(std::size_t i=0;i<size;++i)if(mask>>i&1)next|=1ul<<steady[i];
                mask=next;
            }
        }
    }
    ExactEvaluation result;
    result.steps=date?*date:number(horizon);
    if(date){result.first_zero=*date;result.has_first_zero=result.terminated=true;}
    if(dates_only)return result;
    Z remainder;
    mpz_sub_ui(remainder.v,result.steps.v,1);
    const auto tail=transfer_power(steady,remainder.v,size);
    result.values=input;
    for(auto v:plan.indices)mpz_set_ui(result.values[v].v,0);
    for(std::size_t i=0;i<sink;++i){
        const auto target=tail[first[i]];
        if(target!=sink){
            auto& output=result.values[plan.indices[target]];
            mpz_add(output.v,output.v,input[plan.indices[i]].v);
        }
    }
    for(const auto& step:plan.steps)if(step.timer!=missing){
        auto& timer=result.values[step.timer];
        mpz_add(timer.v,timer.v,input[step.counter].v);
        mpz_set_ui(result.values[step.counter].v,0);
    }
    return result;
}

template<class Apply,class FirstZero,class GetSupport>
std::optional<ExactEvaluation> run(const Plan& plan,const Vector& input,mpz_srcptr horizon,
                                   std::optional<std::size_t> stop,bool dates_only,
                                   Apply&& apply,FirstZero&& first_zero,GetSupport&& support){
    if(plan.kind==Plan::Kind::none)return std::nullopt;
    ExactEvaluation result;
    const auto finish=[&](const std::optional<Z>& date){
        result.steps=date?*date:number(horizon);
        if(date){result.first_zero=*date;result.has_first_zero=result.terminated=true;}
    };
    if(stop&&!positive(input[*stop])){
        finish(Z());
        if(!dates_only)result.values=input;
        return result;
    }
    if(!mpz_sgn(horizon)){
        if(!dates_only)result.values=input;
        return result;
    }
    if(plan.kind==Plan::Kind::shared_clock){
        // A unit-rearm group already has an exact ordered L0 recipe. Keep
        // its root-boundary STOP proof even for numeric shared payloads.
        const auto& controls=plan.clocks->controls;
        const bool unit=std::all_of(controls.begin(),controls.end(),[&](const auto& control){
            return control.reserve==missing&&mpz_cmp_ui(input[control.timer].v,1)==0&&
                !positive(input[control.counter])&&(control.guard==missing||positive(input[control.guard]));
        });
        if(unit){
            std::optional<Z> date;
            if(stop&&consumes(plan,*stop)){
                const auto hit=first_zero(plan.rows,input,horizon,*stop,false,controls.size());
                if(!hit)return std::nullopt;
                if(hit->status==BoundedStatus::found)earlier(date,hit->steps,horizon);
            }
            finish(date);
            if(!dates_only)result.values=apply(plan.rows,input,result.steps.v,controls.size());
            return result;
        }
        return run_shared(plan,input,horizon,stop,dates_only,apply,first_zero,support);
    }
    if(plan.kind==Plan::Kind::rearmed){
        const bool unit=std::all_of(plan.controls.begin(),plan.controls.end(),[&](const auto& pair){
            return mpz_cmp_ui(input[pair.first].v,1)==0&&!positive(input[pair.second]);
        })&&std::all_of(plan.rearm_guards.begin(),plan.rearm_guards.end(),[&](auto guard){return positive(input[guard]);});
        if(!unit){
            if(plan.ordered&&mpz_cmp_ui(horizon,8)>=0)return run_ordered(*plan.ordered,input,horizon,stop,dates_only);
            return std::nullopt;
        }
        std::optional<Z> date;
        if(stop&&consumes(plan,*stop)){
            const auto zero=first_zero(plan.rows,input,horizon,*stop);
            if(!zero)return std::nullopt;
            if(zero->status==BoundedStatus::found)earlier(date,zero->steps,horizon);
        }
        finish(date);
        if(!dates_only)result.values=apply(plan.rows,input,result.steps.v);
        return result;
    }

    const auto& reserve=input[plan.reserve];
    const auto& unit=input[plan.unit];
    const auto& scratch=input[plan.scratch];
    const auto& timer=input[plan.timer];
    Z stride;
    mpz_add(stride.v,unit.v,scratch.v);
    const auto empty=exhaustion(reserve,unit,stride);
    std::optional<Z> date;
    if(stop&&*stop==plan.reserve)earlier(date,empty,horizon);
    if(stop&&*stop==plan.scratch)earlier(date,Z(1ul),horizon);
    const bool child_stop=stop&&consumes(plan,*stop);
    const bool timer_stop=stop&&*stop==plan.timer;
    if(dates_only&&!child_stop&&!timer_stop){finish(date);return result;}
    auto clock=recharge_clock(plan,input,stride,empty);
    const bool nested=plan.nested&&!positive(timer)&&!positive(scratch);
    if(timer_stop&&mpz_cmp(clock.first.v,horizon)<=0){
        auto available=loaded(reserve,unit,stride,clock.first.v);
        mpz_add(available.v,available.v,timer.v);
        auto first=clock.at(clock.first.v);
        if(mpz_cmp(first.v,available.v)==0){
            if(plan.mutable_guard&&positive(first)&&mpz_cmp_ui(first.v,1)>0){
                if(!plan.flat)return std::nullopt;
                mpz_sub_ui(first.v,first.v,1);
                const auto hit=first_zero(plan.rows,input,first.v,plan.guard);
                if(!hit)return std::nullopt;
                if(hit->status==BoundedStatus::found)clock.clip(hit->steps.v);
                else date=clock.first;
            }else date=clock.first;
        }
        if(dates_only){finish(date);return result;}
    }

    std::optional<Z> freeze;
    if(!timer_stop&&!clip_guard(plan,input,date?date->v:horizon,clock,freeze,first_zero))return std::nullopt;
    if(child_stop){
        if(nested){
            const auto& body=*plan.nested;
            const auto end=clock.at(horizon);
            if(positive(end)){
                Z quantum;
                mpz_add(quantum.v,input[body.unit].v,input[body.scratch].v);
                const auto exhausted=exhaustion(input[body.reserve],input[body.unit],quantum);
                if(*stop==body.reserve&&exhausted)earlier(date,clock.reaches(exhausted->v),horizon);
                else if(*stop==body.scratch)earlier(date,clock.reaches(Z(1ul).v),horizon);
                else if(*stop==body.timer){
                    auto child=recharge_clock(body,input,quantum,exhausted);
                    const auto first=clock.reaches(child.first.v);
                    if(first&&positive(child.cap)&&mpz_cmp(first->v,horizon)<=0){
                        const auto at=clock.at(first->v);
                        std::optional<Z> frozen;
                        if(!clip_guard(body,input,at.v,child,frozen,first_zero))return std::nullopt;
                        auto available=loaded(input[body.reserve],input[body.unit],quantum,at.v);
                        mpz_add(available.v,available.v,input[body.timer].v);
                        // A positive remainder after activation is caused by
                        // the cap. Later loading can only increase it.
                        if(mpz_cmp(child.at(at.v).v,available.v)==0)earlier(date,first,horizon);
                    }
                }
                else if(consumes(body,*stop)){
                    auto child=recharge_clock(body,input,quantum,exhausted);
                    std::optional<Z> frozen;
                    if(!clip_guard(body,input,end.v,child,frozen,first_zero))return std::nullopt;
                    const auto sampled=compose(clock,child);
                    if(!payload_stop(body,input,horizon,*stop,sampled,frozen,date,first_zero,support))return std::nullopt;
                }
            }
        }else if(!payload_stop(plan,input,horizon,*stop,clock,freeze,date,first_zero,support)){
            return std::nullopt;
        }
    }
    finish(date);
    if(!dates_only){
        const auto tick=clock.at(result.steps.v);
        if(!positive(tick))result.values=input;
        else if(nested){
            auto state=run(*plan.nested,input,tick.v,std::nullopt,false,apply,first_zero,support);
            if(!state)return std::nullopt;
            result.values=std::move(state->values);
        }else if(plan.flat)result.values=apply(plan.rows,input,tick.v);
        else return std::nullopt;
        auto amount=loaded(reserve,unit,stride,result.steps.v);
        mpz_sub(result.values[plan.reserve].v,reserve.v,amount.v);
        result.values[plan.unit]=stride;
        mpz_set_ui(result.values[plan.scratch].v,0);
        mpz_add(result.values[plan.timer].v,timer.v,amount.v);
        mpz_sub(result.values[plan.timer].v,result.values[plan.timer].v,tick.v);
        if(plan.counter!=missing)mpz_add(result.values[plan.counter].v,input[plan.counter].v,tick.v);
    }
    return result;
}

struct Projection {
    std::vector<std::size_t> readers,guards,observers;
};

template<class Events>
Projection project(std::size_t width,const Events& events,std::size_t begin,std::size_t end){
    Projection result;
    if(width>64)return result;
    std::vector<bool> consume(width),guard(width),write(width);
    for(auto at=begin;at<end;++at){
        const auto& event=events[at];
        if(event.kind==2)continue;
        const auto& row=event.row;
        for(unsigned j=0;j<row.size[0];++j)consume[row.variable[0][j]]=true;
        for(unsigned j=0;j<row.size[1];++j)guard[row.variable[1][j]]=true;
        for(unsigned j=0;j<row.size[2];++j)write[row.variable[2][j]]=true;
    }
    for(std::size_t v=0;v<width;++v){
        if(consume[v])result.readers.push_back(v);
        else{
            if(guard[v])result.guards.push_back(v);
            if(write[v])result.observers.push_back(v);
        }
    }
    return result;
}

class Repeat {
    const Projection* projection_=nullptr;
    Vector checkpoint_;
    Z skipped_;
    std::uint64_t guards_=0;
    unsigned long interval_=1,distance_=0,probes_=0;

    static bool compact(const Projection& projection,const Vector& state){
        constexpr std::size_t bit_limit=1u<<18;
        std::size_t bits=0;
        const auto count_bits=[&](std::size_t v){
            const auto next=mpz_sizeinbase(state[v].v,2);
            if(next>bit_limit-bits)return false;
            bits+=next;
            return true;
        };
        return std::all_of(projection.readers.begin(),projection.readers.end(),count_bits)&&
            std::all_of(projection.observers.begin(),projection.observers.end(),count_bits);
    }

    void checkpoint(const Vector& state){
        const auto& projection=*projection_;
        std::size_t i=0;
        for(auto v:projection.readers)checkpoint_[i++]=state[v];
        for(auto v:projection.observers)checkpoint_[i++]=state[v];
        guards_=support(projection,state);
    }

    static std::uint64_t support(const Projection& projection,const Vector& state){
        std::uint64_t bits=0;
        for(auto v:projection.guards)bits|=std::uint64_t(positive(state[v]))<<v;
        return bits;
    }

public:
    Repeat(const Projection& projection,const Vector& state){
        if(!projection.readers.empty()&&compact(projection,state)){
            projection_=&projection;
            checkpoint_.resize(projection.readers.size()+projection.observers.size());
            checkpoint(state);
        }
    }

    void skipped(mpz_srcptr passes){
        if(projection_)mpz_add(skipped_.v,skipped_.v,passes);
    }

    /* Observe only complete pass boundaries, after the caller tests STOP.
       A skipped boundary is counted only when STOP is proved absent. */
    bool observe(Vector& state,Z& remaining){
        if(!projection_)return false;
        ++distance_;
        ++probes_;
        const auto& projection=*projection_;
        const auto reader_count=projection.readers.size();
        std::size_t i=0;
        while(i<reader_count&&mpz_cmp(state[projection.readers[i]].v,checkpoint_[i].v)==0)++i;
        if(i==reader_count&&support(projection,state)==guards_){
            projection_=nullptr;
            Z cycles,big_tail;
            unsigned long tail=0;
            if(positive(skipped_)){
                mpz_add_ui(skipped_.v,skipped_.v,distance_);
                mpz_fdiv_qr(cycles.v,big_tail.v,remaining.v,skipped_.v);
            }else tail=mpz_fdiv_q_ui(cycles.v,remaining.v,distance_);
            if(positive(cycles)){
                Z increase;
                for(auto v:projection.observers){
                    auto& value=state[v];
                    mpz_sub(increase.v,value.v,checkpoint_[i++].v);
                    mpz_addmul(value.v,increase.v,cycles.v);
                }
                if(positive(skipped_))mpz_swap(remaining.v,big_tail.v);
                else mpz_set_ui(remaining.v,tail);
            }
            return true;
        }
        if(probes_>=1024)projection_=nullptr;
        else if(distance_==interval_){
            if(!compact(projection,state))projection_=nullptr;
            else{
                checkpoint(state);
                distance_=0;
                if(positive(skipped_))mpz_set_ui(skipped_.v,0);
                interval_*=2;
            }
        }
        return false;
    }
};

inline std::uint64_t projection_mask(const std::vector<std::size_t>& coordinates){
    std::uint64_t mask=0;
    for(auto coordinate:coordinates)mask|=std::uint64_t(1)<<coordinate;
    return mask;
}

template<class Events>
bool nonincreasing_mass(std::size_t width,const Events& events,const Projection& projection){
    const auto active=projection_mask(projection.readers);
    const auto forks=[&](const auto& event){
        if(event.kind==2||event.row.size[2]!=2)return false;
        const auto& target=event.row.variable[2];
        return (active>>target[0]&1)&&(active>>target[1]&1);
    };
    if(std::none_of(events.begin(),events.end(),forks))return true;

    // Every active source and destination within an SCC must have the same
    // weight (each edge forces source >= destination). A fork can therefore
    // have no internal edge. With that condition, weight each SCC from the
    // sinks up by the maximum of 1 and its outgoing rows' target weight sums.
    std::array<std::uint64_t,64> reach{};
    for(const auto& event:events){
        if(event.kind==2)continue;
        const auto& row=event.row;
        const auto source=row.variable[0][0];
        reach[source]|=std::uint64_t(1)<<source;
        for(unsigned i=0;i<row.size[2];++i){
            const auto bit=std::uint64_t(1)<<row.variable[2][i];
            reach[source]|=active&bit;
        }
    }
    for(std::size_t via=0;via<width;++via)
        for(std::size_t source=0;source<width;++source)
            if(reach[source]>>via&1)reach[source]|=reach[via];
    for(const auto& event:events){
        if(!forks(event))continue;
        const auto& row=event.row;
        const auto source=row.variable[0][0];
        const auto& target=row.variable[2];
        if(((reach[target[0]]|reach[target[1]])>>source)&1)return false;
    }
    return true;
}

template<class Events>
std::optional<BoundedZero> bounded_mass_zero(const Events& events,const std::vector<std::size_t>& next,
        const Projection& projection,const Vector& input,const std::vector<std::size_t>& map,std::size_t stop){
    constexpr std::size_t bit_limit=1u<<18;
    std::size_t bits=0;
    for(auto reader:projection.readers){
        const auto add=mpz_sizeinbase(input[map[reader]].v,2);
        if(add>bit_limit-bits)return std::nullopt;
        bits+=add;
    }
    Vector state(map.size());
    for(auto reader:projection.readers)state[reader]=input[map[reader]];
    for(auto guard:projection.guards)mpz_set_ui(state[guard].v,positive(input[map[guard]]));
    const auto active=projection_mask(projection.readers),flags=projection_mask(projection.guards);
    const auto add=[&](std::size_t target,mpz_srcptr amount){
        if(active>>target&1)mpz_add(state[target].v,state[target].v,amount);
        else if(flags>>target&1)mpz_set_ui(state[target].v,1);
    };
    unsigned budget=8192;
    const auto charge=[&](){if(!budget)return false; --budget; return true;};
    const auto pass=[&](const auto& run,std::size_t begin,std::size_t end)->bool{
        if(!charge())return false;
        for(auto pc=begin;pc<end;pc=events[pc].kind?next[pc]:pc+1){
            if(!charge())return false;
            const auto& event=events[pc];
            const auto& row=event.row;
            auto& source=state[row.variable[0][0]];
            const auto enabled=[&](){
                for(unsigned i=0;i<row.size[1];++i)if(!positive(state[row.variable[1][i]]))return false;
                return true;
            };
            if(!positive(source)||!enabled())continue;
            if(event.kind==0){
                for(unsigned i=0;i<row.size[2];++i)add(row.variable[2][i],source.v);
                mpz_set_ui(source.v,0);
                continue;
            }
            // Neither the timer nor the return counter is visible to the child.
            // A repeated projected body boundary can skip passes without payment
            // until the call returns. Its guard is tested before skipping.
            auto remaining=source;
            std::optional<Repeat> repeat;
            if(mpz_cmp_ui(remaining.v,8)>=0)repeat.emplace(projection,state);
            while(positive(remaining)){
                if(!run(run,pc+1,next[pc]-1))return false;
                mpz_sub_ui(remaining.v,remaining.v,1);
                if(!enabled())break;
                if(repeat&&repeat->observe(state,remaining))repeat.reset();
            }
            if(row.size[2]){
                Z paid;
                mpz_sub(paid.v,source.v,remaining.v);
                add(row.variable[2][0],paid.v);
            }
            mpz_swap(source.v,remaining.v);
        }
        return true;
    };
    Repeat orbit(projection,state);
    Z no_skip;
    for(unsigned long steps=1;steps<=1024;++steps){
        if(!pass(pass,0,events.size()))break;
        if(!positive(state[stop]))return BoundedZero{BoundedStatus::found,Z(steps)};
        if(orbit.observe(state,no_skip))return BoundedZero{BoundedStatus::never,{}};
    }
    return std::nullopt;
}

}} // namespace d0::hierarchy_accel

#endif
