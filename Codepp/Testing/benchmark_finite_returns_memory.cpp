#include "d0.hpp"
#include <cstdlib>
#include <cstdio>
#include <new>
#include <iostream>
#include <string>

struct Count {std::size_t live=0,peak=0,allocations=0,reallocations=0,frees=0,requested=0;};
static Count gmp_count,cpp_count;
static void increase(Count& c,std::size_t bytes){c.live+=bytes;c.requested+=bytes;if(c.live>c.peak)c.peak=c.live;}
static void reset(Count& c){c.peak=c.live;c.allocations=c.reallocations=c.frees=c.requested=0;}
static void* gmp_allocate(std::size_t bytes){void* p=std::malloc(bytes?bytes:1);if(!p)std::abort();++gmp_count.allocations;increase(gmp_count,bytes);return p;}
static void* gmp_reallocate(void* p,std::size_t old_size,std::size_t new_size){void* q=std::realloc(p,new_size?new_size:1);if(!q)std::abort();++gmp_count.reallocations;if(new_size>=old_size)increase(gmp_count,new_size-old_size);else gmp_count.live-=old_size-new_size;return q;}
static void gmp_release(void* p,std::size_t bytes){++gmp_count.frees;gmp_count.live-=bytes;std::free(p);}
union Allocation {std::max_align_t alignment;std::size_t bytes;};
void* operator new(std::size_t bytes){auto* p=static_cast<Allocation*>(std::malloc(sizeof(Allocation)+bytes));if(!p)throw std::bad_alloc();p->bytes=bytes;++cpp_count.allocations;increase(cpp_count,bytes);return p+1;}
void* operator new[](std::size_t bytes){return ::operator new(bytes);}
void operator delete(void* p) noexcept{if(!p)return;auto* allocation=static_cast<Allocation*>(p)-1;++cpp_count.frees;cpp_count.live-=allocation->bytes;std::free(allocation);}
void operator delete[](void* p) noexcept{::operator delete(p);}
void operator delete(void* p,std::size_t) noexcept{::operator delete(p);}
void operator delete[](void* p,std::size_t) noexcept{::operator delete(p);}
static void print_counter(const Count& during,const Count& released,std::size_t before){
    std::printf("{\"live_before\":%llu,\"live_with_result\":%llu,\"live_after_result_release\":%llu,\"peak\":%llu,\"peak_above_before\":%llu,\"allocations\":%llu,\"reallocations\":%llu,\"frees_during_query\":%llu,\"requested_positive_bytes\":%llu}",
      static_cast<unsigned long long>(before),static_cast<unsigned long long>(during.live),static_cast<unsigned long long>(released.live),static_cast<unsigned long long>(during.peak),static_cast<unsigned long long>(during.peak-before),static_cast<unsigned long long>(during.allocations),static_cast<unsigned long long>(during.reallocations),static_cast<unsigned long long>(during.frees),static_cast<unsigned long long>(during.requested));
}

static void snapshot(const char* stage,const Count& before_gmp,const Count& before_cpp,const Count& during_gmp,const Count& during_cpp){
    std::printf("\"%s\":{\"gmp\":",stage);print_counter(during_gmp,gmp_count,before_gmp.live);std::printf(",\"cpp_payload\":");print_counter(during_cpp,cpp_count,before_cpp.live);std::printf("}");
}
static void stats(const char*stage,d0::Engine&engine){auto s=engine.stats();std::printf("\"%s\":{\"matrices\":%llu,\"supports\":%llu,\"nodes\":%llu,\"resource_operators\":%llu,\"words\":%llu}",stage,static_cast<unsigned long long>(s.matrices),static_cast<unsigned long long>(s.supports),static_cast<unsigned long long>(s.nodes),static_cast<unsigned long long>(s.resource_operators),static_cast<unsigned long long>(s.words));}
int main()try{
    std::setvbuf(stdout,nullptr,_IONBF,0);
    mp_set_memory_functions(gmp_allocate,gmp_reallocate,gmp_release);
    std::string name,pid_text,horizon_text;std::size_t stop,width;
    while(std::cin>>name>>pid_text>>horizon_text>>stop>>width){
        d0::Z pid(pid_text),horizon(horizon_text);d0::Vector input(width);
        for(std::size_t i=0;i<width;++i){std::string value;std::cin>>value;input[i]=d0::Z(value);}
        std::string dbpath;std::getline(std::cin>>std::ws,dbpath);Count base_gmp=gmp_count,base_cpp=cpp_count;
        std::printf("{\"name\":\"%s\",",name.c_str());
        {
            std::fprintf(stderr,"%s analyze\n",name.c_str());
            reset(gmp_count);reset(cpp_count);auto holder=std::make_unique<d0::Engine>();auto&engine=*holder;pid_limits limits={{0,0,0,0},1u<<PID_DEPTH};
            auto analysis=engine.analyze(pid.v,&limits);if(!analysis.complete||analysis.width!=width)return 2;
            snapshot("cook",base_gmp,base_cpp,gmp_count,cpp_count);std::printf(",");
            for(unsigned query=0;query<4;++query){
                std::fprintf(stderr,"%s query%u\n",name.c_str(),query);
                Count before_gmp=gmp_count,before_cpp=cpp_count;reset(gmp_count);reset(cpp_count);Count during_gmp,during_cpp;
                if(query%2==0){auto result=engine.apply_analyzed(analysis.id,input,horizon.v);if(result.size()!=width)return 3;during_gmp=gmp_count;during_cpp=cpp_count;}
                else {d0::Z first;engine.first_zero_known(analysis.id,input,stop,first);during_gmp=gmp_count;during_cpp=cpp_count;}
                snapshot(query==0?"cold_apply":query==1?"cold_first_zero":query==2?"warm_apply":"warm_first_zero",before_gmp,before_cpp,during_gmp,during_cpp);std::printf(",");
            }
            Count before_gmp=gmp_count,before_cpp=cpp_count;reset(gmp_count);reset(cpp_count);
            for(unsigned repeat=0;repeat<32;++repeat){auto result=engine.apply_analyzed(analysis.id,input,horizon.v);d0::Z first;engine.first_zero_known(analysis.id,input,stop,first);}
            snapshot("warm_32_pairs",before_gmp,before_cpp,gmp_count,cpp_count);std::printf(",");
            stats("stats_warm",engine);std::printf(",");
            std::fprintf(stderr,"%s save\n",name.c_str());before_gmp=gmp_count;before_cpp=cpp_count;reset(gmp_count);reset(cpp_count);engine.save(dbpath);
            snapshot("save",before_gmp,before_cpp,gmp_count,cpp_count);std::printf(",");stats("stats_after_save",engine);std::printf(",");
            holder.reset();holder=std::make_unique<d0::Engine>();auto&loaded=*holder;
            std::fprintf(stderr,"%s load\n",name.c_str());before_gmp=gmp_count;before_cpp=cpp_count;reset(gmp_count);reset(cpp_count);loaded.load(dbpath);
            snapshot("load",before_gmp,before_cpp,gmp_count,cpp_count);std::printf(",");stats("stats_after_load",loaded);std::printf(",");
            {auto restored=loaded.analyze(pid.v,&limits);auto result=loaded.apply_analyzed(restored.id,input,horizon.v);if(result.size()!=width)return 5;}
            std::printf("\"learned_retained_payload\":{\"gmp\":%llu,\"cpp\":%llu},",static_cast<unsigned long long>(gmp_count.live-base_gmp.live),static_cast<unsigned long long>(cpp_count.live-base_cpp.live));
        }
        bool clean=gmp_count.live==base_gmp.live&&cpp_count.live==base_cpp.live;
        std::printf("\"engine_destroyed\":{\"gmp_remaining_delta\":%lld,\"cpp_remaining_delta\":%lld,\"clean\":%s}}\n",static_cast<long long>(gmp_count.live)-static_cast<long long>(base_gmp.live),static_cast<long long>(cpp_count.live)-static_cast<long long>(base_cpp.live),clean?"true":"false");
        if(!clean)return 4;
    }
    return 0;
}catch(const std::exception&e){std::fprintf(stderr,"memory benchmark exception: %s\n",e.what());return 10;}
