#ifndef PID_JORDAN3_POWER_HPP
#define PID_JORDAN3_POWER_HPP
#include "d0.hpp"
#include "numeric_limit.hpp"
#include <array>
#include <limits>
#include <stdexcept>
#include <utility>

namespace d0 { namespace jordan3_power {
using Triple=std::array<Z,3>;
inline void pairs(Z& out,const Z& exponent){
    mpz_sub_ui(out.v,exponent.v,1);mpz_mul(out.v,out.v,exponent.v);mpz_fdiv_q_2exp(out.v,out.v,1);
}
inline Triple row(const Z& root,const Z& root_square,const Z& exponent,const Z& factor){
    Triple out;Z choose;pairs(choose,exponent);
    mpz_sub(out[0].v,choose.v,exponent.v);mpz_add_ui(out[0].v,out[0].v,1);
    mpz_mul(out[0].v,out[0].v,root_square.v);mpz_mul(out[0].v,out[0].v,factor.v);
    mpz_mul_2exp(out[1].v,choose.v,1);mpz_sub(out[1].v,exponent.v,out[1].v);
    mpz_mul(out[1].v,out[1].v,root.v);mpz_mul(out[1].v,out[1].v,factor.v);
    numeric_limit::multiply(out[2].v,choose.v,factor.v);
    numeric_limit::check_coefficients(out);
    return out;
}
inline void power_two(Z& exponent,std::size_t bit){
    if(bit>std::numeric_limits<mp_bitcnt_t>::max())throw std::length_error("Jordan exponent overflow");
    mpz_set_ui(exponent.v,0);mpz_setbit(exponent.v,static_cast<mp_bitcnt_t>(bit));
}
/* Every stored row remains t^(2^bit) modulo (t-root)^3. Only one
   scalar square is needed to extend it; old SQLite rows remain valid. */
template<class ScalarPower>Triple coefficients(const Z& root,mpz_srcptr count,
        std::vector<Triple>& ladder,ScalarPower scalar){
    if(mpz_cmp_ui(count,2)<0){
        if(mpz_sgn(count)<0)throw std::invalid_argument("negative Jordan exponent");
        Triple unit;
        mpz_set_ui(unit[mpz_sgn(count)!=0].v,1);
        return unit;
    }
    const auto highest=mpz_sizeinbase(count,2)-1;Z factor,root_square,exponent,choose;
    mpz_mul(root_square.v,root.v,root.v);
    if(mpz_popcount(root.v)==1||(mpz_cmp_ui(count,4096)<0&&ladder.size()<=highest)){
        mpz_sub_ui(exponent.v,count,2);factor=scalar(root,exponent.v);
    }else{
        if(ladder.empty()){
            Triple base;mpz_set_ui(base[1].v,1);ladder.push_back(std::move(base));
        }
        while(ladder.size()<=highest){
            if(ladder.size()==1){Triple base;mpz_set_ui(base[2].v,1);ladder.push_back(std::move(base));continue;}
            power_two(exponent,ladder.size()-1);pairs(choose,exponent);
            mpz_divexact(factor.v,ladder.back()[2].v,choose.v);
            numeric_limit::multiply(factor.v,factor.v,factor.v);
            numeric_limit::multiply(factor.v,factor.v,root_square.v);
            mpz_mul_2exp(exponent.v,exponent.v,1);ladder.push_back(row(root,root_square,exponent,factor));
        }
        if(mpz_popcount(count)==1){numeric_limit::check_coefficients(ladder[highest]);return ladder[highest];}
        power_two(exponent,highest);pairs(choose,exponent);mpz_divexact(factor.v,ladder[highest][2].v,choose.v);
        for(std::size_t bit=0;bit<highest;++bit)if(mpz_tstbit(count,static_cast<mp_bitcnt_t>(bit))){
            if(bit==0)numeric_limit::multiply(factor.v,factor.v,root.v);
            else if(bit==1)numeric_limit::multiply(factor.v,factor.v,root_square.v);
            else{power_two(exponent,bit);mpz_sub_ui(exponent.v,exponent.v,1);pairs(choose,exponent);
                mpz_divexact(exponent.v,ladder[bit][0].v,choose.v);numeric_limit::multiply(factor.v,factor.v,exponent.v);}
        }
    }
    mpz_set(exponent.v,count);return row(root,root_square,exponent,factor);
}
} }
#endif
