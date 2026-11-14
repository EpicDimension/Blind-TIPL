#ifndef PID_L0_CORE_BOUND_HPP
#define PID_L0_CORE_BOUND_HPP
#include <gmp.h>
#include <cstddef>

namespace d0::core_bound {
enum Choice { fallback=0, binonly=1, boxonly=2 };
struct Value {
    mpz_t v;
    Value(){mpz_init(v);}
    ~Value(){mpz_clear(v);}
    Value(const Value&)=delete;
    Value& operator=(const Value&)=delete;
};
/* CORE weights are positive on every nonzero consumed flag. The high bits of
   those flags may hold other derived facts. Return only a sufficient choice:
   the caller otherwise keeps its existing exact min(box,binomial). */
template<class Weights,class Flags>
inline Choice choice(const Weights& weights,const Flags& consumed,
                     std::size_t count,mpz_srcptr fuel){
    if(count<3||count>64||mpz_sizeinbase(fuel,2)<4096)return fallback;
    Value fact,twice,weighted,probe;
    mpz_fac_ui(fact.v,static_cast<unsigned long>(count));
    mpz_mul_2exp(twice.v,fact.v,1);mpz_set_ui(weighted.v,1);
    for(std::size_t j=0;j<weights.size();++j)if(consumed[j]){
        mpz_mul(weighted.v,weighted.v,weights[j].v);
        if(mpz_cmp(weighted.v,twice.v)>=0)break;
    }
    mpz_mul_2exp(probe.v,weighted.v,1);
    /* prod(1+a/H)<=1/(1-sum(a)/H): compare bounds without forming them. */
    if(mpz_cmp(probe.v,fact.v)<=0&&
       mpz_cmp_ui(fuel,static_cast<unsigned long>(count*(count+1)))>=0)return binonly;
    if(mpz_cmp(weighted.v,twice.v)<0)return fallback;
    mpz_set_ui(probe.v,0);
    for(std::size_t j=0;j<weights.size();++j)if(consumed[j])mpz_add(probe.v,probe.v,weights[j].v);
    mpz_mul_2exp(probe.v,probe.v,1);
    return mpz_cmp(fuel,probe.v)>=0?boxonly:fallback;
}
}
#endif
