#include "l0_core_bound.hpp"
#include <algorithm>
#include <iostream>
#include <random>
#include <stdexcept>
#include <vector>
struct Z {
    mpz_t v;
    explicit Z(unsigned long x=0){mpz_init_set_ui(v,x);}
    Z(const Z&x){mpz_init_set(v,x.v);}
    ~Z(){mpz_clear(v);}
};
using Weights=std::vector<Z>;using Flags=std::vector<unsigned char>;
static void require(bool result,const char*message){if(!result)throw std::runtime_error(message);}
static std::size_t check(mpz_srcptr fuel,const Weights&weights,const Flags&flags){
    std::size_t count=0;for(auto flag:flags)count+=flag!=0;
    Z box(1),bin,axis,top;mpz_add_ui(top.v,fuel,static_cast<unsigned long>(count));mpz_bin_ui(bin.v,top.v,static_cast<unsigned long>(count));
    for(std::size_t j=0;j<weights.size();++j)if(flags[j]){mpz_fdiv_q(axis.v,fuel,weights[j].v);mpz_add_ui(axis.v,axis.v,1);mpz_mul(box.v,box.v,axis.v);}
    auto mode=d0::core_bound::choice(weights,flags,count,fuel);
    if(mode==d0::core_bound::binonly)require(mpz_cmp(bin.v,box.v)<=0,"false simplex choice");
    if(mode==d0::core_bound::boxonly)require(mpz_cmp(box.v,bin.v)<=0,"false box choice");
    require(mode==d0::core_bound::fallback||mode==d0::core_bound::binonly||mode==d0::core_bound::boxonly,"bad mode");
    return 1;
}
int main(){try{
    std::size_t checked=0;std::mt19937_64 rng(202610221731ull);
    for(std::size_t count=1;count<=16;++count)for(unsigned long h=0;h<=128;++h){
        Z fuel(h);Weights weights;Flags flags;
        for(std::size_t j=0;j<count;++j){weights.emplace_back(1+static_cast<unsigned long>(rng()%32));flags.push_back(static_cast<unsigned char>(1+2*(j%4)));}
        checked+=check(fuel.v,weights,flags);
        require(d0::core_bound::choice(weights,flags,count,fuel.v)==d0::core_bound::fallback,"small fuel left original path");
    }
    for(unsigned bits:{4094u,4095u,4096u,8192u})for(std::size_t count:{3u,4u,8u,16u,64u})for(unsigned mode=0;mode<4;++mode){
        Z fuel;mpz_setbit(fuel.v,bits);mpz_add_ui(fuel.v,fuel.v,17);Weights weights;Flags flags;
        for(std::size_t j=0;j<count;++j){weights.emplace_back(mode==0?1:mode==1?(j+1==count?2:1):mode==2?static_cast<unsigned long>(j+2):static_cast<unsigned long>(j+1));flags.push_back(static_cast<unsigned char>(1+2*(j%4)));}
        // Unconsumed weights and arbitrary packed source flags do not enter
        // either the potential dimension or its product/sum.
        weights.emplace_back(0);mpz_setbit(weights.back().v,32768);flags.push_back(0);
        checked+=check(fuel.v,weights,flags);
        if(bits<4095)require(d0::core_bound::choice(weights,flags,count,fuel.v)==d0::core_bound::fallback,"threshold changed");
        if(bits>=4095&&mode==0)require(d0::core_bound::choice(weights,flags,count,fuel.v)==d0::core_bound::binonly,"unit weights not recognized");
    }
    for(unsigned trial=0;trial<160;++trial){
        Z fuel;mpz_setbit(fuel.v,4095+static_cast<mp_bitcnt_t>(rng()%64));mpz_add_ui(fuel.v,fuel.v,17);Weights weights;Flags flags;
        auto count=3+static_cast<std::size_t>(rng()%14);
        for(std::size_t j=0;j<count;++j){weights.emplace_back(1+static_cast<unsigned long>(rng()%32));if(trial%5==0&&j==0)mpz_setbit(weights.back().v,8192);flags.push_back(static_cast<unsigned char>(1+2*(j%4)));}
        checked+=check(fuel.v,weights,flags);
    }
    Z huge;mpz_setbit(huge.v,8192);Weights wide;Flags flags;
    for(unsigned j=0;j<65;++j){wide.emplace_back(1);flags.push_back(7);}
    require(d0::core_bound::choice(wide,flags,65,huge.v)==d0::core_bound::fallback,"count cap changed");
    std::cout<<"PASS "<<checked<<" exact min-bound comparisons\n";return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
