/* Same driver links against frozen/current Engine implementations. Timings
   exclude parsing, modular checking and process communication. */
#include "d0.hpp"
#include <chrono>
#include <iostream>
#include <stdexcept>
using Clock=std::chrono::steady_clock;
static double ns(Clock::time_point a,Clock::time_point b){return std::chrono::duration<double,std::nano>(b-a).count();}
static unsigned long digest(const d0::Matrix& matrix,unsigned long prime){unsigned long out=0;for(const auto& v:matrix.a)out=(out*257+mpz_fdiv_ui(v.v,prime))%prime;return out;}
int main(){try{std::size_t n,repetitions;std::string exponent;
    while(std::cin>>n>>exponent>>repetitions){if(!n||n>64||!repetitions)throw std::invalid_argument("case shape");
        d0::Matrix matrix;matrix.n=n;matrix.a.resize(n*n);for(auto& value:matrix.a){std::string text;std::cin>>text;if(mpz_set_str(value.v,text.c_str(),10)||mpz_sgn(value.v)<0)throw std::invalid_argument("coefficient");}
        d0::Z count(exponent);d0::Vector input(n);for(std::size_t i=0;i<n;++i)mpz_set_ui(input[i].v,static_cast<unsigned long>(i+1));
        auto start=Clock::now();d0::Engine engine;auto handle=engine.from_matrix(matrix);auto cooked=Clock::now();
        auto result=engine.power(handle.id,count.v);auto powered=Clock::now();
        std::size_t bits=0;for(const auto& value:result.a)bits=std::max(bits,static_cast<std::size_t>(mpz_sizeinbase(value.v,2)));
        unsigned long checks[3]={digest(result,1000003),digest(result,1000033),digest(result,1000037)};
        auto prepared=engine.apply(handle.id,input,count.v);auto warm=Clock::now();
        for(std::size_t i=0;i<repetitions;++i){auto value=engine.apply(handle.id,input,count.v);if(value.size()!=prepared.size())throw std::logic_error("size");}
        auto ended=Clock::now();auto stats=engine.stats();
        std::cout.precision(17);std::cout<<"{\"cook_ns\":"<<ns(start,cooked)<<",\"power_ns\":"<<ns(cooked,powered)<<",\"hot_apply_ns\":"<<ns(warm,ended)/static_cast<double>(repetitions)<<",\"bits\":"<<bits<<",\"products\":"<<stats.matrix_products<<",\"digest\":["<<checks[0]<<','<<checks[1]<<','<<checks[2]<<"]}"<<std::endl;
    }return 0;}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}}
