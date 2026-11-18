#ifndef PID_HIERARCHY_FEEDBACK_RAY_HPP
#define PID_HIERARCHY_FEEDBACK_RAY_HPP

#include "hierarchy_clock.hpp"
#include <type_traits>

namespace d0::hierarchy_feedback {

inline bool fence(mpz_ptr last,mpz_srcptr offset,mpz_srcptr rate){
    if(mpz_sgn(offset)<0)return false;
    if(mpz_sgn(rate)<0){
        Z divisor,bound;
        mpz_neg(divisor.v,rate);
        mpz_fdiv_q(bound.v,offset,divisor.v);
        if(mpz_cmp(bound.v,last)<0)mpz_set(last,bound.v);
    }
    return true;
}

template<class Fence>
bool replay_row(const pid_row& row,Vector& values,Vector& rates,Vector* inner,Fence&& check){
    Z offset,slope,drift;
    for(unsigned i=0;i<row.size[1];++i){
        const auto g=row.variable[1][i];
        const auto c=inner?(*inner)[g].v:drift.v;
        if(!mpz_sgn(values[g].v)){
            if(!check(values[g].v,rates[g].v,c))return false;
            mpz_neg(slope.v,rates[g].v);
            Z opposite;
            mpz_neg(opposite.v,c);
            return check(values[g].v,slope.v,opposite.v);
        }
        mpz_sub_ui(offset.v,values[g].v,1);
        if(!check(offset.v,rates[g].v,c))return false;
    }
    auto a=row.variable[0][0];
    if(row.size[0]==2){
        auto b=row.variable[0][1];
        auto cmp=mpz_cmp(values[b].v,values[a].v);
        if(!cmp&&inner)cmp=mpz_cmp((*inner)[b].v,(*inner)[a].v);
        if(!cmp)cmp=mpz_cmp(rates[b].v,rates[a].v);
        if(cmp<0)std::swap(a,b);
        mpz_sub(offset.v,values[b].v,values[a].v);
        mpz_sub(slope.v,rates[b].v,rates[a].v);
        if(inner)mpz_sub(drift.v,(*inner)[b].v,(*inner)[a].v);
        if(!check(offset.v,slope.v,drift.v))return false;
    }
    mpz_set(offset.v,values[a].v);
    mpz_set(slope.v,rates[a].v);
    if(inner)mpz_set(drift.v,(*inner)[a].v);
    for(unsigned i=0;i<row.size[0];++i){
        const auto v=row.variable[0][i];
        mpz_sub(values[v].v,values[v].v,offset.v);
        mpz_sub(rates[v].v,rates[v].v,slope.v);
        if(inner)mpz_sub((*inner)[v].v,(*inner)[v].v,drift.v);
    }
    for(unsigned i=0;i<row.size[2];++i){
        const auto v=row.variable[2][i];
        mpz_add(values[v].v,values[v].v,offset.v);
        mpz_add(rates[v].v,rates[v].v,slope.v);
        if(inner)mpz_add((*inner)[v].v,(*inner)[v].v,drift.v);
    }
    return true;
}

template<class Events,class Step>
struct Replay {
    struct Payment {Z count,rate;};
    const Events& events;
    const std::vector<std::size_t>& next;
    Step& step;
    Vector values,rates;
    Z last;
    int work=2048;
    const std::vector<std::size_t>* payment_slots=nullptr;
    std::vector<Payment>* payments=nullptr;

    void record(std::size_t pc,const Z& count,const Z& rate){
        const auto slot=(*payment_slots)[pc];
        if(slot<payments->size())(*payments)[slot]={count,rate};
    }

    bool positive(mpz_srcptr value,mpz_srcptr rate){
        if(!mpz_sgn(value)){
            if(mpz_sgn(rate))mpz_set_ui(last.v,0);
            return false;
        }
        if(mpz_sgn(rate)<0){
            Z offset;
            mpz_sub_ui(offset.v,value,1);
            fence(last.v,offset.v,rate);
        }
        return true;
    }

    std::optional<Payment> translate(std::size_t begin,std::size_t end,const pid_row& header,
                                     const Z& quota,const Z& quota_rate,bool split=false){
        for(auto pc=begin;pc<end;++pc)if(events[pc].kind)return std::nullopt;
        work-=2*static_cast<int>(end-begin);
        if(work<0)return std::nullopt;
        auto once=values;
        for(auto pc=begin;pc<end;++pc)step(events[pc].row,once);
        auto offsets=values,outer=rates,motion=once;
        for(std::size_t v=0;v<values.size();++v)mpz_sub(motion[v].v,motion[v].v,values[v].v);
        auto inner=motion;
        Z bound=last,limit,offset,rate;
        Payment paid{quota,quota_rate};
        if(header.size[1]){
            const auto g=header.variable[1][0];
            if(mpz_sgn(motion[g].v)<0){
                Z drain,cutoff,change;
                mpz_neg(drain.v,motion[g].v);
                if(mpz_divisible_p(values[g].v,drain.v)&&mpz_divisible_p(rates[g].v,drain.v)){
                    mpz_divexact(cutoff.v,values[g].v,drain.v);
                    mpz_divexact(change.v,rates[g].v,drain.v);
                    const auto comparison=mpz_cmp(cutoff.v,paid.count.v);
                    if(comparison<0||(!comparison&&mpz_cmp(change.v,paid.rate.v)<0)){
                        mpz_swap(cutoff.v,paid.count.v);
                        mpz_swap(change.v,paid.rate.v);
                    }
                    mpz_sub(offset.v,cutoff.v,paid.count.v);
                    mpz_sub(rate.v,change.v,paid.rate.v);
                    if(!fence(bound.v,offset.v,rate.v))return std::nullopt;
                    mpz_sub_ui(offset.v,paid.count.v,1);
                    if(!fence(bound.v,offset.v,paid.rate.v))return std::nullopt;
                }
            }
        }
        mpz_sub_ui(limit.v,paid.count.v,1);
        const auto certify=[&](mpz_srcptr a,mpz_srcptr b,mpz_srcptr c){
            // The last child pass precedes either budget exhaustion or the guard cut.
            if(mpz_sgn(c)>=0)return fence(bound.v,a,b);
            mpz_set(offset.v,a);
            mpz_set(rate.v,b);
            mpz_addmul(offset.v,c,limit.v);
            mpz_addmul(rate.v,c,paid.rate.v);
            return fence(bound.v,offset.v,rate.v);
        };
        struct Constraint {Z value,rate,drift;};
        std::vector<Constraint> constraints;
        const auto check=[&](mpz_srcptr a,mpz_srcptr b,mpz_srcptr c){
            if(!split)return certify(a,b,c);
            if(mpz_sgn(a)<0)return false;
            constraints.push_back({hierarchy_accel::number(a),hierarchy_accel::number(b),
                                   hierarchy_accel::number(c)});
            return true;
        };
        if(header.size[1]){
            const auto g=header.variable[1][0];
            Z positive_guard;
            mpz_sub_ui(positive_guard.v,offsets[g].v,1);
            if(!check(positive_guard.v,outer[g].v,inner[g].v))return std::nullopt;
        }
        for(auto pc=begin;pc<end;++pc)
            if(!replay_row(events[pc].row,offsets,outer,&inner,check))return std::nullopt;
        if(!hierarchy_clock::equal(outer,rates)||!hierarchy_clock::equal(inner,motion)||
           !hierarchy_clock::equal(offsets,once))return std::nullopt;
        if(split){
            const auto before=paid;
            bool exact_rate=true;
            for(const auto& constraint:constraints)if(mpz_sgn(constraint.drift.v)<0){
                Z divisor;
                mpz_neg(divisor.v,constraint.drift.v);
                Payment cut;
                mpz_fdiv_q(cut.count.v,constraint.value.v,divisor.v);
                mpz_add_ui(cut.count.v,cut.count.v,1);
                const auto order=mpz_cmp(cut.count.v,paid.count.v);
                if(order>0)continue;
                const bool divisible=mpz_divisible_p(constraint.rate.v,divisor.v)!=0;
                if(divisible)mpz_divexact(cut.rate.v,constraint.rate.v,divisor.v);
                if(order<0||(divisible&&mpz_cmp(cut.rate.v,paid.rate.v)<0)){
                    paid=std::move(cut);
                    exact_rate=divisible;
                }
            }
            if(!exact_rate)mpz_set_ui(bound.v,0);
            mpz_sub(offset.v,before.count.v,paid.count.v);
            mpz_sub(rate.v,before.rate.v,paid.rate.v);
            if(!fence(bound.v,offset.v,rate.v))return std::nullopt;
            mpz_sub_ui(limit.v,paid.count.v,1);
            if(!fence(bound.v,limit.v,paid.rate.v))return std::nullopt;
            for(const auto& c:constraints)
                if(!certify(c.value.v,c.rate.v,c.drift.v))return std::nullopt;
        }
        last=std::move(bound);
        for(std::size_t v=0;v<values.size();++v)if(mpz_sgn(motion[v].v)){
            mpz_addmul(values[v].v,paid.count.v,motion[v].v);
            mpz_addmul(rates[v].v,paid.rate.v,motion[v].v);
        }
        return paid;
    }

    std::optional<Payment> translate_pieces(std::size_t begin,std::size_t end,const pid_row& header,
                                            const Z& quota,const Z& quota_rate,unsigned depth){
        for(auto pc=begin;pc<end;++pc)if(events[pc].kind)return std::nullopt;
        auto saved_values=values,saved_rates=rates;
        auto saved_last=last;
        Payment remaining{quota,quota_rate},total;
        const auto active=[&](){
            if(!positive(remaining.count.v,remaining.rate.v))return false;
            if(!header.size[1])return true;
            const auto guard=header.variable[1][0];
            return positive(values[guard].v,rates[guard].v);
        };
        for(unsigned piece=0;piece<4;++piece){
            if(!active())return total;
            auto paid=translate(begin,end,header,remaining.count,remaining.rate,true);
            if(!paid){
                if(!run(begin,end,depth+1))break;
                paid=Payment{Z(1ul),Z()};
            }
            mpz_sub(remaining.count.v,remaining.count.v,paid->count.v);
            mpz_sub(remaining.rate.v,remaining.rate.v,paid->rate.v);
            mpz_add(total.count.v,total.count.v,paid->count.v);
            mpz_add(total.rate.v,total.rate.v,paid->rate.v);
            if(!active())return total;
        }
        values=std::move(saved_values);
        rates=std::move(saved_rates);
        last=std::move(saved_last);
        return std::nullopt;
    }

    bool call(std::size_t pc,unsigned depth){
        const auto& header=events[pc].row;
        const auto timer=header.variable[0][0];
        const auto begin=pc+1,end=next[pc]-1;
        const auto quota=values[timer],slope=rates[timer];
        Z remaining=quota;
        unsigned long paid=0;
        bool full=false;
        std::vector<std::size_t> touched;
        std::vector<std::pair<unsigned long,Vector>> seen;
        while(mpz_sgn(remaining.v)||mpz_sgn(slope.v)){
            if(header.size[1]){
                const auto g=header.variable[1][0];
                if(!positive(values[g].v,rates[g].v))break;
            }
            if(!positive(remaining.v,slope.v))break;
            if(!paid&&mpz_cmp_ui(quota.v,4)>=0){
                auto payment=translate(begin,end,header,quota,slope);
                if(!payment&&mpz_cmp_ui(quota.v,16)>0)
                    payment=translate_pieces(begin,end,header,quota,slope,depth);
                if(payment){
                    mpz_sub(values[timer].v,values[timer].v,payment->count.v);
                    mpz_sub(rates[timer].v,rates[timer].v,payment->rate.v);
                    if(header.size[2]){
                        const auto counter=header.variable[2][0];
                        mpz_add(values[counter].v,values[counter].v,payment->count.v);
                        mpz_add(rates[counter].v,rates[counter].v,payment->rate.v);
                    }
                    if(payments)record(pc,payment->count,payment->rate);
                    return true;
                }
            }
            if(mpz_cmp_ui(remaining.v,4)>0||mpz_sgn(slope.v)){
                if(seen.empty()){
                    std::array<bool,128> used{};
                    for(auto i=begin;i<end;++i)if(events[i].kind!=2){
                        const auto& row=events[i].row;
                        for(unsigned role=0;role<3;++role)for(unsigned j=0;j<row.size[role];++j)
                            used[row.variable[role][j]]=true;
                    }
                    for(std::size_t v=0;v<values.size();++v)if(used[v])touched.push_back(v);
                }
                Vector key;
                key.reserve(2*touched.size());
                for(auto v:touched){key.push_back(values[v]);key.push_back(rates[v]);}
                const auto prior=std::find_if(seen.begin(),seen.end(),[&](const auto& entry){
                    return hierarchy_clock::equal(entry.second,key);
                });
                if(prior!=seen.end()){
                    const auto period=paid-prior->first;
                    if(!mpz_divisible_ui_p(slope.v,period))return false;
                    for(auto tail=mpz_fdiv_ui(remaining.v,period);tail;--tail)
                        if(!run(begin,end,depth+1))return false;
                    full=true;
                    break;
                }
                seen.emplace_back(paid,std::move(key));
            }
            if(paid==16||!run(begin,end,depth+1))return false;
            ++paid;
            mpz_sub_ui(remaining.v,remaining.v,1);
        }
        if(full){
            mpz_set_ui(values[timer].v,0);
            mpz_set_ui(rates[timer].v,0);
            if(header.size[2]){
                const auto counter=header.variable[2][0];
                mpz_add(values[counter].v,values[counter].v,quota.v);
                mpz_add(rates[counter].v,rates[counter].v,slope.v);
            }
            if(payments)record(pc,quota,slope);
        }else{
            mpz_sub_ui(values[timer].v,values[timer].v,paid);
            if(header.size[2]){
                const auto counter=header.variable[2][0];
                mpz_add_ui(values[counter].v,values[counter].v,paid);
            }
            if(payments)record(pc,Z(paid),Z());
        }
        return true;
    }

    bool run(std::size_t begin,std::size_t end,unsigned depth=0){
        if(depth>8)return false;
        for(auto pc=begin;pc<end;){
            if(--work<0)return false;
            if(!events[pc].kind){
                const auto check=[&](mpz_srcptr a,mpz_srcptr b,mpz_srcptr){return fence(last.v,a,b);};
                if(!replay_row(events[pc].row,values,rates,nullptr,check))return false;
                ++pc;
            }else{
                if(!call(pc,depth))return false;
                pc=next[pc];
            }
        }
        return true;
    }
};

struct RayResult {
    ExactEvaluation evaluation;
    bool complete=false;
};

constexpr std::size_t affine_phases=8;

template<class Events,class Step>
std::optional<RayResult> affine_block(const Events& events,const std::vector<std::size_t>& next,
        const std::array<Vector,affine_phases>& boundaries,std::size_t period,const Vector& end,
        mpz_srcptr horizon,std::size_t stop,bool dates,const Vector& zeroes,Step& step){
    const auto p=static_cast<unsigned long>(period);
    Z count;
    mpz_fdiv_q_ui(count.v,horizon,p);
    if(mpz_cmp_ui(count.v,2)<0)return std::nullopt;
    const auto& origin=boundaries.front();
    auto slope=end;
    for(std::size_t v=0;v<slope.size();++v)mpz_sub(slope[v].v,slope[v].v,origin[v].v);
    mpz_sub_ui(count.v,count.v,1);
    Replay<Events,Step> proof{events,next,step,origin,slope,std::move(count)};
    // Each phase has its own observed value and slope over repetitions.
    std::array<std::pair<Z,Z>,affine_phases> observations;
    for(std::size_t phase=0;phase<period;++phase){
        if(!proof.run(0,events.size()))return std::nullopt;
        const auto& expected=phase+1==period?end:boundaries[phase+1];
        if(!hierarchy_clock::equal(proof.values,expected))return std::nullopt;
        if(stop<slope.size())observations[phase]={expected[stop],proof.rates[stop]};
    }
    if(!mpz_sgn(proof.last.v)||!hierarchy_clock::equal(proof.rates,slope))return std::nullopt;
    mpz_add_ui(count.v,proof.last.v,1);

    ExactEvaluation result;
    Z hit,rest,divisor;
    for(std::size_t v=0;v<slope.size();++v)if(mpz_sgn(slope[v].v)<0){
        mpz_set(rest.v,origin[v].v);
        mpz_addmul(rest.v,slope[v].v,count.v);
        if(mpz_sgn(rest.v)<0)return std::nullopt;
    }
    mpz_mul_ui(result.steps.v,count.v,p);
    if(stop<slope.size()){
        for(std::size_t phase=0;phase<period;++phase){
            const auto& [base,rate]=observations[phase];
            if(!mpz_sgn(base.v))mpz_set_ui(hit.v,0);
            else{
                if(mpz_sgn(rate.v)>=0)continue;
                mpz_neg(divisor.v,rate.v);
                mpz_fdiv_qr(hit.v,rest.v,base.v,divisor.v);
                if(mpz_sgn(rest.v)||mpz_cmp(hit.v,count.v)>=0)continue;
            }
            mpz_mul_ui(hit.v,hit.v,p);
            mpz_add_ui(hit.v,hit.v,static_cast<unsigned long>(phase+1));
            if(!result.terminated||mpz_cmp(hit.v,result.steps.v)<0){
                mpz_set(result.steps.v,hit.v);
                result.terminated=result.has_first_zero=true;
            }
        }
    }
    const bool complete=result.terminated||mpz_cmp(result.steps.v,horizon)==0;
    if(result.terminated)result.first_zero=result.steps;
    if(!dates||!complete){
        unsigned long phases=0;
        if(result.terminated){
            mpz_sub_ui(count.v,result.steps.v,1);
            phases=mpz_fdiv_q_ui(count.v,count.v,p)+1;
        }
        auto landed=origin;
        for(std::size_t v=0;v<landed.size();++v)mpz_addmul(landed[v].v,slope[v].v,count.v);
        if(phases){
            Replay<Events,Step> answer{events,next,step,std::move(landed),zeroes,Z()};
            for(unsigned long phase=0;phase<phases;++phase)
                if(!answer.run(0,events.size()))return std::nullopt;
            landed=std::move(answer.values);
        }
        result.values=std::move(landed);
    }
    return RayResult{std::move(result),complete};
}

struct Ledger {
    Vector first,second,payment,payment_rate;
    Z length;
};

template<class Events,class Reads,class Step>
std::optional<Ledger> ledger(const Events& events,const std::vector<std::size_t>& next,
        const std::vector<std::size_t>& slots,std::size_t count,const Reads& reads,
        const Vector& input,mpz_srcptr horizon,Step&& step){
    using Proof=Replay<Events,std::remove_reference_t<Step>>;
    using Payment=typename Proof::Payment;
    const Vector zeroes(input.size());
    std::vector<Payment> base(count),translated(count);
    Proof exact{events,next,step,input,zeroes,Z()};
    exact.payment_slots=&slots;
    exact.payments=&base;
    if(!exact.run(0,events.size()))return std::nullopt;
    Ledger result;
    result.first=std::move(exact.values);
    auto rates=zeroes;
    for(std::size_t v=0;v<input.size();++v){
        mpz_sub(result.first[v].v,result.first[v].v,input[v].v);
        if(reads[v])rates[v]=result.first[v];
    }
    Proof proof{events,next,step,input,rates,hierarchy_accel::number(horizon)};
    mpz_sub_ui(proof.last.v,proof.last.v,1);
    proof.payment_slots=&slots;
    proof.payments=&translated;
    if(!proof.run(0,events.size())||mpz_cmp_ui(proof.last.v,7)<0)return std::nullopt;
    for(std::size_t v=0;v<input.size();++v){
        mpz_sub(proof.values[v].v,proof.values[v].v,input[v].v);
        if(mpz_cmp(proof.values[v].v,result.first[v].v))return std::nullopt;
        if(reads[v]){
            if(mpz_cmp(proof.rates[v].v,rates[v].v))return std::nullopt;
            mpz_set_ui(proof.rates[v].v,0);
        }
    }
    result.second=std::move(proof.rates);
    for(std::size_t i=0;i<count;++i){
        if(mpz_cmp(base[i].count.v,translated[i].count.v))return std::nullopt;
        result.payment.push_back(std::move(translated[i].count));
        result.payment_rate.push_back(std::move(translated[i].rate));
    }
    mpz_add_ui(result.length.v,proof.last.v,1);
    return result;
}

template<class Events,class Step>
std::optional<RayResult> affine(const Events& events,const std::vector<std::size_t>& next,
                     const Vector& input,mpz_srcptr horizon,std::size_t stop,bool dates,Step&& step){
    if(input.size()>128||events.size()>256||mpz_cmp_ui(horizon,64)<0)return std::nullopt;
    auto state=input;
    const Vector zeroes(input.size());
    ExactEvaluation result;
    Z remaining=hierarchy_accel::number(horizon),length,divisor,hit,rest;
    using ReplayType=Replay<Events,std::remove_reference_t<Step>>;
    const bool track=input.size()<=64&&mpz_cmp_ui(horizon,128)>=0;
    std::array<Vector,affine_phases> boundaries;
    std::size_t period=0;
    for(std::size_t piece=0;piece<affine_phases;++piece){
        ReplayType exact{events,next,step,state,zeroes,Z()};
        if(!exact.run(0,events.size()))break;
        auto slope=exact.values;
        for(std::size_t v=0;v<state.size();++v)mpz_sub(slope[v].v,slope[v].v,state[v].v);
        mpz_set_ui(length.v,1);
        if(mpz_cmp_ui(remaining.v,1)>0){
            ReplayType proof{events,next,step,state,slope,remaining};
            mpz_sub_ui(proof.last.v,proof.last.v,1);
            if(proof.run(0,events.size())&&hierarchy_clock::equal(proof.rates,slope)&&
                hierarchy_clock::equal(proof.values,exact.values))mpz_add_ui(length.v,proof.last.v,1);
        }
        if(stop<state.size()&&mpz_sgn(slope[stop].v)<0){
            mpz_neg(divisor.v,slope[stop].v);
            mpz_fdiv_qr(hit.v,rest.v,state[stop].v,divisor.v);
            if(!mpz_sgn(rest.v)&&mpz_sgn(hit.v)>0&&mpz_cmp(hit.v,length.v)<=0){
                mpz_set(length.v,hit.v);
                result.terminated=result.has_first_zero=true;
            }
        }
        mpz_add(result.steps.v,result.steps.v,length.v);
        mpz_sub(remaining.v,remaining.v,length.v);
        if(mpz_cmp_ui(length.v,1)==0){
            if(track&&!result.terminated){
                boundaries[period++]=std::move(state);
                if(period>=2&&mpz_cmp_ui(remaining.v,static_cast<unsigned long>(period))>=0){
                    const auto& origin=boundaries.front();
                    const auto& first=boundaries[1];
                    for(std::size_t v=0;v<origin.size();++v){
                        if(mpz_cmp(origin[v].v,first[v].v)==0||
                           mpz_cmp(origin[v].v,exact.values[v].v)!=0)continue;
                        // These are unit passes already paid for by the ray.
                        const auto passes=static_cast<unsigned long>(period);
                        Z block_horizon;
                        mpz_add_ui(block_horizon.v,remaining.v,passes);
                        auto block=affine_block(events,next,boundaries,period,exact.values,
                                                block_horizon.v,stop,dates,zeroes,step);
                        if(block){
                            auto& answer=block->evaluation;
                            mpz_sub_ui(result.steps.v,result.steps.v,passes);
                            mpz_add(answer.steps.v,answer.steps.v,result.steps.v);
                            if(answer.terminated)answer.first_zero=answer.steps;
                            return block;
                        }
                        break;
                    }
                }
            }
            state=std::move(exact.values);
        }else{
            for(std::size_t phase=0;phase<period;++phase)boundaries[phase].clear();
            period=0;
            if(!dates||(!result.terminated&&mpz_sgn(remaining.v)))
                for(std::size_t v=0;v<state.size();++v)mpz_addmul(state[v].v,slope[v].v,length.v);
        }
        if(result.terminated||!mpz_sgn(remaining.v)){
            if(result.terminated)result.first_zero=result.steps;
            if(!dates)result.values=std::move(state);
            return RayResult{std::move(result),true};
        }
    }
    if(mpz_cmp_ui(result.steps.v,8)>0){
        result.values=std::move(state);
        return RayResult{std::move(result),false};
    }
    return std::nullopt;
}

} // namespace d0::hierarchy_feedback

#endif
