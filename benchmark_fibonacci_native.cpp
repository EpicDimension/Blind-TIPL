/* Paired cold/new-exponent/hot benchmark and an independent signed oracle. */
#include "small_power.hpp"
#include <chrono>
#include <iostream>
#include <random>
#include <stdexcept>
using Clock=std::chrono::steady_clock;
static double ns(Clock::time_point a,Clock::time_point b){return std::chrono::duration<double,std::nano>(b-a).count();}
static unsigned long digest(const d0::Matrix& m,unsigned long prime){unsigned long out=0;for(const auto& v:m.a)out=(out*257+mpz_fdiv_ui(v.v,prime))%prime;return out;}
static void same(const d0::Vector& a,const d0::Vector& b){if(!d0::small_power::detail::same(a,b))throw std::logic_error("Fibonacci coefficient mismatch");}
static d0::Vector ordinary_power(const d0::Vector& modulus,unsigned long exponent){
    const auto n=modulus.size();auto out=d0::small_power::detail::unit(n,0),power=d0::small_power::detail::unit(n,1);
    while(exponent){if(exponent&1)out=d0::small_power::multiply_mod(out,power,modulus);exponent>>=1;if(exponent)power=d0::small_power::multiply_mod(power,power,modulus);}return out;
}
static int check(){
    std::mt19937_64 random(2026102201);std::size_t checks=0;
    for(long root_value: {-1l,0l,1l,2l,3l,257l}){
        d0::Z root,divisor;mpz_set_si(root.v,root_value);d0::fibonacci_power::denominator(divisor,root);
        d0::Vector modulus(3);mpz_neg(modulus[0].v,root.v);mpz_ui_sub(modulus[1].v,1,root.v);mpz_add_ui(modulus[2].v,root.v,1);
        for(unsigned bits: {1u,8u,64u,257u})for(unsigned rep=0;rep<50;++rep){d0::Vector a(3),b(3);for(auto* row:{&a,&b})for(auto& z:*row){for(unsigned offset=0;offset<bits;offset+=32){mpz_mul_2exp(z.v,z.v,32);mpz_add_ui(z.v,z.v,static_cast<unsigned long>(random()&0xfffffffful));}mpz_fdiv_r_2exp(z.v,z.v,bits);if(random()&1)mpz_neg(z.v,z.v);}
            auto got=d0::fibonacci_power::product(a,b,root,divisor);same(d0::Vector(got.begin(),got.end()),d0::small_power::multiply_mod(a,b,modulus));++checks;}
        std::vector<d0::Vector> ladder{d0::small_power::detail::unit(3,1)};
        for(unsigned long t=0;t<97;++t){d0::Z exponent(t);same(d0::small_power::coefficients(modulus,ladder,exponent.v),ordinary_power(modulus,t));++checks;}
        for(unsigned long t: {257ul,4096ul,65536ul,65537ul}){d0::Z exponent(t);same(d0::small_power::coefficients(modulus,ladder,exponent.v),ordinary_power(modulus,t));++checks;}
        for(std::size_t bit=0;bit<ladder.size();++bit){same(ladder[bit],ordinary_power(modulus,1ul<<bit));++checks;}
    }
    d0::Vector modulus{d0::Z(1ul),d0::Z(1ul)};std::vector<d0::Vector> ladder{d0::small_power::detail::unit(2,1)};
    for(unsigned long t=0;t<1024;++t){d0::Z exponent(t);same(d0::small_power::coefficients(modulus,ladder,exponent.v),ordinary_power(modulus,t));++checks;}
    std::cout<<"{\"status\":\"PASS\",\"checks\":"<<checks<<"}"<<std::endl;return 0;
}
int main(int argc,char** argv){try{if(argc==2&&std::string(argv[1])=="--check")return check();std::size_t n,repetitions;std::string exponent;
    while(std::cin>>n>>exponent>>repetitions){if(n<2||n>16||!repetitions)throw std::invalid_argument("shape");d0::Matrix matrix;matrix.n=n;matrix.a.resize(n*n);for(auto& value:matrix.a){std::string text;std::cin>>text;if(mpz_set_str(value.v,text.c_str(),10)||mpz_sgn(value.v)<0)throw std::invalid_argument("coefficient");}
        d0::Z count(exponent),next;mpz_add_ui(next.v,count.v,137);d0::Vector input(n);for(std::size_t i=0;i<n;++i)mpz_set_ui(input[i].v,static_cast<unsigned long>(i+1));
        auto start=Clock::now();d0::Engine engine;auto handle=engine.from_matrix(matrix);auto cooked=Clock::now();auto result=engine.power(handle.id,count.v);auto powered=Clock::now();
        unsigned long checks[3]={digest(result,1000003),digest(result,1000033),digest(result,1000037)};auto begin_next=Clock::now();auto second=engine.power(handle.id,next.v);auto end_next=Clock::now();unsigned long checks2[3]={digest(second,1000003),digest(second,1000033),digest(second,1000037)};
        engine.apply(handle.id,input,count.v);auto warm=Clock::now();for(std::size_t i=0;i<repetitions;++i)engine.apply(handle.id,input,count.v);auto ended=Clock::now();
        std::cout.precision(17);std::cout<<"{\"cook_ns\":"<<ns(start,cooked)<<",\"power_ns\":"<<ns(cooked,powered)<<",\"new_ns\":"<<ns(begin_next,end_next)<<",\"hot_ns\":"<<ns(warm,ended)/static_cast<double>(repetitions)<<",\"digest\":["<<checks[0]<<','<<checks[1]<<','<<checks[2]<<"],\"next_digest\":["<<checks2[0]<<','<<checks2[1]<<','<<checks2[2]<<"]}"<<std::endl;
    }return 0;}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}}
