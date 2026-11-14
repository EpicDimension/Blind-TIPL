/* Exhaustive PID-band regression against an independent original-PC literal
   oracle. Fresh Engine batches bound the validation process's own metadata. */
#include "d0.hpp"
#include <chrono>
#include <cstdint>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
using U=std::uint64_t;
struct Source {std::vector<pid_row> rows;std::size_t width=0;};
static int collect(int kind,const pid_row* row,void* context){auto& source=*static_cast<Source*>(context);if(kind||!row)return 1;source.rows.push_back(*row);for(unsigned r=0;r<3;++r)for(unsigned j=0;j<row->size[r];++j)source.width=std::max(source.width,static_cast<std::size_t>(row->variable[r][j]+1));return 0;}
static U random64(U& state){state^=state<<13;state^=state>>7;state^=state<<17;return state;}
static void literal(const std::vector<pid_row>& rows,d0::Vector& x){d0::Z amount;for(const auto& row:rows){bool enabled=true;for(unsigned j=0;j<row.size[1];++j)if(!mpz_sgn(x[row.variable[1][j]].v)){enabled=false;break;}if(!enabled)continue;auto chosen=row.variable[0][0];if(row.size[0]==2&&mpz_cmp(x[row.variable[0][1]].v,x[chosen].v)<0)chosen=row.variable[0][1];mpz_set(amount.v,x[chosen].v);for(unsigned j=0;j<row.size[0];++j)mpz_sub(x[row.variable[0][j]].v,x[row.variable[0][j]].v,amount.v);for(unsigned j=0;j<row.size[2];++j)mpz_add(x[row.variable[2][j]].v,x[row.variable[2][j]].v,amount.v);}}
static bool equal(const d0::Vector&a,const d0::Vector&b){if(a.size()!=b.size())return false;for(std::size_t i=0;i<a.size();++i)if(mpz_cmp(a[i].v,b[i].v))return false;return true;}
int main(int argc,char** argv){try{if(argc!=4&&argc!=5)throw std::invalid_argument("usage: audit start end batch [horizon]");const unsigned long fixed_horizon=argc==5?std::stoul(argv[4]):0;if(argc==5&&!fixed_horizon)throw std::invalid_argument("zero horizon");const U begin=std::stoull(argv[1]),end=std::stoull(argv[2]),batch=std::stoull(argv[3]);if(!begin||begin>end||end>(U(1)<<32)||!batch)throw std::invalid_argument("invalid band");
    pid_limits limits={};limits.mask=1u<<PID_DEPTH;limits.value[PID_DEPTH]=0;d0::Z pid,count;auto started=std::chrono::steady_clock::now();U done=0,queries=0,oracle_passes=0,found=0,never=0,complete=0,checksum=0;std::unique_ptr<d0::Engine> engine;
    for(U number=begin;number<end;++number){if(done%batch==0)engine=std::make_unique<d0::Engine>();mpz_import(pid.v,1,-1,sizeof number,0,0,&number);Source source;if(pid_decode(pid.v,&limits,collect,&source))throw std::runtime_error("decode "+std::to_string(number));
        d0::Vector input(source.width);U state=number^0x91e10da5c79e7b1dULL;for(std::size_t v=0;v<input.size();++v){auto value=1+random64(state)%17;if((number&3)==0&&random64(state)%4==0)value=0;mpz_set_ui(input[v].v,static_cast<unsigned long>(value));if(number%4096==1&&value)mpz_setbit(input[v].v,256);}
        const std::size_t stop=static_cast<std::size_t>((number>>4)%source.width);unsigned long horizon=17+static_cast<unsigned long>(number%3)*8;if(number%4096==1)horizon=129;if(fixed_horizon)horizon=fixed_horizon;mpz_set_ui(count.v,horizon);
        auto target=input,stopped=input;unsigned long first=mpz_sgn(input[stop].v)?horizon+1:0;
        for(unsigned long t=1;t<=horizon;++t){auto previous=fixed_horizon?target:d0::Vector{};literal(source.rows,target);++oracle_passes;if(first>horizon&&!mpz_sgn(target[stop].v)){first=t;stopped=target;}if(fixed_horizon&&equal(previous,target))break;}if(first>horizon)stopped=target;
        auto analysis=engine->analyze(pid.v,&limits);if(!analysis.available)throw std::runtime_error("unavailable "+std::to_string(number));complete+=analysis.complete;
        auto full=engine->apply_analyzed(analysis.id,input,count.v);++queries;if(!equal(full,target))throw std::runtime_error("full mismatch "+std::to_string(number));
        auto evaluated=engine->evaluate_analyzed(analysis.id,input,count.v,stop);++queries;auto date=first<=horizon?first:horizon;if(evaluated.terminated!=(first<=horizon)||mpz_cmp_ui(evaluated.steps.v,date)||!equal(evaluated.values,stopped))throw std::runtime_error("STOP mismatch "+std::to_string(number));
        auto bounded=engine->first_zero_known_until(analysis.id,input,count.v,stop);++queries;
        if(first<=horizon){if(bounded.status!=d0::BoundedStatus::found||mpz_cmp_ui(bounded.steps.v,first))throw std::runtime_error("bounded FOUND mismatch "+std::to_string(number));++found;}
        else{if(bounded.status==d0::BoundedStatus::found||(bounded.status==d0::BoundedStatus::up_to&&mpz_cmp_ui(bounded.steps.v,horizon)))throw std::runtime_error("bounded status mismatch "+std::to_string(number));never+=bounded.status==d0::BoundedStatus::never;}
        for(const auto& value:full)checksum=(checksum*257+mpz_fdiv_ui(value.v,1000003))%1000000007;++done;
        if(done%65536==0){auto elapsed=std::chrono::duration<double>(std::chrono::steady_clock::now()-started).count();std::cout<<"{\"status\":\"RUNNING\",\"next\":"<<number+1<<",\"count\":"<<done<<",\"seconds\":"<<elapsed<<"}"<<std::endl;}
    }
    auto elapsed=std::chrono::duration<double>(std::chrono::steady_clock::now()-started).count();std::cout<<"{\"status\":\"PASS\",\"start\":"<<begin<<",\"end\":"<<end<<",\"count\":"<<done<<",\"queries\":"<<queries<<",\"oracle_passes\":"<<oracle_passes<<",\"found\":"<<found<<",\"never\":"<<never<<",\"legacy_complete\":"<<complete<<",\"checksum\":"<<checksum<<",\"seconds\":"<<elapsed<<"}"<<std::endl;return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
