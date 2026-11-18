#include "positive_fir.hpp"
#include <iostream>
#include <random>
#include <string>
namespace d0 {
Z::Z(){mpz_init(v);}Z::Z(unsigned long n){mpz_init_set_ui(v,n);}Z::Z(const std::string&s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::invalid_argument("integer");}
Z::Z(const Z&x){mpz_init_set(v,x.v);}Z::Z(Z&&x)noexcept{mpz_init(v);mpz_swap(v,x.v);}Z::~Z(){mpz_clear(v);}Z&Z::operator=(const Z&x){if(this!=&x)mpz_set(v,x.v);return *this;}Z&Z::operator=(Z&&x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string s(mpz_sizeinbase(v,10)+2,'\0');mpz_get_str(&s[0],10,v);s.resize(std::char_traits<char>::length(s.c_str()));return s;}
}
int main(){using namespace pid_positive_fir;std::mt19937_64 rng(2026102261);std::size_t checks=0;
    for(unsigned c=0;c<600;++c){auto h=std::size_t(1+rng()%20),passive=std::size_t(rng()%6),n=h+passive;d0::Matrix m;m.n=n+1;m.a=V(m.n*m.n);for(std::size_t j=0;j<h;++j)mpz_set_ui(m.a[j].v,static_cast<unsigned long>(rng()%3));if(zero(m.a[h-1]))mpz_set_ui(m.a[h-1].v,1);for(std::size_t i=1;i<h;++i)mpz_set_ui(m.a[i*m.n+i-1].v,1);
        for(std::size_t i=h;i<n;++i){mpz_set_ui(m.a[i*m.n+i].v,2);mpz_set_ui(m.a[i*m.n].v,1);}for(std::size_t j=0;j<h;++j)mpz_set_ui(m.a[n*m.n+j].v,static_cast<unsigned long>(1+rng()%3));mpz_set_ui(m.a.back().v,1);
        auto profile=Clock::recognize(m,n,0,1);if(!profile||profile->indices.size()!=h)return 2;V values(n);for(auto&x:values)mpz_set_ui(x.v,static_cast<unsigned long>(rng()%8));V state=values;Z total;std::vector<Z>totals{Z()};for(unsigned t=0;t<100;++t){for(std::size_t j=0;j<n;++j)mpz_addmul(total.v,m.a[n*m.n+j].v,state[j].v);totals.push_back(total);V next(n);for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j)mpz_addmul(next[i].v,m.a[i*m.n+j].v,state[j].v);state=std::move(next);}
        for(unsigned long cap0:{1ul,7ul,255ul,65535ul}){Z cap(cap0);for(unsigned long t:{0ul,1ul,2ul,7ul,17ul,63ul,100ul}){auto got=profile->debit(values,Z(t),cap);auto expected=totals[t];clip(expected,cap);if(mpz_cmp(got.v,expected.v))return 3;++checks;}for(unsigned long limit0:{0ul,1ul,7ul,100ul}){std::optional<Z>expected;for(std::size_t t=0;t<=limit0;++t)if(mpz_cmp(totals[t].v,cap.v)>=0){expected=Z(std::to_string(t));break;}auto got=profile->first_crossing(values,cap,Z(limit0));if(bool(got)!=bool(expected)||(got&&mpz_cmp(got->v,expected->v)))return 4;++checks;}}
    }
    // Exact periodic crossing and a horizon with thousands of bits.
    d0::Matrix m;m.n=10;m.a=V(100);mpz_set_ui(m.a[8].v,1);for(std::size_t i=1;i<9;++i)mpz_set_ui(m.a[i*10+i-1].v,1);mpz_set_ui(m.a[90].v,1);mpz_set_ui(m.a[99].v,1);auto p=Clock::recognize(m,9,0);if(!p)return 5;V x(9);mpz_set_ui(x[0].v,3);Z fuel,limit,expected,one(1ul);mpz_setbit(fuel.v,4096);mpz_add_ui(fuel.v,fuel.v,17);mpz_setbit(limit.v,8192);mpz_sub_ui(expected.v,fuel.v,1);mpz_fdiv_q_ui(expected.v,expected.v,3);mpz_mul_ui(expected.v,expected.v,9);mpz_add_ui(expected.v,expected.v,1);auto got=p->first_crossing(x,fuel,limit);if(!got||mpz_cmp(got->v,expected.v))return 6;
    std::cout<<"{\"status\":\"PASS\",\"cases\":600,\"checks\":"<<checks+1<<"}\n";return 0;
}
