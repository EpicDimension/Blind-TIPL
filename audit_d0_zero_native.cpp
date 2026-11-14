/* Global first-zero audit in the complete L0-D0 numbering space. Independent
   Boolean original-PC execution visits a whole finite orbit, not a T prefix. */
#include "d0.hpp"
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <unordered_map>
#include <vector>
using U=std::uint64_t;
struct Source {std::vector<pid_row> rows;std::size_t width=0;};
static int collect(int kind,const pid_row*row,void*data){auto&s=*static_cast<Source*>(data);if(kind||!row||row->size[0]!=1)return 1;s.rows.push_back(*row);for(unsigned r=0;r<3;++r)for(unsigned j=0;j<row->size[r];++j)s.width=std::max(s.width,static_cast<std::size_t>(row->variable[r][j]+1));return 0;}
static U literal(const Source&s,U mask){for(const auto&row:s.rows){bool enabled=true;for(unsigned j=0;j<row.size[1];++j)if(!(mask&(U(1)<<row.variable[1][j]))){enabled=false;break;}if(!enabled)continue;const U source=U(1)<<row.variable[0][0];if(mask&source){mask&=~source;for(unsigned j=0;j<row.size[2];++j)mask|=U(1)<<row.variable[2][j];}}return mask;}
static void number(d0::Z&out,U x){mpz_import(out.v,1,-1,sizeof x,0,0,&x);}
static U next_random(U&x){x^=x<<13;x^=x>>7;x^=x<<17;return x;}
int main(int argc,char**argv){try{if(argc!=4&&argc!=5)throw std::invalid_argument("usage: audit start end batch [all-mask-width]");const U begin=std::stoull(argv[1]),end=std::stoull(argv[2]),batch=std::stoull(argv[3]);const unsigned exhaustive=argc==5?static_cast<unsigned>(std::stoul(argv[4])):5;if(!begin||begin>end||end>(U(1)<<32)||!batch||exhaustive>16)throw std::invalid_argument("range");
 pid_limits limits={};limits.mask=(1u<<PID_DEPTH)|(1u<<PID_DELTAS);limits.value[PID_DEPTH]=limits.value[PID_DELTAS]=0;
 d0::Z pid,mask,date,horizon;mpz_setbit(horizon.v,4096);mpz_add_ui(horizon.v,horizon.v,31337);
 U done=0,masks=0,queries=0,work=0,never=0,found=0,maxperiod=0,maxprefix=0,maxwidth=0,checksum=0;std::unique_ptr<d0::Engine>engine;auto started=std::chrono::steady_clock::now();
 for(U p=begin;p<end;++p){if(done%batch==0)engine=std::make_unique<d0::Engine>();number(pid,p);Source source;if(pid_decode(pid.v,&limits,collect,&source)||!source.width||source.width>63)throw std::runtime_error("decode "+std::to_string(p));maxwidth=std::max(maxwidth,static_cast<U>(source.width));const U full=(U(1)<<source.width)-1;std::vector<U>inputs;
  if(source.width<=exhaustive){inputs.reserve(static_cast<std::size_t>(full+1));for(U m=0;m<=full;++m)inputs.push_back(m);}
  else{inputs={0,full};for(std::size_t v=0;v<source.width;++v){inputs.push_back(U(1)<<v);inputs.push_back(full^(U(1)<<v));}U state=p^UINT64_C(0x93a51183111d77ad);for(unsigned j=0;j<4;++j)inputs.push_back(next_random(state)&full);std::sort(inputs.begin(),inputs.end());inputs.erase(std::unique(inputs.begin(),inputs.end()),inputs.end());}
  auto handle=engine->cook(pid.v,&limits);
  for(U input:inputs){std::unordered_map<U,std::size_t>positions;positions.reserve(8);std::vector<U>path;path.reserve(8);std::vector<std::size_t>first(source.width,static_cast<std::size_t>(-1));U current=input;
   while(positions.find(current)==positions.end()){positions.emplace(current,path.size());for(std::size_t v=0;v<source.width;++v)if(first[v]==static_cast<std::size_t>(-1)&&!(current&(U(1)<<v)))first[v]=path.size();path.push_back(current);current=literal(source,current);++work;}
   const auto prefix=positions.at(current),period=path.size()-prefix;maxperiod=std::max(maxperiod,static_cast<U>(period));maxprefix=std::max(maxprefix,static_cast<U>(prefix));number(mask,input);
   for(std::size_t v=0;v<source.width;++v){const bool expected=first[v]!=static_cast<std::size_t>(-1);const auto got=engine->first_zero_exact(handle.id,mask.v,v,date);++queries;if(got!=expected||(got&&mpz_cmp_ui(date.v,static_cast<unsigned long>(first[v]))))throw std::runtime_error("zero mismatch "+std::to_string(p)+" mask "+std::to_string(input)+" var "+std::to_string(v));if(got)++found;else++never;checksum=(checksum*257+(got?first[v]+1:0))%1000000007;}
   if(masks%1024==0){d0::Z offset=horizon;mpz_sub_ui(offset.v,offset.v,static_cast<unsigned long>(prefix));const auto phase=static_cast<std::size_t>(mpz_fdiv_ui(offset.v,static_cast<unsigned long>(period)));d0::Z expected;number(expected,path[prefix+phase]);const auto got=engine->mask_after(handle.id,mask.v,horizon.v);++queries;if(mpz_cmp(got.v,expected.v))throw std::runtime_error("huge mask mismatch "+std::to_string(p));}++masks;
  }++done;
  if(done%65536==0)std::cout<<"{\"status\":\"RUNNING\",\"next\":"<<p+1<<",\"count\":"<<done<<",\"masks\":"<<masks<<",\"queries\":"<<queries<<"}"<<std::endl;
 }
 auto elapsed=std::chrono::duration<double>(std::chrono::steady_clock::now()-started).count();std::cout<<"{\"status\":\"PASS\",\"start\":"<<begin<<",\"end\":"<<end<<",\"count\":"<<done<<",\"masks\":"<<masks<<",\"queries\":"<<queries<<",\"oracle_passes\":"<<work<<",\"found\":"<<found<<",\"never\":"<<never<<",\"max_period\":"<<maxperiod<<",\"max_prefix\":"<<maxprefix<<",\"max_width\":"<<maxwidth<<",\"checksum\":"<<checksum<<",\"seconds\":"<<elapsed<<"}"<<std::endl;return 0;
 }catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
