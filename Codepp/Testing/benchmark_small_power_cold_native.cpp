/* Averages many independent cooks/powers inside the worker's clock. */
#include "d0.hpp"
#include <chrono>
#include <iostream>
#include <stdexcept>
static unsigned long digest(const d0::Matrix& matrix,unsigned long prime){unsigned long out=0;for(const auto& value:matrix.a)out=(out*257+mpz_fdiv_ui(value.v,prime))%prime;return out;}
int main(){try{std::size_t n,repetitions;std::string text;while(std::cin>>n>>text>>repetitions){if(n<4||n>16||!repetitions||repetitions>65536)throw std::invalid_argument("shape");d0::Z exponent(text);d0::Matrix matrix;matrix.n=n;matrix.a.resize(n*n);for(auto& value:matrix.a){std::cin>>text;if(mpz_set_str(value.v,text.c_str(),10)||mpz_sgn(value.v)<0)throw std::invalid_argument("coefficient");}
    double cooking=0,powering=0;d0::Matrix last;
    for(std::size_t k=0;k<repetitions;++k){const auto start=std::chrono::steady_clock::now();d0::Engine engine;auto handle=engine.from_matrix(matrix);const auto cooked=std::chrono::steady_clock::now();auto result=engine.power(handle.id,exponent.v);const auto powered=std::chrono::steady_clock::now();cooking+=std::chrono::duration<double,std::nano>(cooked-start).count();powering+=std::chrono::duration<double,std::nano>(powered-cooked).count();last=std::move(result);}
    std::cout.precision(17);std::cout<<"{\"cook_ns\":"<<cooking/repetitions<<",\"power_ns\":"<<powering/repetitions<<",\"digest\":["<<digest(last,1000003)<<','<<digest(last,1000033)<<','<<digest(last,1000037)<<"]}"<<std::endl;
}return 0;}catch(const std::exception& error){std::cerr<<error.what()<<'\n';return 1;}}
