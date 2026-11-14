#ifndef PID_CUBIC_CONVOLUTION_HPP
#define PID_CUBIC_CONVOLUTION_HPP
#include "d0.hpp"
#include <array>
namespace d0 {namespace cubic_convolution {
/* Five exact products at 0, 1, -1, 2 and infinity. Signed interpolation
   divisions are exact. Small or sparse triples keep the ordinary kernel. */
template<bool Square=false,class T>inline bool large(const T&a){return mpz_size(a[0].v)>(Square?16384:8192)/GMP_NUMB_BITS&&mpz_size(a[1].v)>(Square?16384:8192)/GMP_NUMB_BITS&&mpz_size(a[2].v)>(Square?16384:8192)/GMP_NUMB_BITS;}
template<bool Square,class A,class B>inline std::array<Z,5> product(const A&a,const B&b){
 std::array<Z,5> out;Z left,right,odd;
 mpz_mul(out[0].v,a[0].v,b[0].v);mpz_mul(out[4].v,a[2].v,b[2].v);
 mpz_add(left.v,a[0].v,a[2].v);mpz_add(left.v,left.v,a[1].v);
 if constexpr(Square)mpz_mul(out[1].v,left.v,left.v);else{mpz_add(right.v,b[0].v,b[2].v);mpz_add(right.v,right.v,b[1].v);mpz_mul(out[1].v,left.v,right.v);}
 mpz_submul_ui(left.v,a[1].v,2);
 if constexpr(Square)mpz_mul(out[2].v,left.v,left.v);else{mpz_submul_ui(right.v,b[1].v,2);mpz_mul(out[2].v,left.v,right.v);}
 mpz_add(left.v,a[0].v,a[2].v);mpz_addmul_ui(left.v,a[1].v,2);mpz_addmul_ui(left.v,a[2].v,3);
 if constexpr(Square)mpz_mul(out[3].v,left.v,left.v);else{mpz_add(right.v,b[0].v,b[2].v);mpz_addmul_ui(right.v,b[1].v,2);mpz_addmul_ui(right.v,b[2].v,3);mpz_mul(out[3].v,left.v,right.v);}
 mpz_sub(odd.v,out[1].v,out[2].v);mpz_fdiv_q_2exp(odd.v,odd.v,1);
 mpz_add(out[2].v,out[1].v,out[2].v);mpz_fdiv_q_2exp(out[2].v,out[2].v,1);mpz_sub(out[2].v,out[2].v,out[0].v);mpz_sub(out[2].v,out[2].v,out[4].v);
 mpz_sub(out[3].v,out[3].v,out[0].v);mpz_submul_ui(out[3].v,out[2].v,4);mpz_submul_ui(out[3].v,out[4].v,16);mpz_fdiv_q_2exp(out[3].v,out[3].v,1);mpz_sub(out[3].v,out[3].v,odd.v);mpz_divexact_ui(out[3].v,out[3].v,3);
 mpz_sub(out[1].v,odd.v,out[3].v);return out;
}
}}
#endif
