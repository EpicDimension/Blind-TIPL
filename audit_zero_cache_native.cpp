/* Independent requested-allocation accounting for the portable L0 engine.
   Both STL allocations and GMP limbs are counted; CRT/SQLite/RSS are separate.
   Build this release-only executable, never combine it with ASan allocators. */
#include "d0.hpp"
#include <chrono>
#include <vector>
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


int main(){mp_set_memory_functions(allocation_audit::gmp_allocate,allocation_audit::gmp_reallocate,allocation_audit::gmp_release);
try{std::size_t shape,n,masks,rounds;while(std::cin>>shape>>n>>masks>>rounds){if(!n||n>32||!masks||masks>65536||!rounds||shape>3)throw std::invalid_argument("case");
 d0::Matrix matrix;matrix.n=n;matrix.a.resize(n*n);for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){const bool on=shape==0?i==j:shape==1?i==(j+1)%n:shape==2?i==j+1:true;if(on)mpz_set_ui(matrix.a[i*n+j].v,1);}
 std::vector<std::uint64_t> states;states.reserve(masks);const std::uint64_t modulus=std::uint64_t(1)<<n;for(std::size_t i=0;i<masks;++i)states.push_back(masks==1?modulus-1:(i*std::uint64_t(40503)+17)%modulus);
 auto natural=[](std::uint64_t v){d0::Z z;mpz_import(z.v,1,-1,sizeof v,0,0,&v);return z;};
 auto successor=[&](std::uint64_t mask){if(shape==0)return mask;if(shape==1)return((mask<<1)|(mask>>(n-1)))&(modulus-1);if(shape==2)return(mask<<1)&(modulus-1);return mask?modulus-1:0;};
 const auto base=allocation_audit::live();d0::Engine engine;auto handle=engine.from_matrix(matrix);const auto cooked=allocation_audit::live();const auto began=std::chrono::steady_clock::now();std::uint64_t digest=0;
 for(auto state:states){auto mask=natural(state);for(std::size_t variable=0;variable<n;++variable){auto current=state;std::size_t date=0,period=shape==0||shape==3?2:n+1;while(date<period&&(current&(std::uint64_t(1)<<variable))){current=successor(current);++date;}const bool expected=date<period;std::size_t found=0;const auto got=engine.first_zero(handle.id,mask.v,variable,found);if(got!=expected||(got&&date!=found))throw std::runtime_error("oracle");digest=digest*257+(got?found+1:0);}}
 const auto learned=std::chrono::steady_clock::now();const auto cached=allocation_audit::live();
 for(std::size_t k=0;k<rounds;++k)for(auto state:states){auto mask=natural(state);for(std::size_t variable=0;variable<n;++variable){std::size_t found=0;const auto got=engine.first_zero(handle.id,mask.v,variable,found);digest^=got?found+1:0;}}
 const auto ended=std::chrono::steady_clock::now();const auto hot=allocation_audit::live();std::cout.precision(17);
 std::cout<<"{\"cook_bytes\":"<<cooked-base<<",\"learned_bytes\":"<<cached-base<<",\"hot_growth\":"<<hot-cached<<",\"cold_ns\":"<<std::chrono::duration<double,std::nano>(learned-began).count()/(masks*n)<<",\"hot_ns\":"<<std::chrono::duration<double,std::nano>(ended-learned).count()/(masks*n*rounds)<<",\"nodes\":"<<engine.stats().nodes<<",\"digest\":"<<digest<<"}"<<std::endl;
 }return 0;}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
