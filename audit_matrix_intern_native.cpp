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
try{std::size_t n,bits,count,repetitions;while(std::cin>>n>>bits>>count>>repetitions){if(n<4||n>512||bits>16385||!count||count>4096||!repetitions)throw std::invalid_argument("shape");
 std::vector<d0::Matrix> matrices(count);for(std::size_t c=0;c<count;++c){auto& a=matrices[c];a.n=n;a.a.resize(n*n);if(bits){for(std::size_t i=0;i<n*n;++i){mpz_setbit(a.a[i].v,static_cast<mp_bitcnt_t>(bits-1));mpz_add_ui(a.a[i].v,a.a[i].v,static_cast<unsigned long>((i*17+c*29)%127+1));}mpz_add_ui(a.a[0].v,a.a[0].v,static_cast<unsigned long>(c*128));}
 else{std::uint64_t state=c+1;std::size_t at=0;for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){state^=state<<13;state^=state>>7;state^=state<<17;const bool selected=i==j||(at<12?((c>>at)&1)!=0:(state&1)!=0);if(i!=j)++at;if(selected)mpz_set_ui(a.a[i*n+j].v,1);}}}
 std::vector<std::size_t> ids(count);d0::Engine engine;const auto base=allocation_audit::live();
 auto start=std::chrono::steady_clock::now();for(std::size_t c=0;c<count;++c)ids[c]=engine.from_matrix(matrices[c]).id;
 const double cold=std::chrono::duration<double,std::nano>(std::chrono::steady_clock::now()-start).count()/count;const auto warm=allocation_audit::live();auto stats=engine.stats();if(stats.matrices!=count)throw std::logic_error("unique matrix count");
 start=std::chrono::steady_clock::now();for(std::size_t k=0;k<repetitions;++k)for(std::size_t c=0;c<count;++c)if(engine.from_matrix(matrices[c]).id!=ids[c])throw std::logic_error("intern changed identity");
 const double hot=std::chrono::duration<double,std::nano>(std::chrono::steady_clock::now()-start).count()/(count*repetitions);if(engine.stats().matrices!=count||engine.stats().handles!=stats.handles)throw std::logic_error("duplicate retained");
 const auto end=allocation_audit::live();std::cout.precision(17);std::cout<<"{\"n\":"<<n<<",\"bits\":"<<bits<<",\"count\":"<<count<<",\"cold_ns\":"<<cold<<",\"hot_ns\":"<<hot<<",\"retained_bytes\":"<<warm-base<<",\"hot_growth_bytes\":"<<end-warm<<"}"<<std::endl;
 }return 0;}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
