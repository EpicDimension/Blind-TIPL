#ifndef PID_HIERARCHY_FEEDBACK_NEWTON_HPP
#define PID_HIERARCHY_FEEDBACK_NEWTON_HPP

#include "hierarchy_feedback_polynomial.hpp"
#include "hierarchy_feedback_ray.hpp"
#include "l0_dynamic.hpp"
#include "numeric_limit.hpp"
#include <algorithm>

namespace d0::hierarchy_feedback {

using Newton=Vector;

struct NewtonBudget {
    std::size_t left=1u<<16;
    bool failed=false;

    bool charge(std::size_t work=1){
        if(failed||work>left){failed=true;return false;}
        left-=work;
        return true;
    }

    bool exhausted()const{return failed;}
};

inline Z newton_at(const Z* coefficients,std::size_t width,mpz_srcptr at){
    if(!width)return Z();
    Z total=coefficients[0],choose(1ul),factor;
    for(std::size_t j=1;j<width&&mpz_cmp_ui(at,static_cast<unsigned long>(j))>=0;++j){
        mpz_sub_ui(factor.v,at,static_cast<unsigned long>(j-1));
        mpz_mul(choose.v,choose.v,factor.v);
        mpz_divexact_ui(choose.v,choose.v,static_cast<unsigned long>(j));
        if(mpz_sgn(coefficients[j].v))mpz_addmul(total.v,coefficients[j].v,choose.v);
    }
    return total;
}

inline Z newton_at(const Newton& coefficients,mpz_srcptr at){
    return newton_at(coefficients.data(),coefficients.size(),at);
}

inline Newton newton_integral(const Newton& coefficients){
    Newton total(1);
    total.insert(total.end(),coefficients.begin(),coefficients.end());
    return total;
}

inline std::optional<Z> newton_nonpositive_impl(Newton coefficients,mpz_srcptr first,mpz_srcptr last,
                                               NewtonBudget& budget){
    if(budget.exhausted())return std::nullopt;
    const l0_dynamic::Limits limits;
    l0_dynamic::detail::Budget search{limits,budget.left};
    const auto lo=hierarchy_accel::number(first),hi=hierarchy_accel::number(last);
    try{
        auto result=l0_dynamic::detail::first_nonpositive(std::move(coefficients),lo,&hi,search);
        budget.left=search.left;
        return result;
    }catch(const l0_dynamic::detail::Decline&){
        budget.failed=true;
        return std::nullopt;
    }
}

inline std::optional<Z> newton_nonpositive(const Newton& coefficients,mpz_srcptr first,mpz_srcptr last,
                                          NewtonBudget& budget){
    return newton_nonpositive_impl(coefficients,first,last,budget);
}

inline std::optional<Z> newton_zero(const Newton& coefficients,mpz_srcptr last,NewtonBudget& budget){
    const Z one(1ul);
    return newton_nonpositive(coefficients,one.v,last,budget);
}

inline bool newton_fence(mpz_ptr last,const Newton& coefficients,NewtonBudget& budget){
    if(mpz_sgn(coefficients[0].v)<0)return false;
    if(!mpz_sgn(last)||std::all_of(coefficients.begin()+1,coefficients.end(),
                                 [](const Z& c){return mpz_sgn(c.v)>=0;}))return true;
    auto strict=coefficients;
    mpz_add_ui(strict[0].v,strict[0].v,1);
    const Z zero;
    if(const auto failure=newton_nonpositive_impl(std::move(strict),zero.v,last,budget))
        mpz_sub_ui(last,failure->v,1);
    return !budget.exhausted();
}

inline int newton_compare(const Newton& a,const Newton& b){
    for(std::size_t j=0;j<a.size();++j){
        const auto cmp=mpz_cmp(a[j].v,b[j].v);
        if(cmp)return cmp;
    }
    return 0;
}

inline Newton newton_subtract(const Newton& a,const Newton& b){
    auto out=a;
    for(std::size_t j=0;j<a.size();++j)mpz_sub(out[j].v,out[j].v,b[j].v);
    return out;
}

inline std::size_t newton_ceil_log2(std::size_t count){
    std::size_t bits=0;
    for(auto n=count-1;n;n>>=1)++bits;
    return bits;
}

inline bool newton_numeric_state(const std::vector<Newton>& state,mpz_srcptr last,
                                 std::size_t* maximum=nullptr){
    auto remaining=numeric_limit::aggregate_bits;
    const auto index_bits=mpz_sizeinbase(last,2);
    for(const auto& curve:state){
        std::size_t bound=0,terms=0;
        for(std::size_t j=0;j<curve.size()&&mpz_cmp_ui(last,static_cast<unsigned long>(j))>=0;++j){
            if(!mpz_sgn(curve[j].v))continue;
            // Each binomial factor is at most last**j. Bound signed sums
            // using absolute values, including any cancelled terms.
            bound=std::max(bound,mpz_sizeinbase(curve[j].v,2)+j*index_bits);
            ++terms;
        }
        bound=terms?bound+newton_ceil_log2(terms):1;
        if(bound>numeric_limit::bits||bound>remaining)return false;
        remaining-=bound;
        if(maximum)*maximum=std::max(*maximum,bound);
    }
    return true;
}

template<class Events,class Step>
struct NewtonReplay {
    const Events& events;
    const std::vector<std::size_t>& next;
    Step& step;
    std::vector<Newton> state;
    Z last;
    NewtonBudget& budget;
    int work=2048;
    const std::vector<std::size_t>* slots=nullptr;
    std::vector<Newton>* payments=nullptr;
    bool certify_numeric=false;
    std::vector<Newton>* active_requests=nullptr;

    template<class Check>
    static bool row(const pid_row& r,std::vector<Newton>& values,Vector* inner,Check&& check){
        const Z zero;
        for(unsigned i=0;i<r.size[1];++i){
            const auto g=r.variable[1][i];
            auto test=values[g];
            const auto& rate=inner?(*inner)[g]:zero;
            if(!mpz_sgn(test[0].v)){
                if(!check(test,rate))return false;
                for(auto& term:test)mpz_neg(term.v,term.v);
                Z opposite;
                mpz_neg(opposite.v,rate.v);
                return check(test,opposite);
            }
            mpz_sub_ui(test[0].v,test[0].v,1);
            if(!check(test,rate))return false;
        }
        auto source=r.variable[0][0];
        if(r.size[0]==2){
            auto other=r.variable[0][1];
            int order=mpz_cmp(values[other][0].v,values[source][0].v);
            if(!order&&inner)order=mpz_cmp((*inner)[other].v,(*inner)[source].v);
            if(order<0||(!order&&newton_compare(values[other],values[source])<0))std::swap(source,other);
            Z rate;
            if(inner)mpz_sub(rate.v,(*inner)[other].v,(*inner)[source].v);
            if(!check(newton_subtract(values[other],values[source]),rate))return false;
        }
        const auto amount=values[source];
        const auto rate=inner?(*inner)[source]:Z();
        for(unsigned i=0;i<r.size[0];++i){
            const auto v=r.variable[0][i];
            for(std::size_t j=0;j<amount.size();++j)mpz_sub(values[v][j].v,values[v][j].v,amount[j].v);
            if(inner)mpz_sub((*inner)[v].v,(*inner)[v].v,rate.v);
        }
        for(unsigned i=0;i<r.size[2];++i){
            const auto v=r.variable[2][i];
            for(std::size_t j=0;j<amount.size();++j)mpz_add(values[v][j].v,values[v][j].v,amount[j].v);
            if(inner)mpz_add((*inner)[v].v,(*inner)[v].v,rate.v);
        }
        return true;
    }

    bool positive(const Newton& value){
        const auto sign=mpz_sgn(value[0].v);
        if(sign<0){mpz_set_si(last.v,-1);return false;}
        if(!sign){
            for(std::size_t j=1;j<value.size();++j)if(mpz_sgn(value[j].v)){
                if(mpz_cmp_ui(last.v,static_cast<unsigned long>(j))>=0)
                    mpz_set_ui(last.v,static_cast<unsigned long>(j-1));
                break;
            }
            return false;
        }
        auto condition=value;
        mpz_sub_ui(condition[0].v,condition[0].v,1);
        if(newton_fence(last.v,condition,budget))return true;
        mpz_set_si(last.v,-1);
        return false;
    }

    std::optional<Newton> translate(std::size_t begin,std::size_t end,const pid_row& header,const Newton& quota){
        for(auto pc=begin;pc<end;++pc)if(events[pc].kind)return std::nullopt;
        work-=2*static_cast<int>(end-begin);
        if(work<0||!budget.charge(state.size()*quota.size()))return std::nullopt;
        Vector once;
        once.reserve(state.size());
        for(const auto& value:state)once.push_back(value[0]);
        for(auto pc=begin;pc<end;++pc)step(events[pc].row,once);
        auto offsets=state;
        Vector motion=once;
        for(std::size_t v=0;v<state.size();++v)mpz_sub(motion[v].v,motion[v].v,state[v][0].v);
        auto inner=motion;
        struct Constraint {Newton value;Z rate;};
        std::vector<Constraint> constraints;
        const auto collect=[&](const Newton& value,const Z& rate){
            if(mpz_sgn(value[0].v)<0||!budget.charge(value.size()))return false;
            constraints.push_back({value,rate});
            return true;
        };
        if(header.size[1]){
            const auto g=header.variable[1][0];
            auto condition=state[g];
            mpz_sub_ui(condition[0].v,condition[0].v,1);
            if(!collect(condition,motion[g]))return std::nullopt;
        }
        for(auto pc=begin;pc<end;++pc)if(!row(events[pc].row,offsets,&inner,collect))return std::nullopt;
        if(!hierarchy_clock::equal(inner,motion))return std::nullopt;
        for(std::size_t v=0;v<state.size();++v){
            if(mpz_cmp(offsets[v][0].v,once[v].v))return std::nullopt;
            for(std::size_t j=1;j<quota.size();++j)
                if(mpz_cmp(offsets[v][j].v,state[v][j].v))return std::nullopt;
        }
        auto paid=quota;
        for(const auto& condition:constraints){
            if(mpz_sgn(condition.rate.v)>=0)continue;
            Z divisor;
            mpz_neg(divisor.v,condition.rate.v);
            auto cut=condition.value;
            mpz_fdiv_q(cut[0].v,cut[0].v,divisor.v);
            mpz_add_ui(cut[0].v,cut[0].v,1);
            if(mpz_cmp(cut[0].v,paid[0].v)>0)continue;
            if(!std::all_of(cut.begin()+1,cut.end(),[&](const Z& c){return mpz_divisible_p(c.v,divisor.v);}))
                continue;
            for(std::size_t j=1;j<cut.size();++j)mpz_divexact(cut[j].v,cut[j].v,divisor.v);
            if(newton_compare(cut,paid)<0)paid=std::move(cut);
        }
        auto bound=last;
        auto tail=paid;
        mpz_sub_ui(tail[0].v,tail[0].v,1);
        if(!newton_fence(bound.v,tail,budget)||
           !newton_fence(bound.v,newton_subtract(quota,paid),budget))return std::nullopt;
        for(const auto& condition:constraints){
            auto minimum=condition.value;
            if(mpz_sgn(condition.rate.v)<0)
                for(std::size_t j=0;j<quota.size();++j)mpz_addmul(minimum[j].v,tail[j].v,condition.rate.v);
            if(!newton_fence(bound.v,minimum,budget))return std::nullopt;
        }
        const auto advance=[&](std::vector<Newton>& values){
            for(std::size_t v=0;v<values.size();++v)if(mpz_sgn(motion[v].v))
                for(std::size_t j=0;j<quota.size();++j)mpz_addmul(values[v][j].v,paid[j].v,motion[v].v);
        };
        if(certify_numeric){
            auto finish=state;
            advance(finish);
            std::size_t maximum=0;
            if(!newton_numeric_state(state,bound.v,&maximum)||
               !newton_numeric_state(finish,bound.v,&maximum))return std::nullopt;
            // At child-pass boundaries each coordinate is linear in the
            // inner index for fixed outer k. A row at most doubles their sum.
            const auto peak=maximum+newton_ceil_log2(state.size())+end-begin;
            if(peak>numeric_limit::bits||peak>numeric_limit::aggregate_bits/state.size())
                return std::nullopt;
            state=std::move(finish);
        }else advance(state);
        last=std::move(bound);
        return paid;
    }

    bool call(std::size_t pc,unsigned depth){
        const auto& header=events[pc].row;
        const auto timer=header.variable[0][0];
        const auto begin=pc+1,end=next[pc]-1;
        const auto quota=state[timer];
        Newton paid(quota.size());
        auto remaining=quota;
        const auto active=[&](){
            return positive(remaining)&&(!header.size[1]||positive(state[header.variable[1][0]]));
        };
        unsigned literals=0,pieces=0;
        bool boundary=false;
        while(active()){
            auto amount=remaining;
            if(begin!=end){
                auto part=!boundary&&pieces<3&&mpz_cmp_ui(remaining[0].v,4)>=0?
                          translate(begin,end,header,remaining):std::nullopt;
                if(part){
                    ++pieces;
                    amount=std::move(*part);
                    boundary=true;
                }else{
                    if(literals++==16||!run(begin,end,depth+1))return false;
                    amount=Newton(quota.size());
                    mpz_set_ui(amount[0].v,1);
                    boundary=false;
                }
            }
            for(std::size_t j=0;j<quota.size();++j){
                mpz_sub(remaining[j].v,remaining[j].v,amount[j].v);
                mpz_add(paid[j].v,paid[j].v,amount[j].v);
            }
        }
        if(mpz_sgn(last.v)<0||budget.exhausted())return false;
        for(std::size_t j=0;j<quota.size();++j){
            mpz_sub(state[timer][j].v,state[timer][j].v,paid[j].v);
            if(header.size[2]){
                auto& counter=state[header.variable[2][0]][j];
                mpz_add(counter.v,counter.v,paid[j].v);
            }
        }
        if(payments&&(*slots)[pc]<payments->size()){
            auto& out=(*payments)[(*slots)[pc]];
            for(std::size_t j=0;j<paid.size();++j)mpz_add(out[j].v,out[j].v,paid[j].v);
        }
        if(active_requests&&end-begin>1&&mpz_sgn(paid[0].v)&&(*slots)[pc]<active_requests->size())
            (*active_requests)[(*slots)[pc]]=quota;
        return true;
    }

    bool run(std::size_t begin,std::size_t end,unsigned depth=0){
        if(depth>8)return false;
        if(certify_numeric&&!newton_numeric_state(state,last.v))return false;
        for(auto pc=begin;pc<end;){
            if(--work<0||!budget.charge(state.front().size()))return false;
            if(events[pc].kind){
                if(!call(pc,depth))return false;
                pc=next[pc];
            }else{
                const auto check=[&](const Newton& condition,const Z&){
                    return newton_fence(last.v,condition,budget);
                };
                if(!row(events[pc].row,state,nullptr,check))return false;
                ++pc;
            }
            if(certify_numeric&&!newton_numeric_state(state,last.v))return false;
        }
        return true;
    }
};

struct NewtonSamples {
    std::vector<Newton> path,latest;

    explicit NewtonSamples(const Vector& input){
        path.reserve(input.size());
        for(const auto& value:input)path.push_back({value});
        latest=path;
    }

    template<class Reads>
    bool advance(const Vector& state,const Reads& reads){
        bool raised=false;
        for(std::size_t v=0;v<state.size();++v){
            Z difference;
            if(reads[v]){
                difference=state[v];
                for(auto& previous:latest[v]){
                    Z next;
                    mpz_sub(next.v,difference.v,previous.v);
                    previous=std::move(difference);
                    difference=std::move(next);
                }
                latest[v].push_back(difference);
                raised|=mpz_sgn(difference.v)!=0;
            }
            path[v].push_back(std::move(difference));
        }
        return raised;
    }
};

template<class Reads>
bool newton_shift(const std::vector<Newton>& before,const std::vector<Newton>& after,const Reads& reads){
    Z shifted;
    for(std::size_t v=0;v<before.size();++v){
        if(!reads[v])continue;
        const auto& row=before[v];
        for(std::size_t j=0;j+1<row.size();++j){
            mpz_add(shifted.v,row[j].v,row[j+1].v);
            if(mpz_cmp(after[v][j].v,shifted.v))return false;
        }
        if(mpz_cmp(after[v].back().v,row.back().v))return false;
    }
    return true;
}

inline Vector newton_state_at(const std::vector<Newton>& state,mpz_srcptr at){
    std::size_t width=0;
    for(const auto& lane:state)width=std::max(width,lane.size());
    Newton choose;
    choose.reserve(width);
    choose.emplace_back(1ul);
    Z factor;
    for(std::size_t j=1;j<width&&mpz_cmp_ui(at,static_cast<unsigned long>(j))>=0;++j){
        Z weight;
        mpz_sub_ui(factor.v,at,static_cast<unsigned long>(j-1));
        mpz_mul(weight.v,choose.back().v,factor.v);
        mpz_divexact_ui(weight.v,weight.v,static_cast<unsigned long>(j));
        choose.push_back(std::move(weight));
    }
    Vector result;
    result.reserve(state.size());
    for(const auto& lane:state){
        result.push_back(lane[0]);
        for(std::size_t j=1;j<lane.size()&&j<choose.size();++j)
            if(mpz_sgn(lane[j].v))mpz_addmul(result.back().v,lane[j].v,choose[j].v);
    }
    return result;
}

struct PolynomialLedger {
    std::vector<Newton> state,payments;
    Z length;
};

template<class Events,class Reads,class Step>
std::optional<PolynomialLedger> polynomial_ledger(const Events& events,const std::vector<std::size_t>& next,
        const std::vector<std::size_t>& slots,std::size_t count,const Reads& reads,
        const Vector& input,mpz_srcptr horizon,Step&& step){
    if(input.empty()||input.size()>128||events.size()>256||mpz_cmp_ui(horizon,64)<0)return std::nullopt;
    using Flat=std::remove_reference_t<Step>;
    const Vector zeroes(input.size());
    NewtonSamples samples(input);
    NewtonBudget budget;
    auto state=input;
    for(unsigned degree=1;degree<=5;++degree){
        Replay<Events,Flat> exact{events,next,step,std::move(state),zeroes,Z()};
        if(!exact.run(0,events.size()))return std::nullopt;
        state=std::move(exact.values);
        if(!samples.advance(state,reads)||degree<2)continue;
        std::vector<Newton> payments(count,Newton(degree+1));
        NewtonReplay<Events,Flat> proof{events,next,step,samples.path,
                                       hierarchy_accel::number(horizon),budget};
        mpz_sub_ui(proof.last.v,proof.last.v,1);
        proof.slots=&slots;
        proof.payments=&payments;
        if(!proof.run(0,events.size())||mpz_cmp_ui(proof.last.v,7)<0||
           !newton_shift(samples.path,proof.state,reads)){
            if(budget.exhausted())return std::nullopt;
            continue;
        }
        for(std::size_t v=0;v<input.size();++v)if(!reads[v]){
            // A write-only lane receives a proved increment every pass.
            mpz_sub(proof.state[v][0].v,proof.state[v][0].v,input[v].v);
            samples.path[v]=newton_integral(proof.state[v]);
            samples.path[v][0]=input[v];
        }
        mpz_add_ui(proof.last.v,proof.last.v,1);
        return PolynomialLedger{std::move(samples.path),std::move(payments),std::move(proof.last)};
    }
    return std::nullopt;
}

template<class Events,class Step>
std::optional<RayResult> polynomial(const Events& events,const std::vector<std::size_t>& next,
        const Vector& input,mpz_srcptr horizon,std::size_t stop,bool dates,Step&& step){
    if(input.empty()||input.size()>128||events.size()>256||mpz_cmp_ui(horizon,64)<0)return std::nullopt;
    using Flat=std::remove_reference_t<Step>;
    const Vector zeroes(input.size());
    const std::vector<bool> reads(input.size(),true);
    NewtonSamples samples(input);
    NewtonBudget budget;
    auto state=input;
    for(unsigned degree=1;degree<=6;++degree){
        Replay<Events,Flat> exact{events,next,step,std::move(state),zeroes,Z()};
        if(!exact.run(0,events.size()))return std::nullopt;
        state=std::move(exact.values);
        if(stop<state.size()&&!mpz_sgn(state[stop].v)){
            ExactEvaluation result;
            mpz_set_ui(result.steps.v,degree);
            result.first_zero=result.steps;
            result.terminated=result.has_first_zero=true;
            if(!dates)result.values=std::move(state);
            return RayResult{std::move(result),true};
        }
        const bool raised=samples.advance(state,reads);
        // Try the minimum degree even if a lower-degree orbit made this
        // difference zero. The dedicated quadratic recognizer may decline.
        if(degree<3||(degree>3&&!raised))continue;
        NewtonReplay<Events,Flat> proof{events,next,step,samples.path,
                                       hierarchy_accel::number(horizon),budget};
        mpz_sub_ui(proof.last.v,proof.last.v,1);
        if(!proof.run(0,events.size())||mpz_cmp_ui(proof.last.v,7)<0||
           !newton_shift(samples.path,proof.state,reads)){
            if(budget.exhausted())return std::nullopt;
            continue;
        }
        ExactEvaluation result;
        mpz_add_ui(result.steps.v,proof.last.v,1);
        if(stop<state.size()){
            if(auto hit=newton_zero(samples.path[stop],result.steps.v,budget)){
                result.steps=result.first_zero=std::move(*hit);
                result.terminated=result.has_first_zero=true;
            }
            if(budget.exhausted())return std::nullopt;
        }
        const bool complete=result.terminated||!mpz_cmp(result.steps.v,horizon);
        if(!dates||!complete)result.values=newton_state_at(samples.path,result.steps.v);
        return RayResult{std::move(result),complete};
    }
    return std::nullopt;
}

} // namespace d0::hierarchy_feedback

#endif
