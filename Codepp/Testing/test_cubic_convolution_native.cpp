/* Independent signed Toom-3 oracle; no Engine or cache dependencies. */
#include "cubic_convolution.hpp"
#include <iostream>
#include <random>
#include <stdexcept>
namespace d0 {
Z::Z(){mpz_init(v);} Z::Z(unsigned long n){mpz_init_set_ui(v,n);}
Z::Z(const std::string&s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::invalid_argument("integer");}
Z::Z(const Z&x){mpz_init_set(v,x.v);} Z::Z(Z&&x)noexcept{mpz_init(v);mpz_swap(v,x.v);} Z::~Z(){mpz_clear(v);}
Z& Z::operator=(const Z&x){mpz_set(v,x.v);return *this;} Z& Z::operator=(Z&&x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string out(mpz_sizeinbase(v,10)+3,'\0');mpz_get_str(&out[0],10,v);out.resize(std::char_traits<char>::length(out.c_str()));return out;}
}
int main(){
 using d0::Z;std::mt19937_64 rng(202610220113);std::size_t queries=0;
 for(std::size_t bits:{std::size_t(1),std::size_t(16),std::size_t(257),std::size_t(4096),std::size_t(16384),std::size_t(16385),std::size_t(65536)}){
  for(unsigned trial=0;trial<160;++trial){std::array<Z,3>a,b;
   for(auto*row:{&a,&b})for(auto&value:*row){
    for(std::size_t j=0;j<bits;j+=64){mpz_mul_2exp(value.v,value.v,64);const auto x=rng();mpz_add_ui(value.v,value.v,static_cast<unsigned long>(x>>32));mpz_mul_2exp(value.v,value.v,32);mpz_add_ui(value.v,value.v,static_cast<unsigned long>(x&0xffffffffu));}
    mpz_fdiv_r_2exp(value.v,value.v,static_cast<mp_bitcnt_t>(bits));if(rng()&1)mpz_neg(value.v,value.v);if(trial%19==0)mpz_set_ui(value.v,0);
   }
   for(bool square:{false,true}){const auto&rhs=square?a:b;std::array<Z,5>expected;
    for(std::size_t i=0;i<3;++i)for(std::size_t j=0;j<3;++j)mpz_addmul(expected[i+j].v,a[i].v,rhs[j].v);
    const auto got=square?d0::cubic_convolution::product<true>(a,a):d0::cubic_convolution::product<false>(a,b);
    for(std::size_t j=0;j<5;++j)if(mpz_cmp(expected[j].v,got[j].v))throw std::runtime_error("Toom differs from direct convolution");++queries;
   }
  }
 }
 std::cout<<"PASS "<<queries<<" signed convolutions\n";
}
