/* Wider-PID regression: the independent oracle executes every original PC.
   Engine batches limit this validator's memory; production caches are unaltered. */
#include "d0.hpp"
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <iostream>
#include <memory>
#include <stdexcept>
using U=std::uint64_t;
struct Source {std::vector<pid_row> rows;std::size_t width=0;};
static int collect(int kind,const pid_row* row,void* context){
    auto& source=*static_cast<Source*>(context);if(kind||!row)return 1;
    source.rows.push_back(*row);for(unsigned r=0;r<3;++r)for(unsigned j=0;j<row->size[r];++j)
        source.width=std::max(source.width,static_cast<std::size_t>(row->variable[r][j])+1);
    return 0;
}
static U random64(U& state){state^=state<<13;state^=state>>7;state^=state<<17;return state;}
static void literal(const std::vector<pid_row>& rows,d0::Vector& x){
    d0::Z amount;
    for(const auto& row:rows){
        bool enabled=true;for(unsigned j=0;j<row.size[1];++j)if(!mpz_sgn(x[row.variable[1][j]].v)){enabled=false;break;}
        if(!enabled)continue;
        auto chosen=row.variable[0][0];
        if(row.size[0]==2&&mpz_cmp(x[row.variable[0][1]].v,x[chosen].v)<0)chosen=row.variable[0][1];
        mpz_set(amount.v,x[chosen].v);
        for(unsigned j=0;j<row.size[0];++j)mpz_sub(x[row.variable[0][j]].v,x[row.variable[0][j]].v,amount.v);
        for(unsigned j=0;j<row.size[2];++j)mpz_add(x[row.variable[2][j]].v,x[row.variable[2][j]].v,amount.v);
    }
}
static bool equal(const d0::Vector&a,const d0::Vector&b){
    if(a.size()!=b.size())return false;
    for(std::size_t i=0;i<a.size();++i)if(mpz_cmp(a[i].v,b[i].v))return false;
    return true;
}
int main(int argc,char**argv){try{
    if(argc<2||argc>3)throw std::invalid_argument("usage: audit_l0_wide count_per_width [batch]");
    const U per_width=std::stoull(argv[1]),batch=argc==3?std::stoull(argv[2]):256;
    if(!per_width||!batch)throw std::invalid_argument("zero count or batch");
    pid_limits limits={};limits.mask=1u<<PID_DEPTH;limits.value[PID_DEPTH]=0;
    U random=UINT64_C(0xf1ea3cb5703d1c49),done=0,queries=0,passes=0,complete=0,found=0,never=0,checksum=0;
    const auto started=std::chrono::steady_clock::now();std::unique_ptr<d0::Engine> engine;
    const std::array<unsigned,5> widths={64,128,256,512,1024};
    for(auto bits:widths){
      const auto band_complete=complete,band_passes=passes,band_start=done;
      U width_sum=0,row_sum=0;std::size_t width_max=0,row_max=0;
      for(U item=0;item<per_width;++item){
        if(done%batch==0)engine=std::make_unique<d0::Engine>();
        std::vector<U> digits((bits+63)/64);for(auto& digit:digits)digit=random64(random);
        d0::Z pid,t;mpz_import(pid.v,digits.size(),-1,sizeof(U),0,0,digits.data());mpz_setbit(pid.v,bits-1);
        Source source;if(pid_decode(pid.v,&limits,collect,&source))throw std::runtime_error("wide PID decode failed");
        const auto analysis=engine->analyze(pid.v,&limits);if(!analysis.available)throw std::runtime_error("wide L0 unavailable");
        complete+=analysis.complete;
        width_sum+=static_cast<U>(source.width);row_sum+=static_cast<U>(source.rows.size());
        width_max=std::max(width_max,source.width);row_max=std::max(row_max,source.rows.size());
        if(!source.width){++done;continue;}
        for(unsigned entry=0;entry<3;++entry){
            d0::Vector input(source.width);
            for(auto& value:input){const auto small=1+random64(random)%31;
                if(entry&&random64(random)%4==0)continue;
                mpz_set_ui(value.v,static_cast<unsigned long>(small));
                if(entry)mpz_setbit(value.v,entry==1?256:4096);
            }
            const auto stop=static_cast<std::size_t>(random64(random)%source.width);
            const unsigned long horizon=entry==0?1025:entry==1?257:17;
            mpz_set_ui(t.v,horizon);auto target=input,stopped=input;
            unsigned long first=mpz_sgn(input[stop].v)?horizon+1:0;
            for(unsigned long date=1;date<=horizon;++date){
                auto previous=target;literal(source.rows,target);++passes;
                if(first>horizon&&!mpz_sgn(target[stop].v)){first=date;stopped=target;}
                if(equal(previous,target))break;
            }
            if(first>horizon)stopped=target;
            const auto full=engine->apply_analyzed(analysis.id,input,t.v);++queries;
            if(!equal(full,target))throw std::runtime_error("full mismatch PID="+pid.str());
            const auto evaluated=engine->evaluate_analyzed(analysis.id,input,t.v,stop);++queries;
            const auto date=first<=horizon?first:horizon;
            if(evaluated.terminated!=(first<=horizon)||mpz_cmp_ui(evaluated.steps.v,date)||!equal(evaluated.values,stopped))
                throw std::runtime_error("STOP mismatch PID="+pid.str());
            const auto bounded=engine->first_zero_known_until(analysis.id,input,t.v,stop);++queries;
            if(first<=horizon){
                if(bounded.status!=d0::BoundedStatus::found||mpz_cmp_ui(bounded.steps.v,first))
                    throw std::runtime_error("bounded FOUND mismatch PID="+pid.str());
                ++found;
            }else{
                if(bounded.status==d0::BoundedStatus::found||(bounded.status==d0::BoundedStatus::up_to&&mpz_cmp_ui(bounded.steps.v,horizon)))
                    throw std::runtime_error("bounded status mismatch PID="+pid.str());
                never+=bounded.status==d0::BoundedStatus::never;
            }
            for(const auto& value:full)checksum=(checksum*257+mpz_fdiv_ui(value.v,1000003))%1000000007;
        }
        ++done;
        if(done%1024==0){const auto elapsed=std::chrono::duration<double>(std::chrono::steady_clock::now()-started).count();
            std::cout<<"{\"status\":\"RUNNING\",\"count\":"<<done<<",\"pid_bits\":"<<bits<<",\"seconds\":"<<elapsed<<"}"<<std::endl;}
      }
      std::cout<<"{\"status\":\"BAND_PASS\",\"pid_bits\":"<<bits<<",\"count\":"<<done-band_start
          <<",\"legacy_complete\":"<<complete-band_complete<<",\"oracle_passes\":"<<passes-band_passes
          <<",\"width_sum\":"<<width_sum<<",\"width_max\":"<<width_max<<",\"row_sum\":"<<row_sum<<",\"row_max\":"<<row_max<<"}"<<std::endl;
    }
    const auto elapsed=std::chrono::duration<double>(std::chrono::steady_clock::now()-started).count();
    std::cout<<"{\"status\":\"PASS\",\"count\":"<<done<<",\"queries\":"<<queries<<",\"oracle_passes\":"<<passes
        <<",\"legacy_complete\":"<<complete<<",\"found\":"<<found<<",\"never\":"<<never<<",\"checksum\":"<<checksum<<",\"seconds\":"<<elapsed<<"}"<<std::endl;
    return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
