#ifndef PID_HIERARCHY_FEEDBACK_PERIODIC_HPP
#define PID_HIERARCHY_FEEDBACK_PERIODIC_HPP

#include "hierarchy_feedback_newton.hpp"

namespace d0::hierarchy_feedback {

inline std::vector<Newton> periodic_curves(const Vector& a,const Vector& b,const Vector& c){
    std::vector<Newton> curves;
    curves.reserve(a.size());
    for(std::size_t v=0;v<a.size();++v){
        Newton row(3);
        mpz_set(row[0].v,a[v].v);
        mpz_sub(row[1].v,b[v].v,a[v].v);
        mpz_sub(row[2].v,c[v].v,b[v].v);
        mpz_sub(row[2].v,row[2].v,row[1].v);
        curves.push_back(std::move(row));
    }
    return curves;
}

template<class Events,class Step>
std::optional<RayResult> periodic_quadratic(const Events& events,const std::vector<std::size_t>& next,
        const Vector& input,mpz_srcptr horizon,std::size_t stop,bool dates,
        const std::vector<std::pair<std::size_t,std::size_t>>& calls,std::vector<std::size_t>* learned,
        Step&& step) try {
    constexpr std::size_t proof_bits=1u<<15;
    if(input.empty()||input.size()>64||events.size()>256||mpz_cmp_ui(horizon,4096)<0)return std::nullopt;
    const auto largest=std::max_element(input.begin(),input.end(),[](const Z& a,const Z& b){
        return mpz_cmp(a.v,b.v)<0;
    });
    if(mpz_sizeinbase(largest->v,2)+3*mpz_sizeinbase(horizon,2)>proof_bits)return std::nullopt;
    using Flat=std::remove_reference_t<Step>;
    const Vector zeroes(input.size());
    NewtonBudget budget;
    std::vector<std::size_t> slots;
    if(learned){
        slots.assign(events.size(),calls.size());
        for(std::size_t c=0;c<calls.size();++c)slots[calls[c].first]=c;
    }
    std::vector<Vector> samples;
    samples.reserve(25);
    samples.push_back(input);
    for(unsigned long period=2;period<=8;++period){
        while(samples.size()<=3*period){
            if(!budget.charge(events.size()*input.size()))return std::nullopt;
            Replay<Events,Flat> exact{events,next,step,samples.back(),zeroes,Z()};
            if(!exact.run(0,events.size()))return std::nullopt;
            numeric_limit::check_state(exact.values);
            samples.push_back(std::move(exact.values));
        }
        auto anchor=periodic_curves(samples[0],samples[period],samples[2*period]);
        Z value;
        bool follows=true;
        for(std::size_t v=0;v<input.size();++v){
            const auto& row=anchor[v];
            mpz_set(value.v,row[0].v);
            mpz_addmul_ui(value.v,row[1].v,3);
            mpz_addmul_ui(value.v,row[2].v,3);
            if(mpz_cmp(value.v,samples[3*period][v].v)){follows=false;break;}
        }
        if(!follows)continue;
        std::vector<std::vector<Newton>> phases;
        phases.reserve(period);
        phases.push_back(std::move(anchor));
        for(unsigned long j=1;j<period;++j)
            phases.push_back(periodic_curves(samples[j],samples[period+j],samples[2*period+j]));
        const auto bends=[](const auto& phase){
            return std::any_of(phase.begin(),phase.end(),[](const Newton& row){return mpz_sgn(row[2].v)!=0;});
        };
        if(std::none_of(phases.begin(),phases.end(),bends))continue;
        auto shifted=phases[0];
        for(auto& row:shifted){
            mpz_add(row[0].v,row[0].v,row[1].v);
            mpz_add(row[1].v,row[1].v,row[2].v);
        }
        Z length=hierarchy_accel::number(horizon);
        std::vector<std::optional<Z>> first_call(learned?calls.size():0);
        unsigned long j=0;
        for(;j<period;++j){
            Z last;
            mpz_sub_ui(last.v,length.v,j+1);
            mpz_fdiv_q_ui(last.v,last.v,period);
            NewtonReplay<Events,Flat> proof{events,next,step,phases[j],std::move(last),budget};
            proof.certify_numeric=numeric_limit::bits!=0;
            std::vector<Newton> active(first_call.size());
            if(learned){
                proof.slots=&slots;
                proof.active_requests=&active;
            }
            const auto& target=j+1==period?shifted:phases[j+1];
            if(!proof.run(0,events.size())){
                if(budget.exhausted())return std::nullopt;
                break;
            }
            if(!std::equal(proof.state.begin(),proof.state.end(),target.begin(),
                           [](const Newton& a,const Newton& b){return newton_compare(a,b)==0;}))break;
            for(std::size_t c=0;c<active.size();++c)if(!active[c].empty()){
                // Native literal replay cooks a multi-row flat child when
                // its requested timer exceeds three, even if it pays less.
                Z room,drift,bend;
                mpz_ui_sub(room.v,3,active[c][0].v);
                mpz_neg(drift.v,active[c][1].v);
                mpz_neg(bend.v,active[c][2].v);
                if(auto first=quadratic_first_negative(room.v,drift.v,bend.v,proof.last.v)){
                    mpz_mul_ui(first->v,first->v,period);
                    mpz_add_ui(first->v,first->v,j+1);
                    if(!first_call[c]||mpz_cmp(first->v,first_call[c]->v)<0)
                        first_call[c]=std::move(first);
                }
            }
            mpz_add_ui(proof.last.v,proof.last.v,1);
            mpz_mul_ui(proof.last.v,proof.last.v,period);
            mpz_add_ui(proof.last.v,proof.last.v,j);
            if(mpz_cmp(proof.last.v,length.v)<0)length=std::move(proof.last);
            if(mpz_cmp_ui(length.v,4*period)<0)break;
        }
        if(j!=period)continue;
        ExactEvaluation result;
        result.steps=std::move(length);
        if(stop<input.size()){
            for(unsigned long boundary=1;boundary<=period&&mpz_cmp_ui(result.steps.v,boundary)>=0;++boundary){
                const auto& row=(boundary==period?shifted:phases[boundary])[stop];
                Z last;
                mpz_sub_ui(last.v,result.steps.v,boundary);
                mpz_fdiv_q_ui(last.v,last.v,period);
                auto hit=mpz_sgn(row[0].v)?quadratic_zero(row[0].v,row[1].v,row[2].v,last.v):std::optional<Z>(Z());
                if(!hit)continue;
                mpz_mul_ui(hit->v,hit->v,period);
                mpz_add_ui(hit->v,hit->v,boundary);
                result.steps=result.first_zero=std::move(*hit);
                result.terminated=result.has_first_zero=true;
            }
        }
        const bool complete=result.terminated||mpz_cmp(result.steps.v,horizon)==0;
        if(!dates||!complete){
            Z rounds;
            const auto phase=mpz_fdiv_q_ui(rounds.v,result.steps.v,period);
            result.values=newton_state_at(phases[phase],rounds.v);
        }
        for(std::size_t c=0;c<first_call.size();++c)
            if(first_call[c]&&mpz_cmp(first_call[c]->v,result.steps.v)<=0)learned->push_back(c);
        return RayResult{std::move(result),complete};
    }
    return std::nullopt;
}catch(const numeric_limit::Exceeded&){
    // Samples and tentative policies need not belong to the query's prefix.
    return std::nullopt;
}

} // namespace d0::hierarchy_feedback

#endif
