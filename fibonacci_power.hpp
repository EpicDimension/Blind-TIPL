#ifndef PID_FIBONACCI_POWER_HPP
#define PID_FIBONACCI_POWER_HPP
#include "d0.hpp"
#include "numeric_limit.hpp"
#include <array>
#include <utility>

/* Coefficients are constant first. These identities preserve the ordinary
   t^(2^k) ladder modulo t^2-t-1, or (t-c)(t^2-t-1). */
namespace d0 { namespace fibonacci_power {
using Pair=std::pair<Z,Z>;
using Triple=std::array<Z,3>;
inline Pair square(const Z& previous,const Z& following,bool odd){
    Pair out;
    numeric_limit::check_product(following.v,following.v);
    numeric_limit::check_product(previous.v,previous.v);
    mpz_mul(out.second.v,following.v,following.v);
    mpz_mul(out.first.v,previous.v,previous.v);
    mpz_add(out.first.v,out.first.v,out.second.v);
    mpz_mul_ui(out.second.v,out.second.v,5);
    mpz_submul_ui(out.second.v,out.first.v,2);
    if(odd)mpz_sub_ui(out.second.v,out.second.v,2);
    else mpz_add_ui(out.second.v,out.second.v,2);
    numeric_limit::check_integer(out.first.v);numeric_limit::check_integer(out.second.v);
    return out;
}
inline Pair product(const Z& a,const Z& b,const Z& c,const Z& d){
    Pair out;Z ac,bd,left,right;
    numeric_limit::check_product(a.v,c.v);numeric_limit::check_product(b.v,d.v);
    mpz_mul(ac.v,a.v,c.v);mpz_mul(bd.v,b.v,d.v);
    mpz_add(out.first.v,ac.v,bd.v);
    mpz_add(left.v,a.v,b.v);mpz_add(right.v,c.v,d.v);
    mpz_mul(out.second.v,left.v,right.v);mpz_sub(out.second.v,out.second.v,ac.v);
    numeric_limit::check_integer(out.first.v);numeric_limit::check_integer(out.second.v);
    return out;
}
inline void denominator(Z& out,const Z& root){
    mpz_mul(out.v,root.v,root.v);mpz_sub(out.v,out.v,root.v);mpz_sub_ui(out.v,out.v,1);
}
template<class Coefficients> inline Z value(const Coefficients& a,const Z& root){
    Z out;mpz_mul(out.v,a[2].v,root.v);mpz_add(out.v,out.v,a[1].v);
    mpz_mul(out.v,out.v,root.v);mpz_add(out.v,out.v,a[0].v);return out;
}
inline Triple lift(Pair pair,const Z& scalar,const Z& root,const Z& divisor){
    Triple out;mpz_sub(out[2].v,scalar.v,pair.first.v);mpz_submul(out[2].v,root.v,pair.second.v);
    mpz_divexact(out[2].v,out[2].v,divisor.v);
    mpz_sub(out[0].v,pair.first.v,out[2].v);mpz_sub(out[1].v,pair.second.v,out[2].v);
    numeric_limit::check_coefficients(out);
    return out;
}
template<class Coefficients> inline Triple square(const Coefficients& a,const Z& root,const Z& divisor,bool odd){
    Z previous,following,scalar;
    mpz_add(previous.v,a[0].v,a[2].v);mpz_add(following.v,a[1].v,a[2].v);
    if(!mpz_sgn(root.v)){}
    else if(mpz_cmpabs_ui(root.v,1)==0)mpz_set_ui(scalar.v,1);
    else{scalar=value(a,root);numeric_limit::multiply(scalar.v,scalar.v,scalar.v);}
    return lift(square(previous,following,odd),scalar,root,divisor);
}
template<class Left,class Right> inline Triple product(const Left& a,const Right& b,const Z& root,const Z& divisor){
    Z previous_a,following_a,previous_b,following_b;
    mpz_add(previous_a.v,a[0].v,a[2].v);mpz_add(following_a.v,a[1].v,a[2].v);
    mpz_add(previous_b.v,b[0].v,b[2].v);mpz_add(following_b.v,b[1].v,b[2].v);
    auto scalar=value(a,root);auto right=value(b,root);numeric_limit::multiply(scalar.v,scalar.v,right.v);
    return lift(product(previous_a,following_a,previous_b,following_b),scalar,root,divisor);
}
} }
#endif
