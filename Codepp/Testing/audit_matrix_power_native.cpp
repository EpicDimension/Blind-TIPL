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
try{std::size_t n;std::string text;while(std::cin>>n>>text){if(n<2||n>16)throw std::invalid_argument("width");d0::Z count(text);d0::Matrix matrix;matrix.n=n;matrix.a.resize(n*n);for(auto&v:matrix.a){std::cin>>text;if(mpz_set_str(v.v,text.c_str(),10)||mpz_sgn(v.v)<0)throw std::invalid_argument("coefficient");}
 d0::Vector values(n);for(std::size_t i=0;i<n;++i)mpz_set_ui(values[i].v,static_cast<unsigned long>(i+1));const auto base=allocation_audit::live();d0::Engine engine;auto handle=engine.from_matrix(matrix);const auto cooked=allocation_audit::live();allocation_audit::cpp_peak=allocation_audit::cpp_live;allocation_audit::gmp_peak=allocation_audit::gmp_live;
 auto result=engine.power(handle.id,count.v);unsigned long checksum=0;for(auto&v:result.a)checksum=(checksum*257+mpz_fdiv_ui(v.v,1000003))%1000003;const auto returned=allocation_audit::live();result=d0::Matrix();const auto cached=allocation_audit::live();const auto peak=allocation_audit::cpp_peak+allocation_audit::gmp_peak;
 engine.apply(handle.id,values,count.v);const auto warm=allocation_audit::live();for(unsigned rep=0;rep<8;++rep)engine.apply(handle.id,values,count.v);const auto hot=allocation_audit::live();
 std::cout<<"{\"n\":"<<n<<",\"cook_bytes\":"<<cooked-base<<",\"power_cached_bytes\":"<<cached-base<<",\"power_with_return_bytes\":"<<returned-base<<",\"power_peak_upper_bytes\":"<<peak-base<<",\"warm_bytes\":"<<warm-base<<",\"hot_growth_bytes\":"<<hot-warm<<",\"digest\":"<<checksum<<"}"<<std::endl;
 }return 0;}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
