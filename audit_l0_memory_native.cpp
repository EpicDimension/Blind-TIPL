/* Independent requested-allocation accounting for the portable L0 engine.
   Both STL allocations and GMP limbs are counted; CRT/SQLite/RSS are separate.
   Build this release-only executable, never combine it with ASan allocators. */
#include "l0_generic.hpp"
#include <cstdlib>
#include <cstddef>
#include <iostream>
#include <new>
#include <stdexcept>

namespace allocation_audit {
struct alignas(std::max_align_t) Header {std::size_t bytes;};
std::size_t cpp_live=0,cpp_peak=0,gmp_live=0,gmp_peak=0;
void* allocate(std::size_t n){if(!n)n=1;if(n>static_cast<std::size_t>(-1)-sizeof(Header))throw std::bad_alloc();
    auto* h=static_cast<Header*>(std::malloc(n+sizeof(Header)));if(!h)throw std::bad_alloc();h->bytes=n;cpp_live+=n;if(cpp_live>cpp_peak)cpp_peak=cpp_live;return h+1;}
void release(void*p)noexcept{if(!p)return;auto*h=static_cast<Header*>(p)-1;cpp_live-=h->bytes;std::free(h);}
void* gmp_allocate(std::size_t n){auto*p=std::malloc(n?n:1);if(!p)std::abort();gmp_live+=n;if(gmp_live>gmp_peak)gmp_peak=gmp_live;return p;}
void* gmp_reallocate(void*p,std::size_t old,std::size_t n){auto*q=std::realloc(p,n?n:1);if(!q)std::abort();gmp_live=gmp_live-old+n;if(gmp_live>gmp_peak)gmp_peak=gmp_live;return q;}
void gmp_release(void*p,std::size_t n){gmp_live-=n;std::free(p);}
std::size_t live(){return cpp_live+gmp_live;}
}
void* operator new(std::size_t n){return allocation_audit::allocate(n);}
void* operator new[](std::size_t n){return allocation_audit::allocate(n);}
void operator delete(void*p)noexcept{allocation_audit::release(p);}
void operator delete[](void*p)noexcept{allocation_audit::release(p);}
void operator delete(void*p,std::size_t)noexcept{allocation_audit::release(p);}
void operator delete[](void*p,std::size_t)noexcept{allocation_audit::release(p);}
namespace d0 {
Z::Z(){mpz_init(v);}Z::Z(unsigned long n){mpz_init_set_ui(v,n);}
Z::Z(const std::string&s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::invalid_argument("integer");}
Z::Z(const Z&x){mpz_init_set(v,x.v);}Z::Z(Z&&x)noexcept{mpz_init(v);mpz_swap(v,x.v);}Z::~Z(){mpz_clear(v);}
Z& Z::operator=(const Z&x){mpz_set(v,x.v);return *this;}Z& Z::operator=(Z&&x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string s(mpz_sizeinbase(v,10)+3,'\0');mpz_get_str(&s[0],10,v);s.resize(std::char_traits<char>::length(s.c_str()));return s;}
}
int main(){mp_set_memory_functions(allocation_audit::gmp_allocate,allocation_audit::gmp_reallocate,allocation_audit::gmp_release);
    try{std::size_t budget,count;while(std::cin>>budget>>count){
        auto ledger=std::make_shared<d0::l0::Ledger>(65536,budget);
        std::vector<std::shared_ptr<d0::l0::Program>> plans;std::vector<d0::Vector> inputs;
        for(std::size_t c=0;c<count;++c){std::size_t width,nrows;std::cin>>width>>nrows;std::vector<pid_row> rows(nrows);
            for(auto&r:rows)for(unsigned role=0;role<3;++role){std::cin>>r.size[role];if(r.size[role]>2)throw std::invalid_argument("arity");for(unsigned j=0;j<r.size[role];++j)std::cin>>r.variable[role][j];}
            d0::Vector values(width);for(auto&v:values){std::string s;std::cin>>s;if(mpz_set_str(v.v,s.c_str(),10))throw std::invalid_argument("value");}
            auto plan=std::make_shared<d0::l0::Program>(width,rows,d0::l0::Limits(),ledger);plan->certificate();plans.push_back(std::move(plan));inputs.push_back(std::move(values));
        }
        auto base=allocation_audit::live();std::size_t nbase=ledger->nodes(),bbase=ledger->bytes();
        d0::Z horizon(129);
        for(std::size_t c=0;c<count;++c){plans[c]->prepare_flat();for(unsigned round=0;round<4;++round){auto values=inputs[c];for(auto&v:values)mpz_mul_ui(v.v,v.v,round+1);plans[c]->evaluate(values,horizon.v);}}
        const auto warm=allocation_audit::live(),nodes=ledger->nodes(),bytes=ledger->bytes();
        for(unsigned round=0;round<16;++round)for(std::size_t c=0;c<count&&c<32;++c)plans[c]->evaluate(inputs[c],horizon.v);
        const auto hot=allocation_audit::live(),hot_nodes=ledger->nodes(),hot_bytes=ledger->bytes();
        std::cout<<"{\"words\":"<<count<<",\"optional_budget\":"<<budget<<",\"base_requested_bytes\":"<<base<<",\"base_ledger_nodes\":"<<nbase<<",\"base_ledger_bytes\":"<<bbase
                 <<",\"warm_requested_bytes\":"<<warm<<",\"optional_growth_requested_bytes\":"<<(warm-base)<<",\"ledger_nodes\":"<<nodes<<",\"ledger_bytes\":"<<bytes
                 <<",\"hot_requested_bytes\":"<<hot<<",\"hot_ledger_nodes\":"<<hot_nodes<<",\"hot_ledger_bytes\":"<<hot_bytes<<",\"cpp_peak_requested_bytes\":"<<allocation_audit::cpp_peak<<",\"gmp_peak_requested_bytes\":"<<allocation_audit::gmp_peak<<"}\n"<<std::flush;
    }return 0;}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
