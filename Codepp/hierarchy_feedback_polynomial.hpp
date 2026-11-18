#ifndef PID_HIERARCHY_FEEDBACK_POLYNOMIAL_HPP
#define PID_HIERARCHY_FEEDBACK_POLYNOMIAL_HPP

#include "d0.hpp"
#include <utility>

namespace d0::hierarchy_feedback {

inline void quadratic_at(mpz_ptr out,mpz_srcptr a,mpz_srcptr b,mpz_srcptr c,mpz_srcptr k){
    Z value;
    mpz_mul(value.v,b,k);
    mpz_add(value.v,value.v,a);
    if(mpz_sgn(c)){
        Z choose;
        mpz_sub_ui(choose.v,k,1);
        mpz_mul(choose.v,choose.v,k);
        mpz_fdiv_q_2exp(choose.v,choose.v,1);
        mpz_addmul(value.v,c,choose.v);
    }
    mpz_set(out,value.v);
}

inline std::optional<Z> quadratic_first_negative(mpz_srcptr a,mpz_srcptr b,mpz_srcptr c,mpz_srcptr last){
    if(mpz_sgn(a)<0)return Z();
    const auto slope=mpz_sgn(b),curve=mpz_sgn(c);
    if(!mpz_sgn(last)||(slope>=0&&curve>=0))return std::nullopt;
    Z high,low,work;
    if(!curve){
        mpz_neg(work.v,b);
        mpz_fdiv_q(high.v,a,work.v);
        mpz_add_ui(high.v,high.v,1);
        return mpz_cmp(high.v,last)<=0?std::optional<Z>(std::move(high)):std::nullopt;
    }
    mpz_set(high.v,last);
    if(curve>0){
        // The forward difference is b+c*k. Test the first minimum.
        mpz_neg(work.v,b);
        mpz_cdiv_q(work.v,work.v,c);
        if(mpz_cmp(work.v,high.v)<0)mpz_set(high.v,work.v);
    }
    quadratic_at(work.v,a,b,c,high.v);
    if(mpz_sgn(work.v)>=0)return std::nullopt;
    // On this interval the negative values form a suffix. For a concave
    // polynomial this follows from p(0)>=0, and for a convex one we stop
    // at the minimum.
    Z mid;
    while(true){
        mpz_sub(work.v,high.v,low.v);
        if(mpz_cmp_ui(work.v,1)<=0)break;
        mpz_add(mid.v,low.v,high.v);
        mpz_fdiv_q_2exp(mid.v,mid.v,1);
        quadratic_at(work.v,a,b,c,mid.v);
        mpz_set(mpz_sgn(work.v)<0?high.v:low.v,mid.v);
    }
    return high;
}

inline bool quadratic_fence(mpz_ptr last,mpz_srcptr a,mpz_srcptr b,mpz_srcptr c){
    if(mpz_sgn(a)<0)return false;
    if(const auto failure=quadratic_first_negative(a,b,c,last))mpz_sub_ui(last,failure->v,1);
    return true;
}

inline std::optional<Z> quadratic_zero(mpz_srcptr a,mpz_srcptr b,mpz_srcptr c,mpz_srcptr last){
    // The caller has certified nonnegative states and checked boundary 0.
    if(mpz_sgn(a)<=0)return std::nullopt;
    Z threshold;
    mpz_sub_ui(threshold.v,a,1);
    return quadratic_first_negative(threshold.v,b,c,last);
}

} // namespace d0::hierarchy_feedback

#endif
