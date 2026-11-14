#ifndef PID_HIERARCHY_CLOCK_RAY_HPP
#define PID_HIERARCHY_CLOCK_RAY_HPP

#include "hierarchy_clock.hpp"

namespace d0::hierarchy_clock {

struct AffineRun {
    Z length;
    Vector slope;
};

template<class Step>
std::optional<AffineRun> affine_run(const std::vector<pid_row>& rows,const Vector& input,
                                   mpz_srcptr horizon,Step&& step){
    if(mpz_cmp_ui(horizon,2)<0)return std::nullopt;
    AffineRun run;
    mpz_sub_ui(run.length.v,horizon,1);
    run.slope=input;
    for(const auto& row:rows)step(row,run.slope);
    for(std::size_t v=0;v<input.size();++v)mpz_sub(run.slope[v].v,run.slope[v].v,input[v].v);
    auto offsets=input,rates=run.slope;
    Z numerator,divisor,bound,amount,rate;
    const auto fence=[&](){
        if(mpz_cmp(numerator.v,divisor.v)<0)return false;
        mpz_fdiv_q(bound.v,numerator.v,divisor.v);
        if(mpz_cmp(bound.v,run.length.v)<0)mpz_set(run.length.v,bound.v);
        return true;
    };
    // Replay x+k*slope in original row order, bounding k at each branch.
    for(const auto& row:rows){
        bool enabled=true;
        for(unsigned i=0;i<row.size[1];++i){
            const auto v=row.variable[1][i];
            if(!mpz_sgn(offsets[v].v)){
                if(mpz_sgn(rates[v].v))return std::nullopt;
                enabled=false;
                break;
            }
            if(mpz_sgn(rates[v].v)<0){
                mpz_sub_ui(numerator.v,offsets[v].v,1);
                mpz_neg(divisor.v,rates[v].v);
                if(!fence())return std::nullopt;
            }
        }
        if(!enabled)continue;
        auto a=row.variable[0][0];
        if(row.size[0]==2){
            auto b=row.variable[0][1];
            const auto difference=mpz_cmp(offsets[b].v,offsets[a].v);
            if(difference<0||(!difference&&mpz_cmp(rates[b].v,rates[a].v)<0))std::swap(a,b);
            if(mpz_cmp(rates[a].v,rates[b].v)>0){
                mpz_sub(numerator.v,offsets[b].v,offsets[a].v);
                mpz_sub(divisor.v,rates[a].v,rates[b].v);
                if(!fence())return std::nullopt;
            }
        }
        mpz_set(amount.v,offsets[a].v);
        mpz_set(rate.v,rates[a].v);
        for(unsigned i=0;i<row.size[0];++i){
            const auto v=row.variable[0][i];
            mpz_sub(offsets[v].v,offsets[v].v,amount.v);
            mpz_sub(rates[v].v,rates[v].v,rate.v);
        }
        for(unsigned i=0;i<row.size[2];++i){
            const auto v=row.variable[2][i];
            mpz_add(offsets[v].v,offsets[v].v,amount.v);
            mpz_add(rates[v].v,rates[v].v,rate.v);
        }
    }
    if(!equal(rates,run.slope))return std::nullopt;
    mpz_add_ui(run.length.v,run.length.v,1);
    return run;
}

inline void advance_affine(Vector& state,const AffineRun& run){
    for(std::size_t v=0;v<state.size();++v)mpz_addmul(state[v].v,run.slope[v].v,run.length.v);
}

struct QuadraticClock {
    Z first,second;

    Z at(mpz_srcptr steps)const{
        Z result,choose;
        mpz_mul(result.v,first.v,steps);
        mpz_sub_ui(choose.v,steps,1);
        mpz_mul(choose.v,choose.v,steps);
        mpz_fdiv_q_2exp(choose.v,choose.v,1);
        mpz_addmul(result.v,second.v,choose.v);
        return result;
    }

    BoundedZero cross(mpz_srcptr horizon,mpz_srcptr wanted)const{
        if(!mpz_sgn(wanted))return BoundedZero{BoundedStatus::found,{}};
        if(mpz_cmp(at(horizon).v,wanted)<0)return BoundedZero{BoundedStatus::up_to,hierarchy_accel::number(horizon)};
        Z date;
        if(!mpz_sgn(second.v))mpz_cdiv_q(date.v,wanted,first.v);
        else{
            Z linear,discriminant,denominator;
            mpz_mul_ui(linear.v,first.v,2);
            mpz_sub(linear.v,linear.v,second.v);
            mpz_mul(discriminant.v,wanted,second.v);
            mpz_mul_2exp(discriminant.v,discriminant.v,3);
            mpz_addmul(discriminant.v,linear.v,linear.v);
            mpz_sqrt(date.v,discriminant.v);
            mpz_sub(date.v,date.v,linear.v);
            mpz_mul_ui(denominator.v,second.v,2);
            mpz_fdiv_q(date.v,date.v,denominator.v);
            if(mpz_cmp(at(date.v).v,wanted)<0)mpz_add_ui(date.v,date.v,1);
        }
        return BoundedZero{BoundedStatus::found,std::move(date)};
    }
};

template<class Step>
std::optional<QuadraticClock> quadratic_clock(const Slice& slice,const Vector& input,Step&& step){
    if(!slice.d0||slice.coordinates.size()>32||slice.rows.size()>64)return std::nullopt;
    const auto entry=gather(slice,input);
    auto once=entry;
    for(const auto& row:slice.rows)step(row,once);
    auto twice=once,first=once;
    for(const auto& row:slice.rows)step(row,twice);
    auto second=std::move(twice);
    for(std::size_t v=0;v<entry.size();++v){
        mpz_sub(first[v].v,first[v].v,entry[v].v);
        mpz_sub(second[v].v,second[v].v,once[v].v);
        mpz_sub(second[v].v,second[v].v,first[v].v);
    }
    const auto paid=slice.observed;
    if(mpz_sgn(first[paid].v)<0||mpz_sgn(second[paid].v)<0)return std::nullopt;
    auto values=entry,slopes=first,curves=second;
    // On x+k*d+choose(k,2)*e the original guard choices must hold.
    for(const auto& row:slice.rows){
        bool enabled=true;
        for(unsigned i=0;i<row.size[1];++i){
            const auto g=row.variable[1][i];
            if(!mpz_sgn(values[g].v)){
                if(mpz_sgn(slopes[g].v)||mpz_sgn(curves[g].v))return std::nullopt;
                enabled=false;
                break;
            }
            if(mpz_sgn(slopes[g].v)<0||mpz_sgn(curves[g].v)<0)return std::nullopt;
        }
        if(!enabled)continue;
        const auto source=row.variable[0][0];
        for(auto* lane:{&values,&slopes,&curves}){
            for(unsigned i=0;i<row.size[2];++i){
                const auto v=row.variable[2][i];
                mpz_add((*lane)[v].v,(*lane)[v].v,(*lane)[source].v);
            }
            mpz_set_ui((*lane)[source].v,0);
        }
    }
    if(!equal(values,once)||!equal(curves,second))return std::nullopt;
    Z shifted;
    for(std::size_t v=0;v<entry.size();++v){
        mpz_add(shifted.v,first[v].v,second[v].v);
        if(mpz_cmp(shifted.v,slopes[v].v))return std::nullopt;
    }
    return QuadraticClock{std::move(first[paid]),std::move(second[paid])};
}

template<class Step>
std::optional<Z> affine_endpoint(const Slice& slice,const Vector& input,mpz_srcptr horizon,Step&& step){
    if(slice.coordinates.size()>24||slice.rows.size()>64)return std::nullopt;
    auto state=gather(slice,input);
    Z remaining=hierarchy_accel::number(horizon);
    for(unsigned i=0;i<6&&mpz_sgn(remaining.v);++i){
        if(auto run=affine_run(slice.rows,state,remaining.v,step)){
            advance_affine(state,*run);
            mpz_sub(remaining.v,remaining.v,run->length.v);
        }else{
            for(const auto& row:slice.rows)step(row,state);
            mpz_sub_ui(remaining.v,remaining.v,1);
        }
    }
    if(!mpz_sgn(remaining.v))return std::move(state[slice.observed]);
    return std::nullopt;
}

template<class Step>
std::optional<BoundedZero> threshold_ray(const Slice& slice,const Vector& input,
                             mpz_srcptr horizon,mpz_srcptr wanted,Step&& step){
    if(slice.coordinates.size()>24||slice.rows.size()>64||mpz_cmp_ui(horizon,64)<0)return std::nullopt;
    const auto paid=slice.observed;
    auto state=gather(slice,input);
    Z at,remaining=hierarchy_accel::number(horizon),distance;
    for(unsigned i=0;i<6&&mpz_sgn(remaining.v);++i){
        if(auto run=affine_run(slice.rows,state,remaining.v,step)){
            const auto& rate=run->slope[paid];
            if(mpz_sgn(rate.v)>0){
                mpz_sub(distance.v,wanted,state[paid].v);
                mpz_cdiv_q(distance.v,distance.v,rate.v);
                if(mpz_cmp(distance.v,run->length.v)<=0){
                    mpz_add(at.v,at.v,distance.v);
                    return BoundedZero{BoundedStatus::found,std::move(at)};
                }
            }
            advance_affine(state,*run);
            mpz_add(at.v,at.v,run->length.v);
            mpz_sub(remaining.v,remaining.v,run->length.v);
        }else{
            for(const auto& row:slice.rows)step(row,state);
            mpz_add_ui(at.v,at.v,1);
            mpz_sub_ui(remaining.v,remaining.v,1);
            if(mpz_cmp(state[paid].v,wanted)>=0)return BoundedZero{BoundedStatus::found,std::move(at)};
        }
    }
    if(!mpz_sgn(remaining.v))return BoundedZero{BoundedStatus::up_to,std::move(at)};
    return std::nullopt;
}

template<class Step>
std::optional<BoundedZero> sample_ray(const Slice& slice,const Vector& input,
             const hierarchy_accel::Support& orbit,mpz_srcptr horizon,Step&& step){
    if(slice.coordinates.size()>24||slice.rows.size()>64)return std::nullopt;
    auto state=gather(slice,input);
    Z at,remaining=hierarchy_accel::number(horizon);
    for(unsigned i=0;i<16&&mpz_sgn(remaining.v);++i){
        if(auto run=affine_run(slice.rows,state,remaining.v,step)){
            const auto paid=slice.observed;
            hierarchy_accel::Clock clock;
            clock.stride=run->slope[paid];
            mpz_add(clock.start.v,state[paid].v,clock.stride.v);
            clock.cap=state[paid];
            mpz_addmul(clock.cap.v,clock.stride.v,run->length.v);
            if(auto hit=hierarchy_accel::sampled_zero(clock,orbit,run->length.v)){
                mpz_add(hit->v,hit->v,at.v);
                return BoundedZero{BoundedStatus::found,std::move(*hit)};
            }
            advance_affine(state,*run);
            mpz_add(at.v,at.v,run->length.v);
            mpz_sub(remaining.v,remaining.v,run->length.v);
        }else{
            for(const auto& row:slice.rows)step(row,state);
            mpz_add_ui(at.v,at.v,1);
            mpz_sub_ui(remaining.v,remaining.v,1);
            if(zero_at(orbit,state[slice.observed].v))return BoundedZero{BoundedStatus::found,std::move(at)};
        }
    }
    if(!mpz_sgn(remaining.v))return BoundedZero{BoundedStatus::up_to,std::move(at)};
    return std::nullopt;
}

} // namespace d0::hierarchy_clock

#endif
