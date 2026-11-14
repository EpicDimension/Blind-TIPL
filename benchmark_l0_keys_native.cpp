/* Cache-hit timings with large exact PID/exponent keys. No IPC in clock. */
#include "d0.hpp"
#include <chrono>
#include <iostream>
#include <stdexcept>
#include <string>
int main(){try{char mode;std::string parameter;std::size_t repetitions;while(std::cin>>mode>>parameter>>repetitions){if(!repetitions)throw std::invalid_argument("repetitions");d0::Engine engine;double elapsed=0;std::size_t bits=0,width=0;
    if(mode=='P'){bits=std::stoull(parameter);if(bits<2||bits>65537)throw std::invalid_argument("bits");d0::Z t;mpz_setbit(t.v,static_cast<mp_bitcnt_t>(bits-1));mpz_add_ui(t.v,t.v,123);d0::Matrix a;a.n=4;a.a.resize(16);for(std::size_t i=0;i<4;++i)mpz_set_ui(a.a[i*4+(i<3?(i+2)%3:i)].v,1);auto handle=engine.from_matrix(a);auto expected=engine.power(handle.id,t.v);d0::Matrix result;
        auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)result=engine.power(handle.id,t.v);elapsed=std::chrono::duration<double,std::nano>(std::chrono::steady_clock::now()-start).count();for(std::size_t i=0;i<16;++i)if(mpz_cmp(result.a[i].v,expected.a[i].v))throw std::logic_error("power changed");width=4;
    }else if(mode=='G'){bits=std::stoull(parameter);if(bits<2||bits>65537)throw std::invalid_argument("bits");d0::Z t;mpz_setbit(t.v,static_cast<mp_bitcnt_t>(bits-1));mpz_add_ui(t.v,t.v,123);d0::Z pid(82904ul),mask(3ul);pid_limits limits={};limits.mask=(1u<<PID_DEPTH)|(1u<<PID_DELTAS);auto handle=engine.cook(pid.v,&limits);if(!handle.guarded)throw std::logic_error("guarded fixture");auto expected=engine.power_for(handle.id,mask.v,t.v);d0::Matrix result;
        auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)result=engine.power_for(handle.id,mask.v,t.v);elapsed=std::chrono::duration<double,std::nano>(std::chrono::steady_clock::now()-start).count();for(std::size_t i=0;i<result.a.size();++i)if(mpz_cmp(result.a[i].v,expected.a[i].v))throw std::logic_error("guarded power changed");width=4;
    }else if(mode=='A'){d0::Z pid(parameter);bits=mpz_sizeinbase(pid.v,2);pid_limits limits={};limits.mask=1u<<PID_DEPTH;auto expected=engine.analyze(pid.v,&limits);d0::Analysis result;
        auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)result=engine.analyze(pid.v,&limits);elapsed=std::chrono::duration<double,std::nano>(std::chrono::steady_clock::now()-start).count();if(result.id!=expected.id||result.width!=expected.width)throw std::logic_error("PID changed");width=result.width;
        mpz_neg(pid.v,pid.v);bool rejected=false;try{engine.analyze(pid.v,&limits);}catch(const std::invalid_argument&){rejected=true;}if(!rejected)throw std::logic_error("negative PID aliased cached positive PID");
    }else throw std::invalid_argument("mode");
    std::cout.precision(17);std::cout<<"{\"mode\":\""<<mode<<"\",\"bits\":"<<bits<<",\"width\":"<<width<<",\"repetitions\":"<<repetitions<<",\"ns_per_query\":"<<elapsed/static_cast<double>(repetitions)<<"}"<<std::endl;
}return 0;}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
