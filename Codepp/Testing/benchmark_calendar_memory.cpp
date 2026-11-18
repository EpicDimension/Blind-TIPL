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
int main(){
    mp_set_memory_functions(gmp_allocate,gmp_reallocate,gmp_release);
    std::string name,pid_text;std::size_t bits,width;
    while(std::cin>>name>>bits>>pid_text>>width){
        d0::Z pid(pid_text);d0::Engine engine;pid_limits limits={{0,0,0,0},1u<<PID_DEPTH};auto analysis=engine.analyze(pid.v,&limits);if(!analysis.complete||analysis.width!=width)return 2;
        d0::Vector input(width);for(std::size_t i=0;i<width;++i){unsigned flag;std::cin>>flag;if(flag){mpz_setbit(input[i].v,static_cast<mp_bitcnt_t>(bits+flag-1));mpz_add_ui(input[i].v,input[i].v,flag==1?17:31);}}
        d0::Z horizon(1ul);
        for(unsigned query=0;query<2;++query){
            auto old_gmp=gmp_count.live,old_cpp=cpp_count.live;reset(gmp_count);reset(cpp_count);Count during_gmp,during_cpp;
            {auto result=engine.apply_analyzed(analysis.id,input,horizon.v);during_gmp=gmp_count;during_cpp=cpp_count;if(result.size()!=input.size())return 3;}
            auto released_gmp=gmp_count,released_cpp=cpp_count;
            std::printf("{\"name\":\"%s\",\"bits\":%llu,\"query\":%u,\"gmp\":",name.c_str(),static_cast<unsigned long long>(bits),query);print_counter(during_gmp,released_gmp,old_gmp);std::printf(",\"cpp_payload\":");print_counter(during_cpp,released_cpp,old_cpp);std::printf("}\n");
        }
    }
    return 0;
}
