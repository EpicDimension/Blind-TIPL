/* Guarded D0: cooking and hot queries, with no IPC inside the clock. */
#include "d0.hpp"
#include <chrono>
#include <iostream>
#include <stdexcept>
using Clock=std::chrono::steady_clock;
static double ns(Clock::time_point a,Clock::time_point b){return std::chrono::duration<double,std::nano>(b-a).count();}
int main(){try{std::string pid_text;std::size_t width,repetitions,mode;
 while(std::cin>>pid_text>>width>>repetitions>>mode){
  d0::Vector values(width);for(auto&v:values){std::string text;std::cin>>text;v=d0::Z(text);}
  d0::Z pid(pid_text);pid_limits limits={};limits.mask=(1u<<PID_DEPTH)|(1u<<PID_DELTAS);
  d0::Z counts[4]={d0::Z(1ul),d0::Z(2ul),d0::Z(17ul),d0::Z(129ul)};
  auto chosen=[&](std::size_t i)->mpz_srcptr{return counts[mode==0?0:mode==1?i%3:1+i%3].v;};
  auto start=Clock::now();d0::Engine engine;auto handle=engine.cook(pid.v,&limits);auto cooked=Clock::now();
  if(handle.width!=width||!repetitions)throw std::invalid_argument("guarded fixture");
  auto result=engine.apply(handle.id,values,chosen(0));auto first=Clock::now();
  unsigned long checked=0;for(std::size_t i=0;i<3;++i){auto value=engine.apply(handle.id,values,chosen(i));for(auto&v:value)checked=(checked*257+mpz_fdiv_ui(v.v,1000003))%1000033;}auto before=engine.stats();auto warm=Clock::now();
  unsigned long sink=0;for(std::size_t i=0;i<repetitions;++i){result=engine.apply(handle.id,values,chosen(i));for(auto&v:result)sink^=mpz_fdiv_ui(v.v,1000003);}
  auto ended=Clock::now();auto after=engine.stats();
  std::cout.precision(17);std::cout<<"{\"cook_ns\":"<<ns(start,cooked)<<",\"first_ns\":"<<ns(cooked,first)<<",\"hot_ns\":"<<ns(warm,ended)/repetitions<<",\"sink\":"<<sink<<",\"checked\":"<<checked<<",\"guarded\":"<<handle.guarded<<",\"nodes\":"<<after.nodes<<",\"matrices\":"<<after.matrices<<",\"advances\":"<<(after.symbolic_advances-before.symbolic_advances)<<"}"<<std::endl;
 }return 0;}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
