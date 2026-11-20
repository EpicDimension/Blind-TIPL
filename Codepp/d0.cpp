#include "d0.hpp"
#include "jordan3_power.hpp"
#include "cubic_convolution.hpp"
#include "coexistence.hpp"
#include "d0_activity.hpp"
#include "finite_returns.hpp"
#include "hierarchy_accel.hpp"
#include "hierarchy_clock.hpp"
#include "hierarchy_quota.hpp"
#include "hierarchy_lower.hpp"
#include "hierarchy_stop_dag.hpp"
#include "hierarchy_support_stop.hpp"
#include "hierarchy_payments.hpp"
#include "hierarchy_feedback.hpp"
#include "hierarchy_feedback_ray.hpp"
#include "hierarchy_feedback_polynomial.hpp"
#include "hierarchy_feedback_quadratic.hpp"
#include "hierarchy_feedback_newton.hpp"
#include "hierarchy_feedback_periodic.hpp"
#include "instruction_limit.hpp"
#include "l0_control.hpp"
#include "l0_generic.hpp"
#include "l0_dynamic.hpp"
#include "numeric_limit.hpp"
#include "small_power_wide.hpp"
#include <algorithm>
#include <array>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <exception>
#include <filesystem>
#include <limits>
#include <functional>
#include <future>
#include <map>
#include <mutex>
#include <numeric>
#include <set>
#include <stdexcept>
#include <string_view>
#include <system_error>
#include <thread>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <variant>
#if defined(_MSC_VER) && (defined(_M_IX86) || defined(_M_X64))
#include <intrin.h>
#endif
#ifdef D0_SQLITE
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#else
#include <sys/stat.h>
#endif
#ifdef D0_WINSQLITE
#include <winsqlite/winsqlite3.h>
#else
#include <sqlite3.h>
#endif
#ifdef D0_WEB
#include "console_opfs.h"
#endif
#endif

namespace pid_finite_returns {class Plan;}
namespace d0 {
Z::Z() { mpz_init(v); }
Z::Z(unsigned long x) { if(x)mpz_init_set_ui(v,x);else mpz_init(v); }
Z::Z(const std::string& s):Z() { if (mpz_set_str(v,s.c_str(),10) || mpz_sgn(v)<0) throw std::invalid_argument("expected nonnegative integer"); }
Z::Z(const Z& x) { if(mpz_sgn(x.v))mpz_init_set(v,x.v);else mpz_init(v); }
Z::Z(Z&& x) noexcept { mpz_init(v); mpz_swap(v,x.v); }
Z::~Z() { mpz_clear(v); }
Z& Z::operator=(const Z& x) { if(this!=&x) mpz_set(v,x.v); return *this; }
Z& Z::operator=(Z&& x) noexcept { mpz_swap(v,x.v); return *this; }
std::string Z::str() const { std::string s(mpz_sizeinbase(v,10)+2,'\0'); mpz_get_str(&s[0],10,v); s.resize(std::char_traits<char>::length(s.c_str())); return s; }
static Z copy(mpz_srcptr x) { Z r; mpz_set(r.v,x); return r; }
static Z size_number(std::size_t x) { if(x<=std::numeric_limits<unsigned long>::max())return Z(static_cast<unsigned long>(x));Z r;mpz_import(r.v,1,-1,sizeof x,0,0,&x);return r; }
static int compare_size(mpz_srcptr x,std::size_t y) { if(y<=std::numeric_limits<unsigned long>::max())return mpz_cmp_ui(x,static_cast<unsigned long>(y));return mpz_cmp(x,size_number(y).v); }
static void subtract_size(mpz_ptr out,mpz_srcptr x,std::size_t y) { if(y<=std::numeric_limits<unsigned long>::max())mpz_sub_ui(out,x,static_cast<unsigned long>(y));else mpz_sub(out,x,size_number(y).v); }
static std::size_t size_value(const Z& z){if constexpr(sizeof(unsigned long)<=sizeof(std::size_t)){if(mpz_fits_ulong_p(z.v))return mpz_get_ui(z.v);}if(mpz_sgn(z.v)&&mpz_sizeinbase(z.v,2)>sizeof(std::size_t)*8)throw std::length_error("cache step overflow");std::size_t x=0,count=0;mpz_export(&x,&count,-1,sizeof x,0,0,z.v);return x;}
static std::size_t size_remainder(mpz_srcptr x,std::size_t divisor) { if(!divisor)throw std::invalid_argument("zero remainder divisor");if(divisor<=std::numeric_limits<unsigned long>::max())return static_cast<std::size_t>(mpz_fdiv_ui(x,static_cast<unsigned long>(divisor)));Z d=size_number(divisor),r;mpz_fdiv_r(r.v,x,d.v);std::size_t value=0,count=0;mpz_export(&value,&count,-1,sizeof value,0,0,r.v);return value; }
/* RAM masks use canonical little-endian bytes; persistence keeps its natural codec. */
template<class Unsigned>static std::string small_mask_key(Unsigned value){
    std::string key;
    while(value){key.push_back(static_cast<char>(value&255));value>>=8;}
    return key;
}
static std::string mask_key(mpz_srcptr x) {
    const auto limbs=mpz_size(x);
    if(!limbs)return {};
    if constexpr(GMP_NUMB_BITS<=64){
        if(limbs==1)return small_mask_key(mpz_getlimbn(x,0));
    }
    const auto bytes=(mpz_sizeinbase(x,2)+7)/8;
    std::size_t count=0;
    if(bytes<=16){std::string out(bytes,'\0');mpz_export(&out[0],&count,-1,1,0,0,x);return out;}
    constexpr auto word=sizeof(std::uint64_t);
    std::string out(((bytes+word-1)/word)*word,'\0');
    mpz_export(&out[0],&count,-1,word,-1,0,x);out.resize(bytes);return out;
}
// Borrow a bounded buffer until the lookup finishes. Cache entries continue
// to own the original binary encoding. Very large queries use local storage.
static const std::string& mask_lookup_key(mpz_srcptr value,std::string& owned){
    if constexpr(GMP_NUMB_BITS==64){
        constexpr std::size_t word=sizeof(std::uint64_t),scratch_limit=4096;
        const auto limbs=mpz_size(value);
        if(limbs>=2&&limbs<=scratch_limit/word){
            static thread_local std::string scratch;
            const auto bytes=(mpz_sizeinbase(value,2)-1)/8+1;
#if (defined(_WIN32) || (defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__)) && GMP_NAIL_BITS == 0
            // GMP orders magnitude limbs from least to most significant.
            // On little-endian, nail-free builds they are already key bytes.
            scratch.resize(bytes);
            std::memcpy(scratch.data(),mpz_limbs_read(value),bytes);
#else
            scratch.resize(limbs*word);
            mpz_export(scratch.data(),nullptr,-1,word,-1,0,value);
            scratch.resize(bytes);
#endif
            return scratch;
        }
    }
    owned=mask_key(value);
    return owned;
}
static std::string index_mask_key(std::size_t value){return small_mask_key(value);}
static Z mask_value(const std::string& key) {
    if(key.empty())return Z();
    if(key.size()==1)return Z(static_cast<unsigned char>(key.front()));
    Z out;mpz_import(out.v,key.size(),-1,1,0,0,key.data());return out;
}
static bool zero(const Z& x) { return mpz_sgn(x.v)==0; }
static bool one(const Z& x) { return mpz_cmp_ui(x.v,1)==0; }
static mp_bitcnt_t bit_index(std::size_t i) { if(i>std::numeric_limits<mp_bitcnt_t>::max())throw std::length_error("GMP bit index overflow");return static_cast<mp_bitcnt_t>(i); }
static bool tstbit(mpz_srcptr z,std::size_t i) { return mpz_tstbit(z,bit_index(i))!=0; }
static void setbit(mpz_ptr z,std::size_t i) { mpz_setbit(z,bit_index(i)); }
static void clearbit(mpz_ptr z,std::size_t i) { mpz_clrbit(z,bit_index(i)); }
static Matrix blank(std::size_t n) { if(n && n>std::numeric_limits<std::size_t>::max()/n) throw std::length_error("matrix dimension overflow");numeric_limit::check_matrix_cells(n);Matrix r;r.n=n;r.a=Vector(n*n);return r; }
static Matrix identity(std::size_t n) { Matrix r=blank(n); for(std::size_t i=0;i<n;++i) mpz_set_ui(r.a[i*n+i].v,1); return r; }
static bool identical(const Matrix& a,const Matrix& b) { if(a.n!=b.n)return false; for(std::size_t i=0;i<a.a.size();++i)if(mpz_cmp(a.a[i].v,b.a[i].v))return false;return true; }
// The deleter belongs to the published const matrix. Each borrowed
// coefficient refers straight to an owning, earlier coefficient.
struct AliasedPowerDelete {
    unsigned borrowed=0;

    void operator()(Matrix* value)const noexcept{
        for(std::size_t i=0;i<9;++i)if(borrowed&(1u<<i))mpz_init(value->a[i].v);
        delete value;
    }
};
static std::shared_ptr<const Matrix> aliased_power(Matrix matrix,const std::array<unsigned char,9>& sources){
    std::unique_ptr<Matrix,AliasedPowerDelete> owner(new Matrix(std::move(matrix)));
    for(std::size_t i=0;i<sources.size();++i)if(sources[i]!=i){
        auto& destination=owner->a[i];
        const auto& value=owner->a[sources[i]];
        const auto size=static_cast<mp_size_t>(mpz_size(value.v));
        mpz_clear(destination.v);
        mpz_roinit_n(destination.v,mpz_limbs_read(value.v),mpz_sgn(value.v)<0?-size:size);
        owner.get_deleter().borrowed|=1u<<i;
    }
    return std::shared_ptr<const Matrix>(std::move(owner));
}

static void mix_hash(std::size_t& hash,std::size_t value){
    hash^=value+static_cast<std::size_t>(UINT64_C(0x9e3779b97f4a7c15))+(hash<<6)+(hash>>2);
}
static void hash_integer(std::size_t& hash,const Z& value){
    const auto count=mpz_size(value.v);
    mix_hash(hash,count);
    for(std::size_t i=0;i<count;++i){
        const auto limb=static_cast<std::uint64_t>(mpz_getlimbn(value.v,static_cast<mp_size_t>(i)));
        mix_hash(hash,static_cast<std::size_t>(limb));
        mix_hash(hash,static_cast<std::size_t>(limb>>32));
    }
}
static std::size_t vector_hash(const Vector& values,std::size_t hash){
    for(const auto& value:values)hash_integer(hash,value);
    return hash;
}
struct MatrixKey {const Matrix* matrix;std::size_t hash;};
struct MatrixKeyHash {std::size_t operator()(const MatrixKey& key)const noexcept{return key.hash;}};
struct MatrixKeyEqual {bool operator()(const MatrixKey& a,const MatrixKey& b)const{return a.hash==b.hash&&identical(*a.matrix,*b.matrix);}};
static MatrixKey matrix_ref(const Matrix& matrix){
    numeric_limit::check_matrix(matrix);
    return {&matrix,vector_hash(matrix.a,matrix.n)};
}
struct SupportKey {const Vector* rows;std::size_t hash;};
struct SupportKeyHash {std::size_t operator()(const SupportKey& key)const noexcept{return key.hash;}};
struct SupportKeyEqual {bool operator()(const SupportKey& a,const SupportKey& b)const{if(a.hash!=b.hash||a.rows->size()!=b.rows->size())return false;for(std::size_t i=0;i<a.rows->size();++i)if(mpz_cmp((*a.rows)[i].v,(*b.rows)[i].v))return false;return true;}};
static SupportKey support_ref(const Vector& rows){return {&rows,vector_hash(rows,rows.size())};}
#ifdef D0_SQLITE
static std::string packed_matrix_key(const Matrix&);
static std::string matrix_key(const Matrix& a) { return packed_matrix_key(a); }
#endif
static bool fits64(const Z& x){
    if(mpz_sgn(x.v)<0)return false;
    if constexpr(GMP_NUMB_BITS==64)return mpz_size(x.v)<=1;
    else if constexpr(GMP_NUMB_BITS==32)return mpz_size(x.v)<=2;
    else return mpz_sizeinbase(x.v,2)<=64;
}
static std::uint64_t get64(mpz_srcptr x) {
    if constexpr(GMP_NUMB_BITS==64)return mpz_getlimbn(x,0);
    else if constexpr(GMP_NUMB_BITS==32)
        return mpz_getlimbn(x,0)|(std::uint64_t(mpz_getlimbn(x,1))<<32);
    else{
        std::uint64_t result=0;std::size_t count=0;
        mpz_export(&result,&count,-1,sizeof result,0,0,x);
        return result;
    }
}
static std::uint64_t get64(const Z& x) { return get64(x.v); }
static unsigned low_bit_index(std::uint64_t bits) {
#if defined(_MSC_VER) && defined(_M_X64)
    unsigned long index;
    _BitScanForward64(&index,bits);
    return static_cast<unsigned>(index);
#elif defined(_MSC_VER) && defined(_M_IX86)
    unsigned long index;
    const auto low=static_cast<unsigned long>(bits);
    if(low){_BitScanForward(&index,low);return static_cast<unsigned>(index);}
    _BitScanForward(&index,static_cast<unsigned long>(bits>>32));
    return 32+static_cast<unsigned>(index);
#elif defined(__GNUC__) || defined(__clang__)
    return static_cast<unsigned>(__builtin_ctzll(bits));
#else
    unsigned index=0;
    while(!(bits&1)){bits>>=1;++index;}
    return index;
#endif
}
static void set64(Z& x,std::uint64_t value) {
    if(!value&&!mpz_sgn(x.v))return;
    if(value<=std::numeric_limits<unsigned long>::max())mpz_set_ui(x.v,static_cast<unsigned long>(value));
    else mpz_import(x.v,1,-1,sizeof value,0,0,&value);
}
struct NativeValues {
    std::array<std::uint64_t,16> small;
    std::vector<std::uint64_t> large;
    std::uint64_t maximum=0;
    template<bool unit=false> const std::uint64_t* read(const Vector& values) {
        auto* out=small.data();
        const auto size=values.size()+unit;
        if(size>small.size()){large.resize(size);out=large.data();}
        for(std::size_t i=0;i<values.size();++i){
            if(!fits64(values[i]))return nullptr;
            out[i]=get64(values[i]);maximum=std::max(maximum,out[i]);
        }
        if constexpr(unit){out[values.size()]=1;maximum=std::max(maximum,std::uint64_t{1});}
        return out;
    }
};
static void profile(const Matrix& a) {
    if(a.profiled)return;
    a.offsets.clear();a.columns.clear();a.small.clear();a.offsets.reserve(a.n+1);a.offsets.push_back(0);
    for(std::size_t i=0;i<a.n;++i){for(std::size_t j=0;j<a.n;++j)if(!zero(a.a[i*a.n+j]))a.columns.push_back(j);a.offsets.push_back(a.columns.size());}
    a.fits64=true;a.maximum=0;a.small.reserve(a.columns.size());
    for(std::size_t i=0;i<a.n;++i)for(auto at=a.offsets[i];at<a.offsets[i+1];++at){const auto& value=a.a[i*a.n+a.columns[at]];if(!fits64(value)){a.fits64=false;std::vector<std::uint64_t>().swap(a.small);a.profiled=true;return;}auto v=get64(value);a.maximum=std::max(a.maximum,v);a.small.push_back(v);}
    a.profiled=true;
}
static bool safe_bound(std::uint64_t a,std::uint64_t b,std::size_t n) {
    const auto limit=std::numeric_limits<std::uint64_t>::max();
    return !a || !b || (b<=limit/a && (a*b==0 || n<=limit/(a*b)));
}
static void add_product(Z& out,const Z& a,const Z& b) {
    if(zero(a)||zero(b))return;
    if(one(a))mpz_add(out.v,out.v,b.v);
    else if(one(b))mpz_add(out.v,out.v,a.v);
    else mpz_addmul(out.v,a.v,b.v);
}
static void limited_product(Z& out,const Z& a,const Z& b) {
    if(numeric_limit::bits)numeric_limit::check_product(a.v,b.v);
    add_product(out,a,b);
    numeric_limit::check_integer(out.v);
}
static Vector checked_state(Vector state) {
    numeric_limit::check_state(state);
    return state;
}
static Z scalar_power(const Z& base,mpz_srcptr exponent) {
    if(!mpz_sgn(exponent))return Z(1ul);
    if(zero(base)||one(base))return base;
    numeric_limit::check_power(base.v,exponent);
    Z out;
    if(mpz_fits_ulong_p(exponent)){mpz_pow_ui(out.v,base.v,mpz_get_ui(exponent));numeric_limit::check_integer(out.v);return out;}
    mpz_set_ui(out.v,1);Z square(base);
    const auto bits=mpz_sizeinbase(exponent,2);for(std::size_t i=0;i<bits;++i){if(tstbit(exponent,i))mpz_mul(out.v,out.v,square.v);if(i+1<bits)mpz_mul(square.v,square.v,square.v);}return out;
}
using Pair=std::pair<Z,Z>;
static Pair pair_product(const Pair& a,const Pair& b,const Z& trace,const Z& determinant) {
    Pair out;Z product,tmp;mpz_mul(product.v,a.first.v,b.first.v);
    mpz_mul(out.first.v,product.v,trace.v);mpz_addmul(out.first.v,a.first.v,b.second.v);mpz_addmul(out.first.v,a.second.v,b.first.v);
    mpz_mul(out.second.v,a.second.v,b.second.v);mpz_mul(tmp.v,product.v,determinant.v);mpz_sub(out.second.v,out.second.v,tmp.v);
    numeric_limit::check_integer(out.first.v);numeric_limit::check_integer(out.second.v);
    return out;
}
static Pair pair_square(const Pair& a,const Z& trace,const Z& determinant){
    Pair out;Z product;mpz_mul(product.v,a.first.v,a.first.v);mpz_mul(out.first.v,a.first.v,a.second.v);mpz_mul_2exp(out.first.v,out.first.v,1);mpz_addmul(out.first.v,product.v,trace.v);mpz_mul(out.second.v,a.second.v,a.second.v);mpz_submul(out.second.v,product.v,determinant.v);
    numeric_limit::check_integer(out.first.v);numeric_limit::check_integer(out.second.v);
    return out;
}
using Cubic=std::array<Z,3>;
static Cubic cubic_product(const Cubic& a,const Cubic& b,const Z& trace,const Z& second,const Z& determinant) {
    std::array<Z,5> c;
    if(cubic_convolution::large(a)&&cubic_convolution::large(b))c=cubic_convolution::product<false>(a,b);
    else for(std::size_t i=0;i<3;++i)for(std::size_t j=0;j<3;++j)add_product(c[i+j],a[i],b[j]);
    for(std::size_t k=4;k>=3;--k)if(!zero(c[k])){mpz_addmul(c[k-3].v,c[k].v,determinant.v);mpz_submul(c[k-2].v,c[k].v,second.v);mpz_addmul(c[k-1].v,c[k].v,trace.v);}
    Cubic out{std::move(c[0]),std::move(c[1]),std::move(c[2])};
    numeric_limit::check_coefficients(out);
    return out;
}
static Cubic cubic_square(const Cubic& a,const Z& trace,const Z& second,const Z& determinant){
    std::array<Z,5> c;Z term;if(cubic_convolution::large<true>(a))c=cubic_convolution::product<true>(a,a);else for(std::size_t i=0;i<3;++i)if(!zero(a[i])){mpz_addmul(c[2*i].v,a[i].v,a[i].v);for(std::size_t j=i+1;j<3;++j)if(!zero(a[j])){mpz_mul(term.v,a[i].v,a[j].v);mpz_mul_2exp(term.v,term.v,1);mpz_add(c[i+j].v,c[i+j].v,term.v);}}
    for(std::size_t k=4;k>=3;--k)if(!zero(c[k])){mpz_addmul(c[k-3].v,c[k].v,determinant.v);mpz_submul(c[k-2].v,c[k].v,second.v);mpz_addmul(c[k-1].v,c[k].v,trace.v);}
    Cubic out{std::move(c[0]),std::move(c[1]),std::move(c[2])};
    numeric_limit::check_coefficients(out);
    return out;
}
struct WideProduct {std::uint64_t low,high;};

static WideProduct multiply64_wide(std::uint64_t a,std::uint64_t b){
#if defined(__SIZEOF_INT128__)
    const __uint128_t product=static_cast<__uint128_t>(a)*b;
    return {static_cast<std::uint64_t>(product),static_cast<std::uint64_t>(product>>64)};
#elif defined(_MSC_VER) && defined(_M_X64)
    WideProduct product;
    product.low=_umul128(a,b,&product.high);
    return product;
#else
    constexpr std::uint64_t mask=0xffffffff;
    const auto low=(a&mask)*(b&mask);
    const auto middle=(a>>32)*(b&mask)+(low>>32);
    const auto cross=(middle&mask)+(a&mask)*(b>>32);
    return {(cross<<32)|(low&mask),(a>>32)*(b>>32)+(middle>>32)+(cross>>32)};
#endif
}

static bool fits_wide_sum(WideProduct product,std::size_t terms){
    const auto low=multiply64_wide(product.low,terms);
    const auto high=multiply64_wide(product.high,terms);
    return !high.high&&high.low<=std::numeric_limits<std::uint64_t>::max()-low.high;
}

static void add_wide(WideProduct& sum,WideProduct term){
    const auto low=sum.low+term.low;
    sum.high+=term.high+(low<sum.low);
    sum.low=low;
}

static void set_wide_product(Z& destination,WideProduct value){
    if(!value.high){set64(destination,value.low);return;}
#if __GNU_MP_VERSION >= 6 && GMP_NUMB_BITS == 64
    auto* limbs=mpz_limbs_write(destination.v,2);
    limbs[0]=static_cast<mp_limb_t>(value.low);
    limbs[1]=static_cast<mp_limb_t>(value.high);
    mpz_limbs_finish(destination.v,2);
#else
    const std::uint64_t words[]={value.low,value.high};
    mpz_import(destination.v,2,-1,sizeof(words[0]),0,0,words);
#endif
}

static bool multiply_wide(const Matrix& a,const Matrix& b,Matrix& output){
    const auto n=a.n,cells=output.a.size();
    const auto minimum=std::max(2*n,cells/4+(cells%4!=0));
    if(a.columns.size()<minimum||b.columns.size()<minimum)return false;
    // Keep the existing checked GMP path if the worst-case output does not fit.
    if(numeric_limit::bits&&(numeric_limit::bits<128||cells>numeric_limit::aggregate_bits/128))return false;
    const auto product=multiply64_wide(a.maximum,b.maximum);
    if(!fits_wide_sum(product,n)){
        std::size_t terms=0;
        for(std::size_t i=0;i<n;++i)terms=std::max(terms,a.offsets[i+1]-a.offsets[i]);
        if(terms==n||!fits_wide_sum(product,terms))return false;
    }
    // Density alone can overstate the work if the occupied columns of a
    // select sparse rows of b. Require at least one product per two cells.
    if(b.columns.size()!=cells){
        std::size_t terms=0;
        const auto threshold=cells/2+(cells%2!=0);
        for(auto k:a.columns){
            terms+=b.offsets[k+1]-b.offsets[k];
            if(terms>=threshold)break;
        }
        if(terms<threshold)return false;
    }
    std::array<WideProduct,16> small;
    std::vector<WideProduct> large;
    if(n>small.size())large.resize(n);
    auto* row=n<=small.size()?small.data():large.data();
    for(std::size_t i=0;i<n;++i){
        std::fill_n(row,n,WideProduct{});
        for(auto ak=a.offsets[i];ak<a.offsets[i+1];++ak){
            const auto k=a.columns[ak];
            const auto factor=a.small[ak];
            for(auto bj=b.offsets[k];bj<b.offsets[k+1];++bj)
                add_wide(row[b.columns[bj]],multiply64_wide(factor,b.small[bj]));
        }
        for(std::size_t j=0;j<n;++j)set_wide_product(output.a[i*n+j],row[j]);
    }
    return true;
}
static Matrix multiply(const Matrix& a,const Matrix& b) {
    const std::size_t n=a.n; Matrix r=blank(n);profile(a);profile(b);
    if(a.fits64&&b.fits64&&safe_bound(a.maximum,b.maximum,n)) {
        std::vector<std::uint64_t> rv(n*n,0);
        for(std::size_t i=0;i<n;++i)for(std::size_t ak=a.offsets[i];ak<a.offsets[i+1];++ak){const auto k=a.columns[ak];for(std::size_t bj=b.offsets[k];bj<b.offsets[k+1];++bj){const auto j=b.columns[bj];rv[i*n+j]+=a.small[ak]*b.small[bj];}}
        for(std::size_t i=0;i<rv.size();++i)set64(r.a[i],rv[i]);
    } else if(a.fits64&&b.fits64&&multiply_wide(a,b,r)) {
        return r;
    } else if(numeric_limit::bits) {
        auto remaining=numeric_limit::aggregate_bits-r.a.size();
        for(std::size_t i=0;i<n;++i)for(auto ak=a.offsets[i];ak<a.offsets[i+1];++ak){
            const auto k=a.columns[ak];
            for(auto bj=b.offsets[k];bj<b.offsets[k+1];++bj){
                auto& cell=r.a[i*n+b.columns[bj]];
                const auto before=mpz_sizeinbase(cell.v,2);
                limited_product(cell,a.a[i*n+k],b.a[k*n+b.columns[bj]]);
                const auto after=mpz_sizeinbase(cell.v,2);
                if(after>before){
                    if(after-before>remaining)numeric_limit::exceeded();
                    remaining-=after-before;
                }else remaining+=before-after;
            }
        }
        return r;
    } else {
        for(std::size_t i=0;i<n;++i)for(std::size_t ak=a.offsets[i];ak<a.offsets[i+1];++ak){const auto k=a.columns[ak];for(std::size_t bj=b.offsets[k];bj<b.offsets[k+1];++bj){const auto j=b.columns[bj];add_product(r.a[i*n+j],a.a[i*n+k],b.a[k*n+j]);}}
    }
    numeric_limit::check_matrix(r);
    return r;
}
template<bool affine=false> static Vector mv(const Matrix& a,const Vector& x) {
    const std::size_t n=a.n,outputs=n-affine;Vector y(outputs);profile(a);
    NativeValues input;const auto* xv=a.fits64?input.read<affine>(x):nullptr;
    if(xv&&safe_bound(a.maximum,input.maximum,n)) {
        for(std::size_t i=0;i<outputs;++i){std::uint64_t q=0;for(std::size_t k=a.offsets[i];k<a.offsets[i+1];++k){const auto j=a.columns[k];q+=a.small[k]*xv[j];}set64(y[i],q);}
    } else if(xv&&outputs>=8&&a.offsets[outputs]>=std::max(4*outputs,outputs*n/4)&&
              (!numeric_limit::bits||(numeric_limit::bits>=128&&outputs<=numeric_limit::aggregate_bits/128))&&
              fits_wide_sum(multiply64_wide(a.maximum,input.maximum),n)) {
        // Nonnegative entries make the row bound valid for every partial sum.
        for(std::size_t i=0;i<outputs;++i){
            WideProduct sum{};
            for(auto k=a.offsets[i];k<a.offsets[i+1];++k)
                add_wide(sum,multiply64_wide(a.small[k],xv[a.columns[k]]));
            set_wide_product(y[i],sum);
        }
        return y;
    } else if(numeric_limit::bits){
        auto remaining=numeric_limit::aggregate_bits;
        for(std::size_t i=0;i<outputs;++i){
            for(auto k=a.offsets[i];k<a.offsets[i+1];++k){
                const auto j=a.columns[k];
                if constexpr(affine)if(j==outputs){numeric_limit::add(y[i].v,y[i].v,a.a[i*n+j].v);continue;}
                limited_product(y[i],a.a[i*n+j],x[j]);
            }
            const auto used=mpz_sizeinbase(y[i].v,2);
            if(used>remaining)numeric_limit::exceeded();
            remaining-=used;
        }
        return y;
    } else for(std::size_t i=0;i<outputs;++i)for(std::size_t k=a.offsets[i];k<a.offsets[i+1];++k){
        const auto j=a.columns[k];
        if constexpr(affine)if(j==outputs){mpz_add(y[i].v,y[i].v,a.a[i*n+j].v);continue;}
        add_product(y[i],a.a[i*n+j],x[j]);
    }
    numeric_limit::check_state(y);
    return y;
}
/* Exact rank one: every 2x2 minor through a nonzero pivot vanishes. */
/* Exact rank one; support masks already belong to the immutable core. */
static bool rank_one(const Matrix& a,const Vector& supports) {
    std::size_t row=0;while(row<a.n&&zero(supports[row]))++row;
    if(row==a.n)return false;
    for(std::size_t i=0;i<a.n;++i)if(!zero(supports[i])&&mpz_cmp(supports[i].v,supports[row].v))return false;
    const auto column=static_cast<std::size_t>(mpz_scan1(supports[row].v,0));
    if(mpz_popcount(supports[row].v)==1)return true;
    const auto& pivot=a.a[row*a.n+column];Z left,right;bool first=true;
    for(std::size_t i=0;i<a.n;++i)if(i!=row&&!zero(supports[i])){
        const auto& other=a.a[i*a.n+column];
        for(std::size_t j=0;j<a.n;++j)if(j!=column&&!zero(a.a[row*a.n+j])){
            const auto& cell=a.a[i*a.n+j];const auto& reference=a.a[row*a.n+j];
            if(first){
                first=false;const auto bits=std::max({mpz_sizeinbase(pivot.v,2),mpz_sizeinbase(other.v,2),mpz_sizeinbase(cell.v,2),mpz_sizeinbase(reference.v,2)});
                if(bits>4096/a.n){
                    const std::uint64_t p=mpz_get_ui(pivot.v)&65535ul,c=mpz_get_ui(cell.v)&65535ul;
                    const std::uint64_t q=mpz_get_ui(other.v)&65535ul,r=mpz_get_ui(reference.v)&65535ul;
                    if(((p*c-q*r)&65535u)!=0)return false;
                    constexpr unsigned long prime=65521;
                    if((std::uint64_t(mpz_fdiv_ui(pivot.v,prime))*mpz_fdiv_ui(cell.v,prime))%prime!=
                       (std::uint64_t(mpz_fdiv_ui(other.v,prime))*mpz_fdiv_ui(reference.v,prime))%prime)return false;
                    mpz_mul(left.v,cell.v,pivot.v);mpz_mul(right.v,other.v,reference.v);
                    if(mpz_cmp(left.v,right.v))return false;
                    // A rational multiple of a primitive integral row is integral
                    // only at an integral scale. Every remaining cell is checked.
                    Z divisor;for(std::size_t k=0;k<a.n;++k)mpz_gcd(divisor.v,divisor.v,a.a[row*a.n+k].v);
                    Vector primitive(a.n);for(std::size_t k=0;k<a.n;++k)if(!zero(a.a[row*a.n+k]))mpz_divexact(primitive[k].v,a.a[row*a.n+k].v,divisor.v);
                    Z scale,remainder;
                    for(std::size_t k=0;k<a.n;++k)if(k!=row&&!zero(supports[k])){
                        mpz_tdiv_qr(scale.v,remainder.v,a.a[k*a.n+column].v,primitive[column].v);
                        if(!zero(remainder))return false;
                        for(std::size_t l=0;l<a.n;++l)if(l!=column&&!zero(primitive[l])){
                            mpz_mul(left.v,scale.v,primitive[l].v);if(mpz_cmp(left.v,a.a[k*a.n+l].v))return false;
                        }
                    }
                    return true;
                }
            }
            mpz_mul(left.v,cell.v,pivot.v);mpz_mul(right.v,other.v,reference.v);
            if(mpz_cmp(left.v,right.v))return false;
        }
    }
    return true;
}

/* Derived only for selected rank-one cores; unit pivots reference the base matrix. */
struct RankRecipe {
    std::size_t row=0,column=0,n=0;bool unit=false,small=true;
    Vector u,v;std::vector<std::uint64_t> us,vs;
    std::uint64_t sumv=0,maxu=0;
    explicit RankRecipe(const Matrix& m):n(m.n){
        std::size_t pivot=0;while(pivot<m.a.size()&&!one(m.a[pivot]))++pivot;if(pivot==m.a.size())pivot=std::numeric_limits<std::size_t>::max();
        unit=pivot!=std::numeric_limits<std::size_t>::max();
        if(unit){row=pivot/n;column=pivot%n;}
        else {
            u.resize(n);v.resize(n);std::size_t base=0;while(zero(m.a[base]))++base;row=base/n;Z g;
            for(std::size_t j=0;j<n;++j)mpz_gcd(g.v,g.v,m.a[row*n+j].v);
            column=n;for(std::size_t j=0;j<n;++j){mpz_divexact(v[j].v,m.a[row*n+j].v,g.v);if(column==n&&!zero(v[j]))column=j;}
            for(std::size_t i=0;i<n;++i)mpz_divexact(u[i].v,m.a[i*n+column].v,v[column].v);
        }
        for(std::size_t i=0;i<n;++i){
            const auto& a=unit?m.a[i*n+column]:u[i];
            const auto& b=unit?m.a[row*n+i]:v[i];
            if(!fits64(a)||!fits64(b)){small=false;break;}
            const auto aa=get64(a),bb=get64(b);
            if(sumv>std::numeric_limits<std::uint64_t>::max()-bb){small=false;break;}
            maxu=std::max(maxu,aa);sumv+=bb;
        }
        if(!unit&&small){
            us.reserve(n);vs.reserve(n);
            for(std::size_t i=0;i<n;++i){us.push_back(get64(u[i]));vs.push_back(get64(v[i]));}
            Vector().swap(u);Vector().swap(v);
        }
    }
    std::uint64_t ui(const Matrix& m,std::size_t i)const{return unit?get64(m.a[i*n+column]):us[i];}
    std::uint64_t vi(const Matrix& m,std::size_t j)const{return unit?get64(m.a[row*n+j]):vs[j];}
    static bool fits(std::uint64_t a,std::uint64_t b){return !a||b<=std::numeric_limits<std::uint64_t>::max()/a;}
    template<bool Add> static void multiply_word(Z& out,const Z& value,std::uint64_t c,
                                                 std::optional<Z>& scratch){
        if constexpr(sizeof(unsigned long)<sizeof(c)){
            if(c>std::numeric_limits<unsigned long>::max()){
                if(!scratch)scratch.emplace();
                set64(*scratch,c);
                if constexpr(Add)mpz_addmul(out.v,value.v,scratch->v);
                else mpz_mul(out.v,value.v,scratch->v);
                return;
            }
        }
        if constexpr(Add)mpz_addmul_ui(out.v,value.v,static_cast<unsigned long>(c));
        else mpz_mul_ui(out.v,value.v,static_cast<unsigned long>(c));
    }
    template<class Scale> Vector apply(const Matrix& m,const Vector& x,Scale get_scale)const{
        Vector out(n);
        if(numeric_limit::bits){
            Z scalar,small_factor;
            for(std::size_t j=0;j<n;++j)if(!zero(x[j])){
                if(!unit&&small)set64(small_factor,vs[j]);
                const auto& coefficient=unit?m.a[row*n+j]:small?small_factor:v[j];
                limited_product(scalar,coefficient,x[j]);
            }
            if(!zero(scalar)){
                const auto& scale=get_scale();
                numeric_limit::multiply(scalar.v,scalar.v,scale.v);
                auto remaining=numeric_limit::aggregate_bits;
                for(std::size_t i=0;i<n;++i){
                    if(!unit&&small)set64(small_factor,us[i]);
                    const auto& coefficient=unit?m.a[i*n+column]:small?small_factor:u[i];
                    numeric_limit::multiply(out[i].v,coefficient.v,scalar.v);
                    const auto used=mpz_sizeinbase(out[i].v,2);
                    if(used>remaining)numeric_limit::exceeded();
                    remaining-=used;
                }
            }else numeric_limit::check_state(out);
            return out;
        }
        NativeValues input;const auto* xs=small?input.read(x):nullptr;
        Z scalar;
        std::optional<Z> wide_factor;
        if(xs&&fits(sumv,input.maximum)){
            std::uint64_t q=0;for(std::size_t j=0;j<n;++j)q+=vi(m,j)*xs[j];if(!q)return out;
            const auto& scale=get_scale();
            if(mpz_sizeinbase(scale.v,2)<=64){const auto c=get64(scale);if(fits(q,c)&&fits(q*c,maxu)){q*=c;for(std::size_t i=0;i<n;++i)set64(out[i],ui(m,i)*q);return out;}}
            set64(scalar,q);if(!one(scale))mpz_mul(scalar.v,scalar.v,scale.v);
        }else{
            if(small){
                for(std::size_t j=0;j<n;++j){
                    const auto c=vi(m,j);
                    if(c==1)mpz_add(scalar.v,scalar.v,x[j].v);
                    else if(c)multiply_word<true>(scalar,x[j],c,wide_factor);
                }
            }
            else for(std::size_t j=0;j<n;++j)add_product(scalar,unit?m.a[row*n+j]:v[j],x[j]);
            if(zero(scalar))return out;
            const auto& scale=get_scale();if(!one(scale))mpz_mul(scalar.v,scalar.v,scale.v);
        }
        if(small){
            for(std::size_t i=0;i<n;++i){
                const auto c=ui(m,i);
                if(c==1)mpz_set(out[i].v,scalar.v);
                else if(c)multiply_word<false>(out[i],scalar,c,wide_factor);
            }
        }
        else for(std::size_t i=0;i<n;++i)mpz_mul(out[i].v,(unit?m.a[i*n+column]:u[i]).v,scalar.v);
        return out;
    }
};
using Cycle=SupportCycle;
using Node=SupportNode;
struct CycleZeroKey {
    const Cycle* cycle;
    std::size_t variable;
    bool operator==(const CycleZeroKey& other)const noexcept{
        return cycle==other.cycle&&variable==other.variable;
    }
};
struct CycleZeroHash {
    std::size_t operator()(const CycleZeroKey& key)const noexcept{
        auto hash=std::hash<const Cycle*>()(key.cycle);
        mix_hash(hash,key.variable);
        return hash;
    }
};
struct CycleZeroRow {
    static constexpr std::uint32_t no_zero=std::numeric_limits<std::uint32_t>::max();
    std::uint32_t first=no_zero,last=0;
    std::unique_ptr<std::uint64_t[]> bits;
#if UINTPTR_MAX == UINT64_MAX
    std::uint64_t occupied=0;
#endif

    std::size_t bit_bytes()const noexcept{
        return bits?(last/64+1)*sizeof(std::uint64_t):0;
    }
};
#if UINTPTR_MAX == UINT64_MAX
static_assert(sizeof(CycleZeroRow)<=2*sizeof(std::uint32_t)+sizeof(Z));
#endif
struct CycleZeroGroup {
    const Cycle* cycle=nullptr;
    std::array<std::uint8_t,64> offsets{};
    std::vector<CycleZeroRow> rows;
};
struct CycleZeros {
    std::unique_ptr<CycleZeroGroup> primary;
    std::unordered_map<CycleZeroKey,CycleZeroRow,CycleZeroHash> rows;
    std::size_t charged=0;
    const Node* last=nullptr;
    std::size_t observer=0,date=0;
};
template<class Mask>using AncestorReaders=std::unordered_map<std::size_t,std::vector<Mask>>;
struct WideAncestorReaders {
    AncestorReaders<Z> readers;
    bool allowed=false;
};
using AncestorCache=std::variant<AncestorReaders<std::uint64_t>,WideAncestorReaders>;
struct Support:SupportGraph {
    std::size_t id=0,n=0;std::vector<Z> rows;
    std::shared_ptr<AncestorCache> ancestors;
};
struct Core;
struct Plan {std::vector<std::size_t> indices;std::weak_ptr<Core> core;};
struct ProjectionCache {std::unordered_map<std::string,std::string> reaches;std::unordered_map<std::string,Plan> plans;};
using RectRows=std::vector<std::vector<std::pair<std::size_t,Z>>>;
struct FixedTransient {std::size_t steps=0;std::vector<std::size_t> active;Core* kernel=nullptr;RectRows prefix;bool ready=false,permutation_rejected=false;};
struct GatherGraph;
struct Scatter {
    bool accepted=false;
    const GatherGraph* permutation=nullptr;
    std::vector<std::vector<std::size_t>> squares;
    std::map<std::size_t,std::vector<std::size_t>> powers;
};
struct SmallPower {Vector modulus;std::vector<std::shared_ptr<const Matrix>> basis;std::vector<Vector> ladder;SmallPower* scalar=nullptr;
        std::vector<Vector>& scalar_ladder(){return scalar?scalar->ladder:ladder;}
        const std::vector<Vector>& scalar_ladder()const{return scalar?scalar->ladder:ladder;}
    };
/* Binary exponents keep byte-for-byte equality and the same persistence. */
#ifdef _MSC_VER
struct PowerKeyHash {
    std::size_t operator()(const std::string&key)const noexcept {
        if(key.size()<=16)return std::hash<std::string>()(key);
        constexpr auto width=sizeof(std::size_t);std::size_t hash=key.size(),offset=0;
        auto mix=[&](std::size_t value){hash^=value+static_cast<std::size_t>(UINT64_C(0x9e3779b97f4a7c15))+(hash<<6)+(hash>>2);};
        while(key.size()-offset>=width){std::size_t value;std::memcpy(&value,key.data()+offset,width);mix(value);offset+=width;}
        if(offset<key.size()){std::size_t value=0;std::memcpy(&value,key.data()+offset,key.size()-offset);mix(value);}return hash;
    }
};
#else
using PowerKeyHash=std::hash<std::string>;
#endif
struct Core {
    std::size_t id=0;Matrix matrix;
    std::vector<Z> rows,columns;
    std::vector<std::shared_ptr<Matrix>> squares;
    using PowerCache=std::unordered_map<std::string,std::shared_ptr<const Matrix>,PowerKeyHash>;
    using RankCache=std::unordered_map<std::string,Z,PowerKeyHash>;
    std::unique_ptr<PowerCache> powers;
    std::unique_ptr<ProjectionCache> projection;
    ProjectionCache& projection_cache(){if(!projection)projection=std::make_unique<ProjectionCache>();return *projection;}
    std::unique_ptr<Plan> live;
    std::unique_ptr<FixedTransient> transient;
    std::unique_ptr<Scatter> scatter;
    std::vector<Pair> coefficients;
    Z trace,second,determinant;
    std::vector<Cubic> cubic_coefficients;
    unsigned small_kind=0,zero_after=0;
    std::unique_ptr<RankCache> rank_factors;
    PowerCache& power_cache(){if(!powers)powers=std::make_unique<PowerCache>();return *powers;}
    RankCache& rank_cache(){if(!rank_factors)rank_factors=std::make_unique<RankCache>();return *rank_factors;}
    std::shared_ptr<Matrix> zero_power;
    std::uint8_t rank_one=0; /* 1: direct; 2: optional linear reader */
    bool stable=false,fixed=false,has_zero_rows=false,is_identity=false,is_zero=false;
    bool support_permutation=false,unit_permutation=false;
};
struct LegacyKey {const Core* core;std::size_t hash;};
struct LegacyKeyHash {std::size_t operator()(const LegacyKey&k)const noexcept{return k.hash;}};
struct LegacyKeyEqual {bool operator()(const LegacyKey&a,const LegacyKey&b)const{
 return a.hash==b.hash&&a.core->matrix.n==b.core->matrix.n&&
 !mpz_cmp(a.core->trace.v,b.core->trace.v)&&!mpz_cmp(a.core->second.v,b.core->second.v)&&!mpz_cmp(a.core->determinant.v,b.core->determinant.v);
}};
static LegacyKey legacy_key(const Core&c){
 std::size_t hash=c.matrix.n;auto mix=[&](std::size_t v){hash^=v+static_cast<std::size_t>(UINT64_C(0x9e3779b97f4a7c15))+(hash<<6)+(hash>>2);};
 for(const auto*z:{&c.trace,&c.second,&c.determinant}){const auto count=mpz_size(z->v);mix(count);mix(mpz_sgn(z->v)<0);for(std::size_t i=0;i<count;++i){const auto limb=static_cast<std::uint64_t>(mpz_getlimbn(z->v,static_cast<mp_size_t>(i)));mix(static_cast<std::size_t>(limb));mix(static_cast<std::size_t>(limb>>32));}}
 return {&c,hash};
}
static bool same_legacy(const Pair&a,const Pair&b){return !mpz_cmp(a.first.v,b.first.v)&&!mpz_cmp(a.second.v,b.second.v);}
static bool same_legacy(const Cubic&a,const Cubic&b){for(std::size_t i=0;i<3;++i)if(mpz_cmp(a[i].v,b[i].v))return false;return true;}
template<class Row>static void merge_legacy(std::vector<Row>&own,std::vector<Row>&known){
 const auto common=std::min(own.size(),known.size());for(std::size_t i=0;i<common;++i)if(!same_legacy(own[i],known[i]))throw std::invalid_argument("conflicting legacy scalar ladder");
 if(own.size()>common){known.reserve(own.size());for(std::size_t i=common;i<own.size();++i)known.push_back(std::move(own[i]));}
 std::vector<Row>().swap(own);
}

/* Base cores live for the entire Engine; only the returned product needs a
   shared owner here. The two input pointers never escape that Engine. */
struct Product {Core* left;Core* right;std::shared_ptr<Core> result;};
struct ProductKey {std::size_t left,right;bool operator==(const ProductKey& other)const noexcept{return left==other.left&&right==other.right;}};
struct ProductHash {std::size_t operator()(const ProductKey& key)const noexcept{return key.left^(key.right+static_cast<std::size_t>(UINT64_C(0x9e3779b97f4a7c15))+(key.left<<6)+(key.left>>2));}};
using SparseRow=std::vector<std::pair<std::size_t,Z>>;
using SparseRows=std::vector<std::shared_ptr<const SparseRow>>;
static constexpr std::size_t pending=std::numeric_limits<std::size_t>::max();
struct Facts {Z zeros;Vector positive;std::vector<Pair> negative;};
static bool subset(const Z& a,const Z& b){Z t;mpz_and(t.v,a.v,b.v);return mpz_cmp(t.v,a.v)==0;}
static bool intersects(mpz_srcptr a,mpz_srcptr b){Z t;mpz_and(t.v,a,b);return !zero(t);}
static Z without(const Z& a,const Z& b){Z t;mpz_com(t.v,b.v);mpz_and(t.v,t.v,a.v);return t;}
static bool zless(const Z& a,const Z& b){return mpz_cmp(a.v,b.v)<0;}
static std::size_t facts_hash(const Facts& facts){
    auto hash=vector_hash(facts.positive,facts.positive.size());
    hash_integer(hash,facts.zeros);
    mix_hash(hash,facts.negative.size());
    for(const auto& pair:facts.negative){hash_integer(hash,pair.first);hash_integer(hash,pair.second);}
    return hash;
}
static bool same_facts(const Facts& a,const Facts& b){
    const auto equal=[](const Z& x,const Z& y){return mpz_cmp(x.v,y.v)==0;};
    return equal(a.zeros,b.zeros)&&
        std::equal(a.positive.begin(),a.positive.end(),b.positive.begin(),b.positive.end(),equal)&&
        std::equal(a.negative.begin(),a.negative.end(),b.negative.begin(),b.negative.end(),
            [&](const Pair& x,const Pair& y){return equal(x.first,y.first)&&equal(x.second,y.second);});
}
static std::size_t guard_rows_hash(const SparseRows& rows){
    auto hash=rows.size();
    for(const auto& row:rows){
        mix_hash(hash,row->size());
        for(const auto& term:*row){mix_hash(hash,term.first);hash_integer(hash,term.second);}
    }
    return hash;
}
static bool same_guard_rows(const SparseRows& a,const SparseRows& b){
    return std::equal(a.begin(),a.end(),b.begin(),b.end(),[](const auto& x,const auto& y){
        return x==y||std::equal(x->begin(),x->end(),y->begin(),y->end(),[](const auto& p,const auto& q){
            return p.first==q.first&&mpz_cmp(p.second.v,q.second.v)==0;
        });
    });
}
static bool normalize(Facts& f){
    for(;;){Vector positive;for(const auto& p:f.positive){auto q=without(p,f.zeros);if(zero(q))return false;positive.push_back(std::move(q));}
        std::sort(positive.begin(),positive.end(),[](const Z& a,const Z& b){auto x=mpz_popcount(a.v),y=mpz_popcount(b.v);return x==y?zless(a,b):x<y;});f.positive.clear();
        for(auto& p:positive){bool covered=false;for(const auto& q:f.positive)if(subset(q,p)){covered=true;break;}if(!covered)f.positive.push_back(std::move(p));}
        std::vector<Pair> negative;Z extra;
        for(const auto& p:f.negative){auto a=without(p.first,f.zeros),b=without(p.second,f.zeros);if(zero(a)||zero(b))continue;Z overlap;mpz_and(overlap.v,a.v,b.v);mpz_ior(extra.v,extra.v,overlap.v);
            for(const auto& q:f.positive){if(subset(q,a))mpz_ior(extra.v,extra.v,b.v);if(subset(q,b))mpz_ior(extra.v,extra.v,a.v);}if(zless(b,a))std::swap(a,b);negative.emplace_back(std::move(a),std::move(b));}
        std::sort(negative.begin(),negative.end(),[](const Pair& a,const Pair& b){int c=mpz_cmp(a.first.v,b.first.v);return c?c<0:zless(a.second,b.second);});negative.erase(std::unique(negative.begin(),negative.end(),[](const Pair& a,const Pair& b){return mpz_cmp(a.first.v,b.first.v)==0&&mpz_cmp(a.second.v,b.second.v)==0;}),negative.end());f.negative=std::move(negative);
        if(zero(extra))return true;mpz_ior(f.zeros.v,f.zeros.v,extra.v);
    }
}
static Z row_support(const SparseRow& row){Z z;for(const auto& p:row)setbit(z.v,p.first);return z;}
static bool row_positive(const SparseRow& row,mpz_srcptr mask){
    return std::any_of(row.begin(),row.end(),[mask](const auto& term){return tstbit(mask,term.first);});
}
static int fact_status(const Facts& f,const Z& support){auto s=without(support,f.zeros);if(zero(s))return 0;for(const auto& p:f.positive)if(subset(p,s))return 1;return -1;}
static bool facts_false(const Facts& f,Vector supports){for(auto& s:supports){s=without(s,f.zeros);if(zero(s))return true;}if(supports.size()==2)for(const auto& p:f.negative)if((subset(supports[0],p.first)&&subset(supports[1],p.second))||(subset(supports[0],p.second)&&subset(supports[1],p.first)))return true;return false;}
#ifdef D0_SQLITE
static bool facts_accept(const Facts& f,const Z& mask){if(intersects(mask.v,f.zeros.v))return false;for(const auto& p:f.positive)if(!intersects(mask.v,p.v))return false;for(const auto& p:f.negative)if(intersects(mask.v,p.first.v)&&intersects(mask.v,p.second.v))return false;return true;}
#endif
struct GuardStateKey {
    std::size_t pc=0,rows=0,facts=0;
    bool operator==(const GuardStateKey& other)const noexcept{
        return pc==other.pc&&rows==other.rows&&facts==other.facts;
    }
};
struct GuardStateHash {
    std::size_t operator()(const GuardStateKey& key)const noexcept{
        auto hash=key.pc;mix_hash(hash,key.rows);mix_hash(hash,key.facts);return hash;
    }
};
struct GuardState : GuardStateKey {
    std::array<std::size_t,2> children{pending,pending};
    std::shared_ptr<Core> matrix;
    std::int8_t certificate=-1;
    // Zero means that the GMP row loop is preferable. The maximum is unprofiled.
    std::uint16_t row_bound=std::numeric_limits<std::uint16_t>::max();
};
struct EventPlan;
struct GuardFlow {
    std::size_t width=0,root=pending,word=pending;std::uint64_t consumed=0;std::vector<pid_row> program;
    std::vector<SparseRows> rows;std::vector<Facts> facts;std::vector<GuardState> states;
    std::unordered_multimap<std::size_t,std::size_t> row_ids,fact_ids,state_ids;
    std::unordered_map<GuardStateKey,std::size_t,GuardStateHash> aliases;
    std::unordered_map<std::string,std::size_t> resolved;
    Support graph;
    std::map<std::pair<std::string,std::string>,std::shared_ptr<Core>> products;
    std::shared_ptr<EventPlan> finite;
    bool finite_checked=false;
    std::size_t console_bytes=0;
    bool console_memory_dirty=false;
    struct NumericChoice {
        std::uint64_t dependencies=0, last_mask=0;
        std::size_t last_leaf=pending;
    } numeric_choice;
};
struct GuardCyclePlan {
    static constexpr std::size_t width_limit=64, tap_limit=128;
    struct Cycle {unsigned char begin,end,tap_begin,tap_end;};
    struct Tap {unsigned char output,phase;std::uint32_t weight;};
    std::vector<Cycle> cycles;
    std::vector<Tap> taps;
    std::vector<unsigned char> order;
    std::uint64_t sinks=0, max_weight=0;
};
struct GuardCycleCache {
    struct Entry {const Core* core=nullptr;std::unique_ptr<GuardCyclePlan> plan;};
    std::array<Entry,64> entries;
};
struct GuardPathCache {
    struct Route {
        const GuardFlow* guard=nullptr;
        std::uint64_t support=0;
        const SupportNode* node=nullptr;
        Core *prefix=nullptr,*alignment=nullptr,*period=nullptr;
    };
    struct Remainder {
        const SupportCycle* cycle=nullptr;
        std::size_t steps=0;
        Core* matrix=nullptr;
    };
    std::array<Route,64> routes;
    std::array<Remainder,64> remainders;
};
#ifdef D0_SQLITE
struct Tree {
    unsigned kind=0;Z value;std::vector<Tree> items;
    Tree()=default;explicit Tree(const Z& z):kind(1),value(z){}explicit Tree(std::size_t n):kind(1),value(size_number(n)){}
    explicit Tree(std::vector<Tree> tuple):kind(3),items(std::move(tuple)){}
};
static Tree tuple(std::initializer_list<Tree> values){return Tree(std::vector<Tree>(values));}
static const std::vector<Tree>& fields(const Tree& tree,std::size_t count=pending){if(tree.kind!=3||(count!=pending&&tree.items.size()!=count))throw std::invalid_argument("invalid guarded snapshot tuple");return tree.items;}
static const Z& natural_tree(const Tree& tree){if(tree.kind!=1||mpz_sgn(tree.value.v)<0)throw std::invalid_argument("invalid guarded snapshot integer");return tree.value;}
static std::size_t tree_size(const Tree& tree){const auto& z=natural_tree(tree);if(!zero(z)&&mpz_sizeinbase(z.v,2)>sizeof(std::size_t)*8)throw std::length_error("guarded snapshot index overflow");std::size_t x=0,count=0;mpz_export(&x,&count,-1,sizeof x,0,0,z.v);return x;}
static Tree optional_index(std::size_t n){return n==pending?Tree():Tree(n);}
#endif
struct Handle {std::size_t width=0;std::vector<std::size_t> active;std::shared_ptr<Core> core;std::shared_ptr<Support> support;std::shared_ptr<GuardFlow> guard;};
struct Event {int kind=0;pid_row row={};};
constexpr std::size_t packed_chain_depth=8;
struct ChainSyntax {
    std::vector<unsigned long> offsets;
    pid_row leaf={};

    std::size_t depth()const{return offsets.size()-1;}
    Event event(std::size_t layer,std::size_t pc)const{
        const auto remaining=depth()-layer;
        if(pc>remaining)return {2,{}};
        if(pc==remaining){
            Event result{0,leaf};
            const auto controls=offsets.back()-offsets[layer];
            for(unsigned role=0;role<3;++role)for(unsigned i=0;i<leaf.size[role];++i)
                result.row.variable[role][i]+=controls;
            return result;
        }
        const auto start=offsets[layer+pc];
        Event result{1,{}};
        result.row.size[0]=1;
        result.row.variable[0][0]=start-offsets[layer];
        if(offsets[layer+pc+1]-start==2){
            result.row.size[2]=1;
            result.row.variable[2][0]=result.row.variable[0][0]+1;
        }
        return result;
    }
};
struct Recipe;
struct EventPlan;
struct HierarchyPieces;
struct HierarchyPlan;
using HierarchyVariants=std::map<std::vector<std::size_t>,std::shared_ptr<HierarchyPieces>>;
struct ChildPlan {std::shared_ptr<Recipe> recipe;std::vector<std::size_t> map;};
struct HierarchySpan {ChildPlan body;bool checked=false;};
struct HierarchyPeel {
    ChildPlan body;
    std::vector<std::pair<std::size_t,std::size_t>> omitted;
};
struct HierarchyWait {
    ChildPlan monitor;
    std::size_t flag=0;
    Z failed_mask{};
    unsigned long failed_after=0;
};
struct HierarchyFramePlan {
    std::optional<hierarchy_accel::Plan> acceleration;
    std::optional<hierarchy_accel::Projection> repeat_projection;
    ChildPlan accelerator_body, idle;
    std::unique_ptr<ChildPlan> repeated_accelerator_body;
    std::unique_ptr<HierarchyWait> wait;
    bool idle_checked=false,wait_checked=false;
};
struct LoweredHierarchy {
    ChildPlan child;
    std::vector<std::size_t> units;
};
struct HierarchyLowering {
    hierarchy_lower::Proofs proofs;
    std::map<std::uint64_t,LoweredHierarchy> variants;
};
struct AutonomousClock {
    struct Observation {ChildPlan child;std::size_t variable=pending;};
    ChildPlan controller, paid_only, threshold, idle;
    const ChildPlan* payload=nullptr;
    std::vector<pid_row> controller_rows, payload_rows;
    hierarchy_clock::Slice paid_slice;
    std::map<std::size_t,Observation> observations;
    hierarchy_lower::Bits payload_sources,payload_targets,shared;
    std::size_t pc=0,end=0,paid=0,paid_global=0,paid_local=0,budget=0,guard=pending;
    bool cuts=false,flat_payload=true,idle_checked=false;
    HierarchyPlan* console_owner=nullptr;
};
struct OrderedClocks {
    struct Call {
        const ChildPlan* payload=nullptr;
        std::unique_ptr<AutonomousClock> observation;
        std::vector<pid_row> rows;
        hierarchy_lower::Bits targets;
        std::size_t paid=0,paid_global=0,quota=0;
        bool flat=true;
    };
    struct Group {
        std::vector<std::size_t> calls,coordinates;
        hierarchy_lower::Bits sources,writes;
        hierarchy_clock::Slice quota_slice;
        std::vector<std::size_t> quota_paid;
        bool d0=true;
    };
    ChildPlan controller;
    std::vector<Call> calls;
    std::vector<Group> groups;
    std::vector<pid_row> rows;
    std::vector<std::size_t> paid;
    hierarchy_lower::Bits additive,control_sources;
};
struct FeedbackSplit {
    struct Payload {ChildPlan child;AutonomousClock clock;};
    std::vector<Event> controller;
    std::vector<std::size_t> next,payments;
    std::vector<Payload> payloads;
    hierarchy_lower::Bits reads,sources,additive;
};
struct RearmedD0Guard {
    struct Variant {unsigned long cutoff=0; std::size_t fanout=0; ChildPlan frozen;};
    std::map<std::uint64_t,Variant> variants;
    ChildPlan idle;
};
struct HierarchyPlan {
    std::vector<std::size_t> next,scope;
    std::vector<std::vector<std::size_t>> consumers,producers;
    std::vector<std::vector<std::size_t>> activation_readers;
    std::map<std::size_t,ChildPlan> bodies;
    std::map<std::size_t,HierarchyPeel> peeled;
    std::map<std::pair<std::size_t,std::size_t>,HierarchySpan> spans;
    HierarchyFramePlan root;
    std::map<std::size_t,HierarchyFramePlan> frames;
    std::unique_ptr<HierarchyLowering> lowering;
    std::unique_ptr<AutonomousClock> autonomous;
    std::unique_ptr<OrderedClocks> ordered;
    std::unique_ptr<hierarchy_feedback::Cone> feedback;
    std::unique_ptr<FeedbackSplit> feedback_split;
    std::shared_ptr<HierarchyPieces> pieces;
    std::unique_ptr<HierarchyVariants> pruned_pieces;
    std::unique_ptr<hierarchy_accel::Projection> mass_projection;
    std::unique_ptr<RearmedD0Guard> rearmed_d0;
    std::unique_ptr<hierarchy_payments::Cache> payments;
    bool pieces_checked=false,lowering_checked=false,autonomous_checked=false,ordered_checked=false,feedback_checked=false;
    bool feedback_payload_pending=false;
    bool feedback_split_checked=false,mass_checked=false,rearmed_d0_checked=false;
    hierarchy_stop_dag::Bound date_bound;
    bool date_bound_checked=false;
    std::size_t settled_after=pending;
    std::size_t console_bytes=0;
    bool console_memory_dirty=false;
};
struct SourceReaders {std::vector<std::uint32_t> offsets,pcs;};
struct ResourcePlan;
struct ResourceInactive;
struct ReductionPlan;
struct ExtensionPlan;
struct SpecialPlan {std::shared_ptr<ResourcePlan> resource;std::shared_ptr<ReductionPlan> reduction;std::shared_ptr<ExtensionPlan> extension;};
struct EventRun {
    std::size_t local, backing, count;
};
struct EventView {
    std::shared_ptr<const std::vector<Event>> backing;
    std::size_t first=0,count=0;
    std::vector<EventRun> runs;

    std::size_t coordinate(std::size_t local)const{
        if(!count)return local;
        for(const auto& run:runs)if(local-run.local<run.count)return run.backing+local-run.local;
        throw std::logic_error("invalid hierarchy view coordinate");
    }
    Event at(std::size_t pc)const{
        auto event=(*backing)[first+pc];
        if(event.kind==2)return event;
        for(unsigned role=0;role<3;++role){
            auto* values=event.row.variable[role];
            for(unsigned i=0;i<event.row.size[role];++i){
                const auto v=values[i];
                bool found=false;
                for(const auto& run:runs)if(v-run.backing<run.count){
                    values[i]=static_cast<unsigned long>(run.local+v-run.backing);
                    found=true;
                    break;
                }
                if(!found)throw std::logic_error("invalid hierarchy view row");
            }
            if(event.row.size[role]==2&&values[0]>values[1])std::swap(values[0],values[1]);
        }
        return event;
    }
};
struct Word {
    std::size_t id=0,width=0,prepared_id=pending,deltas=0,calls=0;Family family=Family::uniform;
    std::vector<pid_row> program;std::vector<Event> events;std::shared_ptr<GuardFlow> guard;
    std::vector<std::size_t> owned,parameters;
    std::vector<std::pair<std::size_t,std::size_t>> call_spans;
    std::map<std::size_t,ChildPlan> children;
    std::unique_ptr<HierarchyPlan> hierarchy;
    bool nonrenewable=false,finitely_replenished=false,finite_checked=false,compact_observer=false,phase_tried=false;
    bool packed_chain=false;
    bool short_pass_used=false;
    mutable bool return_quotient_considered=false;
    std::shared_ptr<EventPlan> event_plan;
    std::unique_ptr<SpecialPlan> special;
    std::unique_ptr<EventView> event_view;
    ResourcePlan* resource()const{return special?special->resource.get():nullptr;}
    ReductionPlan* reduction()const{return special?special->reduction.get():nullptr;}
    ExtensionPlan* extension()const{return special?special->extension.get():nullptr;}
    bool supported()const{return family==Family::uniform||family==Family::guarded||nonrenewable||finitely_replenished||resource()||reduction()||extension();}
    const std::vector<pid_row>& rows()const{return guard?guard->program:program;}
    std::size_t event_count()const{return packed_chain?2*calls+1:event_view&&event_view->count?event_view->count:events.size();}
    bool single_root_call()const{
        return call_spans.size()==1&&call_spans.front().first==0&&call_spans.front().second==event_count();
    }
    Event event_at(std::size_t)const;
    std::vector<Event> event_snapshot()const;
    void ensure_events(){if((packed_chain||event_view)&&events.empty())events=event_snapshot();}
};

struct ChainWord : Word {
    std::shared_ptr<const ChainSyntax> chain;
    std::size_t layer=0;
};

Event Word::event_at(std::size_t pc)const{
    if(!events.empty())return events[pc];
    if(event_view&&event_view->count)return event_view->at(pc);
    const auto& compact=static_cast<const ChainWord&>(*this);
    return compact.chain->event(compact.layer,pc);
}

std::vector<Event> Word::event_snapshot()const{
    if(!events.empty()||(!packed_chain&&!event_view))return events;
    std::vector<Event> result;
    result.reserve(event_count());
    for(std::size_t pc=0;pc<event_count();++pc)result.push_back(event_at(pc));
    return result;
}

struct Part {std::shared_ptr<Word> word;std::vector<std::size_t> map,scatter,known_scatter;};
struct Owner {std::size_t part=pending,local=pending;};
struct HierarchyPieces {
    std::vector<Part> parts;
    std::vector<Owner> owners;
    std::vector<bool> additive;
    std::vector<std::vector<std::size_t>> original_calls;
};
struct HierarchyCallOrigin {
    const HierarchyCallOrigin* previous;
    Word& original;
    const Part& reduced;
    const std::vector<std::size_t>& indices;
};
struct HierarchyReductionScope {
    unsigned* depth;
    explicit HierarchyReductionScope(unsigned* counter):depth(counter){if(depth)++*depth;}
    ~HierarchyReductionScope(){if(depth)--*depth;}
};
struct AdditivePower {
    static constexpr std::size_t max_width=64, max_terms=256;
    std::vector<std::uint16_t> offsets;
    std::vector<unsigned char> columns;
    std::vector<std::uint32_t> coefficients;
    std::uint64_t row_bound=0, input_mask=0;
    std::array<std::uint64_t,8> supports;
    unsigned known=0, next=0;

    bool learned(std::uint64_t support)const{
        return std::find(supports.begin(),supports.begin()+known,support)!=supports.begin()+known;
    }
    void remember(std::uint64_t support){
        supports[next]=support;
        if(known<supports.size())++known;
        if(++next==supports.size())next=0;
    }
};
struct AdditiveRecipe;
struct Recipe {
    std::size_t id=0,width=0;
    bool complete=true,d0_complete=true,identity_part=false,has_calls=false;
    bool additive_checked=false,has_shared_sinks=false;
    std::vector<Part> parts;
    std::vector<std::size_t> readonly,known,readonly_scatter,supported_indices;
    std::vector<Owner> owners;
    std::unique_ptr<AdditiveRecipe> additive_recipe;
    mutable bool grouped=false;
    mutable std::vector<std::size_t> group_parts,group_ends;

    const std::vector<std::size_t>& readonly_variables()const{
        return identity_part?parts.front().word->parameters:readonly;
    }
    Owner owner(std::size_t variable)const{
        if(!identity_part)return owners[variable];
        const auto& parameters=parts.front().word->parameters;
        return std::binary_search(parameters.begin(),parameters.end(),variable)?Owner{}:Owner{0,variable};
    }
    bool shared_sink(std::size_t variable)const{
        return has_shared_sinks&&owners[variable].part==pending&&owners[variable].local!=pending;
    }
};
struct AdditiveRecipe final : Recipe {
    struct PowerSlot {
        std::unique_ptr<AdditivePower> power;
        unsigned long horizon=0;
        unsigned repeats=0;
    };
    static constexpr std::size_t extra_slots=6, power_bytes=64*1024;
    std::array<PowerSlot,2> uniform_powers;
    std::vector<PowerSlot> extra_powers;
    bool uniform=false;
};
#ifndef D0_WEB
class HierarchyLane {
    std::mutex mutex;
    std::condition_variable ready;
    std::packaged_task<void()> task;
    bool closing=false;

    void run(){
        for(;;){
            std::packaged_task<void()> job;
            {
                std::unique_lock<std::mutex> lock(mutex);
                ready.wait(lock,[&]{return closing||task.valid();});
                if(closing&&!task.valid())return;
                job=std::move(task);
            }
            job();
        }
    }

public:
    Engine engine;
    std::map<std::size_t,std::shared_ptr<Word>> words;

    HierarchyLane():thread([this]{run();}){}
    ~HierarchyLane(){
        {
            std::lock_guard<std::mutex> lock(mutex);
            closing=true;
        }
        ready.notify_one();
        thread.join();
    }

    std::future<void> submit(std::packaged_task<void()> job){
        auto result=job.get_future();
        {
            std::lock_guard<std::mutex> lock(mutex);
            task=std::move(job);
        }
        ready.notify_one();
        return result;
    }

private:
    std::thread thread;
};

struct HierarchyWork {
    inline static thread_local bool dispatching=false;
    struct Dispatch {
        bool previous;
        explicit Dispatch(bool active=true) noexcept
            :previous(std::exchange(dispatching,dispatching||active)){}
        ~Dispatch(){dispatching=previous;}
    };
    using Key=std::tuple<std::size_t,std::size_t,std::size_t,std::string>;
    struct Cost {std::int64_t last=0,estimate=0;};
    std::map<Key,Cost> costs;
    std::vector<std::unique_ptr<HierarchyLane>> lanes;
};
#endif
/* Observer rows never participate in support masks. */
struct ResourceOperator {std::shared_ptr<Core> matrix;RectRows debit;std::vector<std::weak_ptr<ResourceOperator>> powers;};
struct ResourceKey {const Core* matrix;const RectRows* debit;std::size_t hash;};
struct ResourceKeyHash {std::size_t operator()(const ResourceKey& key)const noexcept{return key.hash;}};
static bool same_resource_debit(const RectRows& a,const RectRows& b){
    if(a.size()!=b.size())return false;
    for(std::size_t i=0;i<a.size();++i){
        const auto& left=a[i];
        const auto& right=b[i];
        if(left.size()!=right.size())return false;
        for(std::size_t j=0;j<left.size();++j)
            if(left[j].first!=right[j].first||mpz_cmp(left[j].second.v,right[j].second.v))return false;
    }
    return true;
}
struct ResourceKeyEqual {
    bool operator()(const ResourceKey& a,const ResourceKey& b)const{
        return a.matrix==b.matrix&&a.hash==b.hash&&same_resource_debit(*a.debit,*b.debit);
    }
};
static ResourceKey resource_key(const Core& matrix,const RectRows& debit){
    std::size_t hash=matrix.id;
    const auto mix=[&](std::size_t value){hash^=value+static_cast<std::size_t>(UINT64_C(0x9e3779b97f4a7c15))+(hash<<6)+(hash>>2);};
    mix(debit.size());
    for(const auto& row:debit){
        mix(row.size());
        for(const auto& term:row){
            mix(term.first);const auto count=mpz_size(term.second.v);mix(count);
            for(std::size_t i=0;i<count;++i){
                const auto limb=static_cast<std::uint64_t>(mpz_getlimbn(term.second.v,static_cast<mp_size_t>(i)));
                mix(static_cast<std::size_t>(limb));mix(static_cast<std::size_t>(limb>>32));
            }
        }
    }
    return {&matrix,&debit,hash};
}
// A proof depends on the observer coefficients restricted to active inputs.
struct ResourceObserverKey {
    const SparseRow* row;
    std::size_t hash;
};
struct ResourceObserverHash {
    std::size_t operator()(const ResourceObserverKey& key)const noexcept{return key.hash;}
};
struct ResourceObserverEqual {
    const Vector& values;

    bool operator()(const ResourceObserverKey& a,const ResourceObserverKey& b)const{
        if(a.hash!=b.hash)return false;
        auto left=a.row->begin(),right=b.row->begin();
        for(;;){
            while(left!=a.row->end()&&zero(values[left->first]))++left;
            while(right!=b.row->end()&&zero(values[right->first]))++right;
            if(left==a.row->end()||right==b.row->end())
                return left==a.row->end()&&right==b.row->end();
            if(left->first!=right->first||mpz_cmp(left->second.v,right->second.v))return false;
            ++left;
            ++right;
        }
    }
};
struct ResourceCycle;
struct SparseResourceEdge;
struct ResourceNode {
    ResourceCycle* cycle=nullptr;
    ResourceCycle* phase_prefix=nullptr;
    std::size_t phase=0;
    Z next;
    std::size_t barrier=pending;
    std::shared_ptr<ResourceOperator> op;
    std::shared_ptr<const SparseResourceEdge> sparse;
};
struct ResourceFunctional {
    std::vector<std::size_t> following,depth,phase,owner,order;
    std::vector<std::vector<std::size_t>> cycles,jumps;
    std::size_t height=0;Z period{1ul};
    explicit ResourceFunctional(std::vector<std::size_t> next):following(std::move(next)),depth(following.size(),pending),phase(following.size()),owner(following.size(),pending){
        std::vector<std::size_t> mark(following.size(),pending),position(following.size());
        for(std::size_t start=0;start<following.size();++start){if(depth[start]!=pending)continue;std::vector<std::size_t> path;auto current=start;while(depth[current]==pending&&mark[current]!=start){mark[current]=start;position[current]=path.size();path.push_back(current);current=following[current];}auto cut=path.size();if(depth[current]==pending){cut=position[current];auto id=cycles.size();cycles.emplace_back(path.begin()+static_cast<std::ptrdiff_t>(cut),path.end());for(std::size_t i=0;i<cycles.back().size();++i){auto v=cycles.back()[i];depth[v]=0;phase[v]=i;owner[v]=id;}auto length=size_number(cycles.back().size());mpz_lcm(period.v,period.v,length.v);}for(auto at=cut;at-->0;){auto v=path[at],next_v=following[v];depth[v]=depth[next_v]+1;phase[v]=phase[next_v];owner[v]=owner[next_v];height=std::max(height,depth[v]);order.push_back(v);}}
    }
    std::size_t short_index(std::size_t v,std::size_t count){if(jumps.empty())jumps.push_back(following);for(std::size_t bit=0;count;count>>=1,++bit){if(jumps.size()==bit){const auto& prior=jumps.back();std::vector<std::size_t> next(prior.size());for(std::size_t i=0;i<prior.size();++i)next[i]=prior[prior[i]];jumps.push_back(std::move(next));}if(count&1)v=jumps[bit][v];}return v;}
    Vector state(const Vector& values,mpz_srcptr count){std::vector<std::size_t> residues(cycles.size());for(std::size_t i=0;i<cycles.size();++i)residues[i]=size_remainder(count,cycles[i].size());Vector out(values.size());for(std::size_t i=0;i<values.size();++i){std::size_t source;if(compare_size(count,depth[i])<0)source=short_index(i,size_value(copy(count)));else{const auto& cycle=cycles[owner[i]];auto length=cycle.size(),shift=(residues[owner[i]]+length-depth[i]%length)%length;source=cycle[(phase[i]+shift)%length];}out[i]=values[source];}return out;}
};
struct ResourceFunctionalQuery {
    ResourceFunctional& graph;const Vector& values;const RectRows& rows;
    std::vector<Vector> prefixes;Vector tails,masses;std::vector<std::size_t> columns;
    ResourceFunctionalQuery(ResourceFunctional& g,const Vector& v,const RectRows& b):graph(g),values(v),rows(b),tails(v.size()),masses(g.cycles.size()){
        for(std::size_t i=0;i<g.cycles.size();++i){Vector prefix;prefix.emplace_back();for(auto col:g.cycles[i]){Z next=prefix.back();mpz_add(next.v,next.v,v[col].v);prefix.push_back(std::move(next));}masses[i]=prefix.back();prefixes.push_back(std::move(prefix));}for(auto i:g.order){tails[i]=v[i];mpz_add(tails[i].v,tails[i].v,tails[g.following[i]].v);}std::vector<bool> used(v.size(),false);for(const auto& row:b)for(const auto& term:row)if(!used[term.first]){used[term.first]=true;columns.push_back(term.first);}}
    Vector debit(mpz_srcptr count){Vector bases(graph.cycles.size());std::vector<std::size_t> residues(graph.cycles.size());for(std::size_t i=0;i<bases.size();++i){Z q,r;auto length=size_number(graph.cycles[i].size());mpz_fdiv_qr(q.v,r.v,count,length.v);residues[i]=size_value(r);mpz_mul(bases[i].v,q.v,masses[i].v);}Vector summed(values.size());for(auto i:columns){if(compare_size(count,graph.depth[i])<0){summed[i]=tails[i];auto end=graph.short_index(i,size_value(copy(count)));mpz_sub(summed[i].v,summed[i].v,tails[end].v);continue;}auto owner=graph.owner[i],length=graph.cycles[owner].size(),depth=graph.depth[i],start=graph.phase[i];summed[i]=tails[i];mpz_add(summed[i].v,summed[i].v,bases[owner].v);auto quotient=depth/length+(residues[owner]<depth%length?1:0);if(quotient)mpz_submul(summed[i].v,size_number(quotient).v,masses[owner].v);auto tail=(residues[owner]+length-depth%length)%length,end=start+tail;const auto& prefix=prefixes[owner];if(end<=length){mpz_add(summed[i].v,summed[i].v,prefix[end].v);mpz_sub(summed[i].v,summed[i].v,prefix[start].v);}else{mpz_add(summed[i].v,summed[i].v,prefix.back().v);mpz_sub(summed[i].v,summed[i].v,prefix[start].v);mpz_add(summed[i].v,summed[i].v,prefix[end-length].v);}}Vector out(rows.size());for(std::size_t r=0;r<rows.size();++r)for(const auto& term:rows[r])add_product(out[r],term.second,summed[term.first]);return out;}
};
struct ResourceCycle {std::shared_ptr<ResourceCycle> stride2;bool stride_checked=false;std::vector<Z> masks;std::shared_ptr<ResourceOperator> op;Vector ratios;std::vector<std::shared_ptr<Core>> ratio_powers;std::vector<RectRows> derivatives;std::vector<std::size_t> observer_alias,indices;std::shared_ptr<Core> state;std::shared_ptr<ResourceFunctional> functional;std::shared_ptr<ResourceOperator> numeric_op;std::vector<std::size_t> numeric_group;RectRows functional_debit;unsigned state_kind=0;std::size_t state_degree=0;int scalar=-1;};
struct ResourcePlan {
    std::vector<std::size_t> resources,index;
    Z consumed,ordinary_sources;
    Vector weights;
    std::map<std::string,ResourceNode> nodes;
    std::map<std::string,ResourceCycle> blocks;
    std::map<std::string,ResourceCycle*> cycles,prefixes;
    std::shared_ptr<Recipe> tail,ordinary;
    std::vector<std::size_t> tail_map,ordinary_map;
    bool tail_ready=false,ordinary_ready=false,noninflating=true;
    std::unordered_map<std::string,std::shared_ptr<ResourceInactive>> inactive;

    Z phase(const Z& mask)const{
        Z active;
        for(auto v:resources)if(tstbit(mask.v,v))setbit(active.v,v);
        return active;
    }
};
static std::string resource_block_key(const std::vector<Z>& masks){
    std::string key;
    for(const auto& mask:masks){
        key+=mask.str();
        key+=',';
    }
    return key;
}
struct ReducedMode {std::shared_ptr<Recipe> recipe;std::vector<std::size_t> map;};
#include "pair_phases.hpp"
using ReturnPlan=pid_finite_returns::Plan;
struct ExtensionPlan {
    unsigned kind=0;
    std::size_t steps=0;Z keep;
    std::shared_ptr<Recipe> tail;
    std::vector<std::size_t> map;
    std::shared_ptr<PairPhasePlan> pair;
    std::shared_ptr<ReturnPlan> returns;
    std::unique_ptr<pid_finite_returns::Spec> return_spec;
};
using ActivityLookup=std::function<const Node&(mpz_srcptr)>;
using Activity=pid_d0_activity::Queries<ActivityLookup>;
struct ReductionPlan {Z consumed;std::vector<std::size_t> map;std::size_t width=0;std::vector<std::size_t> dead;std::vector<std::pair<std::size_t,std::size_t>> pairs;std::vector<unsigned char> guards;std::vector<pid_row> body;std::map<std::string,ReducedMode> modes;};
/* kind 1 stores a delay; kind 2 stores a successor mask. */
struct EventAnswer {unsigned kind=0;Z value;std::size_t pc=0;};
struct FiniteLink {Z delay,next;std::vector<std::pair<std::size_t,std::size_t>> supplies;};
struct FinitePrefix {Z steps,terminal;std::shared_ptr<Core> matrix;};
struct Supply {Z pass;std::size_t pc=pending;};
struct ZeroAnswer {bool finite=false;Z step;};
struct GatherGraph {std::vector<std::size_t> pred,order,starts;std::vector<bool> cyclic;};
struct FusionBlock {std::size_t part=0;Z mask;std::vector<std::size_t> active;Core* matrix=nullptr;};
struct Fusion {std::vector<FusionBlock> blocks;std::shared_ptr<GatherGraph> graph;};
struct FiniteData {std::vector<bool> markers,supply_finite,produced;std::unordered_map<std::string,FiniteLink> links;std::unordered_map<std::string,FinitePrefix> prefixes;std::unordered_map<std::string,std::map<std::size_t,Supply>> supplies;std::unordered_map<std::string,std::map<std::size_t,ZeroAnswer>> zeros;std::unordered_map<std::string,std::shared_ptr<Fusion>> fusions;};
using ChangedRows=std::map<std::size_t,std::shared_ptr<const SparseRow>>;
struct SparseOperator {
    std::size_t width=0;
    std::vector<std::pair<std::size_t,std::shared_ptr<const SparseRow>>> rows;
    auto row(std::size_t index) const {
        const auto found=std::lower_bound(rows.begin(),rows.end(),index,
            [](const auto& item,std::size_t value){return item.first<value;});
        return found!=rows.end()&&found->first==index?found:rows.end();
    }
};
struct SparseResourceEdge {SparseOperator state;RectRows debit;};
struct DeltaTransition {
    const SparseOperator* projection=nullptr;
    Z endpoint;
    bool has_endpoint=false;
};
using DeltaRows=std::vector<SparseRow>;
struct DeltaLadder {
    std::array<std::unique_ptr<DeltaRows>,10> powers;
    std::size_t bytes=0;
    bool full=false;
    bool stable=false;
};
struct DeltaUniform {
    std::unique_ptr<DeltaLadder> ladder;
    std::size_t exponent=0;
    ChangedRows rows;
    bool powered=false;
};
struct DeltaData {
    std::vector<bool> selected;
    std::vector<std::size_t> mask_parts;
    std::unordered_map<std::string,DeltaTransition> transitions;
    std::size_t endpoint_count=0;
    std::unique_ptr<DeltaUniform> uniform;
    bool uniform_checked=false;
};
struct EventPlan {Word* word=nullptr;std::shared_ptr<Recipe> background;Z consumed,background_sources;std::vector<std::size_t> map,inverse,source_index,sources;std::vector<std::vector<std::size_t>> cuts;std::unordered_map<std::string,EventAnswer> answers;std::map<std::tuple<std::size_t,std::size_t,std::string>,bool> observations;bool finite=false,one_pass=false;std::unique_ptr<FiniteData> f;std::unique_ptr<DeltaData> d;std::unique_ptr<SourceReaders> source_readers;};
struct ProjectedObservation {
    Z live;
    std::vector<std::size_t> pcs;
    std::size_t cut=0;
};
using ObservationKey=std::tuple<std::size_t,std::size_t,std::size_t>;
struct ProjectedObservers {
    static constexpr std::size_t byte_limit=64u<<10;
    std::map<ObservationKey,ProjectedObservation> readers;
    std::size_t row_bytes=0;
};
struct ChildGuardProof {
    struct Row {std::uint64_t required,source,targets;};
    std::vector<Row> rows;
    std::uint64_t live=0,last_mask=0;
    std::array<unsigned char,8> coordinates{};
    unsigned count=0;
    std::size_t first=pending;
    bool ready=false;
};
using ChildGuardProofs=std::map<std::pair<std::size_t,std::size_t>,std::optional<ChildGuardProof>>;
struct StopProjection {
    std::vector<std::size_t> coordinates;
    std::size_t variable=0;
    unsigned long attempt=0;
    std::unique_ptr<l0::Program> program;
};
struct StopProjections {
    using Key=std::pair<std::size_t,std::size_t>;
    struct Recent {Key key{pending,pending};unsigned queries=0;};
    static constexpr unsigned warm_queries=16;
    std::array<Recent,8> recent{};
    std::size_t next=0;
    std::map<Key,StopProjection> plans;
    std::shared_ptr<l0::Ledger> ledger;
};
struct HierarchyDateSlices {
    struct Temporary {
        std::unique_ptr<Engine> engine;
        ChildPlan plan;
        std::size_t bytes=0;
        std::uint64_t last=0;
    };
    static constexpr std::size_t spill_limit=1u<<20;
    std::map<StopProjections::Key,ChildPlan> plans;
    std::set<StopProjections::Key> rejected;
    std::map<StopProjections::Key,Temporary> spill;
    std::size_t spill_bytes=0,metadata_bytes=0;
    std::uint64_t query=0;

    std::size_t bytes()const noexcept{return sizeof(*this)+metadata_bytes+spill_bytes;}

    void discard(decltype(spill)::iterator entry){
        spill_bytes-=entry->second.bytes;
        spill.erase(entry);
    }

    void account(decltype(spill)::iterator entry,std::size_t engine_bytes){
        auto& saved=entry->second;
        const auto bytes=sizeof(Temporary)+sizeof(StopProjections::Key)+4*sizeof(void*)+
            saved.plan.map.capacity()*sizeof(std::size_t)+engine_bytes;
        if(bytes>spill_limit){discard(entry);return;}
        spill_bytes=spill_bytes-saved.bytes+bytes;
        saved.bytes=bytes;
        saved.last=++query;
        while(spill_bytes>spill_limit){
            const auto oldest=std::min_element(spill.begin(),spill.end(),[](const auto& left,const auto& right){
                return left.second.last<right.second.last;
            });
            discard(oldest);
        }
    }
};
/* A pass only needs candidates whose first source was positive, or becomes
   positive before their original position. Guards are tested at that position.
   The CSR is linear in source size; no per-variable wide instruction bitsets. */
struct ResourceInactive {EventAnswer event;std::shared_ptr<GatherGraph> graph;std::vector<std::size_t> zeros;};
struct PassCursor {
    const SourceReaders* readers=nullptr;Z candidates;std::size_t cursor=0,count=0,visits=0;
    PassCursor(const Word& w,const Z& mask):count(w.rows().size()){
        if(!w.event_plan||count<64||count>std::numeric_limits<std::uint32_t>::max())return;
        if(!w.event_plan->source_readers){std::size_t active=0;for(const auto& row:w.rows())if(tstbit(mask.v,row.variable[0][0])&&++active>count/4)return;auto index=std::make_unique<SourceReaders>();index->offsets.assign(w.width+1,0);for(const auto& row:w.rows())++index->offsets[row.variable[0][0]+1];for(std::size_t i=1;i<index->offsets.size();++i)index->offsets[i]+=index->offsets[i-1];auto next=index->offsets;index->pcs.resize(count);for(std::size_t pc=0;pc<count;++pc)index->pcs[next[w.rows()[pc].variable[0][0]]++]=static_cast<std::uint32_t>(pc);w.event_plan->source_readers=std::move(index);}
        readers=w.event_plan->source_readers.get();std::size_t active=0;
        for(auto bit=mpz_scan1(mask.v,0);bit!=std::numeric_limits<mp_bitcnt_t>::max();bit=mpz_scan1(mask.v,bit+1)){auto v=static_cast<std::size_t>(bit);active+=readers->offsets[v+1]-readers->offsets[v];if(active>count/4){readers=nullptr;return;}for(auto at=readers->offsets[v];at<readers->offsets[v+1];++at)setbit(candidates.v,readers->pcs[at]);}
    }
    std::size_t next(){if(!readers)return cursor<count?cursor++:pending;if(visits>=8&&cursor/4<visits){readers=nullptr;return cursor<count?cursor++:pending;}auto pc=mpz_scan1(candidates.v,bit_index(cursor));if(pc==std::numeric_limits<mp_bitcnt_t>::max())return pending;cursor=static_cast<std::size_t>(pc)+1;++visits;return static_cast<std::size_t>(pc);}
    void produced(const pid_row& row){if(readers)for(unsigned i=0;i<row.size[2];++i){auto v=row.variable[2][i];for(auto at=readers->offsets[v];at<readers->offsets[v+1];++at){auto pc=readers->pcs[at];if(pc>=cursor)setbit(candidates.v,pc);}}}
};
template<class F>static void pass_rows(const Word& w,const Z& mask,F&& visit){
    if(w.rows().size()<64){for(std::size_t pc=0;pc<w.rows().size();++pc)if(visit(pc,w.rows()[pc])==2)return;return;}
    PassCursor cursor(w,mask);if(!cursor.readers){for(std::size_t pc=0;pc<w.rows().size();++pc)if(visit(pc,w.rows()[pc])==2)return;return;}for(auto pc=cursor.next();pc!=pending;pc=cursor.next()){auto action=visit(pc,w.rows()[pc]);if(action==2)return;if(action==1)cursor.produced(w.rows()[pc]);}
}
#ifdef D0_SQLITE
static Tree event_tree(const EventAnswer& answer){if(answer.kind==1)return tuple({Tree(std::size_t(1)),Tree(answer.value),Tree(answer.pc)});if(answer.kind==2)return tuple({Tree(std::size_t(2)),Tree(answer.value)});return tuple({Tree(std::size_t(0))});}
static EventAnswer read_event(const Tree& tree){const auto& f=fields(tree);if(f.empty())throw std::invalid_argument("empty cached event");auto kind=tree_size(f[0]);if(kind>2||f.size()!=(kind==0?1u:kind==1?3u:2u))throw std::invalid_argument("invalid cached event");EventAnswer answer;answer.kind=static_cast<unsigned>(kind);if(kind==1){answer.value=natural_tree(f[1]);answer.pc=tree_size(f[2]);}else if(kind==2)answer.value=natural_tree(f[1]);return answer;}
static EventAnswer merge_event(const EventAnswer& old,const EventAnswer& next){if(old.kind==next.kind){if((old.kind==1&&(mpz_cmp(old.value.v,next.value.v)||old.pc!=next.pc))||(old.kind==2&&mpz_cmp(old.value.v,next.value.v)))throw std::invalid_argument("conflicting cached event");return old;}if(old.kind==2){if(next.kind==1&&zero(next.value))throw std::invalid_argument("partial event conflicts with immediate hit");return next;}if(next.kind==2){if(old.kind==1&&zero(old.value))throw std::invalid_argument("immediate event conflicts with partial hit");return old;}throw std::invalid_argument("conflicting cached event");}
static Tree destination_tree(const std::vector<std::size_t>& map){std::vector<Tree> out;for(auto at:map){Z index;if(at==pending)mpz_set_si(index.v,-1);else index=size_number(at);out.emplace_back(index);}return Tree(std::move(out));}
static std::vector<std::size_t> read_destinations(const Tree& tree,std::size_t width){std::vector<std::size_t> out;for(const auto& entry:fields(tree,width)){if(entry.kind==1&&mpz_cmp_si(entry.value.v,-1)==0)out.push_back(pending);else{auto at=tree_size(entry);if(at>=width)throw std::invalid_argument("scatter destination exceeds width");out.push_back(at);}}return out;}
static Tree scatter_tree(const Scatter& plan){if(!plan.accepted)return tuple({Tree(std::size_t(1)),Tree(),Tree(std::vector<Tree>()),Tree(std::vector<Tree>())});std::vector<Tree> squares,powers;for(const auto& map:plan.squares)squares.push_back(destination_tree(map));for(const auto& item:plan.powers)powers.push_back(tuple({Tree(item.first),destination_tree(item.second)}));return tuple({Tree(std::size_t(1)),destination_tree(plan.squares.front()),Tree(std::move(squares)),Tree(std::move(powers))});}
static Tree delta_operator_tree(const SparseOperator& op){std::vector<Tree> rows;for(const auto& row:op.rows){std::vector<Tree> terms;for(const auto& term:*row.second)terms.push_back(tuple({Tree(term.first),Tree(term.second)}));rows.push_back(tuple({Tree(row.first),Tree(std::move(terms))}));}return tuple({Tree(std::size_t(1)),Tree(op.width),Tree(std::move(rows))});}
#endif
static void key_uint(std::string& key,std::uint64_t value){while(value>=128){key.push_back(static_cast<char>((value&127)|128));value>>=7;}key.push_back(static_cast<char>(value));}
static void key_row(std::string& key,const pid_row& row){
    key.push_back(static_cast<char>(row.size[0]|(row.size[1]<<2)|(row.size[2]<<4)));
    for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)
        key_uint(key,row.variable[role][i]);
}
static std::string rows_key(std::size_t width,const std::vector<pid_row>& program){
    // The initial byte distinguishes flat words from events and packed chains.
    std::string key(1,'R');
    key_uint(key,width);
    for(const auto& row:program)key_row(key,row);
    return key;
}
static void key_event(std::string& key,const Event& event){
    key.push_back(static_cast<char>(event.kind));
    if(event.kind!=2)key_row(key,event.row);
}
static std::string pid_key(mpz_srcptr pid,const pid_limits* limits){
    if(mpz_sgn(pid)<=0||(limits&&limits->mask>15))throw std::invalid_argument("invalid PID or limits");
    const auto bytes=mask_key(pid);std::string key;key_uint(key,bytes.size());key+=bytes;
    const auto mask=limits?limits->mask:0;key_uint(key,mask);
    if(limits)for(unsigned i=0;i<4;++i)if(mask&(1u<<i))key_uint(key,limits->value[i]);return key;
}
static void normalize_row(pid_row& row,std::vector<std::size_t>& local,std::vector<std::size_t>& map){
    const auto bind=[&](unsigned long variable){
        auto& position=local[variable];
        if(position==pending){position=map.size();map.push_back(variable);}
        return position;
    };
    for(unsigned role=0;role<3;++role){
        auto& variables=row.variable[role];
        if(!row.size[role])continue;
        if(row.size[role]==1){
            variables[0]=static_cast<unsigned long>(bind(variables[0]));
            continue;
        }
        // Existing local indices precede new ones. Introduce two new indices
        // by increasing global variable, including in projected rows.
        if(local[variables[0]]==pending&&local[variables[1]]==pending&&variables[0]>variables[1])
            std::swap(variables[0],variables[1]);
        const auto left=bind(variables[0]),right=bind(variables[1]);
        variables[0]=static_cast<unsigned long>(std::min(left,right));
        variables[1]=static_cast<unsigned long>(std::max(left,right));
    }
}
struct FlatLane {std::vector<pid_row> rows;std::vector<std::size_t> map;};

static std::vector<FlatLane> flat_additive_lanes(std::size_t width,const std::vector<pid_row>& rows){
    if(rows.size()<2)return {};
    constexpr unsigned char read=1,written=2,twice=4;
    std::vector<unsigned char> flags(width);
    for(const auto& row:rows){
        for(unsigned i=0;i<row.size[0];++i)flags[row.variable[0][i]]|=read|written;
        for(unsigned i=0;i<row.size[1];++i)flags[row.variable[1][i]]|=read;
        for(unsigned i=0;i<row.size[2];++i){
            auto& flag=flags[row.variable[2][i]];
            flag|=(flag&written)?twice:written;
        }
    }
    if(std::find(flags.begin(),flags.end(),written|twice)==flags.end())return {};

    // Only a coordinate that both reads and writes can carry state between
    // instructions. A sink has no effect on the ordering of its writers.
    std::vector<std::size_t> parent(width);
    std::iota(parent.begin(),parent.end(),std::size_t{0});
    const auto root=[&](std::size_t v){
        while(parent[v]!=v){parent[v]=parent[parent[v]];v=parent[v];}
        return v;
    };
    for(const auto& row:rows){
        const auto source=row.variable[0][0];
        for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i){
            const auto v=row.variable[role][i];
            if((flags[v]&(read|written))==(read|written))parent[root(v)]=root(source);
        }
    }
    const auto first=root(rows.front().variable[0][0]);
    if(std::all_of(rows.begin()+1,rows.end(),[&](const auto& row){return root(row.variable[0][0])==first;}))
        return {};

    std::vector<FlatLane> lanes;
    std::vector<std::size_t> indices(width,pending),local(width,pending);
    for(const auto& row:rows){
        auto& index=indices[root(row.variable[0][0])];
        if(index==pending){index=lanes.size();lanes.emplace_back();}
        lanes[index].rows.push_back(row);
    }
    for(auto& lane:lanes){
        for(auto& row:lane.rows)normalize_row(row,local,lane.map);
        for(auto coordinate:lane.map)local[coordinate]=pending;
    }
    return lanes;
}
#ifdef D0_SQLITE
struct ForeignEntry {std::shared_ptr<Core> owner,other,result;unsigned slot=0;std::string key,value;std::vector<std::size_t> indices;};
#endif
using LegacyIndex=std::unordered_map<LegacyKey,Core*,LegacyKeyHash,LegacyKeyEqual>;
using SmallIndex=std::unordered_map<SupportKey,SmallPower*,SupportKeyHash,SupportKeyEqual>;
struct CacheFileId {
    std::uintmax_t device, file;
    bool operator==(const CacheFileId& other) const noexcept {
        return device==other.device&&file==other.file;
    }
    bool operator!=(const CacheFileId& other) const noexcept { return !(*this==other); }
};
#ifdef D0_SQLITE
static std::optional<CacheFileId> cache_file_id(const std::string& path){
#ifdef D0_WEB
    if(path==PID_OPFS_PATH){
        // The owning worker holds an exclusive lock until it releases this file.
        auto* vfs=sqlite3_vfs_find(PID_OPFS_VFS);
        int exists=0;
        if(!vfs||vfs->xAccess(vfs,path.c_str(),SQLITE_ACCESS_EXISTS,&exists)!=SQLITE_OK)
            throw std::runtime_error("Cannot check the OPFS cache");
        if(exists)return CacheFileId{1,1};
        return std::nullopt;
    }
#endif
#ifdef _WIN32
    const auto wide=std::filesystem::u8path(path);
    const auto handle=CreateFileW(wide.c_str(),FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,nullptr,OPEN_EXISTING,FILE_ATTRIBUTE_NORMAL,nullptr);
    if(handle==INVALID_HANDLE_VALUE)return std::nullopt;
    BY_HANDLE_FILE_INFORMATION info{};
    const auto found=GetFileInformationByHandle(handle,&info);
    CloseHandle(handle);
    if(!found)return std::nullopt;
    return CacheFileId{info.dwVolumeSerialNumber,(std::uintmax_t(info.nFileIndexHigh)<<32)|info.nFileIndexLow};
#else
    struct stat info{};
    if(stat(path.c_str(),&info)!=0)return std::nullopt;
    return CacheFileId{static_cast<std::uintmax_t>(info.st_dev),static_cast<std::uintmax_t>(info.st_ino)};
#endif
}
static bool cache_file_exists(const std::string& path){
#ifdef D0_WEB
    if(path==PID_OPFS_PATH)return cache_file_id(path).has_value();
#endif
    return std::filesystem::exists(std::filesystem::u8path(path));
}
#endif
#ifdef D0_SQLITE
struct Engine::GuardImage {
    static constexpr std::size_t budget=256u<<10;
    static constexpr std::size_t restore_minimum=4096;
    const GuardFlow* guard=nullptr;
    std::int64_t owner=0;
    std::string image;
    std::vector<std::pair<const Matrix*,std::int64_t>> matrices;
    std::size_t bytes()const noexcept{
        return sizeof(*this)+image.capacity()+matrices.capacity()*sizeof(matrices.front());
    }
};
#endif
struct Engine::Impl {
    enum class IdKind { analysis, word, prepared };
    struct Session {
        std::unique_ptr<Engine> engine;
        std::array<std::unordered_map<std::size_t,std::size_t>,3> ids;
    };
    struct RoutedId {Session* session;std::size_t local;};
    struct Sessions {
        std::vector<std::unique_ptr<Session>> owners;
        std::unordered_map<std::string,Session*> roots;
        std::array<std::vector<RoutedId>,3> ids;
        Session* cooking=nullptr;
    };
    using SupportEntry=decltype(Support::nodes)::value_type;
    struct ConsoleCache {
        enum MatrixFact : unsigned {
            matrix_powers=1u, matrix_squares=2u, matrix_rank=4u, matrix_legacy=8u,
            matrix_live=16u, matrix_scatter=32u, matrix_transient=64u, matrix_small=128u
        };
        enum BindingKind : unsigned { bind_prepared=1u, bind_analysis=2u };
        struct Binding {
            std::size_t generation=0;
            unsigned kinds=0;
        };
        ConsoleCache* parent=nullptr;
        Engine* active=nullptr;
        std::size_t own_bytes=0, bytes=0;
        bool persist=false, full_checkpoint=false, full_memory=false;
        bool recovery=false, complete_manifest=false;
        bool recovery_baseline_pending=false;
        std::size_t fact_revision=0, staged_fact_revision=0;
        ConsoleCacheStats stats;
        std::optional<CacheFileId> database;
        std::size_t database_generation=1, saved_generation=1;
        std::unordered_map<std::string,Binding> stored_bindings;
        std::vector<const Core*> cores;
        std::vector<const Word*> words;
        std::vector<const Recipe*> recipes;
        std::vector<std::size_t> handles;
        std::vector<const std::string*> recovery_prepared_keys, recovery_analysis_keys;
        std::vector<const Matrix*> recovery_matrices;
        std::vector<const Support*> recovery_supports;
        std::vector<const Word*> prepared_words;
        bool preserve_guard_preparation=false;
        std::vector<const Word*> recovery_guard_prepared;
        std::unordered_set<const Word*> generic_words;
        std::size_t saved_proofs=0;
        bool saved_ledger=false;
        std::unordered_set<const GuardFlow*> guards;
        std::vector<GuardFlow*> memory_guards;
        std::vector<HierarchyPlan*> memory_hierarchy;
        std::vector<std::pair<const Support*,const SupportEntry*>> nodes;
        std::vector<std::pair<const Core*,const std::string*>> reaches, plans;
        std::unordered_map<const EventPlan*,std::unordered_set<const std::string*>> events;
        std::unordered_set<const Word*> specialized_words;
        std::unordered_set<const ResourceOperator*> resource_operators;
        std::unordered_set<const SparseOperator*> delta_operators;
        std::unordered_map<const Word*,std::vector<std::size_t>> children;
        std::unordered_map<const Core*,unsigned> matrix_facts;
        std::vector<const Matrix*> matrix_objects;
        std::vector<const Product*> matrix_products;
        std::vector<std::tuple<const Support*,std::size_t,const std::string*>> zero_dates;
        std::vector<const Support*> new_supports;
        std::unordered_set<const Support*> full_supports;
#ifdef D0_SQLITE
        using LegacyRepresentatives=std::unordered_map<LegacyKey,const Core*,LegacyKeyHash,LegacyKeyEqual>;
        using SmallRepresentatives=std::unordered_map<SupportKey,const Core*,SupportKeyHash,SupportKeyEqual>;
        std::unique_ptr<LegacyRepresentatives> legacy_representatives;
        std::unique_ptr<SmallRepresentatives> small_representatives;
        std::unique_ptr<GuardImage> confirmed_guard;
#endif

        void increase(std::size_t amount) noexcept {
            own_bytes+=amount;
            bytes+=amount;
            if(parent)parent->bytes+=amount;
        }
        void recount(std::size_t amount) noexcept {
            bytes=bytes-own_bytes+amount;
            if(parent)parent->bytes=parent->bytes-own_bytes+amount;
            own_bytes=amount;
            full_memory=false;
        }
        void decrease(std::size_t amount) noexcept {
            own_bytes-=amount;
            bytes-=amount;
            if(parent)parent->bytes-=amount;
        }
        void memory_changed() noexcept {full_memory=true;}
        void require_snapshot() noexcept {
            full_checkpoint=persist;
            if(persist)++fact_revision;
        }
        void hierarchy_changed(HierarchyPlan& plan) noexcept {
            if(full_memory||plan.console_memory_dirty)return;
            try {
                memory_hierarchy.push_back(&plan);
                plan.console_memory_dirty=true;
            } catch(...) {memory_changed();}
        }
        void guard_changed(GuardFlow& guard) noexcept {
            if(!full_memory&&!guard.console_memory_dirty){
                try {
                    memory_guards.push_back(&guard);
                    guard.console_memory_dirty=true;
                } catch(...) { full_memory=true; }
            }
            record([&]{guards.emplace(&guard);});
        }
        template<class Record> void record(Record record) noexcept {
            if(!persist)return;
            ++fact_revision;
            if(full_checkpoint)return;
            try { record(); }
            catch(...) { full_checkpoint=true; }
        }
#ifdef D0_SQLITE
        void confirm_guard(std::unique_ptr<GuardImage> image) noexcept {
            if(confirmed_guard)decrease(confirmed_guard->bytes());
            if(image)increase(image->bytes());
            confirmed_guard=std::move(image);
        }
#endif
        void observe_file(const std::optional<CacheFileId>& file) noexcept {
            if(database&&database!=file){
                ++database_generation;
#ifdef D0_SQLITE
                confirm_guard(nullptr);
#endif
            }
            database=file;
        }
        template<class State> static auto pending_facts(State& state) noexcept {
            return std::tie(state.cores,state.words,state.recipes,state.handles,state.recovery_prepared_keys,
                state.recovery_analysis_keys,state.prepared_words,state.recovery_guard_prepared,
                state.generic_words,state.guards,state.nodes,state.reaches,state.plans,state.events,
                state.specialized_words,state.resource_operators,state.delta_operators,state.children,
                state.matrix_facts,state.matrix_objects,state.matrix_products,state.zero_dates,
                state.new_supports,state.full_supports);
        }
        template<class Set> static void merge_facts(Set& destination,const Set& source){
            destination.insert(source.begin(),source.end());
        }
        template<class T> static void merge_facts(std::vector<T>& destination,const std::vector<T>& source){
            destination.insert(destination.end(),source.begin(),source.end());
        }
        static void merge_facts(unsigned& destination,unsigned source){destination|=source;}
        template<class K,class V> static void merge_facts(std::unordered_map<K,V>& destination,
                                                         const std::unordered_map<K,V>& source){
            for(const auto& item:source)merge_facts(destination[item.first],item.second);
        }
        void remember(const ConsoleCache& source) noexcept {
            if(staged_fact_revision==source.fact_revision)return;
            staged_fact_revision=source.fact_revision;
            if(full_checkpoint)return;
            if(source.full_checkpoint){full_checkpoint=true;return;}
            try{
                std::apply([&](auto&... destination){
                    std::apply([&](const auto&... items){(merge_facts(destination,items),...);},
                               pending_facts(source));
                },pending_facts(*this));
            }catch(...){full_checkpoint=true;}
        }
        void committed() {
            std::apply([](auto&... items){(items.clear(),...);},pending_facts(*this));
            full_checkpoint=false;
        }
        bool ledger_changed(const l0::Ledger* ledger,std::size_t proofs)const noexcept{
            return ledger&&(!saved_ledger||proofs!=saved_proofs);
        }
        bool changed() const noexcept {
            return full_checkpoint||std::apply([](const auto&... items){return (!items.empty()||...);},
                                               pending_facts(*this));
        }
    };
    template<class T> static std::size_t console_vector(const std::vector<T>& values){
        return values.capacity()*sizeof(T);
    }
    static std::size_t console_integer(const Z& value){return mpz_size(value.v)*sizeof(mp_limb_t);}
    static std::size_t console_integers(const Vector& values){
        auto bytes=console_vector(values);
        for(const auto& value:values)bytes+=console_integer(value);
        return bytes;
    }
    static std::size_t console_matrix(const Matrix& matrix){
        return sizeof(Matrix)+console_integers(matrix.a);
    }
    static std::size_t guard_cycle_storage(const GuardCyclePlan& plan){
        return sizeof(plan)+console_vector(plan.cycles)+console_vector(plan.taps)+console_vector(plan.order);
    }
    static std::size_t console_power_matrix(const std::shared_ptr<const Matrix>& matrix){
        auto bytes=console_matrix(*matrix);
        if(matrix->n==3)if(const auto* alias=std::get_deleter<AliasedPowerDelete>(matrix)){
            for(std::size_t i=0;i<9;++i)if(alias->borrowed&(1u<<i))bytes-=console_integer(matrix->a[i]);
            bytes+=sizeof(*alias);
        }
        return bytes;
    }
    void console_matrix_changed(const Core& core,ConsoleCache::MatrixFact fact) noexcept {
        if(console)console->record([&]{console->matrix_facts[&core]|=fact;});
    }
    template<class Map> static std::size_t console_entry(const Map&){return sizeof(typename Map::value_type)+sizeof(void*);}
    template<class Map> static std::size_t console_hash(const Map& map){
        return map.size()*console_entry(map)+(map.empty()?0:map.bucket_count()*sizeof(void*));
    }
    template<class Map> static std::size_t console_strings(const Map& map){
        auto bytes=console_hash(map);
        for(const auto& item:map)bytes+=item.first.size();
        return bytes;
    }
    static std::size_t console_guard_storage(const GuardFlow& guard){
        auto bytes=console_vector(guard.rows)+console_vector(guard.facts)+console_vector(guard.states)+
            console_hash(guard.row_ids)+console_hash(guard.fact_ids)+console_hash(guard.state_ids)+
            console_strings(guard.resolved)+console_hash(guard.aliases)+
            guard.products.size()*console_entry(guard.products)+console_integers(guard.graph.rows)+
            console_strings(guard.graph.nodes)+console_hash(guard.graph.zero_times);
        for(const auto& item:guard.products)bytes+=item.first.first.size()+item.first.second.size();
        for(const auto& dates:guard.graph.zero_times)bytes+=console_strings(dates.second);
        std::unordered_set<const Cycle*> cycles;
        for(const auto& node:guard.graph.nodes){
            bytes+=console_integer(node.second.successor);
            const auto& cycle=node.second.cycle;
            if(cycle&&cycles.insert(cycle.get()).second)bytes+=sizeof(Cycle)+console_integers(cycle->states);
        }
        std::unordered_set<const SparseRow*> rows;
        for(const auto& frame:guard.rows){
            bytes+=console_vector(frame);
            for(const auto& row:frame)if(row&&rows.insert(row.get()).second){
                bytes+=sizeof(SparseRow)+console_vector(*row);
                for(const auto& term:*row)bytes+=console_integer(term.second);
            }
        }
        for(const auto& fact:guard.facts){
            bytes+=console_integer(fact.zeros)+console_integers(fact.positive)+console_vector(fact.negative);
            for(const auto& pair:fact.negative)bytes+=console_integer(pair.first)+console_integer(pair.second);
        }
        return bytes;
    }
    void console_guard_changed(GuardFlow& guard) noexcept {
        if(console&&guard.word<words.size()&&words[guard.word]->guard.get()==&guard)
            console->guard_changed(guard);
    }
    static std::size_t console_event_storage(const EventPlan& plan){
        auto bytes=sizeof(EventPlan)+console_integer(plan.consumed)+console_integer(plan.background_sources)+
            console_vector(plan.map)+console_vector(plan.inverse)+console_vector(plan.source_index)+
            console_vector(plan.sources)+console_vector(plan.cuts);
        for(const auto& cut:plan.cuts)bytes+=console_vector(cut);
        if(plan.d){
            bytes+=sizeof(DeltaData)+(plan.d->selected.capacity()+7)/8+console_vector(plan.d->mask_parts);
            if(const auto& uniform=plan.d->uniform){
                bytes+=sizeof(DeltaUniform);
                if(uniform->ladder)bytes+=sizeof(DeltaLadder)+uniform->ladder->bytes;
            }
        }
        if(plan.f)bytes+=sizeof(FiniteData)+(plan.f->markers.capacity()+plan.f->supply_finite.capacity()+plan.f->produced.capacity()+21)/8;
        return bytes;
    }
    template<class Map> static std::size_t console_tree(const Map& items){
        return items.size()*(sizeof(typename Map::value_type)+3*sizeof(void*));
    }
    static std::size_t console_accel_storage(const hierarchy_accel::Plan& plan){
        auto bytes=console_vector(plan.rows)+console_vector(plan.controls)+
            console_vector(plan.consumed)+console_vector(plan.rearm_guards);
        if(plan.nested)bytes+=sizeof(*plan.nested)+console_accel_storage(*plan.nested);
        if(plan.clocks)bytes+=sizeof(*plan.clocks)+console_vector(plan.clocks->controls)+
            console_vector(plan.clocks->changing_guards);
        if(plan.ordered)bytes+=sizeof(*plan.ordered)+console_vector(plan.ordered->indices)+
            console_vector(plan.ordered->changing_guards)+console_vector(plan.ordered->steps);
        return bytes;
    }
    static std::size_t console_frame_storage(const HierarchyFramePlan& frame){
        auto bytes=console_vector(frame.accelerator_body.map)+console_vector(frame.idle.map);
        if(frame.acceleration)bytes+=console_accel_storage(*frame.acceleration);
        if(frame.repeat_projection){
            const auto& view=*frame.repeat_projection;
            bytes+=console_vector(view.readers)+console_vector(view.guards)+console_vector(view.observers);
        }
        if(frame.repeated_accelerator_body)bytes+=sizeof(ChildPlan)+console_vector(frame.repeated_accelerator_body->map);
        if(frame.wait)bytes+=sizeof(HierarchyWait)+console_vector(frame.wait->monitor.map)+
            console_integer(frame.wait->failed_mask);
        return bytes;
    }
    static std::size_t console_clock_storage(const AutonomousClock& clock){
        auto bytes=console_vector(clock.controller.map)+console_vector(clock.paid_only.map)+
            console_vector(clock.threshold.map)+console_vector(clock.idle.map)+console_vector(clock.controller_rows)+
            console_vector(clock.payload_rows)+console_vector(clock.paid_slice.rows)+
            console_vector(clock.paid_slice.coordinates)+console_tree(clock.observations);
        for(const auto& observation:clock.observations)bytes+=console_vector(observation.second.child.map);
        return bytes;
    }
    static std::size_t console_hierarchy_storage(const HierarchyPlan& plan){
        auto bytes=sizeof(plan)+console_vector(plan.next)+console_vector(plan.scope)+
            console_tree(plan.bodies)+console_tree(plan.peeled)+console_tree(plan.spans)+
            console_tree(plan.frames)+console_frame_storage(plan.root);
        for(const auto* list:{&plan.consumers,&plan.producers,&plan.activation_readers}){
            bytes+=console_vector(*list);
            for(const auto& sites:*list)bytes+=console_vector(sites);
        }
        for(const auto& body:plan.bodies)bytes+=console_vector(body.second.map);
        for(const auto& peel:plan.peeled)bytes+=console_vector(peel.second.body.map)+console_vector(peel.second.omitted);
        for(const auto& span:plan.spans)bytes+=console_vector(span.second.body.map);
        for(const auto& frame:plan.frames)bytes+=console_frame_storage(frame.second);
        if(plan.lowering){
            const auto& lowering=*plan.lowering;
            bytes+=sizeof(lowering)+console_vector(lowering.proofs.calls)+
                console_vector(lowering.proofs.quotas)+console_tree(lowering.variants);
            for(const auto& variant:lowering.variants)bytes+=console_vector(variant.second.child.map)+
                console_vector(variant.second.units);
        }
        if(plan.autonomous)bytes+=sizeof(AutonomousClock)+console_clock_storage(*plan.autonomous);
        if(plan.ordered){
            const auto& ordered=*plan.ordered;
            bytes+=sizeof(ordered)+console_vector(ordered.calls)+console_vector(ordered.groups)+
                console_vector(ordered.rows)+console_vector(ordered.paid)+console_vector(ordered.controller.map);
            for(const auto& call:ordered.calls){
                bytes+=console_vector(call.rows);
                if(call.observation)bytes+=sizeof(AutonomousClock)+console_clock_storage(*call.observation);
            }
            for(const auto& group:ordered.groups)bytes+=console_vector(group.calls)+console_vector(group.coordinates)+
                console_vector(group.quota_slice.rows)+console_vector(group.quota_slice.coordinates)+
                console_vector(group.quota_paid);
        }
        if(plan.feedback)bytes+=sizeof(*plan.feedback)+console_vector(plan.feedback->exact)+
            console_vector(plan.feedback->guards)+console_vector(plan.feedback->keep);
        if(plan.feedback_split){
            const auto& split=*plan.feedback_split;
            bytes+=sizeof(split)+console_vector(split.controller)+console_vector(split.next)+
                console_vector(split.payments)+console_vector(split.payloads);
            for(const auto& payload:split.payloads)bytes+=console_vector(payload.child.map)+console_clock_storage(payload.clock);
        }
        const auto count_pieces=[&](const HierarchyPieces& pieces){
            bytes+=sizeof(pieces)+console_vector(pieces.parts)+console_vector(pieces.owners)+
                (pieces.additive.capacity()+7)/8+console_vector(pieces.original_calls);
            for(const auto& part:pieces.parts)bytes+=console_vector(part.map);
            for(const auto& calls:pieces.original_calls)bytes+=console_vector(calls);
        };
        if(plan.pieces)count_pieces(*plan.pieces);
        if(plan.pruned_pieces){
            bytes+=sizeof(HierarchyVariants)+console_tree(*plan.pruned_pieces);
            for(const auto& entry:*plan.pruned_pieces){
                bytes+=console_vector(entry.first);
                if(entry.second)count_pieces(*entry.second);
            }
        }
        if(plan.mass_projection)bytes+=sizeof(*plan.mass_projection)+console_vector(plan.mass_projection->readers)+
            console_vector(plan.mass_projection->guards);
        if(plan.rearmed_d0){
            const auto& rearmed=*plan.rearmed_d0;
            bytes+=sizeof(rearmed)+console_tree(rearmed.variants)+console_vector(rearmed.idle.map);
            for(const auto& variant:rearmed.variants)bytes+=console_vector(variant.second.frozen.map);
        }
        if(plan.payments)bytes+=hierarchy_payments::storage(*plan.payments);
        return bytes;
    }
    void clock_changed(const AutonomousClock& clock) noexcept {
        if(console&&clock.console_owner)console->hierarchy_changed(*clock.console_owner);
    }
    void specialized_changed(const Word& word) noexcept {
        if(console)console->record([&]{console->specialized_words.emplace(&word);});
    }
    void console_word(const Word& word,std::size_t key_bytes){
        if(!console)return;
        if(word.packed_chain)console->full_memory=true;
        console->increase(sizeof(Word)+sizeof(std::shared_ptr<Word>)+console_vector(word.program)+
            console_vector(word.events)+console_vector(word.owned)+console_vector(word.parameters)+
            console_vector(word.call_spans)+console_entry(word_ids)+key_bytes);
        console->record([&]{console->words.push_back(&word);});
    }
    static constexpr std::size_t view_min_events=128,view_max_runs=8;

    static std::unique_ptr<EventView> child_event_view(const Word& word,std::size_t first,
            std::size_t count,const std::vector<std::size_t>& map){
        if(word.packed_chain||count<view_min_events||word.event_at(first).kind!=1)return {};
        auto view=std::make_unique<EventView>();
        view->first=first+(word.event_view?word.event_view->first:0);
        view->count=count;
        for(std::size_t local=0;local<map.size();++local){
            const auto backing=word.event_view?word.event_view->coordinate(map[local]):map[local];
            if(!view->runs.empty()&&view->runs.back().backing+view->runs.back().count==backing){
                ++view->runs.back().count;
            }else{
                if(view->runs.size()==view_max_runs)return {};
                view->runs.push_back({local,backing,1});
            }
        }
        return view;
    }

    void attach_event_view(Word& parent,Word& child,std::unique_ptr<EventView> view,bool drop=false){
        if(!parent.event_view){
            auto backing=std::make_shared<const std::vector<Event>>(parent.events);
            auto root=std::make_unique<EventView>();
            root->backing=std::move(backing);
            if(console)console->increase(sizeof(EventView)+sizeof(std::vector<Event>)+
                                         console_vector(*root->backing));
            parent.event_view=std::move(root);
        }
        view->backing=parent.event_view->backing;
        if(console)console->increase(sizeof(EventView)+console_vector(view->runs));
        child.event_view=std::move(view);
        if(drop)std::vector<Event>().swap(child.events);
    }
    static std::size_t additive_power_storage(const AdditivePower& power){
        return sizeof(power)+console_vector(power.offsets)+console_vector(power.columns)+
            console_vector(power.coefficients);
    }
    static std::size_t recipe_storage(const Recipe& recipe){
        auto bytes=sizeof(Recipe)+console_vector(recipe.parts)+
            console_vector(recipe.readonly)+console_vector(recipe.known)+console_vector(recipe.readonly_scatter)+
            console_vector(recipe.supported_indices)+console_vector(recipe.owners)+
            console_vector(recipe.group_parts)+console_vector(recipe.group_ends);
        for(const auto& part:recipe.parts)bytes+=console_vector(part.map)+console_vector(part.scatter)+console_vector(part.known_scatter);
        return bytes;
    }
    static std::size_t additive_cache_storage(const AdditiveRecipe& recipe){
        auto bytes=console_vector(recipe.extra_powers);
        for(const auto& slot:recipe.uniform_powers)if(slot.power)bytes+=additive_power_storage(*slot.power);
        for(const auto& slot:recipe.extra_powers)if(slot.power)bytes+=additive_power_storage(*slot.power);
        return bytes;
    }
    static std::size_t recipe_storage(const AdditiveRecipe& recipe){
        return recipe_storage(static_cast<const Recipe&>(recipe))+sizeof(AdditiveRecipe)-sizeof(Recipe)+
            additive_cache_storage(recipe);
    }
    void console_recipe(const Recipe& recipe,std::size_t key_bytes){
        if(!console)return;
        console->increase(recipe_storage(recipe)+sizeof(std::shared_ptr<Recipe>)+console_entry(recipe_ids)+key_bytes);
        console->record([&]{console->recipes.push_back(&recipe);});
    }
    static constexpr std::size_t mounted_id=std::size_t{1}<<(std::numeric_limits<std::size_t>::digits>31?30:14);
    std::unique_ptr<Sessions> sessions;

    const RoutedId* route(std::size_t id,IdKind kind=IdKind::analysis)const{
        if(id<mounted_id||!sessions)return nullptr;
        const auto& table=sessions->ids[static_cast<unsigned>(kind)];
        id-=mounted_id;
        return id<table.size()?&table[id]:nullptr;
    }
    std::size_t publish(Session& session,IdKind kind,std::size_t local){
        const auto type=static_cast<unsigned>(kind);
        auto& table=sessions->ids[type];
        auto& local_ids=session.ids[type];
        const auto prior=local_ids.find(local);
        if(prior!=local_ids.end())return prior->second;
        if(table.size()>=pending-mounted_id)throw std::length_error("too many mounted cache IDs");
        const auto id=mounted_id+table.size();
        table.push_back({&session,local});
        try{local_ids.emplace(local,id);}catch(...){table.pop_back();throw;}
        if(console)console->increase(sizeof(RoutedId)+console_entry(local_ids));
        return id;
    }
    Analysis publish(Session& session,Analysis result){
        result.id=publish(session,IdKind::analysis,result.id);
        for(auto& component:result.components){
            component.word_id=publish(session,IdKind::word,component.word_id);
            if(component.prepared_id!=pending)
                component.prepared_id=publish(session,IdKind::prepared,component.prepared_id);
        }
        return result;
    }
    Core& legacy_owner(Core&c,mpz_srcptr t){
        const bool empty=c.matrix.n==2?c.coefficients.empty():c.cubic_coefficients.empty();
        if(!empty&&mpz_cmp_ui(t,4096)<0)return c;
        auto found=legacy_index().emplace(legacy_key(c),&c);
        auto&known=*found.first->second;
        if(found.second){if(empty)throw std::logic_error("missing shared legacy scalar owner");console_matrix_changed(c,ConsoleCache::matrix_legacy);return c;}
        if(&known!=&c&&!empty){
            if(c.matrix.n==2)merge_legacy(c.coefficients,known.coefficients);else merge_legacy(c.cubic_coefficients,known.cubic_coefficients);
            console_matrix_changed(c,ConsoleCache::matrix_legacy);
            if(console)console->memory_changed();
        }
        return known;
    }

    void restore_legacy(Core& c){
        Core* shared=legacy_prior(c);
        const auto count=c.matrix.n==2?c.coefficients.size():c.cubic_coefficients.size();
        const auto prior=shared?(c.matrix.n==2?shared->coefficients.size():shared->cubic_coefficients.size()):0;
        const auto common=std::min(count,prior);
        if(c.matrix.n==2){
            if(count==0||!one(c.coefficients[0].first)||!zero(c.coefficients[0].second))throw std::invalid_argument("invalid legacy pair base");
            for(std::size_t i=0;i<common;++i)if(!same_legacy(c.coefficients[i],shared->coefficients[i]))throw std::invalid_argument("invalid legacy pair prefix");
            for(std::size_t i=std::max<std::size_t>(1,common);i<count;++i)if(!same_legacy(c.coefficients[i],pair_square(c.coefficients[i-1],c.trace,c.determinant)))throw std::invalid_argument("invalid legacy pair square");
        }else{
            if(count==0||!zero(c.cubic_coefficients[0][0])||!one(c.cubic_coefficients[0][1])||!zero(c.cubic_coefficients[0][2]))throw std::invalid_argument("invalid legacy cubic base");
            for(std::size_t i=0;i<common;++i)if(!same_legacy(c.cubic_coefficients[i],shared->cubic_coefficients[i]))throw std::invalid_argument("invalid legacy cubic prefix");
            for(std::size_t i=std::max<std::size_t>(1,common);i<count;++i)if(!same_legacy(c.cubic_coefficients[i],cubic_square(c.cubic_coefficients[i-1],c.trace,c.second,c.determinant)))throw std::invalid_argument("invalid legacy cubic square");
        }
        if(count>=13||shared){Z threshold(4096ul);legacy_owner(c,threshold.v);}
    }

    std::shared_ptr<l0::Ledger> generic_ledger;
    bool owns_ledger_base=true;
    bool needs_ledger_profile=false;
#ifdef D0_SQLITE
    struct LedgerSnapshot {
        std::optional<CacheFileId> file;
        std::string profile,proofs;
        std::shared_ptr<const l0::Ledger> base;
        int profile_type,proof_type;
        bool profile_present;
        std::size_t retained_bytes()const noexcept{return sizeof(*this)+profile.capacity()+proofs.capacity();}
    };
    std::unique_ptr<LedgerSnapshot> ledger_snapshot;
#endif
    std::unordered_map<std::size_t,std::unique_ptr<l0::Program>> generic;
    using ReturnQuotients=std::unordered_map<std::size_t,std::shared_ptr<ReductionPlan>>;
    std::unique_ptr<ReturnQuotients> return_quotients;
    std::size_t return_quotient_bytes=0;
    std::unordered_map<std::size_t,std::unique_ptr<RankRecipe>> rank_recipes;
    std::unordered_map<std::size_t,std::unique_ptr<SmallPower>> small_powers;
    void share_small_power(SmallPower& plan){
        if(plan.modulus.size()<=1||plan.scalar)return;
        auto inserted=small_index().emplace(support_ref(plan.modulus),&plan);
        if(inserted.second||inserted.first->second==&plan)return;
        auto& known=*inserted.first->second;const auto common=std::min(known.ladder.size(),plan.ladder.size());
        for(std::size_t i=0;i<common;++i)if(!small_power::detail::same(known.ladder[i],plan.ladder[i]))
            throw std::invalid_argument("conflicting shared small-power ladder");
        if(plan.ladder.size()>common){known.ladder.reserve(plan.ladder.size());for(std::size_t i=common;i<plan.ladder.size();++i)known.ladder.push_back(std::move(plan.ladder[i]));}
        std::vector<Vector>().swap(plan.ladder);plan.scalar=&known;
    }

    std::vector<Handle> handles;
    std::unordered_map<MatrixKey,std::shared_ptr<Core>,MatrixKeyHash,MatrixKeyEqual> cores;
    std::unordered_map<SupportKey,std::shared_ptr<Support>,SupportKeyHash,SupportKeyEqual> supports;
    std::unordered_map<std::size_t,std::shared_ptr<Matrix>> identities;
    std::unordered_map<std::string,std::size_t> compiled;
    std::unordered_map<std::string,std::shared_ptr<GuardFlow>> guarded;
    std::unique_ptr<GuardCycleCache> guard_cycles;
    std::unique_ptr<GuardPathCache> guard_paths;
    std::unordered_map<std::string,std::size_t> descriptors;
    std::unordered_map<ProductKey,Product,ProductHash> products;
    std::vector<std::shared_ptr<Word>> words;
    std::unordered_map<std::string,std::size_t> word_ids;
    std::vector<std::shared_ptr<Recipe>> recipes;
    std::unordered_map<std::string,std::size_t> recipe_ids,l0_compiled;
    std::unordered_map<std::string,std::size_t> child_body_ids;
    std::size_t child_body_bytes=0;
    const HierarchyCallOrigin* hierarchy_call_origin=nullptr;
    unsigned hierarchy_reduction_depth=0;
#ifdef D0_SQLITE
    std::vector<ForeignEntry> foreign;
    std::unordered_set<std::string> extra_matrices;
#endif
    std::unordered_map<std::string,std::shared_ptr<GatherGraph>> gathers;
    std::unordered_map<std::string,std::shared_ptr<SparseOperator>> delta_operators;
    std::unordered_map<ResourceKey,std::shared_ptr<ResourceOperator>,ResourceKeyHash,ResourceKeyEqual> resource_operators;
    std::unordered_map<std::size_t,std::vector<bool>> delta_certificates;
    std::unordered_map<std::size_t,std::shared_ptr<Activity>> activities;
    std::unique_ptr<ProjectedObservers> projected_observers;
    std::unique_ptr<ChildGuardProofs> child_guard_proofs;
    std::unique_ptr<StopProjections> projected_stops;
    std::unique_ptr<HierarchyDateSlices> hierarchy_date_slices;
    using SupportOrbits=std::map<std::size_t,std::vector<hierarchy_support_stop::Edge>>;
    std::unique_ptr<SupportOrbits> hierarchy_support_orbits;
    std::size_t payment_caches=0;
    std::shared_ptr<const pid_finite_returns::Ops> return_ops;
    Stats counters;
    std::unique_ptr<CycleZeros> cycle_zeros;
    std::size_t hierarchy_workers=1;
#ifndef D0_WEB
    std::unique_ptr<HierarchyWork> hierarchy_work;
#endif
    Z rank_unit{1ul};
    std::unique_ptr<LegacyIndex> legacy_polynomials;
    std::unique_ptr<SmallIndex> small_polynomials;
    LegacyIndex& legacy_index(){if(!legacy_polynomials)legacy_polynomials=std::make_unique<LegacyIndex>();return *legacy_polynomials;}
    SmallIndex& small_index(){if(!small_polynomials)small_polynomials=std::make_unique<SmallIndex>();return *small_polynomials;}
    Core* legacy_prior(const Core& c)const{if(!legacy_polynomials)return nullptr;auto known=legacy_polynomials->find(legacy_key(c));return known==legacy_polynomials->end()?nullptr:known->second;}
    SmallPower* small_prior(const Vector& modulus)const{if(!small_polynomials)return nullptr;auto known=small_polynomials->find(support_ref(modulus));return known==small_polynomials->end()?nullptr:known->second;}
#ifdef D0_SQLITE
    static bool legacy_representable(const Core& core) noexcept{
        return core.matrix.n==2||(core.matrix.n==3&&!core.rank_one);
    }
    template<class Index,class Key> static void remember_representative(Index& index,Key key,const Core& core){
        const auto inserted=index.emplace(key,&core);
        if(!inserted.second&&matrix_key(core.matrix)<matrix_key(inserted.first->second->matrix))
            inserted.first->second=&core;
    }
    void console_index_legacy(const Core& core) noexcept{
        if(!console||!legacy_representable(core))return;
        if(console->legacy_representatives){
            try{remember_representative(*console->legacy_representatives,legacy_key(core),core);}
            catch(...){console->legacy_representatives.reset();console->require_snapshot();}
        }
        if(legacy_prior(core))console_matrix_changed(core,ConsoleCache::matrix_legacy);
    }
    void console_index_small(const Core& core,const SmallPower& power) noexcept{
        if(!console||!console->small_representatives||power.modulus.size()<=1)return;
        try{remember_representative(*console->small_representatives,support_ref(power.modulus),core);}
        catch(...){console->small_representatives.reset();console->require_snapshot();}
    }
    const Core& console_legacy_representative(const Core& core) const{
        if(!legacy_prior(core))return core;
        if(!console->legacy_representatives){
            auto index=std::make_unique<ConsoleCache::LegacyRepresentatives>();
            for(const auto& item:cores)if(legacy_representable(*item.second))
                remember_representative(*index,legacy_key(*item.second),*item.second);
            console->legacy_representatives=std::move(index);
        }
        return *console->legacy_representatives->at(legacy_key(core));
    }
    const Core& console_small_representative(const Core& core,const SmallPower& power) const{
        if(power.modulus.size()<=1)return core;
        if(!console->small_representatives){
            auto index=std::make_unique<ConsoleCache::SmallRepresentatives>();
            for(const auto& item:cores){
                const auto found=small_powers.find(item.second->id);
                if(found!=small_powers.end()&&found->second->modulus.size()>1)
                    remember_representative(*index,support_ref(found->second->modulus),*item.second);
            }
            console->small_representatives=std::move(index);
        }
        return *console->small_representatives->at(support_ref(power.modulus));
    }
#endif
    Handle& handle(std::size_t id) {if(id>=handles.size())throw std::out_of_range("unknown handle");return handles[id];}
    const Handle& handle(std::size_t id)const{if(id>=handles.size())throw std::out_of_range("unknown handle");return handles[id];}
    Recipe& recipe(std::size_t id){if(id>=recipes.size())throw std::out_of_range("unknown analysis");return *recipes[id];}
    const Recipe& recipe(std::size_t id)const{if(id>=recipes.size())throw std::out_of_range("unknown analysis");return *recipes[id];}
    const std::shared_ptr<Word>& word_by_id(std::size_t id) const {
        if (id >= words.size()) throw std::out_of_range("unknown word");
        return words[id];
    }
    l0::Program& generic_word(const Word& w){
        if(w.calls)throw std::invalid_argument("generic evaluation requires a child-free component");
        auto found=generic.find(w.id);
        if(found==generic.end()){
            if(!generic_ledger)generic_ledger=std::make_shared<l0::Ledger>();
            found=generic.emplace(w.id,std::make_unique<l0::Program>(w.width,w.rows(),l0::Limits(),generic_ledger)).first;
            if(console){
                console->increase(sizeof(l0::Program)+found->second->retained_bytes());
                console->record([&]{console->generic_words.emplace(&w);});
            }
        }
        return *found->second;
    }
    template<class Evaluate> auto with_generic(const Word& word,Evaluate evaluate){
        auto& program=generic_word(word);
        if(!console)return evaluate(program);
        struct Observe {
            ConsoleCache& cache;
            const Word& word;
            const l0::Program& program;
            const l0::Ledger& ledger;
            const std::size_t revision=program.persistence_revision();
            const std::size_t bytes=program.retained_bytes()+ledger.bytes()+ledger.rejected_clock_bytes();
            ~Observe(){
                const auto after=program.retained_bytes()+ledger.bytes()+ledger.rejected_clock_bytes();
                if(after>bytes)cache.increase(after-bytes);
                else if(after<bytes)cache.decrease(bytes-after);
                if(program.persistence_revision()!=revision)
                    cache.record([&]{cache.generic_words.emplace(&word);});
            }
        } observe{*console,word,program,*generic_ledger};
        return evaluate(program);
    }
    static StopProjection compile_stop_projection(const Word& word,std::size_t variable,
            StopProjections& store){
        StopProjection plan;
        std::uint64_t live=std::uint64_t{1}<<variable;
        struct Dependencies {std::uint64_t reads=0,writes=0;};
        std::vector<Dependencies> dependencies;
        dependencies.reserve(word.rows().size());
        for(const auto& row:word.rows()){
            Dependencies item;
            for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i){
                const auto bit=std::uint64_t{1}<<row.variable[role][i];
                if(role!=2)item.reads|=bit;
                if(role!=1)item.writes|=bit;
            }
            dependencies.push_back(item);
        }
        for(;;){
            const auto before=live;
            for(auto i=dependencies.rbegin();i!=dependencies.rend();++i)
                if(live&i->writes)live|=i->reads;
            if(live==before)break;
        }
        std::array<unsigned long,64> inverse{};
        for(std::size_t i=0;i<word.width;++i)if(live&(std::uint64_t{1}<<i)){
            inverse[i]=static_cast<unsigned long>(plan.coordinates.size());
            plan.coordinates.push_back(i);
        }
        if(plan.coordinates.size()*4>word.width*3)return {};
        std::vector<pid_row> rows;
        for(std::size_t pc=0;pc<dependencies.size();++pc){
            if(!(dependencies[pc].writes&live))continue;
            const auto& original=word.rows()[pc];
            pid_row row{};
            for(unsigned role=0;role<3;++role)for(unsigned i=0;i<original.size[role];++i){
                const auto v=original.variable[role][i];
                if(live&(std::uint64_t{1}<<v))row.variable[role][row.size[role]++]=inverse[v];
            }
            rows.push_back(row);
        }
        if(rows.empty())return {};
        // Limit speculative cost. An inconclusive result still follows the
        // stock exact engine at the original horizon.
        plan.attempt=static_cast<unsigned long>(8192/rows.size());
        plan.variable=inverse[variable];
        l0::Limits limits;
        limits.regions=64;limits.cache_bytes=8192;limits.matrix_cells=1024;
        limits.work=8192;limits.cycle_states=64;
        if(!store.ledger)store.ledger=std::make_shared<l0::Ledger>(4096,128u<<10);
        plan.program=std::make_unique<l0::Program>(plan.coordinates.size(),rows,limits,store.ledger);
        return plan;
    }
    static bool candidate_stop_projection(const Word& word,mpz_srcptr horizon){
        return !word.calls&&word.deltas&&word.width>=8&&word.width<=64&&word.rows().size()<=256&&
               mpz_cmp_ui(horizon,64)>=0&&mpz_cmp_ui(horizon,2048)<=0;
    }
    void note_projected_zero(const Word& word,mpz_srcptr horizon,std::size_t variable,const l0::Zero& result){
        if(!candidate_stop_projection(word,horizon)||mpz_cmp_ui(result.steps.v,32)<0)return;
        if(!projected_stops)projected_stops=std::make_unique<StopProjections>();
        auto& store=*projected_stops;
        const StopProjections::Key key{word.id,variable};
        if(store.plans.size()>=64||store.plans.find(key)!=store.plans.end())return;
        for(auto& previous:store.recent)if(previous.key==key){
            if(previous.queries<StopProjections::warm_queries)++previous.queries;
            return;
        }
        store.recent[store.next]={key,1};
        store.next=(store.next+1)%store.recent.size();
    }
    std::optional<BoundedZero> projected_zero_until(const Word& word,const Vector& values,
            const std::vector<std::size_t>& map,mpz_srcptr horizon,std::size_t variable){
        if(!projected_stops||!candidate_stop_projection(word,horizon))return std::nullopt;
        auto& store=*projected_stops;
        const StopProjections::Key key{word.id,variable};
        auto known=store.plans.find(key);
        if(known==store.plans.end()){
            if(store.plans.size()>=64)return std::nullopt;
            // Give the original evaluator time to learn its common route so
            // it remains useful for later horizons beyond the projection.
            const auto warm=std::any_of(store.recent.begin(),store.recent.end(),[&](const auto& recent){
                return recent.key==key&&recent.queries>=StopProjections::warm_queries;
            });
            if(!warm)return std::nullopt;
            known=store.plans.emplace(key,compile_stop_projection(word,variable,store)).first;
        }
        const auto& plan=known->second;
        if(!plan.program||mpz_cmp_ui(horizon,plan.attempt)>0)return std::nullopt;
        Vector local;local.reserve(plan.coordinates.size());
        for(auto coordinate:plan.coordinates)local.push_back(values[map[coordinate]]);
        auto result=plan.program->first_zero(local,horizon,plan.variable);
        if(result.status==l0::Status::up_to)return std::nullopt;
        const auto status=result.status==l0::Status::found?BoundedStatus::found:BoundedStatus::never;
        return BoundedZero{status,std::move(result.steps)};
    }
    Vector execute_hierarchy_part(Engine& engine,Word& word,Vector input,mpz_srcptr steps,bool split_body=true){
        if(word.calls)return run_hierarchy(engine,word,std::move(input),steps,pending,split_body).values;
        if(word.supported())return apply_word(engine,word,std::move(input),steps);
        if(mpz_cmp_ui(steps,32)<=0){
            const auto count=mpz_get_ui(steps);
            for(unsigned long pass=0;pass<count;++pass)
                if(!numeric_pass<true>(word,input))break;
            return input;
        }
        return evaluate_with_return(engine,word,input,steps,std::nullopt).values;
    }

    l0::Result evaluate_with_return(Engine& engine,const Word& word,const Vector& input,
                                    mpz_srcptr steps,std::optional<std::size_t> stop){
        const bool large=!numeric_limit::bits&&mpz_cmp_ui(steps,256)>=0;
        if(large&&return_quotients&&return_quotients->find(word.id)!=return_quotients->end()){
            if(auto result=probe_return_fixed(word,input,steps,stop))return std::move(*result);
            if(const auto quotient=return_quotient(word,input);quotient.second){
                l0::Result result;
                result.steps=copy(steps);
                if(stop){
                    auto date=zero_quotient(engine,word,*quotient.first,*quotient.second,input,*stop);
                    if(date.status==BoundedStatus::found&&mpz_cmp(date.steps.v,steps)<=0){
                        result.steps=std::move(date.steps);
                        result.first_zero=result.steps;
                        result.status=l0::Status::found;
                        result.terminated=true;
                    }else if(date.status==BoundedStatus::never)result.status=l0::Status::never;
                }
                result.values=apply_quotient(engine,word,*quotient.first,*quotient.second,input,result.steps.v);
                return result;
            }
        }
        return with_generic(word,[&](auto& program){
            if(!large||word.return_quotient_considered)return program.evaluate(input,steps,stop);
            const auto before=program.literal_work();
            auto result=program.evaluate(input,steps,stop);
            if(program.literal_work()-before>=8)learn_return_quotient(word);
            return result;
        });
    }

    static std::optional<l0::Result> probe_return_fixed(const Word& word,const Vector& input,
                                                       mpz_srcptr steps,std::optional<std::size_t> stop){
        l0::Result result;
        result.values=input;
        for(unsigned long pass=0;pass<=4;++pass){
            if(stop&&zero(result.values[*stop])){
                result.steps=Z(pass);
                result.first_zero=result.steps;
                result.status=l0::Status::found;
                result.terminated=true;
                return result;
            }
            if(pass==4)break;
            auto next=result.values;
            if(!numeric_pass<true>(word,next)||std::equal(next.begin(),next.end(),result.values.begin(),
                [](const Z& a,const Z& b){return !mpz_cmp(a.v,b.v);})){
                result.steps=copy(steps);
                if(stop)result.status=l0::Status::never;
                return result;
            }
            result.values=std::move(next);
        }
        return std::nullopt;
    }

    l0::Result evaluate_pending(Engine& engine,const Word& word,Vector input,mpz_srcptr steps,std::size_t stop){
        if(mpz_cmp_ui(steps,1)!=0)return evaluate_with_return(engine,word,input,steps,stop);
        l0::Result result;
        result.values=std::move(input);
        if(!zero(result.values[stop])){
            numeric_pass(word,result.values);
            mpz_set_ui(result.steps.v,1);
        }
        if(zero(result.values[stop])){
            result.status=l0::Status::found;
            result.terminated=true;
            result.first_zero=result.steps;
        }
        return result;
    }

#ifndef D0_WEB
    bool apply_independent(Engine& engine,const Recipe& recipe,const Vector& values,
                           mpz_srcptr steps,std::size_t evaluated,Vector* ready,Vector& out){
        // Recursive evaluation on the coordinator or a lane stays within the active dispatch.
        if(HierarchyWork::dispatching)return false;
        struct Job {
            const Part* part;
            HierarchyWork::Key key;
            Word* compiled=nullptr;
            Vector result;
            std::int64_t estimate=0,elapsed=0;
        };
        std::vector<const Part*> pending_parts;
        for(std::size_t i=0;i<recipe.parts.size();++i)
            if(i!=evaluated&&!recipe.parts[i].word->supported())pending_parts.push_back(&recipe.parts[i]);
        if(pending_parts.size()<2)return false;
        if(!hierarchy_work)hierarchy_work=std::make_unique<HierarchyWork>();
        auto& work=*hierarchy_work;
        std::vector<Job> jobs;
        std::vector<std::size_t> expensive;
        jobs.reserve(pending_parts.size());
        const auto step_bits=mpz_sizeinbase(steps,2);
        for(const auto* part:pending_parts){
            std::string mask((part->map.size()+7)/8,'\0');
            std::size_t bits=0;
            for(std::size_t i=0;i<part->map.size();++i){
                const auto& value=values[part->map[i]];
                if(!zero(value))mask[i/8]=static_cast<char>(static_cast<unsigned char>(mask[i/8])|(1u<<(i%8)));
                bits=std::max(bits,mpz_sizeinbase(value.v,2));
            }
            HierarchyWork::Key key{part->word->id,step_bits,bits/64,std::move(mask)};
            const auto known=work.costs.find(key);
            const auto estimate=known==work.costs.end()?0:known->second.estimate;
            if(estimate>=40000)expensive.push_back(jobs.size());
            jobs.push_back({part,std::move(key),part->word.get(),{},estimate,0});
        }
        auto workers=expensive.size()<2?std::size_t{0}:std::min({hierarchy_workers,expensive.size(),
            static_cast<std::size_t>(std::max(2u,std::thread::hardware_concurrency()))});
        if(workers>1){
            try{
                while(work.lanes.size()<workers-1)work.lanes.push_back(std::make_unique<HierarchyLane>());
            }catch(const std::system_error&){workers=work.lanes.size()+1;}
        }
        std::vector<std::vector<std::size_t>> assignments(workers);
        if(workers>1){
            std::sort(expensive.begin(),expensive.end(),[&](auto a,auto b){return jobs[a].estimate>jobs[b].estimate;});
            std::vector<std::int64_t> load(workers);
            for(auto i:expensive){
                auto lane=static_cast<std::size_t>(std::min_element(load.begin(),load.end())-load.begin());
                if(lane){
                    auto& worker=*work.lanes[lane-1];
                    const auto& source=*jobs[i].part->word;
                    auto known=worker.words.find(source.id);
                    if(known==worker.words.end()&&worker.words.size()<128){
                        auto word=source.calls?worker.engine.impl->word_events(source.width,source.event_snapshot()):
                            worker.engine.impl->word(source.width,source.rows());
                        known=worker.words.emplace(source.id,std::move(word)).first;
                    }
                    if(known==worker.words.end())lane=0;
                    else{
                        jobs[i].compiled=known->second.get();
                        assignments[lane].push_back(i);
                    }
                }
                load[lane]+=jobs[i].estimate;
            }
        }
        const auto execute=[&](Engine& worker,Job& job){
            const auto start=std::chrono::steady_clock::now();
            job.result=worker.impl->execute_hierarchy_part(worker,*job.compiled,gather_part(*job.part,values),steps);
            job.elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-start).count();
        };
        std::vector<std::future<void>> futures;
        const auto worker_limit=numeric_limit::bits;
        const auto worker_aggregate=numeric_limit::aggregate_bits;
        const auto worker_instructions=instruction_limit::max_instructions;
        if(workers>1)futures.reserve(workers-1);
        const HierarchyWork::Dispatch dispatch(workers>1);
        std::exception_ptr failure;
        try{
            for(std::size_t i=1;i<workers;++i)if(!assignments[i].empty()){
                auto& lane=*work.lanes[i-1];
                futures.push_back(lane.submit(std::packaged_task<void()>([&,i,worker_limit,worker_aggregate,worker_instructions]{
                    const HierarchyWork::Dispatch dispatch;
                    const numeric_limit::Scope limit(worker_limit,worker_aggregate);
                    const instruction_limit::Scope instructions(worker_instructions);
                    auto& worker=work.lanes[i-1]->engine;
                    for(auto j:assignments[i])execute(worker,jobs[j]);
                })));
            }
            for(auto& job:jobs)if(job.compiled==job.part->word.get())execute(engine,job);
        }catch(...){failure=std::current_exception();}
        // Join all submitted work before publishing results or propagating the first failure.
        for(auto& future:futures){
            try{future.get();}catch(...){if(!failure)failure=std::current_exception();}
        }
        if(failure)std::rethrow_exception(failure);
        const auto scatter=[&](const Part& part,Vector& result){
            for(auto v:part.word->owned)out[part.map[v]]=std::move(result[v]);
        };
        if(evaluated!=pending&&ready)scatter(recipe.parts[evaluated],*ready);
        for(auto& job:jobs){
            auto known=work.costs.find(job.key);
            if(known!=work.costs.end())known->second={job.elapsed,std::min(job.elapsed,known->second.last)};
            else if(work.costs.size()<128)work.costs.emplace(std::move(job.key),HierarchyWork::Cost{job.elapsed,0});
            scatter(*job.part,job.result);
        }
        return true;
    }
#endif

    enum class AdditiveOutput { all, known, d0 };

    static Vector gather_additive(const Recipe& recipe,const Part& part,const Vector& values){
        Vector input;
        input.reserve(part.map.size());
        for(auto coordinate:part.map){
            if(recipe.shared_sink(coordinate))input.emplace_back();
            else input.push_back(values[coordinate]);
        }
        return input;
    }

    Vector apply_additive(Engine& engine,const Recipe& r,const Vector& values,mpz_srcptr steps,
                          AdditiveOutput mode,std::size_t evaluated=pending,Vector* ready=nullptr){
        const auto* indices=mode==AdditiveOutput::all?nullptr:
            mode==AdditiveOutput::known?&r.supported_indices:&r.known;
        Vector out;
        if(indices){
            out.reserve(indices->size());
            for(auto v:*indices)out.push_back(values[v]);
        }else out=values;
        for(std::size_t at=0;at<r.parts.size();++at){
            const auto& part=r.parts[at];
            if((mode==AdditiveOutput::known&&!part.word->supported())||
               (mode==AdditiveOutput::d0&&part.word->deltas))continue;
            auto local=at==evaluated&&ready?std::move(*ready):
                execute_hierarchy_part(engine,*part.word,gather_additive(r,part,values),steps);
            const auto& scatter=mode==AdditiveOutput::known?part.known_scatter:part.scatter;
            for(std::size_t i=0;i<part.word->owned.size();++i){
                const auto source=part.word->owned[i],global=part.map[source];
                const auto target=indices?scatter[i]:global;
                if(target==pending)continue;
                if(r.shared_sink(global))numeric_limit::add(out[target].v,out[target].v,local[source].v);
                else out[target]=std::move(local[source]);
            }
        }
        return out;
    }

    using AdditiveRows=std::array<std::array<std::uint32_t,AdditivePower::max_width>,
                                  AdditivePower::max_width>;

    // Singleton rows form a permutation. Each remaining row retains its own
    // coordinate and reads only the permutation. No row reads another sink.
    static bool accumulator_shape(const Core& core,std::array<unsigned char,64>& successor,
                                  std::uint64_t& moving,bool unit_taps){
        const auto n=core.matrix.n;
        std::uint64_t sources=0;
        for(std::size_t i=0;i<n;++i){
            const auto columns=get64(core.rows[i]);
            if(!columns)return false;
            if((columns&(columns-1))==0){
                const auto j=low_bit_index(columns);
                if((sources&columns)||!one(core.matrix.a[i*n+j]))return false;
                sources|=columns;
                moving|=std::uint64_t{1}<<i;
                successor[i]=static_cast<unsigned char>(j);
            }else if(!one(core.matrix.a[i*n+i]))return false;
        }
        if(sources!=moving)return false;
        for(std::size_t i=0;i<n;++i)if(!(moving&(std::uint64_t{1}<<i))){
            auto taps=get64(core.rows[i])&~(std::uint64_t{1}<<i);
            if(taps&~moving)return false;
            if(unit_taps)for(;taps;taps&=taps-1)
                if(!one(core.matrix.a[i*n+low_bit_index(taps)]))return false;
        }
        return true;
    }

    bool compose_additive_part(AdditiveRows& output,const Recipe& recipe,const Part& part,
                               unsigned long horizon){
        if(part.word->prepared_id==pending)return false;
        const auto& prepared=handle(part.word->prepared_id);
        const auto& base=*prepared.core;
        const FixedTransient* prefix=nullptr;
        const Core* kernel=&base;
        if(base.has_zero_rows){
            prefix=base.transient.get();
            if(!prefix||!prefix->ready||prefix->steps>8||horizon<prefix->steps)return false;
            if(prefix->active.empty())return true;
            for(const auto& coefficient:base.matrix.a)
                if(!mpz_fits_uint_p(coefficient.v))return false;
            horizon-=static_cast<unsigned long>(prefix->steps);
            kernel=prefix->kernel;
        }

        constexpr auto width=AdditivePower::max_width;
        const auto n=kernel->matrix.n;
        std::array<unsigned char,width> successor{},period{};
        std::uint64_t moving=0;
        if(!accumulator_shape(*kernel,successor,moving,true))return false;
        for(std::size_t i=0;i<n;++i){
            if(moving&(std::uint64_t{1}<<i)){
                unsigned j=successor[i],length=1;
                for(;j!=i;j=successor[j])++length;
                period[i]=static_cast<unsigned char>(length);
            }
        }

        // Kernel coordinates refer to the live rows of A^prefix, rather than
        // to the original input. Shared accumulators begin at zero in a lane.
        const auto add_prefix=[&](auto& row,std::size_t source,unsigned long times){
            if(!times)return true;
            const auto add=[&](std::size_t j,unsigned long coefficient){
                const auto coordinate=part.map[prepared.active[j]];
                if(recipe.shared_sink(coordinate))return true;
                const auto room=std::numeric_limits<std::uint32_t>::max()-row[coordinate];
                if(coefficient>room/times)return false;
                row[coordinate]+=static_cast<std::uint32_t>(coefficient*times);
                return true;
            };
            if(!prefix)return add(source,1);
            for(const auto& term:prefix->prefix[source]){
                if(!mpz_fits_uint_p(term.second.v)||!add(term.first,mpz_get_ui(term.second.v)))
                    return false;
            }
            return true;
        };
        for(std::size_t i=0;i<n;++i){
            const auto local=prepared.active[prefix?prefix->active[i]:i];
            if(!std::binary_search(part.word->owned.begin(),part.word->owned.end(),local))continue;
            auto& row=output[part.map[local]];
            if(period[i]){
                auto source=i;
                for(auto shift=horizon%period[i];shift;--shift)source=successor[source];
                if(!add_prefix(row,source,1))return false;
            }else{
                if(!add_prefix(row,i,1))return false;
                auto taps=get64(kernel->rows[i])&moving;
                for(;taps;taps&=taps-1){
                    auto source=low_bit_index(taps);
                    const auto length=period[source];
                    const auto turns=horizon/length, tail=horizon%length;
                    for(unsigned phase=0;phase<length;++phase,source=successor[source])
                        if(!add_prefix(row,source,turns+(phase<tail)))return false;
                }
            }
        }
        return true;
    }

    std::unique_ptr<AdditivePower> compose_additive(const Recipe& recipe,unsigned long horizon){
        AdditiveRows rows{};
        std::uint64_t shared=0;
        for(std::size_t i=0;i<recipe.width;++i){
            if(recipe.owners[i].part==pending)rows[i][i]=1;
            if(recipe.shared_sink(i))shared|=std::uint64_t{1}<<i;
        }
        for(const auto& part:recipe.parts)
            if(!compose_additive_part(rows,recipe,part,horizon))return {};

        auto result=std::make_unique<AdditivePower>();
        result->input_mask=~shared;
        result->offsets.reserve(recipe.width+1);
        result->offsets.push_back(0);
        for(std::size_t i=0;i<recipe.width;++i){
            std::uint64_t sum=0;
            for(std::size_t j=0;j<recipe.width;++j)if(const auto value=rows[i][j]){
                if(result->columns.size()==AdditivePower::max_terms)return {};
                result->columns.push_back(static_cast<unsigned char>(j));
                result->coefficients.push_back(value);
                sum+=value;
            }
            result->row_bound=std::max(result->row_bound,sum);
            result->offsets.push_back(static_cast<std::uint16_t>(result->columns.size()));
        }
        return result;
    }

    static Vector apply_additive_power(const AdditivePower& power,const Vector& values){
        std::array<std::uint64_t,AdditivePower::max_width> native;
        std::uint64_t largest=0;
        bool small=true;
        for(std::size_t i=0;i<values.size();++i){
            if(!fits64(values[i])){small=false;break;}
            native[i]=get64(values[i]);
            largest=std::max(largest,native[i]);
        }
        const auto* columns=power.columns.data();
        const auto* coefficients=power.coefficients.data();
        Vector output(values.size());
        if(small&&safe_bound(largest,power.row_bound,1)){
            for(std::size_t i=0;i<values.size();++i){
                std::uint64_t sum=0;
                for(auto term=power.offsets[i];term<power.offsets[i+1];++term)
                    sum+=coefficients[term]*native[columns[term]];
                set64(output[i],sum);
            }
        }else{
            for(std::size_t i=0;i<values.size();++i){
                auto term=power.offsets[i];
                const auto end=power.offsets[i+1];
                if(end-term==1&&coefficients[term]==1)output[i]=values[columns[term]];
                else for(;term<end;++term){
                    const auto& value=values[columns[term]];
                    if(!zero(value))mpz_addmul_ui(output[i].v,value.v,coefficients[term]);
                }
            }
        }
        return output;
    }

    void trim_additive_cache(AdditiveRecipe& recipe,std::size_t before){
        auto bytes=additive_cache_storage(recipe);
        auto& tail=recipe.extra_powers;
        while(bytes>AdditiveRecipe::power_bytes&&!tail.empty()){
            if(tail.back().power)bytes-=additive_power_storage(*tail.back().power);
            tail.pop_back();
            if(tail.empty()){
                bytes-=console_vector(tail);
                std::vector<AdditiveRecipe::PowerSlot>().swap(tail);
            }
        }
        if(bytes>AdditiveRecipe::power_bytes){
            auto& previous=recipe.uniform_powers[1];
            if(previous.power)bytes-=additive_power_storage(*previous.power);
            previous={};
        }
        if(console){
            if(bytes>=before)console->increase(bytes-before);
            else console->decrease(before-bytes);
        }
    }

    Vector apply_uniform_additive(Engine& engine,AdditiveRecipe& recipe,const Vector& values,
                                  mpz_srcptr steps){
        const auto split=[&]{return checked_state(apply_additive(engine,recipe,values,steps,AdditiveOutput::all));};
        if(!recipe.uniform||mpz_cmp_ui(steps,8)<0||mpz_cmp_ui(steps,65536)>0||
           (numeric_limit::bits&&(numeric_limit::bits!=numeric_limit::console_bits||
                                  numeric_limit::aggregate_bits!=numeric_limit::matrix_bits)))return split();
        const auto horizon=mpz_get_ui(steps);
        const auto support=[&]{
            std::uint64_t mask=0;
            for(std::size_t i=0;i<values.size();++i)mask|=std::uint64_t(!zero(values[i]))<<i;
            return mask;
        };
        auto& current=recipe.uniform_powers[0];
        auto& previous=recipe.uniform_powers[1];
        auto& tail=recipe.extra_powers;
        if(current.horizon!=horizon){
            if(previous.horizon==horizon)std::swap(current,previous);
            else if(!tail.empty()){
                const auto found=std::find_if(tail.begin(),tail.end(),[&](const auto& slot){return slot.horizon==horizon;});
                if(found!=tail.end()){
                    std::rotate(tail.begin(),found,found+1);
                    std::swap(current,previous);
                    std::swap(current,tail.front());
                }
            }
        }
        if(auto* power=current.power.get();power&&current.horizon==horizon){
            // The admitted prefix has at most eight passes over 32-bit coefficients.
            // The periodic tail only permutes and adds. Stay well inside the default
            // bits and aggregate limits even for intermediate lane results.
            if(numeric_limit::bits)for(const auto& value:values)
                if(mpz_size(value.v)>8192/GMP_NUMB_BITS)return split();
            const auto key=support()&power->input_mask;
            if(power->learned(key))return apply_additive_power(*power,values);
            // Publish the lane support facts before admitting a new support.
            auto result=split();
            power->remember(key);
            return result;
        }

        auto result=split();
        if(current.horizon!=horizon){
            const auto before=console?additive_cache_storage(recipe):0;
            if(previous.horizon){
                if(tail.empty()&&!tail.capacity())tail.reserve(AdditiveRecipe::extra_slots);
                if(tail.size()==AdditiveRecipe::extra_slots)tail.pop_back();
                tail.insert(tail.begin(),std::move(previous));
            }
            previous=std::move(current);
            current={nullptr,horizon,0};
            if(console||!tail.empty())trim_additive_cache(recipe,before);
        }
        if(current.repeats<4&&++current.repeats==4){
            if(auto power=compose_additive(recipe,horizon);
               power&&additive_power_storage(*power)<=AdditiveRecipe::power_bytes){
                const auto before=console?additive_cache_storage(recipe):0;
                power->remember(support()&power->input_mask);
                current.power=std::move(power);
                trim_additive_cache(recipe,before);
            }
        }
        return result;
    }

    Vector apply_total(Engine& engine,const Recipe& r,const Vector& values,mpz_srcptr steps,
                       std::size_t evaluated=pending,Vector* ready=nullptr,bool split_body=true){
        if(!mpz_sgn(steps))return values;
        if(r.has_shared_sinks)return apply_additive(engine,r,values,steps,AdditiveOutput::all,evaluated,ready);
        if(r.identity_part&&r.has_calls){
            if(evaluated==0&&ready)return std::move(*ready);
            return run_hierarchy(engine,*r.parts.front().word,values,steps,pending,split_body).values;
        }
        auto known=engine.apply_known(r.id,values,steps);
        Vector out=values;
        for(std::size_t i=0;i<known.indices.size();++i)out[known.indices[i]]=std::move(known.values[i]);
#ifndef D0_WEB
        if(split_body&&hierarchy_workers>1&&r.has_calls&&r.parts.size()>1&&
           apply_independent(engine,r,values,steps,evaluated,ready,out))return out;
#endif
        for(std::size_t index=0;index<r.parts.size();++index){
            const auto& p=r.parts[index];if(p.word->supported())continue;
            Vector result;
            if(index==evaluated&&ready)result=std::move(*ready);
            else result=execute_hierarchy_part(engine,*p.word,gather_part(p,values),steps,split_body);
            for(auto i:p.word->owned)out[p.map[i]]=std::move(result[i]);
        }
        return out;
    }
    static std::vector<bool> finite_closure(std::size_t width,const std::vector<pid_row>& rows){std::vector<std::size_t> producers(width,0),pending_sources(rows.size());std::vector<std::vector<std::size_t>> consumers(width);for(std::size_t pc=0;pc<rows.size();++pc){const auto& row=rows[pc];pending_sources[pc]=row.size[0];for(unsigned i=0;i<row.size[0];++i)consumers[row.variable[0][i]].push_back(pc);for(unsigned i=0;i<row.size[2];++i)++producers[row.variable[2][i]];}std::vector<std::size_t> queue;for(std::size_t v=0;v<width;++v)if(!producers[v])queue.push_back(v);std::vector<bool> result(rows.size(),false);for(std::size_t at=0;at<queue.size();++at)for(auto pc:consumers[queue[at]])if(!--pending_sources[pc]){result[pc]=true;for(unsigned i=0;i<rows[pc].size[2];++i){auto v=rows[pc].variable[2][i];if(!--producers[v])queue.push_back(v);}}return result;}
    static std::shared_ptr<ResourcePlan> resource_plan(std::size_t width,const std::vector<pid_row>& rows,const std::vector<bool>& selected){
        std::vector<bool> finite(width,true);for(std::size_t pc=0;pc<rows.size();++pc)if(!selected[pc])for(unsigned i=0;i<rows[pc].size[2];++i)finite[rows[pc].variable[2][i]]=false;
        auto p=std::make_shared<ResourcePlan>();p->index.assign(width,pending);for(const auto& row:rows){for(unsigned i=0;i<row.size[0];++i)setbit(p->consumed.v,row.variable[0][i]);if(row.size[0]==1)setbit(p->ordinary_sources.v,row.variable[0][0]);}
        for(const auto& row:rows)if(row.size[0]==2){auto a=static_cast<std::size_t>(row.variable[0][0]),b=static_cast<std::size_t>(row.variable[0][1]);if(!finite[a]&&!finite[b])return {};if(p->index[a]!=pending||p->index[b]!=pending)continue;auto v=finite[a]?a:b;p->index[v]=p->resources.size();p->resources.push_back(v);}
        if(p->resources.empty())return {};
        std::sort(p->resources.begin(),p->resources.end());p->index.assign(width,pending);p->weights.resize(width);for(std::size_t i=0;i<p->resources.size();++i)p->index[p->resources[i]]=i;
        std::vector<std::vector<std::size_t>> producers(width);for(std::size_t pc=0;pc<rows.size();++pc)for(unsigned i=0;i<rows[pc].size[2];++i)producers[rows[pc].variable[2][i]].push_back(pc);
        std::vector<bool> weighted(width,false);std::vector<std::size_t> ancestors=p->resources;for(auto v:ancestors)weighted[v]=true;for(std::size_t at=0;at<ancestors.size();++at)for(auto pc:producers[ancestors[at]])for(unsigned i=0;i<rows[pc].size[0];++i){auto v=rows[pc].variable[0][i];if(!weighted[v]){weighted[v]=true;ancestors.push_back(v);}}
        for(auto v:ancestors)mpz_set_ui(p->weights[v].v,1);
        std::vector<std::vector<std::size_t>> consumers(width);for(std::size_t pc=0;pc<rows.size();++pc)for(unsigned i=0;i<rows[pc].size[0];++i)consumers[rows[pc].variable[0][i]].push_back(pc);
        std::vector<std::size_t> pending_targets(width,0),queue;std::vector<std::vector<std::size_t>> predecessors(width);
        for(const auto& row:rows)for(unsigned i=0;i<row.size[0];++i){auto source=row.variable[0][i];if(weighted[source])for(unsigned j=0;j<row.size[2];++j){auto target=row.variable[2][j];if(weighted[target]){++pending_targets[source];predecessors[target].push_back(source);}}}
        std::size_t expected=0;for(std::size_t v=0;v<width;++v)if(weighted[v]){++expected;if(!pending_targets[v])queue.push_back(v);}
        for(std::size_t at=0;at<queue.size();++at){auto v=queue[at];for(auto pc:consumers[v]){Z sum;for(unsigned i=0;i<rows[pc].size[2];++i){auto target=rows[pc].variable[2][i];if(weighted[target])mpz_add(sum.v,sum.v,p->weights[target].v);}if(mpz_cmp(sum.v,p->weights[v].v)>0)p->weights[v]=std::move(sum);}for(auto source:predecessors[v])if(!--pending_targets[source])queue.push_back(source);}
        if(queue.size()!=expected)throw std::logic_error("finite resource supply contains a numeric cycle");return p;
    }
    static void map_role(pid_row& row,unsigned role,const std::vector<std::size_t>& mapping,
                         const std::vector<bool>* skip=nullptr){
        auto* values=row.variable[role];unsigned count=0;
        for(unsigned i=0;i<row.size[role];++i){const auto v=values[i];if(!skip||!(*skip)[v])values[count++]=static_cast<unsigned long>(mapping[v]);}
        if(count==2){if(values[0]>values[1])std::swap(values[0],values[1]);if(values[0]==values[1])count=1;}
        row.size[role]=count;
    }
    static std::shared_ptr<ReductionPlan> reduction_plan(std::size_t width,const std::vector<pid_row>& rows,
                                                        bool require_finite=true){
        auto p=std::make_shared<ReductionPlan>();std::vector<bool> zeros(width,false);std::vector<std::vector<std::size_t>> consumers(width),producers(width);
        for(std::size_t pc=0;pc<rows.size();++pc){const auto& row=rows[pc];bool dead=false;for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i)if(zeros[row.variable[role][i]])dead=true;if(dead){p->dead.push_back(pc);continue;}auto at=p->body.size();p->body.push_back(row);for(unsigned i=0;i<row.size[0];++i)consumers[row.variable[0][i]].push_back(at);for(unsigned i=0;i<row.size[2];++i){auto v=row.variable[2][i];zeros[v]=false;producers[v].push_back(at);}if(row.size[0]==1&&!row.size[1])zeros[row.variable[0][0]]=true;}
        std::vector<bool> paired(width,false);for(std::size_t a=0;a<width;++a)if(!paired[a]&&!consumers[a].empty())for(std::size_t b=a+1;b<width;++b)if(!paired[b]&&consumers[a]==consumers[b]&&producers[a]==producers[b]){paired[a]=paired[b]=true;p->pairs.emplace_back(a,b);break;}
        if(p->dead.empty()&&p->pairs.empty())return {};
        if(require_finite){
            std::vector<std::size_t> map(width);for(std::size_t v=0;v<width;++v)map[v]=v;for(auto pair:p->pairs)map[pair.second]=pair.first;
            std::vector<pid_row> numeric=p->body;for(auto& row:numeric)for(unsigned role=0;role<3;++role)map_role(row,role,map);
            bool delta=false;for(const auto& row:numeric)delta|=row.size[0]==2;if(delta){auto f=finite_closure(width,numeric);if(!resource_plan(width,numeric,f))return {};}
        }
        std::vector<bool> guards(width,false);for(const auto& row:p->body){for(unsigned i=0;i<row.size[0];++i)setbit(p->consumed.v,row.variable[0][i]);for(unsigned i=0;i<row.size[1];++i)guards[row.variable[1][i]]=true;}for(auto pair:p->pairs)p->guards.push_back(static_cast<unsigned char>((guards[pair.first]?1:0)|(guards[pair.second]?2:0)));
        return p;
    }
    static std::vector<std::size_t> delta_projection(const Word& w){std::vector<bool> included(w.width,false);std::vector<std::vector<std::size_t>> producers(w.width);for(std::size_t pc=0;pc<w.rows().size();++pc)for(unsigned i=0;i<w.rows()[pc].size[2];++i)producers[w.rows()[pc].variable[2][i]].push_back(pc);std::vector<std::size_t> queue;auto add=[&](std::size_t v){if(!included[v]){included[v]=true;queue.push_back(v);}};for(const auto& row:w.rows())if(row.size[0]==2)for(unsigned i=0;i<2;++i)add(row.variable[0][i]);for(std::size_t at=0;at<queue.size();++at)for(auto pc:producers[queue[at]])for(unsigned i=0;i<w.rows()[pc].size[0];++i)add(w.rows()[pc].variable[0][i]);std::sort(queue.begin(),queue.end());return queue;}
    std::shared_ptr<Word> word(std::size_t width,std::vector<pid_row> program){auto key=rows_key(width,program);auto old=word_ids.find(key);if(old!=word_ids.end()){++counters.word_hits;return words[old->second];}auto w=std::make_shared<Word>();w->id=words.size();w->width=width;bool guards=false,delta=false,duplicate=false,erase=false;std::vector<bool> writes(width,false),targets(width,false);
        for(const auto& row:program){if(row.size[0]==1){duplicate|=row.size[2]==2;erase|=row.size[2]==0;}if(row.size[0]==2){delta=true;++w->deltas;}if(row.size[1])guards=true;for(unsigned role=0;role<3;role+=2)for(unsigned i=0;i<row.size[role];++i)writes[row.variable[role][i]]=true;for(unsigned i=0;i<row.size[2];++i)targets[row.variable[2][i]]=true;}for(std::size_t i=0;i<width;++i)(writes[i]?w->owned:w->parameters).push_back(i);w->compact_observer=delta&&duplicate&&erase;w->nonrenewable=delta;for(const auto& row:program)if(row.size[0]==2)for(unsigned i=0;i<2;++i)if(targets[row.variable[0][i]])w->nonrenewable=false;
        std::vector<bool> selected;
        if(delta&&!w->nonrenewable){selected=finite_closure(width,program);w->finitely_replenished=true;for(std::size_t pc=0;pc<program.size();++pc)if(program[pc].size[0]==2&&!selected[pc])w->finitely_replenished=false;if(w->finitely_replenished)delta_certificates.emplace(w->id,std::move(selected));else{auto resources=resource_plan(width,program,selected);if(resources){w->special=std::make_unique<SpecialPlan>();w->special->resource=std::move(resources);}else{auto reduction=reduction_plan(width,program);if(reduction){w->special=std::make_unique<SpecialPlan>();w->special->reduction=std::move(reduction);}}}}w->family=delta?Family::pending_delta:guards?Family::guarded:Family::uniform;if(w->family==Family::guarded){w->guard=guard_flow(width,std::move(program),key);w->guard->word=w->id;}else w->program=std::move(program);
        const auto key_bytes=key.size();
        word_ids.emplace(std::move(key),w->id);words.push_back(w);
        console_word(*w,key_bytes);
        if(!w->supported())classify_extension(*w,selected);
        if(w->resource()||w->reduction()||w->extension())specialized_changed(*w);
        return w;
    }
    static std::shared_ptr<ChainSyntax> chain_syntax(std::size_t width,const std::vector<Event>& events){
        const auto depth=events.size()/2;
        if(depth<packed_chain_depth||events.size()%2==0||events.front().kind!=1||events[depth].kind!=0)return {};
        unsigned long next=0;
        for(std::size_t i=0;i<depth;++i){
            const auto& event=events[i];
            const auto& row=event.row;
            if(event.kind!=1||row.size[0]!=1||row.size[1]||row.size[2]>1||
               row.variable[0][0]!=next++||(row.size[2]&&row.variable[2][0]!=next++)||
               events[events.size()-1-i].kind!=2)return {};
        }
        const auto controls=next;
        auto leaf=events[depth].row;
        for(unsigned role=0;role<3;++role)for(unsigned i=0;i<leaf.size[role];++i){
            if(leaf.variable[role][i]!=next++)return {};
            leaf.variable[role][i]-=controls;
        }
        if(next!=width)return {};
        auto syntax=std::make_shared<ChainSyntax>();
        syntax->leaf=leaf;
        syntax->offsets.reserve(depth+1);
        next=0;
        syntax->offsets.push_back(next);
        for(std::size_t i=0;i<depth;++i){
            next+=1+events[i].row.size[2];
            syntax->offsets.push_back(next);
        }
        return syntax;
    }

    std::shared_ptr<Word> word_chain(std::size_t width,std::shared_ptr<const ChainSyntax> syntax,
                                    std::size_t layer){
        const auto depth=syntax->depth()-layer;
        const auto& leaf=syntax->leaf;
        std::string key("C");
        key_uint(key,depth);
        key.push_back(static_cast<char>(leaf.size[0]|(leaf.size[1]<<2)|(leaf.size[2]<<4)));
        const auto flags=key.size();
        key.resize(flags+(depth+7)/8);
        for(std::size_t i=0;i<depth;++i)
            if(syntax->offsets[layer+i+1]-syntax->offsets[layer+i]==2)
                key[flags+i/8]=static_cast<char>(static_cast<unsigned char>(key[flags+i/8])|(1u<<(i%8)));
        auto old=word_ids.find(key);
        if(old!=word_ids.end()){++counters.word_hits;return words[old->second];}
        auto w=std::make_shared<ChainWord>();
        w->id=words.size();
        w->width=width;
        w->family=Family::pending_call;
        w->calls=depth;
        w->deltas=leaf.size[0]==2;
        w->packed_chain=true;
        const auto guard=width-leaf.size[1]-leaf.size[2];
        w->owned.reserve(width-leaf.size[1]);
        for(std::size_t v=0;v<width;++v)
            (guard<=v&&v<guard+leaf.size[1]?w->parameters:w->owned).push_back(v);
        w->call_spans.emplace_back(0,w->event_count());
        w->chain=std::move(syntax);
        w->layer=layer;
        const auto key_bytes=key.size();
        word_ids.emplace(std::move(key),w->id);
        words.push_back(w);
        console_word(*w,key_bytes);
        return w;
    }

    std::shared_ptr<Word> word_events(std::size_t width,std::vector<Event> events){
        const auto has_calls=std::any_of(events.begin(),events.end(),[](const Event& e){return e.kind==1;});
        if(!has_calls){
            std::vector<pid_row> program;
            program.reserve(events.size());
            for(const auto& e:events)if(e.kind==0)program.push_back(e.row);
            return word(width,std::move(program));
        }
        if(auto syntax=chain_syntax(width,events))return word_chain(width,std::move(syntax),0);
        std::string key("E");
        key_uint(key,width);
        for(const auto& e:events)key_event(key,e);
        auto old=word_ids.find(key);
        if(old!=word_ids.end()){++counters.word_hits;return words[old->second];}
        auto w=std::make_shared<Word>();
        w->id=words.size();
        w->width=width;
        w->family=Family::pending_call;
        std::vector<bool> writes(width,false);
        for(const auto& e:events)if(e.kind!=2){
            if(e.kind==1)++w->calls;
            else if(e.row.size[0]==2)++w->deltas;
            for(unsigned role:{0,2})for(unsigned i=0;i<e.row.size[role];++i)
                writes[e.row.variable[role][i]]=true;
        }
        for(std::size_t i=0;i<width;++i)(writes[i]?w->owned:w->parameters).push_back(i);
        for(std::size_t i=0;i<events.size();){
            if(events[i].kind==0){++i;continue;}
            if(events[i].kind!=1)throw std::invalid_argument("unexpected return");
            const auto begin=i++;
            std::size_t depth=1;
            while(i<events.size()&&depth){
                if(events[i].kind==1)++depth;
                else if(events[i].kind==2)--depth;
                else if(events[i].kind!=0)throw std::invalid_argument("invalid call event");
                ++i;
            }
            if(depth)throw std::invalid_argument("unclosed call");
            w->call_spans.emplace_back(begin,i);
        }
        w->events=std::move(events);
        const auto key_bytes=key.size();
        word_ids.emplace(std::move(key),w->id);
        words.push_back(w);
        console_word(*w,key_bytes);
        return w;
    }
    std::shared_ptr<Recipe> intern_recipe(std::size_t width,std::vector<Part> parts){
        if(parts.empty())throw std::invalid_argument("empty component recipe");
        std::string key;
        key_uint(key,width);
        bool identity_part=parts.size()==1&&parts.front().map.size()==width;
        for(std::size_t i=0;i<width&&identity_part;++i)identity_part=parts.front().map[i]==i;
        bool complete=true,d0_complete=true;
        if(identity_part){
            const auto& word=*parts.front().word;
            if(word.width!=width)throw std::invalid_argument("component map width mismatch");
            if(word.owned.empty())throw std::invalid_argument("component has no owned variables");
            complete=word.supported();
            d0_complete=word.family==Family::uniform||word.family==Family::guarded;
            // A zero part-map size is reserved for an identity map in RAM.
            key_uint(key,word.id);
            key_uint(key,0);
        }else{
            std::vector<bool> owned(width,false),mentioned(width,false),seen(width,false);
            std::size_t prior=0;
            bool first=true;
            for(const auto& p:parts){
                if(p.map.size()!=p.word->width)throw std::invalid_argument("component map width mismatch");
                for(auto at:p.map){
                    if(at>=width||seen[at])throw std::invalid_argument("invalid component map");
                    seen[at]=true;
                    mentioned[at]=true;
                }
                for(auto at:p.map)seen[at]=false;
                if(p.word->owned.empty())throw std::invalid_argument("component has no owned variables");
                auto minimum=width;
                for(auto i:p.word->owned){
                    const auto at=p.map[i];
                    if(owned[at])throw std::invalid_argument("components overlap their writes");
                    owned[at]=true;
                    minimum=std::min(minimum,at);
                }
                if(!first&&minimum<=prior)throw std::invalid_argument("noncanonical component order");
                first=false;
                prior=minimum;
                d0_complete&=p.word->family==Family::uniform||p.word->family==Family::guarded;
                complete&=p.word->supported();
                key_uint(key,p.word->id);
                key_uint(key,p.map.size());
                for(auto i:p.map)key_uint(key,i);
            }
            if(std::find(mentioned.begin(),mentioned.end(),false)!=mentioned.end())
                throw std::invalid_argument("missing recipe coordinate");
            for(const auto& p:parts)for(auto i:p.word->parameters)
                if(owned[p.map[i]])throw std::invalid_argument("component parameter is mutable");
        }
        auto old=recipe_ids.find(key);
        if(old!=recipe_ids.end())return recipes[old->second];
        auto r=std::make_shared<Recipe>();
        r->id=recipes.size();
        r->width=width;
        r->parts=std::move(parts);
        r->complete=complete;
        r->d0_complete=d0_complete;
        r->identity_part=identity_part;
        if(r->identity_part){
            r->has_calls=r->parts.front().word->calls!=0;
        }else{
            r->owners.resize(width);
            for(std::size_t pi=0;pi<r->parts.size();++pi)
                for(auto local:r->parts[pi].word->owned)r->owners[r->parts[pi].map[local]]={pi,local};
            std::vector<std::size_t> positions(width,pending),supported_positions(width,pending);
            for(std::size_t i=0;i<width;++i){
                const auto owner=r->owners[i];
                bool known=owner.part==pending,supported=known;
                if(known)r->readonly.push_back(i);
                else{
                    const auto& word=*r->parts[owner.part].word;
                    known=word.family==Family::uniform||word.family==Family::guarded;
                    supported=word.supported();
                }
                if(known){positions[i]=r->known.size();r->known.push_back(i);}
                if(supported){supported_positions[i]=r->supported_indices.size();r->supported_indices.push_back(i);}
            }
            for(auto i:r->readonly)r->readonly_scatter.push_back(positions[i]);
            for(auto& p:r->parts){
                r->has_calls|=p.word->calls!=0;
                if(p.word->family==Family::uniform||p.word->family==Family::guarded)
                    for(auto local:p.word->owned)p.scatter.push_back(positions[p.map[local]]);
                if(p.word->supported())
                    for(auto local:p.word->owned)p.known_scatter.push_back(supported_positions[p.map[local]]);
            }
        }
        const auto key_bytes=key.size();
        recipe_ids.emplace(std::move(key),r->id);recipes.push_back(r);
        console_recipe(*r,key_bytes);
        return r;
    }
    Recipe& runtime_recipe(Recipe& base){
        if(base.additive_checked)return base.additive_recipe?*base.additive_recipe:base;
        if(base.has_calls){base.additive_checked=true;return base;}

        std::unique_ptr<AdditiveRecipe> split;
        for(std::size_t i=0;i<base.parts.size();++i){
            const auto& part=base.parts[i];
            auto lanes=flat_additive_lanes(part.word->width,part.word->rows());
            std::vector<Part> lanes_ready;
            lanes_ready.reserve(lanes.size());
            for(auto& lane:lanes){
                auto compiled_word=word(lane.map.size(),std::move(lane.rows));
                if(part.word->supported()&&!compiled_word->supported()){
                    lanes_ready.clear();
                    break;
                }
                for(auto& coordinate:lane.map)coordinate=part.map[coordinate];
                lanes_ready.push_back(Part{std::move(compiled_word),std::move(lane.map),{}, {}});
            }
            if(!lanes_ready.empty()){
                if(!split){
                    split=std::make_unique<AdditiveRecipe>();
                    split->id=base.id;
                    split->width=base.width;
                    split->has_shared_sinks=true;
                    for(std::size_t j=0;j<i;++j)
                        split->parts.push_back(Part{base.parts[j].word,base.parts[j].map,{}, {}});
                }
                for(auto& lane:lanes_ready)split->parts.push_back(std::move(lane));
            }else if(split)split->parts.push_back(Part{part.word,part.map,{}, {}});
        }
        if(!split){base.additive_checked=true;return base;}

        split->owners.resize(base.width);
        split->uniform=base.width<=AdditivePower::max_width;
        std::vector<bool> d0(base.width,true),known(base.width,true);
        for(std::size_t i=0;i<split->parts.size();++i){
            const auto& part=split->parts[i];
            const bool ordinary=!part.word->deltas;
            const bool supported=part.word->supported();
            split->complete&=supported;
            split->d0_complete&=ordinary;
            split->uniform&=part.word->family==Family::uniform;
            for(auto local:part.word->owned){
                const auto v=part.map[local];
                auto& owner=split->owners[v];
                // A sentinel local coordinate distinguishes a shared write
                // from a genuinely unwritten (read-only) coordinate.
                owner=owner.local==pending?Owner{i,local}:Owner{pending,0};
                if(!ordinary)d0[v]=false;
                if(!supported)known[v]=false;
            }
        }
        std::vector<std::size_t> d0_at(base.width,pending),known_at(base.width,pending);
        for(std::size_t v=0;v<base.width;++v){
            if(split->owners[v].local==pending)split->readonly.push_back(v);
            if(d0[v]){d0_at[v]=split->known.size();split->known.push_back(v);}
            if(known[v]){known_at[v]=split->supported_indices.size();split->supported_indices.push_back(v);}
        }
        for(auto& part:split->parts)for(auto local:part.word->owned){
            part.scatter.push_back(d0_at[part.map[local]]);
            part.known_scatter.push_back(known_at[part.map[local]]);
        }
        if(console)console->increase(recipe_storage(*split));
        base.additive_recipe=std::move(split);
        base.additive_checked=true;
        return *base.additive_recipe;
    }
    std::shared_ptr<Recipe> decompose_events(std::size_t width,std::vector<Event> events,bool canonical=false){std::vector<std::pair<std::size_t,std::size_t>> atoms;for(std::size_t i=0;i<events.size();){auto start=i;if(events[i].kind==0)++i;else if(events[i].kind==1){std::size_t depth=1;++i;while(i<events.size()&&depth){if(events[i].kind==1)++depth;else if(events[i].kind==2)--depth;++i;}if(depth)throw std::invalid_argument("unclosed call");}else throw std::invalid_argument("unexpected return");atoms.emplace_back(start,i);}
        if(atoms.size()==1){
            Part part;
            if(canonical){part.map.resize(width);std::iota(part.map.begin(),part.map.end(),std::size_t{0});}
            else{
                std::vector<std::size_t> local(width,pending);
                for(auto& event:events)if(event.kind!=2)normalize_row(event.row,local,part.map);
            }
            part.word=word_events(part.map.size(),std::move(events));
            std::vector<Part> parts;
            parts.push_back(std::move(part));
            return intern_recipe(width,std::move(parts));
        }
        std::vector<bool> writes(width,false);for(const auto& e:events)if(e.kind!=2)for(unsigned role=0;role<3;role+=2)for(unsigned i=0;i<e.row.size[role];++i)writes[e.row.variable[role][i]]=true;
        std::vector<std::size_t> parent(width);std::vector<unsigned char> rank(width,0);for(std::size_t i=0;i<width;++i)parent[i]=i;auto root=[&](std::size_t v){while(parent[v]!=v){parent[v]=parent[parent[v]];v=parent[v];}return v;};auto unite=[&](std::size_t a,std::size_t v){a=root(a);v=root(v);if(a==v)return;if(rank[a]<rank[v])std::swap(a,v);parent[v]=a;if(rank[a]==rank[v])++rank[a];};
        for(const auto& atom:atoms){auto first=events[atom.first].row.variable[0][0];for(auto at=atom.first;at<atom.second;++at){const auto& e=events[at];if(e.kind==2)continue;for(unsigned role=0;role<3;++role)for(unsigned i=0;i<e.row.size[role];++i){auto v=e.row.variable[role][i];if(writes[v])unite(first,v);}}}
        std::map<std::size_t,std::vector<std::size_t>> groups;for(std::size_t i=0;i<atoms.size();++i)groups[root(events[atoms[i].first].row.variable[0][0])].push_back(i);std::vector<Part> parts;std::vector<std::size_t> local(width,pending);
        for(const auto& group:groups){std::vector<Event> program;Part part;for(auto ai:group.second){const auto& atom=atoms[ai];for(auto at=atom.first;at<atom.second;++at){auto e=events[at];if(e.kind!=2)normalize_row(e.row,local,part.map);program.push_back(e);}}part.word=word_events(part.map.size(),std::move(program));for(auto v:part.map)local[v]=pending;parts.push_back(std::move(part));}
        auto minimum=[](const Part& p){auto result=p.map[p.word->owned[0]];for(auto i:p.word->owned)result=std::min(result,p.map[i]);return result;};std::sort(parts.begin(),parts.end(),[&](const Part& a,const Part& b){return minimum(a)<minimum(b);});return intern_recipe(width,std::move(parts));
    }
    std::shared_ptr<EventPlan> adopt_events(Word& w,std::shared_ptr<Recipe> background,std::vector<std::size_t> map,const std::vector<bool>* finite=nullptr,bool replenished=false){if(finite?w.event_plan!=nullptr:((replenished?!w.finitely_replenished:!w.nonrenewable)||w.event_plan!=nullptr))throw std::invalid_argument("invalid or duplicate event plan");auto p=std::make_shared<EventPlan>();p->word=&w;p->finite=finite!=nullptr;if(finite){p->f=std::make_unique<FiniteData>();p->f->markers=*finite;}p->background=std::move(background);p->map=std::move(map);p->inverse.resize(w.width,pending);if(!finite)p->source_index.resize(w.width,pending);for(std::size_t i=0;i<p->map.size();++i){auto v=p->map[i];if(v>=w.width||p->inverse[v]!=pending)throw std::invalid_argument("invalid background coordinate map");p->inverse[v]=i;}std::vector<bool> mentioned(w.width,false);std::size_t count=0;for(std::size_t pc=0;pc<w.rows().size();++pc){const auto& row=w.rows()[pc];for(unsigned i=0;i<row.size[0];++i){setbit(p->consumed.v,row.variable[0][i]);if(row.size[0]==2)p->source_index[row.variable[0][i]]=0;}if(!(p->finite?p->f->markers[pc]:row.size[0]==2)){setbit(p->background_sources.v,row.variable[0][0]);++count;for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)mentioned[row.variable[role][i]]=true;}}if(replenished){p->d=std::make_unique<DeltaData>();auto certificate=delta_certificates.find(w.id);if(certificate==delta_certificates.end())throw std::logic_error("missing finite delta certificate");p->d->selected=std::move(certificate->second);delta_certificates.erase(certificate);p->sources=delta_projection(w);p->source_index.assign(w.width,pending);for(std::size_t i=0;i<p->sources.size();++i)p->source_index[p->sources[i]]=i;}else if(!finite)for(std::size_t i=0;i<w.width;++i)if(p->source_index[i]!=pending){p->source_index[i]=p->sources.size();p->sources.push_back(i);}for(std::size_t i=0;i<w.width;++i)if(mentioned[i]!=(p->inverse[i]!=pending))throw std::invalid_argument("background variables differ from ordinary body");if(!count){if(p->background||!p->map.empty())throw std::invalid_argument("empty background is identity");}else{if(!p->background||!p->background->d0_complete||p->background->width!=p->map.size())throw std::invalid_argument("invalid nonrenewable background");p->cuts.resize(p->background->parts.size());for(std::size_t pc=0;pc<w.rows().size();++pc){const auto& row=w.rows()[pc];if(p->finite?p->f->markers[pc]:row.size[0]==2)continue;auto owner=p->background->owner(p->inverse[row.variable[0][0]]);if(owner.part==pending)throw std::invalid_argument("background source has no owner");for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i){auto other=p->background->owner(p->inverse[row.variable[role][i]]);if(other.part!=pending&&other.part!=owner.part)throw std::invalid_argument("background splits dependent instructions");}p->cuts[owner.part].push_back(pc);}
            for(std::size_t pi=0;pi<p->background->parts.size();++pi){const auto& part=p->background->parts[pi];if(part.word->rows().size()!=p->cuts[pi].size())throw std::invalid_argument("background instruction count differs");for(std::size_t j=0;j<part.word->rows().size();++j){const auto& a=part.word->rows()[j];const auto& b=w.rows()[p->cuts[pi][j]];for(unsigned role=0;role<3;++role){if(a.size[role]!=b.size[role])throw std::invalid_argument("background role differs");std::size_t x[2]={0,0},y[2]={0,0};for(unsigned i=0;i<a.size[role];++i){x[i]=p->map[part.map[a.variable[role][i]]];y[i]=b.variable[role][i];}if(a.size[role]==2){if(x[0]>x[1])std::swap(x[0],x[1]);if(y[0]>y[1])std::swap(y[0],y[1]);}if(x[0]!=y[0]||x[1]!=y[1])throw std::invalid_argument("background instruction differs");}}}}
        if(!p->background&&w.nonrenewable){
            // Every delta permanently exhausts an input. A delta which was
            // disabled in the first pass can never acquire a new input or guard.
            p->one_pass=true;
            if(w.deltas>1){
                for(const auto& row:w.rows())for(unsigned i=0;i<row.size[2];++i)
                    mentioned[row.variable[2][i]]=true;
                for(const auto& row:w.rows())for(unsigned i=0;i<row.size[1];++i)
                    if(mentioned[row.variable[1][i]])p->one_pass=false;
            }
        }
        if(p->d&&p->background)for(std::size_t pi=0;pi<p->background->parts.size();++pi){const auto& part=p->background->parts[pi];for(auto local:part.word->owned)if(p->source_index[p->map[part.map[local]]]==pending){p->d->mask_parts.push_back(pi);break;}}
        if(p->finite){
            /* The maximal closure leaves no finite rows in any background
               component. Restore this derived certificate on SQLite load too. */
            if(p->background)for(auto& part:p->background->parts){part.word->finite_checked=true;if(part.word->guard)part.word->guard->finite_checked=true;}
            w.finite_checked=true;p->f->supply_finite.assign(w.width,true);p->f->produced.assign(w.width,false);for(const auto& row:w.rows())for(unsigned i=0;i<row.size[2];++i)p->f->produced[row.variable[2][i]]=true;for(std::size_t pc=0;pc<w.rows().size();++pc)if(!p->f->markers[pc])for(unsigned i=0;i<w.rows()[pc].size[2];++i)p->f->supply_finite[w.rows()[pc].variable[2][i]]=false;w.event_plan=p;if(w.guard)w.guard->finite=p;}else w.event_plan=p;
        if(console){
            console->increase(console_event_storage(*p));
            console->record([&]{console->events.try_emplace(p.get());});
        }
        return p;
    }
    std::shared_ptr<EventPlan> events(Word& w){
        if(!w.nonrenewable&&!w.finitely_replenished)throw std::invalid_argument("word has no finite delta solver");if(w.event_plan)return w.event_plan;std::vector<std::size_t> map;
        std::vector<Event> body;std::vector<std::size_t> local(w.width,pending);for(const auto& original:w.rows())if(original.size[0]==1){auto row=original;normalize_row(row,local,map);body.push_back(Event{0,row});}
        auto background=body.empty()?nullptr:decompose_events(map.size(),std::move(body));return adopt_events(w,std::move(background),std::move(map),nullptr,w.finitely_replenished);
    }
    static std::vector<bool> finite_rows(const Word& w){std::vector<std::size_t> producers(w.width,0);std::vector<std::vector<std::size_t>> consumers(w.width);const auto& rows=w.rows();for(std::size_t pc=0;pc<rows.size();++pc){const auto& row=rows[pc];if(row.size[0]!=1)throw std::invalid_argument("finite transfer analysis requires D0");consumers[row.variable[0][0]].push_back(pc);for(unsigned i=0;i<row.size[2];++i)++producers[row.variable[2][i]];}std::vector<std::size_t> queue;for(std::size_t v=0;v<w.width;++v)if(!producers[v])queue.push_back(v);std::vector<bool> result(rows.size(),false);for(std::size_t at=0;at<queue.size();++at)for(auto pc:consumers[queue[at]]){result[pc]=true;const auto& row=rows[pc];for(unsigned i=0;i<row.size[2];++i){auto v=row.variable[2][i];if(!--producers[v])queue.push_back(v);}}return result;}
    std::shared_ptr<EventPlan> finite(Word& w){if(w.finite_checked)return w.event_plan;if(w.family!=Family::uniform&&w.family!=Family::guarded)throw std::invalid_argument("finite transfer analysis requires D0");auto selected=finite_rows(w);w.finite_checked=true;if(w.guard)w.guard->finite_checked=true;if(std::find(selected.begin(),selected.end(),true)==selected.end())return nullptr;std::vector<std::size_t> map,local(w.width,pending);std::vector<Event> body;for(std::size_t pc=0;pc<w.rows().size();++pc)if(!selected[pc]){auto row=w.rows()[pc];normalize_row(row,local,map);body.push_back(Event{0,row});}auto background=body.empty()?nullptr:decompose_events(map.size(),std::move(body));
        return adopt_events(w,std::move(background),std::move(map),&selected);}
    std::shared_ptr<EventPlan> finite_guard(GuardFlow& g){if(g.finite_checked)return g.finite;if(g.word==pending)throw std::logic_error("guarded program has no word");return finite(*words.at(g.word));}
    static bool marker(const EventPlan& p,std::size_t pc){return p.finite?p.f->markers[pc]:p.word->rows()[pc].size[0]==2;}
    static Z values_mask(const Vector& values){
        Z mask;
        if(values.size()<=64){
            std::uint64_t bits=0;
            for(std::size_t i=0;i<values.size();++i)
                bits|=std::uint64_t(!zero(values[i]))<<i;
            if(bits)set64(mask,bits);
        }else{
            for(std::size_t i=0;i<values.size();++i)
                if(!zero(values[i]))setbit(mask.v,i);
        }
        return mask;
    }
    static constexpr std::size_t d0_scalar_rows=64;
    static std::optional<BoundedZero> probe_d0_date(const Word& word,mpz_srcptr steps,
            std::uint64_t& mask,std::size_t variable,unsigned long& advanced){
        struct Test {std::uint64_t required,source,targets;};
        std::array<Test,d0_scalar_rows> code;
        const auto& rows=word.rows();
        if(rows.size()>code.size())return std::nullopt;
        const auto stop=std::uint64_t{1}<<variable;
        if(mpz_cmp_ui(steps,1)==0){
            const auto before=mask;
            bool consumed=false;
            for(const auto& row:rows){
                const auto source=std::uint64_t{1}<<row.variable[0][0];
                consumed|=source==stop;
                if(!(mask&source))continue;
                bool enabled=true;
                for(unsigned j=0;j<row.size[1];++j)
                    enabled&=(mask&(std::uint64_t{1}<<row.variable[1][j]))!=0;
                if(!enabled)continue;
                mask^=source;
                for(unsigned j=0;j<row.size[2];++j)mask|=std::uint64_t{1}<<row.variable[2][j];
            }
            if(!consumed)return BoundedZero{BoundedStatus::never,{}};
            ++advanced;
            const auto status=!(mask&stop)?BoundedStatus::found:
                mask==before?BoundedStatus::never:BoundedStatus::up_to;
            return BoundedZero{status,Z(advanced)};
        }
        std::uint64_t consumed=0;
        for(std::size_t i=0;i<rows.size();++i){
            const auto& row=rows[i];
            const auto source=std::uint64_t{1}<<row.variable[0][0];
            Test test{source,source,0};
            for(unsigned j=0;j<row.size[1];++j)test.required|=std::uint64_t{1}<<row.variable[1][j];
            for(unsigned j=0;j<row.size[2];++j)test.targets|=std::uint64_t{1}<<row.variable[2][j];
            code[i]=test;consumed|=source;
        }
        if(!(consumed&stop))return BoundedZero{BoundedStatus::never,Z()};
        const auto budget=std::max(1ul,4096ul/static_cast<unsigned long>(rows.size()));
        auto walk=[&](unsigned long count,std::uint64_t observed)->std::optional<BoundedZero>{
            auto checkpoint=mask&observed;
            unsigned long period=1,edge=1;
            for(unsigned long at=1;at<=count;++at){
                for(std::size_t i=0;i<rows.size();++i){
                    const auto& row=code[i];
                    if((mask&row.required)==row.required)mask=(mask^row.source)|row.targets;
                }
                ++advanced;
                if(!(mask&stop))return BoundedZero{BoundedStatus::found,Z(advanced)};
                const auto current=mask&observed;
                if(current==checkpoint)return BoundedZero{BoundedStatus::never,Z(advanced)};
                if(at==edge){checkpoint=current;period*=2;edge+=period;}
            }
            return std::nullopt;
        };
        const auto first=mpz_cmp_ui(steps,budget)<=0?mpz_get_ui(steps):budget;
        if(auto result=walk(first,std::numeric_limits<std::uint64_t>::max()))return result;
        if(mpz_cmp_ui(steps,advanced)==0)return BoundedZero{BoundedStatus::up_to,copy(steps)};

        if(word.width<=16384/rows.size()){
            auto live=stop;
            for(;;){
                auto incoming=live;
                for(std::size_t end=rows.size();end;){
                    const auto& row=code[--end];
                    if(row.required==row.source){
                        if(incoming&row.targets)incoming|=row.source;
                        else incoming&=~row.source;
                    }else if(incoming&(row.source|row.targets))incoming|=row.required;
                }
                const auto expanded=live|incoming;
                if(expanded==live)break;
                live=expanded;
            }
            const auto full=word.width==64?std::numeric_limits<std::uint64_t>::max():
                            (std::uint64_t{1}<<word.width)-1;
            if(live!=full){
                Z remaining;mpz_sub_ui(remaining.v,steps,advanced);
                const auto count=mpz_cmp_ui(remaining.v,budget)<=0?mpz_get_ui(remaining.v):budget;
                if(auto result=walk(count,live))return result;
                if(mpz_cmp_ui(steps,advanced)==0)return BoundedZero{BoundedStatus::up_to,copy(steps)};
            }
        }
        return std::nullopt;
    }
    static void boolean_row(Z& mask,const pid_row& row){
        if(!tstbit(mask.v,row.variable[0][0]))return;
        for(unsigned i=0;i<row.size[1];++i)if(!tstbit(mask.v,row.variable[1][i]))return;
        clearbit(mask.v,row.variable[0][0]);
        for(unsigned i=0;i<row.size[2];++i)setbit(mask.v,row.variable[2][i]);
    }
    // Demand before a D0 row. An unconditional transfer clears its source;
    // a guarded transfer may preserve it and needs the condition bits.
    static bool pull_boolean_row(Z& live,const pid_row& row){
        bool feeds=false;
        for(unsigned i=0;i<row.size[2];++i)feeds|=tstbit(live.v,row.variable[2][i]);
        const auto source=row.variable[0][0];
        const bool relevant=feeds||tstbit(live.v,source);
        if(!row.size[1]){
            if(feeds)setbit(live.v,source);else clearbit(live.v,source);
        }else if(relevant){
            setbit(live.v,source);
            for(unsigned i=0;i<row.size[1];++i)setbit(live.v,row.variable[1][i]);
        }
        return relevant;
    }
    static void pull_boolean_pass(Z& live,const std::vector<pid_row>& rows,std::size_t end){
        while(end)pull_boolean_row(live,rows[--end]);
    }
    static std::optional<BoundedZero> probe_wide_d0_date(const Word& word,mpz_srcptr steps,
            Z& mask,std::size_t variable,unsigned long& advanced){
        const auto& rows=word.rows();
        bool consumed=false;
        for(const auto& row:rows)consumed|=row.variable[0][0]==variable;
        if(!consumed)return BoundedZero{BoundedStatus::never,Z()};
        const auto budget=std::max<std::size_t>(1,4096/rows.size());
        auto walk=[&](unsigned long count,const Z* projection)->std::optional<BoundedZero>{
            Z checkpoint=mask,current;
            if(projection)mpz_and(checkpoint.v,checkpoint.v,projection->v);
            unsigned long period=1,edge=1;
            for(unsigned long at=1;at<=count;++at){
                for(const auto& row:rows)boolean_row(mask,row);
                ++advanced;
                if(!tstbit(mask.v,variable))return BoundedZero{BoundedStatus::found,Z(advanced)};
                if(projection)mpz_and(current.v,mask.v,projection->v);
                else current=mask;
                if(mpz_cmp(current.v,checkpoint.v)==0)return BoundedZero{BoundedStatus::never,Z(advanced)};
                if(at==edge){checkpoint=current;period*=2;edge+=period;}
            }
            return std::nullopt;
        };
        const auto first=compare_size(steps,budget)<=0?static_cast<unsigned long>(mpz_get_ui(steps)):
                         static_cast<unsigned long>(budget);
        if(auto result=walk(first,nullptr))return result;
        if(mpz_cmp_ui(steps,advanced)==0)return BoundedZero{BoundedStatus::up_to,copy(steps)};

        if(word.width<=16384/rows.size()){
            Z live;setbit(live.v,variable);
            for(;;){
                Z incoming=live;
                pull_boolean_pass(incoming,rows,rows.size());
                if(subset(incoming,live))break;
                mpz_ior(live.v,live.v,incoming.v);
            }
            if(mpz_popcount(live.v)<word.width){
                Z remaining;mpz_sub_ui(remaining.v,steps,advanced);
                const auto count=compare_size(remaining.v,budget)<=0?mpz_get_ui(remaining.v):
                                 static_cast<unsigned long>(budget);
                if(auto result=walk(count,&live))return result;
                if(mpz_cmp_ui(steps,advanced)==0)return BoundedZero{BoundedStatus::up_to,copy(steps)};
            }
        }
        return std::nullopt;
    }
    struct Pullback {bool ready=false,linear=false;Z mask;};
    bool observation(EventPlan& p,std::size_t cut,std::size_t variable,const Z& mask,Pullback& pullback){auto global=p.inverse[variable];const auto owner=p.background->owner(global);if(p.cuts[owner.part].empty()||cut<=p.cuts[owner.part].front())return tstbit(mask.v,owner.local);auto key=std::make_tuple(cut,variable,mask_key(mask.v));auto old=p.observations.find(key);if(old!=p.observations.end()){++counters.observation_hits;return old->second;}const auto& part=p.background->parts[owner.part];const auto& rows=part.word->rows();auto count=static_cast<std::size_t>(std::lower_bound(p.cuts[owner.part].begin(),p.cuts[owner.part].end(),cut)-p.cuts[owner.part].begin());
        if(!pullback.ready){pullback.ready=true;pullback.linear=true;for(std::size_t i=0;i<count;++i)if(rows[i].size[1])pullback.linear=false;if(pullback.linear){setbit(pullback.mask.v,owner.local);for(auto i=count;i>0;--i){const auto& row=rows[i-1];bool feeds=false;for(unsigned j=0;j<row.size[2];++j)if(tstbit(pullback.mask.v,row.variable[2][j]))feeds=true;clearbit(pullback.mask.v,row.variable[0][0]);if(feeds)setbit(pullback.mask.v,row.variable[0][0]);}}}
        bool result;if(pullback.linear)result=intersects(pullback.mask.v,mask.v);else{auto state=mask;for(std::size_t i=0;i<count;++i)boolean_row(state,rows[i]);result=tstbit(state.v,owner.local);}p.observations.emplace(std::move(key),result);specialized_changed(*p.word);return result;
    }
    struct Guide {struct Phase {Z start,length;bool bounded=false;std::shared_ptr<Guide> leaf;};std::size_t prefix=0,period=1;std::vector<bool> initial,cycle;std::vector<std::size_t> residues;std::vector<Phase> phases;bool allows(std::size_t t)const{return t<prefix?initial[t]:cycle[(t-prefix)%period];}};
    static constexpr std::size_t observation_min_width=17;
    static std::optional<ProjectedObservation> compile_observation(const Word& word,
            std::size_t variable,std::size_t cut){
        const auto& rows=word.rows();
        constexpr std::size_t work=32768;
        if(word.width<observation_min_width||rows.empty()||rows.size()>work/3)return std::nullopt;
        ProjectedObservation reader;
        setbit(reader.live.v,variable);
        pull_boolean_pass(reader.live,rows,cut);
        if(mpz_popcount(reader.live.v)+2>word.width)return std::nullopt;
        auto remaining=work-cut-rows.size();
        while(remaining>=rows.size()){
            remaining-=rows.size();
            auto incoming=reader.live;
            pull_boolean_pass(incoming,rows,rows.size());
            if(subset(incoming,reader.live)){
                // Track the observation and the next projected boundary in one
                // pass. A row not demanded here can be omitted altogether.
                auto live=reader.live;
                for(auto pc=rows.size();pc;--pc){
                    if(pc==cut)setbit(live.v,variable);
                    if(pull_boolean_row(live,rows[pc-1]))reader.pcs.push_back(pc-1);
                }
                std::reverse(reader.pcs.begin(),reader.pcs.end());
                reader.cut=static_cast<std::size_t>(std::lower_bound(reader.pcs.begin(),reader.pcs.end(),cut)-reader.pcs.begin());
                return reader;
            }
            mpz_ior(reader.live.v,reader.live.v,incoming.v);
            if(mpz_popcount(reader.live.v)+2>word.width)return std::nullopt;
        }
        return std::nullopt;
    }
    static std::optional<Guide> read_observation(const Word& word,const ProjectedObservation& reader,
            mpz_srcptr mask,std::size_t variable){
        constexpr std::size_t max_states=512,max_work=8192;
        const auto limit=std::min(max_states,max_work/std::max<std::size_t>(1,reader.pcs.size()));
        Z state;
        mpz_and(state.v,mask,reader.live.v);
        std::unordered_map<std::string,std::size_t> positions;
        std::vector<bool> observations;
        for(;;){
            const auto index=observations.size();
            auto key=mask_key(state.v);
            const auto prior=positions.find(key);
            if(prior!=positions.end()){
                Guide guide;
                guide.prefix=prior->second;guide.period=index-guide.prefix;
                guide.initial.assign(observations.begin(),observations.begin()+static_cast<std::ptrdiff_t>(guide.prefix));
                guide.cycle.assign(observations.begin()+static_cast<std::ptrdiff_t>(guide.prefix),observations.end());
                for(auto t=guide.prefix;t<index;++t)if(observations[t])guide.residues.push_back(t%guide.period);
                return guide;
            }
            if(index==limit)return std::nullopt;
            positions.emplace(std::move(key),index);
            const auto& rows=word.rows();
            for(std::size_t at=0;at<reader.cut;++at)boolean_row(state,rows[reader.pcs[at]]);
            observations.push_back(tstbit(state.v,variable));
            for(auto at=reader.cut;at<reader.pcs.size();++at)boolean_row(state,rows[reader.pcs[at]]);
            mpz_and(state.v,state.v,reader.live.v);
        }
    }
    std::optional<Guide> projected_observation(const Word& word,std::size_t variable,
            std::size_t cut,const Z& mask){
        if(word.width<observation_min_width)return std::nullopt;
        const ObservationKey key{word.id,variable,cut};
        if(projected_observers){
            const auto& readers=projected_observers->readers;
            const auto known=readers.find(key);
            if(known!=readers.end())return read_observation(word,known->second,mask.v,variable);
        }
        auto reader=compile_observation(word,variable,cut);
        if(!reader)return std::nullopt;
        auto guide=read_observation(word,*reader,mask.v,variable);
        const auto bytes=reader->pcs.capacity()*sizeof(std::size_t)+mpz_size(reader->live.v)*sizeof(mp_limb_t);
        if(guide&&bytes<=ProjectedObservers::byte_limit){
            if(!projected_observers)projected_observers=std::make_unique<ProjectedObservers>();
            auto& store=*projected_observers;
            if(store.readers.size()<128&&bytes<=ProjectedObservers::byte_limit-store.row_bytes){
                store.readers.emplace(key,std::move(*reader));store.row_bytes+=bytes;
            }
        }
        return guide;
    }
    template<class Observe>
    Guide full_observation(Engine& engine,const Word& word,const Z& mask,Observe observe){
        auto& h=handle(engine.prepare_word(word.id));
        auto& support=graph(h);
        const auto& start=populate(h,mask);
        Guide guide;
        guide.prefix=start.distance;guide.period=start.cycle->states.size();
        const auto* state=&mask;
        guide.initial.reserve(guide.prefix);guide.cycle.reserve(guide.period);
        for(std::size_t t=0;t<guide.prefix;++t){
            guide.initial.push_back(observe(*state));
            state=&support.nodes.at(mask_key(state->v)).successor;
        }
        auto phase=start.phase;
        for(std::size_t t=0;t<guide.period;++t){
            const auto yes=observe(start.cycle->states[phase]);
            guide.cycle.push_back(yes);
            if(yes)guide.residues.push_back((guide.prefix+t)%guide.period);
            if(++phase==guide.period)phase=0;
        }
        return guide;
    }
    static Guide constant_guide(bool positive){Guide out;out.cycle.push_back(positive);if(positive)out.residues.push_back(0);return out;}
    static Guide advance_guide(const Guide& source,const Z& offset){Guide out;out.period=source.period;auto prefix=size_number(source.prefix);if(mpz_cmp(offset.v,prefix.v)<0){auto at=size_value(offset);out.prefix=source.prefix-at;out.initial.assign(source.initial.begin()+at,source.initial.end());out.cycle=source.cycle;}else{Z delta;mpz_sub(delta.v,offset.v,prefix.v);auto at=size_remainder(delta.v,source.period);for(std::size_t i=0;i<source.period;++i)out.cycle.push_back(source.cycle[(at+i)%source.period]);}for(std::size_t i=0;i<out.period;++i)if(out.cycle[i])out.residues.push_back((out.prefix+i)%out.period);return out;}
    Guide finite_observation_leaf(Engine& engine,EventPlan& p,std::size_t cut,
            std::size_t variable,const Z& mask){
        const auto global=p.inverse[variable];
        if(global==pending||p.background->owner(global).part==pending)
            return constant_guide(tstbit(mask.v,variable));
        const auto owner=p.background->owner(global);
        const auto& part=p.background->parts[owner.part];
        const auto& cuts=p.cuts[owner.part];
        const auto local_cut=static_cast<std::size_t>(std::lower_bound(cuts.begin(),cuts.end(),cut)-cuts.begin());
        Z local;
        for(std::size_t i=0;i<part.map.size();++i)if(tstbit(mask.v,p.map[part.map[i]]))setbit(local.v,i);
        if(auto guide=projected_observation(*part.word,owner.local,local_cut,local))return std::move(*guide);
        Pullback pullback;
        return full_observation(engine,*part.word,local,[&](const Z& state){return observation(p,cut,variable,state,pullback);});
    }
    Guide finite_observation(Engine& engine,EventPlan& p,std::size_t cut,std::size_t variable,const Z& mask){Guide out;auto current=mask;Z elapsed;for(;;){auto link=finite_link(engine,p,current);if(!link||!zero(link->delay)){Guide::Phase phase;phase.start=elapsed;phase.leaf=std::make_shared<Guide>(finite_observation_leaf(engine,p,cut,variable,current));if(link){phase.bounded=true;phase.length=link->delay;}out.phases.push_back(std::move(phase));}if(!link)break;auto state=background_mask(engine,p,current,link->delay.v);for(std::size_t pc=0;pc<cut;++pc)boolean_row(state,p.word->rows()[pc]);Guide::Phase critical;mpz_add(critical.start.v,elapsed.v,link->delay.v);critical.length=Z(1ul);critical.bounded=true;critical.leaf=std::make_shared<Guide>(constant_guide(tstbit(state.v,variable)));out.phases.push_back(std::move(critical));mpz_add(elapsed.v,elapsed.v,link->delay.v);mpz_add_ui(elapsed.v,elapsed.v,1);current=link->next;}return out;}

    static bool combine_congruence(const Z& a,const Z& m,std::size_t residue,std::size_t period,Z& result,Z& modulus){Z n=size_number(period),b=size_number(residue),g,diff,m1,n1,k,inv;mpz_gcd(g.v,m.v,n.v);mpz_sub(diff.v,b.v,a.v);if(!mpz_divisible_p(diff.v,g.v))return false;mpz_divexact(m1.v,m.v,g.v);mpz_divexact(n1.v,n.v,g.v);mpz_divexact(diff.v,diff.v,g.v);if(!one(n1)){mpz_invert(inv.v,m1.v,n1.v);mpz_mul(k.v,diff.v,inv.v);mpz_fdiv_r(k.v,k.v,n1.v);}mpz_mul(modulus.v,m.v,n1.v);mpz_mul(result.v,m.v,k.v);mpz_add(result.v,result.v,a.v);mpz_fdiv_r(result.v,result.v,modulus.v);return true;}
    static Z lower_bound(const Z& residue,const Z& modulus,const Z& floor){if(mpz_cmp(residue.v,floor.v)>=0)return residue;Z gap,q,result;mpz_sub(gap.v,floor.v,residue.v);mpz_cdiv_q(q.v,gap.v,modulus.v);mpz_mul(result.v,q.v,modulus.v);mpz_add(result.v,result.v,residue.v);return result;}
    static bool intersection(const std::vector<Guide>& guides,Z& answer,const Z* upper=nullptr){bool piecewise=false;for(const auto& guide:guides)if(!guide.phases.empty())piecewise=true;if(piecewise){Z start;std::vector<std::size_t> indices(guides.size(),0);for(;;){std::vector<Guide> leaves;Z end;bool bounded=false;if(upper){end=*upper;bounded=true;}for(std::size_t i=0;i<guides.size();++i){const auto& guide=guides[i];if(guide.phases.empty()){leaves.push_back(advance_guide(guide,start));continue;}auto& index=indices[i];while(index+1<guide.phases.size()&&mpz_cmp(guide.phases[index+1].start.v,start.v)<=0)++index;const auto& phase=guide.phases[index];Z offset;mpz_sub(offset.v,start.v,phase.start.v);leaves.push_back(advance_guide(*phase.leaf,offset));if(phase.bounded){Z stop;mpz_add(stop.v,phase.start.v,phase.length.v);if(!bounded||mpz_cmp(stop.v,end.v)<0){end=std::move(stop);bounded=true;}}}Z span;if(bounded){mpz_sub(span.v,end.v,start.v);if(mpz_sgn(span.v)<=0)return false;}Z delay;if(intersection(leaves,delay,bounded?&span:nullptr)){mpz_add(answer.v,start.v,delay.v);return true;}if(!bounded||(upper&&mpz_cmp(end.v,upper->v)>=0))return false;start=std::move(end);}}std::size_t transient=0;for(const auto& g:guides)transient=std::max(transient,g.prefix);for(std::size_t t=0;t<transient;++t){bool yes=true;for(const auto& g:guides)if(!g.allows(t)){yes=false;break;}if(yes){answer=size_number(t);return !upper||mpz_cmp(answer.v,upper->v)<0;}}
        std::vector<const Guide*> constraints;for(const auto& g:guides){if(g.residues.empty())return false;if(g.residues.size()!=g.period)constraints.push_back(&g);}std::sort(constraints.begin(),constraints.end(),[](const Guide* a,const Guide* b){return a->residues.size()<b->residues.size();});const auto start=size_number(transient);auto floor=start;for(const auto* g:constraints){auto at=transient%g->period,distance=g->period;for(auto r:g->residues)distance=std::min(distance,r>=at?r-at:g->period-(at-r));auto candidate=start;auto amount=size_number(distance);mpz_add(candidate.v,candidate.v,amount.v);if(mpz_cmp(candidate.v,floor.v)>0)floor=std::move(candidate);}if(upper&&mpz_cmp(floor.v,upper->v)>=0)return false;bool all=true;for(const auto* g:constraints){auto phase=size_remainder(floor.v,g->period),shift=g->prefix%g->period;auto index=phase>=shift?phase-shift:g->period-(shift-phase);if(!g->cycle[index])all=false;}if(all){answer=std::move(floor);return true;}bool found=false;
        std::function<void(std::size_t,const Z&,const Z&)> search=[&](std::size_t index,const Z& residue,const Z& modulus){if(found&&!mpz_cmp(answer.v,floor.v))return;auto candidate=lower_bound(residue,modulus,floor);if((upper&&mpz_cmp(candidate.v,upper->v)>=0)||(found&&mpz_cmp(candidate.v,answer.v)>=0))return;if(index==constraints.size()){answer=std::move(candidate);found=true;return;}const auto& g=*constraints[index];for(auto r:g.residues){Z next,period;if(combine_congruence(residue,modulus,r,g.period,next,period))search(index+1,next,period);}};search(0,Z(),Z(1ul));return found;
    }
    static std::size_t scan_event_pass(EventPlan& p,Z& shadow){std::size_t first=pending;pass_rows(*p.word,shadow,[&](std::size_t pc,const pid_row& row){for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i)if(!tstbit(shadow.v,row.variable[role][i]))return 0;if(marker(p,pc)){first=pc;return 2;}boolean_row(shadow,row);return 1;});return first;}
    EventAnswer search_event(Engine& engine,EventPlan& p,const Z& mask){
        ++counters.event_searches;
        EventAnswer best;
        auto shadow=mask;
        auto immediate=scan_event_pass(p,shadow);
        if(immediate!=pending){best.kind=1;best.pc=immediate;return best;}
        if(blocked_markers(p,mask))return best;
        for(std::size_t pc=0;pc<p.word->rows().size();++pc){
            const auto& row=p.word->rows()[pc];
            if(!marker(p,pc))continue;
            bool possible=true;
            std::map<std::size_t,std::vector<std::size_t>> groups;
            for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i){
                const auto variable=static_cast<std::size_t>(row.variable[role][i]);
                const auto global=p.inverse[variable];
                const bool positive=tstbit(mask.v,variable);
                if(global==pending||p.background->owner(global).part==pending){
                    if(!positive)possible=false;
                }else if(!positive||tstbit(p.background_sources.v,variable))
                    groups[p.background->owner(global).part].push_back(variable);
            }
            if(!possible)continue;
            std::vector<Guide> guides;
            for(const auto& group:groups){
                const auto& part=p.background->parts[group.first];
                const auto& cuts=p.cuts[group.first];
                const auto cut=static_cast<std::size_t>(std::lower_bound(cuts.begin(),cuts.end(),pc)-cuts.begin());
                Z local;
                for(std::size_t i=0;i<part.map.size();++i)if(tstbit(mask.v,p.map[part.map[i]]))setbit(local.v,i);
                if(auto finite_plan=finite(*part.word)){
                    for(auto variable:group.second){
                        const auto coordinate=p.background->owner(p.inverse[variable]).local;
                        guides.push_back(finite_observation(engine,*finite_plan,cut,coordinate,local));
                    }
                    continue;
                }
                // Read each small quotient separately. Combining masks before
                // building their calendars would restore the product period.
                std::array<std::size_t,4> fallback;
                std::size_t count=0;
                for(auto variable:group.second){
                    const auto coordinate=p.background->owner(p.inverse[variable]).local;
                    if(auto guide=projected_observation(*part.word,coordinate,cut,local))
                        guides.push_back(std::move(*guide));
                    else fallback[count++]=variable;
                }
                if(count){
                    std::array<Pullback,4> pullbacks;
                    guides.push_back(full_observation(engine,*part.word,local,[&](const Z& state){
                        bool yes=true;
                        for(std::size_t i=0;i<count;++i)
                            if(!observation(p,pc,fallback[i],state,pullbacks[i]))yes=false;
                        return yes;
                    }));
                }
            }
            Z delay;
            if(intersection(guides,delay,best.kind?&best.value:nullptr)){
                best.kind=1;best.value=std::move(delay);best.pc=pc;
                if(one(best.value))break;
            }
        }
        return best;
    }
    static bool blocked_markers(const EventPlan& p,const Z& mask){for(std::size_t pc=0;pc<p.word->rows().size();++pc)if(marker(p,pc)){const auto& row=p.word->rows()[pc];bool possible=true;for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i){auto v=row.variable[role][i];auto at=p.inverse[v];if((at==pending||p.background->owner(at).part==pending)&&!tstbit(mask.v,v))possible=false;}if(possible)return false;}return true;}
    template<class Following>
    void note_pass_after(EventPlan& p,const Z& before,std::size_t pc,Following following){
        auto key=mask_key(before.v);
        const auto old=p.answers.find(key);
        if(old!=p.answers.end()&&old->second.kind!=2)return;
        EventAnswer answer;
        if(pc!=pending){answer.kind=1;answer.pc=pc;}
        else{
            const auto& after=following();
            if(mpz_cmp(before.v,after.v)&&!blocked_markers(p,before)){
                answer.kind=2;answer.value=after;
            }
        }
        if(console){
            if(old!=p.answers.end()&&old->second.kind==answer.kind&&old->second.pc==answer.pc&&
               mpz_cmp(old->second.value.v,answer.value.v)==0)return;
            const auto old_bytes=old==p.answers.end()?0:console_integer(old->second.value);
            const auto new_bytes=console_integer(answer.value);
            if(old==p.answers.end())console->increase(console_entry(p.answers)+key.size());
            if(new_bytes>=old_bytes)console->increase(new_bytes-old_bytes);
            else console->decrease(old_bytes-new_bytes);
        }
        auto changed=old;
        if(old==p.answers.end())changed=p.answers.emplace(std::move(key),std::move(answer)).first;
        else old->second=std::move(answer);
        if(console)console->record([&]{console->events[&p].emplace(&changed->first);});
    }
    void note_pass(EventPlan& p,const Z& before,const Z& after,std::size_t pc){
        note_pass_after(p,before,pc,[&]() -> const Z& {return after;});
    }
    EventAnswer first_event(Engine& engine,EventPlan& p,const Z& start,mpz_srcptr horizon=nullptr){
        auto key=mask_key(start.v);
        auto old=p.answers.find(key);
        if(old!=p.answers.end()&&old->second.kind!=2){
            ++counters.event_cache_hits;
            return old->second;
        }
        // References survive rehash. Follow the existing records rather than
        // allocating another copy of each mask and looking it up again.
        std::vector<EventAnswer*> chain;
        std::optional<std::unordered_set<EventAnswer*>> seen;
        auto mask=start;
        EventAnswer result;
        for(;;){
            if(old==p.answers.end()){
                if(horizon&&compare_size(horizon,chain.size()+1)==0){
                    ++counters.event_searches;
                    auto shadow=mask;
                    const auto pc=scan_event_pass(p,shadow);
                    note_pass(p,mask,shadow,pc);
                    result=p.answers.at(key);
                    if(result.kind==2)return result;
                }else{
                    result=search_event(engine,p,mask);
                    p.answers.emplace(std::move(key),result);
                    specialized_changed(*p.word);
                }
                break;
            }
            ++counters.event_cache_hits;
            auto* hit=&old->second;
            if(hit->kind!=2){result=*hit;break;}
            if(chain.size()==8)seen.emplace(chain.begin(),chain.end());
            const bool repeated=seen?!seen->insert(hit).second:
                std::find(chain.begin(),chain.end(),hit)!=chain.end();
            if(repeated)break;
            chain.push_back(hit);
            mask=hit->value;
            key=mask_key(mask.v);
            old=p.answers.find(key);
            if(horizon&&compare_size(horizon,chain.size())<=0&&
               (old==p.answers.end()||old->second.kind==2)){
                result.kind=2;
                return result;
            }
        }
        if(!chain.empty())specialized_changed(*p.word);
        for(auto it=chain.rbegin();it!=chain.rend();++it){
            if(result.kind==1)mpz_add_ui(result.value.v,result.value.v,1);
            **it=result;
        }
        return result;
    }
    bool query_event(Engine& engine,EventPlan& p,mpz_srcptr mask,Z& delay,
            std::size_t& pc,mpz_srcptr horizon){
        auto found=p.answers.find(mask_key(mask));
        EventAnswer searched;
        const EventAnswer* answer;
        if(found!=p.answers.end()&&found->second.kind!=2){
            ++counters.event_cache_hits;answer=&found->second;
        }else{
            searched=first_event(engine,p,copy(mask),horizon);answer=&searched;
        }
        if(answer->kind!=1||(horizon&&mpz_cmp(answer->value.v,horizon)>=0))return false;
        delay=answer->value;pc=answer->pc;
        return true;
    }
    Z background_mask(Engine& engine,EventPlan& p,const Z& mask,mpz_srcptr t){if(!p.background||!mpz_sgn(t))return mask;Z compact;for(std::size_t i=0;i<p.map.size();++i)if(tstbit(mask.v,p.map[i]))setbit(compact.v,i);auto next=engine.mask_after_analyzed(p.background->id,compact.v,t);auto out=mask;for(std::size_t i=0;i<p.map.size();++i){if(tstbit(next.v,i))setbit(out.v,p.map[i]);else clearbit(out.v,p.map[i]);}return out;}
    Vector background_apply(Engine& engine,EventPlan& p,Vector x,mpz_srcptr t){
        if(!p.background||!mpz_sgn(t))return x;
        bool active=false;
        for(auto bit=mpz_scan1(p.background_sources.v,0);bit!=std::numeric_limits<mp_bitcnt_t>::max();
                bit=mpz_scan1(p.background_sources.v,bit+1)){
            if(!zero(x[static_cast<std::size_t>(bit)])){active=true;break;}
        }
        if(!active)return x;
        Vector compact;compact.reserve(p.map.size());
        for(auto i:p.map)compact.push_back(std::move(x[i]));
        auto result=engine.apply_analyzed(p.background->id,compact,t);
        for(std::size_t i=0;i<p.map.size();++i)x[p.map[i]]=std::move(result[i]);
        return x;
    }
    Matrix background_power(Engine& engine,EventPlan& p,const Z& mask,mpz_srcptr t){Matrix out=identity(p.word->width);if(!p.background||!mpz_sgn(t))return out;for(const auto& part:p.background->parts){Z local;for(std::size_t i=0;i<part.map.size();++i)if(tstbit(mask.v,p.map[part.map[i]]))setbit(local.v,i);auto block=engine.power_for(engine.prepare_word(part.word->id),local.v,t);for(auto row:part.word->owned){auto global=p.map[part.map[row]];for(std::size_t col=0;col<out.n;++col)mpz_set_ui(out.a[global*out.n+col].v,0);for(std::size_t col=0;col<block.n;++col)out.a[global*out.n+p.map[part.map[col]]]=block.a[row*block.n+col];}}return out;}
    FiniteLink* finite_link(Engine& engine,EventPlan& p,const Z& mask){auto key=mask_key(mask.v);auto old=p.f->links.find(key);if(old!=p.f->links.end())return &old->second;auto hit=first_event(engine,p,mask);if(hit.kind!=1)return nullptr;FiniteLink link;link.delay=hit.value;auto before=background_mask(engine,p,mask,hit.value.v),state=before;std::map<std::size_t,std::size_t> supplied;std::size_t first=pending;pass_rows(*p.word,state,[&](std::size_t pc,const pid_row& row){if(!tstbit(state.v,row.variable[0][0]))return 0;for(unsigned i=0;i<row.size[1];++i)if(!tstbit(state.v,row.variable[1][i]))return 0;if(p.f->markers[pc]){if(first==pending)first=pc;for(unsigned i=0;i<row.size[2];++i){auto v=row.variable[2][i];if(p.f->supply_finite[v])supplied[v]=pc;}}boolean_row(state,row);return 1;});if(first==pending)throw std::logic_error("finite event has no positive transfer");note_pass(p,before,state,first);link.next=std::move(state);for(auto item:supplied)link.supplies.push_back(item);auto& saved=p.f->links.emplace(std::move(key),std::move(link)).first->second;specialized_changed(*p.word);return &saved;}
    std::shared_ptr<Core> finite_pass_matrix(Engine& engine,EventPlan& p,const Z& mask){if(p.word->guard)return guard_matrix(*p.word->guard,mask.v);return intern(engine.matrix_for(engine.prepare_word(p.word->id),mask.v));}
    void finite_prefixes(Engine& engine,EventPlan& p,const std::vector<std::string>& path,const Z& terminal){if(path.empty())return;FinitePrefix suffix;auto cached=p.f->prefixes.find(mask_key(terminal.v));if(cached!=p.f->prefixes.end())suffix=cached->second;else{suffix.terminal=terminal;suffix.matrix=intern(identity(p.word->width));}for(auto at=path.rbegin();at!=path.rend();++at){auto present=p.f->prefixes.find(*at);if(present!=p.f->prefixes.end()){suffix=present->second;continue;}const auto& link=p.f->links.at(*at);auto start=mask_value(*at);auto at_event=background_mask(engine,p,start,link.delay.v);auto before=intern(background_power(engine,p,start,link.delay.v));auto step=product(finite_pass_matrix(engine,p,at_event),before);FinitePrefix prefix;mpz_add(prefix.steps.v,suffix.steps.v,link.delay.v);mpz_add_ui(prefix.steps.v,prefix.steps.v,1);prefix.terminal=suffix.terminal;prefix.matrix=product(suffix.matrix,step);suffix=prefix;p.f->prefixes.emplace(*at,std::move(prefix));specialized_changed(*p.word);}}
    std::shared_ptr<GatherGraph> gather_graph(const std::vector<std::size_t>& pred){std::string key(reinterpret_cast<const char*>(pred.data()),pred.size()*sizeof(std::size_t));auto cached=gathers.find(key);if(cached!=gathers.end())return cached->second;auto graph=std::make_shared<GatherGraph>();graph->pred=pred;std::vector<bool> incoming(pred.size(),false),seen(pred.size(),false);for(auto v:pred)if(v!=pending){if(v>=pred.size()||incoming[v])throw std::invalid_argument("gather predecessor is not injective");incoming[v]=true;}auto append=[&](std::size_t start,bool cycle){graph->starts.push_back(graph->order.size());graph->cyclic.push_back(cycle);auto v=start;while(v!=pending&&!seen[v]){seen[v]=true;graph->order.push_back(v);v=pred[v];}if(cycle&&v!=start)throw std::invalid_argument("invalid gather cycle");};for(std::size_t i=0;i<pred.size();++i)if(!incoming[i])append(i,false);for(std::size_t i=0;i<pred.size();++i)if(!seen[i])append(i,true);graph->starts.push_back(graph->order.size());gathers.emplace(std::move(key),graph);return graph;}
    const std::string& reachable_key(Core& c,mpz_srcptr mask){
        const bool new_cache=!c.projection;
        auto& reaches=c.projection_cache().reaches;
        if(console&&new_cache)console->increase(sizeof(ProjectionCache));
        auto key=mask_key(mask);
        const auto cached=reaches.find(key);
        if(cached!=reaches.end())return cached->second;
        Z seen=copy(mask),frontier=seen,next,overlap;
        while(!zero(frontier)){
            mpz_set_ui(next.v,0);
            for(auto bit=mpz_scan1(frontier.v,0);bit!=std::numeric_limits<mp_bitcnt_t>::max();bit=mpz_scan1(frontier.v,bit+1))
                mpz_ior(next.v,next.v,c.columns[static_cast<std::size_t>(bit)].v);
            mpz_and(overlap.v,next.v,seen.v);
            mpz_xor(next.v,next.v,overlap.v);
            mpz_ior(seen.v,seen.v,next.v);
            frontier=std::move(next);
        }
        const auto& entry=*reaches.emplace(std::move(key),mask_key(seen.v)).first;
        if(console){
            console->increase(console_entry(reaches)+entry.first.size()+entry.second.size());
            console->record([&]{console->reaches.emplace_back(&c,&entry.first);});
        }
        return entry.second;
    }
    Z reachable(Core& c,const Z& mask){return mask_value(reachable_key(c,mask.v));}
    std::shared_ptr<Fusion> fusion(Engine& engine,EventPlan& p,const Z& mask){auto key=mask_key(mask.v);auto cached=p.f->fusions.find(key);if(cached!=p.f->fusions.end())return cached->second;auto result=std::make_shared<Fusion>();std::vector<std::size_t> pred(p.word->width);for(std::size_t i=0;i<pred.size();++i)pred[i]=tstbit(mask.v,i)?i:pending;auto reject=[&](){p.f->fusions.emplace(key,nullptr);specialized_changed(*p.word);return std::shared_ptr<Fusion>();};if(p.background)for(std::size_t pi=0;pi<p.background->parts.size();++pi){const auto& part=p.background->parts[pi];auto id=engine.prepare_word(part.word->id);auto& h=handle(id);FusionBlock block;block.part=pi;for(std::size_t i=0;i<h.active.size();++i)if(tstbit(mask.v,p.map[part.map[h.active[i]]]))setbit(block.mask.v,i);if(h.guard){auto leaf=guard_leaf(*h.guard,block.mask.v);if(!guard_invariant(*h.guard,leaf))return reject();block.matrix=guard_matrix(*h.guard,block.mask.v).get();}else block.matrix=h.core.get();auto reached=reachable(*block.matrix,block.mask);for(std::size_t i=0;i<block.matrix->matrix.n;++i)if(tstbit(reached.v,i))block.active.push_back(i);std::vector<std::size_t> inverse(part.word->width,pending);for(std::size_t i=0;i<h.active.size();++i)inverse[h.active[i]]=i;profile(block.matrix->matrix);for(auto owned:part.word->owned){auto output=p.map[part.map[owned]],row=inverse[owned];pred[output]=pending;if(row==pending)continue;for(auto at=block.matrix->matrix.offsets[row];at<block.matrix->matrix.offsets[row+1];++at){auto col=block.matrix->matrix.columns[at];if(!tstbit(reached.v,col))continue;if(pred[output]!=pending||!one(block.matrix->matrix.a[row*block.matrix->matrix.n+col]))return reject();pred[output]=p.map[part.map[h.active[col]]];}}result->blocks.push_back(std::move(block));}std::vector<bool> used(pred.size(),false);for(auto v:pred)if(v!=pending){if(used[v])return reject();used[v]=true;}result->graph=gather_graph(pred);p.f->fusions.emplace(std::move(key),result);specialized_changed(*p.word);return result;}
    void validate_fusion(EventPlan& p,const Z& mask,const Fusion& fusion){auto expected=p.background?p.background->parts.size():0;if(fusion.blocks.size()!=expected)throw std::invalid_argument("fusion background block count differs");std::vector<std::size_t> pred(p.word->width);for(std::size_t i=0;i<pred.size();++i)pred[i]=tstbit(mask.v,i)?i:pending;for(std::size_t pi=0;pi<expected;++pi){const auto& block=fusion.blocks[pi];const auto& part=p.background->parts[pi];if(block.part!=pi||part.word->prepared_id==pending)throw std::invalid_argument("fusion background preparation is missing");const auto& h=handle(part.word->prepared_id);Z input;for(std::size_t i=0;i<h.active.size();++i)if(tstbit(mask.v,p.map[part.map[h.active[i]]]))setbit(input.v,i);if(mpz_cmp(input.v,block.mask.v))throw std::invalid_argument("fusion block mask differs from phase");if(h.guard){auto selected=h.guard->resolved.find(mask_key(block.mask.v));if(selected==h.guard->resolved.end())throw std::invalid_argument("fusion guarded leaf is missing");const auto& leaf=h.guard->states[selected->second];if(leaf.certificate!=1||!leaf.matrix||leaf.matrix.get()!=block.matrix)throw std::invalid_argument("fusion guard is not certified invariant");}else if(h.core.get()!=block.matrix)throw std::invalid_argument("fusion uniform matrix differs");auto seen=block.mask,frontier=block.mask;Z next,tmp;while(!zero(frontier)){mpz_set_ui(next.v,0);for(auto bit=mpz_scan1(frontier.v,0);bit!=std::numeric_limits<mp_bitcnt_t>::max();bit=mpz_scan1(frontier.v,bit+1))mpz_ior(next.v,next.v,block.matrix->columns[static_cast<std::size_t>(bit)].v);mpz_and(tmp.v,next.v,seen.v);mpz_xor(next.v,next.v,tmp.v);mpz_ior(seen.v,seen.v,next.v);frontier=next;}std::vector<std::size_t> active;for(std::size_t i=0;i<block.matrix->matrix.n;++i)if(tstbit(seen.v,i))active.push_back(i);if(active!=block.active)throw std::invalid_argument("fusion reachable coordinates differ");std::vector<std::size_t> inverse(part.word->width,pending);for(std::size_t i=0;i<h.active.size();++i)inverse[h.active[i]]=i;for(auto owned:part.word->owned){auto output=p.map[part.map[owned]],row=inverse[owned];pred[output]=pending;if(row==pending)continue;for(auto col:active){const auto& coefficient=block.matrix->matrix.a[row*block.matrix->matrix.n+col];if(zero(coefficient))continue;if(pred[output]!=pending||!one(coefficient))throw std::invalid_argument("fusion block is not a unit gather");pred[output]=p.map[part.map[h.active[col]]];}}}if(pred!=fusion.graph->pred)throw std::invalid_argument("fusion predecessor differs from background");}
    static void sparse_dot_row(const Matrix& matrix,std::size_t row,const Vector& values,Z& out){auto first=matrix.offsets[row],last=matrix.offsets[row+1];if(last==first+1){auto col=matrix.columns[first];const auto& coefficient=matrix.a[row*matrix.n+col];if(one(coefficient)){mpz_set(out.v,values[col].v);return;}}for(auto at=first;at<last;++at){auto col=matrix.columns[at];add_product(out,matrix.a[row*matrix.n+col],values[col]);}}
    static Vector apply_fusion(const Matrix* prefix,const Vector& values,const GatherGraph& graph,mpz_srcptr steps){
        if(prefix)profile(*prefix);
        Vector out(values.size());
        for(std::size_t block=0;block<graph.cyclic.size();++block){
            const auto start=graph.starts[block],length=graph.starts[block+1]-start;
            if(!length)continue;
            const bool cyclic=graph.cyclic[block];
            std::size_t shift=0;
            if(cyclic){
                if(length>1)shift=size_remainder(steps,length);
            }else{
                if(compare_size(steps,length)>=0)continue;
                shift=size_value(copy(steps));
            }
            const auto* order=graph.order.data()+start;
            auto gather=[&](std::size_t target,std::size_t source){
                if(prefix)sparse_dot_row(*prefix,source,values,out[target]);
                else mpz_set(out[target].v,values[source].v);
            };
            const auto split=length-shift;
            for(std::size_t i=0;i<split;++i)gather(order[i],order[shift+i]);
            if(cyclic)for(std::size_t i=0;i<shift;++i)gather(order[split+i],order[i]);
        }
        return out;
    }
    Vector apply_finite(Engine& engine,EventPlan& p,const Vector& values,mpz_srcptr t,const Z& input_mask){if(mpz_cmp_ui(t,1)>0){auto key=mask_key(input_mask.v);auto cached=p.f->prefixes.find(key);if(cached!=p.f->prefixes.end()&&mpz_cmp(t,cached->second.steps.v)>=0){Z remaining=copy(t);mpz_sub(remaining.v,remaining.v,cached->second.steps.v);if(!zero(remaining)){auto tail=fusion(engine,p,cached->second.terminal);if(tail)return apply_fusion(&cached->second.matrix->matrix,values,*tail->graph,remaining.v);}auto out=mv(cached->second.matrix->matrix,values);return background_apply(engine,p,std::move(out),remaining.v);}auto hit=p.answers.find(key);if(hit!=p.answers.end()&&hit->second.kind==0){auto tail=fusion(engine,p,input_mask);if(tail)return apply_fusion(nullptr,values,*tail->graph,t);return background_apply(engine,p,values,t);}}auto out=values;auto remaining=copy(t);auto current=input_mask;if(one(remaining)){auto shadow=current;std::size_t first=pending;pass_rows(*p.word,shadow,[&](std::size_t pc,const pid_row& row){if(!tstbit(shadow.v,row.variable[0][0]))return 0;for(unsigned i=0;i<row.size[1];++i)if(!tstbit(shadow.v,row.variable[1][i]))return 0;if(p.f->markers[pc]&&first==pending)first=pc;boolean_row(shadow,row);return 1;});numeric_pass(*p.word,out,nullptr,&current);note_pass(p,current,shadow,first);return out;}std::vector<std::string> path;while(!zero(remaining)){auto cached=p.f->prefixes.find(mask_key(current.v));if(cached!=p.f->prefixes.end()&&mpz_cmp(remaining.v,cached->second.steps.v)>=0){finite_prefixes(engine,p,path,current);mpz_sub(remaining.v,remaining.v,cached->second.steps.v);if(!zero(remaining)){auto tail=fusion(engine,p,cached->second.terminal);if(tail)return apply_fusion(&cached->second.matrix->matrix,out,*tail->graph,remaining.v);}out=mv(cached->second.matrix->matrix,out);return background_apply(engine,p,std::move(out),remaining.v);}auto hit=first_event(engine,p,current,remaining.v);if(hit.kind!=1||mpz_cmp(hit.value.v,remaining.v)>=0){auto known=p.answers.find(mask_key(current.v));if(known!=p.answers.end()&&known->second.kind==0)finite_prefixes(engine,p,path,current);auto tail=fusion(engine,p,current);if(tail)return apply_fusion(nullptr,out,*tail->graph,remaining.v);return background_apply(engine,p,std::move(out),remaining.v);}auto key=mask_key(current.v);auto link=finite_link(engine,p,current);path.push_back(key);out=background_apply(engine,p,std::move(out),hit.value.v);numeric_pass(*p.word,out);current=link->next;mpz_sub(remaining.v,remaining.v,hit.value.v);mpz_sub_ui(remaining.v,remaining.v,1);}return out;}
    Z mask_finite(Engine& engine,EventPlan& p,const Z& mask,mpz_srcptr t){auto current=mask,remaining=copy(t);while(!zero(remaining)){auto cached=p.f->prefixes.find(mask_key(current.v));if(cached!=p.f->prefixes.end()&&mpz_cmp(remaining.v,cached->second.steps.v)>=0){mpz_sub(remaining.v,remaining.v,cached->second.steps.v);return background_mask(engine,p,cached->second.terminal,remaining.v);}auto hit=first_event(engine,p,current,remaining.v);if(hit.kind!=1||mpz_cmp(hit.value.v,remaining.v)>=0)return background_mask(engine,p,current,remaining.v);auto link=finite_link(engine,p,current);current=link->next;mpz_sub(remaining.v,remaining.v,hit.value.v);mpz_sub_ui(remaining.v,remaining.v,1);}return current;}
    Matrix power_finite(Engine& engine,EventPlan& p,const Z& mask,mpz_srcptr t){auto current=mask,remaining=copy(t);auto result=intern(identity(p.word->width));std::vector<std::string> path;while(!zero(remaining)){auto cached=p.f->prefixes.find(mask_key(current.v));if(cached!=p.f->prefixes.end()&&mpz_cmp(remaining.v,cached->second.steps.v)>=0){finite_prefixes(engine,p,path,current);result=product(cached->second.matrix,result);mpz_sub(remaining.v,remaining.v,cached->second.steps.v);return product(intern(background_power(engine,p,cached->second.terminal,remaining.v)),result)->matrix;}auto hit=first_event(engine,p,current,remaining.v);if(hit.kind!=1||mpz_cmp(hit.value.v,remaining.v)>=0){auto known=p.answers.find(mask_key(current.v));if(known!=p.answers.end()&&known->second.kind==0)finite_prefixes(engine,p,path,current);return product(intern(background_power(engine,p,current,remaining.v)),result)->matrix;}path.push_back(mask_key(current.v));auto link=finite_link(engine,p,current);auto at_event=background_mask(engine,p,current,hit.value.v);result=product(finite_pass_matrix(engine,p,at_event),product(intern(background_power(engine,p,current,hit.value.v)),result));current=link->next;mpz_sub(remaining.v,remaining.v,hit.value.v);mpz_sub_ui(remaining.v,remaining.v,1);}return result->matrix;}
    bool compute_zero_finite(Engine& engine,EventPlan& p,const Z& mask,std::size_t variable,Z& answer){if(!tstbit(mask.v,variable)){answer=Z();return true;}if(!tstbit(p.consumed.v,variable))return false;auto current=mask;Z elapsed;for(;;){Z one_step(1ul);auto probe=first_event(engine,p,current,one_step.v);if(probe.kind==1&&zero(probe.value)){auto link=finite_link(engine,p,current);current=link->next;mpz_add_ui(elapsed.v,elapsed.v,1);if(!tstbit(current.v,variable)){answer=elapsed;return true;}continue;}auto known=p.answers.find(mask_key(current.v));if(known!=p.answers.end()&&known->second.kind==2&&!tstbit(known->second.value.v,variable)){mpz_add_ui(answer.v,elapsed.v,1);return true;}auto bg=p.inverse[variable];Z compact,tau;for(std::size_t i=0;i<p.map.size();++i)if(tstbit(current.v,p.map[i]))setbit(compact.v,i);bool finite=bg!=pending&&engine.first_zero_analyzed_exact(p.background->id,compact.v,bg,tau);auto hit=first_event(engine,p,current,finite?tau.v:nullptr);if(hit.kind!=1||(finite&&mpz_cmp(hit.value.v,tau.v)>=0)){if(!finite)return false;mpz_add(answer.v,elapsed.v,tau.v);return true;}auto link=finite_link(engine,p,current);current=link->next;mpz_add(elapsed.v,elapsed.v,hit.value.v);mpz_add_ui(elapsed.v,elapsed.v,1);if(!tstbit(current.v,variable)){answer=elapsed;return true;}}}
    bool zero_finite(Engine& engine,EventPlan& p,const Z& mask,std::size_t variable,Z& answer){if(!tstbit(mask.v,variable)){answer=Z();return true;}if(!tstbit(p.consumed.v,variable))return false;auto key=mask_key(mask.v);auto cached=p.f->zeros.find(key);if(cached!=p.f->zeros.end()){auto known=cached->second.find(variable);if(known!=cached->second.end()){if(known->second.finite)answer=known->second.step;return known->second.finite;}}ZeroAnswer result;result.finite=compute_zero_finite(engine,p,mask,variable,result.step);if(result.finite)answer=result.step;bool finite=result.finite;p.f->zeros[std::move(key)][variable]=std::move(result);specialized_changed(*p.word);return finite;}
    Supply last_supply(Engine& engine,EventPlan& p,const Z& mask,std::size_t variable){if(!p.f->supply_finite[variable])throw std::invalid_argument("variable has an uncertified supplier");auto current=mask;std::vector<std::string> path;Supply suffix;for(;;){auto key=mask_key(current.v);auto cached=p.f->supplies.find(key);if(cached!=p.f->supplies.end()){auto found=cached->second.find(variable);if(found!=cached->second.end()){suffix=found->second;break;}}auto link=finite_link(engine,p,current);if(!link){p.f->supplies[key][variable]=suffix;specialized_changed(*p.word);break;}path.push_back(std::move(key));current=link->next;}for(auto it=path.rbegin();it!=path.rend();++it){const auto& link=p.f->links.at(*it);if(suffix.pc!=pending){mpz_add(suffix.pass.v,suffix.pass.v,link.delay.v);mpz_add_ui(suffix.pass.v,suffix.pass.v,1);}else for(auto item:link.supplies)if(item.first==variable){suffix.pass=link.delay;mpz_add_ui(suffix.pass.v,suffix.pass.v,1);suffix.pc=item.second;break;}p.f->supplies[*it][variable]=suffix;specialized_changed(*p.word);}return suffix;}
    static bool numeric_row(const pid_row& row,Vector& x){
        auto a=row.variable[0][0],least=a;
        if(zero(x[a]))return false;
        if(row.size[0]==2){
            const auto b=row.variable[0][1];
            if(zero(x[b]))return false;
            if(mpz_cmp(x[b].v,x[a].v)<0)least=b;
        }
        for(unsigned i=0;i<row.size[1];++i)if(zero(x[row.variable[1][i]]))return false;
        if(row.size[0]==2){
            const auto other=least==a?row.variable[0][1]:a;
            mpz_sub(x[other].v,x[other].v,x[least].v);
        }
        const auto nt=row.size[2];
        if(nt&&zero(x[row.variable[2][0]])){
            if(nt==2)numeric_limit::add(x[row.variable[2][1]].v,x[row.variable[2][1]].v,x[least].v);
            mpz_swap(x[row.variable[2][0]].v,x[least].v);
        }else if(nt==2&&zero(x[row.variable[2][1]])){
            numeric_limit::add(x[row.variable[2][0]].v,x[row.variable[2][0]].v,x[least].v);
            mpz_swap(x[row.variable[2][1]].v,x[least].v);
        }else{
            for(unsigned i=0;i<nt;++i)numeric_limit::add(x[row.variable[2][i]].v,x[row.variable[2][i]].v,x[least].v);
            mpz_set_ui(x[least].v,0);
        }
        return true;
    }
    template<bool track_change=false> static bool numeric_pass(const Word& w,Vector& x,
            std::size_t* first=nullptr,const Z* input_mask=nullptr){
        bool changed=false;
        auto visit=[&](std::size_t pc,const pid_row& row){
            if(!numeric_row(row,x))return 0;
            if constexpr(track_change)changed=true;
            if(first&&*first==pending&&row.size[0]==2)*first=pc;
            return 1;
        };
        if(w.reduction()){
            const auto& rows=w.reduction()->body;
            for(std::size_t pc=0;pc<rows.size();++pc)visit(pc,rows[pc]);
        }else if(!w.event_plan||w.rows().size()<64){
            const auto& rows=w.rows();
            for(std::size_t pc=0;pc<rows.size();++pc)visit(pc,rows[pc]);
        }else if(input_mask)pass_rows(w,*input_mask,visit);
        else{
            auto mask=values_mask(x);
            pass_rows(w,mask,visit);
        }
        return changed;
    }
    bool cold_d0_pass(const Word& word)const{
        // Pay a literal pass only while a relatively expensive uniform matrix
        // has no reuse. A checkpointing session learns its first support on
        // the initial query so the next identical query leaves no new facts.
        return !word.guard&&!word.short_pass_used&&word.prepared_id==pending&&word.width>=8&&
               !(console&&console->persist&&!console->recovery);
    }
    static Vector run_cold_d0_pass(Word& word,const Vector& values){
        auto result=values;
        numeric_pass(word,result);
        word.short_pass_used=true;
        return result;
    }

    void remember_child_body(std::string key,const Recipe& recipe){
        constexpr std::size_t max_bytes=4u<<20;
        if(key.capacity()>max_bytes-child_body_bytes)return;
        const auto cost=key.capacity()+sizeof(decltype(child_body_ids)::value_type)+2*sizeof(void*);
        if(cost>max_bytes-child_body_bytes)return;
        const auto buckets=console&&!child_body_ids.empty()?child_body_ids.bucket_count():0;
        const auto inserted=child_body_ids.emplace(std::move(key),recipe.id);
        if(!inserted.second)return;
        child_body_bytes+=cost;
        if(console)console->increase(console_entry(child_body_ids)+inserted.first->first.size()+
                                     (child_body_ids.bucket_count()-buckets)*sizeof(void*));
    }

    ChildPlan cook_child(Word& word,std::size_t start,std::size_t end){
        if(word.packed_chain&&start==0&&end==word.event_count()&&word.calls>packed_chain_depth){
            const auto& compact=static_cast<const ChainWord&>(word);
            const auto offset=compact.chain->offsets[compact.layer+1]-compact.chain->offsets[compact.layer];
            const auto width=word.width-offset;
            Part part;
            part.word=word_chain(width,compact.chain,compact.layer+1);
            part.map.resize(width);
            std::iota(part.map.begin(),part.map.end(),std::size_t{0});
            std::vector<Part> parts;
            parts.push_back(std::move(part));
            std::vector<std::size_t> map(width);
            std::iota(map.begin(),map.end(),static_cast<std::size_t>(offset));
            return {intern_recipe(width,std::move(parts)),std::move(map)};
        }
        const auto count=end-start-2;
        const bool possible_view=!word.packed_chain&&count>=view_min_events&&
                                 word.event_at(start+1).kind==1;
        std::vector<Event> events;
        std::vector<std::size_t> map,local(word.width,pending);
        if(!possible_view)events.reserve(count);
        std::string key;
        std::vector<std::size_t> writes;
        std::size_t depth=0,calls=0,deltas=0;
        bool single=possible_view;
        const auto normalize=[&](auto consume){
            for(auto at=start+1;at<end-1;++at){
                auto event=word.event_at(at);
                if(event.kind!=2)normalize_row(event.row,local,map);
                consume(at,event);
            }
        };
        if(possible_view){
            normalize([&](std::size_t at,const Event& event){
                key_event(key,event);
                if(event.kind==2){
                    if(--depth==0&&at+2!=end)single=false;
                }else{
                    if(event.kind==1){++depth;++calls;}
                    else if(event.row.size[0]==2)++deltas;
                    for(unsigned role:{0,2})for(unsigned i=0;i<event.row.size[role];++i)
                        writes.push_back(event.row.variable[role][i]);
                }
            });
        }else{
            normalize([&](std::size_t,const Event& event){events.push_back(event);});
        }
        std::string body_key;
        key_uint(body_key,map.size());
        if(possible_view)body_key+=key;
        else for(const auto& event:events)key_event(body_key,event);
        if(const auto known=child_body_ids.find(body_key);known!=child_body_ids.end()){
            ++counters.child_body_hits;
            return {recipes.at(known->second),std::move(map)};
        }
        if(single)if(auto view=child_event_view(word,start+1,count,map)){
            // Existing packed chains must retain their compact key, even when
            // a guarded outer call happens to expose one as its direct body.
            bool private_chain=2*calls+1==count;
            for(std::size_t pc=0;pc<calls&&private_chain;++pc)
                private_chain=!word.event_at(start+1+pc).row.size[1];
            if(!private_chain){
                std::string word_key(1,'E');
                word_key+=body_key;
                Part part;
                part.map.resize(map.size());
                std::iota(part.map.begin(),part.map.end(),std::size_t{0});
                if(const auto known=word_ids.find(word_key);known!=word_ids.end()){
                    ++counters.word_hits;
                    part.word=words[known->second];
                }else{
                    auto child=std::make_shared<Word>();
                    child->id=words.size();
                    child->width=map.size();
                    child->family=Family::pending_call;
                    child->calls=calls;
                    child->deltas=deltas;
                    child->call_spans.emplace_back(0,count);
                    std::vector<bool> written(map.size(),false);
                    for(auto variable:writes)written[variable]=true;
                    for(std::size_t i=0;i<map.size();++i)
                        (written[i]?child->owned:child->parameters).push_back(i);
                    const auto bytes=word_key.size();
                    attach_event_view(word,*child,std::move(view));
                    word_ids.emplace(std::move(word_key),child->id);
                    words.push_back(child);
                    console_word(*child,bytes);
                    part.word=std::move(child);
                }
                std::vector<Part> parts;
                parts.push_back(std::move(part));
                auto body=intern_recipe(map.size(),std::move(parts));
                remember_child_body(std::move(body_key),*body);
                return {std::move(body),std::move(map)};
            }
        }
        if(possible_view){
            std::fill(local.begin(),local.end(),pending);
            map.clear();
            events.reserve(count);
            normalize([&](std::size_t,const Event& event){events.push_back(event);});
        }
        auto body=decompose_events(map.size(),std::move(events),true);
        remember_child_body(std::move(body_key),*body);
        return {std::move(body),std::move(map)};
    }

    const ChildPlan& child_link(Word& word,std::size_t index){
        if(index>=word.call_spans.size())throw std::out_of_range("unknown direct call");
        auto* origin=hierarchy_call_origin;
        while(origin&&origin->reduced.word.get()!=&word)origin=origin->previous;
        const auto found=word.children.find(index);
        if(found!=word.children.end()){
            if(origin&&!origin->original.children.count(origin->indices[index]))
                child_link(origin->original,origin->indices[index]);
            ++counters.child_hits;
            return found->second;
        }
        ChildPlan body;
        if(origin){
            // A retained call keeps its original canonical link. Only the
            // mapping into this execution piece changes.
            const auto& canonical=child_link(origin->original,origin->indices[index]);
            body.recipe=canonical.recipe;
            body.map.reserve(canonical.map.size());
            for(auto coordinate:canonical.map){
                const auto at=std::find(origin->reduced.map.begin(),origin->reduced.map.end(),coordinate);
                if(at==origin->reduced.map.end())throw std::logic_error("reduced call lost a child coordinate");
                body.map.push_back(static_cast<std::size_t>(at-origin->reduced.map.begin()));
            }
        }else{
            const auto span=word.call_spans[index];
            body=cook_child(word,span.first,span.second);
            ++counters.child_analyses;
        }
        const auto& child=word.children.emplace(index,std::move(body)).first->second;
        if(console){
            console->increase(console_entry(word.children)+console_vector(child.map));
            console->record([&]{console->children[&word].push_back(index);});
        }
        return child;
    }

    ChildPlan nested_child(Word& root,const HierarchyPlan& plan,std::size_t target){
        auto outer=std::upper_bound(root.call_spans.begin(),root.call_spans.end(),target,
            [](std::size_t pc,const auto& span){return pc<span.first;});
        if(outer==root.call_spans.begin())return {};
        --outer;
        auto at=outer->first;
        auto index=static_cast<std::size_t>(outer-root.call_spans.begin());
        auto* word=&root;
        std::vector<std::size_t> mapping;
        while(target<plan.next[at]){
            const auto& link=child_link(*word,index);
            std::vector<std::size_t> body_map;
            body_map.reserve(link.map.size());
            for(auto v:link.map)body_map.push_back(mapping.empty()?v:mapping[v]);
            if(at==target)return {link.recipe,std::move(body_map)};

            auto next=at+1;
            while(next<target&&plan.next[next]<=target)next=plan.next[next];
            if(next>target||root.events[next].kind!=1)return {};
            const auto& recipe=*link.recipe;
            const auto owner=[&](std::size_t pc){
                const auto timer=root.events[pc].row.variable[0][0];
                const auto position=std::find(body_map.begin(),body_map.end(),timer);
                return position==body_map.end()?pending:recipe.owner(position-body_map.begin()).part;
            };
            const auto part=owner(next);
            if(part==pending)return {};
            index=0;
            for(auto pc=at+1;pc<next;pc=plan.next[pc])
                if(root.events[pc].kind==1&&owner(pc)==part)++index;
            const auto& component=recipe.parts[part];
            word=component.word.get();
            if(index>=word->call_spans.size())return {};
            mapping.clear();
            mapping.reserve(component.map.size());
            for(auto v:component.map)mapping.push_back(body_map[v]);
            at=next;
        }
        return {};
    }

    static HierarchyPlan& hierarchy_plan(Word& word,ConsoleCache* console=nullptr){
        if(word.hierarchy)return *word.hierarchy;
        const auto prior_events=console?console_vector(word.events):0;
        word.ensure_events();
        auto plan=std::make_unique<HierarchyPlan>();
        const auto count=word.events.size();
        plan->next.resize(count);
        std::vector<std::size_t> calls;
        for(auto pc=count;pc-->0;){
            const auto kind=word.events[pc].kind;
            if(!kind){
                const auto following=pc+1;
                plan->next[pc]=following<count&&!word.events[following].kind?plan->next[following]:following;
            }else if(kind==2)calls.push_back(pc+1);
            else{
                plan->next[pc]=calls.back();
                calls.pop_back();
            }
        }
        if(console){
            plan->console_bytes=sizeof(HierarchyPlan)+console_vector(plan->next);
            console->increase(plan->console_bytes+console_vector(word.events)-prior_events);
        }
        word.hierarchy=std::move(plan);
        return *word.hierarchy;
    }

    // An active call blocks itself on return. To run again, a different
    // call must produce its timer or guard between its two visits.
    static std::size_t hierarchy_settles(const Word& word){
        const auto count=word.call_spans.size();
        std::size_t cursor=0;
        for(const auto& span:word.call_spans){
            if(span.first!=cursor)return 0;
            cursor=span.second;
        }
        if(cursor!=word.events.size())return 0;
        if(count==1)return 1;
        std::vector<std::vector<std::size_t>> readers(word.width),edges(count);
        std::vector<std::size_t> indegree(count,0),last_source(count,pending);
        for(std::size_t i=0;i<count;++i){
            const auto& header=word.events[word.call_spans[i].first].row;
            readers[header.variable[0][0]].push_back(i);
            if(header.size[1])readers[header.variable[1][0]].push_back(i);
        }
        constexpr std::size_t edge_limit=65536;
        std::size_t edge_count=0;
        for(std::size_t i=0;i<count;++i){
            const auto& span=word.call_spans[i];
            for(auto pc=span.first;pc<span.second;++pc){
                const auto& row=word.events[pc].row;
                for(unsigned k=0;k<row.size[2];++k)for(auto target:readers[row.variable[2][k]]){
                    if(i==target||last_source[target]==i)continue;
                    if(++edge_count>edge_limit)return 0;
                    last_source[target]=i;
                    edges[i].push_back(target);
                    ++indegree[target];
                }
            }
        }
        std::vector<std::size_t> queue,latest(count,1);
        for(std::size_t i=0;i<count;++i)if(!indegree[i])queue.push_back(i);
        for(std::size_t at=0;at<queue.size();++at){
            const auto from=queue[at];
            for(auto to:edges[from]){
                latest[to]=std::max(latest[to],latest[from]+(from>to));
                if(!--indegree[to])queue.push_back(to);
            }
        }
        return queue.size()==count?*std::max_element(latest.begin(),latest.end()):0;
    }

    static Vector gather_part(const Part& part,const Vector& values){
        Vector input;
        input.reserve(part.map.size());
        for(auto v:part.map)input.push_back(values[v]);
        return input;
    }

    static Vector gather_child(const ChildPlan& child,const Vector& values){
        Vector input;
        input.reserve(child.map.size());
        for(auto v:child.map)input.push_back(values[v]);
        return input;
    }

    static void scatter_child(const ChildPlan& child,Vector& values,Vector output){
        for(const auto& part:child.recipe->parts)for(auto local:part.word->owned){
            const auto coordinate=part.map[local];
            values[child.map[coordinate]]=std::move(output[coordinate]);
        }
    }

    ChildPlan prepare_hierarchy_rows(std::size_t width,const std::vector<pid_row>& rows){
        std::vector<std::size_t> local(width,pending),map;
        std::vector<Event> events;
        events.reserve(rows.size());
        for(auto row:rows){
            normalize_row(row,local,map);
            events.push_back({0,row});
        }
        auto recipe=decompose_events(map.size(),std::move(events));
        return {std::move(recipe),std::move(map)};
    }

    const LoweredHierarchy* lowered_hierarchy(Word& word,HierarchyPlan& plan,const Vector& state){
        using namespace hierarchy_lower;
        if(!plan.lowering_checked){
            plan.lowering_checked=true;
            if(word.packed_chain||word.width>max_width||word.events.size()>max_input)return nullptr;
            auto proofs=inspect(word.events);
            if(std::none_of(proofs.calls.begin(),proofs.calls.end(),[](const Contract& proof){
                return proof.passes||proof.quota!=no_variable;
            }))return nullptr;
            plan.lowering=std::make_unique<HierarchyLowering>(HierarchyLowering{std::move(proofs),{}});
            if(console)console->hierarchy_changed(plan);
        }
        if(!plan.lowering)return nullptr;
        auto& lowered=*plan.lowering;
        std::uint64_t key=0;
        for(std::size_t i=0;i<lowered.proofs.quotas.size();++i){
            const auto& quota=lowered.proofs.quotas[i];
            const auto& timer=state[quota.timer];
            if(mpz_cmp_ui(timer.v,max_passes)>0)continue;
            if(quota.counter!=no_variable&&mpz_cmp_ui(state[quota.counter].v,max_passes-mpz_get_ui(timer.v))>0)
                continue;
            key|=std::uint64_t{1}<<i;
        }
        auto known=lowered.variants.find(key);
        if(known==lowered.variants.end()&&lowered.variants.size()>=4){
            key=0;
            known=lowered.variants.find(key);
        }
        if(known==lowered.variants.end()){
            auto syntax=build(word.events,word.width,lowered.proofs,key);
            LoweredHierarchy variant;
            if(!syntax.events.empty()){
                std::vector<std::size_t> local(syntax.width,pending),map;
                for(auto& event:syntax.events)if(event.kind!=2)normalize_row(event.row,local,map);
                for(auto unit:syntax.units)variant.units.push_back(local[unit]);
                auto recipe=decompose_events(map.size(),std::move(syntax.events));
                variant.child={std::move(recipe),std::move(map)};
            }
            known=lowered.variants.emplace(key,std::move(variant)).first;
            if(console)console->hierarchy_changed(plan);
        }
        return known->second.child.recipe?&known->second:nullptr;
    }

    std::optional<ExactEvaluation> run_lowered_hierarchy(Engine& engine,Word& word,HierarchyPlan& plan,
                const Vector& state,mpz_srcptr horizon,std::size_t stop,bool dates,bool* never){
        if(word.packed_chain||word.width>hierarchy_lower::max_width||word.events.size()>hierarchy_lower::max_input)
            return std::nullopt;
        const auto possible=[&](const auto& span){
            const auto& header=word.events[span.first].row;
            const auto supplied=[&](std::size_t v){
                return !zero(state[v])||hierarchy_external_producer(word,plan,v,span.first,0,word.events.size());
            };
            return supplied(header.variable[0][0])&&(!header.size[1]||supplied(header.variable[1][0]));
        };
        if(std::none_of(word.call_spans.begin(),word.call_spans.end(),possible))return std::nullopt;
        const auto* lowered=lowered_hierarchy(word,plan,state);
        if(!lowered)return std::nullopt;
        const auto& child=lowered->child;
        const auto position=std::find(child.map.begin(),child.map.end(),stop);
        Vector input;
        input.reserve(child.map.size());
        for(auto v:child.map)if(v<word.width)input.push_back(state[v]);else input.emplace_back();
        for(auto unit:lowered->units)mpz_set_ui(input[unit].v,1);

        ExactEvaluation result;
        result.steps=copy(horizon);
        const auto scatter=[&](Vector output){
            result.values=state;
            for(const auto& part:child.recipe->parts)for(auto coordinate:part.word->owned){
                const auto v=part.map[coordinate],target=child.map[v];
                if(target<word.width)result.values[target]=std::move(output[v]);
            }
        };
        if(position!=child.map.end()){
            const auto variable=static_cast<std::size_t>(position-child.map.begin());
            const auto owner=child.recipe->owner(variable);
            if(!dates&&(child.recipe->has_calls||(owner.part!=pending&&
                       !child.recipe->parts[owner.part].word->supported()))){
                auto evaluated=engine.evaluate_analyzed(child.recipe->id,input,horizon,variable);
                result.steps=std::move(evaluated.steps);
                if(evaluated.terminated){
                    result.first_zero=std::move(evaluated.first_zero);
                    result.has_first_zero=result.terminated=true;
                }
                scatter(std::move(evaluated.values));
                return result;
            }
            const auto date=engine.first_zero_known_until_from_state(child.recipe->id,input,horizon,variable);
            if(date.status==BoundedStatus::found){
                result.steps=result.first_zero=date.steps;
                result.has_first_zero=result.terminated=true;
            }else if(never&&date.status==BoundedStatus::never)*never=true;
        }else if(never&&stop!=pending)*never=true;
        if(!dates)scatter(engine.apply_analyzed(child.recipe->id,input,result.steps.v));
        return result;
    }

    bool hierarchy_span(Engine& engine,const Word& word,HierarchyPlan& plan,
                        std::size_t begin,std::size_t end,Vector& state){
        // The direct kernel wins for short spans. A long D0 span over a small
        // set of coordinates can instead reuse its one-pass operator.
        if(end-begin>=1024){
            auto entry=plan.spans.try_emplace(std::make_pair(begin,end));
            if(entry.second&&console)console->hierarchy_changed(plan);
            auto& span=entry.first->second;
            auto& prepared=span.body;
            if(!entry.second&&!span.checked){
                span.checked=true;
                std::set<std::size_t> touched;
                std::vector<pid_row> rows;
                for(auto pc=begin;pc<end;++pc){
                    const auto& row=word.events[pc].row;
                    if(row.size[0]!=1)break;
                    for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)
                        touched.insert(row.variable[role][i]);
                    if(touched.size()>16||touched.size()*8>end-begin)break;
                    rows.push_back(row);
                }
                if(rows.size()==end-begin){
                    prepared=prepare_hierarchy_rows(word.width,rows);
                    if(console)console->hierarchy_changed(plan);
                }
            }
            if(prepared.recipe){
                const auto input=gather_child(prepared,state);
                auto output=engine.apply_analyzed(prepared.recipe->id,input,Z(1ul).v);
                if(std::equal(input.begin(),input.end(),output.begin(),
                              [](const Z& a,const Z& b){return mpz_cmp(a.v,b.v)==0;}))return false;
                scatter_child(prepared,state,std::move(output));
                return true;
            }
        }
        bool acted=false;
        for(auto pc=begin;pc<end;++pc)acted|=numeric_row(word.events[pc].row,state);
        return acted;
    }

    bool hierarchy_consumes(const Word& word,HierarchyPlan& plan,
                                   std::size_t begin,std::size_t end,std::size_t variable){
        if(plan.consumers.empty()){
            plan.consumers.resize(word.width);
            for(std::size_t pc=0;pc<word.events.size();++pc){
                const auto& event=word.events[pc];
                if(event.kind==2)continue;
                for(unsigned i=0;i<event.row.size[0];++i)
                    plan.consumers[event.row.variable[0][i]].push_back(pc);
            }
            if(console)console->hierarchy_changed(plan);
        }
        const auto& sites=plan.consumers[variable];
        const auto first=std::lower_bound(sites.begin(),sites.end(),begin);
        return first!=sites.end()&&*first<end;
    }

    static bool hierarchy_root_blocked(const Part& part,const Vector& values){
        const auto& word=*part.word;
        const auto count=word.event_count();
        std::size_t call=0;
        for(std::size_t pc=0;pc<count;){
            const auto event=word.event_at(pc);
            const auto& row=event.row;
            bool enabled=!zero(values[part.map[row.variable[0][0]]]);
            for(unsigned j=0;j<row.size[1]&&enabled;++j)
                enabled=!zero(values[part.map[row.variable[1][j]]]);
            if(enabled)return false;
            pc=event.kind==1?word.call_spans[call++].second:pc+1;
        }
        // Every operation in the root is blocked, so none can enable a later one.
        return true;
    }

    static bool hierarchy_d0_consumes(const Word& word,std::size_t variable){
        if(word.hierarchy&&!word.hierarchy->consumers.empty())
            return !word.hierarchy->consumers[variable].empty();
        for(std::size_t pc=0,count=word.event_count();pc<count;++pc){
            const auto event=word.event_at(pc);
            if(event.kind!=2&&event.row.variable[0][0]==variable)return true;
        }
        return false;
    }

    std::optional<BoundedZero> hierarchy_support_date(const Word& word,const Vector& values,
            std::size_t stop,mpz_srcptr horizon,const std::vector<std::size_t>* map=nullptr){
        namespace support=hierarchy_support_stop;
        const auto count=word.event_count();
        if(word.deltas||word.width>support::max_width||count>support::max_events)return std::nullopt;
        support::Probe probe;
        support::Mask initial=0;
        for(std::size_t i=0;i<word.width;++i)
            initial|=support::Mask(!zero(values[map?(*map)[i]:i]))<<i;
        const auto limit=horizon&&mpz_cmp_ui(horizon,support::max_passes)<0?
            static_cast<unsigned>(mpz_get_ui(horizon)):support::max_passes;
        std::vector<support::Edge>* orbit=nullptr;
        unsigned free=support::max_edges;
        if(hierarchy_support_orbits){
            const auto found=hierarchy_support_orbits->find(word.id);
            if(found!=hierarchy_support_orbits->end()){
                orbit=&found->second;
                free-=static_cast<unsigned>(orbit->size());
            }else if(hierarchy_support_orbits->size()>=support::max_orbits)free=0;
        }
        support::Learned learned;
        const auto result=probe.date(count,initial,support::bit(stop),limit,
            [&](auto pc){return word.event_at(pc);},orbit,learned,free);
        // Every stored transition represents a complete, unambiguous pass.
        // Reusing it still spends the proof work that its replay would cost.
        if(result.status!=support::Status::declined&&learned.size){
            if(!orbit){
                if(!hierarchy_support_orbits){
                    hierarchy_support_orbits=std::make_unique<SupportOrbits>();
                    if(console)console->increase(sizeof(SupportOrbits));
                }
                orbit=&hierarchy_support_orbits->try_emplace(word.id).first->second;
                if(console)console->increase(sizeof(SupportOrbits::value_type)+3*sizeof(void*));
            }
            const auto bytes=console_vector(*orbit);
            orbit->reserve(orbit->size()+learned.size);
            orbit->insert(orbit->end(),learned.entries.begin(),learned.entries.begin()+learned.size);
            if(console)console->increase(console_vector(*orbit)-bytes);
        }
        if(result.status==support::Status::found)
            return BoundedZero{BoundedStatus::found,Z(static_cast<unsigned long>(result.elapsed))};
        if(result.status==support::Status::never)return BoundedZero{BoundedStatus::never,{}};
        return std::nullopt;
    }

    std::optional<BoundedZero> hierarchy_mass_zero(const Part& part,const Vector& input,std::size_t stop){
        auto& word=*part.word;
        if(word.width>64||word.event_count()>256)return std::nullopt;
        auto& plan=hierarchy_plan(word,console.get());
        if(!plan.mass_checked){
            auto projection=hierarchy_accel::project(word.width,word.events,0,word.events.size());
            if(hierarchy_accel::nonincreasing_mass(word.width,word.events,projection)){
                auto retained=std::make_unique<hierarchy_accel::Projection>();
                retained->readers=std::move(projection.readers);
                retained->guards=std::move(projection.guards);
                plan.mass_projection=std::move(retained);
                if(console)console->hierarchy_changed(plan);
            }
            plan.mass_checked=true;
        }
        if(!plan.mass_projection)return std::nullopt;
        return hierarchy_accel::bounded_mass_zero(word.events,plan.next,*plan.mass_projection,input,part.map,stop);
    }

    std::vector<unsigned char> hierarchy_activation(const Word& word,HierarchyPlan& plan,
                                                           const Vector& values){
        const auto count=word.events.size();
        bool blocked=false;
        for(const auto& e:word.events)if(e.kind==1&&(zero(values[e.row.variable[0][0]])||
            (e.row.size[1]&&zero(values[e.row.variable[1][0]])))){blocked=true;break;}
        if(!blocked)return {};
        if(plan.activation_readers.empty()){
            plan.activation_readers.resize(word.width);
            for(std::size_t pc=0;pc<count;++pc){
                const auto& event=word.events[pc];
                if(event.kind==2)continue;
                for(unsigned role=0;role<2;++role)for(unsigned i=0;i<event.row.size[role];++i)
                    plan.activation_readers[event.row.variable[role][i]].push_back(pc);
            }
            if(console)console->hierarchy_changed(plan);
        }
        std::vector<bool> positive;
        positive.reserve(values.size());
        for(const auto& x:values)positive.push_back(!zero(x));
        std::vector<unsigned char> missing(count,0);
        std::vector<std::size_t> queue;
        std::size_t depth=0;
        for(std::size_t pc=0;pc<count;++pc){
            const auto& event=word.events[pc];
            if(event.kind==2){--depth;continue;}
            auto& left=missing[pc];
            left=depth!=0;
            for(unsigned role=0;role<2;++role)for(unsigned i=0;i<event.row.size[role];++i)
                left+=!positive[event.row.variable[role][i]];
            if(!left)queue.push_back(pc);
            if(event.kind==1)++depth;
        }
        // Ignoring all consumption can add activations. Still blocked at the
        // fixed point means that no real pass can activate the call first.
        for(std::size_t at=0;at<queue.size();++at){
            const auto pc=queue[at];
            const auto& event=word.events[pc];
            for(unsigned i=0;i<event.row.size[2];++i){
                const auto v=event.row.variable[2][i];
                if(positive[v])continue;
                positive[v]=true;
                for(auto reader:plan.activation_readers[v])if(!--missing[reader])queue.push_back(reader);
            }
            if(event.kind==1)for(auto child=pc+1;child<plan.next[pc]-1;){
                if(!--missing[child])queue.push_back(child);
                child=word.events[child].kind?plan.next[child]:child+1;
            }
        }
        return missing;
    }

    std::optional<ExactEvaluation> hierarchy_summary(Engine& engine,Word& word,HierarchyPlan& hierarchy,HierarchyFramePlan& plan,
                std::size_t begin,std::size_t end,const Vector& values,mpz_srcptr steps,std::size_t stop,bool dates){
        if(!plan.acceleration){
            plan.acceleration=hierarchy_accel::recognize_range(word.events,begin,end,true);
            if(console)console->hierarchy_changed(hierarchy);
        }
        const auto prepare=[&](const std::vector<pid_row>& rows,std::size_t repeats=1)->const ChildPlan&{
            if(repeats!=1){
                if(!plan.repeated_accelerator_body){
                    std::vector<pid_row> expanded;
                    expanded.reserve(rows.size()*repeats);
                    for(std::size_t i=0;i<repeats;++i)expanded.insert(expanded.end(),rows.begin(),rows.end());
                    plan.repeated_accelerator_body=std::make_unique<ChildPlan>(prepare_hierarchy_rows(word.width,expanded));
                    if(console)console->hierarchy_changed(hierarchy);
                }
                return *plan.repeated_accelerator_body;
            }
            if(!plan.accelerator_body.recipe){
                plan.accelerator_body=prepare_hierarchy_rows(word.width,rows);
                if(console)console->hierarchy_changed(hierarchy);
            }
            return plan.accelerator_body;
        };
        const auto apply=[&](const auto& rows,const Vector& input,mpz_srcptr t,std::size_t repeats=1){
            const auto& child=prepare(rows,repeats);
            auto local=engine.apply_analyzed(child.recipe->id,gather_child(child,input),t);
            auto output=input;
            scatter_child(child,output,std::move(local));
            return output;
        };
        const auto first=[&](const auto& rows,const Vector& input,mpz_srcptr t,std::size_t v,bool phase_only=false,
                             std::size_t repeats=1)
                ->std::optional<BoundedZero>{
            const auto& child=prepare(rows,repeats);
            const auto it=std::find(child.map.begin(),child.map.end(),v);
            if(it==child.map.end())return BoundedZero{zero(input[v])?BoundedStatus::found:BoundedStatus::never,{}};
            const auto index=static_cast<std::size_t>(it-child.map.begin());
            const auto owner=child.recipe->owner(index);
            if(owner.part==pending)
                return BoundedZero{zero(input[v])?BoundedStatus::found:BoundedStatus::never,{}};
            if(phase_only){
                const auto& part=child.recipe->parts[owner.part];
                if(mpz_cmp_ui(t,64)<0||part.word->width>64||part.word->rows().size()>256)return std::nullopt;
                const auto local=gather_child(child,input);
                auto probe=l0_dynamic::advance(part.word->rows(),gather_part(part,local),t,owner.local,true);
                ++counters.dynamic_queries;
                counters.dynamic_jumps+=probe.jumps;
                if(!probe.complete)return std::nullopt;
                if(probe.jumps||probe.polynomial||probe.permanent||probe.cycles)++counters.dynamic_proofs;
                const auto status=probe.status==l0_dynamic::Status::found?BoundedStatus::found:
                    probe.status==l0_dynamic::Status::never?BoundedStatus::never:BoundedStatus::up_to;
                return BoundedZero{status,std::move(probe.steps)};
            }
            return child_guard_date(engine,*child.recipe,input,t,index,&child.map);
        };
        const auto support=[&](const auto& rows,const Vector& input,std::size_t v)
                ->std::optional<hierarchy_accel::Support>{
            const auto& child=prepare(rows);
            const auto it=std::find(child.map.begin(),child.map.end(),v);
            if(it==child.map.end())return hierarchy_accel::Support{0,{zero(input[v])}};
            const auto owner=child.recipe->owner(static_cast<std::size_t>(it-child.map.begin()));
            if(owner.part==pending)return hierarchy_accel::Support{0,{zero(input[v])}};
            const auto& part=child.recipe->parts[owner.part];
            if(part.word->deltas)return std::nullopt;
            Z mask;
            for(std::size_t i=0;i<part.map.size();++i)if(!zero(input[child.map[part.map[i]]]))setbit(mask.v,i);
            const auto route=engine.trajectory(engine.prepare_word(part.word->id),mask.v);
            hierarchy_accel::Support result{route.prefix,{}};
            result.zero.reserve(route.states.size());
            for(const auto& state:route.states)result.zero.push_back(!tstbit(state.v,owner.local));
            return result;
        };
        return hierarchy_accel::run(*plan.acceleration,values,steps,
            stop==pending?std::nullopt:std::optional<std::size_t>(stop),dates,apply,first,support);
    }

    std::shared_ptr<HierarchyPieces> cook_hierarchy_pieces(const Word& word,const HierarchyPlan& plan,
                                  const std::vector<std::size_t>& omit={}){
        const auto end=word.events.size();
        struct Atom {std::size_t begin,end,call;};
        std::vector<Atom> atoms;
        std::size_t direct=0,removed=0;
        for(std::size_t pc=0;pc<end;){
            const auto call=word.events[pc].kind?direct++:pending;
            const auto next=call!=pending?plan.next[pc]:pc+1;
            if(call!=pending&&removed<omit.size()&&call==omit[removed])++removed;
            else atoms.push_back({pc,next,call});
            pc=next;
        }
        if(atoms.size()<2)return {};
        std::vector<unsigned char> flags(word.width,0);
        std::vector<std::size_t> writer(word.width,pending);
        const auto visit=[&](std::size_t atom,const auto& action){
            for(auto pc=atoms[atom].begin;pc<atoms[atom].end;++pc){
                const auto& event=word.events[pc];
                if(event.kind==2)continue;
                for(unsigned role=0;role<3;++role)for(unsigned i=0;i<event.row.size[role];++i)
                    action(event.row.variable[role][i],role);
            }
        };
        for(std::size_t i=0;i<atoms.size();++i)visit(i,[&](std::size_t v,unsigned role){
            flags[v]|=role==0?3:role==1?1:2;
            if(role==2){
                if(writer[v]!=pending&&writer[v]!=i)flags[v]|=4;
                writer[v]=i;
            }
        });
        if(omit.empty()&&std::find(flags.begin(),flags.end(),6)==flags.end())return {};

        std::vector<std::size_t> parent(atoms.size()), first(word.width,pending);
        std::iota(parent.begin(),parent.end(),0);
        const auto find=[&](std::size_t i){
            while(i!=parent[i]){parent[i]=parent[parent[i]];i=parent[i];}
            return i;
        };
        for(std::size_t i=0;i<atoms.size();++i)visit(i,[&](std::size_t v,unsigned){
            if((flags[v]&3)!=3)return;
            if(first[v]==pending)first[v]=i;
            else parent[find(i)]=find(first[v]);
        });
        std::map<std::size_t,std::vector<std::size_t>> groups;
        for(std::size_t i=0;i<atoms.size();++i)groups[find(i)].push_back(i);
        if(groups.size()<2)return {};

        auto result=std::make_shared<HierarchyPieces>();
        result->owners.resize(word.width);
        for(auto flag:flags)result->additive.push_back((flag&3)==2);
        std::vector<std::size_t> local(word.width,pending);
        for(const auto& group:groups){
            Part part;
            std::vector<Event> program;
            std::vector<std::size_t> indices;
            for(auto i:group.second){
                const auto& atom=atoms[i];
                if(!omit.empty()&&atom.call!=pending)indices.push_back(atom.call);
                for(auto pc=atom.begin;pc<atom.end;++pc){
                    auto event=word.events[pc];
                    if(event.kind!=2)normalize_row(event.row,local,part.map);
                    program.push_back(event);
                }
            }
            part.word=word_events(part.map.size(),std::move(program));
            for(auto v:part.map)local[v]=pending;
            for(auto i:part.word->owned)if(!result->additive[part.map[i]])
                result->owners[part.map[i]]={result->parts.size(),i};
            result->parts.push_back(std::move(part));
            if(!omit.empty())result->original_calls.push_back(std::move(indices));
        }
        return result;
    }

    const HierarchyPieces* hierarchy_pieces(const Word& word,HierarchyPlan& plan){
        if(plan.pieces_checked)return plan.pieces.get();
        plan.pieces_checked=true;
        plan.pieces=cook_hierarchy_pieces(word,plan);
        if(console&&plan.pieces)console->hierarchy_changed(plan);
        return plan.pieces.get();
    }

    bool hierarchy_prune_candidate(const Word& word,const Vector& values,mpz_srcptr horizon)const{
        if(hierarchy_reduction_depth>=4||word.call_spans.size()<2||
           word.events.size()>hierarchy_lower::max_input||mpz_cmp_ui(horizon,16)<0)return false;
        return std::any_of(word.call_spans.begin(),word.call_spans.end(),[&](const auto& span){
            const auto& row=word.events[span.first].row;
            return zero(values[row.variable[0][0]])||(row.size[1]&&zero(values[row.variable[1][0]]));
        });
    }

    const HierarchyPieces* pruned_hierarchy_pieces(const Word& word,HierarchyPlan& plan,
                                                    const std::vector<unsigned char>& inactive){
        if(inactive.empty())return nullptr;
        std::vector<std::size_t> omit;
        for(std::size_t i=0;i<word.call_spans.size();++i)
            if(inactive[word.call_spans[i].first])omit.push_back(i);
        // The existing idle path handles the case where no call survives.
        if(omit.empty()||omit.size()==word.call_spans.size())return nullptr;
        if(!plan.pruned_pieces)plan.pruned_pieces=std::make_unique<HierarchyVariants>();
        auto& variants=*plan.pruned_pieces;
        if(const auto found=variants.find(omit);found!=variants.end())return found->second.get();
        if(variants.size()>=8)return nullptr;
        auto pieces=cook_hierarchy_pieces(word,plan,omit);
        const auto stored=variants.emplace(std::move(omit),std::move(pieces)).first;
        if(console)console->hierarchy_changed(plan);
        return stored->second.get();
    }

    ExactEvaluation run_pieces(Engine& engine,const HierarchyPieces& pieces,const Vector& input,
                              mpz_srcptr horizon,std::size_t stop,bool dates,bool* never,Word* original=nullptr){
        const HierarchyReductionScope reduction(original?&hierarchy_reduction_depth:nullptr);
        const auto owner=stop==pending?Owner{}:pieces.owners[stop];
        ExactEvaluation out;
        out.steps=copy(horizon);
        if(never&&owner.part==pending)*never=true;
        if(!dates)out.values=input;
        const auto gather=[&](const Part& part){
            auto local=gather_part(part,input);
            for(std::size_t i=0;i<part.map.size();++i)
                if(pieces.additive[part.map[i]])mpz_set_ui(local[i].v,0);
            return local;
        };
        const auto scatter=[&](const Part& part,Vector& local){
            for(auto i:part.word->owned){
                const auto v=part.map[i];
                if(pieces.additive[v])mpz_add(out.values[v].v,out.values[v].v,local[i].v);
                else out.values[v]=std::move(local[i]);
            }
        };
        const auto with_origin=[&](std::size_t index,const auto& run){
            const auto& part=pieces.parts[index];
            if(!original||!part.word->calls)return run();
            const HierarchyCallOrigin origin{hierarchy_call_origin,*original,part,pieces.original_calls[index]};
            struct Restore {
                const HierarchyCallOrigin*& current;
                const HierarchyCallOrigin* previous;
                ~Restore(){current=previous;}
            } restore{hierarchy_call_origin,hierarchy_call_origin};
            hierarchy_call_origin=&origin;
            return run();
        };
        if(owner.part!=pending){
            const auto& part=pieces.parts[owner.part];
            auto local=gather(part);
            if(part.word->calls){
                auto result=with_origin(owner.part,[&]{
                    return run_hierarchy(engine,*part.word,std::move(local),horizon,owner.local,false,dates,never);
                });
                if(result.terminated){
                    out.steps=std::move(result.steps);
                    out.terminated=out.has_first_zero=true;
                }
                if(!dates)scatter(part,result.values);
            }else{
                if(!part.word->deltas){
                    unsigned long advanced=0;
                    auto mask=values_mask(local);
                    auto date=part.word->prepared_id==pending?
                        probe_wide_d0_date(*part.word,horizon,mask,owner.local,advanced):std::nullopt;
                    if(!date){
                        Z suffix;
                        const auto handle=engine.prepare_word(part.word->id);
                        if(!engine.first_zero_exact(handle,mask.v,owner.local,suffix)){
                            date=BoundedZero{BoundedStatus::never,{}};
                        }else{
                            mpz_add_ui(suffix.v,suffix.v,advanced);
                            if(mpz_cmp(suffix.v,horizon)<=0)date=BoundedZero{BoundedStatus::found,std::move(suffix)};
                        }
                    }
                    if(date&&date->status==BoundedStatus::found){
                        out.steps=std::move(date->steps);out.terminated=out.has_first_zero=true;
                    }else if(never&&date&&date->status==BoundedStatus::never)*never=true;
                }else{
                    const auto date=with_generic(*part.word,[&](auto& program){
                        return program.first_zero(local,horizon,owner.local);
                    });
                    if(date.status==l0::Status::found){out.steps=date.steps;out.terminated=out.has_first_zero=true;}
                    else if(never&&date.status==l0::Status::never)*never=true;
                }
                if(!dates){
                    auto result=execute_hierarchy_part(engine,*part.word,std::move(local),out.steps.v);
                    scatter(part,result);
                }
            }
        }
        if(out.terminated)out.first_zero=out.steps;
        if(!dates)for(std::size_t i=0;i<pieces.parts.size();++i)if(i!=owner.part){
            const auto& part=pieces.parts[i];
            auto result=with_origin(i,[&]{
                return execute_hierarchy_part(engine,*part.word,gather(part),out.steps.v,false);
            });
            scatter(part,result);
        }
        return out;
    }

    struct ResidentD0 {
        Impl& engine;
        const SupportGraph& graph;
        std::string key;

        std::optional<hierarchy_accel::Support> orbit(std::size_t variable) const {
            const auto found=graph.nodes.find(key);
            if(found==graph.nodes.end()||!found->second.cycle)return std::nullopt;
            const auto* node=&found->second;
            const auto& cycle=node->cycle->states;
            constexpr std::size_t limit=4096;
            if(node->distance>=limit||cycle.size()>limit-node->distance)return std::nullopt;
            hierarchy_accel::Support route;
            route.prefix=node->distance;
            route.zero.reserve(route.prefix+cycle.size());
            auto mask=mask_value(key);
            for(std::size_t i=0;i<route.prefix;++i){
                route.zero.push_back(!tstbit(mask.v,variable));
                mask=node->successor;
                node=&graph.nodes.at(mask_key(mask.v));
            }
            auto phase=node->phase;
            for(std::size_t i=0;i<cycle.size();++i){
                route.zero.push_back(!tstbit(cycle[phase].v,variable));
                if(++phase==cycle.size())phase=0;
            }
            return route;
        }

        std::optional<BoundedZero> first_zero(std::size_t variable) const {
            const auto dates=graph.zero_times.find(variable);
            if(dates!=graph.zero_times.end()){
                if(const auto found=dates->second.find(key);found!=dates->second.end())
                    return found->second==pending?BoundedZero{BoundedStatus::never,{}}:
                        BoundedZero{BoundedStatus::found,size_number(found->second)};
            }
            const auto found=graph.nodes.find(key);
            if(found==graph.nodes.end()||!found->second.cycle)return std::nullopt;
            const auto* node=&found->second;
            const auto& states=node->cycle->states;
            const auto prefix=node->distance,period=states.size();
            constexpr std::size_t limit=4096;
            if(prefix>=limit||period>limit-prefix)return std::nullopt;
            if(prefix){
                auto mask=mask_value(key);
                for(std::size_t i=0;i<prefix;++i){
                    if(!tstbit(mask.v,variable))return BoundedZero{BoundedStatus::found,size_number(i)};
                    mask=node->successor;
                    node=&graph.nodes.at(mask_key(mask.v));
                }
            }
            if(const auto date=engine.cycle_zero(*node,variable))
                return *date==pending?BoundedZero{BoundedStatus::never,{}}:
                    BoundedZero{BoundedStatus::found,size_number(prefix+*date)};
            auto phase=node->phase;
            for(std::size_t i=0;i<period;++i){
                if(!tstbit(states[phase].v,variable))return BoundedZero{BoundedStatus::found,size_number(prefix+i)};
                if(++phase==period)phase=0;
            }
            return BoundedZero{BoundedStatus::never,{}};
        }
    };

    template<class Value>
    std::optional<ResidentD0> resident_d0(const Part& part,const Value& value){
        const auto& word=*part.word;
        if(word.calls||word.deltas)return std::nullopt;
        const SupportGraph* support=word.guard?&word.guard->graph:
            word.prepared_id!=pending?&graph(handle(word.prepared_id)):nullptr;
        if(!support||(support->nodes.empty()&&support->zero_times.empty()))return std::nullopt;
        if(word.width<=64){
            std::uint64_t mask=0;
            for(std::size_t i=0;i<part.map.size();++i)mask|=std::uint64_t(!zero(value(part.map[i])))<<i;
            return ResidentD0{*this,*support,small_mask_key(mask)};
        }
        Z mask;
        for(std::size_t i=0;i<part.map.size();++i)if(!zero(value(part.map[i])))setbit(mask.v,i);
        return ResidentD0{*this,*support,mask_key(mask.v)};
    }

    bool resident_flat_recipe(const Recipe& base,const Vector& values){
        if(!base.identity_part||!base.d0_complete||values.size()!=base.width)return false;
        const auto& part=base.parts.front();
        if(part.word->prepared_id==pending)return false;
        const auto resident=resident_d0(part,[&](std::size_t v)->const Z&{return values[v];});
        return resident&&resident->graph.nodes.find(resident->key)!=resident->graph.nodes.end();
    }

    BoundedZero child_guard_date(Engine& engine,const Recipe& body,const Vector& input,
                    mpz_srcptr limit,std::size_t variable,const std::vector<std::size_t>* mapping=nullptr){
        const auto value=[&](std::size_t at)->const Z&{return input[mapping?(*mapping)[at]:at];};
        if(zero(value(variable)))return {BoundedStatus::found,{}};
        const auto owner=body.owner(variable);
        if(owner.part==pending)return {BoundedStatus::never,{}};
        const auto& part=body.parts[owner.part];
        const auto& word=*part.word;
        if(!word.deltas&&!word.calls&&word.width>=observation_min_width&&word.width<=64&&
           word.rows().size()<=256&&mpz_cmp_ui(limit,32)>=0){
            if(const auto resident=resident_d0(part,value))if(auto date=resident->first_zero(owner.local)){
                if(date->status==BoundedStatus::never||mpz_cmp(date->steps.v,limit)<=0)return std::move(*date);
                return {BoundedStatus::up_to,copy(limit)};
            }
            if(!child_guard_proofs)child_guard_proofs=std::make_unique<ChildGuardProofs>();
            auto& cache=*child_guard_proofs;
            const auto key=std::make_pair(word.id,owner.local);
            auto known=cache.find(key);
            if(known==cache.end()&&cache.size()<64){
                std::optional<ChildGuardProof> proof;
                auto reader=compile_observation(word,owner.local,0);
                if(reader&&mpz_popcount(reader->live.v)<=8&&reader->pcs.size()<=32){
                    proof.emplace();
                    proof->live=get64(reader->live);
                    for(std::size_t v=0;v<word.width;++v)if(proof->live&(std::uint64_t{1}<<v))
                        proof->coordinates[proof->count++]=static_cast<unsigned char>(v);
                    proof->rows.reserve(reader->pcs.size());
                    for(auto pc:reader->pcs){
                        const auto& row=word.rows()[pc];
                        const auto source=std::uint64_t{1}<<row.variable[0][0];
                        ChildGuardProof::Row operation{source,source,0};
                        for(unsigned i=0;i<row.size[1];++i)operation.required|=std::uint64_t{1}<<row.variable[1][i];
                        for(unsigned i=0;i<row.size[2];++i)operation.targets|=std::uint64_t{1}<<row.variable[2][i];
                        proof->rows.push_back(operation);
                    }
                }
                known=cache.emplace(key,std::move(proof)).first;
            }
            if(known!=cache.end()&&known->second){
                auto& proof=*known->second;
                std::uint64_t mask=0;
                for(unsigned i=0;i<proof.count;++i){
                    const auto v=proof.coordinates[i];
                    mask|=std::uint64_t(!zero(value(part.map[v])))<<v;
                }
                if(!proof.ready||proof.last_mask!=mask){
                    // At most eight live bits. Reaching a repeated boundary
                    // without a zero proves that this guard stays positive.
                    const auto bit=std::uint64_t{1}<<owner.local;
                    std::array<std::uint64_t,4> seen{};
                    auto state=mask;
                    proof.first=pending;
                    for(std::size_t elapsed=0;;++elapsed){
                        if(!(state&bit)){proof.first=elapsed;break;}
                        unsigned index=0;
                        for(unsigned i=0;i<proof.count;++i)
                            index|=static_cast<unsigned>((state>>proof.coordinates[i])&1u)<<i;
                        auto& entry=seen[index/64];
                        const auto mark=std::uint64_t{1}<<(index%64);
                        if(entry&mark)break;
                        entry|=mark;
                        for(const auto& row:proof.rows)
                            if((state&row.required)==row.required)state=(state^row.source)|row.targets;
                        state&=proof.live;
                    }
                    proof.last_mask=mask;
                    proof.ready=true;
                }
                if(proof.first==pending)return {BoundedStatus::never,{}};
                if(compare_size(limit,proof.first)>=0)return {BoundedStatus::found,size_number(proof.first)};
                return {BoundedStatus::up_to,copy(limit)};
            }
        }
        // Only a zero before this return matters. Keep the warm proofs, but
        // give a cold D0 probe the opportunity to stop within its horizon.
        if(mapping){
            Vector local;
            local.reserve(mapping->size());
            for(auto v:*mapping)local.push_back(input[v]);
            return engine.first_zero_known_until_from_state(body.id,local,limit,variable);
        }
        return engine.first_zero_known_until_from_state(body.id,input,limit,variable);
    }

    static void hierarchy_scopes(const Word& word,HierarchyPlan& plan){
        const auto root=word.events.size(),unseen=root+1;
        plan.scope.assign(word.width,unseen);
        std::vector<std::size_t> scopes{root};
        for(std::size_t pc=0;pc<root;++pc){
            const auto& event=word.events[pc];
            if(event.kind==2){scopes.pop_back();continue;}
            const auto body=scopes.back();
            for(unsigned role=0;role<3;++role)for(unsigned k=0;k<event.row.size[role];++k){
                auto& owner=plan.scope[event.row.variable[role][k]];
                if(event.kind==1|| (owner!=unseen&&owner!=body))owner=pending;
                else owner=body;
            }
            if(event.kind==1)scopes.push_back(pc);
        }
        for(auto coordinate:word.parameters)plan.scope[coordinate]=unseen;
    }

    const HierarchyPeel* peel_body(const Word& word,HierarchyPlan& plan,std::size_t call,
                                  std::vector<std::size_t>& scratch){
        const auto end=plan.next[call]-1;
        if(plan.next[call+1]==end)return nullptr;
        auto insertion=plan.peeled.try_emplace(call);
        auto& peeled=insertion.first->second;
        if(!insertion.second)return peeled.body.recipe?&peeled:nullptr;
        if(console)console->hierarchy_changed(plan);
        const auto readonly=word.events.size()+1;
        std::vector<std::size_t> ordinary;
        for(auto pc=call+1;pc<end;pc=plan.next[pc])if(!word.events[pc].kind)
            for(auto at=pc;at<plan.next[pc];++at)ordinary.push_back(at);
        if(ordinary.empty())return nullptr;
        if(plan.scope.empty())hierarchy_scopes(word,plan);
        if(scratch.empty())scratch.assign(word.width,pending);
        std::vector<std::size_t> parent(ordinary.size()),touched;
        std::vector<bool> private_row(ordinary.size(),true);
        std::iota(parent.begin(),parent.end(),0);
        const auto find=[&](std::size_t i){
            while(i!=parent[i]){parent[i]=parent[parent[i]];i=parent[i];}
            return i;
        };
        for(std::size_t i=0;i<ordinary.size();++i){
            const auto& row=word.events[ordinary[i]].row;
            for(unsigned role=0;role<3;++role)for(unsigned k=0;k<row.size[role];++k){
                const auto variable=row.variable[role][k];
                const auto scope=plan.scope[variable];
                if(scope==readonly)continue;
                if(scope!=call)private_row[i]=false;
                auto& previous=scratch[variable];
                if(previous==pending){previous=i;touched.push_back(variable);}
                else parent[find(i)]=find(previous);
            }
        }
        for(auto v:touched)scratch[v]=pending;
        std::vector<bool> independent(ordinary.size(),true);
        for(std::size_t i=0;i<ordinary.size();++i)if(!private_row[i])independent[find(i)]=false;

        // These components cannot influence the call guard, any nested call
        // or a different ordinary component. Advance them once at the actual
        // child horizon, after the raw frame has determined that horizon.
        std::vector<pid_row> rows;
        for(std::size_t i=0;i<ordinary.size();++i)if(independent[find(i)]){
            const auto pc=ordinary[i];
            rows.push_back(word.events[pc].row);
            if(!peeled.omitted.empty()&&peeled.omitted.back().second==pc)++peeled.omitted.back().second;
            else peeled.omitted.emplace_back(pc,pc+1);
        }
        if(rows.empty())return nullptr;
        peeled.body=prepare_hierarchy_rows(word.width,rows);
        return &peeled;
    }

    bool hierarchy_residual_span(Engine& engine,const Word& word,HierarchyPlan& plan,
                                  std::size_t begin,std::size_t end,Vector& state,
                                  const HierarchyPeel* peeled){
        if(!peeled)return hierarchy_span(engine,word,plan,begin,end,state);
        const auto& omitted=peeled->omitted;
        auto segment=std::lower_bound(omitted.begin(),omitted.end(),begin,
            [](const auto& range,std::size_t pc){return range.second<=pc;});
        bool acted=false;
        for(;segment!=omitted.end()&&segment->first<end;++segment){
            if(segment->first>begin)acted|=hierarchy_span(engine,word,plan,begin,segment->first,state);
            begin=segment->second;
        }
        if(begin<end)acted|=hierarchy_span(engine,word,plan,begin,end,state);
        return acted;
    }

    static bool hierarchy_summary_candidate(const Word& word,const HierarchyPlan& plan,
                                            std::size_t begin,std::size_t end){
        // Recognizers only accept flat bodies, except for a recharge around
        // one flat recharge. Use the existing return offsets to reject a
        // deeper body without scanning its full subtree at each frame.
        const auto flat=[&](std::size_t call){
            return !word.events[call+1].kind&&plan.next[call+1]==plan.next[call]-1;
        };
        for(auto pc=begin;pc<end;){
            if(!word.events[pc].kind){pc=plan.next[pc];continue;}
            const auto next=plan.next[pc];
            if(!flat(pc)){
                const auto inner=pc+2;
                return pc==begin+1&&!word.events[begin].kind&&next+1==end&&
                    !word.events[next].kind&&!word.events[pc+1].kind&&
                    word.events[inner].kind==1&&flat(inner)&&plan.next[inner]+2==next&&
                    !word.events[plan.next[inner]].kind;
            }
            pc=next;
        }
        return true;
    }

    bool hierarchy_external_producer(const Word& word,HierarchyPlan& plan,std::size_t variable,
                                            std::size_t call,std::size_t begin,std::size_t end){
        if(plan.producers.empty()){
            plan.producers.resize(word.width);
            for(std::size_t pc=0;pc<word.events.size();++pc){
                const auto& event=word.events[pc];
                if(event.kind==2)continue;
                for(unsigned i=0;i<event.row.size[2];++i)
                    plan.producers[event.row.variable[2][i]].push_back(pc);
            }
            if(console)console->hierarchy_changed(plan);
        }
        const auto& sites=plan.producers[variable];
        const auto first=std::lower_bound(sites.begin(),sites.end(),begin);
        if(first!=sites.end()&&*first<call)return true;
        const auto after=std::lower_bound(first,sites.end(),plan.next[call]);
        return after!=sites.end()&&*after<end;
    }

    static std::vector<pid_row> hierarchy_flat_rows(const Word& word,const HierarchyPlan& plan,
                std::size_t begin,std::size_t end,const HierarchyPeel* peeled,std::size_t flag=pending){
        constexpr std::size_t monitor_limit=256;
        std::vector<pid_row> rows;
        std::size_t omitted=0;
        bool ordinary=false;
        for(auto pc=begin;pc<end;pc=plan.next[pc]){
            const auto& event=word.events[pc];
            if(event.kind){
                if(flag==pending)continue;
                if(rows.size()==monitor_limit)return {};
                pid_row marker{};
                marker.size[0]=marker.size[1]=1;
                marker.variable[0][0]=static_cast<unsigned long>(flag);
                marker.variable[1][0]=event.row.variable[0][0];
                if(event.row.size[1])marker.variable[1][marker.size[1]++]=event.row.variable[1][0];
                rows.push_back(marker);
                continue;
            }
            for(auto at=pc;at<plan.next[pc];++at){
                if(peeled){
                    const auto& intervals=peeled->omitted;
                    while(omitted<intervals.size()&&intervals[omitted].second<=at)++omitted;
                    if(omitted<intervals.size()&&intervals[omitted].first<=at)continue;
                }
                if(flag!=pending&&rows.size()==monitor_limit)return {};
                rows.push_back(word.events[at].row);
                ordinary=true;
            }
        }
        if(!ordinary)rows.clear();
        return rows;
    }

    std::optional<BoundedZero> hierarchy_idle(Engine& engine,const Word& word,HierarchyPlan& plan,
                HierarchyFramePlan& scope,const std::vector<unsigned char>& inactive,
                std::size_t begin,std::size_t end,Vector& state,mpz_srcptr remaining,std::size_t stop,
                bool dates,const HierarchyPeel* peeled){
        for(auto pc=begin;pc<end;pc=plan.next[pc]){
            const auto& event=word.events[pc];
            if(!event.kind||(!inactive.empty()&&inactive[pc]))continue;
            const auto timer=event.row.variable[0][0];
            if(zero(state[timer])&&!hierarchy_external_producer(word,plan,timer,pc,begin,end))continue;
            const auto guard=event.row.variable[1][0];
            if(event.row.size[1]&&zero(state[guard])&&
               !hierarchy_external_producer(word,plan,guard,pc,begin,end))continue;
            return std::nullopt;
        }
        if(!scope.idle_checked){
            scope.idle_checked=true;
            const auto rows=hierarchy_flat_rows(word,plan,begin,end,peeled);
            if(!rows.empty()){
                scope.idle=prepare_hierarchy_rows(word.width,rows);
                if(console)console->hierarchy_changed(plan);
            }
        }
        BoundedZero result{BoundedStatus::never,copy(remaining)};
        const auto& idle=scope.idle;
        if(!idle.recipe)return result;
        auto local=gather_child(idle,state);
        if(stop!=pending){
            const auto found=std::find(idle.map.begin(),idle.map.end(),stop);
            if(found!=idle.map.end()){
                auto date=child_guard_date(engine,*idle.recipe,local,remaining,
                    static_cast<std::size_t>(found-idle.map.begin()));
                result.status=date.status;
                if(date.status==BoundedStatus::found)result.steps=std::move(date.steps);
            }
        }
        if(!dates){
            auto output=engine.apply_analyzed(idle.recipe->id,local,result.steps.v);
            scatter_child(idle,state,std::move(output));
        }
        return result;
    }

    std::optional<BoundedZero> hierarchy_wait_date(Engine& engine,HierarchyPlan& plan,HierarchyWait& wait,
                                                  const Vector& input,mpz_srcptr remaining){
        const auto& recipe=*wait.monitor.recipe;
        const auto owner=recipe.owner(wait.flag);
        const auto& part=recipe.parts[owner.part];
        const auto& word=*part.word;
        if(word.width<=12||word.deltas){
            if(word.supported())return engine.first_zero_global(recipe.id,input,wait.flag);
        }
        if(!word.deltas){
            Z mask;
            for(std::size_t i=0;i<part.map.size();++i)if(!zero(input[part.map[i]]))setbit(mask.v,i);
            if(wait.failed_after&&mpz_cmp_ui(remaining,wait.failed_after)>0&&
               !mpz_cmp(mask.v,wait.failed_mask.v))return std::nullopt;
            auto initial=mask;
            unsigned long advanced=0;
            auto date=probe_wide_d0_date(word,remaining,mask,owner.local,advanced);
            if(!date){
                if(console&&console_integer(wait.failed_mask)!=console_integer(initial))console->hierarchy_changed(plan);
                wait.failed_mask=std::move(initial);wait.failed_after=advanced;
            }
            return date;
        }
        if(word.width>32||word.rows().size()>64)return std::nullopt;
        l0_dynamic::Limits budget;
        budget.work=16384;
        budget.max_jumps=16;
        const auto proof=l0_dynamic::advance(word.rows(),gather_part(part,input),remaining,owner.local,true,budget);
        if(!proof.complete)return std::nullopt;
        const auto status=proof.status==l0_dynamic::Status::found?BoundedStatus::found:
                          proof.status==l0_dynamic::Status::never?BoundedStatus::never:BoundedStatus::up_to;
        if(status==BoundedStatus::up_to&&mpz_cmp(proof.steps.v,remaining))return std::nullopt;
        return BoundedZero{status,proof.steps};
    }

    std::optional<BoundedZero> hierarchy_wait(Engine& engine,const Word& word,HierarchyPlan& plan,
                HierarchyFramePlan& scope,std::size_t begin,std::size_t end,Vector& state,mpz_srcptr remaining,
                std::size_t stop,bool dates,const HierarchyPeel* peeled){
        if(!scope.wait_checked){
            scope.wait_checked=true;
            if(word.width>4096)return std::nullopt;
            const auto rows=hierarchy_flat_rows(word,plan,begin,end,peeled,word.width);
            if(rows.empty())return std::nullopt;
            auto monitor=prepare_hierarchy_rows(word.width+1,rows);
            const auto flag=std::find(monitor.map.begin(),monitor.map.end(),word.width);
            if(flag==monitor.map.end())return std::nullopt;
            const auto index=static_cast<std::size_t>(flag-monitor.map.begin());
            scope.wait=std::make_unique<HierarchyWait>(HierarchyWait{std::move(monitor),index});
            if(console)console->hierarchy_changed(plan);
        }
        if(!scope.wait)return std::nullopt;
        auto& wait=*scope.wait;
        const auto& monitor=wait.monitor;
        Vector local;
        local.reserve(monitor.map.size());
        for(auto v:monitor.map)if(v==word.width)local.emplace_back(1ul);else local.push_back(state[v]);
        const auto wake=hierarchy_wait_date(engine,plan,wait,local,remaining);
        if(!wake)return std::nullopt;

        BoundedZero result{BoundedStatus::up_to,copy(remaining)};
        const bool resume=wake->status==BoundedStatus::found&&mpz_cmp(wake->steps.v,remaining)<=0;
        if(resume){
            // The marked pass must execute with its real calls and original STOP boundary.
            if(mpz_cmp_ui(wake->steps.v,1)<=0)return std::nullopt;
            mpz_sub_ui(result.steps.v,wake->steps.v,1);
        }
        if(stop!=pending){
            const auto position=std::find(monitor.map.begin(),monitor.map.end(),stop);
            if(position!=monitor.map.end()){
                const auto variable=static_cast<std::size_t>(position-monitor.map.begin());
                auto date=child_guard_date(engine,*monitor.recipe,local,result.steps.v,variable);
                if(date.status==BoundedStatus::found)result=std::move(date);
                else if(date.status==BoundedStatus::never&&wake->status==BoundedStatus::never)
                    result.status=BoundedStatus::never;
            }else if(wake->status==BoundedStatus::never)result.status=BoundedStatus::never;
        }
        if(!dates||(resume&&result.status!=BoundedStatus::found)){
            auto output=engine.apply_analyzed(monitor.recipe->id,local,result.steps.v);
            for(const auto& part:monitor.recipe->parts)for(auto coordinate:part.word->owned){
                const auto v=part.map[coordinate];
                if(v!=wait.flag)state[monitor.map[v]]=std::move(output[v]);
            }
        }
        return result;
    }

    std::optional<BoundedZero> isolated_timer_zero(Engine& engine,Word& word,const Vector& values,
                                                   mpz_srcptr horizon,std::size_t stop){
        if(word.call_spans.size()!=1||word.call_spans.front()!=
           std::make_pair(std::size_t(0),word.events.size()))return std::nullopt;
        const auto& header=word.events.front().row;
        if(header.variable[0][0]!=stop)return std::nullopt;
        BoundedZero result;
        const auto miss=[&](){return BoundedZero{BoundedStatus::never,copy(horizon)};};
        if(header.size[1]){
            const auto guard=header.variable[1][0];
            if(zero(values[guard]))return miss();
            if(!one(values[stop])&&!std::binary_search(word.parameters.begin(),word.parameters.end(),guard)){
                auto& plan=hierarchy_plan(word,console.get());
                if(word.events[1].kind||plan.next[1]!=word.events.size()-1)return std::nullopt;
                const auto& child=child_link(word,0);
                const auto at=std::find(child.map.begin(),child.map.end(),guard);
                if(at==child.map.end())throw std::logic_error("mutable call guard missing from body");
                auto before_last=values[stop];
                mpz_sub_ui(before_last.v,before_last.v,1);
                const auto date=child_guard_date(engine,*child.recipe,values,before_last.v,
                    static_cast<std::size_t>(at-child.map.begin()),&child.map);
                if(date.status==BoundedStatus::found)return miss();
            }
        }
        result.status=BoundedStatus::found;
        result.steps=Z(1ul);
        return result;
    }

    std::optional<BoundedZero> isolated_flat_date(Engine& engine,Word& word,HierarchyPlan& plan,
                                                 const Vector& state,mpz_srcptr horizon,std::size_t stop){
        const auto end=word.events.size();
        if(word.call_spans.size()!=1||word.call_spans.front()!=std::make_pair(std::size_t{0},end)||
           word.events[1].kind||plan.next[1]!=end-1)return std::nullopt;
        const auto& header=word.events.front().row;
        const auto timer=header.variable[0][0];
        if(stop==timer||mpz_cmp_ui(state[timer].v,1)<=0)return std::nullopt;
        const auto guard=header.size[1]?header.variable[1][0]:pending;
        if(end==3){
            const auto& row=word.events[1].row;
            bool empty=false;
            for(unsigned i=0;i<row.size[0];++i)if(row.variable[0][i]==stop)
                empty=row.size[0]==1||mpz_cmp(state[stop].v,state[row.variable[0][1-i]].v)<=0;
            for(unsigned i=0;i<row.size[1];++i)empty=empty&&!zero(state[row.variable[1][i]]);
            return empty?BoundedZero{BoundedStatus::found,Z(1ul)}:
                         BoundedZero{BoundedStatus::never,copy(horizon)};
        }
        const auto& child=child_link(word,0);
        const auto position=std::find(child.map.begin(),child.map.end(),stop);
        if(position==child.map.end())return BoundedZero{BoundedStatus::never,copy(horizon)};
        const auto& recipe=*child.recipe;
        const auto owner=recipe.owner(position-child.map.begin());
        if(owner.part==pending)return BoundedZero{BoundedStatus::never,copy(horizon)};
        const auto& part=recipe.parts[owner.part];
        if(part.word->deltas&&guard!=stop&&
           (mpz_cmp_ui(state[timer].v,64)<0||part.map.size()==child.map.size()))return std::nullopt;

        auto count=state[timer];
        if(guard!=pending&&hierarchy_consumes(word,plan,1,end-1,guard)){
            const auto at=std::find(child.map.begin(),child.map.end(),guard)-child.map.begin();
            const auto date=child_guard_date(engine,recipe,state,count.v,at,&child.map);
            if(guard==stop)return date.status==BoundedStatus::found?
                BoundedZero{BoundedStatus::found,Z(1ul)}:BoundedZero{BoundedStatus::never,copy(horizon)};
            if(date.status==BoundedStatus::found)count=date.steps;
        }
        bool empty;
        if(!part.word->deltas){
            Z mask;
            for(std::size_t i=0;i<part.map.size();++i)if(!zero(state[child.map[part.map[i]]]))setbit(mask.v,i);
            if(mpz_cmp_ui(count.v,16)<=0){
                const auto passes=mpz_get_ui(count.v);
                for(unsigned long i=0;i<passes;++i)for(const auto& row:part.word->rows())boolean_row(mask,row);
            }else mask=engine.mask_after(engine.prepare_word(part.word->id),mask.v,count.v);
            empty=!tstbit(mask.v,owner.local);
        }else{
            Vector entry;
            entry.reserve(part.map.size());
            for(auto v:part.map)entry.push_back(state[child.map[v]]);
            const auto output=execute_hierarchy_part(engine,*part.word,std::move(entry),count.v);
            empty=zero(output[owner.local]);
        }
        return empty?BoundedZero{BoundedStatus::found,Z(1ul)}:
                     BoundedZero{BoundedStatus::never,copy(horizon)};
    }

    ChildPlan hierarchy_date_slice(const Word& word,std::size_t stop){
        const auto n=word.events.size();
        std::vector<std::size_t> parents(n,pending),stack;
        // This projection is limited to 256 events and four writes per event.
        constexpr auto no_link=std::numeric_limits<std::uint16_t>::max();
        std::vector<std::uint16_t> writers(word.width,no_link);
        std::vector<std::uint32_t> links;
        links.reserve(4*n);
        for(std::size_t pc=0;pc<n;++pc){
            const auto& event=word.events[pc];
            if(event.kind==2){stack.pop_back();continue;}
            if(!stack.empty())parents[pc]=stack.back();
            if(event.kind==1)stack.push_back(pc);
            for(auto role:{0,2})for(unsigned i=0;i<event.row.size[role];++i){
                const auto v=event.row.variable[role][i];
                const auto prev=std::exchange(writers[v],static_cast<std::uint16_t>(links.size()));
                links.push_back((std::uint32_t(prev)<<16)|static_cast<std::uint32_t>(pc));
            }
        }
        // Close dependencies across passes. Any retained effect also needs
        // the timers and guards of all of its enclosing calls.
        std::vector<bool> live(word.width),keep(n);
        std::vector<std::size_t> needed{stop};
        live[stop]=true;
        // Reverse incidence order leaves the dependency closure unchanged.
        for(std::size_t i=0;i<needed.size();++i)
        for(auto link=writers[needed[i]];link!=no_link;link=static_cast<std::uint16_t>(links[link]>>16)){
            std::size_t pc=static_cast<std::uint16_t>(links[link]);
            while(pc!=pending&&!keep[pc]){
                keep[pc]=true;
                const auto& row=word.events[pc].row;
                for(unsigned role=0;role<2;++role)for(unsigned j=0;j<row.size[role];++j){
                    const auto v=row.variable[role][j];
                    if(!live[v]){live[v]=true;needed.push_back(v);}
                }
                pc=parents[pc];
            }
        }
        if(needed.size()==word.width)return {};
        std::vector<Event> events;
        std::vector<std::size_t> map,local(word.width,pending);
        for(std::size_t pc=0;pc<n;++pc){
            auto event=word.events[pc];
            if(event.kind==2){
                const auto start=stack.back();
                stack.pop_back();
                if(start!=pending){
                    // An empty projected body leaves the guard unchanged.
                    if(events.size()==start+1)events[start].kind=0;
                    else events.push_back(event);
                }
                continue;
            }
            if(event.kind==1)stack.push_back(keep[pc]?events.size():pending);
            if(!keep[pc])continue;
            auto& row=event.row;
            unsigned targets=0;
            for(unsigned i=0;i<row.size[2];++i)if(live[row.variable[2][i]])
                row.variable[2][targets++]=row.variable[2][i];
            row.size[2]=targets;
            normalize_row(row,local,map);
            events.push_back(event);
        }
        if(events.empty())return {};
        return {decompose_events(map.size(),std::move(events)),std::move(map)};
    }

    std::optional<BoundedZero> hierarchy_date_projection(Engine& engine,Word& word,HierarchyPlan& plan,
                                                        const Vector& state,mpz_srcptr horizon,std::size_t stop){
        if(auto result=isolated_flat_date(engine,word,plan,state,horizon,stop))return result;
        if(word.width<4||word.events.size()>256||(mpz_cmp_ui(horizon,64)<0&&
           std::none_of(state.begin(),state.end(),[](const Z& v){return mpz_cmp_ui(v.v,4096)>=0;})))
            return std::nullopt;
        if(!hierarchy_date_slices){
            hierarchy_date_slices=std::make_unique<HierarchyDateSlices>();
            if(console)console->increase(hierarchy_date_slices->bytes());
        }
        auto& cache=*hierarchy_date_slices;
        const StopProjections::Key key{word.id,stop};
        auto found=cache.plans.find(key);
        if(found==cache.plans.end()){
            if(cache.rejected.count(key))return std::nullopt;
            const auto add_metadata=[&](std::size_t bytes){
                cache.metadata_bytes+=bytes;
                if(console)console->increase(bytes);
            };
            const auto reject=[&]{
                if(cache.rejected.size()<128&&cache.rejected.insert(key).second)
                    add_metadata(sizeof(key)+4*sizeof(void*));
            };
            if(cache.plans.size()>=64){
                const auto before=cache.spill_bytes;
                const auto account=[&]{
                    if(!console)return;
                    if(cache.spill_bytes>=before)console->increase(cache.spill_bytes-before);
                    else console->decrease(before-cache.spill_bytes);
                };
                auto entry=cache.spill.find(key);
                if(entry==cache.spill.end()){
                    // Its mutable recipe belongs to this private engine. The
                    // caller's durable cache is independent of spill eviction.
                    auto scratch=std::make_unique<Engine>();
                    auto slice=scratch->impl->hierarchy_date_slice(word,stop);
                    if(!slice.recipe){
                        reject();
                        return std::nullopt;
                    }
                    scratch->track_console_cache(false);
                    entry=cache.spill.emplace(key,HierarchyDateSlices::Temporary{std::move(scratch),std::move(slice)}).first;
                }
                BoundedZero date;
                std::size_t engine_bytes;
                try{
                    auto& saved=entry->second;
                    const auto index=std::find(saved.plan.map.begin(),saved.plan.map.end(),stop)-saved.plan.map.begin();
                    date=saved.engine->first_zero_known_until_from_state(saved.plan.recipe->id,
                        gather_child(saved.plan,state),horizon,index);
                    engine_bytes=saved.engine->console_retained_bytes();
                }catch(...){
                    cache.discard(entry);
                    account();
                    throw;
                }
                cache.account(entry,engine_bytes);
                account();
                return date;
            }
            auto child=hierarchy_date_slice(word,stop);
            if(!child.recipe){
                reject();
                return std::nullopt;
            }
            found=cache.plans.emplace(key,std::move(child)).first;
            add_metadata(sizeof(*found)+4*sizeof(void*)+found->second.map.capacity()*sizeof(std::size_t));
        }
        const auto& child=found->second;
        const auto at=std::find(child.map.begin(),child.map.end(),stop)-child.map.begin();
        return engine.first_zero_known_until_from_state(child.recipe->id,gather_child(child,state),horizon,at);
    }

    AutonomousClock* autonomous_clock(Word& word,HierarchyPlan& plan){
        if(plan.autonomous_checked)return plan.autonomous.get();
        plan.autonomous_checked=true;
        if(word.call_spans.size()!=1||word.width>hierarchy_lower::max_width||
           word.events.size()>hierarchy_clock::max_rows)return nullptr;
        const auto [pc,end]=word.call_spans.front();
        if(pc==0&&end==word.events.size())return nullptr;
        const auto& header=word.events[pc].row;
        const auto guard=header.size[1]?header.variable[1][0]:pending;
        hierarchy_lower::Atom parent,body;
        for(std::size_t i=0;i<word.events.size();++i)if(i<pc||i>=end)
            parent.merge(hierarchy_lower::footprint(word.events[i].row));
        for(auto i=pc+1;i+1<end;++i)if(word.events[i].kind!=2)
            body.merge(hierarchy_lower::footprint(word.events[i].row));
        const auto parent_writes=parent.sources|parent.targets;
        const auto body_writes=body.sources|body.targets;
        auto parent_reads=parent.sources|parent.guards;
        if(guard!=pending&&body_writes[guard]){
            if(parent_writes[guard])return nullptr;
            // Until the first cut every ordinary read of this guard is positive.
            parent_reads.reset(guard);
        }
        if((parent_reads&body_writes).any()||((body.sources|body.guards)&parent_writes).any())return nullptr;
        const bool cuts=guard!=pending&&body.sources[guard];
        const bool flat=word.calls==1;
        if(cuts&&!flat)return nullptr;

        auto proof=std::make_unique<AutonomousClock>();
        proof->console_owner=&plan;
        proof->pc=pc;
        proof->end=end;
        proof->guard=guard;
        proof->cuts=cuts;
        proof->paid_global=word.width;
        proof->flat_payload=flat;
        proof->payload_sources=body.sources;
        proof->payload_targets=body.targets;
        proof->shared=parent_writes&body_writes;
        proof->payload=&child_link(word,0);
        if(flat)for(auto i=pc+1;i+1<end;++i)proof->payload_rows.push_back(word.events[i].row);
        for(std::size_t i=0;i<word.events.size();++i){
            if(i==pc){
                auto paid=header;
                paid.variable[2][paid.size[2]++]=static_cast<unsigned long>(word.width);
                proof->controller_rows.push_back(paid);
            }else if(i<pc||i>=end)proof->controller_rows.push_back(word.events[i].row);
        }
        proof->paid_slice=hierarchy_clock::slice(proof->controller_rows,word.width+1,word.width);
        proof->controller=prepare_hierarchy_rows(word.width+1,proof->controller_rows);
        const auto& map=proof->controller.map;
        proof->paid=static_cast<std::size_t>(std::find(map.begin(),map.end(),word.width)-map.begin());
        plan.autonomous=std::move(proof);
        if(console)console->hierarchy_changed(plan);
        return plan.autonomous.get();
    }

    OrderedClocks* ordered_clocks(Word& word,HierarchyPlan& hierarchy){
        if(hierarchy.ordered_checked)return hierarchy.ordered.get();
        hierarchy.ordered_checked=true;
        const auto count=word.call_spans.size();
        if(count<2||count>8||word.width>hierarchy_lower::max_width||
           word.events.size()>hierarchy_clock::max_rows)return nullptr;
        using hierarchy_lower::footprint;
        hierarchy_lower::Atom controller,payload;
        std::vector<hierarchy_lower::Atom> atoms(count);
        for(std::size_t pc=0,i=0;pc<word.events.size();++pc){
            controller.merge(footprint(word.events[pc].row));
            if(!word.events[pc].kind)continue;
            const auto end=word.call_spans[i].second;
            for(auto at=pc+1;at+1<end;++at)if(word.events[at].kind!=2)
                atoms[i].merge(footprint(word.events[at].row));
            payload.merge(atoms[i++]);
            pc=end-1;
        }
        const auto reads=[](const auto& a){return a.sources|a.guards;};
        const auto writes=[](const auto& a){return a.sources|a.targets;};
        const auto interacts=[&](const auto& a,const auto& b){
            return ((reads(a)&writes(b))|(reads(b)&writes(a))).any();
        };
        if(interacts(controller,payload))return nullptr;

        std::vector<std::size_t> parent(count),group_of(count,pending);
        std::iota(parent.begin(),parent.end(),0);
        const auto find=[&](std::size_t i){
            while(parent[i]!=i){parent[i]=parent[parent[i]];i=parent[i];}
            return i;
        };
        for(std::size_t i=0;i<count;++i)for(std::size_t j=i+1;j<count;++j)
            if(interacts(atoms[i],atoms[j]))parent[find(j)]=find(i);
        auto plan=std::make_unique<OrderedClocks>();
        plan->calls.resize(count);
        plan->control_sources=controller.sources;
        plan->additive=controller.targets&payload.targets;
        for(std::size_t i=0;i<count;++i){
            const auto [pc,end]=word.call_spans[i];
            auto& clock=plan->calls[i];
            clock.payload=&child_link(word,i);
            clock.targets=atoms[i].targets;
            for(auto at=pc+1;at+1<end;++at){
                if(word.events[at].kind){clock.flat=false;break;}
                clock.rows.push_back(word.events[at].row);
            }
            if(!clock.flat)clock.rows.clear();
            auto& group=group_of[find(i)];
            if(group==pending){group=plan->groups.size();plan->groups.emplace_back();}
            plan->groups[group].calls.push_back(i);
        }
        hierarchy_lower::Bits previous;
        for(auto& group:plan->groups){
            hierarchy_lower::Bits coordinates,targets;
            const auto& first=*plan->calls[group.calls.front()].payload;
            bool identical=true;
            for(auto i:group.calls){
                const auto& child=*plan->calls[i].payload;
                identical&=child.recipe==first.recipe&&child.map==first.map;
                group.d0&=child.recipe->d0_complete;
                group.sources|=atoms[i].sources;
                group.writes|=writes(atoms[i]);
                coordinates|=atoms[i].touches();
                targets|=atoms[i].targets;
            }
            plan->additive|=targets&previous;
            previous|=targets;
            for(std::size_t v=0;v<word.width;++v)if(coordinates[v])group.coordinates.push_back(v);
            for(auto i:group.calls){
                auto& clock=plan->calls[i];
                if(!identical||i==group.calls.front()){
                    clock.paid_global=word.width+plan->paid.size();
                    plan->paid.push_back(clock.paid_global);
                }else clock.paid_global=plan->calls[group.calls.front()].paid_global;
            }
            if(identical)group.calls.resize(1);
        }
        for(std::size_t pc=0,i=0;pc<word.events.size();++pc){
            auto row=word.events[pc].row;
            if(word.events[pc].kind){
                const auto index=i++;
                row.variable[2][row.size[2]++]=static_cast<unsigned long>(plan->calls[index].paid_global);
                pc=word.call_spans[index].second-1;
            }
            plan->rows.push_back(row);
        }
        hierarchy.ordered=std::move(plan);
        if(console)console->hierarchy_changed(hierarchy);
        return hierarchy.ordered.get();
    }

    static Vector clock_input(const ChildPlan& child,const Vector& state){
        Vector values;
        values.reserve(child.map.size());
        for(auto v:child.map)if(v<state.size())values.push_back(state[v]);else values.emplace_back();
        return values;
    }

    static void clock_scatter(const ChildPlan& child,Vector& state,Vector output,
                              const hierarchy_lower::Bits* additive=nullptr){
        for(const auto& part:child.recipe->parts)for(auto v:part.word->owned){
            const auto local=part.map[v],global=child.map[local];
            if(global>=state.size())continue;
            if(additive&&(*additive)[global])mpz_add(state[global].v,state[global].v,output[local].v);
            else state[global]=std::move(output[local]);
        }
    }

    static Vector clock_payload_input(const ChildPlan& child,const hierarchy_lower::Bits& shared,const Vector& state){
        auto input=gather_child(child,state);
        for(std::size_t i=0;i<child.map.size();++i)if(shared[child.map[i]])mpz_set_ui(input[i].v,0);
        return input;
    }

    static Vector clock_payload_input(const AutonomousClock& plan,const Vector& state){
        return clock_payload_input(*plan.payload,plan.shared,state);
    }

    static std::size_t clock_local(const ChildPlan& plan,std::size_t variable){
        const auto found=std::find(plan.map.begin(),plan.map.end(),variable);
        return found==plan.map.end()?pending:static_cast<std::size_t>(found-plan.map.begin());
    }

    ChildPlan clock_project(const hierarchy_clock::Slice& slice){
        auto child=prepare_hierarchy_rows(slice.coordinates.size(),slice.rows);
        for(auto& v:child.map)v=slice.coordinates[v];
        return child;
    }

    Z clock_ticks(Engine& engine,AutonomousClock& plan,const Vector& state,mpz_srcptr horizon){
        if(!mpz_sgn(horizon))return Z();
        if(!plan.paid_only.recipe){
            plan.paid_only=clock_project(plan.paid_slice);
            plan.paid_local=clock_local(plan.paid_only,plan.paid_global);
            clock_changed(plan);
        }
        auto output=engine.apply_analyzed(plan.paid_only.recipe->id,clock_input(plan.paid_only,state),horizon);
        return std::move(output[plan.paid_local]);
    }

    AutonomousClock::Observation clock_observe(AutonomousClock& plan,const Vector& state,std::size_t stop){
        if(!plan.flat_payload)return {*plan.payload,clock_local(*plan.payload,stop)};
        const auto known=plan.observations.find(stop);
        if(known!=plan.observations.end())return known->second;
        const auto projection=hierarchy_clock::slice(plan.payload_rows,state.size(),stop);
        auto child=clock_project(projection);
        const auto variable=clock_local(child,stop);
        AutonomousClock::Observation observation{std::move(child),variable};
        if(plan.observations.size()<8){
            plan.observations.emplace(stop,observation);
            clock_changed(plan);
        }
        return observation;
    }

    std::optional<BoundedZero> clock_cross(Engine& engine,AutonomousClock& plan,const Vector& state,
                                          mpz_srcptr horizon,mpz_srcptr tick){
        if(!mpz_sgn(tick))return BoundedZero{BoundedStatus::found,{}};
        if(auto date=hierarchy_clock::threshold_ray(plan.paid_slice,state,horizon,tick,numeric_row))return date;
        if(plan.paid_slice.d0&&mpz_cmp_ui(horizon,1ul<<18)>0)
            if(const auto clock=hierarchy_clock::quadratic_clock(plan.paid_slice,state,numeric_row))
                return clock->cross(horizon,tick);
        if(!plan.threshold.recipe){
            auto rows=plan.paid_slice.rows;
            // The private budget observes the first root boundary at or above tick.
            const auto paid=plan.paid_slice.observed,budget=plan.paid_slice.coordinates.size();
            rows.push_back(hierarchy_lower::row({paid,budget},{},{}));
            rows.push_back(hierarchy_lower::row({paid},{},{}));
            plan.threshold=prepare_hierarchy_rows(budget+1,rows);
            plan.budget=clock_local(plan.threshold,budget);
            for(auto& v:plan.threshold.map)v=v==budget?pending:plan.paid_slice.coordinates[v];
            clock_changed(plan);
        }
        const auto& recipe=*plan.threshold.recipe;
        auto input=clock_input(plan.threshold,state);
        mpz_set(input[plan.budget].v,tick);
        const auto owner=recipe.owner(plan.budget);
        const auto& part=recipe.parts[owner.part];
        if(part.word->supported()||mpz_cmp_ui(horizon,256)<=0)
            return engine.first_zero_known_until_from_state(recipe.id,input,horizon,plan.budget);
        if(part.word->width>32||part.word->rows().size()>64)return std::nullopt;
        l0_dynamic::Limits budget;
        budget.work=32768;
        budget.max_jumps=32;
        auto proof=l0_dynamic::advance(part.word->rows(),gather_part(part,input),horizon,owner.local,true,budget);
        if(!proof.complete)return std::nullopt;
        const auto status=proof.status==l0_dynamic::Status::found?BoundedStatus::found:
                          proof.status==l0_dynamic::Status::never?BoundedStatus::never:BoundedStatus::up_to;
        if(status==BoundedStatus::up_to&&mpz_cmp(proof.steps.v,horizon))return std::nullopt;
        return BoundedZero{status,std::move(proof.steps)};
    }

    std::optional<hierarchy_accel::Support> nested_clock_orbit(const AutonomousClock& clock,
                                                                   const Vector& state,std::size_t observed){
        const auto& payload=*clock.payload;
        const auto owner=payload.recipe->owner(clock_local(payload,observed));
        if(owner.part==pending)return std::nullopt;
        const auto& part=payload.recipe->parts[owner.part];
        auto entry=gather_part(part,gather_child(payload,state));
        auto& word=*part.word;
        if(!word.calls)return hierarchy_clock::orbit(
            hierarchy_clock::slice(word.rows(),word.width,owner.local),entry,numeric_row);
        if(word.width>32||word.event_count()>128)return std::nullopt;
        const auto& plan=hierarchy_plan(word,console.get());
        const auto projection=hierarchy_accel::project(word.width,word.events,0,word.events.size());
        auto work=8192ul;
        const auto pass=[&](auto&& self,std::size_t first,std::size_t last,Vector& values)->bool{
            for(auto pc=first;pc<last;++pc){
                if(!work)return false;
                --work;
                const auto& event=word.events[pc];
                if(!event.kind){numeric_row(event.row,values);continue;}
                const auto& row=event.row;
                const auto end=plan.next[pc];
                const auto guard=row.size[1]?row.variable[1][0]:pending;
                auto& timer=values[row.variable[0][0]];
                if(!zero(timer)&&(guard==pending||!zero(values[guard]))){
                    if(mpz_cmp_ui(timer.v,work)>0)return false;
                    const auto limit=mpz_get_ui(timer.v);
                    unsigned long count=0;
                    do{
                        if(!self(self,pc+1,end-1,values))return false;
                        ++count;
                    }while(count<limit&&(guard==pending||!zero(values[guard])));
                    mpz_sub_ui(timer.v,timer.v,count);
                    if(row.size[2])mpz_add_ui(values[row.variable[2][0]].v,values[row.variable[2][0]].v,count);
                }
                pc=end-1;
            }
            return true;
        };
        const auto key=[&](Vector& values){
            for(auto v:projection.readers)if(mpz_sizeinbase(values[v].v,2)>1024)return false;
            for(auto v:projection.observers)if(v!=owner.local)
                mpz_set_ui(values[v].v,std::find(projection.guards.begin(),projection.guards.end(),v)!=
                           projection.guards.end()&&!zero(values[v])?1ul:0ul);
            return true;
        };
        if(!key(entry))return std::nullopt;
        auto checkpoint=entry;
        hierarchy_accel::Support route{0,{zero(entry[owner.local])}};
        unsigned power=1;
        for(unsigned at=1;at<=128;++at){
            if(!pass(pass,0,word.events.size(),entry)||!key(entry))return std::nullopt;
            if(hierarchy_clock::equal(checkpoint,entry))return route;
            route.zero.push_back(zero(entry[owner.local]));
            if(at-route.prefix==power){
                checkpoint=entry;
                route.prefix=at;
                power*=2;
            }
        }
        return std::nullopt;
    }

    std::optional<hierarchy_accel::Support> clock_orbit(const AutonomousClock& plan,const Vector& state,
                                                              std::size_t observed){
        const auto& payload=*plan.payload;
        const auto local=clock_local(payload,observed);
        if(local!=pending){
            const auto owner=payload.recipe->owner(local);
            if(owner.part!=pending){
                if(const auto resident=resident_d0(payload.recipe->parts[owner.part],
                    [&](std::size_t v)->const Z&{return state[payload.map[v]];}))
                    if(auto route=resident->orbit(owner.local))return route;
            }
        }
        if(!plan.flat_payload)return nested_clock_orbit(plan,state,observed);
        const auto projection=hierarchy_clock::slice(plan.payload_rows,state.size(),observed);
        return hierarchy_clock::orbit(projection,state,numeric_row);
    }

    std::optional<BoundedZero> clock_child_date(Engine& engine,const AutonomousClock& plan,const Vector& state,
                std::size_t observed,const std::optional<hierarchy_accel::Support>& orbit){
        if(orbit){
            const auto found=std::find(orbit->zero.begin(),orbit->zero.end(),true);
            if(found==orbit->zero.end())return BoundedZero{BoundedStatus::never,{}};
            return BoundedZero{BoundedStatus::found,size_number(static_cast<std::size_t>(found-orbit->zero.begin()))};
        }
        const auto& payload=*plan.payload;
        const auto variable=clock_local(payload,observed);
        if(variable==pending)return BoundedZero{BoundedStatus::never,{}};
        const auto owner=payload.recipe->owner(variable);
        if(owner.part==pending)return BoundedZero{BoundedStatus::never,{}};
        const auto& part=payload.recipe->parts[owner.part];
        if(!part.word->calls&&!part.word->deltas){
            if(const auto resident=resident_d0(part,[&](std::size_t v)->const Z&{return state[payload.map[v]];}))
                return resident->first_zero(owner.local);
            return std::nullopt;
        }
        const auto input=clock_payload_input(plan,state);
        if(part.word->calls){
            auto& word=*part.word;
            auto* nested=autonomous_clock(word,hierarchy_plan(word,console.get()));
            if(!nested||nested->cuts||!nested->payload_sources[owner.local]||nested->payload_targets[owner.local])
                return std::nullopt;
            const auto entry=gather_part(part,input);
            auto first=clock_child_date(engine,*nested,entry,owner.local,std::nullopt);
            if(!first)if(const auto route=clock_orbit(*nested,entry,owner.local))
                first=clock_child_date(engine,*nested,entry,owner.local,route);
            if(!first||first->status!=BoundedStatus::found)return first;
            const auto boundary=clock_cross(engine,*nested,entry,first->steps.v,first->steps.v);
            if(boundary&&boundary->status!=BoundedStatus::up_to)return boundary;
            return std::nullopt;
        }
        if(part.word->supported())return engine.first_zero_global(payload.recipe->id,input,variable);
        if(part.word->width>32||part.word->rows().size()>64)return std::nullopt;
        l0_dynamic::Limits budget;
        budget.work=16384;
        budget.max_jumps=16;
        auto proof=l0_dynamic::advance(part.word->rows(),gather_part(part,input),nullptr,owner.local,true,budget);
        if(!proof.complete||proof.status==l0_dynamic::Status::up_to)return std::nullopt;
        return BoundedZero{proof.status==l0_dynamic::Status::found?BoundedStatus::found:BoundedStatus::never,
                           std::move(proof.steps)};
    }

    std::optional<BoundedZero> clock_cut(Engine& engine,AutonomousClock& plan,const Vector& state,
                                        mpz_srcptr horizon){
        if(!plan.cuts||zero(state[plan.guard]))return BoundedZero{BoundedStatus::never,{}};
        if(auto date=clock_child_date(engine,plan,state,plan.guard,std::nullopt))return date;
        const auto orbit=clock_orbit(plan,state,plan.guard);
        if(orbit)return clock_child_date(engine,plan,state,plan.guard,orbit);
        // A short bounded child proof is enough when the controller never pays more.
        const Z limit(128ul);
        const auto& payload=*plan.payload;
        const auto variable=clock_local(payload,plan.guard);
        auto date=child_guard_date(engine,*payload.recipe,state,limit.v,variable,&payload.map);
        if(date.status!=BoundedStatus::up_to)return date;
        const auto more=clock_cross(engine,plan,state,horizon,Z(129ul).v);
        if(!more||more->status==BoundedStatus::found)return std::nullopt;
        return date;
    }

    std::optional<BoundedZero> clock_sample(Engine& engine,AutonomousClock& plan,const Vector& state,
                std::size_t stop,mpz_srcptr horizon,const std::optional<hierarchy_accel::Support>& orbit){
        if(!mpz_sgn(horizon))return BoundedZero{};
        if(orbit){
            if(!plan.paid_slice.d0&&mpz_cmp_ui(horizon,256)>=0)
                if(auto date=hierarchy_clock::sample_ray(plan.paid_slice,state,*orbit,horizon,numeric_row))return date;
            const auto sampled=plan.paid_slice.d0?hierarchy_clock::sample_d0(plan.paid_slice,state,*orbit,horizon):
                hierarchy_clock::sample_numeric(plan.paid_slice,state,*orbit,horizon,numeric_row);
            if(sampled)return sampled;
        }
        const bool absorbing=!plan.payload_targets[stop];
        if(absorbing){
            auto first=clock_child_date(engine,plan,state,stop,orbit);
            if(!first&&!orbit){
                const auto projected=clock_orbit(plan,state,stop);
                if(projected)first=clock_child_date(engine,plan,state,stop,projected);
            }
            if(first){
                if(first->status==BoundedStatus::never)return first;
                if(auto root=clock_cross(engine,plan,state,horizon,first->steps.v))return root;
            }
        }
        const auto bounded=std::min<std::size_t>(1u<<18,(1u<<22)/std::max<std::size_t>(1,plan.paid_slice.rows.size()));
        std::optional<Z> endpoint;
        std::optional<hierarchy_clock::QuadraticClock> quadratic;
        if(compare_size(horizon,bounded)>0){
            endpoint=hierarchy_clock::affine_endpoint(plan.paid_slice,state,horizon,numeric_row);
            if(!endpoint&&plan.paid_slice.d0){
                quadratic=hierarchy_clock::quadratic_clock(plan.paid_slice,state,numeric_row);
                if(quadratic)endpoint=quadratic->at(horizon);
            }
            if(!endpoint){
                // Do not materialize an enormous paid endpoint after a bounded sampler declines.
                const auto more=clock_cross(engine,plan,state,horizon,Z(129ul).v);
                if(!more||more->status==BoundedStatus::found)return std::nullopt;
            }
        }
        const auto limit=endpoint?std::move(*endpoint):clock_ticks(engine,plan,state,horizon);
        if(zero(limit))return BoundedZero{BoundedStatus::up_to,copy(horizon)};
        const auto observation=clock_observe(plan,state,stop);
        auto input=gather_child(observation.child,state);
        Z prior,tick;
        for(unsigned attempt=0;attempt<5;++attempt){
            Z length;
            mpz_sub(length.v,limit.v,tick.v);
            const auto date=engine.first_zero_known_until_from_state(observation.child.recipe->id,input,length.v,observation.variable);
            if(date.status!=BoundedStatus::found)
                return BoundedZero{date.status==BoundedStatus::never&&zero(tick)?BoundedStatus::never:BoundedStatus::up_to,
                                   copy(horizon)};
            Z wanted;
            mpz_add(wanted.v,tick.v,date.steps.v);
            std::optional<BoundedZero> root=quadratic?std::optional<BoundedZero>(quadratic->cross(horizon,wanted.v)):
                clock_cross(engine,plan,state,horizon,wanted.v);
            if(!root){
                auto left=prior,right=copy(horizon);
                while(true){
                    Z middle;
                    mpz_add(middle.v,left.v,right.v);
                    mpz_fdiv_q_2exp(middle.v,middle.v,1);
                    if(!mpz_cmp(middle.v,left.v))break;
                    if(mpz_cmp(clock_ticks(engine,plan,state,middle.v).v,wanted.v)<0)left=std::move(middle);
                    else right=std::move(middle);
                }
                root=BoundedZero{BoundedStatus::found,std::move(right)};
            }
            if(root->status!=BoundedStatus::found)return root;
            const auto actual=quadratic?quadratic->at(root->steps.v):clock_ticks(engine,plan,state,root->steps.v);
            if(absorbing||!mpz_cmp(actual.v,wanted.v))return root;
            mpz_sub(length.v,actual.v,tick.v);
            input=engine.apply_analyzed(observation.child.recipe->id,input,length.v);
            if(zero(input[observation.variable]))return root;
            if(!mpz_cmp(actual.v,limit.v))return BoundedZero{BoundedStatus::up_to,copy(horizon)};
            prior=std::move(root->steps);
            tick=actual;
        }
        // A missed internal zero alone never certifies absence at later root samples.
        return std::nullopt;
    }

    std::optional<bool> clock_zero_at(Engine& engine,const AutonomousClock& plan,const Vector& state,
                std::size_t stop,mpz_srcptr tick,const std::optional<hierarchy_accel::Support>& orbit){
        if(orbit)return hierarchy_clock::zero_at(*orbit,tick);
        if(!plan.payload_targets[stop]){
            if(auto date=clock_child_date(engine,plan,state,stop,orbit))
                return date->status==BoundedStatus::found&&mpz_cmp(date->steps.v,tick)<=0;
            if(const auto absorbing=clock_orbit(plan,state,stop))return hierarchy_clock::zero_at(*absorbing,tick);
        }
        return std::nullopt;
    }

    std::optional<ExactEvaluation> run_autonomous_clock(Engine& engine,Word& word,HierarchyPlan& hierarchy,
                const Vector& state,mpz_srcptr horizon,std::size_t stop,bool dates,bool* never){
        auto* proof=autonomous_clock(word,hierarchy);
        if(!proof)return std::nullopt;
        auto& plan=*proof;
        const auto cut=clock_cut(engine,plan,state,horizon);
        if(!cut)return std::nullopt;
        Z prefix=copy(horizon);
        std::optional<Z> crossing;
        if(cut->status==BoundedStatus::found){
            const auto root=clock_cross(engine,plan,state,horizon,cut->steps.v);
            if(!root)return std::nullopt;
            if(root->status==BoundedStatus::found){
                crossing=root->steps;
                mpz_sub_ui(prefix.v,crossing->v,1);
            }
        }
        const bool observed=stop!=pending;
        const bool payload_stop=observed&&plan.payload_sources[stop]&&!plan.shared[stop];
        const auto control_stop=clock_local(plan.controller,stop);
        std::optional<hierarchy_accel::Support> orbit;
        ExactEvaluation result;
        result.steps=copy(horizon);
        const auto found=[&](const Z& date){
            result.steps=result.first_zero=date;
            result.terminated=result.has_first_zero=true;
        };
        const auto payload=[&](Vector& output,mpz_srcptr paid){
            if(mpz_sgn(paid))clock_scatter(*plan.payload,output,
                engine.apply_analyzed(plan.payload->recipe->id,clock_payload_input(plan,state),paid),&plan.shared);
        };
        if(observed&&mpz_sgn(prefix.v)){
            std::optional<BoundedZero> date;
            if(payload_stop){
                if(plan.payload_targets[stop])orbit=clock_orbit(plan,state,stop);
                date=clock_sample(engine,plan,state,stop,prefix.v,orbit);
            }else if(control_stop!=pending&&!plan.shared[stop])
                date=engine.first_zero_known_until_from_state(plan.controller.recipe->id,clock_input(plan.controller,state),prefix.v,control_stop);
            else date=BoundedZero{BoundedStatus::never,{}};
            if(!date)return std::nullopt;
            if(date->status==BoundedStatus::found)found(date->steps);
            else if(never&&date->status==BoundedStatus::never&&cut->status==BoundedStatus::never)*never=true;
        }
        if(!crossing||result.terminated){
            if(!dates){
                auto output=engine.apply_analyzed(plan.controller.recipe->id,clock_input(plan.controller,state),result.steps.v);
                auto paid=std::move(output[plan.paid]);
                result.values=state;
                clock_scatter(plan.controller,result.values,std::move(output));
                payload(result.values,paid.v);
            }
            return result;
        }
        if(dates&&payload_stop){
            // Beyond the cut the payload is frozen. Only its exact cut boundary matters.
            const auto empty=stop==plan.guard?std::optional<bool>(true):clock_zero_at(engine,plan,state,stop,cut->steps.v,orbit);
            if(!empty)return std::nullopt;
            if(*empty)found(*crossing);
            else if(never)*never=true;
            return result;
        }

        auto output=engine.apply_analyzed(plan.controller.recipe->id,clock_input(plan.controller,state),prefix.v);
        Z debit;
        mpz_sub(debit.v,cut->steps.v,output[plan.paid].v);
        if(mpz_sgn(debit.v)<=0)return std::nullopt;
        result.values=state;
        clock_scatter(plan.controller,result.values,std::move(output));
        // Replay the original root pass which straddles the child guard cut.
        for(std::size_t pc=0;pc<plan.pc;++pc)numeric_row(word.events[pc].row,result.values);
        const auto& header=word.events[plan.pc].row;
        auto& timer=result.values[header.variable[0][0]];
        if(mpz_cmp(timer.v,debit.v)<0||zero(result.values[plan.guard]))return std::nullopt;
        mpz_sub(timer.v,timer.v,debit.v);
        if(header.size[2]){
            auto& counter=result.values[header.variable[2][0]];
            mpz_add(counter.v,counter.v,debit.v);
        }
        mpz_set_ui(result.values[plan.guard].v,0);
        for(auto pc=plan.end;pc<word.events.size();++pc)numeric_row(word.events[pc].row,result.values);
        if(!dates)payload(result.values,cut->steps.v);
        if(observed&&zero(result.values[stop])){found(*crossing);return result;}

        Z remaining;
        mpz_sub(remaining.v,horizon,crossing->v);
        if(zero(remaining))return result;
        if(!plan.idle_checked){
            plan.idle_checked=true;
            auto rows=plan.controller_rows;
            rows.erase(rows.begin()+static_cast<std::ptrdiff_t>(plan.pc));
            if(!rows.empty()){
                plan.idle=prepare_hierarchy_rows(word.width,rows);
                clock_changed(plan);
            }
        }
        const auto& idle=plan.idle;
        if(!idle.recipe){if(never&&observed)*never=true;return result;}
        auto input=gather_child(idle,result.values);
        const auto idle_stop=clock_local(idle,stop);
        if(idle_stop!=pending){
            auto date=engine.first_zero_known_until_from_state(idle.recipe->id,input,remaining.v,idle_stop);
            if(date.status==BoundedStatus::found){
                remaining=date.steps;
                mpz_add(date.steps.v,date.steps.v,crossing->v);
                found(date.steps);
            }else if(never&&date.status==BoundedStatus::never)*never=true;
        }else if(never&&observed)*never=true;
        if(!dates)clock_scatter(idle,result.values,engine.apply_analyzed(idle.recipe->id,input,remaining.v));
        return result;
    }

    static bool rearmed_d0_shape(const Word& word){
        if(word.calls!=1||word.deltas||word.width>64||word.events.size()>256)return false;
        const auto [call,end]=word.call_spans[0];
        const auto& header=word.events[call].row;
        if(!header.size[1]||end-call<3||end-call==word.events.size())return false;
        const auto timer=header.variable[0][0],guard=header.variable[1][0];
        const auto counter=header.size[2]?header.variable[2][0]:pending;
        bool consumes=false,rearms=false;
        for(std::size_t pc=0;pc<word.events.size();++pc){
            if(call<pc&&pc+1<end)consumes|=word.events[pc].row.variable[0][0]==guard;
            if(pc>=call&&pc<end)continue;
            const auto& row=word.events[pc].row;
            for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i){
                const auto coordinate=row.variable[role][i];
                if(coordinate==timer||coordinate==counter)return false;
                rearms|=role==2&&coordinate==guard;
            }
        }
        return consumes&&rearms;
    }

    static void rearmed_d0_rows(const Word& word,std::size_t begin,std::size_t end,std::uint64_t& mask,
                                std::size_t* fanout=nullptr,std::vector<pid_row>* frozen=nullptr){
        for(auto pc=begin;pc<end;++pc){
            auto row=word.events[pc].row;
            const auto source=std::uint64_t(1)<<row.variable[0][0];
            auto required=source;
            for(unsigned i=0;i<row.size[1];++i)required|=std::uint64_t(1)<<row.variable[1][i];
            if((mask&required)!=required)continue;
            mask^=source;
            for(unsigned i=0;i<row.size[2];++i)mask|=std::uint64_t(1)<<row.variable[2][i];
            if(fanout)*fanout+=row.size[2]==2;
            if(frozen){row.size[1]=0;frozen->push_back(row);}
        }
    }

    RearmedD0Guard::Variant rearmed_d0_face(const Word& word,std::uint64_t initial){
        const auto [call,end]=word.call_spans[0];
        const auto guard_index=word.events[call].row.variable[1][0];
        const auto guard=std::uint64_t(1)<<guard_index;
        auto maximum=(8192-(call+word.events.size()-end))/(end-call-2);
        auto mask=initial;
        RearmedD0Guard::Variant variant;
        rearmed_d0_rows(word,0,call,mask,&variant.fanout);
        if(!(mask&guard))return {};
        if(const auto linked=word.children.find(0);linked!=word.children.end()){
            const auto& child=linked->second;
            const auto watch=clock_local(child,guard_index);
            if(watch!=pending){
                const auto owner=child.recipe->owner(watch);
                if(owner.part!=pending){
                    const Z yes(1ul),no;
                    const auto value=[&](std::size_t v)->const Z&{return mask>>child.map[v]&1?yes:no;};
                    if(const auto resident=resident_d0(child.recipe->parts[owner.part],value))
                        if(const auto date=resident->first_zero(owner.local)){
                            if(date->status==BoundedStatus::never||compare_size(date->steps.v,maximum)>0)return {};
                            maximum=size_value(date->steps);
                        }
                }
            }
        }
        auto checkpoint=mask;
        unsigned long period=0,span=1;
        for(unsigned long cutoff=1;cutoff<=maximum;++cutoff){
            rearmed_d0_rows(word,call+1,end-1,mask,&variant.fanout);
            if(!(mask&guard)){
                rearmed_d0_rows(word,end,word.events.size(),mask,&variant.fanout);
                if(mask!=initial)return {};
                variant.cutoff=cutoff;
                return variant;
            }
            if(mask==checkpoint)return {};
            if(++period==span){checkpoint=mask;period=0;span*=2;}
        }
        return {};
    }

    static bool rearmed_d0_budget(const Word& word,const Vector& state,const RearmedD0Guard::Variant& variant,
                                  const Z& rounds,unsigned long partial,mpz_srcptr horizon){
        if(!numeric_limit::bits)return true;
        const auto width=word.width;
        // Each live fanout can at most double the mass of all coordinates.
        // The same bound protects intermediate states and matrix powers.
        const auto limit=std::min<std::size_t>(numeric_limit::bits,numeric_limit::aggregate_bits/(width*width));
        std::size_t maximum=1;
        for(const auto& value:state)maximum=std::max(maximum,mpz_sizeinbase(value.v,2));
        for(auto n=width-1;n;n>>=1)++maximum;
        const auto [call,end]=word.call_spans[0];
        std::size_t root_fanout=0;
        for(std::size_t pc=0;pc<word.events.size();++pc)
            if(pc<call||pc>=end)root_fanout+=word.events[pc].row.size[2]==2;
        if(partial)maximum+=variant.fanout+root_fanout;
        if(maximum>limit)return false;
        if(variant.fanout){
            if(compare_size(rounds.v,(limit-maximum)/variant.fanout)>0)return false;
            maximum+=size_value(rounds)*variant.fanout;
        }
        if(!root_fanout)return true;
        Z idle;
        mpz_sub(idle.v,horizon,rounds.v);
        if(partial)mpz_sub_ui(idle.v,idle.v,1);
        return compare_size(idle.v,(limit-maximum)/root_fanout)<=0;
    }

    std::optional<ExactEvaluation> run_rearmed_d0(Engine& engine,Word& word,HierarchyPlan& plan,
            const Vector& state,mpz_srcptr horizon,std::size_t stop,bool dates,bool* never){
        if(!plan.rearmed_d0_checked){
            if(rearmed_d0_shape(word)){
                plan.rearmed_d0=std::make_unique<RearmedD0Guard>();
                if(console)console->hierarchy_changed(plan);
            }
            plan.rearmed_d0_checked=true;
        }
        if(!plan.rearmed_d0)return std::nullopt;
        const auto [call,end]=word.call_spans[0];
        const auto& header=word.events[call].row;
        const std::size_t timer=header.variable[0][0],counter=header.size[2]?header.variable[2][0]:pending;
        if(mpz_cmp_ui(state[timer].v,8)<0)return std::nullopt;
        auto mask=hierarchy_clock::support(state)&~(std::uint64_t(1)<<timer);
        if(counter!=pending)mask&=~(std::uint64_t(1)<<counter);
        auto& plan_guard=*plan.rearmed_d0;
        auto& variants=plan_guard.variants;
        auto candidate=variants.find(mask);
        if(candidate==variants.end()){
            if(variants.size()>=8)return std::nullopt;
            candidate=variants.emplace(mask,rearmed_d0_face(word,mask)).first;
            if(console)console->hierarchy_changed(plan);
        }
        auto& variant=candidate->second;
        if(!variant.cutoff)return std::nullopt;
        Z rounds;
        auto partial=mpz_fdiv_q_ui(rounds.v,state[timer].v,variant.cutoff);
        if(mpz_cmp_ui(rounds.v,8)<0)return std::nullopt;
        if(mpz_cmp(rounds.v,horizon)>=0){mpz_set(rounds.v,horizon);partial=0;}
        if(!dates&&!rearmed_d0_budget(word,state,variant,rounds,partial,horizon))return std::nullopt;

        ExactEvaluation out;
        out.steps=copy(horizon);
        if(!dates){
            if(!variant.frozen.recipe){
                std::vector<pid_row> rows;
                auto support=mask;
                rearmed_d0_rows(word,0,call,support,nullptr,&rows);
                for(unsigned long i=0;i<variant.cutoff;++i)
                    rearmed_d0_rows(word,call+1,end-1,support,nullptr,&rows);
                rearmed_d0_rows(word,end,word.events.size(),support,nullptr,&rows);
                variant.frozen=prepare_hierarchy_rows(word.width,rows);
                if(console)console->hierarchy_changed(plan);
            }
            const auto& frozen=variant.frozen;
            out.values=state;
            scatter_child(frozen,out.values,engine.apply_analyzed(frozen.recipe->id,gather_child(frozen,state),rounds.v));
        }
        Z paid,left;
        mpz_mul_ui(paid.v,rounds.v,variant.cutoff);
        mpz_sub(left.v,state[timer].v,paid.v);
        Z remaining;
        mpz_sub(remaining.v,horizon,rounds.v);
        const auto publish_controls=[&](){
            if(dates)return;
            out.values[timer]=left;
            if(counter!=pending)mpz_add(out.values[counter].v,state[counter].v,paid.v);
        };
        const auto observed_zero=[&](){
            if(stop==pending||stop==counter)return false;
            return stop==timer?zero(left):!(mask>>stop&1);
        };
        const auto found=[&](const Z& date){out.steps=out.first_zero=date;out.terminated=out.has_first_zero=true;};
        if(partial){
            // This one call runs fewer than the known first guard-zero date.
            if(dates){
                rearmed_d0_rows(word,0,call,mask);
                for(unsigned long i=0;i<partial;++i)rearmed_d0_rows(word,call+1,end-1,mask);
                rearmed_d0_rows(word,end,word.events.size(),mask);
            }else{
                for(std::size_t pc=0;pc<call;++pc)numeric_row(word.events[pc].row,out.values);
                const auto& child=child_link(word,0);
                const Z length(partial);
                scatter_child(child,out.values,engine.apply_analyzed(child.recipe->id,gather_child(child,out.values),length.v));
                for(auto pc=end;pc<word.events.size();++pc)numeric_row(word.events[pc].row,out.values);
                mask=hierarchy_clock::support(out.values);
            }
            mpz_add_ui(paid.v,paid.v,partial);
            mpz_set_ui(left.v,0);
            mpz_add_ui(rounds.v,rounds.v,1);
            mpz_sub_ui(remaining.v,remaining.v,1);
        }
        publish_controls();
        if(observed_zero()){found(rounds);return out;}
        if(zero(remaining))return out;

        // Once the private timer is exhausted the original ordinary rows
        // continue without the child, including any later STOP in that tail.
        auto& idle=plan_guard.idle;
        if(!idle.recipe){
            std::vector<pid_row> rows;
            for(std::size_t pc=0;pc<word.events.size();++pc)
                if(pc<call||pc>=end)rows.push_back(word.events[pc].row);
            idle=prepare_hierarchy_rows(word.width,rows);
            if(console)console->hierarchy_changed(plan);
        }
        Vector local;
        if(dates){
            local.resize(idle.map.size());
            for(std::size_t i=0;i<idle.map.size();++i)mpz_set_ui(local[i].v,mask>>idle.map[i]&1);
        }else local=gather_child(idle,out.values);
        const auto watch=clock_local(idle,stop);
        if(watch==pending){if(never&&stop!=pending)*never=true;}
        else{
            auto date=engine.first_zero_known_until_from_state(idle.recipe->id,local,remaining.v,watch);
            if(date.status==BoundedStatus::found){
                remaining=date.steps;
                mpz_add(date.steps.v,date.steps.v,rounds.v);
                found(date.steps);
            }else if(never&&date.status==BoundedStatus::never)*never=true;
        }
        if(!dates)scatter_child(idle,out.values,engine.apply_analyzed(idle.recipe->id,local,remaining.v));
        return out;
    }

    static std::size_t quota_phase(const hierarchy_clock::QuotaOrbit& orbit,std::size_t pass){
        if(pass<orbit.ticks.size())return pass;
        return orbit.prefix+(pass-orbit.prefix)%(orbit.ticks.size()-orbit.prefix);
    }

    static const Z& quota_at(const hierarchy_clock::QuotaOrbit& orbit,const OrderedClocks::Call& clock,
                            std::size_t pass){
        return orbit.ticks[quota_phase(orbit,pass)][clock.quota];
    }

    static void ordered_mask(Engine& engine,const ChildPlan& child,Z& mask,mpz_srcptr steps){
        Z local;
        for(std::size_t i=0;i<child.map.size();++i)if(tstbit(mask.v,child.map[i]))setbit(local.v,i);
        auto output=engine.mask_after_analyzed(child.recipe->id,local.v,steps);
        for(const auto& part:child.recipe->parts)for(auto v:part.word->owned){
            const auto i=part.map[v],global=child.map[i];
            if(tstbit(output.v,i))setbit(mask.v,global);
            else clearbit(mask.v,global);
        }
    }

    Matrix ordered_matrix(Engine& engine,const ChildPlan& child,const Z& mask,mpz_srcptr steps,
                          std::size_t width,const std::vector<std::size_t>& local){
        auto result=identity(width);
        for(const auto& part:child.recipe->parts){
            Z support;
            for(std::size_t i=0;i<part.map.size();++i)if(tstbit(mask.v,child.map[part.map[i]]))setbit(support.v,i);
            if(std::none_of(part.word->owned.begin(),part.word->owned.end(),
                            [&](auto i){return tstbit(support.v,i);}))continue;
            auto block=engine.power_for(engine.prepare_word(part.word->id),support.v,steps);
            for(auto i:part.word->owned){
                const auto row=local[child.map[part.map[i]]]*width;
                mpz_set_ui(result.a[row+local[child.map[part.map[i]]]].v,0);
                for(std::size_t j=0;j<part.map.size();++j)
                    result.a[row+local[child.map[part.map[j]]]]=std::move(block.a[i*block.n+j]);
            }
        }
        return result;
    }

    std::optional<ExactEvaluation> ordered_d0(Engine& engine,const OrderedClocks& plan,
            const OrderedClocks::Group& group,const hierarchy_clock::QuotaOrbit& quotas,
            const Vector& state,mpz_srcptr horizon,std::size_t stop,bool dates){
        ExactEvaluation result;
        result.steps=copy(horizon);
        std::vector<Z> masks;
        Z mask;
        for(auto v:group.coordinates)if(!plan.additive[v]&&!zero(state[v]))setbit(mask.v,v);
        std::map<std::pair<std::size_t,std::string>,std::size_t> seen;
        std::size_t cycle=0;
        const auto budget=std::min<std::size_t>(1024,4096/group.calls.size());
        for(std::size_t at=0;compare_size(horizon,at)>0;++at){
            const auto [previous,fresh]=seen.emplace(std::make_pair(quota_phase(quotas,at),mask_key(mask.v)),at);
            if(!fresh){cycle=at-previous->second;break;}
            if(at==budget)return std::nullopt;
            masks.push_back(mask);
            for(auto i:group.calls){
                const auto& clock=plan.calls[i];
                const auto& ticks=quota_at(quotas,clock,at);
                if(!zero(ticks))ordered_mask(engine,*clock.payload,mask,ticks.v);
            }
            if(stop!=pending&&!tstbit(mask.v,stop)){
                result.steps=result.first_zero=size_number(at+1);
                result.terminated=result.has_first_zero=true;
                break;
            }
        }
        if(dates)return result;
        result.values=state;
        for(auto v:group.coordinates)if(plan.additive[v])mpz_set_ui(result.values[v].v,0);
        const auto pass=[&](std::size_t at){
            for(auto i:group.calls){
                const auto& clock=plan.calls[i];
                const auto& ticks=quota_at(quotas,clock,at);
                if(!zero(ticks)){
                    const auto& child=*clock.payload;
                    clock_scatter(child,result.values,
                        engine.apply_analyzed(child.recipe->id,gather_child(child,result.values),ticks.v));
                }
            }
        };
        if(!cycle||compare_size(result.steps.v,masks.size())<=0){
            const auto count=size_value(result.steps);
            for(std::size_t at=0;at<count;++at)pass(at);
            return result;
        }
        const auto width=group.coordinates.size();
        if(width>32||cycle*group.calls.size()>256)return std::nullopt;
        const auto prefix=masks.size()-cycle;
        for(std::size_t at=0;at<prefix;++at)pass(at);
        auto block=identity(width);
        std::vector<std::size_t> local(state.size(),pending);
        for(std::size_t i=0;i<width;++i)local[group.coordinates[i]]=i;
        for(std::size_t at=prefix;at<masks.size();++at){
            auto current=masks[at];
            for(auto i:group.calls){
                const auto& clock=plan.calls[i];
                const auto& ticks=quota_at(quotas,clock,at);
                if(zero(ticks))continue;
                const auto& child=*clock.payload;
                block=multiply(ordered_matrix(engine,child,current,ticks.v,width,local),block);
                ordered_mask(engine,child,current,ticks.v);
            }
        }
        auto remaining=copy(result.steps.v);
        subtract_size(remaining.v,remaining.v,prefix);
        Z repeats;
        const auto tail=mpz_fdiv_q_ui(repeats.v,remaining.v,static_cast<unsigned long>(cycle));
        Vector input;
        input.reserve(width);
        for(auto v:group.coordinates)input.push_back(result.values[v]);
        auto output=apply_numeric(*intern(std::move(block)),input,repeats.v);
        for(std::size_t i=0;i<width;++i)result.values[group.coordinates[i]]=std::move(output[i]);
        for(std::size_t i=0;i<tail;++i)pass(prefix+i);
        return result;
    }

    template<class Expand>
    std::optional<ExactEvaluation> run_periodic_rows(Engine& engine,Vector state,mpz_srcptr horizon,
            std::size_t stop,bool dates,std::size_t prefix,std::size_t period,Expand&& expand){
        constexpr auto limit=hierarchy_feedback::max_rows;
        ExactEvaluation result;
        result.steps=copy(horizon);
        result.values=std::move(state);
        const auto width=result.values.size();
        Z elapsed;
        const auto replay=[&](std::size_t first,std::size_t count){
            std::vector<pid_row> pass;
            for(std::size_t at=first;at<first+count;++at){
                pass.clear();
                if(!expand(pass,at))return false;
                for(const auto& row:pass)numeric_row(row,result.values);
                mpz_add_ui(elapsed.v,elapsed.v,1);
                if(stop!=pending&&zero(result.values[stop])){
                    result.steps=result.first_zero=elapsed;
                    result.terminated=result.has_first_zero=true;
                    break;
                }
            }
            return true;
        };
        if(!replay(0,prefix))return std::nullopt;
        if(result.terminated||!mpz_cmp(elapsed.v,horizon))return result;
        if(!period)return std::nullopt;
        Z remaining,cycles;
        mpz_sub(remaining.v,horizon,elapsed.v);
        const auto tail=mpz_fdiv_q_ui(cycles.v,remaining.v,static_cast<unsigned long>(period));
        if(zero(cycles)){
            if(!replay(prefix,tail))return std::nullopt;
            return result;
        }
        std::vector<pid_row> block;
        const auto flag=width,scratch=width+1;
        const bool sticky=stop!=pending&&period>1;
        for(std::size_t at=prefix;at<prefix+period;++at){
            if(!expand(block,at))return std::nullopt;
            if(sticky){
                if(block.size()>limit-3)return std::nullopt;
                // Only the completed root pass observes STOP. The private flag is sticky.
                block.push_back(hierarchy_lower::row({flag},{},{scratch}));
                block.push_back(hierarchy_lower::row({scratch},{stop},{flag}));
                block.push_back(hierarchy_lower::row({scratch},{},{}));
            }
        }
        if(block.empty())return result;
        auto child=prepare_hierarchy_rows(sticky?width+2:width,block);
        auto input=clock_input(child,result.values);
        bool hit=false;
        const auto marker=clock_local(child,sticky?flag:stop);
        if(marker!=pending&&child.recipe->owner(marker).part!=pending){
            if(sticky)mpz_set_ui(input[marker].v,1);
            const auto owner=child.recipe->owner(marker);
            const auto& part=child.recipe->parts[owner.part];
            if(part.word->supported()||mpz_cmp_ui(cycles.v,256)<=0){
                auto date=engine.first_zero_known_until_from_state(child.recipe->id,input,cycles.v,marker);
                hit=date.status==BoundedStatus::found;
                if(hit)cycles=std::move(date.steps);
            }else{
                if(part.word->width>64||part.word->rows().size()>256)return std::nullopt;
                auto date=l0_dynamic::advance(part.word->rows(),gather_part(part,input),cycles.v,owner.local,true);
                if(!date.complete)return std::nullopt;
                hit=date.status==l0_dynamic::Status::found;
                if(hit)cycles=std::move(date.steps);
            }
            if(hit){
                if(sticky)mpz_sub_ui(cycles.v,cycles.v,1);
                else{
                    mpz_add(result.steps.v,elapsed.v,cycles.v);
                    result.first_zero=result.steps;
                    result.terminated=result.has_first_zero=true;
                    if(dates)return result;
                }
            }
        }
        if(dates&&!hit&&!tail)return result;
        if(!zero(cycles)){
            for(const auto& part:child.recipe->parts){
                auto values=gather_part(part,input);
                if(part.word->supported()||mpz_cmp_ui(cycles.v,256)<=0)
                    values=execute_hierarchy_part(engine,*part.word,std::move(values),cycles.v);
                else{
                    if(part.word->width>64||part.word->rows().size()>256)return std::nullopt;
                    auto advance=l0_dynamic::advance(part.word->rows(),std::move(values),cycles.v,std::nullopt,false);
                    if(!advance.complete||!advance.has_values)return std::nullopt;
                    values=std::move(advance.values);
                }
                for(auto v:part.word->owned){
                    const auto global=child.map[part.map[v]];
                    if(global<width)result.values[global]=std::move(values[v]);
                }
            }
            mpz_addmul_ui(elapsed.v,cycles.v,static_cast<unsigned long>(period));
        }
        if((!hit||sticky)&&(!replay(prefix,hit?period:tail)||(hit&&!result.terminated)))return std::nullopt;
        return result;
    }

    std::optional<ExactEvaluation> ordered_mixed(Engine& engine,const OrderedClocks& plan,
            const OrderedClocks::Group& group,const hierarchy_clock::QuotaOrbit& quotas,
            const Vector& state,mpz_srcptr horizon,std::size_t stop,bool dates){
        constexpr std::size_t limit=512;
        for(auto i:group.calls)if(!plan.calls[i].flat)return std::nullopt;
        std::vector<std::vector<pid_row>> rows;
        hierarchy_lower::Bits live;
        if(!dates)live.set();
        else{
            live.set(stop);
            bool changed;
            do{
                const auto old=live;
                for(auto i:group.calls)for(const auto& row:plan.calls[i].rows){
                    const auto atom=hierarchy_lower::footprint(row);
                    if(((atom.sources|atom.targets)&live).any())live|=atom.sources|atom.guards;
                }
                changed=live!=old;
            }while(changed);
        }
        for(auto i:group.calls){
            rows.emplace_back();
            for(auto row:plan.calls[i].rows){
                const auto atom=hierarchy_lower::footprint(row);
                if(((atom.sources|atom.targets)&live).none())continue;
                unsigned count=0;
                for(unsigned j=0;j<row.size[2];++j)if(live[row.variable[2][j]])
                    row.variable[2][count++]=row.variable[2][j];
                row.size[2]=count;
                rows.back().push_back(row);
            }
        }
        const auto expand=[&](std::vector<pid_row>& out,std::size_t phase){
            for(std::size_t i=0;i<group.calls.size();++i){
                if(rows[i].empty())continue;
                const auto& ticks=quota_at(quotas,plan.calls[group.calls[i]],phase);
                if(compare_size(ticks.v,(limit-out.size())/rows[i].size())>0)return false;
                for(auto count=mpz_get_ui(ticks.v);count;--count)
                    out.insert(out.end(),rows[i].begin(),rows[i].end());
            }
            return true;
        };
        auto input=state;
        for(auto v:group.coordinates)if(plan.additive[v])mpz_set_ui(input[v].v,0);
        const auto prefix=compare_size(horizon,quotas.prefix)<0?size_value(copy(horizon)):quotas.prefix;
        return run_periodic_rows(engine,std::move(input),horizon,stop,dates,prefix,
                                 quotas.ticks.size()-quotas.prefix,expand);
    }

    std::optional<ExactEvaluation> run_ordered_clocks(Engine& engine,Word& word,HierarchyPlan& hierarchy,
                const Vector& state,mpz_srcptr horizon,std::size_t stop,bool dates,bool* never){
        auto* plan=ordered_clocks(word,hierarchy);
        if(!plan)return std::nullopt;
        std::array<std::optional<hierarchy_clock::QuotaOrbit>,8> quotas;
        const auto certify=[&](OrderedClocks::Group& group,mpz_srcptr length){
            auto& proof=quotas[&group-plan->groups.data()];
            if(!proof){
                if(group.quota_paid.empty()){
                    std::vector<std::size_t> global;
                    for(auto i:group.calls){
                        auto& clock=plan->calls[i];
                        clock.quota=global.size();
                        global.push_back(clock.paid_global);
                    }
                    group.quota_slice=hierarchy_clock::slice(plan->rows,word.width+plan->paid.size(),global.front(),&global);
                    const auto& coordinates=group.quota_slice.coordinates;
                    for(auto v:global)group.quota_paid.push_back(
                        static_cast<std::size_t>(std::lower_bound(coordinates.begin(),coordinates.end(),v)-coordinates.begin()));
                    if(console)console->hierarchy_changed(hierarchy);
                }
                const auto& slice=group.quota_slice;
                proof=hierarchy_clock::quota_orbit(slice.rows,hierarchy_clock::gather(slice,state),
                    group.quota_paid,length,numeric_row);
            }
            return proof?&*proof:nullptr;
        };
        const auto linked=[&](OrderedClocks::Group& group,mpz_srcptr length,std::size_t observed,bool dates_only)
                ->std::optional<ExactEvaluation>{
            const auto* proof=certify(group,length);
            if(!proof)return std::nullopt;
            if(group.d0)return ordered_d0(engine,*plan,group,*proof,state,length,observed,dates_only);
            return ordered_mixed(engine,*plan,group,*proof,state,length,observed,dates_only);
        };
        const auto observe=[&](OrderedClocks::Call& call){
            if(!call.observation){
                auto observation=std::make_unique<AutonomousClock>();
                observation->console_owner=&hierarchy;
                observation->payload=call.payload;
                observation->flat_payload=call.flat;
                observation->payload_rows=call.rows;
                observation->payload_targets=call.targets;
                observation->shared=plan->additive;
                observation->paid_global=call.paid_global;
                observation->paid_slice=hierarchy_clock::slice(plan->rows,word.width+plan->paid.size(),call.paid_global);
                call.observation=std::move(observation);
                if(console)console->hierarchy_changed(hierarchy);
            }
            auto& clock=*call.observation;
            const auto orbit=clock.payload_targets[stop]?clock_orbit(clock,state,stop):std::nullopt;
            return clock_sample(engine,clock,state,stop,horizon,orbit);
        };
        Vector control;
        const auto prepare_control=[&](){
            if(!plan->controller.recipe){
                plan->controller=prepare_hierarchy_rows(word.width+plan->paid.size(),plan->rows);
                for(auto& clock:plan->calls)clock.paid=clock_local(plan->controller,clock.paid_global);
                if(console)console->hierarchy_changed(hierarchy);
            }
            if(control.empty())control=clock_input(plan->controller,state);
        };
        ExactEvaluation result;
        result.steps=copy(horizon);
        if(stop!=pending){
            std::optional<BoundedZero> date;
            if(plan->control_sources[stop]){
                prepare_control();
                date=engine.first_zero_known_until_from_state(plan->controller.recipe->id,control,horizon,
                                                  clock_local(plan->controller,stop));
            }else{
                const auto group=std::find_if(plan->groups.begin(),plan->groups.end(),
                    [stop](const auto& component){return component.sources[stop];});
                if(group==plan->groups.end())date=BoundedZero{BoundedStatus::never,{}};
                else if(group->calls.size()==1)date=observe(plan->calls[group->calls.front()]);
                else{
                    auto answer=linked(*group,horizon,stop,true);
                    if(!answer)return std::nullopt;
                    date=BoundedZero{answer->terminated?BoundedStatus::found:BoundedStatus::up_to,std::move(answer->steps)};
                }
            }
            if(!date)return std::nullopt;
            if(date->status==BoundedStatus::found){
                result.steps=result.first_zero=std::move(date->steps);
                result.terminated=result.has_first_zero=true;
            }else if(never&&date->status==BoundedStatus::never)*never=true;
        }
        if(dates)return result;
        for(auto& group:plan->groups)if(group.calls.size()>1&&!certify(group,result.steps.v))return std::nullopt;
        prepare_control();
        auto output=engine.apply_analyzed(plan->controller.recipe->id,control,result.steps.v);
        std::vector<Z> paid(plan->calls.size());
        for(const auto& group:plan->groups)if(group.calls.size()==1){
            const auto i=group.calls.front();
            paid[i]=std::move(output[plan->calls[i].paid]);
        }
        result.values=state;
        clock_scatter(plan->controller,result.values,std::move(output));
        for(auto& group:plan->groups){
            if(group.calls.size()==1){
                const auto i=group.calls.front();
                if(zero(paid[i]))continue;
                const auto& clock=plan->calls[i];
                clock_scatter(*clock.payload,result.values,
                    engine.apply_analyzed(clock.payload->recipe->id,
                        clock_payload_input(*clock.payload,plan->additive,state),paid[i].v),&plan->additive);
                continue;
            }
            auto answer=linked(group,result.steps.v,pending,false);
            if(!answer)return std::nullopt;
            for(auto v:group.coordinates)if(group.writes[v]){
                if(plan->additive[v])mpz_add(result.values[v].v,result.values[v].v,answer->values[v].v);
                else result.values[v]=std::move(answer->values[v]);
            }
        }
        return result;
    }

    const hierarchy_feedback::Cone* feedback_cone(Word& word,HierarchyPlan& plan,mpz_srcptr horizon){
        const bool allow_payload=mpz_cmp_ui(horizon,hierarchy_feedback::payload_horizon)>=0;
        if(!plan.feedback_checked||(plan.feedback_payload_pending&&allow_payload)){
            plan.feedback_checked=true;
            if(word.width<=hierarchy_lower::max_width&&!word.packed_chain)
                if(auto cone=hierarchy_feedback::cone(word.events,allow_payload,plan.feedback_payload_pending)){
                    plan.feedback=std::make_unique<hierarchy_feedback::Cone>(std::move(*cone));
                    if(console)console->hierarchy_changed(plan);
                }
        }
        return plan.feedback&&(!plan.feedback->payload_only||allow_payload)?plan.feedback.get():nullptr;
    }

    FeedbackSplit* feedback_split(Word& word,HierarchyPlan& hierarchy){
        if(hierarchy.feedback_split_checked)return hierarchy.feedback_split.get();
        hierarchy.feedback_split_checked=true;
        const auto& spans=word.call_spans;
        if(spans.empty()||spans.size()>8||spans.size()!=word.calls)return nullptr;
        using hierarchy_lower::footprint;
        const auto reads=[](const auto& atom){return atom.sources|atom.guards;};
        const auto writes=[](const auto& atom){return atom.sources|atom.targets;};
        const auto interacts=[&](const auto& a,const auto& b){
            return ((reads(a)&writes(b))|(reads(b)&writes(a))).any();
        };
        hierarchy_lower::Atom control;
        for(std::size_t pc=0,i=0;pc<word.events.size();++pc){
            control.merge(footprint(word.events[pc].row));
            if(word.events[pc].kind)pc=spans[i++].second-1;
        }
        std::vector<hierarchy_lower::Atom> atoms(word.events.size());
        std::vector<bool> kept(word.events.size());
        for(const auto& [pc,end]:spans)
            for(auto at=pc+1;at+1<end;++at)atoms[at]=footprint(word.events[at].row);
        bool feedback=false,changed;
        do{
            changed=false;
            for(const auto& [pc,end]:spans)for(auto at=pc+1;at+1<end;++at)
                if(!kept[at]&&interacts(control,atoms[at])){
                    kept[at]=changed=feedback=true;
                    control.merge(atoms[at]);
                }
        }while(changed);
        if(!feedback)return nullptr;
        std::vector<hierarchy_lower::Atom> payloads(spans.size());
        hierarchy_lower::Bits additive,targets=control.targets;
        bool have_payload=false;
        for(std::size_t i=0;i<spans.size();++i){
            const auto [pc,end]=spans[i];
            auto& body=payloads[i];
            for(auto at=pc+1;at+1<end;++at)if(!kept[at]){
                body.merge(atoms[at]);
                have_payload=true;
            }
            for(std::size_t j=0;j<i;++j)if(interacts(payloads[j],body))return nullptr;
            additive|=targets&body.targets;
            targets|=body.targets;
        }
        if(!have_payload&&(control.targets&~reads(control)).none())return nullptr;
        auto split=std::make_unique<FeedbackSplit>();
        split->reads=reads(control);
        split->sources=control.sources;
        split->additive=additive;
        split->payloads.resize(spans.size());
        const auto emit=[&](const Event& event,std::size_t slot=pending){
            split->controller.push_back(event);
            split->next.push_back(pending);
            split->payments.push_back(slot);
        };
        for(std::size_t pc=0,i=0;pc<word.events.size();++pc){
            const auto& event=word.events[pc];
            if(!event.kind){emit(event);continue;}
            const auto start=split->controller.size();
            emit(event,i);
            auto& payload=split->payloads[i];
            auto& clock=payload.clock;
            clock.console_owner=&hierarchy;
            const auto end=spans[i].second;
            for(auto at=pc+1;at+1<end;++at){
                if(kept[at])emit(word.events[at]);
                else clock.payload_rows.push_back(word.events[at].row);
            }
            emit(word.events[end-1]);
            split->next[start]=split->controller.size();
            if(!clock.payload_rows.empty()){
                clock.payload_sources=payloads[i].sources;
                clock.payload_targets=payloads[i].targets;
                clock.shared=additive;
            }
            pc=end-1;
            ++i;
        }
        hierarchy.feedback_split=std::move(split);
        if(console)console->hierarchy_changed(hierarchy);
        return hierarchy.feedback_split.get();
    }

    static Z ledger_at(const Z& payment,const Z& rate,mpz_srcptr root){
        Z total,initial;
        hierarchy_feedback::quadratic_at(total.v,initial.v,payment.v,rate.v,root);
        return total;
    }

    static std::optional<Z> ledger_cross(const Z& payment,const Z& rate,
                                         mpz_srcptr horizon,mpz_srcptr tick){
        if(!mpz_sgn(tick))return Z();
        if(mpz_sgn(rate.v)>=0){
            auto result=hierarchy_clock::QuadraticClock{payment,rate}.cross(horizon,tick);
            if(result.status==BoundedStatus::found)return std::move(result.steps);
            return std::nullopt;
        }
        if(mpz_cmp(ledger_at(payment,rate,horizon).v,tick)<0)return std::nullopt;
        Z low,high=copy(horizon),middle;
        for(;;){
            mpz_add(middle.v,low.v,high.v);
            mpz_fdiv_q_2exp(middle.v,middle.v,1);
            if(!mpz_cmp(middle.v,low.v))return high;
            auto& next=mpz_cmp(ledger_at(payment,rate,middle.v).v,tick)<0?low:high;
            mpz_swap(next.v,middle.v);
        }
    }

    static std::optional<Z> ledger_orbit(const Z& payment,const Z& rate,mpz_srcptr horizon,
                                        const hierarchy_accel::Support& orbit){
        for(std::size_t child=1;child<orbit.prefix;++child)if(orbit.zero[child]){
            const auto tick=size_number(child);
            if(auto root=ledger_cross(payment,rate,horizon,tick.v))
                if(!mpz_cmp(ledger_at(payment,rate,root->v).v,tick.v))return root;
        }
        auto root=ledger_cross(payment,rate,horizon,size_number(orbit.prefix).v);
        if(!root)return std::nullopt;
        if(zero(*root))mpz_set_ui(root->v,1);
        const auto period=static_cast<unsigned long>(orbit.zero.size()-orbit.prefix);
        auto phase=mpz_fdiv_ui(ledger_at(payment,rate,root->v).v,period);
        Z increment=payment;
        mpz_addmul(increment.v,rate.v,root->v);
        auto stride=mpz_fdiv_ui(increment.v,period);
        const auto bend=mpz_fdiv_ui(rate.v,period);
        // Both the paid residue and its next difference repeat within 2*period.
        for(unsigned long i=0;i<2*period&&mpz_cmp(root->v,horizon)<=0;++i){
            const auto child=orbit.prefix+(phase+period-orbit.prefix%period)%period;
            if(orbit.zero[child])return root;
            mpz_add_ui(root->v,root->v,1);
            phase=(phase+stride)%period;
            stride=(stride+bend)%period;
        }
        return std::nullopt;
    }

    template<class At,class Cross,class Sample>
    std::optional<BoundedZero> feedback_payload_sample(Engine& engine,AutonomousClock& clock,const Vector& state,
             std::size_t stop,mpz_srcptr horizon,At&& at,Cross&& cross,Sample&& sample){
        const bool absorbing=!clock.payload_targets[stop];
        if(absorbing)if(const auto first=clock_child_date(engine,clock,state,stop,std::nullopt)){
            if(first->status==BoundedStatus::never)return first;
            if(auto root=cross(first->steps.v))
                return BoundedZero{BoundedStatus::found,std::move(*root)};
            return BoundedZero{BoundedStatus::up_to,copy(horizon)};
        }
        if(const auto orbit=clock_orbit(clock,state,stop))
            if(auto date=sample(*orbit))return date;
        const auto limit=at(horizon);
        if(zero(limit))return BoundedZero{BoundedStatus::up_to,copy(horizon)};
        const auto observation=clock_observe(clock,state,stop);
        const auto& recipe=*observation.child.recipe;
        const auto owner=recipe.owner(observation.variable);
        const auto& part=recipe.parts[owner.part];
        auto input=gather_child(observation.child,state);
        Z tick,length;
        for(unsigned miss=0;miss<5;++miss){
            mpz_sub(length.v,limit.v,tick.v);
            BoundedZero date;
            if(part.word->supported()||mpz_cmp_ui(length.v,1ul<<18)<=0)
                date=engine.first_zero_known_until_from_state(recipe.id,input,length.v,observation.variable);
            else{
                if(part.word->width>32||part.word->rows().size()>64)return std::nullopt;
                auto proof=l0_dynamic::advance(part.word->rows(),gather_part(part,input),length.v,owner.local,true);
                if(!proof.complete)return std::nullopt;
                date={proof.status==l0_dynamic::Status::found?BoundedStatus::found:BoundedStatus::up_to,
                      std::move(proof.steps)};
            }
            if(date.status!=BoundedStatus::found)return BoundedZero{BoundedStatus::up_to,copy(horizon)};
            mpz_add(date.steps.v,date.steps.v,tick.v);
            auto root=cross(date.steps.v);
            if(!root)return std::nullopt;
            auto actual=at(root->v);
            if(absorbing||!mpz_cmp(actual.v,date.steps.v))
                return BoundedZero{BoundedStatus::found,std::move(*root)};
            mpz_sub(length.v,actual.v,tick.v);
            input=engine.apply_analyzed(recipe.id,input,length.v);
            if(zero(input[observation.variable]))return BoundedZero{BoundedStatus::found,std::move(*root)};
            if(!mpz_cmp(actual.v,limit.v))return BoundedZero{BoundedStatus::up_to,copy(horizon)};
            tick=std::move(actual);
        }
        return std::nullopt;
    }

    std::optional<BoundedZero> ledger_sample(Engine& engine,AutonomousClock& clock,const Vector& state,
             std::size_t stop,mpz_srcptr horizon,const Z& payment,const Z& rate){
        const auto at=[&](mpz_srcptr root){return ledger_at(payment,rate,root);};
        const auto cross=[&](mpz_srcptr tick){return ledger_cross(payment,rate,horizon,tick);};
        const auto sample=[&](const hierarchy_accel::Support& orbit)->std::optional<BoundedZero>{
            if(auto root=ledger_orbit(payment,rate,horizon,orbit))
                return BoundedZero{BoundedStatus::found,std::move(*root)};
            return BoundedZero{BoundedStatus::up_to,copy(horizon)};
        };
        return feedback_payload_sample(engine,clock,state,stop,horizon,at,cross,sample);
    }

    static std::optional<Z> polynomial_payment_cross(const hierarchy_feedback::Newton& ticks,
            mpz_srcptr horizon,mpz_srcptr wanted,hierarchy_feedback::NewtonBudget& budget){
        if(!mpz_sgn(wanted))return Z();
        Z low(1ul),high=copy(horizon);
        for(unsigned i=0;i<4&&mpz_cmp(low.v,high.v)<=0;++i){
            if(!budget.charge(ticks.size()))return std::nullopt;
            if(mpz_cmp(hierarchy_feedback::newton_at(ticks,low.v).v,wanted)>=0)return low;
            mpz_add_ui(low.v,low.v,1);
        }
        if(mpz_cmp(low.v,high.v)>0||!budget.charge(ticks.size()))return std::nullopt;
        if(mpz_cmp(hierarchy_feedback::newton_at(ticks,high.v).v,wanted)<0)return std::nullopt;
        Z before;
        for(unsigned i=0;i<4;++i){
            if(!mpz_cmp(low.v,high.v))return high;
            mpz_sub_ui(before.v,high.v,1);
            if(!budget.charge(ticks.size()))return std::nullopt;
            if(mpz_cmp(hierarchy_feedback::newton_at(ticks,before.v).v,wanted)<0)return high;
            mpz_swap(high.v,before.v);
        }
        auto predicate=ticks;
        for(auto& coefficient:predicate)mpz_neg(coefficient.v,coefficient.v);
        mpz_add(predicate.front().v,predicate.front().v,wanted);
        return hierarchy_feedback::newton_nonpositive(predicate,low.v,high.v,budget);
    }

    template<class Cross>
    static std::optional<BoundedZero> polynomial_payment_orbit(const hierarchy_feedback::Newton& ticks,
            mpz_srcptr horizon,const hierarchy_accel::Support& orbit,Cross&& cross,
            const hierarchy_feedback::NewtonBudget& budget){
        for(std::size_t child=1;child<orbit.prefix;++child)if(orbit.zero[child]){
            const auto tick=size_number(child);
            auto root=cross(tick.v);
            if(budget.exhausted())return std::nullopt;
            if(root&&!mpz_cmp(hierarchy_feedback::newton_at(ticks,root->v).v,tick.v))
                return BoundedZero{BoundedStatus::found,std::move(*root)};
        }
        auto root=cross(size_number(orbit.prefix).v);
        if(budget.exhausted())return std::nullopt;
        if(!root)return BoundedZero{BoundedStatus::up_to,copy(horizon)};
        if(zero(*root))mpz_set_ui(root->v,1);
        constexpr std::size_t max_order=8;
        if(ticks.size()>max_order)return std::nullopt;
        const auto period=static_cast<unsigned long>(orbit.zero.size()-orbit.prefix);
        auto multiple=1ul;
        for(unsigned long i=2;i<ticks.size();++i)multiple=std::lcm(multiple,i);
        // Vandermonde gives a common period for all forward differences modulo period.
        const auto modulus=period*multiple;
        const Z reduced(mpz_fdiv_ui(root->v,modulus));
        std::array<unsigned long,max_order> weights{},coefficients{},residue{};
        Z binomial;
        for(std::size_t i=0;i<ticks.size();++i){
            mpz_bin_ui(binomial.v,reduced.v,static_cast<unsigned long>(i));
            weights[i]=mpz_fdiv_ui(binomial.v,period);
            coefficients[i]=mpz_fdiv_ui(ticks[i].v,period);
        }
        for(std::size_t i=0;i<ticks.size();++i)
            for(std::size_t j=i;j<ticks.size();++j)
                residue[i]=(residue[i]+weights[j-i]*coefficients[j])%period;
        const auto initial=residue;
        auto last=copy(horizon);
        mpz_sub(last.v,last.v,root->v);
        const auto limit=std::min(4096ul,modulus);
        for(unsigned long i=0;i<limit;++i){
            if(mpz_cmp_ui(last.v,i)<0)return BoundedZero{BoundedStatus::up_to,copy(horizon)};
            const auto child=orbit.prefix+(residue.front()+period-orbit.prefix%period)%period;
            if(orbit.zero[child]){
                mpz_add_ui(root->v,root->v,i);
                return BoundedZero{BoundedStatus::found,std::move(*root)};
            }
            for(std::size_t j=1;j<ticks.size();++j)
                residue[j-1]=(residue[j-1]+residue[j])%period;
            if(residue==initial)return BoundedZero{BoundedStatus::up_to,copy(horizon)};
        }
        if(mpz_cmp_ui(last.v,limit)<0)return BoundedZero{BoundedStatus::up_to,copy(horizon)};
        return std::nullopt;
    }

    std::optional<BoundedZero> polynomial_ledger_sample(Engine& engine,AutonomousClock& clock,
            const Vector& state,std::size_t stop,mpz_srcptr horizon,
            hierarchy_feedback::Newton ticks,hierarchy_feedback::NewtonBudget& budget){
        while(ticks.size()>1&&zero(ticks.back()))ticks.pop_back();
        if(ticks.size()<=1)return BoundedZero{BoundedStatus::up_to,copy(horizon)};
        if(ticks.size()<=3){
            const Z zero_rate;
            return ledger_sample(engine,clock,state,stop,horizon,ticks[1],
                                 ticks.size()==3?ticks[2]:zero_rate);
        }
        const auto at=[&](mpz_srcptr root){
            return budget.exhausted()?Z():hierarchy_feedback::newton_at(ticks,root);
        };
        const auto cross=[&](mpz_srcptr wanted){
            return polynomial_payment_cross(ticks,horizon,wanted,budget);
        };
        const auto sample=[&](const hierarchy_accel::Support& orbit){
            return polynomial_payment_orbit(ticks,horizon,orbit,cross,budget);
        };
        auto result=feedback_payload_sample(engine,clock,state,stop,horizon,at,cross,sample);
        return budget.exhausted()?std::nullopt:std::move(result);
    }

    std::optional<hierarchy_feedback::RayResult> run_feedback_split(Engine& engine,Word& word,
            HierarchyPlan& hierarchy,const Vector& state,mpz_srcptr horizon,std::size_t stop,bool dates){
        auto* split=feedback_split(word,hierarchy);
        if(!split)return std::nullopt;
        const auto ledger=hierarchy_feedback::ledger(split->controller,split->next,split->payments,
            split->payloads.size(),split->reads,state,horizon,numeric_row);
        std::optional<hierarchy_feedback::PolynomialLedger> polynomial;
        if(!ledger){
            polynomial=hierarchy_feedback::polynomial_ledger(split->controller,split->next,split->payments,
                split->payloads.size(),split->reads,state,horizon,numeric_row);
            if(!polynomial)return std::nullopt;
        }
        hierarchy_feedback::NewtonBudget search;
        const auto prepare=[&](std::size_t i)->AutonomousClock&{
            auto& payload=split->payloads[i];
            auto& clock=payload.clock;
            if(!clock.payload){
                payload.child=prepare_hierarchy_rows(word.width,clock.payload_rows);
                clock.payload=&payload.child;
                if(console)console->hierarchy_changed(hierarchy);
            }
            return clock;
        };
        ExactEvaluation result;
        result.steps=ledger?ledger->length:polynomial->length;
        std::optional<Z> hit;
        if(stop!=pending){
            if(split->sources[stop]){
                if(ledger)hit=hierarchy_feedback::quadratic_zero(state[stop].v,ledger->first[stop].v,
                                                                  ledger->second[stop].v,result.steps.v);
                else{
                    hit=hierarchy_feedback::newton_zero(polynomial->state[stop],result.steps.v,search);
                    if(search.exhausted())return std::nullopt;
                }
            }else for(std::size_t i=0;i<split->payloads.size();++i){
                if(!split->payloads[i].clock.payload_sources[stop])continue;
                auto date=ledger?ledger_sample(engine,prepare(i),state,stop,result.steps.v,
                                                 ledger->payment[i],ledger->payment_rate[i]):
                    polynomial_ledger_sample(engine,prepare(i),state,stop,result.steps.v,
                        hierarchy_feedback::newton_integral(polynomial->payments[i]),search);
                if(!date)return std::nullopt;
                if(date->status==BoundedStatus::found)hit=std::move(date->steps);
                break;
            }
        }
        if(hit){
            result.steps=result.first_zero=std::move(*hit);
            result.terminated=result.has_first_zero=true;
        }
        const bool complete=result.terminated||!mpz_cmp(result.steps.v,horizon);
        if(!dates||!complete){
            if(ledger){
                result.values.resize(state.size());
                for(std::size_t v=0;v<state.size();++v)
                    hierarchy_feedback::quadratic_at(result.values[v].v,state[v].v,ledger->first[v].v,
                                                      ledger->second[v].v,result.steps.v);
            }else result.values=hierarchy_feedback::newton_state_at(polynomial->state,result.steps.v);
            for(std::size_t i=0;i<split->payloads.size();++i){
                if(split->payloads[i].clock.payload_rows.empty())continue;
                const auto paid=ledger?ledger_at(ledger->payment[i],ledger->payment_rate[i],result.steps.v):
                    hierarchy_feedback::newton_at(hierarchy_feedback::newton_integral(polynomial->payments[i]),
                                                    result.steps.v);
                if(!zero(paid)){
                    const auto& clock=prepare(i);
                    clock_scatter(*clock.payload,result.values,
                        engine.apply_analyzed(clock.payload->recipe->id,clock_payload_input(clock,state),paid.v),
                        &split->additive);
                }
            }
        }
        return hierarchy_feedback::RayResult{std::move(result),complete};
    }

    static bool payment_candidate(const Word& word,const Vector& state,mpz_srcptr horizon){
        namespace payments=hierarchy_payments;
        if(word.deltas||word.calls!=word.call_spans.size()||word.calls>payments::max_calls||
           word.width>payments::max_width||word.events.size()>payments::max_rows+2*payments::max_calls||
           word.single_root_call()||mpz_cmp_ui(horizon,64)<0||mpz_sizeinbase(horizon,2)>payments::clock_bits)
            return false;
        return std::any_of(word.call_spans.begin(),word.call_spans.end(),[&](const auto& span){
            const auto rows=span.second-span.first-2;
            const auto timer=word.events[span.first].row.variable[0][0];
            return rows&&mpz_cmp_ui(state[timer].v,static_cast<unsigned long>(payments::min_expansion/rows))>0;
        });
    }

    // Keep the coefficient scratch and stack probing on a prepared miss.
#if defined(_MSC_VER)
    __declspec(noinline)
#elif defined(__GNUC__) || defined(__clang__)
    __attribute__((noinline))
#endif
    static hierarchy_payments::Operator compose_payment_matrix(
            const Word& word,const HierarchyPlan& hierarchy,const hierarchy_payments::Calendar& calendar,
            mpz_srcptr steps,std::size_t variables){
        namespace payments=hierarchy_payments;
        const numeric_limit::Scope coefficients(payments::matrix_bits,1u<<22);
        const auto width=variables+1;
        const payments::GmpOperators gmp(width,multiply);
        const auto compose_gmp=[&]{
            const payments::Build build(word.events,hierarchy.next,variables,gmp);
            return build.compose(calendar,steps);
        };
        if(calendar.requires_gmp(steps))return compose_gmp();
        const payments::WordOperators compact(width,
            [](std::uint64_t& sum,std::uint64_t a,std::uint64_t b){
                const auto product=multiply64_wide(a,b);
                if(product.high||product.low>std::numeric_limits<std::uint64_t>::max()-sum)
                    throw payments::CoefficientOverflow{};
                sum+=product.low;
            },[](mpz_srcptr value){
                if(!payments::fits_word(value))throw payments::CoefficientOverflow{};
                return get64(value);
            });
        try{
            const payments::Build build(word.events,hierarchy.next,variables,compact);
            return build.compile(calendar,steps,[&](const auto& prefix,const auto* cycle,mpz_srcptr repeats,
                                                     auto mask,const auto& suffix){
                if(mpz_sizeinbase(repeats,2)<=64){
                    try{
                        auto result=prefix;
                        if(cycle)compact.power(result,*cycle,repeats,mask);
                        suffix([&](const auto& step){result=compact.combine(result,step);});
                        return compact.widen(result,set64);
                    }catch(const payments::CoefficientOverflow&){
                        // A wide root product can still use its compact phases.
                    }
                }
                auto result=compact.widen(prefix,set64);
                if(cycle)gmp.power(result,compact.widen(*cycle,set64),repeats,mask);
                suffix([&](const auto& step){result=gmp.combine(result,compact.widen(step,set64));});
                return result;
            });
        }catch(const payments::CoefficientOverflow&){
            // A wide child or phase needs GMP before the final root product.
            return compose_gmp();
        }
    }

    std::optional<ExactEvaluation> run_ordered_payments(Word& word,HierarchyPlan& hierarchy,const Vector& state,
            mpz_srcptr horizon,std::size_t stop,bool dates,bool* never,bool hot_only){
        namespace payments=hierarchy_payments;
        if(mpz_cmp_ui(horizon,64)<0||mpz_sizeinbase(horizon,2)>payments::clock_bits)return std::nullopt;
        const auto observer=stop==pending?payments::Mask{}:payments::bit(stop);
        const bool small_observation=!dates&&observer&&mpz_cmp_ui(horizon,65536)<0;
        if(small_observation&&!hot_only)return std::nullopt;
        auto* retained=hierarchy.payments.get();
        std::unique_ptr<payments::Variant> draft;
        std::optional<payments::Cone> new_cone;
        try{
            auto index=std::size_t{0};
            if(retained){
                const auto support=payments::mask(state);
                const auto& coordinates=retained->cone.coordinates;
                for(;index<retained->variants.size();++index){
                    const auto& candidate=retained->variants[index];
                    if(!candidate||candidate->calendar.key.support!=support)continue;
                    const auto& key=candidate->calendar.key.control;
                    std::size_t i=0;
                    for(;i<coordinates.size();++i)
                        if(mpz_cmp(key[i].v,state[coordinates[i]].v))break;
                    if(i==coordinates.size())break;
                }
            }
            auto* active=retained&&index<retained->variants.size()?retained->variants[index].get():nullptr;
            if(!active){
                if(hot_only)return std::nullopt;
                if(!retained)new_cone=payments::project(word.events,word.width,word.calls);
                if(!retained&&!new_cone)return std::nullopt;
                const auto& cone=retained?retained->cone:*new_cone;
                payments::Walk walk(word.events,hierarchy.next,cone);
                auto calendar=walk.schedule(cone.project(state),observer);
                draft=std::make_unique<payments::Variant>(payments::Variant{std::move(calendar),{}});
                active=draft.get();
            }
            const auto& calendar=active->calendar;
            ExactEvaluation result;
            result.steps=copy(horizon);
            bool proved=false;
            if(observer){
                const auto it=std::find_if(calendar.masks.begin(),calendar.masks.end(),
                    [&](const auto mask){return !(mask&observer);});
                if(it==calendar.masks.end())proved=calendar.cyclic();
                else{
                    const auto date=static_cast<unsigned long>(it-calendar.masks.begin());
                    if(mpz_cmp_ui(horizon,date)>=0){
                        result.first_zero=Z(date);
                        result.steps=result.first_zero;
                        result.terminated=result.has_first_zero=true;
                    }
                }
            }
            if(small_observation&&result.terminated&&mpz_cmp_ui(result.steps.v,64)<0)return std::nullopt;
            std::unique_ptr<payments::Prepared> prepared;
            std::size_t power=0;
            if(dates)result.values=state;
            else{
                for(;power<active->prepared.size();++power){
                    const auto& op=active->prepared[power];
                    if(op&&mpz_cmp(op->steps.v,result.steps.v)==0)break;
                }
                auto* ready=power<active->prepared.size()?active->prepared[power].get():nullptr;
                if(!ready){
                    prepared=std::make_unique<payments::Prepared>(payments::Prepared{
                        result.steps,compose_payment_matrix(word,hierarchy,calendar,result.steps.v,state.size())});
                    ready=prepared.get();
                }
                payments::check_peak(ready->matrix,state);
                {
                    const numeric_limit::Scope checked_peak(0);
                    result.values=mv<true>(ready->matrix.transform,state);
                }
                numeric_limit::check_state(result.values);
                if(prepared){
                    // Keep canonical child recipes available to SQLite and
                    // to other roots even when this request jumps the calls.
                    unsigned linked=0;
                    for(std::size_t i=0;i<calendar.phases.size()&&mpz_cmp_ui(result.steps.v,
                            static_cast<unsigned long>(i))>0;++i)
                        for(const auto& call:calendar.phases[i])if(mpz_cmp_ui(call.paid.v,1)>0){
                            const auto at=std::lower_bound(word.call_spans.begin(),word.call_spans.end(),
                                std::make_pair(call.pc,std::size_t{}));
                            const auto child_index=static_cast<unsigned>(at-word.call_spans.begin());
                            const auto bit=1u<<child_index;
                            if(!(linked&bit)){child_link(word,child_index);linked|=bit;}
                        }
                }
            }
            if(draft&&calendar.cyclic()&&(retained||payment_caches<payments::cache_groups)){
                draft->prepared[0]=std::move(prepared);
                std::unique_ptr<payments::Cache> fresh;
                if(!retained)fresh=std::make_unique<payments::Cache>(payments::Cache{std::move(*new_cone),{}});
                if(payments::remember(retained?*retained:*fresh,std::move(draft))){
                    if(fresh){
                        hierarchy.payments=std::move(fresh);
                        ++payment_caches;
                    }
                    if(console)console->hierarchy_changed(hierarchy);
                }
            }else if(!draft){
                if(prepared){
                    if(payments::remember(*retained,*active,std::move(prepared))&&console)
                        console->hierarchy_changed(hierarchy);
                }else if(power==1)std::swap(active->prepared[0],active->prepared[1]);
                if(index==1)std::swap(retained->variants[0],retained->variants[1]);
            }
            if(proved&&never)*never=true;
            return result;
        }catch(const payments::Declined&){
            return std::nullopt;
        }catch(const numeric_limit::Exceeded&){
            return std::nullopt;
        }
    }

    std::optional<ExactEvaluation> run_feedback_macro(Engine& engine,const Word& word,const HierarchyPlan& hierarchy,
                const hierarchy_feedback::Cone& cone,const Vector& state,mpz_srcptr horizon,std::size_t stop,bool dates){
        auto trace=hierarchy_feedback::trace(cone,word.events,hierarchy.next,state,horizon,numeric_row);
        if(!trace)return std::nullopt;
        auto macro=hierarchy_feedback::lower(word.events,*trace,state.size());
        if(!macro)return std::nullopt;
        auto entry=state;
        if(!macro->constants.empty()){
            entry.emplace_back();
            for(auto unit:macro->constants)entry.emplace_back(unit);
        }
        if(dates)hierarchy_feedback::project(*macro,entry.size(),stop);
        const auto expand=[&](std::vector<pid_row>& out,std::size_t phase){
            const auto& rows=macro->passes[phase];
            if(rows.size()>hierarchy_feedback::max_rows-out.size())return false;
            out.insert(out.end(),rows.begin(),rows.end());
            return true;
        };
        auto result=run_periodic_rows(engine,std::move(entry),horizon,stop,dates,macro->prefix,
                                      macro->passes.size()-macro->prefix,expand);
        if(result)result->values.resize(state.size());
        return result;
    }

    std::optional<ExactEvaluation> run_feedback_clocks(Engine& engine,Word& word,HierarchyPlan& hierarchy,
                const Vector& state,mpz_srcptr horizon,std::size_t stop,bool dates,bool* never){
        const auto* cone=feedback_cone(word,hierarchy,horizon);
        if(!cone)return std::nullopt;
        Vector continuation;
        Z elapsed,remaining=copy(horizon);
        const auto finish=[&](ExactEvaluation result){
            if(result.terminated){
                mpz_add(result.steps.v,result.steps.v,elapsed.v);
                result.first_zero=result.steps;
            }else result.steps=copy(horizon);
            return result;
        };
        const Z one_pass(1ul);
        for(unsigned bridge=0;bridge<8;++bridge){
            const auto& current=zero(elapsed)?state:continuation;
            if(auto macro=run_feedback_macro(engine,word,hierarchy,*cone,current,remaining.v,stop,dates))
                return finish(std::move(*macro));
            auto ray=hierarchy_feedback::affine(word.events,hierarchy.next,current,remaining.v,stop,dates,numeric_row);
            if(!ray)ray=run_feedback_split(engine,word,hierarchy,current,remaining.v,stop,dates);
            if(!ray)ray=hierarchy_feedback::quadratic(word.events,hierarchy.next,current,remaining.v,stop,dates,numeric_row);
            if(!ray)ray=hierarchy_feedback::polynomial(word.events,hierarchy.next,current,remaining.v,stop,dates,numeric_row);
            if(!ray&&word.calls==word.call_spans.size()){
                std::vector<std::size_t> learned;
                const bool missing=hierarchy_call_origin||word.children.size()!=word.call_spans.size();
                ray=hierarchy_feedback::periodic_quadratic(word.events,hierarchy.next,current,remaining.v,
                    stop,dates,word.call_spans,missing?&learned:nullptr,numeric_row);
                if(ray)for(auto call:learned)
                    if(hierarchy_call_origin||!word.children.count(call))child_link(word,call);
            }
            if(!ray)break;
            if(ray->complete)return finish(std::move(ray->evaluation));
            auto& progress=ray->evaluation;
            mpz_add(elapsed.v,elapsed.v,progress.steps.v);
            mpz_sub(remaining.v,remaining.v,progress.steps.v);
            // The failed proof can be inside a child. Run the whole original
            // root pass so later calls and ordinary rows see its true return.
            auto boundary=run_hierarchy(engine,word,std::move(progress.values),one_pass.v,
                                        stop,true,false,nullptr,false);
            if(boundary.terminated)return finish(std::move(boundary));
            continuation=std::move(boundary.values);
            mpz_add_ui(elapsed.v,elapsed.v,1);
            mpz_sub_ui(remaining.v,remaining.v,1);
            if(zero(remaining)){
                ExactEvaluation result;
                if(!dates)result.values=std::move(continuation);
                return finish(std::move(result));
            }
            if(mpz_cmp_ui(remaining.v,64)<0)break;
        }
        if(zero(elapsed))return std::nullopt;
        return finish(run_hierarchy(engine,word,std::move(continuation),remaining.v,
                                    stop,true,dates,never,false));
    }

    bool advance_child(Engine& engine,Word& word,HierarchyPlan& plan,Vector& values,
                       std::size_t pc,std::size_t direct,bool split_body){
        const auto& header=word.events[pc].row;
        auto& timer=values[header.variable[0][0]];
        const auto end=plan.next[pc];
        const bool flat=!word.events[pc+1].kind&&plan.next[pc+1]==end-1;
        if(flat&&end-pc==3){
            // One row empties at least one source and cannot refill it.
            numeric_row(word.events[pc+1].row,values);
            const bool stopped=header.size[1]&&zero(values[header.variable[1][0]]);
            if(header.size[2]){
                auto& counter=values[header.variable[2][0]];
                if(stopped)mpz_add_ui(counter.v,counter.v,1);
                else mpz_add(counter.v,counter.v,timer.v);
            }
            if(stopped)mpz_sub_ui(timer.v,timer.v,1);
            else mpz_set_ui(timer.v,0);
            return true;
        }
        if(mpz_cmp_ui(timer.v,3)<=0){
            if(!flat)return false;
            const auto limit=mpz_get_ui(timer.v);
            unsigned long count=0;
            do{
                for(auto at=pc+1;at<end-1;++at)numeric_row(word.events[at].row,values);
                ++count;
            }while(count<limit&&(!header.size[1]||!zero(values[header.variable[1][0]])));
            mpz_sub_ui(timer.v,timer.v,count);
            if(header.size[2]){
                auto& counter=values[header.variable[2][0]];
                mpz_add_ui(counter.v,counter.v,count);
            }
            return true;
        }
        const bool split_allowed=split_body&&direct!=pending&&plan.next[pc+1]!=end-1;
        const bool nested_probe=!flat&&!word.packed_chain&&end-pc-2<=hierarchy_lower::max_input&&
                                mpz_cmp_ui(timer.v,64)>=0;
        if(!flat&&!split_allowed&&!nested_probe)return false;
        const ChildPlan* child;
        if(direct!=pending)child=&child_link(word,direct);
        else{
            auto found=plan.bodies.find(pc);
            if(found==plan.bodies.end()){
                auto body=nested_child(word,plan,pc);
                if(!body.recipe)body=cook_child(word,pc,end);
                found=plan.bodies.emplace(pc,std::move(body)).first;
                if(console)console->hierarchy_changed(plan);
            }
            child=&found->second;
        }
        const auto& body=*child->recipe;
        Vector input;
        bool pruned=false;
        if(!flat){
            bool split=split_allowed;
            if(split&&body.parts.size()==1){
                auto& nested=*body.parts.front().word;
                split=hierarchy_pieces(nested,hierarchy_plan(nested,console.get()))!=nullptr;
            }
            if(!split){
                if(!nested_probe)return false;
                input=gather_child(*child,values);
                const auto can_accelerate=[&](const Part& part){
                    auto& nested=*part.word;
                    if(!nested.calls)return false;
                    auto& prepared=hierarchy_plan(nested,console.get());
                    auto local=gather_part(part,input);
                    if(lowered_hierarchy(nested,prepared,local)||autonomous_clock(nested,prepared)||
                       (mpz_cmp_ui(timer.v,384)>=0&&ordered_clocks(nested,prepared))||
                       feedback_cone(nested,prepared,timer.v))return true;
                    if(hierarchy_reduction_depth<3&&hierarchy_prune_candidate(nested,local,timer.v)&&
                       pruned_hierarchy_pieces(nested,prepared,hierarchy_activation(nested,prepared,local))){
                        pruned=true;
                        return true;
                    }
                    return false;
                };
                if(std::none_of(body.parts.begin(),body.parts.end(),can_accelerate))return false;
            }
        }
        const HierarchyReductionScope reduction(pruned?&hierarchy_reduction_depth:nullptr);
        if(input.empty())input=gather_child(*child,values);
        Z count=timer;
        std::size_t evaluated=pending;
        Vector ready;
        if(header.size[1]&&hierarchy_consumes(word,plan,pc+1,end-1,header.variable[1][0])){
            const auto guard=std::find(child->map.begin(),child->map.end(),header.variable[1][0]);
            if(guard!=child->map.end()){
                const auto variable=static_cast<std::size_t>(guard-child->map.begin());
                const auto owner=body.owner(variable);
                if(owner.part!=pending){
                    const auto& part=body.parts[owner.part];
                    if(part.word->calls){
                        auto result=run_hierarchy(engine,*part.word,gather_part(part,input),timer.v,owner.local,false);
                        count=std::move(result.steps);
                        evaluated=owner.part;
                        ready=std::move(result.values);
                    }else if(!part.word->supported()){
                        auto result=evaluate_pending(engine,*part.word,gather_part(part,input),timer.v,owner.local);
                        if(result.terminated)count=result.steps;
                        if(!mpz_cmp(count.v,result.steps.v)){
                            evaluated=owner.part;
                            ready=std::move(result.values);
                        }
                    }else{
                        auto date=child_guard_date(engine,body,input,timer.v,variable);
                        if(date.status==BoundedStatus::found)count=std::move(date.steps);
                    }
                }
            }
        }
        auto output=body.complete?engine.apply_analyzed(body.id,input,count.v):
            apply_total(engine,body,input,count.v,evaluated,&ready,false);
        return_child(*child,header,values,std::move(output),count.v);
        return true;
    }

    static void return_child(const ChildPlan& child,const pid_row& header,Vector& values,
                             Vector output,mpz_srcptr paid){
        scatter_child(child,values,std::move(output));
        auto& timer=values[header.variable[0][0]];
        mpz_sub(timer.v,timer.v,paid);
        if(header.size[2]){
            auto& counter=values[header.variable[2][0]];
            mpz_add(counter.v,counter.v,paid);
        }
    }

    bool advance_paid_child(Word& word,Vector& values){
        const auto& header=word.events.front().row;
        const auto& timer=values[header.variable[0][0]];
        if(word.deltas||word.calls>1+hierarchy_payments::max_calls||
           word.width>2+hierarchy_payments::max_width||
           word.events.size()>hierarchy_payments::max_rows+2*word.calls||
           mpz_cmp_ui(timer.v,65536)<0||mpz_sizeinbase(timer.v,2)>hierarchy_payments::clock_bits)
            return false;
        const auto& child=child_link(word,0);
        const auto& body=*child.recipe;
        if(!body.identity_part||!body.has_calls)return false;
        auto& nested=*body.parts.front().word;
        auto& plan=hierarchy_plan(nested,console.get());
        auto input=gather_child(child,values);
        if(!payment_candidate(nested,input,timer.v))return false;
        std::size_t observed=pending;
        if(header.size[1]){
            const auto guard=std::find(child.map.begin(),child.map.end(),header.variable[1][0]);
            if(guard!=child.map.end()){
                const auto owner=body.owner(static_cast<std::size_t>(guard-child.map.begin()));
                if(owner.part==0)observed=owner.local;
            }
        }
        // Prove the normalized child calendar before the parent's generic
        // nested lowering, which can otherwise iterate the child literally.
        if(auto result=run_ordered_payments(nested,plan,input,timer.v,observed,false,nullptr,false)){
            return_child(child,header,values,std::move(result->values),result->steps.v);
            return true;
        }
        return false;
    }

    static void apply_private_chain(const ChainWord& word,Vector& values){
        const auto& syntax=*word.chain;
        const auto first=syntax.offsets[word.layer];
        for(auto layer=word.layer;layer<syntax.depth();++layer){
            const auto index=syntax.offsets[layer];
            auto& timer=values[index-first];
            if(zero(timer))return;
            if(syntax.offsets[layer+1]-index==2){
                auto& counter=values[index-first+1];
                if(zero(counter))mpz_swap(counter.v,timer.v);
                else{
                    mpz_add(counter.v,counter.v,timer.v);
                    mpz_set_ui(timer.v,0);
                }
            }else mpz_set_ui(timer.v,0);
        }
        numeric_row(word.event_at(word.calls).row,values);
    }

    static BoundedZero private_chain_date(const ChainWord& word,const Part& part,const Vector& values,
                                          mpz_srcptr horizon,std::size_t observed){
        const auto& syntax=*word.chain;
        const auto first=syntax.offsets[word.layer];
        const auto controls=syntax.offsets.back()-first;
        // Calls and the leaf are private. At the first zero timer, all deeper
        // coordinates keep their initial values. The outer timer is then zero.
        for(auto layer=word.layer;layer<syntax.depth();++layer){
            const auto timer=syntax.offsets[layer]-first;
            if(zero(values[part.map[timer]])||timer>observed)
                return {BoundedStatus::never,copy(horizon)};
            if(timer==observed)return {BoundedStatus::found,Z(1ul)};
        }
        const auto& leaf=syntax.leaf;
        const auto first_source=controls+leaf.variable[0][0];
        const bool reads_first=observed==first_source;
        if(reads_first||(leaf.size[0]==2&&observed==controls+leaf.variable[0][1])){
            for(unsigned i=0;i<leaf.size[1];++i)
                if(zero(values[part.map[controls+leaf.variable[1][i]]]))
                    return {BoundedStatus::never,copy(horizon)};
            if(leaf.size[0]==1)return {BoundedStatus::found,Z(1ul)};
            const auto other=controls+leaf.variable[0][reads_first?1:0];
            if(mpz_cmp(values[part.map[observed]].v,values[part.map[other]].v)<=0)
                return {BoundedStatus::found,Z(1ul)};
        }
        return {BoundedStatus::never,copy(horizon)};
    }

    ExactEvaluation run_hierarchy(Engine& engine,Word& word,Vector values,mpz_srcptr horizon,
                                  std::size_t stop,bool split_body=true,bool dates=false,bool* never=nullptr,
                                  bool allow_feedback=true){
        ExactEvaluation out;
        out.values=std::move(values);
        auto& state=out.values;
        if(never)*never=false;
        const auto prove_never=[&](){if(never)*never=true;};
        const auto found=[&](){return stop!=pending&&zero(state[stop]);};
        if(found()){
            out.terminated=out.has_first_zero=true;
            return out;
        }
        out.steps=copy(horizon);
        if(!mpz_sgn(horizon))return out;
        if(word.packed_chain){
            apply_private_chain(static_cast<const ChainWord&>(word),state);
            if(found()){
                out.steps=out.first_zero=Z(1ul);
                out.terminated=out.has_first_zero=true;
            }else prove_never();
            return out;
        }
        const bool single=word.single_root_call();
        if(single){
            const auto header=word.event_at(0).row;
            if(zero(state[header.variable[0][0]])||(header.size[1]&&zero(state[header.variable[1][0]]))){
                prove_never();
                return out;
            }
        }
        auto& plan=hierarchy_plan(word,console.get());
        if(single&&word.calls>1&&!dates&&advance_paid_child(word,state)){
            if(found()){
                out.steps=out.first_zero=Z(1ul);
                out.terminated=out.has_first_zero=true;
            }else prove_never();
            return out;
        }
        if(plan.payments)if(auto result=run_ordered_payments(word,plan,state,horizon,stop,dates,never,true))
            return std::move(*result);
        constexpr unsigned long ordered_horizon=384;
        constexpr unsigned ordered_prefix=8;
        constexpr unsigned feedback_prefix=8;
        const bool ordered_candidate=word.call_spans.size()>1&&word.call_spans.size()<=8&&
            word.width<=hierarchy_lower::max_width&&word.events.size()<=hierarchy_clock::max_rows;
        const bool feedback_candidate=allow_feedback&&word.width<=hierarchy_lower::max_width&&!word.packed_chain&&
            word.events.size()<=hierarchy_feedback::max_events&&
            (!plan.feedback_checked||(plan.feedback&&!plan.feedback->payload_only)||
             ((plan.feedback||plan.feedback_payload_pending)&&
              mpz_cmp_ui(horizon,hierarchy_feedback::payload_horizon)>=0));
        if(dates&&stop!=pending){
            if(!hierarchy_consumes(word,plan,0,word.events.size(),stop)){prove_never();return out;}
            if(auto timer=isolated_timer_zero(engine,word,state,horizon,stop)){
                out.steps=std::move(timer->steps);
                if(timer->status==BoundedStatus::found){
                    out.first_zero=out.steps;
                    out.terminated=out.has_first_zero=true;
                }else if(timer->status==BoundedStatus::never)prove_never();
                return out;
            }
            const bool cheap_dag=plan.date_bound_checked&&plan.date_bound.passes&&
                plan.date_bound.single_row_children&&mpz_cmp_ui(horizon,plan.date_bound.passes)>=0;
            if(!single&&!cheap_dag&&!word.deltas&&word.width<=hierarchy_support_stop::max_width&&
               word.events.size()<=hierarchy_support_stop::max_events&&
               (mpz_cmp_ui(horizon,8)>=0||(mpz_cmp_ui(horizon,2)>=0&&
                std::any_of(word.call_spans.begin(),word.call_spans.end(),[&](const auto& span){
                    return mpz_cmp_ui(state[word.events[span.first].row.variable[0][0]].v,256)>0;
                })))){
                if(auto date=hierarchy_support_date(word,state,stop,horizon)){
                    if(date->status==BoundedStatus::found){
                        out.steps=std::move(date->steps);
                        out.first_zero=out.steps;
                        out.terminated=out.has_first_zero=true;
                    }else prove_never();
                    return out;
                }
            }
        }
        const bool payments_possible=(dates||stop==pending||mpz_cmp_ui(horizon,65536)>=0)&&
            payment_candidate(word,state,horizon);
        const bool payments_early=payments_possible&&mpz_cmp_ui(horizon,65536)>=0;
        if(payments_early)
            if(auto result=run_ordered_payments(word,plan,state,horizon,stop,dates,never,false))
                return std::move(*result);
        if(dates||mpz_cmp_ui(horizon,8)>=0){
            if(auto result=hierarchy_summary(engine,word,plan,plan.root,0,word.events.size(),state,horizon,stop,dates))
                return std::move(*result);
            if(const auto* pieces=hierarchy_pieces(word,plan))return run_pieces(engine,*pieces,state,horizon,stop,dates,never);
        }
        if(dates&&word.calls==1&&mpz_cmp_ui(horizon,8)>=0&&word.children.count(0))
            if(auto result=run_rearmed_d0(engine,word,plan,state,horizon,stop,true,never))return std::move(*result);
        unsigned date_bound=0;
        bool simple_bound=false;
        if(dates&&stop!=pending){
            if(!single&&mpz_cmp_ui(horizon,8)>=0){
                if(!plan.date_bound_checked){
                    plan.date_bound=hierarchy_stop_dag::prove(word.width,word.events,plan.next);
                    plan.date_bound_checked=true;
                }
                const auto bound=plan.date_bound.passes;
                if(bound&&mpz_cmp_ui(horizon,bound)>=0){
                    date_bound=bound;
                    simple_bound=plan.date_bound.single_row_children;
                }
            }
            // Multi-row children may produce enormous values outside the STOP slice.
            // Keep the existing projection and accelerator admission on the original T.
            if(!simple_bound)if(auto date=hierarchy_date_projection(engine,word,plan,state,horizon,stop)){
                out.steps=std::move(date->steps);
                if(date->status==BoundedStatus::found){
                    out.first_zero=out.steps;
                    out.terminated=out.has_first_zero=true;
                }else if(date_bound||date->status==BoundedStatus::never)prove_never();
                return out;
            }
        }
        if(dates&&mpz_cmp_ui(horizon,64)>=0&&word.call_spans.size()==1&&
           word.call_spans.front().second-word.call_spans.front().first>3&&autonomous_clock(word,plan)&&
           !lowered_hierarchy(word,plan,state))
            if(auto result=run_autonomous_clock(engine,word,plan,state,horizon,stop,dates,never))return std::move(*result);
        if(dates&&!simple_bound&&ordered_candidate&&mpz_cmp_ui(horizon,ordered_horizon)>=0)
            if(auto result=run_ordered_clocks(engine,word,plan,state,horizon,stop,dates,never))return std::move(*result);
        if(payments_possible&&!payments_early&&!simple_bound){
            if(!dates){
                if(auto lowered=run_lowered_hierarchy(engine,word,plan,state,horizon,stop,dates,never))
                    return std::move(*lowered);
                if(auto autonomous=run_autonomous_clock(engine,word,plan,state,horizon,stop,dates,never))
                    return std::move(*autonomous);
            }
            if(auto result=run_ordered_payments(word,plan,state,horizon,stop,dates,never,false))
                return std::move(*result);
        }
        if(dates&&!simple_bound&&feedback_candidate&&mpz_cmp_ui(horizon,64)>=0&&
           std::none_of(word.call_spans.begin(),word.call_spans.end(),[&](const auto& span){
               const auto& header=word.events[span.first].row;
               return header.size[1]&&header.variable[1][0]==stop;
           }))if(auto result=run_feedback_clocks(engine,word,plan,state,horizon,stop,dates,never))return std::move(*result);
        if(word.calls>word.call_spans.size()&&std::any_of(word.call_spans.begin(),word.call_spans.end(),
            [&](const auto& span){
                const auto& header=word.events[span.first].row;
                return mpz_cmp_ui(state[header.variable[0][0]].v,64)>=0&&
                    (!header.size[1]||!zero(state[header.variable[1][0]]));
            }))if(auto result=run_lowered_hierarchy(engine,word,plan,state,horizon,stop,dates,never))
                return std::move(*result);
        if(single){
            if(!word.events[1].kind&&plan.next[1]==word.events.size()-1&&
               advance_child(engine,word,plan,state,0,0,split_body)){
                if(found()){
                    out.steps=out.first_zero=Z(1ul);
                    out.terminated=out.has_first_zero=true;
                }else prove_never();
                return out;
            }
        }
        auto work=copy(horizon);
        if(mpz_cmp_ui(horizon,1)>0){
            if(plan.settled_after==pending)plan.settled_after=hierarchy_settles(word);
            if(plan.settled_after&&compare_size(horizon,plan.settled_after)>0)work=size_number(plan.settled_after);
        }
        if(date_bound&&mpz_cmp_ui(work.v,date_bound)>0)mpz_set_ui(work.v,date_bound);
        enum class WaitAttempt : unsigned char { ready, pending, declined };
        constexpr unsigned long wait_horizon=256;
        struct Frame {
            std::size_t begin,end,pc,call,direct=0;
            Z remaining;
            HierarchyFramePlan* prepared=nullptr;
            std::unique_ptr<hierarchy_accel::Repeat> repeat;
            const HierarchyPeel* peeled=nullptr;
            WaitAttempt wait=WaitAttempt::ready;
            unsigned char quiet=0;
            bool acted=false,guard_can_fall=false,check_idle=false,single=false,called=false;

            Frame(std::size_t first,std::size_t last,std::size_t owner,const Z& limit):
                begin(first),end(last),pc(first),call(owner),remaining(limit){}
        };
        std::vector<Frame> frames;
        std::vector<std::size_t> peel_scratch;
        unsigned lowering_probe=word.packed_chain||word.width>hierarchy_lower::max_width||
            word.events.size()>hierarchy_lower::max_input||mpz_cmp_ui(work.v,12)<0?4:0;
        unsigned ordered_probe=ordered_candidate&&mpz_cmp_ui(work.v,ordered_horizon)>=0?0:ordered_prefix;
        unsigned feedback_probe=feedback_candidate&&mpz_cmp_ui(work.v,64)>=0?0:feedback_prefix;
        const auto prepare_frame=[&](Frame& frame,HierarchyFramePlan* prepared,bool lone_call){
            frame.prepared=prepared;
            frame.single=lone_call;
            if(!prepared)return;
            frame.check_idle=!lone_call&&mpz_cmp_ui(frame.remaining.v,16)>=0;
            if(!lone_call&&word.width<=64&&mpz_cmp_ui(frame.remaining.v,64)>=0){
                if(!prepared->repeat_projection){
                    prepared->repeat_projection=hierarchy_accel::project(word.width,word.events,frame.begin,frame.end);
                    if(console)console->hierarchy_changed(plan);
                }
                frame.repeat=std::make_unique<hierarchy_accel::Repeat>(*prepared->repeat_projection,state);
            }
        };
        const auto consider_idle=[&](Frame& frame,const pid_row& header){
            if(frame.prepared&&!frame.single&&mpz_cmp_ui(frame.remaining.v,16)>=0&&
               (zero(state[header.variable[0][0]])||(header.size[1]&&zero(state[header.variable[1][0]]))))
                frame.check_idle=true;
        };
        const auto inactive=mpz_cmp_ui(work.v,16)>=0?hierarchy_activation(word,plan,state):
            std::vector<unsigned char>();
        bool try_pruning=!inactive.empty()&&hierarchy_prune_candidate(word,state,work.v);
        bool try_rearmed=word.calls==1&&mpz_cmp_ui(work.v,9)>=0;
        frames.emplace_back(0,word.events.size(),pending,work);
        prepare_frame(frames.back(),&plan.root,single);
        for(;;){
            auto& frame=frames.back();
            std::optional<BoundedZero> idle;
            if(frame.pc==frame.begin&&(frame.check_idle||frame.wait==WaitAttempt::pending)){
                const auto observed=frame.call==pending?stop:frame.guard_can_fall?
                    word.events[frame.call].row.variable[1][0]:pending;
                const bool dates_for_frame=dates&&frame.call==pending;
                if(frame.check_idle){
                    frame.check_idle=false;
                    idle=hierarchy_idle(engine,word,plan,*frame.prepared,inactive,frame.begin,frame.end,state,
                        frame.remaining.v,observed,dates_for_frame,frame.peeled);
                }
                if(!idle&&frame.wait==WaitAttempt::pending){
                    frame.wait=WaitAttempt::declined;
                    idle=hierarchy_wait(engine,word,plan,*frame.prepared,frame.begin,frame.end,state,
                        frame.remaining.v,observed,dates_for_frame,frame.peeled);
                    if(idle&&idle->status!=BoundedStatus::found&&mpz_cmp(idle->steps.v,frame.remaining.v)<0){
                        mpz_sub(frame.remaining.v,frame.remaining.v,idle->steps.v);
                        if(frame.repeat)frame.repeat->skipped(idle->steps.v);
                        idle.reset();
                    }
                }
            }
            if(frame.pc==frame.end||idle){
                if(idle)mpz_sub(frame.remaining.v,frame.remaining.v,idle->steps.v);
                else mpz_sub_ui(frame.remaining.v,frame.remaining.v,1);
                if(frame.call==pending){
                    if(found()||(idle&&idle->status==BoundedStatus::found)){
                        mpz_sub(out.steps.v,work.v,frame.remaining.v);
                        out.first_zero=out.steps;
                        out.terminated=out.has_first_zero=true;
                        return out;
                    }
                    if(idle){if(date_bound||idle->status==BoundedStatus::never)prove_never();return out;}
                    if(!frame.acted||frame.single){prove_never();return out;}
                    if(frame.repeat&&frame.repeat->observe(state,frame.remaining)){
                        prove_never();
                        lowering_probe=4;
                        ordered_probe=ordered_prefix;
                        feedback_probe=feedback_prefix;
                    }
                    if(zero(frame.remaining)&&(date_bound||(plan.settled_after&&plan.settled_after!=pending&&
                       compare_size(work.v,plan.settled_after)>=0)))prove_never();
                    if(zero(frame.remaining))return out;
                    // Cheap real passes preserve early STOP and simple cycles.
                    const bool try_lowering=lowering_probe<4&&++lowering_probe==4&&mpz_cmp_ui(frame.remaining.v,8)>=0;
                    const bool try_ordered=ordered_probe<ordered_prefix&&++ordered_probe==ordered_prefix;
                    const bool try_feedback=feedback_probe<feedback_prefix&&++feedback_probe==feedback_prefix;
                    if(try_lowering||try_ordered||try_feedback){
                        std::optional<ExactEvaluation> result;
                        if(try_lowering){
                            result=run_lowered_hierarchy(engine,word,plan,state,frame.remaining.v,stop,dates,never);
                            if(!result)result=run_autonomous_clock(engine,word,plan,state,frame.remaining.v,stop,dates,never);
                        }
                        if(!result&&try_ordered)result=run_ordered_clocks(engine,word,plan,state,frame.remaining.v,stop,dates,never);
                        if(!result&&try_feedback)result=run_feedback_clocks(engine,word,plan,state,frame.remaining.v,stop,dates,never);
                        if(result){
                            if(result->terminated){
                                Z prefix;
                                mpz_sub(prefix.v,work.v,frame.remaining.v);
                                mpz_add(result->steps.v,result->steps.v,prefix.v);
                                result->first_zero=result->steps;
                            }else{
                                result->steps=copy(horizon);
                                if(date_bound)prove_never();
                            }
                            return std::move(*result);
                        }
                    }
                    if(try_rearmed){
                        // The original pass learns the canonical child link.
                        try_rearmed=false;
                        if(mpz_cmp_ui(frame.remaining.v,8)>=0){
                            if(auto result=run_rearmed_d0(engine,word,plan,state,frame.remaining.v,stop,dates,never)){
                                if(result->terminated){
                                    Z prefix;
                                    mpz_sub(prefix.v,work.v,frame.remaining.v);
                                    mpz_add(result->steps.v,result->steps.v,prefix.v);
                                    result->first_zero=result->steps;
                                }else{
                                    result->steps=copy(horizon);
                                    if(date_bound)prove_never();
                                }
                                return std::move(*result);
                            }
                        }
                    }
                    if(try_pruning){
                        // Let the original first pass learn the calls it visits.
                        // The inactivity proof remains valid for the suffix.
                        try_pruning=false;
                        if(mpz_cmp_ui(frame.remaining.v,8)>=0){
                            if(const auto* pieces=pruned_hierarchy_pieces(word,plan,inactive)){
                                const bool proved=never&&*never;
                                auto result=run_pieces(engine,*pieces,state,frame.remaining.v,stop,dates,never,&word);
                                if(result.terminated){
                                    Z prefix;
                                    mpz_sub(prefix.v,work.v,frame.remaining.v);
                                    mpz_add(result.steps.v,result.steps.v,prefix.v);
                                    result.first_zero=result.steps;
                                }else{
                                    result.steps=copy(horizon);
                                    if(proved||date_bound||(plan.settled_after&&plan.settled_after!=pending&&
                                       compare_size(work.v,plan.settled_after)>=0))prove_never();
                                }
                                return result;
                            }
                        }
                    }
                }else{
                    const auto& header=word.events[frame.call].row;
                    const bool stopped=frame.guard_can_fall&&zero(state[header.variable[1][0]]);
                    if(!stopped&&(!frame.acted||frame.single))mpz_set_ui(frame.remaining.v,0);
                    if(!stopped&&frame.repeat)frame.repeat->observe(state,frame.remaining);
                    if(stopped||zero(frame.remaining)){
                        auto& timer=state[header.variable[0][0]];
                        if(header.size[2]||frame.peeled){
                            Z count;
                            mpz_sub(count.v,timer.v,frame.remaining.v);
                            if(frame.peeled){
                                const auto& body=frame.peeled->body;
                                auto output=engine.apply_analyzed(body.recipe->id,gather_child(body,state),count.v);
                                scatter_child(body,state,std::move(output));
                            }
                            if(header.size[2]){
                                auto& counter=state[header.variable[2][0]];
                                mpz_add(counter.v,counter.v,count.v);
                            }
                        }
                        mpz_swap(timer.v,frame.remaining.v);
                        frames.pop_back();
                        frames.back().acted=true;
                        consider_idle(frames.back(),header);
                        continue;
                    }
                }
                if(!frame.called&&frame.wait==WaitAttempt::ready&&frame.prepared&&!frame.single&&
                   mpz_cmp_ui(frame.remaining.v,wait_horizon)>=0&&++frame.quiet==4)
                    frame.wait=WaitAttempt::pending;
                frame.pc=frame.begin;
                frame.direct=0;
                frame.acted=frame.called=false;
                continue;
            }
            const auto pc=frame.pc;
            const auto& event=word.events[pc];
            frame.pc=plan.next[pc];
            if(!event.kind){
                frame.acted|=hierarchy_residual_span(engine,word,plan,pc,frame.pc,state,frame.peeled);
                continue;
            }
            const auto direct=frame.call==pending?frame.direct++:pending;
            const auto& header=event.row;
            const auto& timer=state[header.variable[0][0]];
            if(!inactive.empty()&&inactive[pc])continue;
            if(zero(timer)||(header.size[1]&&zero(state[header.variable[1][0]])))continue;
            frame.called=true;
            frame.quiet=0;
            frame.wait=WaitAttempt::ready;
            const auto begin=pc+1,end=frame.pc-1;
            const bool flat=!word.events[begin].kind&&plan.next[begin]==end;
            const bool lone_call=word.events[begin].kind==1&&plan.next[begin]==end;
            const bool long_call=mpz_cmp_ui(timer.v,3)>0;
            const bool guard_can_fall=header.size[1]&&(!long_call||
                hierarchy_consumes(word,plan,begin,end,header.variable[1][0]));
            HierarchyFramePlan* prepared=nullptr;
            if(!flat&&!lone_call&&mpz_cmp_ui(timer.v,8)>=0){
                auto frame_plan=plan.frames.try_emplace(pc);
                prepared=&frame_plan.first->second;
                if(frame_plan.second&&console)console->hierarchy_changed(plan);
                if(!prepared->acceleration&&!hierarchy_summary_candidate(word,plan,begin,end)){
                    prepared->acceleration.emplace();
                    if(console)console->hierarchy_changed(plan);
                }
                const auto observed=guard_can_fall?header.variable[1][0]:pending;
                if(auto result=hierarchy_summary(engine,word,plan,*prepared,begin,end,state,timer.v,observed,false)){
                    state=std::move(result->values);
                    auto& rest=state[header.variable[0][0]];
                    mpz_sub(rest.v,rest.v,result->steps.v);
                    if(header.size[2]){
                        auto& counter=state[header.variable[2][0]];
                        mpz_add(counter.v,counter.v,result->steps.v);
                    }
                    frame.acted=true;
                    consider_idle(frame,header);
                    continue;
                }
            }
            if(advance_child(engine,word,plan,state,pc,direct,split_body)){
                frame.acted=true;
                consider_idle(frame,header);
                continue;
            }
            const auto* peeled=long_call?peel_body(word,plan,pc,peel_scratch):nullptr;
            frames.emplace_back(begin,end,pc,timer);
            frames.back().peeled=peeled;
            frames.back().guard_can_fall=guard_can_fall;
            prepare_frame(frames.back(),prepared,lone_call);
        }
    }
    std::shared_ptr<ResourceOperator> resource_operator(std::shared_ptr<Core> matrix,RectRows debit){
        auto key=resource_key(*matrix,debit);auto old=resource_operators.find(key);
        if(old!=resource_operators.end())return old->second;
        auto op=std::make_shared<ResourceOperator>();op->matrix=std::move(matrix);op->debit=std::move(debit);
        key.debit=&op->debit;resource_operators.emplace(key,op);
        if(console)console->record([&]{console->resource_operators.emplace(op.get());});
        return op;
    }
    std::shared_ptr<ResourceOperator> resource_operator(std::shared_ptr<Core> matrix,Vector debit){auto n=matrix->matrix.n;RectRows rows(debit.size()/n);for(std::size_t row=0;row<rows.size();++row)for(std::size_t col=0;col<n;++col)if(!zero(debit[row*n+col]))rows[row].emplace_back(col,std::move(debit[row*n+col]));return resource_operator(std::move(matrix),std::move(rows));}
    static RectRows resource_debit_product(const RectRows& left,const Matrix& matrix,const RectRows& add,mpz_srcptr cap=nullptr){
        profile(matrix);auto n=matrix.n;RectRows rows(left.size());Vector values(n);std::vector<std::size_t> touched;
        for(std::size_t row=0;row<rows.size();++row){
            if(left[row].empty()){rows[row]=add[row];continue;}
            for(const auto& term:add[row]){values[term.first]=term.second;touched.push_back(term.first);}
            for(const auto& term:left[row])for(auto at=matrix.offsets[term.first];at<matrix.offsets[term.first+1];++at){
                const auto col=matrix.columns[at];auto& value=values[col];
                if(cap&&mpz_cmp(value.v,cap)>=0)continue;
                if(zero(value))touched.push_back(col);
                add_product(value,term.second,matrix.a[term.first*n+col]);
                if(cap&&mpz_cmp(value.v,cap)>0)mpz_set(value.v,cap);
            }
            std::sort(touched.begin(),touched.end());rows[row].reserve(touched.size());
            for(auto col:touched)rows[row].emplace_back(col,std::move(values[col]));
            touched.clear();
        }
        return rows;
    }
    std::shared_ptr<ResourceOperator> compose_resource(const std::shared_ptr<ResourceOperator>& first,const std::shared_ptr<ResourceOperator>& last){auto n=first->matrix->matrix.n;if(n!=last->matrix->matrix.n||first->debit.size()!=last->debit.size())throw std::invalid_argument("resource operator dimensions differ");return resource_operator(product(last->matrix,first->matrix),resource_debit_product(last->debit,first->matrix->matrix,first->debit));}
    std::shared_ptr<ResourceOperator> resource_square(const std::shared_ptr<ResourceOperator>& base,std::size_t bit){
        if(!bit)return base;
        auto& powers=base->powers;
        const auto available=std::min(bit,powers.size());
        auto previous=available?powers[available-1].lock():base;
        if(!previous)throw std::logic_error("cached resource square expired");
        if(available==bit)return previous;
        if(console)console->record([&]{console->resource_operators.emplace(base.get());});
        while(powers.size()<bit){previous=compose_resource(previous,previous);powers.emplace_back(previous);}
        return previous;
    }
    static void add_resource_form(SparseRow& row,const Z* coefficients,std::size_t width){
        std::size_t at=0;
        for(std::size_t col=0;col<width;++col)if(!zero(coefficients[col])){
            while(at<row.size()&&row[at].first<col)++at;
            if(at<row.size()&&row[at].first==col)mpz_add(row[at].second.v,row[at].second.v,coefficients[col].v);
            else row.emplace(row.begin()+static_cast<std::ptrdiff_t>(at),col,coefficients[col]);
            ++at;
        }
    }
    static Matrix resource_matrix(const SparseOperator& sparse){
        auto matrix=identity(sparse.width);
        for(const auto& row:sparse.rows){
            const auto start=row.first*sparse.width;
            mpz_set_ui(matrix.a[start+row.first].v,0);
            for(const auto& term:*row.second)matrix.a[start+term.first]=term.second;
        }
        return matrix;
    }
    static bool resource_matrix_matches(const SparseOperator& sparse,const Matrix& matrix){
        if(sparse.width!=matrix.n)return false;
        auto changed=sparse.rows.begin();
        for(std::size_t row=0;row<matrix.n;++row){
            const auto* coefficients=matrix.a.data()+row*matrix.n;
            if(changed==sparse.rows.end()||changed->first!=row){
                for(std::size_t col=0;col<matrix.n;++col)
                    if(!(col==row?one(coefficients[col]):zero(coefficients[col])))return false;
                continue;
            }
            const auto& terms=*changed->second;
            auto term=terms.begin();
            for(std::size_t col=0;col<matrix.n;++col){
                if(term!=terms.end()&&term->first==col){
                    if(mpz_cmp(term->second.v,coefficients[col].v))return false;
                    ++term;
                }else if(!zero(coefficients[col]))return false;
            }
            ++changed;
        }
        return true;
    }
    static void append_resource_block(Matrix& state,RectRows& debit,const SparseResourceEdge& edge){
        debit=resource_debit_product(edge.debit,state,debit);
        const auto n=state.n;
        const auto& rows=edge.state.rows;
        // Every output row depends on the same preceding state.
        Vector changed(rows.size()*n);
        for(std::size_t i=0;i<rows.size();++i){
            for(const auto& term:*rows[i].second){
                const auto k=term.first;
                for(auto at=state.offsets[k];at<state.offsets[k+1];++at){
                    const auto col=state.columns[at];
                    add_product(changed[i*n+col],term.second,state.a[k*n+col]);
                }
            }
        }
        for(std::size_t i=0;i<rows.size();++i)
            std::swap_ranges(changed.begin()+i*n,changed.begin()+(i+1)*n,state.a.begin()+rows[i].first*n);
        state.profiled=false;
    }
    const std::shared_ptr<ResourceOperator>& resource_dense(ResourceNode& node){
        if(!node.op){
            node.op=resource_operator(intern(resource_matrix(node.sparse->state)),node.sparse->debit);
            node.sparse.reset();
        }
        return node.op;
    }
    ResourceNode& resource_node(Word& w,const Z& input,const std::string& key){
        auto& p=*w.resource();
        auto cached=p.nodes.find(key);
        if(cached!=p.nodes.end())return cached->second;
        ResourceNode node;
        node.next=input;
        const bool sparse=w.width>=32;
        Matrix m;
        if(!sparse)m=identity(w.width);
        ChangedRows changed;
        const auto empty=sparse?std::make_shared<const SparseRow>():nullptr;
        RectRows debit(p.resources.size());
        for(std::size_t pc=0;pc<w.rows().size();++pc){const auto& row=w.rows()[pc];bool enabled=true;for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i)if(!tstbit(node.next.v,row.variable[role][i]))enabled=false;if(!enabled)continue;
            bool barrier=false;for(unsigned i=0;i<row.size[2];++i)if(p.index[row.variable[2][i]]!=pending)barrier=true;auto source=static_cast<std::size_t>(row.variable[0][0]);auto r=p.index[source];if(row.size[0]==1){if(r!=pending)barrier=true;}else{auto other=static_cast<std::size_t>(row.variable[0][1]);if(r==pending){r=p.index[other];}else if(p.index[other]!=pending)barrier=true;else source=other;if(r==pending)throw std::logic_error("resource delta has no selected finite source");}
            if(barrier){node.barrier=pc;break;}
            if(sparse){
                const auto amount=projected_row(changed,source);
                if(row.size[0]==2)debit[r]=sum_sparse_rows(debit[r],*amount);
                for(unsigned i=0;i<row.size[2];++i)
                    add_projected_row(changed,row.variable[2][i],amount);
                set_projected_row(changed,source,empty);
            }else{
                auto* amount=m.a.data()+source*w.width;
                if(row.size[0]==2)add_resource_form(debit[r],amount,w.width);
                for(std::size_t col=0;col<w.width;++col)if(!zero(amount[col])){
                    for(unsigned i=0;i<row.size[2];++i){
                        auto& target=m.a[row.variable[2][i]*w.width+col];
                        mpz_add(target.v,target.v,amount[col].v);
                    }
                    mpz_set_ui(amount[col].v,0);
                }
            }
            for(unsigned i=0;i<row.size[2];++i)setbit(node.next.v,row.variable[2][i]);clearbit(node.next.v,source);
        }
        if(sparse){
            SparseOperator state{w.width,{}};
            state.rows.reserve(changed.size());
            auto terms=w.width-changed.size();
            for(auto& row:changed){
                terms+=row.second->size();
                state.rows.emplace_back(row.first,std::move(row.second));
            }
            if(terms/w.width<=w.width/4)
                node.sparse=std::make_shared<SparseResourceEdge>(
                    SparseResourceEdge{std::move(state),std::move(debit)});
            else m=resource_matrix(state);
        }
        if(!node.sparse)node.op=resource_operator(intern(std::move(m)),std::move(debit));
        auto& saved=p.nodes.emplace(key,std::move(node)).first->second;
        specialized_changed(w);
        return saved;
    }
    static Vector resource_debit(const RectRows& rows,const Vector& values,mpz_srcptr cap=nullptr){Vector out(rows.size());for(std::size_t row=0;row<out.size();++row)for(const auto& term:rows[row]){add_product(out[row],term.second,values[term.first]);if(cap&&mpz_cmp(out[row].v,cap)>0){mpz_set(out[row].v,cap);break;}}return out;}
    static Vector resource_debit(const ResourceOperator& op,const Vector& values,mpz_srcptr cap=nullptr){return resource_debit(op.debit,values,cap);}
    static bool resource_safe(const ResourcePlan& p,const Vector& values,const Vector& debit){for(std::size_t i=0;i<debit.size();++i)if(!zero(debit[i])&&mpz_cmp(debit[i].v,values[p.resources[i]].v)>=0)return false;return true;}
    static Z resource_potential(const ResourcePlan& p,const Vector& values){Z total;for(std::size_t i=0;i<values.size();++i)add_product(total,p.weights[i],values[i]);return total;}
    static void resource_cap(const ResourcePlan& p,Vector& values){auto total=resource_potential(p,values);mpz_add_ui(total.v,total.v,1);for(std::size_t i=0;i<values.size();++i)if(zero(p.weights[i])&&mpz_cmp(values[i].v,total.v)>0)values[i]=total;}
    static void resource_literal(Word& w,Vector& values){auto& p=*w.resource();auto cap=resource_potential(p,values);mpz_add_ui(cap.v,cap.v,1);for(const auto& row:w.rows()){auto source=row.variable[0][0],least=source;if(zero(values[source]))continue;if(row.size[0]==2){auto other=row.variable[0][1];if(zero(values[other]))continue;if(mpz_cmp(values[other].v,values[source].v)<0)least=other;}bool enabled=true;for(unsigned i=0;i<row.size[1];++i)if(zero(values[row.variable[1][i]]))enabled=false;if(!enabled)continue;for(unsigned i=0;i<row.size[2];++i){auto target=row.variable[2][i];mpz_add(values[target].v,values[target].v,values[least].v);if(zero(p.weights[target])&&mpz_cmp(values[target].v,cap.v)>0)values[target]=cap;}if(row.size[0]==2){auto other=least==source?row.variable[0][1]:source;mpz_sub(values[other].v,values[other].v,values[least].v);}mpz_set_ui(values[least].v,0);}resource_cap(p,values);}
    static Vector resource_subtract(const ResourcePlan& p,Vector out,const Vector& debit,bool capped){
        for(std::size_t i=0;i<debit.size();++i)
            mpz_sub(out[p.resources[i]].v,out[p.resources[i]].v,debit[i].v);
        if(capped)resource_cap(p,out);
        return out;
    }
    static Vector resource_advance(const ResourcePlan& p,const ResourceOperator& op,const Vector& values,const Vector& debit,bool capped){
        return resource_subtract(p,mv(op.matrix->matrix,values),debit,capped);
    }
    static void advance_resource_edge(const ResourcePlan& p,const ResourceNode& node,Vector& values,const Vector& debit,bool capped){
        if(node.op){
            values=resource_advance(p,*node.op,values,debit,capped);
            return;
        }
        apply_delta_projection(node.sparse->state,values,numeric_limit::bits!=0);
        numeric_limit::check_state(values);
        values=resource_subtract(p,std::move(values),debit,capped);
    }
    /* Query-local saturated powers are not mathematical cache entries. */
    static bool resource_observers_failed(ResourceCycle& cycle){cycle.scalar=0;cycle.ratios=Vector();cycle.derivatives=std::vector<RectRows>();cycle.observer_alias=std::vector<std::size_t>();return false;}
    static bool resource_ratios(ResourceCycle& cycle,const Vector& values){
        if(cycle.scalar>=0)return cycle.scalar==1;
        const auto& op=*cycle.op;
        const auto& m=op.matrix->matrix;
        profile(m);
        cycle.ratios=Vector(op.debit.size());
        cycle.derivatives.resize(op.debit.size());
        cycle.observer_alias.resize(op.debit.size());
        std::size_t retained=0;
        std::unordered_map<ResourceObserverKey,std::size_t,ResourceObserverHash,ResourceObserverEqual>
            proofs(0,ResourceObserverHash{},ResourceObserverEqual{values});
        const bool share=op.debit.size()>3;
        for(std::size_t r=0;r<op.debit.size();++r){
            cycle.observer_alias[r]=r;
            const auto& row=op.debit[r];
            if(row.empty())continue;
            std::size_t pivot=pending;
            if(share){
                std::size_t hash=0;
                for(const auto& term:row)if(!zero(values[term.first])){
                    if(pivot==pending)pivot=term.first;
                    mix_hash(hash,term.first);
                    hash_integer(hash,term.second);
                }
                if(pivot!=pending){
                    const auto proof=proofs.try_emplace(ResourceObserverKey{&row,hash},r);
                    if(!proof.second){
                        cycle.observer_alias[r]=proof.first->second;
                        continue;
                    }
                }
            }
            Vector original(values.size()),projected(values.size());
            for(const auto& term:row)if(!zero(values[term.first])){
                if(pivot==pending)pivot=term.first;
                original[term.first]=term.second;
                for(auto at=m.offsets[term.first];at<m.offsets[term.first+1];++at){
                    auto col=m.columns[at];
                    if(!zero(values[col]))add_product(projected[col],term.second,m.a[term.first*m.n+col]);
                }
            }
            if(pivot==pending){
                mpz_set_ui(cycle.ratios[r].v,1);
                continue;
            }
            bool scalar=mpz_divisible_p(projected[pivot].v,original[pivot].v)!=0;
            if(scalar){
                mpz_divexact(cycle.ratios[r].v,projected[pivot].v,original[pivot].v);
                Z expected;
                for(std::size_t col=0;col<values.size();++col)if(!zero(values[col])){
                    mpz_mul(expected.v,cycle.ratios[r].v,original[col].v);
                    if(mpz_cmp(expected.v,projected[col].v)){scalar=false;break;}
                }
            }
            if(scalar)continue;
            bool closed=false;
            auto cursor=std::move(original);
            for(std::size_t degree=1;degree<=values.size();++degree){
                SparseRow difference;
                for(std::size_t col=0;col<values.size();++col)if(!zero(values[col])){
                    mpz_sub(projected[col].v,projected[col].v,cursor[col].v);
                    if(mpz_sgn(projected[col].v)<0)return resource_observers_failed(cycle);
                    if(!zero(projected[col]))difference.emplace_back(col,projected[col]);
                }
                if(difference.empty()){closed=true;break;}
                retained+=difference.size();
                if(retained>std::max<std::size_t>(128,values.size()*4))return resource_observers_failed(cycle);
                cycle.derivatives[r].push_back(std::move(difference));
                cursor=std::move(projected);
                projected=Vector(values.size());
                for(const auto& term:cycle.derivatives[r].back())
                    for(auto at=m.offsets[term.first];at<m.offsets[term.first+1];++at){
                        auto col=m.columns[at];
                        if(!zero(values[col]))add_product(projected[col],term.second,m.a[term.first*m.n+col]);
                    }
            }
            if(!closed)return resource_observers_failed(cycle);
        }
        cycle.scalar=1;
        return true;
    }
    static Z resource_ceil_log(const Z& value,const Z& ratio){const numeric_limit::Scope comparison(0);if(mpz_cmp_ui(value.v,1)<=0)return Z();if(mpz_cmp(ratio.v,value.v)>=0)return Z(1ul);Z previous;mpz_sub_ui(previous.v,value.v,1);if(mpz_popcount(ratio.v)==1){auto shift=mpz_scan1(ratio.v,0);auto bits=mpz_sizeinbase(previous.v,2);return size_number((bits-1)/shift+1);}if(mpz_cmp_ui(ratio.v,62)<=0){auto digits=mpz_sizeinbase(previous.v,static_cast<int>(mpz_get_ui(ratio.v)));auto lower=scalar_power(ratio,size_number(digits-1).v);return size_number(mpz_cmp(lower.v,value.v)>=0?digits-1:digits);}auto bits=mpz_sizeinbase(value.v,2),base_bits=mpz_sizeinbase(ratio.v,2)-1;std::size_t low=0,high=(bits-1)/base_bits+1;while(low+1<high){auto middle=low+(high-low)/2;auto power=scalar_power(ratio,size_number(middle).v);if(mpz_cmp(power.v,value.v)>=0)high=middle;else low=middle;}return size_number(high);}
    static Vector resource_polynomial_coefficients(const ResourceCycle& cycle,std::size_t row,const Vector& values,const Z& first){row=cycle.observer_alias[row];Vector out;out.push_back(first);for(const auto& derivative:cycle.derivatives[row]){Z value;for(const auto& term:derivative)add_product(value,term.second,values[term.first]);out.push_back(std::move(value));}return out;}
    static Z resource_polynomial(const Vector& coefficients,mpz_srcptr count){Z total,choose(1ul),factor;for(std::size_t degree=1;degree<=coefficients.size()&&compare_size(count,degree)>=0;++degree){subtract_size(factor.v,count,degree-1);mpz_mul(choose.v,choose.v,factor.v);mpz_divexact(choose.v,choose.v,size_number(degree).v);add_product(total,coefficients[degree-1],choose);}return total;}
    static Z resource_polynomial_crossing(const Vector& coefficients,const Z& fuel){if(coefficients.size()==1){Z out;mpz_cdiv_q(out.v,fuel.v,coefficients.front().v);return out;}if(coefficients.size()==2){const auto& slope=coefficients[1];Z linear,radical,out,divisor;mpz_mul_ui(linear.v,coefficients[0].v,2);mpz_sub(linear.v,linear.v,slope.v);mpz_mul(radical.v,slope.v,fuel.v);mpz_mul_ui(radical.v,radical.v,8);mpz_addmul(radical.v,linear.v,linear.v);mpz_sqrt(radical.v,radical.v);mpz_sub(out.v,radical.v,linear.v);mpz_mul_ui(divisor.v,slope.v,2);mpz_fdiv_q(out.v,out.v,divisor.v);if(mpz_sgn(out.v)<0)mpz_set_ui(out.v,0);auto total=resource_polynomial(coefficients,out.v);if(mpz_cmp(total.v,fuel.v)<0)mpz_add_ui(out.v,out.v,1);return out;}Z target=fuel;for(std::size_t degree=2;degree<=coefficients.size();++degree)mpz_mul(target.v,target.v,size_number(degree).v);mpz_cdiv_q(target.v,target.v,coefficients.back().v);Z high;auto exact=mpz_root(high.v,target.v,static_cast<unsigned long>(coefficients.size()));if(!exact)mpz_add_ui(high.v,high.v,1);mpz_add(high.v,high.v,size_number(coefficients.size()-1).v);for(;;){auto total=resource_polynomial(coefficients,high.v);Z excess,slope=coefficients.front(),choose(1ul),factor;mpz_sub(excess.v,total.v,fuel.v);for(std::size_t degree=1;degree<coefficients.size()&&compare_size(high.v,degree)>0;++degree){subtract_size(factor.v,high.v,degree);mpz_mul(choose.v,choose.v,factor.v);mpz_divexact(choose.v,choose.v,size_number(degree).v);add_product(slope,coefficients[degree],choose);}Z step;mpz_fdiv_q(step.v,excess.v,slope.v);if(zero(step))return high;mpz_sub(high.v,high.v,step.v);}}
    static Z resource_scalar_count(const ResourcePlan& p,const Vector& values,const Vector& debit,const ResourceCycle& cycle,const Z& limit,bool limited){Z count=limit;bool have=limited;for(std::size_t r=0;r<debit.size();++r)if(!zero(debit[r])){auto observer=cycle.observer_alias[r];Z candidate;if(!cycle.derivatives[observer].empty()){auto coefficients=resource_polynomial_coefficients(cycle,r,values,debit[r]);candidate=resource_polynomial_crossing(coefficients,values[p.resources[r]]);mpz_sub_ui(candidate.v,candidate.v,1);}else if(one(cycle.ratios[observer])){mpz_sub_ui(candidate.v,values[p.resources[r]].v,1);mpz_fdiv_q(candidate.v,candidate.v,debit[r].v);}else{Z target,coefficient;mpz_sub_ui(coefficient.v,cycle.ratios[observer].v,1);mpz_mul(target.v,values[p.resources[r]].v,coefficient.v);mpz_cdiv_q(target.v,target.v,debit[r].v);mpz_add_ui(target.v,target.v,1);candidate=resource_ceil_log(target,cycle.ratios[observer]);mpz_sub_ui(candidate.v,candidate.v,1);}if(!have||mpz_cmp(candidate.v,count.v)<0){count=std::move(candidate);have=true;}}return count;}
    static Z resource_polynomial_capped(const Vector& coefficients,mpz_srcptr count,mpz_srcptr cap){
        Z total,remaining,whole,choose;
        for(std::size_t i=0;i<coefficients.size()&&compare_size(count,i)>0;++i){
            const auto& coefficient=coefficients[i];
            if(zero(coefficient))continue;
            mpz_sub(remaining.v,cap,total.v);
            if(mpz_cmp(remaining.v,coefficient.v)<=0)return copy(cap);
            mpz_sub_ui(whole.v,remaining.v,1);
            mpz_fdiv_q(whole.v,whole.v,coefficient.v);
            const auto degree=static_cast<unsigned long>(i+1);
            if(numeric_limit::binomial_exceeds(count,degree,mpz_sizeinbase(whole.v,2)))return copy(cap);
            mpz_bin_ui(choose.v,count,degree);
            add_product(total,coefficient,choose);
            if(mpz_cmp(total.v,cap)>=0)return copy(cap);
        }
        return total;
    }
    Vector resource_scalar_debit(const Vector& debit,ResourceCycle& cycle,const Vector& values,
                                 mpz_srcptr count,const std::vector<std::size_t>* reserves=nullptr,
                                 mpz_srcptr cap=nullptr){
        Vector cost(debit.size());
        if(!mpz_sgn(count))return cost;
        for(std::size_t r=0;r<cost.size();++r)if(!zero(debit[r])){
            const auto observer=cycle.observer_alias[r];
            if(observer!=r){cost[r]=cost[observer];continue;}
            const auto fuel=reserves?values[(*reserves)[r]].v:cap;
            if(fuel&&!mpz_sgn(fuel)){cost[r]=Z(1ul);continue;}
            const auto& ratio=cycle.ratios[r];
            if(!cycle.derivatives[r].empty()){
                auto coefficients=resource_polynomial_coefficients(cycle,r,values,debit[r]);
                cost[r]=fuel?resource_polynomial_capped(coefficients,count,fuel):
                                 resource_polynomial(coefficients,count);
            }else if(zero(ratio)||mpz_cmp_ui(count,1)==0){
                cost[r]=debit[r];
            }else if(one(ratio)){
                if(fuel){
                    Z crossing;mpz_cdiv_q(crossing.v,fuel,debit[r].v);
                    if(mpz_cmp(count,crossing.v)>=0){mpz_set(cost[r].v,fuel);continue;}
                }
                mpz_mul(cost[r].v,debit[r].v,count);
            }else{
                Z factor,divisor;
                mpz_sub_ui(divisor.v,ratio.v,1);
                if(fuel){
                    // The debit is observed only until it reaches the remaining fuel.
                    Z threshold;
                    mpz_mul(threshold.v,fuel,divisor.v);
                    mpz_cdiv_q(threshold.v,threshold.v,debit[r].v);
                    mpz_add_ui(threshold.v,threshold.v,1);
                    factor=resource_power_cap(ratio,count,threshold);
                    if(mpz_cmp(factor.v,threshold.v)>=0){mpz_set(cost[r].v,fuel);continue;}
                }else if(mpz_popcount(ratio.v)==1)factor=scalar_power(ratio,count);
                else{
                    if(cycle.ratio_powers.empty())cycle.ratio_powers.resize(debit.size());
                    if(!cycle.ratio_powers[r]){
                        auto scalar=blank(1);scalar.a[0]=ratio;
                        cycle.ratio_powers[r]=intern(std::move(scalar));
                    }
                    factor=power(*cycle.ratio_powers[r],count)->a[0];
                }
                mpz_sub_ui(factor.v,factor.v,1);
                mpz_divexact(factor.v,factor.v,divisor.v);
                mpz_mul(cost[r].v,debit[r].v,factor.v);
            }
        }
        return cost;
    }
    static ResourceOperator resource_saturated(const ResourceOperator& op,const Z& cap){ResourceOperator out;out.matrix=std::make_shared<Core>();out.matrix->matrix=op.matrix->matrix;for(auto& value:out.matrix->matrix.a)if(mpz_cmp(value.v,cap.v)>0)value=cap;out.matrix->matrix.profiled=false;out.matrix->matrix.max_bits=out.matrix->matrix.total_bits=0;out.debit=op.debit;for(auto& row:out.debit)for(auto& term:row)if(mpz_cmp(term.second.v,cap.v)>0)term.second=cap;return out;}
    static ResourceOperator resource_saturated_square(const ResourceOperator& op,const Z& cap){const auto& m=op.matrix->matrix;profile(m);auto n=m.n;ResourceOperator out;out.matrix=std::make_shared<Core>();out.matrix->matrix=blank(n);for(std::size_t i=0;i<n;++i)for(auto ik=m.offsets[i];ik<m.offsets[i+1];++ik){auto k=m.columns[ik];for(auto kj=m.offsets[k];kj<m.offsets[k+1];++kj){auto j=m.columns[kj];auto& value=out.matrix->matrix.a[i*n+j];if(mpz_cmp(value.v,cap.v)<0){add_product(value,m.a[i*n+k],m.a[k*n+j]);if(mpz_cmp(value.v,cap.v)>0)value=cap;}}}out.debit=resource_debit_product(op.debit,m,op.debit,cap.v);return out;}
    static Z resource_power_cap(const Z& base,mpz_srcptr count,const Z& cap){if(!mpz_sgn(count))return Z(1ul);if(zero(base)||one(base))return base;if(mpz_cmp(base.v,cap.v)>=0)return cap;auto bits=mpz_sizeinbase(base.v,2)-1,cap_bits=mpz_sizeinbase(cap.v,2);if(compare_size(count,(cap_bits-1)/bits+1)>=0)return cap;const numeric_limit::Scope comparison(0);auto power=scalar_power(base,count);if(mpz_cmp(power.v,cap.v)>0)return cap;return power;}
    void resource_state(const ResourcePlan* p,ResourceCycle& cycle,const Vector& values){
        if(cycle.state_kind)return;
        auto& base=*cycle.op->matrix;
        auto mask=values_mask(values);
        if(p)for(auto v:p->resources)clearbit(mask.v,v);
        auto& reduced=plan(base,mask.v);
        cycle.indices=reduced.indices;
        cycle.state=reduced.core.lock();
        const auto& m=cycle.state->matrix;
        profile(m);
        bool diagonal=true,unit=true;
        std::vector<std::size_t> count(m.n);
        for(std::size_t i=0;i<m.n;++i){
            if(!one(m.a[i*m.n+i]))unit=false;
            count[i]=m.offsets[i+1]-m.offsets[i]-!zero(m.a[i*m.n+i]);
            if(count[i])diagonal=false;
        }
        if(diagonal){cycle.state_kind=2;return;}
        bool functional=true;
        std::vector<std::size_t> following(m.n);
        for(std::size_t i=0;i<m.n;++i){
            if(m.offsets[i+1]!=m.offsets[i]+1){functional=false;break;}
            const auto col=m.columns[m.offsets[i]];
            if(!one(m.a[i*m.n+col])){functional=false;break;}
            following[i]=col;
        }
        if(functional){
            cycle.state_kind=4;
            cycle.functional=std::make_shared<ResourceFunctional>(std::move(following));
            std::vector<std::size_t> inverse(values.size(),pending);
            for(std::size_t i=0;i<cycle.indices.size();++i)inverse[cycle.indices[i]]=i;
            cycle.functional_debit.resize(cycle.op->debit.size());
            for(std::size_t r=0;r<cycle.op->debit.size();++r)
                for(const auto& term:cycle.op->debit[r])
                    if(inverse[term.first]!=pending)
                        cycle.functional_debit[r].emplace_back(inverse[term.first],term.second);
            return;
        }
        cycle.state_kind=1;
        if(!unit)return;

        // For a wide sparse operator, transpose only its off-diagonal
        // adjacency. Kahn's scan then visits each dependency at most once.
        std::vector<std::size_t> offsets,targets;
        if(m.n>=32&&m.columns.size()/m.n<=m.n/4){
            offsets.resize(m.n+1);
            for(std::size_t row=0;row<m.n;++row)
                for(auto at=m.offsets[row];at<m.offsets[row+1];++at)
                    if(m.columns[at]!=row)++offsets[m.columns[at]+1];
            for(std::size_t source=0;source<m.n;++source)offsets[source+1]+=offsets[source];
            targets.resize(offsets.back());
            auto cursor=offsets;
            for(std::size_t row=0;row<m.n;++row)
                for(auto at=m.offsets[row];at<m.offsets[row+1];++at)
                    if(m.columns[at]!=row)targets[cursor[m.columns[at]]++]=row;
        }
        std::vector<std::size_t> level(m.n),queue;
        queue.reserve(m.n);
        for(std::size_t i=0;i<m.n;++i)if(!count[i])queue.push_back(i);
        const auto visit=[&](std::size_t source,std::size_t target){
            level[target]=std::max(level[target],level[source]+1);
            if(!--count[target])queue.push_back(target);
        };
        for(std::size_t at=0;at<queue.size();++at){
            const auto source=queue[at];
            cycle.state_degree=std::max(cycle.state_degree,level[source]);
            if(offsets.empty()){
                for(std::size_t target=0;target<m.n;++target)
                    if(target!=source&&!zero(m.a[target*m.n+source]))visit(source,target);
            }else{
                for(auto edge=offsets[source];edge<offsets[source+1];++edge)
                    visit(source,targets[edge]);
            }
        }
        if(queue.size()==m.n)cycle.state_kind=3;
    }
    Vector resource_cycle_values(const ResourcePlan* p,ResourceCycle& cycle,mpz_srcptr count,const Vector& values,bool capped,mpz_srcptr explicit_cap=nullptr){if(!mpz_sgn(count))return values;resource_state(p,cycle,values);Vector compact;compact.reserve(cycle.indices.size());for(auto i:cycle.indices)compact.push_back(values[i]);auto& core=*cycle.state;const auto& m=core.matrix;auto n=m.n;Vector out;Z cap;if(capped){if(explicit_cap)mpz_set(cap.v,explicit_cap);else{cap=resource_potential(*p,values);mpz_add_ui(cap.v,cap.v,1);}}if(cycle.state_kind==2&&!capped)out=apply_numeric(core,compact,count);
        else if(cycle.state_kind==2){out=Vector(n);for(std::size_t i=0;i<n;++i)if(!zero(compact[i])){auto factor=capped?resource_power_cap(m.a[i*n+i],count,cap):scalar_power(m.a[i*n+i],count);mpz_mul(out[i].v,compact[i].v,factor.v);if(capped&&mpz_cmp(out[i].v,cap.v)>0)out[i]=cap;}}
        else if(cycle.state_kind==4)out=cycle.functional->state(compact,count);
        else if(cycle.state_kind==3){
            out=compact;
            auto term=compact;
            Z choose(1ul),factor;
            const bool bounded=!capped&&numeric_limit::bits;
            const bool monotone=compare_size(count,cycle.state_degree*2)>=0;
            const auto accumulate=[&](Z& result,const Z& a,const Z& b){
                if(bounded)limited_product(result,a,b);
                else add_product(result,a,b);
                if(capped&&mpz_cmp(result.v,cap.v)>0)result=cap;
            };
            for(std::size_t degree=1;degree<=cycle.state_degree&&compare_size(count,degree)>=0;++degree){
                Vector next(n);
                for(std::size_t i=0;i<n;++i)for(auto at=m.offsets[i];at<m.offsets[i+1];++at){
                    auto j=m.columns[at];
                    if(i!=j)accumulate(next[i],m.a[i*n+j],term[j]);
                }
                if(std::all_of(next.begin(),next.end(),zero))break;
                term=std::move(next);
                if(bounded)numeric_limit::binomial(choose.v,count,static_cast<unsigned long>(degree));
                else if(!capped||!monotone||mpz_cmp(choose.v,cap.v)<0){
                    subtract_size(factor.v,count,degree-1);
                    mpz_mul(choose.v,choose.v,factor.v);
                    mpz_divexact(choose.v,choose.v,size_number(degree).v);
                    if(capped&&monotone&&mpz_cmp(choose.v,cap.v)>0)choose=cap;
                }
                for(std::size_t i=0;i<n;++i)accumulate(out[i],choose,term[i]);
            }
            if(bounded)numeric_limit::check_state(out);
        }
        else if(!capped)out=apply_numeric(core,compact,count);
        else{out=compact;auto first=mv(m,compact);bool fixed=true;for(std::size_t i=0;i<first.size();++i){if(mpz_cmp(first[i].v,cap.v)>0)first[i]=cap;if(mpz_cmp(first[i].v,compact[i].v))fixed=false;}if(!fixed){ResourceOperator base;base.matrix=cycle.state;auto square=resource_saturated(base,cap);auto bits=mpz_sizeinbase(count,2);for(std::size_t bit=0;bit<bits;++bit){if(tstbit(count,bit)){out=mv(square.matrix->matrix,out);for(auto& value:out)if(mpz_cmp(value.v,cap.v)>0)value=cap;}if(bit+1<bits)square=resource_saturated_square(square,cap);}}}
        Vector result(values.size());if(p)for(auto v:p->resources)result[v]=values[v];for(std::size_t i=0;i<cycle.indices.size();++i)result[cycle.indices[i]]=std::move(out[i]);return result;}
    Z resource_functional_count(const ResourcePlan& p,ResourceCycle& cycle,const Vector& values,ResourceFunctionalQuery& query,const Z& limit,bool limited){auto& graph=*cycle.functional;auto initial=query.debit(size_number(graph.height).v);Z low,high;if(!resource_safe(p,values,initial)){low=Z(1ul);high=size_number(graph.height);}else{bool have=false;for(std::size_t r=0;r<query.rows.size();++r){if(zero(values[p.resources[r]]))continue;Z cost;std::size_t height=0;for(const auto& term:query.rows[r]){auto owner=graph.owner[term.first],length=graph.cycles[owner].size();Z factor;mpz_divexact(factor.v,graph.period.v,size_number(length).v);mpz_mul(factor.v,factor.v,query.masses[owner].v);add_product(cost,term.second,factor);height=std::max(height,length);}if(zero(cost))continue;Z center;mpz_sub(center.v,values[p.resources[r]].v,initial[r].v);mpz_mul(center.v,center.v,graph.period.v);mpz_fdiv_q(center.v,center.v,cost.v);Z lower,upper;subtract_size(lower.v,center.v,height-1);if(mpz_cmp_ui(lower.v,1)<0)lower=Z(1ul);mpz_add(upper.v,center.v,size_number(height+1).v);mpz_add(lower.v,lower.v,size_number(graph.height).v);mpz_add(upper.v,upper.v,size_number(graph.height).v);if(!have||mpz_cmp(lower.v,low.v)<0)low=std::move(lower);if(!have||mpz_cmp(upper.v,high.v)<0)high=std::move(upper);have=true;}if(!have)return limited?limit:Z();}if(limited){if(mpz_cmp(low.v,limit.v)>0)return limit;if(mpz_cmp(high.v,limit.v)>0)high=limit;if(resource_safe(p,values,query.debit(high.v)))return limit;}while(mpz_cmp(low.v,high.v)<0){Z middle;mpz_add(middle.v,low.v,high.v);mpz_fdiv_q_2exp(middle.v,middle.v,1);if(resource_safe(p,values,query.debit(middle.v))){mpz_add_ui(low.v,middle.v,1);}else high=std::move(middle);}mpz_sub_ui(low.v,low.v,1);return low;}
    ResourceCycle* resource_stride(const ResourcePlan& p,ResourceCycle& cycle,const Vector& values,const Vector& debit,const Z& limit,bool limited){if(limited&&mpz_cmp_ui(limit.v,128)<0)return nullptr;if(cycle.stride_checked)return cycle.stride2.get();for(std::size_t r=0;r<debit.size();++r)if(!zero(debit[r])&&mpz_sizeinbase(values[p.resources[r]].v,2)<128)return nullptr;cycle.stride_checked=true;resource_state(&p,cycle,values);if(cycle.state_kind!=1)return nullptr;const auto& m=cycle.state->matrix;profile(m);for(std::size_t i=0;i<m.n;++i){Z diagonal;for(auto at=m.offsets[i];at<m.offsets[i+1];++at){auto k=m.columns[at];add_product(diagonal,m.a[i*m.n+k],m.a[k*m.n+i]);}if(!one(diagonal))return nullptr;}auto macro=std::make_shared<ResourceCycle>();macro->op=resource_square(cycle.op,1);resource_state(&p,*macro,values);if(macro->state_kind!=3||!resource_ratios(*macro,values))return nullptr;cycle.stride2=std::move(macro);return cycle.stride2.get();}
    static void validate_resource_recipe(const Word& w,bool tail,const std::shared_ptr<Recipe>& recipe,const std::vector<std::size_t>& mapping){
        std::vector<pid_row> rows;std::set<std::size_t> used;for(const auto& row:w.rows()){bool omit=row.size[0]==2;if(tail)for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i)if(!zero(w.resource()->weights[row.variable[role][i]]))omit=true;if(omit)continue;rows.push_back(row);for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)used.insert(row.variable[role][i]);}std::vector<std::size_t> expected(used.begin(),used.end());if(mapping!=expected)throw std::invalid_argument("finite source derived map differs");if(rows.empty()){if(recipe)throw std::invalid_argument("empty finite source body has a recipe");return;}if(!recipe||recipe->width!=mapping.size()||!recipe->d0_complete)throw std::invalid_argument("finite source body requires D0 recipe");std::vector<std::size_t> parent(mapping.size()),cursors(recipe->parts.size());for(std::size_t i=0;i<parent.size();++i)parent[i]=i;auto root=[&](std::size_t v){while(parent[v]!=v){parent[v]=parent[parent[v]];v=parent[v];}return v;};auto local=[&](std::size_t v){return static_cast<std::size_t>(std::lower_bound(mapping.begin(),mapping.end(),v)-mapping.begin());};
        for(const auto& row:rows){auto source=local(row.variable[0][0]);auto owner=recipe->owner(source).part;if(owner==pending)throw std::invalid_argument("derived instruction source is readonly");const auto& part=recipe->parts[owner];if((part.word->family!=Family::uniform&&part.word->family!=Family::guarded)||cursors[owner]>=part.word->rows().size())throw std::invalid_argument("derived component instruction differs");const auto& actual=part.word->rows()[cursors[owner]++];for(unsigned role=0;role<3;++role){if(row.size[role]!=actual.size[role])throw std::invalid_argument("derived instruction arity differs");std::size_t a[2]={0,0},b[2]={0,0};for(unsigned i=0;i<row.size[role];++i){a[i]=row.variable[role][i];b[i]=mapping[part.map[actual.variable[role][i]]];auto variable=local(a[i]);if(recipe->owner(variable).part!=pending){if(recipe->owner(variable).part!=owner)throw std::invalid_argument("derived components share mutable variables");parent[root(variable)]=root(source);}}if(row.size[role]==2){if(a[0]>a[1])std::swap(a[0],a[1]);if(b[0]>b[1])std::swap(b[0],b[1]);}if(a[0]!=b[0]||a[1]!=b[1])throw std::invalid_argument("derived instruction variables differ");}}
        for(std::size_t i=0;i<recipe->parts.size();++i){const auto& part=recipe->parts[i];if(cursors[i]!=part.word->rows().size())throw std::invalid_argument("derived component has extra instructions");auto representative=root(part.map[part.word->owned.front()]);for(auto v:part.word->owned)if(root(part.map[v])!=representative)throw std::invalid_argument("derived component is disconnected");}
    }
    void resource_ordinary(Word& w){auto& p=*w.resource();if(p.ordinary_ready)return;std::vector<pid_row> rows;std::set<std::size_t> used;for(const auto& row:w.rows()){if(row.size[0]==2)continue;rows.push_back(row);if(row.size[2]>1)p.noninflating=false;for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)used.insert(row.variable[role][i]);}p.ordinary_map.assign(used.begin(),used.end());if(!rows.empty()){std::vector<Event> events;for(auto row:rows){for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)row.variable[role][i]=static_cast<unsigned long>(std::lower_bound(p.ordinary_map.begin(),p.ordinary_map.end(),row.variable[role][i])-p.ordinary_map.begin());events.push_back(Event{0,row});}p.ordinary=decompose_events(p.ordinary_map.size(),std::move(events));}p.ordinary_ready=true;specialized_changed(w);}
    ResourceInactive& resource_inactive_node(Engine& engine,Word& w,const Vector& values,const Vector& input){auto& p=*w.resource();auto key=values_mask(values).str();auto prior=p.inactive.find(key);if(prior!=p.inactive.end())return *prior->second;auto node=std::make_shared<ResourceInactive>();std::vector<std::size_t> pred(w.width);for(std::size_t i=0;i<w.width;++i)pred[i]=zero(values[i])?pending:i;bool gather=true;if(p.ordinary)for(const auto& part:p.ordinary->parts){Z mask;for(std::size_t i=0;i<part.map.size();++i)if(!zero(input[part.map[i]]))setbit(mask.v,i);auto fp=finite(*part.word);std::vector<std::size_t> local;if(fp){auto event=first_event(engine,*fp,mask);if(event.kind==1&&(node->event.kind!=1||mpz_cmp(event.value.v,node->event.value.v)<0))node->event=std::move(event);auto fused=fusion(engine,*fp,mask);if(fused)local=fused->graph->pred;else gather=false;}else if(gather){auto& h=handle(engine.prepare_word(part.word->id));std::shared_ptr<Core> matrix;if(h.guard){auto leaf=guard_leaf(*h.guard,mask.v);if(!guard_invariant(*h.guard,leaf)){gather=false;continue;}matrix=guard_matrix(*h.guard,mask.v);}else matrix=h.core;Z compact;for(std::size_t i=0;i<h.active.size();++i)if(tstbit(mask.v,h.active[i]))setbit(compact.v,i);auto reached=reachable(*matrix,compact);profile(matrix->matrix);std::vector<std::size_t> inverse(part.word->width,pending);for(std::size_t i=0;i<h.active.size();++i)inverse[h.active[i]]=i;local.assign(part.word->width,pending);for(std::size_t i=0;i<local.size();++i)if(tstbit(mask.v,i))local[i]=i;for(auto row:part.word->owned){local[row]=pending;if(inverse[row]==pending)continue;auto atrow=inverse[row];for(auto at=matrix->matrix.offsets[atrow];at<matrix->matrix.offsets[atrow+1];++at){auto col=matrix->matrix.columns[at];if(!tstbit(reached.v,col))continue;if(local[row]!=pending||!one(matrix->matrix.a[atrow*matrix->matrix.n+col])){gather=false;break;}local[row]=h.active[col];}}}if(gather)for(auto row:part.word->owned){auto global=p.ordinary_map[part.map[row]],source=local[row];pred[global]=source==pending?pending:p.ordinary_map[part.map[source]];}}
        if(gather){std::vector<bool> used(w.width,false);for(auto source:pred)if(source!=pending){if(used[source]){gather=false;break;}used[source]=true;}}if(gather){node->graph=gather_graph(pred);node->zeros.assign(w.width,pending);const auto& graph=*node->graph;for(std::size_t block=0;block<graph.cyclic.size();++block){auto begin=graph.starts[block],end=graph.starts[block+1],next=end;if(graph.cyclic[block]){auto first=begin;while(first<end&&!zero(values[graph.order[first]]))++first;if(first==end)continue;next=first+(end-begin);}for(auto at=end;at-->begin;){if(zero(values[graph.order[at]]))next=at;node->zeros[graph.order[at]]=next-at;}}}return *p.inactive.emplace(std::move(key),std::move(node)).first->second;}
    bool resource_inactive(Engine& engine,Word& w,Vector& values,mpz_srcptr horizon,std::size_t stop,Z& elapsed,Z& remaining,bool& terminated){auto& p=*w.resource();const auto& recipe=p.ordinary;Vector input;input.reserve(p.ordinary_map.size());for(auto v:p.ordinary_map)input.push_back(values[v]);auto& node=resource_inactive_node(engine,w,values,input);if(node.graph){bool event=node.event.kind==1&&(!horizon||mpz_cmp(node.event.value.v,remaining.v)<0);if(!horizon){auto tau=node.zeros[stop];if(tau!=pending&&(!event||compare_size(node.event.value.v,tau)>=0)){mpz_add(elapsed.v,elapsed.v,size_number(tau).v);terminated=true;return true;}if(!event){terminated=false;return true;}}auto count=event?node.event.value:remaining;if(!zero(count)){values=apply_fusion(nullptr,values,*node.graph,count.v);mpz_add(elapsed.v,elapsed.v,count.v);if(horizon)mpz_sub(remaining.v,remaining.v,count.v);}if(!event){terminated=false;return true;}if(horizon)numeric_pass(w,values);else resource_literal(w,values);mpz_add_ui(elapsed.v,elapsed.v,1);if(horizon)mpz_sub_ui(remaining.v,remaining.v,1);return false;}EventAnswer best;if(recipe)for(const auto& part:recipe->parts){auto fp=finite(*part.word);if(!fp)continue;Z mask;for(std::size_t i=0;i<part.map.size();++i)if(!zero(input[part.map[i]]))setbit(mask.v,i);auto hit=first_event(engine,*fp,mask,horizon?remaining.v:nullptr);if(hit.kind==1&&(!horizon||mpz_cmp(hit.value.v,remaining.v)<0)&&(best.kind!=1||mpz_cmp(hit.value.v,best.value.v)<0))best=std::move(hit);}
        if(!horizon&&recipe){auto found=std::lower_bound(p.ordinary_map.begin(),p.ordinary_map.end(),stop);if(found!=p.ordinary_map.end()&&*found==stop){Z tau;if(engine.first_zero_known_from_state(recipe->id,input,static_cast<std::size_t>(found-p.ordinary_map.begin()),tau)&&(best.kind!=1||mpz_cmp(tau.v,best.value.v)<=0)){mpz_add(elapsed.v,elapsed.v,tau.v);terminated=true;return true;}}}
        if(best.kind!=1){if(!horizon){terminated=false;return true;}if(recipe){auto out=engine.apply_analyzed(recipe->id,input,remaining.v);for(std::size_t i=0;i<p.ordinary_map.size();++i)values[p.ordinary_map[i]]=std::move(out[i]);}mpz_add(elapsed.v,elapsed.v,remaining.v);terminated=false;return true;}
        if(!zero(best.value)){if(recipe){auto out=engine.apply_analyzed(recipe->id,input,best.value.v);for(std::size_t i=0;i<p.ordinary_map.size();++i)values[p.ordinary_map[i]]=std::move(out[i]);}if(!horizon)resource_cap(p,values);mpz_add(elapsed.v,elapsed.v,best.value.v);if(horizon)mpz_sub(remaining.v,remaining.v,best.value.v);}
        if(horizon)numeric_pass(w,values);else resource_literal(w,values);mpz_add_ui(elapsed.v,elapsed.v,1);if(horizon)mpz_sub_ui(remaining.v,remaining.v,1);return false;
    }
    void resource_numeric_operator(ResourceCycle& cycle){
        if(cycle.numeric_op)return;
        std::vector<std::size_t> inverse(cycle.op->matrix->matrix.n,pending);
        for(std::size_t i=0;i<cycle.indices.size();++i)inverse[cycle.indices[i]]=i;
        RectRows rows;
        std::unordered_multimap<std::size_t,std::size_t> groups;
        std::vector<std::size_t> numeric_group;
        numeric_group.reserve(cycle.op->debit.size());
        for(const auto& original:cycle.op->debit){
            std::size_t hash=0,size=0;
            for(const auto& term:original){
                const auto column=inverse[term.first];
                if(column==pending)continue;
                mix_hash(hash,column);
                hash_integer(hash,term.second);
                ++size;
            }
            const auto range=groups.equal_range(hash);
            const auto found=std::find_if(range.first,range.second,[&](const auto& group){
                const auto& row=rows[group.second];
                if(row.size()!=size)return false;
                auto next=row.begin();
                for(const auto& term:original){
                    const auto column=inverse[term.first];
                    if(column==pending)continue;
                    if(next->first!=column||mpz_cmp(next->second.v,term.second.v))return false;
                    ++next;
                }
                return true;
            });
            if(found!=range.second){
                numeric_group.push_back(found->second);
                continue;
            }
            SparseRow row;
            row.reserve(size);
            for(const auto& term:original){
                const auto column=inverse[term.first];
                if(column!=pending)row.emplace_back(column,term.second);
            }
            groups.emplace(hash,rows.size());
            numeric_group.push_back(rows.size());
            rows.push_back(std::move(row));
        }
        cycle.numeric_op=resource_operator(cycle.state,std::move(rows));
        cycle.numeric_group=std::move(numeric_group);
    }
    Z resource_numeric_lift(const ResourcePlan& p,ResourceCycle& cycle,Vector& values,const Z& limit,bool limited,bool capped){resource_numeric_operator(cycle);auto base=cycle.numeric_op;Vector compact;for(auto i:cycle.indices)compact.push_back(values[i]);Vector fuels(base->debit.size()),consumed(base->debit.size());std::vector<bool> initialized(fuels.size(),false);for(std::size_t r=0;r<p.resources.size();++r){auto group=cycle.numeric_group[r];if(!initialized[group]||mpz_cmp(values[p.resources[r]].v,fuels[group].v)<0)fuels[group]=values[p.resources[r]];initialized[group]=true;}auto safe=[&](const Vector& cost){for(std::size_t r=0;r<cost.size();++r)if(!zero(cost[r])&&mpz_cmp(cost[r].v,fuels[r].v)>=0)return false;return true;};Z cap;if(capped){cap=resource_potential(p,values);mpz_add_ui(cap.v,cap.v,1);}std::vector<ResourceOperator> temporary;if(capped)temporary.push_back(resource_saturated(*base,cap));std::size_t top=0;Z block_count(1ul);for(;;){if(limited&&mpz_cmp(block_count.v,limit.v)>0)break;const auto& op=capped?temporary[top]:*resource_square(base,top);if(!safe(resource_debit(op,compact,capped?cap.v:nullptr)))break;++top;mpz_mul_2exp(block_count.v,block_count.v,1);if(capped)temporary.push_back(resource_saturated_square(temporary.back(),cap));}Z taken;for(std::size_t bit=top+1;bit-->0;){Z amount;mpz_setbit(amount.v,bit_index(bit));Z trial;mpz_add(trial.v,taken.v,amount.v);if(limited&&mpz_cmp(trial.v,limit.v)>0)continue;const auto& op=capped?temporary[bit]:*resource_square(base,bit);auto cost=resource_debit(op,compact,capped?cap.v:nullptr);if(!safe(cost))continue;compact=mv(op.matrix->matrix,compact);if(capped)for(auto& value:compact)if(mpz_cmp(value.v,cap.v)>0)value=cap;for(std::size_t r=0;r<cost.size();++r){mpz_sub(fuels[r].v,fuels[r].v,cost[r].v);mpz_add(consumed[r].v,consumed[r].v,cost[r].v);}taken=std::move(trial);}for(std::size_t i=0;i<cycle.indices.size();++i)values[cycle.indices[i]]=std::move(compact[i]);for(std::size_t r=0;r<p.resources.size();++r)mpz_sub(values[p.resources[r]].v,values[p.resources[r]].v,consumed[cycle.numeric_group[r]].v);if(capped)resource_cap(p,values);return taken;}
    void resource_tail(Word& w){auto& p=*w.resource();if(p.tail_ready)return;std::vector<pid_row> rows;std::set<std::size_t> used;for(const auto& row:w.rows()){bool disabled=false;for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i)if(!zero(p.weights[row.variable[role][i]]))disabled=true;if(disabled)continue;if(row.size[0]!=1)throw std::logic_error("finite-source tail contains active delta");rows.push_back(row);for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)used.insert(row.variable[role][i]);}p.tail_map.assign(used.begin(),used.end());if(!rows.empty()){std::vector<Event> events;for(auto row:rows){for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)row.variable[role][i]=static_cast<unsigned long>(std::lower_bound(p.tail_map.begin(),p.tail_map.end(),row.variable[role][i])-p.tail_map.begin());events.push_back(Event{0,row});}p.tail=decompose_events(p.tail_map.size(),std::move(events));}p.tail_ready=true;specialized_changed(w);}
    void resource_prefix(Word& w,const std::vector<Z>& masks,const std::vector<ResourceNode*>& edges){
        if(masks.size()<4)return;
        auto& p=*w.resource();
        auto key=masks.front().str();
        auto old=p.prefixes.find(key);
        if(old!=p.prefixes.end()&&old->second->masks.size()>=masks.size())return;
        const auto& end=p.nodes.at(masks.back().str()).next;
        if(mpz_cmp(end.v,masks.front().v)==0)return;
        auto block_key=resource_block_key(masks);
        auto saved=p.blocks.find(block_key);
        if(saved==p.blocks.end()){
            ResourceCycle block;
            block.masks=masks;
            block.op=resource_dense(*edges.front());
            for(std::size_t i=1;i<edges.size();++i)
                block.op=compose_resource(block.op,resource_dense(*edges[i]));
            saved=p.blocks.emplace(std::move(block_key),std::move(block)).first;
            specialized_changed(w);
        }
        p.prefixes[std::move(key)]=&saved->second;
    }
    ResourceCycle* resource_cycle_phase(Word& w,ResourceNode& node){
        if(node.phase_prefix)return node.phase_prefix;
        auto& p=*w.resource();
        const auto& cycle=*node.cycle;
        ResourceCycle prefix;
        prefix.masks.assign(cycle.masks.begin()+static_cast<std::ptrdiff_t>(node.phase),cycle.masks.end());
        auto key=resource_block_key(prefix.masks);
        auto known=p.blocks.find(key);
        if(known==p.blocks.end()){
            for(const auto& mask:prefix.masks){
                const auto& edge=resource_dense(p.nodes.at(mask.str()));
                prefix.op=prefix.op?compose_resource(prefix.op,edge):edge;
            }
            known=p.blocks.emplace(std::move(key),std::move(prefix)).first;
            specialized_changed(w);
        }
        node.phase_prefix=&known->second;
        return node.phase_prefix;
    }
    bool run_resource(Engine& engine,Word& w,Vector& values,mpz_srcptr horizon,std::size_t stop,Z& elapsed){auto& p=*w.resource();bool capped=stop!=pending;if(capped)resource_cap(p,values);auto remaining=horizon?copy(horizon):Z();std::vector<Z> path;std::vector<ResourceNode*> edges;std::unordered_map<std::string,std::size_t> visited;
        while(!horizon||!zero(remaining)){if(capped&&zero(values[stop]))return true;auto mask=values_mask(values);const bool active=std::any_of(p.resources.begin(),p.resources.end(),[&](auto v){return !zero(values[v]);});if(!active){bool exhausted=true;for(std::size_t i=0;i<values.size();++i)if(!zero(p.weights[i])&&!zero(values[i])){exhausted=false;break;}if(exhausted){if(!intersects(p.ordinary_sources.v,mask.v)){if(horizon)mpz_add(elapsed.v,elapsed.v,remaining.v);return false;}if(w.rows().size()<=6){auto next=values;numeric_pass(w,next);auto next_mask=values_mask(next);if(!intersects(p.ordinary_sources.v,next_mask.v)){values=std::move(next);if(capped&&zero(values[stop])){mpz_add_ui(elapsed.v,elapsed.v,1);return true;}if(horizon)mpz_add(elapsed.v,elapsed.v,remaining.v);return false;}}resource_tail(w);if(!p.tail){if(horizon)mpz_add(elapsed.v,elapsed.v,remaining.v);return false;}Vector input;input.reserve(p.tail_map.size());for(auto v:p.tail_map)input.push_back(values[v]);if(capped){auto found=std::lower_bound(p.tail_map.begin(),p.tail_map.end(),stop);if(found==p.tail_map.end()||*found!=stop)return false;Z later;auto hit=engine.first_zero_known_from_state(p.tail->id,input,static_cast<std::size_t>(found-p.tail_map.begin()),later);if(hit)mpz_add(elapsed.v,elapsed.v,later.v);return hit;}auto out=engine.apply_analyzed(p.tail->id,input,remaining.v);for(std::size_t i=0;i<p.tail_map.size();++i)values[p.tail_map[i]]=std::move(out[i]);mpz_add(elapsed.v,elapsed.v,remaining.v);return false;}}
            if(!active){if(!p.ordinary_ready){auto shadow=mask;bool immediate=false;for(const auto& row:w.rows()){if(row.size[0]!=1||!tstbit(shadow.v,row.variable[0][0]))continue;bool enabled=true;for(unsigned i=0;i<row.size[1];++i)if(!tstbit(shadow.v,row.variable[1][i]))enabled=false;if(!enabled)continue;for(unsigned i=0;i<row.size[2];++i)if(p.index[row.variable[2][i]]!=pending)immediate=true;if(immediate)break;boolean_row(shadow,row);}if(immediate){if(capped)resource_literal(w,values);else numeric_pass(w,values);mpz_add_ui(elapsed.v,elapsed.v,1);if(horizon)mpz_sub_ui(remaining.v,remaining.v,1);path.clear();edges.clear();visited.clear();continue;}}resource_ordinary(w);if(!capped||p.noninflating){bool terminated=false;if(resource_inactive(engine,w,values,horizon,stop,elapsed,remaining,terminated))return terminated;path.clear();edges.clear();visited.clear();continue;}}
            auto key=mask.str();ResourceCycle* prefix=nullptr;auto populated=p.nodes.find(key);if(populated!=p.nodes.end()&&populated->second.cycle){if(populated->second.phase)prefix=resource_cycle_phase(w,populated->second);}else{auto known_prefix=p.prefixes.find(key);if(known_prefix!=p.prefixes.end())prefix=known_prefix->second;}bool prefix_exit=false;if(prefix){const auto& ending=p.nodes.at(prefix->masks.back().str()).next;auto exit=p.nodes.find(ending.str());prefix_exit=exit!=p.nodes.end()&&(exit->second.barrier!=pending||exit->second.cycle);}if(prefix&&(prefix_exit||(horizon&&compare_size(remaining.v,prefix->masks.size())==0))&&(!horizon||compare_size(remaining.v,prefix->masks.size())>=0)){auto& block=*prefix;auto cost=resource_debit(*block.op,values);if(resource_safe(p,values,cost)){const auto& end=p.nodes.at(block.masks.back().str()).next;if(capped){for(std::size_t i=1;i<block.masks.size();++i)if(!tstbit(block.masks[i].v,stop)){mpz_add(elapsed.v,elapsed.v,size_number(i).v);return true;}if(!tstbit(end.v,stop)){mpz_add(elapsed.v,elapsed.v,size_number(block.masks.size()).v);return true;}}values=resource_advance(p,*block.op,values,cost,capped);mpz_add(elapsed.v,elapsed.v,size_number(block.masks.size()).v);if(horizon)subtract_size(remaining.v,remaining.v,block.masks.size());path.clear();edges.clear();visited.clear();continue;}}
            auto known=p.cycles.find(key);auto seen=visited.find(key);
            if(seen!=visited.end()||known!=p.cycles.end()){
                auto first=seen==visited.end()?std::size_t(0):seen->second;auto length=known==p.cycles.end()?path.size()-first:known->second->masks.size();bool zero_in_cycle=false;if(capped){if(known!=p.cycles.end()){for(const auto& state:known->second->masks)if(!tstbit(state.v,stop))zero_in_cycle=true;}else for(std::size_t i=first;i<path.size();++i)if(!tstbit(path[i].v,stop))zero_in_cycle=true;}
                if(!zero_in_cycle){auto found=known;if(found==p.cycles.end()){ResourceCycle cycle;cycle.masks.assign(path.begin()+static_cast<std::ptrdiff_t>(first),path.end());auto minimum=std::min_element(cycle.masks.begin(),cycle.masks.end(),zless);auto rotation=static_cast<std::size_t>(minimum-cycle.masks.begin());std::rotate(cycle.masks.begin(),minimum,cycle.masks.end());for(std::size_t i=0;i<cycle.masks.size();++i){const auto& edge=resource_dense(*edges[first+(rotation+i)%cycle.masks.size()]);cycle.op=cycle.op?compose_resource(cycle.op,edge):edge;}auto block=resource_block_key(cycle.masks);auto canonical=cycle.masks.front().str();auto shared=p.blocks.emplace(std::move(block),std::move(cycle));if(shared.second)specialized_changed(w);found=p.cycles.emplace(std::move(canonical),&shared.first->second).first;for(std::size_t i=0;i<shared.first->second.masks.size();++i){auto& node=p.nodes.at(shared.first->second.masks[i].str());node.cycle=&shared.first->second;node.phase=i;}if(rotation){path.clear();edges.clear();visited.clear();continue;}}auto base=found->second->op;auto debit=resource_debit(*base,values);
                    if(std::all_of(debit.begin(),debit.end(),[](const Z& z){return zero(z);})){if(!horizon)return false;auto count=copy(remaining.v);mpz_fdiv_q(count.v,count.v,size_number(length).v);if(!zero(count)){values=resource_cycle_values(&p,*found->second,count.v,values,capped);Z skipped;mpz_mul(skipped.v,count.v,size_number(length).v);mpz_add(elapsed.v,elapsed.v,skipped.v);mpz_sub(remaining.v,remaining.v,skipped.v);path.clear();edges.clear();visited.clear();continue;}}
                    else{
                        Z limit;if(horizon)mpz_fdiv_q(limit.v,remaining.v,size_number(length).v);bool limited=horizon!=nullptr;
                        if(!limited||!zero(limit)){
                            /* A scalar observer closes constant and geometric debit exactly. */
                            if(resource_ratios(*found->second,values)){auto count=resource_scalar_count(p,values,debit,*found->second,limit,limited);if(!zero(count)){auto cost=resource_scalar_debit(debit,*found->second,values,count.v,numeric_limit::bits?&p.resources:nullptr);values=resource_cycle_values(&p,*found->second,count.v,values,capped);for(std::size_t r=0;r<cost.size();++r)mpz_sub(values[p.resources[r]].v,values[p.resources[r]].v,cost[r].v);if(capped)resource_cap(p,values);Z skipped;mpz_mul(skipped.v,count.v,size_number(length).v);mpz_add(elapsed.v,elapsed.v,skipped.v);if(horizon)mpz_sub(remaining.v,remaining.v,skipped.v);}}
                            else if((resource_state(&p,*found->second,values),found->second->state_kind==4)){auto& cycle=*found->second;Vector compact;for(auto i:cycle.indices)compact.push_back(values[i]);ResourceFunctionalQuery query(*cycle.functional,compact,cycle.functional_debit);auto count=resource_functional_count(p,cycle,values,query,limit,limited);if(!zero(count)){auto cost=query.debit(count.v);values=resource_cycle_values(&p,cycle,count.v,values,capped);for(std::size_t r=0;r<cost.size();++r)mpz_sub(values[p.resources[r]].v,values[p.resources[r]].v,cost[r].v);if(capped)resource_cap(p,values);Z skipped;mpz_mul(skipped.v,count.v,size_number(length).v);mpz_add(elapsed.v,elapsed.v,skipped.v);if(horizon)mpz_sub(remaining.v,remaining.v,skipped.v);}}
                            else if(auto macro=limited&&mpz_cmp_ui(limit.v,2)<0?nullptr:resource_stride(p,*found->second,values,debit,limit,limited)){Z macro_limit;if(limited)mpz_fdiv_q_2exp(macro_limit.v,limit.v,1);auto debit2=resource_debit(*macro->op,values);Vector trial;bool all_safe=false;if(limited){trial=resource_scalar_debit(debit2,*macro,values,macro_limit.v,&p.resources);all_safe=resource_safe(p,values,trial);}auto count=all_safe?macro_limit:resource_scalar_count(p,values,debit2,*macro,macro_limit,limited);if(!zero(count)){auto cost=all_safe?std::move(trial):resource_scalar_debit(debit2,*macro,values,count.v,numeric_limit::bits?&p.resources:nullptr);values=resource_cycle_values(&p,*macro,count.v,values,capped);for(std::size_t r=0;r<cost.size();++r)mpz_sub(values[p.resources[r]].v,values[p.resources[r]].v,cost[r].v);if(capped)resource_cap(p,values);Z skipped;mpz_mul(skipped.v,count.v,size_number(length).v);mpz_mul_2exp(skipped.v,skipped.v,1);mpz_add(elapsed.v,elapsed.v,skipped.v);if(horizon)mpz_sub(remaining.v,remaining.v,skipped.v);}}
                            else if(p.resources.size()>=32&&!found->second->indices.empty()){auto taken=resource_numeric_lift(p,*found->second,values,limit,limited,capped);Z skipped;mpz_mul(skipped.v,taken.v,size_number(length).v);mpz_add(elapsed.v,elapsed.v,skipped.v);if(horizon)mpz_sub(remaining.v,remaining.v,skipped.v);}
                            else{
                                Z cap;if(capped){cap=resource_potential(p,values);mpz_add_ui(cap.v,cap.v,1);}std::vector<ResourceOperator> temporary;if(capped)temporary.push_back(resource_saturated(*base,cap));std::size_t top=0;Z block_count(1ul);
                                for(;;){const auto& op=capped?temporary[top]:*resource_square(base,top);auto cost=resource_debit(op,values,capped?cap.v:nullptr);if((limited&&mpz_cmp(block_count.v,limit.v)>0)||!resource_safe(p,values,cost))break;++top;mpz_mul_2exp(block_count.v,block_count.v,1);if(capped)temporary.push_back(resource_saturated_square(temporary.back(),cap));}
                                Z taken;for(std::size_t bit=top+1;bit-->0;){Z q;mpz_setbit(q.v,bit_index(bit));Z trial;mpz_add(trial.v,taken.v,q.v);if(limited&&mpz_cmp(trial.v,limit.v)>0)continue;const auto& op=capped?temporary[bit]:*resource_square(base,bit);auto cost=resource_debit(op,values,capped?cap.v:nullptr);if(resource_safe(p,values,cost)){values=resource_advance(p,op,values,cost,capped);taken=std::move(trial);}}
                                Z skipped;mpz_mul(skipped.v,taken.v,size_number(length).v);mpz_add(elapsed.v,elapsed.v,skipped.v);if(horizon)mpz_sub(remaining.v,remaining.v,skipped.v);
                            }
                        }
                    }
                }
                path.clear();edges.clear();visited.clear();if(horizon&&zero(remaining))break;mask=values_mask(values);
            }
            auto& edge=resource_node(w,mask,key);
            auto debit=resource_debit(edge.op?edge.op->debit:edge.sparse->debit,values);
            if(edge.barrier!=pending||!resource_safe(p,values,debit)){
                resource_prefix(w,path,edges);
                if(capped)resource_literal(w,values);else numeric_pass(w,values);
                path.clear();edges.clear();visited.clear();
            }
            else{visited.emplace(std::move(key),path.size());path.push_back(mask);edges.push_back(&edge);advance_resource_edge(p,edge,values,debit,capped);}
            mpz_add_ui(elapsed.v,elapsed.v,1);if(horizon)mpz_sub_ui(remaining.v,remaining.v,1);
        }
        resource_prefix(w,path,edges);
        return capped&&zero(values[stop]);
    }
    static const std::vector<std::size_t>& reduction_map(const Word& w,ReductionPlan& p){if(p.map.empty()){p.map.resize(w.width);std::vector<std::size_t> partner(w.width,pending);for(auto pair:p.pairs)partner[pair.second]=pair.first;for(std::size_t v=0;v<w.width;++v)if(partner[v]==pending)p.map[v]=p.width++;else p.map[v]=p.map[partner[v]];}return p.map;}
#include "pair_phases.inc"
    std::shared_ptr<Support> intern_support(Vector rows){
        auto key=support_ref(rows);auto known=supports.find(key);if(known!=supports.end())return known->second;
        auto support=std::make_shared<Support>();support->id=supports.size();support->n=rows.size();support->rows=std::move(rows);key.rows=&support->rows;supports.emplace(key,support);
        if(console){
            console->increase(sizeof(Support)+console_entry(supports)+console_integers(support->rows));
            console->record([&]{console->new_supports.push_back(support.get());});
            if(console->recovery)console->recovery_supports.push_back(support.get());
        }
        return support;
    }
    std::shared_ptr<Support> return_support(const Vector& columns){
        const auto n=columns.size();Vector rows(n);for(std::size_t j=0;j<n;++j)for(auto at=mpz_scan1(columns[j].v,0);at!=std::numeric_limits<mp_bitcnt_t>::max();at=mpz_scan1(columns[j].v,at+1)){if(at>=n)throw std::invalid_argument("return support column exceeds width");setbit(rows[static_cast<std::size_t>(at)].v,j);}
        return intern_support(std::move(rows));
    }
    std::shared_ptr<const pid_finite_returns::Ops> returns_ops(){
        if(return_ops)return return_ops;
        auto ops=std::make_shared<pid_finite_returns::Ops>();
        ops->support=[this](const Vector& columns){return std::static_pointer_cast<SupportGraph>(return_support(columns));};
        ops->intern=[this](Matrix m){auto core=intern(std::move(m));return pid_finite_returns::Kernel{std::shared_ptr<const Matrix>(core,&core->matrix),core.get()};};
        ops->apply=[this](const pid_finite_returns::Kernel& k,const Vector& values,mpz_srcptr steps){return apply_numeric(*static_cast<Core*>(const_cast<void*>(k.token)),values,steps);};
        ops->zero=[this](const pid_finite_returns::Kernel& k,mpz_srcptr input,std::size_t variable,Z& answer){
            const auto& m=*k.matrix;if(variable>=m.n)throw std::out_of_range("return stop variable");
            if(!tstbit(input,variable)){mpz_set_ui(answer.v,0);return true;}
            auto core=std::shared_ptr<Core>(k.matrix,static_cast<Core*>(const_cast<void*>(k.token)));
            auto found=supports.find(support_ref(core->rows));auto support=found==supports.end()?intern_support(core->rows):found->second;
            Handle h;h.width=m.n;h.core=core;h.support=std::move(support);
            auto& graph=*h.support;std::size_t suffix=0;std::string initial;
            if(universal_never(graph,nullptr,variable))return false;
            if(const auto known=cached_zero(graph,input,variable,suffix,&initial)){if(known<0)return false;answer=size_number(suffix);return true;}
            if(const auto known=unlearned_ancestor_zero(graph,input,variable,suffix,initial)){
                if(known<0)return false;
                answer=size_number(suffix);return true;
            }
            if(!walk_zero(h,input,variable,suffix,std::move(initial)))return false;
            answer=size_number(suffix);return true;
        };
        return_ops=ops;return return_ops;
    }
    ReturnPlan& returns_plan(Word& w){
        auto& p=*w.extension();
        if(!p.returns){
            auto changed=[this,owner=&w](const SupportGraph* shared){
                if(!console)return;
                if(shared){
                    console->memory_changed();
                    console->record([&]{console->full_supports.emplace(static_cast<const Support*>(shared));});
                }else specialized_changed(*owner);
            };
            p.returns=std::make_shared<ReturnPlan>(w.rows(),w.width,std::move(*p.return_spec),returns_ops(),std::move(changed));
            p.return_spec.reset();
        }
        return *p.returns;
    }
    void classify_extension(Word& w,const std::vector<bool>& selected){
        auto prefix=pid_coexistence::recognize(w.rows());
        if(prefix){
            auto p=std::make_shared<ExtensionPlan>();p->kind=1;p->steps=prefix->steps;p->keep=prefix->keep;
            std::set<std::size_t> used;std::vector<pid_row> rows;
            for(std::size_t pc=0;pc<w.rows().size();++pc)if(tstbit(p->keep.v,pc)){
                rows.push_back(w.rows()[pc]);for(unsigned r=0;r<3;++r)for(unsigned j=0;j<rows.back().size[r];++j)used.insert(rows.back().variable[r][j]);
            }
            p->map.assign(used.begin(),used.end());
            if(!rows.empty()){
                std::vector<Event> events;for(auto row:rows){for(unsigned r=0;r<3;++r)for(unsigned j=0;j<row.size[r];++j)row.variable[r][j]=static_cast<unsigned long>(std::lower_bound(p->map.begin(),p->map.end(),row.variable[r][j])-p->map.begin());events.push_back(Event{0,row});}
                p->tail=decompose_events(p->map.size(),std::move(events));
            }
            if(!p->tail||p->tail->complete){if(!w.special)w.special=std::make_unique<SpecialPlan>();w.special->extension=std::move(p);return;}
        }
        auto pair=pair_plan(w.width,w.rows(),selected);
        if(pair){auto p=std::make_shared<ExtensionPlan>();p->kind=2;p->pair=std::move(pair);if(!w.special)w.special=std::make_unique<SpecialPlan>();w.special->extension=std::move(p);return;}
        auto certificate=pid_finite_returns::recognize(w.width,w.rows());
        if(certificate){auto p=std::make_shared<ExtensionPlan>();p->kind=3;p->return_spec=std::make_unique<pid_finite_returns::Spec>(std::move(*certificate));if(!w.special)w.special=std::make_unique<SpecialPlan>();w.special->extension=std::move(p);return;}
        // EXTENSION_CLASSIFIERS
    }
    Vector apply_extension(Engine& engine,Word& w,Vector values,mpz_srcptr steps){
        if(mpz_cmp_ui(steps,1)==0){numeric_pass(w,values);return values;}
        auto& p=*w.extension();
        if(p.kind==1){
            auto count=compare_size(steps,p.steps)<0?size_value(copy(steps)):p.steps;
            for(std::size_t i=0;i<count;++i)numeric_pass(w,values);
            if(count<p.steps||compare_size(steps,p.steps)<=0||!p.tail)return values;
            Z remaining;subtract_size(remaining.v,steps,p.steps);Vector input;for(auto v:p.map)input.push_back(values[v]);
            auto out=engine.apply_analyzed(p.tail->id,input,remaining.v);for(std::size_t i=0;i<p.map.size();++i)values[p.map[i]]=std::move(out[i]);return values;
        }
        if(p.kind==2)return apply_pair(engine,w,std::move(values),steps);
        if(p.kind==3)return returns_plan(w).apply(values,steps);
        // EXTENSION_APPLY
        throw std::logic_error("unknown extension family");
    }
    bool zero_extension(Engine& engine,Word& w,const Vector& input,std::size_t variable,Z& answer){
        auto& p=*w.extension();
        if(p.kind==1){
            auto values=input;for(std::size_t i=0;i<p.steps;++i){numeric_pass(w,values);if(zero(values[variable])){answer=size_number(i+1);return true;}}
            auto at=std::lower_bound(p.map.begin(),p.map.end(),variable);if(!p.tail||at==p.map.end()||*at!=variable)return false;
            Vector state;for(auto v:p.map)state.push_back(values[v]);if(!engine.first_zero_known_from_state(p.tail->id,state,static_cast<std::size_t>(at-p.map.begin()),answer))return false;
            mpz_add(answer.v,answer.v,size_number(p.steps).v);return true;
        }
        if(p.kind==2)return zero_pair(engine,w,input,variable,answer);
        if(p.kind==3)return returns_plan(w).first_zero(input,variable,answer);
        // EXTENSION_ZERO
        throw std::logic_error("unknown extension family");
    }
    Activity& activity(Engine& engine,std::size_t id){
        auto old=activities.find(id);if(old!=activities.end())return *old->second;
        auto w=word_by_id(id);if(w->family!=Family::uniform&&w->family!=Family::guarded)throw std::invalid_argument("activity requires an original D0 Word");
        auto& h=handle(engine.prepare_word(id));auto* graph_ptr=&graph(h);
        ActivityLookup lookup=[graph_ptr](mpz_srcptr mask)->const Node&{return graph_ptr->nodes.at(mask_key(mask));};
        auto value=std::make_shared<Activity>(w->rows(),w->width,std::move(lookup));
        activities.emplace(id,value);
        specialized_changed(*w);
        return *value;
    }
    static std::string reduction_key(const Word& w,std::string mode){const auto& guards=w.reduction()->guards;if(mode.size()!=guards.size())throw std::invalid_argument("invalid synchronized mode width");for(std::size_t i=0;i<mode.size();++i){if(mode[i]<'0'||mode[i]>'2')throw std::invalid_argument("invalid synchronized sign");if(!guards[i]||(guards[i]==1&&mode[i]=='0')||(guards[i]==2&&mode[i]=='2'))mode[i]='1';}return mode;}
    static std::string reduction_mode(const ReductionPlan& p,const Vector& values){
        std::string mode(p.pairs.size(),'1');
        for(std::size_t i=0;i<p.pairs.size();++i)if(p.guards[i]){
            const auto pair=p.pairs[i];const auto order=mpz_cmp(values[pair.first].v,values[pair.second].v);
            if(order<0&&(p.guards[i]&2))mode[i]='0';else if(order>0&&(p.guards[i]&1))mode[i]='2';
        }
        return mode;
    }
    ReducedMode build_reduced_mode(const Word& w,ReductionPlan& plan,const std::string& mode,
                                   bool recognize_return){
        const auto& mapping=reduction_map(w,plan);
        std::vector<bool> positive(w.width,false);
        for(std::size_t i=0;i<mode.size();++i){
            if(mode[i]=='0')positive[plan.pairs[i].second]=true;
            else if(mode[i]=='2')positive[plan.pairs[i].first]=true;
        }
        auto rows=plan.body;
        for(auto& row:rows)for(unsigned role=0;role<3;++role)
            map_role(row,role,mapping,role==1?&positive:nullptr);
        ReducedMode out;
        if(!rows.empty()){
            std::vector<std::size_t> indices(plan.width,pending);
            for(const auto& row:rows)for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)indices[row.variable[role][i]]=0;
            for(std::size_t i=0;i<indices.size();++i)if(indices[i]!=pending){indices[i]=out.map.size();out.map.push_back(i);}
            for(auto& row:rows)for(unsigned role=0;role<3;++role)map_role(row,role,indices);
            if(recognize_return&&!pid_finite_returns::recognize(out.map.size(),rows))return {};
            std::vector<Event> events;events.reserve(rows.size());
            for(const auto& row:rows)events.push_back(Event{0,row});
            out.recipe=decompose_events(out.map.size(),std::move(events));
            if(!out.recipe->complete){
                if(recognize_return)return {};
                throw std::logic_error("synchronized quotient is not supported");
            }
        }
        return out;
    }
    ReducedMode& derived_mode(Word& w,const std::string& original){
        auto& plan=*w.reduction();auto cached=plan.modes.find(original);if(cached!=plan.modes.end())return cached->second;
        auto mode=reduction_key(w,original);auto known=plan.modes.find(mode);if(known!=plan.modes.end())return known->second;
        const auto saved=plan.modes.emplace(mode,build_reduced_mode(w,plan,mode,false)).first;
        specialized_changed(w);
        return saved->second;
    }
    void learn_return_quotient(const Word& w){
        w.return_quotient_considered=true;
        if(w.width>64||w.rows().size()>256)return;
        auto plan=reduction_plan(w.width,w.rows(),false);
        if(!plan)return;
        reduction_map(w,*plan);
        if(!return_quotients){
            return_quotients=std::make_unique<ReturnQuotients>();
            note_return_quotient(sizeof(ReturnQuotients));
        }
        auto& cache=*return_quotients;
        const auto buckets=cache.empty()?0:cache.bucket_count();
        const auto entry=cache.emplace(w.id,plan).first;
        const auto bytes=sizeof(*entry)+sizeof(void*)+(cache.bucket_count()-buckets)*sizeof(void*)
            +sizeof(*plan)+mpz_size(plan->consumed.v)*sizeof(mp_limb_t)
            +(plan->map.capacity()+plan->dead.capacity())*sizeof(std::size_t)
            +plan->pairs.capacity()*sizeof(std::pair<std::size_t,std::size_t>)
            +plan->guards.capacity()+plan->body.capacity()*sizeof(pid_row);
        note_return_quotient(bytes);
    }
    std::pair<ReductionPlan*,const ReducedMode*> return_quotient(const Word& w,const Vector& values){
        if(numeric_limit::bits||!return_quotients)return {};
        auto known=return_quotients->find(w.id);
        if(known==return_quotients->end())return {};
        auto& plan=*known->second;
        const auto mode=reduction_mode(plan,values);
        auto entry=plan.modes.find(mode);
        if(entry==plan.modes.end()){
            if(plan.modes.size()>=8)return {&plan,nullptr};
            entry=plan.modes.emplace(mode,build_reduced_mode(w,plan,mode,true)).first;
            note_return_quotient(sizeof(*entry)+3*sizeof(void*)+entry->first.size()
                                 +entry->second.map.capacity()*sizeof(std::size_t));
        }
        if(!entry->second.recipe)return {&plan,nullptr};
        return {&plan,&entry->second};
    }
    void note_return_quotient(std::size_t bytes){
        return_quotient_bytes+=bytes;
        if(console)console->increase(bytes);
    }
    static Vector reduction_values(const Word& w,const ReductionPlan& p,const Vector& values){
        const auto& mapping=p.map;
        Vector out(p.width);
        std::size_t next=0;
        for(std::size_t v=0;v<w.width;++v)if(mapping[v]==next)out[next++]=values[v];
        for(auto pair:p.pairs)if(mpz_cmp(values[pair.second].v,values[pair.first].v)<0)
            out[mapping[pair.first]]=values[pair.second];
        return out;
    }
    Vector apply_quotient(Engine& engine,const Word& w,const ReductionPlan& plan,const ReducedMode& mode,
                          const Vector& values,mpz_srcptr steps){
        if(!mpz_sgn(steps))return values;
        auto quotient=reduction_values(w,plan,values);
        if(mode.recipe){
            Vector input;
            input.reserve(mode.map.size());
            for(auto v:mode.map)input.push_back(quotient[v]);
            auto result=engine.apply_analyzed(mode.recipe->id,input,steps);
            for(std::size_t i=0;i<mode.map.size();++i)quotient[mode.map[i]]=std::move(result[i]);
        }
        Vector out(w.width);
        for(std::size_t v=0;v<w.width;++v)out[v]=quotient[plan.map[v]];
        for(auto pair:plan.pairs){
            if(mpz_cmp(values[pair.first].v,values[pair.second].v)>0)std::swap(pair.first,pair.second);
            Z difference;
            mpz_sub(difference.v,values[pair.second].v,values[pair.first].v);
            mpz_add(out[pair.second].v,out[pair.second].v,difference.v);
        }
        return out;
    }
    BoundedZero zero_quotient(Engine& engine,const Word& w,const ReductionPlan& plan,const ReducedMode& mode,
                              const Vector& values,std::size_t variable){
        BoundedZero out;
        out.status=BoundedStatus::never;
        if(zero(values[variable])){out.status=BoundedStatus::found;return out;}
        if(!tstbit(plan.consumed.v,variable))return out;
        for(auto pair:plan.pairs){
            if(variable==pair.first&&mpz_cmp(values[pair.first].v,values[pair.second].v)>0)return out;
            if(variable==pair.second&&mpz_cmp(values[pair.second].v,values[pair.first].v)>0)return out;
        }
        const auto target=plan.map[variable];
        auto found=std::lower_bound(mode.map.begin(),mode.map.end(),target);
        if(!mode.recipe||found==mode.map.end()||*found!=target)return out;
        auto quotient=reduction_values(w,plan,values);
        Vector input;
        input.reserve(mode.map.size());
        for(auto v:mode.map)input.push_back(std::move(quotient[v]));
        if(engine.first_zero_known_from_state(mode.recipe->id,input,static_cast<std::size_t>(found-mode.map.begin()),out.steps))
            out.status=BoundedStatus::found;
        else mpz_set_ui(out.steps.v,0);
        return out;
    }
    std::optional<BoundedZero> return_quotient_zero(Engine& engine,const Word& word,
                                                     const Vector& values,std::size_t variable){
        const auto quotient=return_quotient(word,values);
        if(quotient.second)return zero_quotient(engine,word,*quotient.first,*quotient.second,values,variable);
        if(!quotient.first)return {};
        // An unrecognized mode is not a shared proof. The original entry is
        // fixed only when every original instruction is blocked there.
        if(zero(values[variable]))return BoundedZero{BoundedStatus::found,{}};
        for(const auto& row:word.rows()){
            bool active=true;
            for(unsigned role=0;role<2&&active;++role)
                for(unsigned j=0;j<row.size[role];++j)
                    if(zero(values[row.variable[role][j]])){active=false;break;}
            if(active)return {};
        }
        return BoundedZero{BoundedStatus::never,{}};
    }
    static bool ordinary_growth(const Word& w){
        std::vector<std::vector<std::size_t>> reverse(w.width);
        for(const auto& row:w.rows())if(row.size[0]==1)for(unsigned i=0;i<row.size[2];++i)
            reverse[row.variable[2][i]].push_back(row.variable[0][0]);
        for(const auto& row:w.rows())if(row.size[0]==1&&row.size[2]==2){
            std::vector<bool> reached(w.width,false);std::vector<std::size_t> work(1,row.variable[0][0]);
            reached[work.front()]=true;
            while(!work.empty()){auto v=work.back();work.pop_back();for(auto u:reverse[v])if(!reached[u]){reached[u]=true;work.push_back(u);}}
            if(reached[row.variable[2][0]]&&reached[row.variable[2][1]])return true;
        }
        return false;
    }
    Vector apply_word(Engine& engine,Word& w,Vector values,mpz_srcptr steps){if(!mpz_sgn(steps))return values;
        Z left;
        if(!w.phase_tried&&w.deltas&&w.width<=64&&w.rows().size()<=256&&mpz_cmp_ui(steps,64)>=0&&
           ((w.extension()&&w.extension()->kind==1)|| (w.reduction()&&w.reduction()->modes.empty()) ||
            (w.resource()&&w.resource()->nodes.empty()))){
            w.phase_tried=true;
            auto attempt=l0_dynamic::advance(w.rows(),values,steps,std::nullopt,false);
            ++counters.dynamic_queries;
            counters.dynamic_jumps+=attempt.jumps;
            if(attempt.complete){
                if(attempt.jumps||attempt.polynomial||attempt.permanent||attempt.cycles)++counters.dynamic_proofs;
                return std::move(attempt.values);
            }
            if(attempt.has_values){
                values=std::move(attempt.values);
                mpz_sub(left.v,steps,attempt.steps.v);
                steps=left.v;
                if(zero(left))return values;
            }
        }
        if(w.compact_observer&&mpz_sizeinbase(steps,2)>32){
            if(!ordinary_growth(w))w.compact_observer=false;
            else{
                auto result=with_generic(w,[&](auto& program)->std::optional<Vector>{
                    const auto kind=program.certificate().kind;
                    if(kind==l0::ProofKind::total_flow||kind==l0::ProofKind::rate_flow||kind==l0::ProofKind::ladder_flow)
                        return program.evaluate(values,steps).values;
                    return std::nullopt;
                });
                if(result)return std::move(*result);
            }
        }
        if(w.extension())return apply_extension(engine,w,std::move(values),steps);
        if(w.nonrenewable)return apply_events(engine,w,std::move(values),steps);
        if(w.finitely_replenished)return apply_delta_events(engine,w,std::move(values),steps);
        if(w.resource()||w.reduction()){
            if(mpz_cmp_ui(steps,3)<=0){
                for(unsigned long i=0;i<mpz_get_ui(steps);++i)numeric_pass(w,values);
                return values;
            }
            if(auto* plan=w.reduction()){
                const auto& mode=derived_mode(w,reduction_mode(*plan,values));
                return apply_quotient(engine,w,*plan,mode,values,steps);
            }
            Z elapsed;
            run_resource(engine,w,values,steps,pending,elapsed);
            return values;
        }
        return engine.apply(engine.prepare_word(w.id),values,steps);
    }
    bool zero_word(Engine& engine,Word& w,const Vector& values,std::size_t variable,Z& answer){
        if(zero(values[variable])){answer=Z();return true;}
        if(w.extension())return zero_extension(engine,w,values,variable,answer);
        if(w.resource()){if(!tstbit(w.resource()->consumed.v,variable))return false;auto copy=values;resource_cap(*w.resource(),copy);resource_literal(w,copy);answer=Z(1ul);if(zero(copy[variable]))return true;Z later;auto found=run_resource(engine,w,copy,nullptr,variable,later);if(found)mpz_add(answer.v,answer.v,later.v);return found;}
        if(w.reduction()){
            for(auto pair:w.reduction()->pairs)if((variable==pair.first&&mpz_cmp(values[pair.first].v,values[pair.second].v)>0)||(variable==pair.second&&mpz_cmp(values[pair.second].v,values[pair.first].v)>0))return false;
            if(!tstbit(w.reduction()->consumed.v,variable))return false;
            // The caller checked the input. The probe's state only proves a date.
            const numeric_limit::Scope comparisons(0);
            auto mode_key=reduction_mode(*w.reduction(),values);bool probe=w.reduction()->modes.find(mode_key)==w.reduction()->modes.end();Vector next;
            if(probe){next=values;numeric_pass(w,next);if(zero(next[variable])){answer=Z(1ul);return true;}bool fixed=true;for(std::size_t i=0;i<values.size();++i)if(mpz_cmp(values[i].v,next[i].v)){fixed=false;break;}if(fixed)return false;}
            const auto& mode=derived_mode(w,mode_key);
            auto date=zero_quotient(engine,w,*w.reduction(),mode,probe?next:values,variable);
            if(date.status!=BoundedStatus::found)return false;
            answer=std::move(date.steps);
            if(probe)mpz_add_ui(answer.v,answer.v,1);
            return true;
        }
        throw std::logic_error("word has no resource or quotient solver");
    }
    std::shared_ptr<SparseOperator> intern_delta_operator(std::size_t width,ChangedRows rows){
        std::string key;
        auto index=[&](std::size_t value){
            while(value>=128){key.push_back(static_cast<char>((value&127)|128));value>>=7;}
            key.push_back(static_cast<char>(value));
        };
        index(width);
        for(const auto& row:rows){
            index(row.first);index(row.second->size());
            for(const auto& term:*row.second){
                const auto coefficient=mask_key(term.second.v);
                index(term.first);index(coefficient.size());key+=coefficient;
            }
        }
        const auto old=delta_operators.find(key);
        if(old!=delta_operators.end())return old->second;
        auto op=std::make_shared<SparseOperator>();
        op->width=width;op->rows.reserve(rows.size());
        for(auto& row:rows)op->rows.emplace_back(row.first,std::move(row.second));
        delta_operators.emplace(std::move(key),op);
        if(console)console->record([&]{console->delta_operators.emplace(op.get());});
        return op;
    }
    static std::shared_ptr<const SparseRow> projected_row(const ChangedRows& rows,std::size_t variable){auto old=rows.find(variable);if(old!=rows.end())return old->second;auto identity=std::make_shared<SparseRow>();identity->emplace_back(variable,Z(1ul));return identity;}
    static void set_projected_row(ChangedRows& rows,std::size_t variable,std::shared_ptr<const SparseRow> row){if(row->size()==1&&row->front().first==variable&&one(row->front().second))rows.erase(variable);else rows[variable]=std::move(row);}
    static SparseRow sum_sparse_rows(const SparseRow& left,const SparseRow& right){
        if(left.empty())return right;
        if(right.empty())return left;
        SparseRow result;
        result.reserve(std::max(left.size(),right.size()));
        std::size_t i=0,j=0;
        while(i<left.size()&&j<right.size()){
            if(left[i].first<right[j].first)result.push_back(left[i++]);
            else if(right[j].first<left[i].first)result.push_back(right[j++]);
            else{
                Z sum;
                mpz_add(sum.v,left[i].second.v,right[j++].second.v);
                result.emplace_back(left[i++].first,std::move(sum));
            }
        }
        result.insert(result.end(),left.begin()+static_cast<std::ptrdiff_t>(i),left.end());
        result.insert(result.end(),right.begin()+static_cast<std::ptrdiff_t>(j),right.end());
        return result;
    }
    static void add_projected_row(ChangedRows& rows,std::size_t variable,const std::shared_ptr<const SparseRow>& amount){
        const auto prior=projected_row(rows,variable);
        set_projected_row(rows,variable,std::make_shared<SparseRow>(sum_sparse_rows(*prior,*amount)));
    }
    static bool same_delta_rows(const DeltaRows& left,const DeltaRows& right){
        for(std::size_t i=0;i<left.size();++i){
            if(left[i].size()!=right[i].size())return false;
            for(std::size_t j=0;j<left[i].size();++j)
                if(left[i][j].first!=right[i][j].first||
                    mpz_cmp(left[i][j].second.v,right[i][j].second.v))return false;
        }
        return true;
    }
    static bool compose_delta_rows(DeltaRows& out,const DeltaRows& left,const DeltaRows& right,
                                   std::size_t& work){
        const auto width=left.size();
        out.resize(width);
        Vector sums(width);
        std::vector<std::size_t> columns;
        for(std::size_t i=0;i<width;++i){
            for(const auto& l:left[i]){
                const auto& row=right[l.first];
                if(work<row.size())return false;
                work-=row.size();
                for(const auto& r:row){
                    auto& cell=sums[r.first];
                    if(zero(cell))columns.push_back(r.first);
                    add_product(cell,l.second,r.second);
                }
            }
            std::sort(columns.begin(),columns.end());
            out[i].reserve(columns.size());
            for(auto column:columns)out[i].emplace_back(column,std::move(sums[column]));
            columns.clear();
        }
        return true;
    }
    static bool delta_uniform_eligible(const EventPlan& p){
        for(std::size_t pc=0;pc<p.word->rows().size();++pc){
            const auto& row=p.word->rows()[pc];
            if(row.size[0]!=1)continue;
            if(p.source_index[row.variable[0][0]]==pending){
                for(unsigned j=0;j<row.size[2];++j)
                    if(p.source_index[row.variable[2][j]]!=pending)return false;
            }else if(row.size[1]||!p.d->selected[pc])return false;
        }
        return true;
    }
    static DeltaRows delta_uniform_base(const EventPlan& p,std::size_t& work){
        const auto width=p.sources.size();
        std::vector<std::map<std::size_t,Z>> symbolic(width);
        for(std::size_t i=0;i<width;++i)symbolic[i].emplace(i,Z(1ul));
        for(const auto& row:p.word->rows())if(row.size[0]==1){
            const auto source=p.source_index[row.variable[0][0]];
            if(source==pending||symbolic[source].empty())continue;
            auto& amount=symbolic[source];
            for(unsigned j=0;j<row.size[2];++j){
                const auto target=p.source_index[row.variable[2][j]];
                if(target==pending)continue;
                if(work<amount.size())return {};
                work-=amount.size();
                auto& destination=symbolic[target];
                for(const auto& term:amount){
                    auto added=destination.try_emplace(term.first,term.second);
                    if(!added.second)mpz_add(added.first->second.v,added.first->second.v,term.second.v);
                }
            }
            amount.clear();
        }
        DeltaRows base(width);
        for(std::size_t i=0;i<width;++i){
            base[i].reserve(symbolic[i].size());
            for(auto& term:symbolic[i])base[i].emplace_back(term.first,std::move(term.second));
        }
        return base;
    }
    const DeltaRows* retain_delta_power(DeltaLadder* ladder,std::size_t bit,DeltaRows& rows){
        if(!ladder||ladder->full)return &rows;
        constexpr std::size_t budget=32u<<10;
        auto bytes=sizeof(DeltaRows)+console_vector(rows);
        for(const auto& row:rows){
            bytes+=console_vector(row);
            for(const auto& term:row)bytes+=console_integer(term.second);
        }
        if(bytes>budget-ladder->bytes){
            ladder->full=true;
            return &rows;
        }
        auto& slot=ladder->powers[bit];
        slot=std::make_unique<DeltaRows>(std::move(rows));
        ladder->bytes+=bytes;
        if(console)console->increase(bytes);
        return slot.get();
    }
    const ChangedRows* delta_uniform_power(EventPlan& p,const Z& delay){
        const auto width=p.sources.size();
        // A wide operator can cost more to build than two ordinary passes.
        const unsigned long minimum_delay=width>64?3:2;
        if(width>512||mpz_cmp_ui(delay.v,minimum_delay)<0)return nullptr;
        auto& data=*p.d;
        if(!data.uniform_checked){
            if(delta_uniform_eligible(p)){
                data.uniform=std::make_unique<DeltaUniform>();
                if(console)console->increase(sizeof(DeltaUniform));
            }
            data.uniform_checked=true;
        }
        if(!data.uniform)return nullptr;
        auto& uniform=*data.uniform;
        /* The selected ordinary producer graph is acyclic. A pass can retain
           a diagonal only at an unconsumed sink, so A^width is stable. */
        auto exponent=mpz_cmp_ui(delay.v,static_cast<unsigned long>(width))>=0
            ?width:static_cast<std::size_t>(mpz_get_ui(delay.v));
        if(uniform.exponent==exponent)return uniform.powered?&uniform.rows:nullptr;
        // The previous operator alone is enough when all events share a delay.
        if(uniform.exponent&&!uniform.ladder){
            uniform.ladder=std::make_unique<DeltaLadder>();
            if(console)console->increase(sizeof(DeltaLadder));
        }
        auto* ladder=uniform.ladder.get();
        uniform.exponent=exponent;
        uniform.powered=false;
        uniform.rows.clear();
        std::size_t work=65536;
        DeltaRows temporary,power;
        const auto* base=ladder?ladder->powers[0].get():nullptr;
        if(!base){
            temporary=delta_uniform_base(p,work);
            if(temporary.empty())return nullptr;
            base=retain_delta_power(ladder,0,temporary);
        }
        for(std::size_t bit=0;;){
            if(exponent&1){
                if(power.empty()){
                    if(exponent==1&&base==&temporary){power=std::move(temporary);break;}
                    power=*base;
                }else{
                    DeltaRows product;
                    if(!compose_delta_rows(product,power,*base,work))return nullptr;
                    power=std::move(product);
                }
            }
            exponent>>=1;
            if(!exponent)break;
            ++bit;
            if(ladder){
                if(const auto& known=ladder->powers[bit]){
                    base=known.get();
                    continue;
                }
                if(ladder->stable){power=*base;break;}
            }
            DeltaRows square;
            if(!compose_delta_rows(square,*base,*base,work))return nullptr;
            // Eventual stability means that an idempotent power has already settled.
            if(same_delta_rows(*base,square)){
                if(ladder&&ladder->powers[bit-1])ladder->stable=true;
                power=base==&temporary?std::move(temporary):*base;
                break;
            }
            temporary=std::move(square);
            base=retain_delta_power(ladder,bit,temporary);
        }
        std::size_t terms=0;
        const auto empty=std::make_shared<const SparseRow>();
        for(std::size_t i=0;i<width;++i){
            auto& row=power[i];
            if(row.size()==1&&row.front().first==i&&one(row.front().second))continue;
            terms+=row.size()+1;
            if(terms>2048){uniform.rows.clear();return nullptr;}
            uniform.rows.emplace(i,row.empty()?empty:
                std::make_shared<const SparseRow>(std::move(row)));
        }
        uniform.powered=true;
        return &uniform.rows;
    }
    DeltaTransition& delta_projection_to_event(Engine& engine,EventPlan& p,const Z& mask,const Z& delay){
        auto key=mask_key(mask.v);
        auto old=p.d->transitions.find(key);
        if(old!=p.d->transitions.end())return old->second;
        ChangedRows rows;
        auto empty=std::make_shared<const SparseRow>();
        if(!zero(delay)&&p.background){
            if(auto powered=delta_uniform_power(p,delay))rows=*powered;
            else for(const auto& part:p.background->parts){
                std::vector<std::size_t> indices(part.word->width,pending);
                bool relevant=false;
                for(std::size_t i=0;i<indices.size();++i){
                    indices[i]=p.source_index[p.map[part.map[i]]];
                    if(indices[i]!=pending)relevant=true;
                }
                if(!relevant)continue;
                auto finite_plan=finite(*part.word);
                if(!finite_plan)continue;
                Z current;
                for(std::size_t i=0;i<part.map.size();++i)
                    if(tstbit(mask.v,p.map[part.map[i]]))setbit(current.v,i);
                auto remaining=delay;
                while(!zero(remaining)){
                    auto hit=first_event(engine,*finite_plan,current,remaining.v);
                    if(hit.kind!=1||mpz_cmp(hit.value.v,remaining.v)>=0)break;
                    auto link=finite_link(engine,*finite_plan,current);
                    auto state=background_mask(engine,*finite_plan,current,link->delay.v);
                    pass_rows(*part.word,state,[&](std::size_t,const pid_row& row){
                        if(!tstbit(state.v,row.variable[0][0]))return 0;
                        for(unsigned i=0;i<row.size[1];++i)
                            if(!tstbit(state.v,row.variable[1][i]))return 0;
                        auto source=indices[row.variable[0][0]];
                        if(source!=pending){
                            auto amount=projected_row(rows,source);
                            for(unsigned i=0;i<row.size[2];++i){
                                auto target=indices[row.variable[2][i]];
                                if(target!=pending)add_projected_row(rows,target,amount);
                            }
                            set_projected_row(rows,source,empty);
                        }else for(unsigned i=0;i<row.size[2];++i)
                            if(indices[row.variable[2][i]]!=pending)
                                throw std::logic_error("finite delta projection omitted a numeric supplier");
                        boolean_row(state,row);
                        return 1;
                    });
                    current=link->next;
                    mpz_sub(remaining.v,remaining.v,link->delay.v);
                    mpz_sub_ui(remaining.v,remaining.v,1);
                }
            }
        }
        if(!zero(delay))for(std::size_t i=0;i<p.sources.size();++i){
            auto oldrow=rows.find(i);
            if(oldrow==rows.end()){
                if(!tstbit(mask.v,p.sources[i]))rows.emplace(i,empty);
            }else{
                const auto& row=*oldrow->second;
                auto missing=std::find_if(row.begin(),row.end(),[&](const auto& term){
                    return !tstbit(mask.v,p.sources[term.first]);
                });
                if(missing==row.end())continue;
                SparseRow cleaned(row.begin(),missing);
                for(++missing;missing!=row.end();++missing)
                    if(tstbit(mask.v,p.sources[missing->first]))cleaned.push_back(*missing);
                set_projected_row(rows,i,cleaned.empty()?empty:
                    std::make_shared<const SparseRow>(std::move(cleaned)));
            }
        }
        auto result=intern_delta_operator(p.sources.size(),std::move(rows));
        auto& transition=p.d->transitions[std::move(key)];
        transition.projection=result.get();
        specialized_changed(*p.word);
        return transition;
    }
    static void apply_delta_projection(const SparseOperator& op,Vector& values,bool bounded=false){
        if(op.rows.empty())return;
        std::array<Z,8> small;
        Vector large;
        auto* result=small.data();
        if(op.rows.size()>small.size()){large.resize(op.rows.size());result=large.data();}
        for(std::size_t i=0;i<op.rows.size();++i){
            const auto& row=*op.rows[i].second;
            if(row.size()==1&&one(row.front().second))result[i]=values[row.front().first];
            else if(bounded)for(const auto& term:row)limited_product(result[i],term.second,values[term.first]);
            else for(const auto& term:row)add_product(result[i],term.second,values[term.first]);
        }
        for(std::size_t i=0;i<op.rows.size();++i)values[op.rows[i].first]=std::move(result[i]);
    }
    Z delta_background_mask(Engine& engine,EventPlan& p,DeltaTransition& transition,const Z& mask,const Vector& quantities,mpz_srcptr steps){if(transition.has_endpoint)return transition.endpoint;auto out=mask;if(mpz_sgn(steps))for(auto pi:p.d->mask_parts){const auto& part=p.background->parts[pi];Z local;for(std::size_t i=0;i<part.map.size();++i)if(tstbit(mask.v,p.map[part.map[i]]))setbit(local.v,i);auto finite_plan=finite(*part.word);auto next=finite_plan?mask_finite(engine,*finite_plan,local,steps):engine.mask_after(engine.prepare_word(part.word->id),local.v,steps);for(auto i:part.word->owned){auto global=p.map[part.map[i]];if(p.source_index[global]==pending){if(tstbit(next.v,i))setbit(out.v,global);else clearbit(out.v,global);}}}for(std::size_t i=0;i<p.sources.size();++i){if(zero(quantities[i]))clearbit(out.v,p.sources[i]);else setbit(out.v,p.sources[i]);}if(mpz_sgn(steps)){transition.endpoint=out;transition.has_endpoint=true;++p.d->endpoint_count;specialized_changed(*p.word);}return out;}
    bool event_background_zero(Engine& engine,EventPlan& p,const Z& mask,std::size_t variable,Z& answer){
        const auto global=p.inverse[variable];
        if(global==pending)return false;
        const auto owner=p.background->owner(global);
        if(owner.part==pending)return false;
        const auto& part=p.background->parts[owner.part];
        Z local;
        if(part.map.size()<=64){
            std::uint64_t bits=0;
            for(std::size_t i=0;i<part.map.size();++i)
                bits|=std::uint64_t(tstbit(mask.v,p.map[part.map[i]]))<<i;
            set64(local,bits);
        }else for(std::size_t i=0;i<part.map.size();++i)
            if(tstbit(mask.v,p.map[part.map[i]]))setbit(local.v,i);
        if(p.d)if(auto finite_plan=finite(*part.word))
            return zero_finite(engine,*finite_plan,local,owner.local,answer);
        return engine.first_zero_exact(engine.prepare_word(part.word->id),local.v,owner.local,answer);
    }
    static std::size_t delta_hybrid_pass(EventPlan& p,Z& mask,Vector& values){std::size_t first=pending;pass_rows(*p.word,mask,[&](std::size_t pc,const pid_row& row){bool enabled=true;for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i)if(!tstbit(mask.v,row.variable[role][i]))enabled=false;if(!enabled)return 0;
        auto a=static_cast<std::size_t>(row.variable[0][0]),index=p.source_index[a];std::size_t other=pending,least=index;
        if(row.size[0]==2){if(first==pending)first=pc;other=p.source_index[row.variable[0][1]];if(mpz_cmp(values[index].v,values[other].v)>0)least=other;}
        /* Sources and targets are disjoint: distribute the existing GMP value
           before clearing/subtracting it, avoiding a temporary large integer. */
        for(unsigned i=0;i<row.size[2];++i){auto target=static_cast<std::size_t>(row.variable[2][i]),at=p.source_index[target];if(at!=pending){if(index==pending)throw std::logic_error("finite delta hybrid omitted a supplier");mpz_add(values[at].v,values[at].v,values[least].v);}setbit(mask.v,target);}
        if(other==pending){clearbit(mask.v,a);if(index!=pending)mpz_set_ui(values[index].v,0);}else{auto greater=least==index?other:index;mpz_sub(values[greater].v,values[greater].v,values[least].v);mpz_set_ui(values[least].v,0);if(zero(values[index]))clearbit(mask.v,a);if(zero(values[other]))clearbit(mask.v,row.variable[0][1]);}
    return 1;});return first;}

    Vector apply_events(Engine& engine,Word& w,Vector out,mpz_srcptr t){
        auto& plan=*events(w);
        if(!mpz_sgn(t))return out;
        auto before=values_mask(out);
        const auto last_pass=[&]{
            std::size_t pc=pending;
            numeric_pass(w,out,&pc,&before);
            note_pass_after(plan,before,pc,[&]{return values_mask(out);});
            return pc;
        };
        const bool one_step=mpz_cmp_ui(t,1)==0;
        if(plan.one_pass||one_step){
            if(last_pass()!=pending&&!one_step){
                const auto terminal=values_mask(out);
                if(plan.answers.try_emplace(mask_key(terminal.v)).second)specialized_changed(*plan.word);
            }
            return out;
        }
        auto remaining=copy(t);
        std::size_t passes=0;
        for(;;){
            auto hit=first_event(engine,plan,before,remaining.v);
            if(hit.kind!=1||mpz_cmp(remaining.v,hit.value.v)<=0)
                return background_apply(engine,plan,std::move(out),remaining.v);
            if(!zero(hit.value)){
                out=background_apply(engine,plan,std::move(out),hit.value.v);
                before=values_mask(out);
            }
            mpz_sub(remaining.v,remaining.v,hit.value.v);
            mpz_sub_ui(remaining.v,remaining.v,1);
            if(zero(remaining)){last_pass();return out;}
            std::size_t pc=pending;
            numeric_pass(w,out,&pc,&before);
            auto after=values_mask(out);
            note_pass(plan,before,after,pc);
            if(w.nonrenewable&&++passes>w.deltas)
                throw std::logic_error("nonrenewable event failed to consume a delta");
            before=std::move(after);
            if(one(remaining)){last_pass();return out;}
        }
    }
    Vector apply_delta_events(Engine& engine,Word& w,Vector out,mpz_srcptr t){
        return apply_events(engine,w,std::move(out),t);
    }
    static std::size_t hybrid_pass(EventPlan& p,Z& mask,Vector& values){std::size_t first=pending;pass_rows(*p.word,mask,[&](std::size_t pc,const pid_row& row){bool enabled=true;for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i)if(!tstbit(mask.v,row.variable[role][i]))enabled=false;if(!enabled)return 0;if(row.size[0]==1){auto source=row.variable[0][0];mpz_clrbit(mask.v,source);if(p.source_index[source]!=pending)mpz_set_ui(values[p.source_index[source]].v,0);}else{if(first==pending)first=pc;auto a=row.variable[0][0],b=row.variable[0][1];auto& x=values[p.source_index[a]];auto& y=values[p.source_index[b]];if(mpz_cmp(x.v,y.v)<=0){mpz_sub(y.v,y.v,x.v);mpz_set_ui(x.v,0);}else{mpz_sub(x.v,x.v,y.v);mpz_set_ui(y.v,0);}if(zero(x))mpz_clrbit(mask.v,a);if(zero(y))mpz_clrbit(mask.v,b);}for(unsigned i=0;i<row.size[2];++i)setbit(mask.v,row.variable[2][i]);return 1;});return first;}
    bool first_zero_events(Engine& engine,Word& w,const Vector& input,
            const std::vector<std::size_t>& map,std::size_t variable,Z& answer,const Recipe& recipe){
        if(zero(input[map[variable]])){answer=Z();return true;}
        auto& p=*events(w);
        if(!tstbit(p.consumed.v,variable))return false;
        Z mask;
        if(map.size()<=64){
            std::uint64_t bits=0;
            for(std::size_t i=0;i<map.size();++i)bits|=std::uint64_t(!recipe.shared_sink(map[i])&&!zero(input[map[i]]))<<i;
            set64(mask,bits);
        }else for(std::size_t i=0;i<map.size();++i)
            if(!recipe.shared_sink(map[i])&&!zero(input[map[i]]))setbit(mask.v,i);
        Vector values;
        Z elapsed;
        std::size_t passes=0;
        auto critical=[&](const Z& delay){
            if(values.empty()){
                values.reserve(p.sources.size());
                for(auto i:p.sources)values.push_back(input[map[i]]);
            }
            if(!zero(delay)){
                if(p.d){
                    auto& transition=delta_projection_to_event(engine,p,mask,delay);
                    apply_delta_projection(*transition.projection,values);
                    mask=delta_background_mask(engine,p,transition,mask,values,delay.v);
                }else{
                    mask=background_mask(engine,p,mask,delay.v);
                    for(std::size_t i=0;i<p.sources.size();++i)
                        if(!tstbit(mask.v,p.sources[i]))mpz_set_ui(values[i].v,0);
                }
            }
            const auto before=mask;
            const auto pc=p.d?delta_hybrid_pass(p,mask,values):hybrid_pass(p,mask,values);
            if(pc==pending||(!p.d&&++passes>w.deltas))
                throw std::logic_error("finite delta event failed to consume a delta");
            mpz_add(elapsed.v,elapsed.v,delay.v);
            mpz_add_ui(elapsed.v,elapsed.v,1);
            note_pass(p,before,mask,pc);
            if(tstbit(mask.v,variable))return false;
            answer=std::move(elapsed);
            return true;
        };
        for(;;){
            const auto key=mask_key(mask.v);
            auto known=p.answers.find(key);
            if(known==p.answers.end()){
                ++counters.event_searches;
                auto following=mask;
                const auto pc=scan_event_pass(p,following);
                note_pass(p,mask,following,pc);
                known=p.answers.find(key);
            }else ++counters.event_cache_hits;
            const auto& probe=known->second;
            if(probe.kind==1&&zero(probe.value)){
                if(critical(probe.value))return true;
                if(p.one_pass){if(p.answers.try_emplace(mask_key(mask.v)).second)specialized_changed(*p.word);return false;}
                continue;
            }
            if(probe.kind==2&&!tstbit(probe.value.v,variable)){
                mpz_add_ui(answer.v,elapsed.v,1);
                return true;
            }
            Z tau;
            const bool finite=event_background_zero(engine,p,mask,variable,tau);
            EventAnswer resolved;
            const EventAnswer* hit=&probe;
            if(probe.kind==2){
                resolved=first_event(engine,p,mask,finite?tau.v:nullptr);
                hit=&resolved;
            }
            if(hit->kind!=1||(finite&&mpz_cmp(hit->value.v,tau.v)>=0)){
                if(!finite)return false;
                mpz_add(answer.v,elapsed.v,tau.v);
                return true;
            }
            if(critical(hit->value))return true;
        }
    }
    std::size_t prepared(Handle h){std::string key=std::to_string(h.width)+":";if(h.guard){key+='g';key+=std::to_string(reinterpret_cast<std::uintptr_t>(h.guard.get()));}else{key+=std::to_string(h.core->id)+":"+std::to_string(h.support->id)+":";for(auto i:h.active)key+=std::to_string(i)+",";}auto old=descriptors.find(key);if(old!=descriptors.end())return old->second;auto id=handles.size();
        if(console)console->increase(sizeof(Handle)+console_vector(h.active)+console_entry(descriptors)+key.size());
        handles.push_back(std::move(h));descriptors.emplace(std::move(key),id);
        if(console&&!handles[id].guard)console->record([&]{console->handles.push_back(id);});
        return id;}
    std::size_t prepare_matrix(const Matrix& matrix,Matrix* owned=nullptr){
        Handle h;h.width=matrix.n;
        Vector rows(matrix.n);
        std::vector<bool> live(matrix.n,false);
        for(std::size_t i=0;i<matrix.n;++i)for(std::size_t j=0;j<matrix.n;++j){
            if(zero(matrix.a[i*matrix.n+j]))continue;
            live[i]=live[j]=true;
            setbit(rows[i].v,j);
        }
        for(std::size_t i=0;i<live.size();++i)if(live[i])h.active.push_back(i);
        if(h.active.size()==matrix.n){
            auto key=matrix_ref(matrix);
            auto known=cores.find(key);
            if(known!=cores.end())h.core=known->second;
            else if(owned)h.core=intern_key(std::move(*owned),key);
            else{
                Matrix compact;compact.n=matrix.n;compact.a=matrix.a;
                h.core=intern_key(std::move(compact),key);
            }
        }else{
            Matrix compact=blank(h.active.size());
            for(std::size_t i=0;i<compact.n;++i)for(std::size_t j=0;j<compact.n;++j)
                compact.a[i*compact.n+j]=matrix.a[h.active[i]*matrix.n+h.active[j]];
            h.core=intern(std::move(compact));
        }
        h.support=intern_support(std::move(rows));
        return prepared(std::move(h));
    }
    std::shared_ptr<GuardFlow> guard_flow(std::size_t width,std::vector<pid_row> program,std::string key={}){
        if(key.empty())key=rows_key(width,program);
        auto old=guarded.find(key);if(old!=guarded.end())return old->second;auto g=std::make_shared<GuardFlow>();g->width=width;g->graph.n=width;g->program=std::move(program);if(width<=64)for(const auto& row:g->program)g->consumed|=std::uint64_t{1}<<row.variable[0][0];
        const auto bytes=key.size();
        guarded.emplace(std::move(key),g);
        if(console){
            console->increase(sizeof(GuardFlow)+console_vector(g->program)+console_entry(guarded)+bytes);
            console->guard_changed(*g);
        }
        return g;
    }
    static void valid_mask(const Handle& h,mpz_srcptr m){if(mpz_sgn(m)<0 || (mpz_sgn(m) && mpz_sizeinbase(m,2)>h.width))throw std::invalid_argument("mask outside matrix width");}
    static Z compact(const Handle& h,mpz_srcptr m){Z r;for(std::size_t i=0;i<h.active.size();++i)if(tstbit(m,h.active[i]))setbit(r.v,i);return r;}
    static Z expand(const Handle& h,mpz_srcptr m){Z r;for(std::size_t i=0;i<h.active.size();++i)if(tstbit(m,i))setbit(r.v,h.active[i]);return r;}
    std::shared_ptr<Matrix> unit_matrix(std::size_t n) {
        const auto found=identities.find(n);
        if(found!=identities.end())return found->second;
        auto value=std::make_shared<Matrix>(identity(n));
        identities.emplace(n,value);
        if(console){
            console->increase(console_entry(identities)+console_matrix(*value));
            console->record([&]{console->matrix_objects.push_back(value.get());});
        }
        return value;
    }
    std::shared_ptr<Core> intern(Matrix matrix) {auto key=matrix_ref(matrix);return intern_key(std::move(matrix),key);}
    std::shared_ptr<Core> intern_key(Matrix matrix,MatrixKey key) {
        key.matrix=&matrix;auto found=cores.find(key);if(found!=cores.end())return found->second;
#ifdef D0_SQLITE
        if(!extra_matrices.empty())extra_matrices.erase(matrix_key(matrix));
#endif
        matrix.profiled=false;matrix.offsets.clear();matrix.columns.clear();matrix.small.clear();auto c=std::make_shared<Core>();c->id=cores.size();c->matrix=std::move(matrix);c->rows.resize(c->matrix.n);c->columns.resize(c->matrix.n);
        auto& coefficients=c->matrix;
        coefficients.total_bits=coefficients.a.size();
        coefficients.max_bits=coefficients.a.empty()?0:1;
        for(std::size_t i=0;i<coefficients.n;++i)for(std::size_t j=0;j<coefficients.n;++j){
            const auto& value=coefficients.a[i*coefficients.n+j];
            if(zero(value))continue;
            const auto bits=mpz_sizeinbase(value.v,2);
            coefficients.max_bits=std::max(coefficients.max_bits,bits);
            const auto room=std::numeric_limits<std::size_t>::max()-coefficients.total_bits;
            coefficients.total_bits+=std::min(room,bits-1);
            setbit(c->rows[i].v,j);
            setbit(c->columns[j].v,i);
        }
        for(const auto& row:c->rows)if(zero(row)){c->has_zero_rows=true;break;}
        c->fixed=true;c->is_identity=true;c->is_zero=true;for(std::size_t i=0;i<c->matrix.n;++i)for(std::size_t j=0;j<c->matrix.n;++j){const auto& value=c->matrix.a[i*c->matrix.n+j];if(!zero(value)){c->is_zero=false;if(i!=j||!one(value))c->fixed=false;}if(i==j?!one(value):!zero(value))c->is_identity=false;}
        c->support_permutation=c->matrix.n>=17&&!c->has_zero_rows;
        if(c->support_permutation){
            const auto single=[](const Z& mask){return mpz_popcount(mask.v)==1;};
            c->support_permutation=std::all_of(c->rows.begin(),c->rows.end(),single)&&
                                   std::all_of(c->columns.begin(),c->columns.end(),single);
            c->unit_permutation=c->support_permutation;
            if(c->unit_permutation&&!c->is_identity){
                for(std::size_t i=0;i<c->matrix.n;++i){
                    const auto column=static_cast<std::size_t>(mpz_scan1(c->rows[i].v,0));
                    if(!one(c->matrix.a[i*c->matrix.n+column])){c->unit_permutation=false;break;}
                }
            }
        }
        if(c->matrix.n==2){mpz_add(c->trace.v,c->matrix.a[0].v,c->matrix.a[3].v);mpz_mul(c->determinant.v,c->matrix.a[0].v,c->matrix.a[3].v);mpz_submul(c->determinant.v,c->matrix.a[1].v,c->matrix.a[2].v);c->coefficients.emplace_back(Z(1ul),Z());if(zero(c->determinant)&&one(c->trace))c->fixed=true;if(mpz_cmp_ui(c->trace.v,2)==0&&one(c->determinant))c->small_kind=4;else if(zero(c->trace)&&mpz_cmp_si(c->determinant.v,-1)==0)c->small_kind=5;}
        if(c->matrix.n>=3&&(c->rank_one=d0::rank_one(c->matrix,c->rows))){for(std::size_t i=0;i<c->matrix.n;++i)mpz_add(c->trace.v,c->trace.v,c->matrix.a[i*c->matrix.n+i].v);if(one(c->trace))c->fixed=true;if(zero(c->trace)){c->zero_power=std::make_shared<Matrix>(blank(c->matrix.n));c->zero_after=2;}}
        if(c->rank_one&&c->matrix.n>=5){std::size_t live=0,inputs=0;for(const auto& row:c->rows)live+=!zero(row);for(const auto& col:c->columns)inputs+=!zero(col);if(live>=4&&inputs>=2)c->rank_one=2;}
        if(c->matrix.n==3&&!c->rank_one){const auto& a=c->matrix.a;Z minor;
            for(std::size_t i=0;i<3;++i){mpz_add(c->trace.v,c->trace.v,a[i*3+i].v);for(std::size_t j=i+1;j<3;++j){mpz_mul(minor.v,a[i*3+i].v,a[j*3+j].v);mpz_submul(minor.v,a[i*3+j].v,a[j*3+i].v);mpz_add(c->second.v,c->second.v,minor.v);}}
            mpz_mul(minor.v,a[4].v,a[8].v);mpz_submul(minor.v,a[5].v,a[7].v);mpz_mul(c->determinant.v,a[0].v,minor.v);
            mpz_mul(minor.v,a[3].v,a[8].v);mpz_submul(minor.v,a[5].v,a[6].v);mpz_submul(c->determinant.v,a[1].v,minor.v);
            mpz_mul(minor.v,a[3].v,a[7].v);mpz_submul(minor.v,a[4].v,a[6].v);mpz_addmul(c->determinant.v,a[2].v,minor.v);
            if(zero(c->trace)&&zero(c->second)&&zero(c->determinant)){c->small_kind=1;c->zero_after=3;c->zero_power=std::make_shared<Matrix>(blank(3));}
            else if(zero(c->trace)&&zero(c->second)&&one(c->determinant))c->small_kind=2;
            else if(mpz_cmp_ui(c->trace.v,3)==0&&mpz_cmp_ui(c->second.v,3)==0&&one(c->determinant))c->small_kind=3;
            Cubic x;mpz_set_ui(x[1].v,1);c->cubic_coefficients.push_back(std::move(x));
        }
        /* References remain inside Engine; cores owns every base matrix. */
        c->squares.emplace_back(std::shared_ptr<Matrix>{},&c->matrix);
        key.matrix=&c->matrix;cores.emplace(key,c);
        if(console){
            if(console->recovery)console->recovery_matrices.push_back(&c->matrix);
            auto bytes=sizeof(Core)+console_entry(cores)+console_integers(c->matrix.a)+console_integers(c->rows)+
                console_integers(c->columns)+console_vector(c->squares)+console_vector(c->coefficients)+
                console_vector(c->cubic_coefficients)+console_integer(c->trace)+console_integer(c->second)+console_integer(c->determinant);
            for(const auto& pair:c->coefficients)bytes+=console_integer(pair.first)+console_integer(pair.second);
            for(const auto& cubic:c->cubic_coefficients)for(const auto& value:cubic)bytes+=console_integer(value);
            if(c->zero_power)bytes+=sizeof(Matrix)+console_integers(c->zero_power->a);
            console->increase(bytes);
            console->record([&]{console->cores.push_back(c.get());});
#ifdef D0_SQLITE
            console_index_legacy(*c);
#endif
        }
        return c;
    }
    std::shared_ptr<Matrix> square(Core& c) {
        if(c.squares.size()>1&&c.squares[1]){
            numeric_limit::check_matrix(*c.squares[1],true);
            return c.squares[1];
        }
        auto square=std::make_shared<Matrix>(multiply(c.matrix,c.matrix));
        const auto before=console_vector(c.squares);
        if(c.squares.size()<2)c.squares.resize(2);
        c.squares[1]=std::move(square);
        ++counters.matrix_products;
        if(console){
            console->increase(console_vector(c.squares)-before+console_matrix(*c.squares[1]));
            console_matrix_changed(c,ConsoleCache::matrix_squares);
        }
        return c.squares[1];
    }
    std::shared_ptr<Core> product(const std::shared_ptr<Core>& left,const std::shared_ptr<Core>& right){
        if(left->matrix.n!=right->matrix.n)throw std::invalid_argument("matrix product dimension mismatch");
        if(left->is_zero||right->is_identity)return left;
        if(right->is_zero||left->is_identity)return right;
        const ProductKey key{left->id,right->id};
        auto old=products.find(key);
        if(old!=products.end())return old->second.result;
        auto result=intern(multiply(left->matrix,right->matrix));
        ++counters.matrix_products;
        const auto& change=products.emplace(key,Product{left.get(),right.get(),result}).first->second;
        if(console){
            console->increase(console_entry(products));
            console->record([&]{console->matrix_products.push_back(&change);});
        }
        return result;
    }
    const Z& rank_factor(Core& c,mpz_srcptr t) {
        if(one(c.trace)){++counters.power_hits;return c.trace;}
        if(mpz_cmp_ui(t,1)==0){++counters.power_hits;return rank_unit;}
        if(zero(c.trace)){++counters.power_hits;return c.trace;}
        const bool new_cache=!c.rank_factors;
        auto& factors=c.rank_cache();auto key=mask_key(t);auto found=factors.find(key);
        if(found!=factors.end()){numeric_limit::check_integer(found->second.v);++counters.power_hits;return found->second;}
        ++counters.power_misses;
        Z exponent=copy(t);mpz_sub_ui(exponent.v,exponent.v,1);
        auto factor=scalar_power(c.trace,exponent.v);
        const auto& added=*factors.emplace(std::move(key),std::move(factor)).first;
        if(console){
            console->increase((new_cache?sizeof(Core::RankCache):0)+console_entry(factors)+
                              added.first.size()+console_integer(added.second));
            console_matrix_changed(c,ConsoleCache::matrix_rank);
        }
        return added.second;
    }
    Plan& plan(Core& c,mpz_srcptr input_mask) {
        const auto& key=reachable_key(c,input_mask);
        auto& plans=c.projection->plans;
        const auto found=plans.find(key);
        if(found!=plans.end())return found->second;
        const auto seen=mask_value(key);
        Z overlap;Plan plan;
        for(std::size_t i=0;i<c.matrix.n;++i){
            mpz_and(overlap.v,seen.v,c.rows[i].v);
            if(!zero(overlap))plan.indices.push_back(i);
        }
        Matrix reduced=blank(plan.indices.size());
        for(std::size_t i=0;i<reduced.n;++i)for(std::size_t j=0;j<reduced.n;++j)
            reduced.a[i*reduced.n+j]=c.matrix.a[plan.indices[i]*c.matrix.n+plan.indices[j]];
        plan.core=intern(std::move(reduced));
        auto& entry=*plans.emplace(key,std::move(plan)).first;
        if(console){
            console->increase(console_entry(plans)+entry.first.size()+console_vector(entry.second.indices));
            console->record([&]{console->plans.emplace_back(&c,&entry.first);});
        }
        return entry.second;
    }
    Vector apply_core(Core& c,const Vector& x,mpz_srcptr t) {
        if(c.small_kind==4){Vector out=x;Z amount;for(std::size_t i=0;i<2;++i)if(!zero(c.matrix.a[i*2+1-i])){numeric_limit::multiply(amount.v,x[1-i].v,t);numeric_limit::add_product(out[i].v,amount.v,c.matrix.a[i*2+1-i].v);}return out;}
        if(c.small_kind==5)return mpz_odd_p(t)?mv(c.matrix,x):x;
        if(c.small_kind!=3)return mv(*power(c,t),x);
        /* Nonnegative unipotent 3x3: N=A-I has zero diagonal, N^3=0. */
        profile(c.matrix);auto nilpotent=[&](const Vector& v){Vector out(3);for(std::size_t i=0;i<3;++i)for(auto at=c.matrix.offsets[i];at<c.matrix.offsets[i+1];++at){auto j=c.matrix.columns[at];if(i!=j)limited_product(out[i],c.matrix.a[i*3+j],v[j]);}return out;};
        auto first=nilpotent(x);bool any=false;for(const auto& value:first)if(!zero(value)){any=true;break;}if(!any)return x;
        auto second=mpz_cmp_ui(t,1)>0?nilpotent(first):Vector();any=false;for(const auto& value:second)if(!zero(value)){any=true;break;}
        Z choose;if(any)numeric_limit::binomial(choose.v,t,2);
        Vector out=x;for(std::size_t i=0;i<3;++i){numeric_limit::add_product(out[i].v,t,first[i].v);if(any)numeric_limit::add_product(out[i].v,choose.v,second[i].v);}return out;
    }
    static std::vector<std::size_t> compose_destinations(const std::vector<std::size_t>& first,const std::vector<std::size_t>& second){std::vector<std::size_t> out(first.size(),pending);for(std::size_t i=0;i<first.size();++i)if(first[i]!=pending)out[i]=second[first[i]];return out;}
    static std::vector<std::size_t> column_destinations(const Core& c){std::vector<std::size_t> out(c.matrix.n,pending);for(std::size_t col=0;col<c.matrix.n;++col){const auto& support=c.columns[col];if(mpz_popcount(support.v)>1)return {};if(!zero(support)){auto row=static_cast<std::size_t>(mpz_scan1(support.v,0));if(!one(c.matrix.a[row*c.matrix.n+col]))return {};out[col]=row;}}return out;}
    Scatter& scatter_plan(Core& c){
        if(c.scatter)return *c.scatter;
        auto result=std::make_unique<Scatter>();
        auto base=column_destinations(c);
        result->accepted=base.size()==c.matrix.n;
        if(result->accepted)result->squares.push_back(std::move(base));
        c.scatter=std::move(result);
        if(console){
            console->increase(sizeof(Scatter)+console_vector(c.scatter->squares)+
                              (c.scatter->accepted?console_vector(c.scatter->squares.front()):0));
            console_matrix_changed(c,ConsoleCache::matrix_scatter);
        }
        return *c.scatter;
    }
    const GatherGraph& permutation(Core& c){
        if(!c.scatter){
            c.scatter=std::make_unique<Scatter>();
            if(console)console->increase(sizeof(Scatter));
        }
        if(!c.scatter->permutation){
            std::vector<std::size_t> predecessor(c.matrix.n);
            for(std::size_t row=0;row<c.matrix.n;++row)
                predecessor[row]=static_cast<std::size_t>(mpz_scan1(c.rows[row].v,0));
            c.scatter->permutation=gather_graph(predecessor).get();
        }
        return *c.scatter->permutation;
    }
    const std::vector<std::size_t>& scatter_power(Core& core,Scatter& plan,std::size_t steps){
        const auto found=plan.powers.find(steps);
        if(found!=plan.powers.end())return found->second;
        std::vector<std::size_t> result(plan.squares[0].size());
        std::iota(result.begin(),result.end(),std::size_t{0});
        for(std::size_t bit=0,left=steps;left;left>>=1,++bit){
            while(plan.squares.size()<=bit){
                const auto before=console_vector(plan.squares);
                plan.squares.push_back(compose_destinations(plan.squares.back(),plan.squares.back()));
                if(console){
                    console->increase(console_vector(plan.squares)-before+console_vector(plan.squares.back()));
                    console_matrix_changed(core,ConsoleCache::matrix_scatter);
                }
            }
            if(left&1)result=compose_destinations(result,plan.squares[bit]);
        }
        const auto& added=plan.powers.emplace(steps,std::move(result)).first->second;
        if(console){
            console->increase(sizeof(decltype(plan.powers)::value_type)+3*sizeof(void*)+console_vector(added));
            console_matrix_changed(core,ConsoleCache::matrix_scatter);
        }
        return added;
    }
    Vector apply_scatter(Core& core,Scatter& plan,const Vector& x,mpz_srcptr t){
        const auto& destinations=scatter_power(core,plan,size_value(copy(t)));
        Vector out(x.size());
        for(std::size_t i=0;i<x.size();++i)if(destinations[i]!=pending){
            auto& value=out[destinations[i]];
            numeric_limit::add(value.v,value.v,x[i].v);
        }
        return checked_state(std::move(out));
    }
    FixedTransient& fixed_transient(Core& c){
        if(c.transient)return *c.transient;
        auto result=std::make_unique<FixedTransient>();
        std::vector<std::size_t> count(c.matrix.n),level(c.matrix.n,0),queue;
        for(std::size_t i=0;i<c.matrix.n;++i){
            count[i]=static_cast<std::size_t>(mpz_popcount(c.rows[i].v));
            if(!count[i]){level[i]=1;queue.push_back(i);}
        }
        for(std::size_t at=0;at<queue.size();++at){
            auto v=queue[at];result->steps=std::max(result->steps,level[v]);
            for(auto bit=mpz_scan1(c.columns[v].v,0);bit!=std::numeric_limits<mp_bitcnt_t>::max();bit=mpz_scan1(c.columns[v].v,bit+1)){
                auto i=static_cast<std::size_t>(bit);level[i]=std::max(level[i],level[v]+1);
                if(!--count[i])queue.push_back(i);
            }
        }
        for(std::size_t i=0;i<count.size();++i)if(count[i])result->active.push_back(i);
        if(result->active.empty())result->ready=true;
        c.transient=std::move(result);
        if(console){
            console->increase(sizeof(FixedTransient)+console_vector(c.transient->active));
            console_matrix_changed(c,ConsoleCache::matrix_transient);
        }
        return *c.transient;
    }
    static std::size_t console_rect_rows(const RectRows& rows){
        auto bytes=console_vector(rows);
        for(const auto& row:rows){
            bytes+=console_vector(row);
            for(const auto& term:row)bytes+=console_integer(term.second);
        }
        return bytes;
    }
    void prepare_transient(Core& c,FixedTransient& result){
        if(result.ready)return;
        auto r=result.active.size();
        Matrix reduced=blank(r);
        for(std::size_t i=0;i<r;++i)for(std::size_t j=0;j<r;++j)reduced.a[i*r+j]=c.matrix.a[result.active[i]*c.matrix.n+result.active[j]];
        auto kernel=intern(std::move(reduced));
        profile(c.matrix);
        RectRows rows(r);
        for(std::size_t i=0;i<r;++i)rows[i].emplace_back(result.active[i],Z(1ul));
        Vector sum(c.matrix.n);
        std::vector<bool> present(c.matrix.n,false);
        std::vector<std::size_t> touched;
        for(std::size_t step=0;step<result.steps;++step){
            RectRows next(r);
            for(std::size_t i=0;i<r;++i){
                for(const auto& term:rows[i])for(auto at=c.matrix.offsets[term.first];at<c.matrix.offsets[term.first+1];++at){
                    auto col=c.matrix.columns[at];
                    if(!present[col]){present[col]=true;touched.push_back(col);}
                    add_product(sum[col],term.second,c.matrix.a[term.first*c.matrix.n+col]);
                }
                std::sort(touched.begin(),touched.end());
                for(auto col:touched){
                    if(!zero(sum[col]))next[i].emplace_back(col,std::move(sum[col]));
                    mpz_set_ui(sum[col].v,0);present[col]=false;
                }
                touched.clear();
            }
            rows=std::move(next);
        }
        result.kernel=kernel.get();result.prefix=std::move(rows);result.ready=true;
        if(console){
            console->increase(console_rect_rows(result.prefix));
            console_matrix_changed(c,ConsoleCache::matrix_transient);
        }
    }
    Vector apply_transient(Core& c,const Vector& x,mpz_srcptr t){auto& plan=fixed_transient(c);if(plan.active.empty())return Vector(x.size());prepare_transient(c,plan);Vector reduced(plan.active.size());bool compact=false;
        if(plan.steps==1){profile(c.matrix);NativeValues input;const auto* values=c.matrix.fits64?input.read(x):nullptr;if(values&&safe_bound(c.matrix.maximum,input.maximum,c.matrix.n)){for(std::size_t i=0;i<reduced.size();++i){auto row=plan.active[i];std::uint64_t sum=0;for(auto at=c.matrix.offsets[row];at<c.matrix.offsets[row+1];++at){auto col=c.matrix.columns[at];sum+=c.matrix.small[at]*values[col];}set64(reduced[i],sum);}compact=true;}}
        if(!compact){
            // Every contribution is nonnegative. A live column can pass
            // its whole value through any remaining number of passes.
            const bool limit_prefix=numeric_limit::bits&&
                (compare_size(t,plan.steps)==0||
                 std::none_of(plan.kernel->columns.begin(),plan.kernel->columns.end(),
                              [](const Z& column){return zero(column);}));
            for(std::size_t i=0;i<reduced.size();++i)for(const auto& term:plan.prefix[i]){
                if(limit_prefix)limited_product(reduced[i],term.second,x[term.first]);
                else add_product(reduced[i],term.second,x[term.first]);
            }
        }
        Z remaining;subtract_size(remaining.v,t,plan.steps);
        auto result=zero(remaining)?std::move(reduced):apply_numeric(*plan.kernel,reduced,remaining.v);
        Vector out(x.size());
        for(std::size_t i=0;i<plan.active.size();++i)out[plan.active[i]]=std::move(result[i]);
        return out;
    }
    static std::unique_ptr<GuardCyclePlan> describe_guard_cycles(const Core& core){
        constexpr auto limit=GuardCyclePlan::width_limit;
        const auto n=core.matrix.n;
        std::array<unsigned char,limit> successor{};
        std::uint64_t moving=0;
        if(!accumulator_shape(core,successor,moving,false))return {};

        auto result=std::make_unique<GuardCyclePlan>();
        std::array<std::uint64_t,limit> weights{};
        result->order.reserve(n);
        for(std::size_t i=0;i<n;++i)if(!(moving&(std::uint64_t{1}<<i)))
            result->sinks|=std::uint64_t{1}<<i;
        std::array<unsigned char,limit> phases;
        while(moving){
            const auto start=low_bit_index(moving);
            const auto begin=result->order.size();
            std::uint64_t members=0;
            auto i=start;
            do{
                phases[i]=static_cast<unsigned char>(result->order.size()-begin);
                members|=std::uint64_t{1}<<i;
                result->order.push_back(static_cast<unsigned char>(i));
                i=successor[i];
            }while(i!=start);
            moving&=~members;
            const auto tap_begin=result->taps.size();
            for(auto sinks=result->sinks;sinks;sinks&=sinks-1){
                const auto j=low_bit_index(sinks);
                auto taps=get64(core.rows[j])&members;
                for(;taps;taps&=taps-1){
                    if(result->taps.size()==GuardCyclePlan::tap_limit)return {};
                    const auto k=low_bit_index(taps);
                    const auto weight=static_cast<std::uint32_t>(get64(core.matrix.a[j*n+k]));
                    result->taps.push_back({static_cast<unsigned char>(j),phases[k],weight});
                    weights[j]+=weight;
                }
            }
            result->cycles.push_back({static_cast<unsigned char>(begin),static_cast<unsigned char>(result->order.size()),
                static_cast<unsigned char>(tap_begin),static_cast<unsigned char>(result->taps.size())});
        }
        result->max_weight=*std::max_element(weights.begin(),weights.end());
        return result;
    }

    const GuardCyclePlan* guard_cycle_plan(const Core& core){
        if(!guard_cycles){
            guard_cycles=std::make_unique<GuardCycleCache>();
            if(console)console->increase(sizeof(GuardCycleCache));
        }
        auto& entry=guard_cycles->entries[core.id%guard_cycles->entries.size()];
        if(entry.core!=&core){
            auto plan=describe_guard_cycles(core);
            if(console){
                if(entry.plan)console->decrease(guard_cycle_storage(*entry.plan));
                if(plan)console->increase(guard_cycle_storage(*plan));
            }
            entry={&core,std::move(plan)};
        }
        return entry.plan.get();
    }

    static std::optional<Vector> apply_guard_cycles_native(const GuardCyclePlan& plan,const FixedTransient* prefix,
                                                            const Vector& values,std::uint64_t horizon){
        constexpr auto limit=GuardCyclePlan::width_limit;
        constexpr auto maximum=std::numeric_limits<std::uint64_t>::max();
        NativeValues input;
        const auto* source=input.read(values);
        if(!source)return {};
        std::array<std::uint64_t,limit> reduced,numeric;
        auto largest=input.maximum;
        if(prefix){
            largest=0;
            for(std::size_t i=0;i<prefix->prefix.size();++i){
                std::uint64_t sum=0;
                for(const auto& term:prefix->prefix[i])if(const auto value=source[term.first]){
                    if(!fits64(term.second))return {};
                    const auto weight=get64(term.second);
                    if(weight==1){if(value>maximum-sum)return {};}
                    else if(weight>(maximum-sum)/value)return {};
                    sum+=weight*value;
                }
                reduced[i]=sum;
                largest=std::max(largest,sum);
            }
            source=reduced.data();
        }
        // Bound the full cycle sums and every weighted accumulator.
        const auto bound=std::max<std::uint64_t>(limit,horizon);
        if(plan.max_weight&&((maximum-1)/plan.max_weight<bound||
                            largest>maximum/(1+bound*plan.max_weight)))return {};
        for(auto sinks=plan.sinks;sinks;sinks&=sinks-1){
            const auto i=low_bit_index(sinks);
            numeric[i]=source[i];
        }
        for(const auto cycle:plan.cycles){
            const unsigned period=cycle.end-cycle.begin;
            const auto turns=horizon/period;
            const auto remainder=static_cast<unsigned>(horizon%period);
            const auto* order=plan.order.data()+cycle.begin;
            auto phase=remainder;
            for(unsigned i=0;i<period;++i){
                numeric[order[i]]=source[order[phase]];
                if(++phase==period)phase=0;
            }
            if(cycle.tap_begin==cycle.tap_end)continue;
            std::uint64_t sum=0;
            for(unsigned i=0;i<period;++i)sum+=source[order[i]];
            const auto whole=turns*sum;
            for(auto j=cycle.tap_begin;j<cycle.tap_end;++j){
                const auto tap=plan.taps[j];
                auto contribution=whole;
                phase=tap.phase;
                for(unsigned i=0;i<remainder;++i){
                    contribution+=source[order[phase]];
                    if(++phase==period)phase=0;
                }
                numeric[tap.output]+=tap.weight*contribution;
            }
        }
        Vector out(values.size());
        const auto n=prefix?prefix->active.size():values.size();
        for(std::size_t i=0;i<n;++i)set64(out[prefix?prefix->active[i]:i],numeric[i]);
        return out;
    }

    static Vector apply_guard_cycles_gmp(const GuardCyclePlan& plan,const FixedTransient* prefix,
                                         const Vector& values,mpz_srcptr horizon){
        Vector reduced;
        if(prefix){
            reduced.resize(prefix->active.size());
            for(std::size_t i=0;i<reduced.size();++i)
                for(const auto& term:prefix->prefix[i])add_product(reduced[i],term.second,values[term.first]);
        }
        const auto& input=prefix?reduced:values;
        Vector out(values.size());
        const auto output=[&](auto i)->Z&{return out[prefix?prefix->active[i]:i];};
        for(auto sinks=plan.sinks;sinks;sinks&=sinks-1){
            const auto i=low_bit_index(sinks);
            output(i)=input[i];
        }
        Z turns,sum,whole,contribution;
        for(const auto cycle:plan.cycles){
            const unsigned period=cycle.end-cycle.begin;
            const auto remainder=mpz_fdiv_q_ui(turns.v,horizon,period);
            const auto* order=plan.order.data()+cycle.begin;
            auto phase=remainder;
            for(unsigned i=0;i<period;++i){
                output(order[i])=input[order[phase]];
                if(++phase==period)phase=0;
            }
            if(cycle.tap_begin==cycle.tap_end)continue;
            mpz_set_ui(sum.v,0);
            for(unsigned i=0;i<period;++i)mpz_add(sum.v,sum.v,input[order[i]].v);
            mpz_mul(whole.v,turns.v,sum.v);
            for(auto j=cycle.tap_begin;j<cycle.tap_end;++j){
                const auto tap=plan.taps[j];
                contribution=whole;
                phase=tap.phase;
                for(unsigned i=0;i<remainder;++i){
                    mpz_add(contribution.v,contribution.v,input[order[phase]].v);
                    if(++phase==period)phase=0;
                }
                mpz_addmul_ui(output(tap.output).v,contribution.v,tap.weight);
            }
        }
        return out;
    }

    Vector apply_guard_numeric(Core& base,const Vector& values,mpz_srcptr steps){
        const auto fallback=[&]{return apply_numeric(base,values,steps);};
        if(base.matrix.n>GuardCyclePlan::width_limit||base.fixed||base.rank_one||base.unit_permutation||
           mpz_cmp_ui(steps,64)<0)return fallback();
        if(numeric_limit::bits){
            // At most sixteen prefix passes over 32-bit coefficients, then
            // linear growth. Leave tight/custom scopes on the old evaluator.
            if(numeric_limit::bits!=numeric_limit::console_bits||numeric_limit::aggregate_bits!=numeric_limit::matrix_bits||
               mpz_sizeinbase(steps,2)>128)return fallback();
            for(const auto& value:values)
                if(mpz_size(value.v)>8192/GMP_NUMB_BITS)return fallback();
        }
        const FixedTransient* prefix=nullptr;
        const Core* kernel=&base;
        if(base.has_zero_rows){
            prefix=base.transient.get();
            if(!prefix||!prefix->ready||!prefix->kernel||prefix->steps>16||base.matrix.max_bits>32)
                return fallback();
            kernel=prefix->kernel;
        }
        if(kernel->matrix.max_bits>32||kernel->fixed||kernel->rank_one||kernel->unit_permutation)
            return fallback();
        const auto* plan=guard_cycle_plan(*kernel);
        if(!plan)return fallback();
        const auto delay=prefix?static_cast<unsigned long>(prefix->steps):0;
        if(mpz_sizeinbase(steps,2)<=64){
            if(auto result=apply_guard_cycles_native(*plan,prefix,values,get64(steps)-delay))
                return std::move(*result);
        }
        if(!delay)return apply_guard_cycles_gmp(*plan,nullptr,values,steps);
        Z remaining;
        mpz_sub_ui(remaining.v,steps,delay);
        return apply_guard_cycles_gmp(*plan,prefix,values,remaining.v);
    }

    bool permutation_tail(Core& core){
        if(core.support_permutation)return true;
        if(core.matrix.n<18||!core.has_zero_rows||core.fixed||core.rank_one)return false;
        auto& tail=fixed_transient(core);
        if(tail.active.size()<17||tail.permutation_rejected)return false;
        if(!tail.ready){
            // A date needs no numeric prefix when the surviving block is not a permutation.
            Z active,columns,used;
            for(auto row:tail.active)setbit(active.v,row);
            for(auto row:tail.active){
                mpz_and(columns.v,active.v,core.rows[row].v);
                if(mpz_popcount(columns.v)!=1){tail.permutation_rejected=true;return false;}
                const auto col=static_cast<std::size_t>(mpz_scan1(columns.v,0));
                if(tstbit(used.v,col)||!one(core.matrix.a[row*core.matrix.n+col])){
                    tail.permutation_rejected=true;return false;
                }
                setbit(used.v,col);
            }
            prepare_transient(core,tail);
        }
        return tail.kernel&&tail.kernel->unit_permutation;
    }
    bool permutation_zero(const Handle& handle,mpz_srcptr mask,std::size_t variable,std::size_t& step){
        const auto& base=*handle.core;
        const auto* tail=base.support_permutation?nullptr:base.transient.get();
        auto& core=tail?*tail->kernel:*handle.core;
        Z current=copy(mask);
        const auto prefix=tail?tail->steps:0;
        for(std::size_t at=0;at<prefix;++at){
            current=successor(*handle.support,current.v);
            if(!tstbit(current.v,variable)){step=at+1;return true;}
        }
        const auto mapped=std::lower_bound(handle.active.begin(),handle.active.end(),variable);
        if(mapped==handle.active.end()||*mapped!=variable){step=1;return true;}
        auto local=static_cast<std::size_t>(mapped-handle.active.begin());
        if(tail){
            const auto stable=std::lower_bound(tail->active.begin(),tail->active.end(),local);
            if(stable==tail->active.end()||*stable!=local)
                throw std::logic_error("positive coordinate outside permutation tail");
            local=static_cast<std::size_t>(stable-tail->active.begin());
        }
        const auto& graph=permutation(core);
        const auto start=local;
        std::size_t date=prefix;
        do{
            local=graph.pred[local];++date;
            const auto global=handle.active[tail?tail->active[local]:local];
            if(!tstbit(current.v,global)){step=date;return true;}
        }while(local!=start);
        return false;
    }
    Z permutation_mask(const Handle& handle,mpz_srcptr mask,mpz_srcptr steps){
        const auto* tail=handle.core->support_permutation?nullptr:handle.core->transient.get();
        auto& core=tail?*tail->kernel:*handle.core;
        auto current=copy(mask),remaining=copy(steps);
        const auto prefix=tail?tail->steps:0;
        for(std::size_t i=0;i<prefix&&!zero(remaining);++i){
            current=successor(*handle.support,current.v);
            mpz_sub_ui(remaining.v,remaining.v,1);
        }
        if(zero(remaining))return current;
        const auto& graph=permutation(core);
        const auto coordinate=[&](std::size_t i){return handle.active[tail?tail->active[i]:i];};
        Z out;
        for(std::size_t block=0;block<graph.cyclic.size();++block){
            const auto start=graph.starts[block],length=graph.starts[block+1]-start;
            auto phase=length==1?0:size_remainder(remaining.v,length);
            for(std::size_t i=0;i<length;++i){
                if(tstbit(current.v,coordinate(graph.order[start+phase])))
                    setbit(out.v,coordinate(graph.order[start+i]));
                if(++phase==length)phase=0;
            }
        }
        return out;
    }
    Vector apply_numeric(Core& c,const Vector& x,mpz_srcptr t){
        if(!mpz_sgn(t))return x;
        if(c.fixed&&c.transient&&c.transient->ready&&c.transient->kernel)return mv(c.matrix,x);
        if(c.unit_permutation&&mpz_cmp_ui(t,1)>0){
            if(c.is_identity)return x;
            return apply_fusion(nullptr,x,permutation(c),t);
        }
        if(c.has_zero_rows&&mpz_cmp_ui(t,1)==0)return mv(c.matrix,x);
        const auto has_value=[](const Z& value){return !zero(value);};
        if(c.has_zero_rows||c.rank_one){
            if(std::none_of(x.begin(),x.end(),has_value))return Vector(x.size());
        }else if(!x.empty()&&std::all_of(x.begin(),x.end(),has_value)){
            return apply_core(c,x,t);
        }
        if(c.rank_one){if(c.rank_one==2&&mpz_cmp_ui(t,1)>0){if(zero(c.trace))return Vector(x.size());auto known=rank_recipes.find(c.id);if(known==rank_recipes.end())known=rank_recipes.emplace(c.id,std::make_unique<RankRecipe>(c.matrix)).first;return known->second->apply(c.matrix,x,[&]()->const Z& {return rank_factor(c,t);});}
            auto y=mv(c.matrix,x);bool any=false;for(const auto& v:y)if(!zero(v)){any=true;break;}if(any&&mpz_cmp_ui(t,1)>0){const auto& factor=rank_factor(c,t);if(!one(factor))for(auto& v:y)numeric_limit::multiply(v.v,v.v,factor.v);}return checked_state(std::move(y));}
        if(c.has_zero_rows){auto& transient=fixed_transient(c);if(compare_size(t,transient.steps)>=0)return apply_transient(c,x,t);if(c.matrix.n>=8){auto& scatter=scatter_plan(c);if(scatter.accepted)return apply_scatter(c,scatter,x,t);}}
        if(c.has_zero_rows){
            auto first=mv(c.matrix,x);bool changed=false,positive=false;
            for(std::size_t i=0;i<first.size();++i){
                if(mpz_cmp(first[i].v,x[i].v))changed=true;
                if(!zero(first[i]))positive=true;
            }
            if(mpz_cmp_ui(t,1)==0||!changed||!positive)return first;
            if(!c.live){
                auto live=std::make_unique<Plan>();
                for(std::size_t i=0;i<c.rows.size();++i)if(!zero(c.rows[i]))live->indices.push_back(i);
                Matrix reduced=blank(live->indices.size());
                for(std::size_t i=0;i<reduced.n;++i)for(std::size_t j=0;j<reduced.n;++j)
                    reduced.a[i*reduced.n+j]=c.matrix.a[live->indices[i]*c.matrix.n+live->indices[j]];
                live->core=intern(std::move(reduced));c.live=std::move(live);
                if(console){
                    console->increase(sizeof(Plan)+console_vector(c.live->indices));
                    console_matrix_changed(c,ConsoleCache::matrix_live);
                }
            }
            Vector reduced;for(auto i:c.live->indices)reduced.push_back(first[i]);
            Z remaining=copy(t);mpz_sub_ui(remaining.v,remaining.v,1);
            auto core=c.live->core.lock();auto result=apply_numeric(*core,reduced,remaining.v);Vector out(x.size());
            for(std::size_t i=0;i<c.live->indices.size();++i)out[c.live->indices[i]]=std::move(result[i]);
            return out;
        }
        const auto mask=values_mask(x);
        if(zero(mask))return Vector(x.size());
        auto& p=plan(c,mask.v);if(p.indices.size()==x.size())return apply_core(c,x,t);auto first=mv(c.matrix,x);if(mpz_cmp_ui(t,1)==0)return first;Vector reduced;reduced.reserve(p.indices.size());for(auto i:p.indices)reduced.push_back(first[i]);Z remaining=copy(t);mpz_sub_ui(remaining.v,remaining.v,1);auto core=p.core.lock();auto result=apply_numeric(*core,reduced,remaining.v);Vector out(x.size());for(std::size_t i=0;i<p.indices.size();++i)out[p.indices[i]]=std::move(result[i]);return out;
    }
    std::shared_ptr<const Matrix> cache_power(Core& core,std::string key,std::shared_ptr<const Matrix> matrix){
        if(!matrix->total_bits)numeric_limit::profile_matrix(*matrix);
        numeric_limit::check_matrix(*matrix,true);
        const auto owned=console&&matrix.use_count()==1;
        const auto& added=*core.powers->emplace(std::move(key),std::move(matrix)).first;
        if(console){
            console->increase(console_entry(*core.powers)+added.first.size()+
                              (owned?console_power_matrix(added.second):0));
            console_matrix_changed(core,ConsoleCache::matrix_powers);
        }
        return added.second;
    }
    static std::optional<Matrix> binomial_power(const Core& core,mpz_srcptr steps){
        const auto& a=core.matrix;
        std::array<std::size_t,64> degree{},height{},order{};
        std::size_t used=0,terms=0;
        for(std::size_t i=0;i<a.n;++i){
            if(!one(a.a[i*a.n+i]))return std::nullopt;
            degree[i]=static_cast<std::size_t>(mpz_popcount(core.rows[i].v))-1;
            terms+=degree[i];
            if(!degree[i])order[used++]=i;
        }
        if(!terms||terms>8*a.n)return std::nullopt;
        std::array<std::uint64_t,64> destinations{};
        for(std::size_t j=0;j<a.n;++j)destinations[j]=get64(core.columns[j])&~(UINT64_C(1)<<j);
        std::size_t maximum=0;
        for(std::size_t at=0;at<used;++at){
            const auto j=order[at];
            for(auto edges=destinations[j];edges;edges&=edges-1){
                const auto i=low_bit_index(edges);
                height[i]=std::max(height[i],height[j]+1);
                maximum=std::max(maximum,height[i]);
                if(!--degree[i])order[used++]=i;
            }
        }
        if(used!=a.n||!maximum)return std::nullopt;
        // I+N with an acyclic off-diagonal support proves N^(maximum+1)=0.
        // Traverse outgoing edges while advancing each column through N.
        auto out=identity(a.n);
        Vector weights(maximum+1),current(a.n),next(a.n);
        for(std::size_t k=1;k<=maximum;++k){
            numeric_limit::binomial(weights[k].v,steps,static_cast<unsigned long>(k));
        }
        for(std::size_t source=0;source<a.n;++source){
            if(!destinations[source])continue;
            mpz_set_ui(current[source].v,1);
            auto active=UINT64_C(1)<<source;
            for(std::size_t k=1;k<=maximum&&active&&!zero(weights[k]);++k){
                std::uint64_t following=0;
                for(auto bits=active;bits;bits&=bits-1){
                    const auto j=low_bit_index(bits);
                    for(auto edges=destinations[j];edges;edges&=edges-1){
                        const auto i=low_bit_index(edges);
                        limited_product(next[i],a.a[i*a.n+j],current[j]);
                    }
                    mpz_set_ui(current[j].v,0);
                    following|=destinations[j];
                }
                // Positive edges make the live masks exact. Clearing each
                // visited input leaves the next scratch vector ready after swap.
                for(auto bits=following;bits;bits&=bits-1){
                    const auto i=low_bit_index(bits);
                    auto& cell=out.a[i*a.n+source];
                    limited_product(cell,weights[k],next[i]);
                }
                current.swap(next);
                active=following;
            }
            for(;active;active&=active-1)mpz_set_ui(current[low_bit_index(active)].v,0);
        }
        return out;
    }
    static std::size_t console_ladder_row(const Pair& row){
        return console_integer(row.first)+console_integer(row.second);
    }
    static std::size_t console_ladder_row(const Cubic& row){
        std::size_t bytes=0;
        for(const auto& value:row)bytes+=console_integer(value);
        return bytes;
    }
    static std::size_t console_ladder_row(const Vector& row){return console_integers(row);}
    template<class Row> struct LadderGrowth {
        Impl& owner;
        Core& core;
        std::vector<Row>& ladder;
        ConsoleCache::MatrixFact fact;
        std::size_t size,bytes;
        LadderGrowth(Impl& engine,Core& matrix,std::vector<Row>& rows,ConsoleCache::MatrixFact kind)
            :owner(engine),core(matrix),ladder(rows),fact(kind),size(rows.size()),bytes(console_vector(rows)){}
        ~LadderGrowth(){
            if(!owner.console||ladder.size()==size)return;
            auto growth=console_vector(ladder)-bytes;
            for(auto i=size;i<ladder.size();++i)growth+=console_ladder_row(ladder[i]);
            owner.console->increase(growth);
            owner.console_matrix_changed(core,fact);
        }
    };
    std::shared_ptr<const Matrix> cubic_power_matrix(Core& core,const Cubic& coefficients){
        auto squared=zero(coefficients[2])?nullptr:square(core);
        auto result=blank(3);
        std::array<unsigned char,9> cells{};
        bool compact=false;
        const bool large=std::any_of(coefficients.begin(),coefficients.end(),[](const Z& x){
            return mpz_size(x.v)>=8;
        });
        for(unsigned char i=0;i<cells.size();++i){
            cells[i]=i;
            if(large){
                for(unsigned char j=0;j<i;++j)if(cells[j]==j&&
                    (i%4==0)==(j%4==0)&&!mpz_cmp(core.matrix.a[i].v,core.matrix.a[j].v)&&
                    (!squared||!mpz_cmp(squared->a[i].v,squared->a[j].v))&&
                    mpz_size(result.a[j].v)>=8){
                    cells[i]=j;
                    compact=true;
                    break;
                }
            }
            if(cells[i]!=i)continue;
            auto& cell=result.a[i];
            limited_product(cell,coefficients[1],core.matrix.a[i]);
            if(squared)limited_product(cell,coefficients[2],squared->a[i]);
            if(i%4==0)numeric_limit::add(cell.v,cell.v,coefficients[0].v);
        }
        if(compact)return aliased_power(std::move(result),cells);
        return std::make_shared<Matrix>(std::move(result));
    }

    std::shared_ptr<const Matrix> power(Core& c,mpz_srcptr t) {
        if(!mpz_sgn(t)){++counters.power_hits;return unit_matrix(c.matrix.n);}
        if(c.fixed||mpz_cmp_ui(t,1)==0){++counters.power_hits;return c.squares[0];}
        if(c.zero_power&&mpz_cmp_ui(t,c.zero_after)>=0){++counters.power_hits;return c.zero_power;}
        if(c.small_kind==2){++counters.power_hits;auto phase=mpz_fdiv_ui(t,3);return phase==0?unit_matrix(c.matrix.n):phase==1?c.squares[0]:square(c);}
        if(c.small_kind==5){++counters.power_hits;return mpz_odd_p(t)?c.squares[0]:unit_matrix(2);}
        const bool new_cache=!c.powers;
        auto& powers=c.power_cache();
        if(console&&new_cache)console->increase(sizeof(Core::PowerCache));
        std::string key;
        const std::string* lookup=&key;
        if constexpr(GMP_NUMB_BITS==64){
            if(mpz_size(t)==1)key=small_mask_key(mpz_getlimbn(t,0));
            else lookup=&mask_lookup_key(t,key);
        }else key=mask_key(t);
        const auto found=powers.find(*lookup);
        if(found!=powers.end()){numeric_limit::check_matrix(*found->second,true);++counters.power_hits;return found->second;}
        if(lookup!=&key)key=*lookup;
        ++counters.power_misses;
        if(c.unit_permutation){
            const auto& graph=permutation(c);
            auto result=std::make_shared<Matrix>(blank(c.matrix.n));
            for(std::size_t block=0;block<graph.cyclic.size();++block){
                const auto start=graph.starts[block],length=graph.starts[block+1]-start;
                const auto shift=length==1?0:size_remainder(t,length);
                auto phase=shift;
                for(std::size_t i=0;i<length;++i){
                    const auto target=graph.order[start+i],source=graph.order[start+phase];
                    mpz_set_ui(result->a[target*c.matrix.n+source].v,1);
                    if(++phase==length)phase=0;
                }
            }
            return cache_power(c,std::move(key),std::move(result));
        }
        if(c.rank_one){
            auto result=std::make_shared<Matrix>(blank(c.matrix.n));
            const auto& factor=rank_factor(c,t);
            auto remaining=numeric_limit::bits?numeric_limit::aggregate_bits-result->a.size():0;
            for(std::size_t i=0;i<c.matrix.a.size();++i){
                numeric_limit::multiply(result->a[i].v,c.matrix.a[i].v,factor.v);
                if(numeric_limit::bits){
                    const auto growth=mpz_sizeinbase(result->a[i].v,2)-1;
                    if(growth>remaining)numeric_limit::exceeded();
                    remaining-=growth;
                }
            }
            return cache_power(c,std::move(key),std::move(result));
        }
        if(numeric_limit::bits&&c.matrix.n<=3)
            for(std::size_t i=0;i<c.matrix.n;++i)
                numeric_limit::check_power(c.matrix.a[i*(c.matrix.n+1)].v,t);
        if(c.matrix.n==3){
            if(c.small_kind==3&&numeric_limit::bits){
                // A=I+N, N^3=0. Compute the nonnegative entries directly.
                // In the signed basis I,A,A^2 the cancelled coefficients
                // can be larger than the actual matrix or request limit.
                auto result=std::make_shared<Matrix>(identity(3));
                Z choose,term;
                bool have_choose=false;
                for(std::size_t i=0;i<3;++i)for(std::size_t j=0;j<3;++j)if(i!=j){
                    auto& value=result->a[3*i+j];
                    numeric_limit::multiply(value.v,c.matrix.a[3*i+j].v,t);
                    const auto k=3-i-j;
                    const auto& left=c.matrix.a[3*i+k];
                    const auto& right=c.matrix.a[3*k+j];
                    if(zero(left)||zero(right))continue;
                    if(!have_choose){
                        numeric_limit::binomial(choose.v,t,2);
                        have_choose=true;
                    }
                    numeric_limit::multiply(term.v,left.v,right.v);
                    limited_product(value,term,choose);
                }
                return cache_power(c,std::move(key),std::move(result));
            }
            if(c.small_kind==0&&mpz_cmp_ui(t,64)>=0){c.small_kind=(mpz_cmp_ui(c.matrix.a[0].v,2)>=0&&!mpz_cmp(c.matrix.a[0].v,c.matrix.a[4].v)&&!mpz_cmp(c.matrix.a[0].v,c.matrix.a[8].v)&&
                !(!zero(c.matrix.a[1])&&!zero(c.matrix.a[3]))&&!(!zero(c.matrix.a[2])&&!zero(c.matrix.a[6]))&&!(!zero(c.matrix.a[5])&&!zero(c.matrix.a[7]))&&
                !(!zero(c.matrix.a[1])&&!zero(c.matrix.a[5])&&!zero(c.matrix.a[6]))&&!(!zero(c.matrix.a[2])&&!zero(c.matrix.a[7])&&!zero(c.matrix.a[3])))?6:7;}
            std::shared_ptr<const Matrix> numerical;
            try{
                Cubic answer;mpz_set_ui(answer[0].v,1);
                if(c.small_kind==3){mpz_sub_ui(answer[2].v,t,1);mpz_mul(answer[2].v,answer[2].v,t);mpz_fdiv_q_2exp(answer[2].v,answer[2].v,1);mpz_mul_ui(answer[1].v,answer[2].v,2);mpz_sub(answer[1].v,t,answer[1].v);mpz_sub(answer[0].v,answer[2].v,t);mpz_add_ui(answer[0].v,answer[0].v,1);}
                else if(c.small_kind==6){const auto& root=c.matrix.a[0];
                    auto& owner=mpz_popcount(root.v)==1?c:legacy_owner(c,t);
                    auto& ladder=owner.cubic_coefficients;
                    const LadderGrowth<Cubic> growth(*this,owner,ladder,ConsoleCache::matrix_legacy);
                    answer=jordan3_power::coefficients(root,t,ladder,[](const Z& b,mpz_srcptr exponent){return scalar_power(b,exponent);});}
                else {Z root,divisor,expected;mpz_sub_ui(root.v,c.trace.v,1);mpz_neg(expected.v,root.v);bool fibonacci=!mpz_cmp(expected.v,c.determinant.v);if(fibonacci){mpz_sub_ui(expected.v,root.v,1);fibonacci=!mpz_cmp(expected.v,c.second.v);if(fibonacci)fibonacci_power::denominator(divisor,root);}
                    auto& owner=legacy_owner(c,t);auto& cubic=owner.cubic_coefficients;
                    const LadderGrowth<Cubic> growth(*this,owner,cubic,ConsoleCache::matrix_legacy);
                    bool assigned=false;const auto bits=mpz_sizeinbase(t,2);for(std::size_t bit=0;bit<bits;++bit){while(cubic.size()<=bit)cubic.push_back(fibonacci?fibonacci_power::square(cubic.back(),root,divisor,bit==1):cubic_square(cubic.back(),c.trace,c.second,c.determinant));if(tstbit(t,bit)){if(!assigned){answer=cubic[bit];assigned=true;}else answer=fibonacci?fibonacci_power::product(answer,cubic[bit],root,divisor):cubic_product(answer,cubic[bit],c.trace,c.second,c.determinant);}}}
                numerical=cubic_power_matrix(c,answer);
            }catch(const numeric_limit::Exceeded&){
                numerical=std::make_shared<Matrix>(small_power::bounded_power(c.matrix,t));
            }
            return cache_power(c,std::move(key),std::move(numerical));
        }
        if(c.matrix.n<=2){
            auto result=std::make_shared<Matrix>(blank(c.matrix.n));
            if(c.matrix.n==1)result->a[0]=scalar_power(c.matrix.a[0],t);
            else if(c.matrix.n==2){
                if(!mpz_sgn(t))*result=identity(2);
                else if(c.small_kind==4){mpz_set_ui(result->a[0].v,1);mpz_set_ui(result->a[3].v,1);numeric_limit::multiply(result->a[1].v,c.matrix.a[1].v,t);numeric_limit::multiply(result->a[2].v,c.matrix.a[2].v,t);}
                else if(zero(c.trace)){Z gain,half;mpz_neg(gain.v,c.determinant.v);mpz_fdiv_q_2exp(half.v,t,1);auto factor=scalar_power(gain,half.v);if(mpz_odd_p(t)){numeric_limit::multiply(result->a[1].v,factor.v,c.matrix.a[1].v);numeric_limit::multiply(result->a[2].v,factor.v,c.matrix.a[2].v);}else{result->a[0]=factor;result->a[3]=factor;}}
                else if(zero(c.matrix.a[1])&&zero(c.matrix.a[2])){result->a[0]=scalar_power(c.matrix.a[0],t);result->a[3]=scalar_power(c.matrix.a[3],t);}
                else if(mpz_cmp(c.matrix.a[0].v,c.matrix.a[3].v)==0&&(zero(c.matrix.a[1])||zero(c.matrix.a[2]))){Z exponent=copy(t);mpz_sub_ui(exponent.v,exponent.v,1);auto factor=scalar_power(c.matrix.a[0],exponent.v);numeric_limit::multiply(result->a[0].v,factor.v,c.matrix.a[0].v);result->a[3]=result->a[0];numeric_limit::multiply(factor.v,factor.v,t);numeric_limit::multiply(result->a[1].v,factor.v,c.matrix.a[1].v);numeric_limit::multiply(result->a[2].v,factor.v,c.matrix.a[2].v);}
                else if(zero(c.determinant)){Z remaining=copy(t);mpz_sub_ui(remaining.v,remaining.v,1);auto factor=scalar_power(c.trace,remaining.v);for(std::size_t i=0;i<4;++i)numeric_limit::multiply(result->a[i].v,c.matrix.a[i].v,factor.v);}
                else{
                    try{
                        auto& owner=legacy_owner(c,t);auto& pair_ladder=owner.coefficients;
                        const LadderGrowth<Pair> growth(*this,owner,pair_ladder,ConsoleCache::matrix_legacy);
                        Pair answer;const bool fibonacci=one(c.trace)&&mpz_cmp_si(c.determinant.v,-1)==0;bool assigned=false;const auto bits=mpz_sizeinbase(t,2);for(std::size_t bit=0;bit<bits;++bit){while(pair_ladder.size()<=bit){if(fibonacci){auto pair=fibonacci_power::square(pair_ladder.back().second,pair_ladder.back().first,bit==1);pair_ladder.emplace_back(std::move(pair.second),std::move(pair.first));}else pair_ladder.push_back(pair_square(pair_ladder.back(),c.trace,c.determinant));}if(tstbit(t,bit)){if(!assigned){answer=pair_ladder[bit];assigned=true;}else if(fibonacci){auto pair=fibonacci_power::product(answer.second,answer.first,pair_ladder[bit].second,pair_ladder[bit].first);answer.first=std::move(pair.second);answer.second=std::move(pair.first);}else answer=pair_product(answer,pair_ladder[bit],c.trace,c.determinant);}}
                        for(std::size_t i=0;i<4;++i){
                            // The diagonal has a signed correction. The
                            // bounded nonnegative fallback handles cancellation.
                            numeric_limit::multiply(result->a[i].v,answer.first.v,c.matrix.a[i].v);
                            if(i%3==0)numeric_limit::add(result->a[i].v,result->a[i].v,answer.second.v);
                        }
                    }catch(const numeric_limit::Exceeded&){
                        *result=small_power::bounded_power(c.matrix,t);
                    }
                }
            }
            return cache_power(c,std::move(key),std::move(result));
        }
        if(c.matrix.n>=4&&mpz_cmp_ui(t,64)>=0){
            bool diagonal=true;for(std::size_t i=0;i<c.matrix.n;++i)if(mpz_popcount(c.rows[i].v)>(tstbit(c.rows[i].v,i)?1u:0u)){diagonal=false;break;}
            if(diagonal){auto result=std::make_shared<Matrix>(blank(c.matrix.n));for(std::size_t i=0;i<c.matrix.n;++i)result->a[i*c.matrix.n+i]=scalar_power(c.matrix.a[i*c.matrix.n+i],t);return cache_power(c,std::move(key),std::move(result));}
        }
        if(c.matrix.n>=4&&c.matrix.n<=16&&mpz_cmp_ui(t,64)>=0){
            auto destinations=column_destinations(c);
            if(destinations.size()==c.matrix.n){
                auto result=std::make_shared<Matrix>(blank(c.matrix.n));
                for(std::size_t column=0;column<c.matrix.n;++column){std::vector<std::size_t> path,positions(c.matrix.n,pending);auto current=column;
                    while(current!=pending&&positions[current]==pending){positions[current]=path.size();path.push_back(current);current=destinations[current];}
                    if(compare_size(t,path.size())<0)current=path[size_value(copy(t))];
                    else if(current!=pending){auto start=positions[current],period=path.size()-start;auto phase=(size_remainder(t,period)+period-start%period)%period;current=path[start+phase];}
                    if(current!=pending)mpz_set_ui(result->a[current*c.matrix.n+column].v,1);
                }
                return cache_power(c,std::move(key),std::move(result));
            }
            Matrix weighted;
            if(small_power::weighted_functional_power(c.matrix,t,scalar_power,weighted)){
                auto result=std::make_shared<Matrix>(std::move(weighted));return cache_power(c,std::move(key),std::move(result));
            }
        }
        if(c.matrix.n>=12&&c.matrix.n<=64&&mpz_sizeinbase(t,2)>64)
            if(auto result=binomial_power(c,t))
                return cache_power(c,std::move(key),std::make_shared<Matrix>(std::move(*result)));
        bool compact_small=c.matrix.n>=4&&c.matrix.n<=6&&mpz_cmp_ui(t,64)>=0;
        if(compact_small&&mpz_cmp_ui(t,1024)<0){std::size_t maximum_bits=0;for(const auto& value:c.matrix.a)maximum_bits=std::max(maximum_bits,mpz_sizeinbase(value.v,2));compact_small=maximum_bits>8;}
        compact_small=compact_small||small_power::selected_wide(c.matrix,t);
        if(compact_small){
            Matrix computed;
            try{
                auto a2=square(c);
                if(identical(*a2,c.matrix)){c.fixed=true;return c.squares[0];}
                if(identical(*a2,*unit_matrix(c.matrix.n)))return mpz_odd_p(t)?c.squares[0]:unit_matrix(c.matrix.n);
                bool empty=true;for(const auto& value:a2->a)if(!zero(value)){empty=false;break;}
                if(empty){c.zero_power=a2;c.zero_after=2;return a2;}
                auto found_plan=small_powers.find(c.id);
                if(found_plan==small_powers.end()){
                    auto prepared=std::make_unique<SmallPower>();auto extend=[&](std::size_t count){while(prepared->basis.size()<count){const auto j=prepared->basis.size();prepared->basis.push_back(j?power(c,size_number(j).v):unit_matrix(c.matrix.n));}};
                    if(c.matrix.n<=6){extend(c.matrix.n);prepared->modulus=small_power::modulus(c.matrix,prepared->basis);}else prepared->modulus=small_power::prepare_wide(c.matrix,prepared->basis,extend);
                    if(prepared->modulus.size()>1)prepared->ladder.push_back(small_power::detail::unit(prepared->modulus.size(),1));
                    found_plan=small_powers.emplace(c.id,std::move(prepared)).first;
                    auto& plan=*found_plan->second;
                    console_matrix_changed(c,ConsoleCache::matrix_small);
                    try{share_small_power(plan);}
                    catch(...){
                        if(console){
                            console->memory_changed();console->require_snapshot();
#ifdef D0_SQLITE
                            console->small_representatives.reset();
#endif
                        }
                        throw;
                    }
                    if(console){
                        auto bytes=sizeof(SmallPower)+console_entry(small_powers)+console_integers(plan.modulus)+
                            console_vector(plan.basis)+console_vector(plan.ladder);
                        for(const auto& row:plan.ladder)bytes+=console_ladder_row(row);
                        console->increase(bytes);
                    }
#ifdef D0_SQLITE
                    console_index_small(c,plan);
#endif
                }
                auto& plan=*found_plan->second;
                if(!small_power::geometric_power(plan.modulus,plan.basis,t,computed)){
                    auto& ladder=plan.scalar_ladder();
                    const LadderGrowth<Vector> growth(*this,c,ladder,ConsoleCache::matrix_small);
                    auto factors=small_power::coefficients(plan.modulus,ladder,t);
                    computed=small_power::materialize(factors,plan.basis);
                }
            }catch(const numeric_limit::Exceeded&){
                // Signed polynomial coefficients and discarded basis terms
                // can be wider than the requested nonnegative power.
                computed=small_power::bounded_power(c.matrix,t);
            }
            return cache_power(c,std::move(key),std::make_shared<Matrix>(std::move(computed)));
        }
        std::shared_ptr<Matrix> r;
        const auto bits=mpz_sizeinbase(t,2);
        std::size_t new_cells=numeric_limit::matrix_cells;
        std::size_t new_bits=numeric_limit::aggregate_bits;
        for(std::size_t bit=0;bit<bits;++bit){
            while(c.squares.size()<=bit && !c.stable){
                if(numeric_limit::bits){
                    if(c.matrix.a.size()>new_cells)numeric_limit::exceeded();
                    new_cells-=c.matrix.a.size();
                }
                auto sq=std::make_shared<Matrix>(multiply(*c.squares.back(),*c.squares.back()));
                if(numeric_limit::bits)for(const auto& value:sq->a){
                    const auto used=mpz_sizeinbase(value.v,2);
                    if(used>new_bits)numeric_limit::exceeded();
                    new_bits-=used;
                }
                ++counters.matrix_products;
                const auto stable=identical(*sq,*c.squares.back());
                const auto before=console_vector(c.squares);
                c.squares.push_back(std::move(sq));
                c.stable=stable;
                if(stable&&c.squares.size()==2)c.fixed=true;
                if(console){
                    console->increase(console_vector(c.squares)-before+console_matrix(*c.squares.back()));
                    console_matrix_changed(c,ConsoleCache::matrix_squares);
                }
            }
            if(c.stable&&bit>=c.squares.size()-1){auto& p=c.squares.back();if(!r)r=p;else{r=std::make_shared<Matrix>(multiply(*r,*p));++counters.matrix_products;}break;}
            if(tstbit(t,bit)){auto& p=c.squares[std::min(bit,c.squares.size()-1)];if(!r)r=p;else{r=std::make_shared<Matrix>(multiply(*r,*p));++counters.matrix_products;}}
        }
        if(!r)r=std::make_shared<Matrix>(identity(c.matrix.n));
        return cache_power(c,std::move(key),std::move(r));
    }
    template<class Value,class Equal>
    static std::size_t guard_intern(std::vector<Value>& values,
            std::unordered_multimap<std::size_t,std::size_t>& ids,
            std::size_t hash,Value value,Equal equal){
        const auto candidates=ids.equal_range(hash);
        for(auto at=candidates.first;at!=candidates.second;++at)
            if(equal(value,values[at->second]))return at->second;
        const auto id=values.size();
        const auto entry=ids.emplace(hash,id);
        try{values.push_back(std::move(value));}
        catch(...){ids.erase(entry);throw;}
        return id;
    }
    static std::size_t guard_rows(GuardFlow& g,SparseRows rows){
        const auto hash=guard_rows_hash(rows);
        return guard_intern(g.rows,g.row_ids,hash,std::move(rows),same_guard_rows);
    }
    static std::size_t guard_facts(GuardFlow& g,Facts facts){
        if(!normalize(facts))throw std::invalid_argument("contradictory symbolic facts");
        const auto hash=facts_hash(facts);
        return guard_intern(g.facts,g.fact_ids,hash,std::move(facts),same_facts);
    }
    static std::size_t guard_state_id(GuardFlow& g,GuardStateKey key){
        const auto hash=GuardStateHash{}(key);
        GuardState state;
        static_cast<GuardStateKey&>(state)=key;
        return guard_intern(g.states,g.state_ids,hash,std::move(state),
            [](const GuardStateKey& left,const GuardStateKey& right){return left==right;});
    }
    static SparseRows guard_move(const SparseRows& rows,const pid_row& ins){SparseRows out=rows;const auto source=static_cast<std::size_t>(ins.variable[0][0]);const auto& amount=*rows[source];
        for(unsigned k=0;k<ins.size[2];++k){auto target=static_cast<std::size_t>(ins.variable[2][k]);const auto& prior=*rows[target];auto next=std::make_shared<SparseRow>();std::size_t i=0,j=0;
            while(i<prior.size()||j<amount.size()){if(j==amount.size()||(i<prior.size()&&prior[i].first<amount[j].first))next->push_back(prior[i++]);else if(i==prior.size()||amount[j].first<prior[i].first)next->push_back(amount[j++]);else{Z value;mpz_add(value.v,prior[i].second.v,amount[j].second.v);next->emplace_back(prior[i++].first,std::move(value));++j;}}out[target]=std::move(next);}
        out[source]=std::make_shared<const SparseRow>();return out;
    }
    static int guard_status(const GuardFlow& g,std::size_t pc,const SparseRows& rows,const Facts& facts){const auto& ins=g.program[pc];if(ins.size[1]==0)return 1;Vector tests;bool known=true;
        for(unsigned i=0;i<ins.size[1];++i){auto s=row_support(*rows[ins.variable[1][i]]);auto status=fact_status(facts,s);if(status==0)return 0;if(status<0)known=false;tests.push_back(without(s,facts.zeros));}
        if(known)return 1;return facts_false(facts,std::move(tests))?0:-1;
    }
    std::size_t guard_state(GuardFlow& g,std::size_t pc,std::size_t rid,std::size_t fid){const GuardStateKey initial{pc,rid,fid};auto alias=g.aliases.find(initial);if(alias!=g.aliases.end())return alias->second;++counters.symbolic_advances;auto rows=g.rows[rid];const auto& facts=g.facts[fid];
        if(!zero(facts.zeros))for(auto& row:rows){bool changed=false;for(const auto& p:*row)if(tstbit(facts.zeros.v,p.first)){changed=true;break;}if(changed){auto clean=std::make_shared<SparseRow>();for(const auto& p:*row)if(!tstbit(facts.zeros.v,p.first))clean->push_back(p);row=std::move(clean);}}
        while(pc<g.program.size()){const auto& ins=g.program[pc];if(rows[ins.variable[0][0]]->empty()){++pc;continue;}auto status=guard_status(g,pc,rows,facts);if(status<0)break;if(status)rows=guard_move(rows,ins);++pc;}
        rid=guard_rows(g,std::move(rows));
        const auto id=guard_state_id(g,{pc,rid,fid});
        g.aliases.emplace(initial,id);
        return id;
    }
    std::size_t guard_leaf(GuardFlow& g,mpz_srcptr mask){
        std::string key;
        const auto& lookup=g.width>64?mask_lookup_key(mask,key):(key=mask_key(mask));
        const auto old=g.resolved.find(lookup);
        if(old!=g.resolved.end())return old->second;
        if(&lookup!=&key)key=lookup;
        console_guard_changed(g);
        if(g.root==pending){
            SparseRows rows;rows.reserve(g.width);
            for(std::size_t i=0;i<g.width;++i){
                auto row=std::make_shared<SparseRow>();
                row->emplace_back(i,Z(1ul));rows.push_back(std::move(row));
            }
            g.root=guard_state(g,0,guard_rows(g,std::move(rows)),guard_facts(g,Facts{}));
        }

        auto at=g.root;
        while(g.states[at].pc<g.program.size()){
            const auto& state=g.states[at];
            const auto pc=state.pc;
            const auto& ins=g.program[pc];
            const auto& current=g.rows[state.rows];
            bool outcome=true;
            for(unsigned k=0;k<ins.size[1];++k){
                if(!row_positive(*current[ins.variable[1][k]],mask)){outcome=false;break;}
            }
            const auto branch=outcome?1u:0u;
            if(state.children[branch]!=pending){at=state.children[branch];continue;}

            auto facts=g.facts[state.facts];
            auto rows=current;
            auto first=row_support(*rows[ins.variable[1][0]]);
            if(outcome){
                facts.positive.push_back(std::move(first));
                if(ins.size[1]==2)facts.positive.push_back(row_support(*rows[ins.variable[1][1]]));
                rows=guard_move(rows,ins);
            }else if(ins.size[1]==1)mpz_ior(facts.zeros.v,facts.zeros.v,first.v);
            else facts.negative.emplace_back(std::move(first),row_support(*rows[ins.variable[1][1]]));
            const auto facts_id=guard_facts(g,std::move(facts));
            const auto child=guard_state(g,pc+1,guard_rows(g,std::move(rows)),facts_id);
            g.states[at].children[branch]=child;
            at=child;
        }
        g.resolved.emplace(std::move(key),at);return at;
    }
    std::size_t numeric_guard_leaf(GuardFlow& guard,std::uint64_t full){
        auto& choice=guard.numeric_choice;
        if(choice.last_leaf==pending){
            std::uint64_t live=0;
            // Only a demanded output or an instruction guard can read the
            // entry state. An unconditional move kills its source.
            for(auto it=guard.program.rbegin();it!=guard.program.rend();++it){
                const auto& row=*it;
                const auto source=std::uint64_t{1}<<row.variable[0][0];
                if(!row.size[1])live&=~source;
                for(unsigned k=0;k<row.size[2];++k)
                    if(live&(std::uint64_t{1}<<row.variable[2][k]))live|=source;
                for(unsigned k=0;k<row.size[1];++k)
                    live|=std::uint64_t{1}<<row.variable[1][k];
            }
            choice.dependencies=live;
        }
        const auto selected=full&choice.dependencies;
        if(choice.last_leaf!=pending&&choice.last_mask==selected)return choice.last_leaf;
        auto cached=guard.resolved.find(small_mask_key(selected));
        if(cached==guard.resolved.end()&&selected!=full)
            cached=guard.resolved.find(small_mask_key(full));
        std::size_t leaf;
        if(cached!=guard.resolved.end())leaf=cached->second;
        else{
            Z projected;
            if(selected)set64(projected,selected);
            leaf=guard_leaf(guard,projected.v);
        }
        choice.last_mask=selected;choice.last_leaf=leaf;
        return leaf;
    }
    const std::shared_ptr<Core>& guard_matrix(GuardFlow& g,std::size_t id){auto& s=g.states[id];if(!s.matrix){console_guard_changed(g);Matrix m=blank(g.width);for(std::size_t i=0;i<g.width;++i)for(const auto& p:*g.rows[s.rows][i])m.a[i*g.width+p.first]=p.second;s.matrix=intern(std::move(m));}return s.matrix;}
    const std::shared_ptr<Core>& guard_matrix(GuardFlow& g,mpz_srcptr mask,std::size_t id=pending){
        return guard_matrix(g,id==pending?guard_leaf(g,mask):id);
    }
    static std::uint16_t guard_row_bound(const SparseRows& rows){
        constexpr auto cap=std::numeric_limits<std::uint16_t>::max();
        std::uint64_t bound=0;
        for(const auto& row:rows){
            std::uint64_t total=0;
            for(const auto& term:*row){
                if(mpz_size(term.second.v)>1)return 0;
                const auto coefficient=get64(term.second);
                if(coefficient>=cap-total)return 0;
                total+=coefficient;
            }
            bound=std::max(bound,total);
        }
        // The original loop already handles empty rows and unit gathers.
        return bound>1?static_cast<std::uint16_t>(bound):0;
    }
    template<class Inputs,class Outputs>
    static void write_guard_rows(GuardState& state,const SparseRows& rows,
            std::size_t width,const Inputs& values,const Outputs& output){
        if constexpr(GMP_NUMB_BITS==64){
            if(width<=64&&state.row_bound){
                std::array<std::uint64_t,64> input;
                std::uint64_t maximum=0;
                std::size_t i=0;
                for(;i<width;++i){
                    const auto& value=values(i);
                    if(mpz_size(value.v)>1)break;
                    input[i]=get64(value);
                    maximum=std::max(maximum,input[i]);
                }
                if(i==width){
                    if(state.row_bound==std::numeric_limits<std::uint16_t>::max())
                        state.row_bound=guard_row_bound(rows);
                    if(state.row_bound&&maximum<=std::numeric_limits<std::uint64_t>::max()/state.row_bound){
                        for(std::size_t j=0;j<rows.size();++j){
                            auto* result=output(j);
                            if(!result)continue;
                            std::uint64_t total=0;
                            for(const auto& term:*rows[j])total+=get64(term.second)*input[term.first];
                            set64(*result,total);
                        }
                        return;
                    }
                }
            }
        }
        for(std::size_t i=0;i<rows.size();++i){
            auto* result=output(i);
            if(!result)continue;
            const auto& row=*rows[i];
            if(row.size()==1&&one(row.front().second)){
                mpz_set(result->v,values(row.front().first).v);
                continue;
            }
            for(const auto& term:row)add_product(*result,term.second,values(term.first));
        }
    }
#if defined(_MSC_VER)
    __declspec(noinline)
#elif defined(__GNUC__)
    __attribute__((noinline))
#endif
    Vector apply_guard_leaf(GuardFlow& guard,std::size_t id,const Vector& values){
        auto& state=guard.states[id];
        if(state.matrix||guard.width<4)return mv(guard_matrix(guard,id)->matrix,values);
        Vector result(guard.width);
        write_guard_rows(state,guard.rows[state.rows],guard.width,
            [&](auto i)->const Z&{return values[i];},
            [&](auto i){return &result[i];});
        return result;
    }
    Z successor(Support& s,mpz_srcptr mask,GuardFlow* guard=nullptr){
        ++counters.successor_computations;
        Z out;
        if(guard){
            const auto id=guard_leaf(*guard,mask);
            const auto& rows=guard->rows[guard->states[id].rows];
            for(std::size_t i=0;i<s.n;++i)if(row_positive(*rows[i],mask))setbit(out.v,i);
            return out;
        }
        if constexpr(GMP_NUMB_BITS==64){
            if(s.n<=64){
                const auto input=mpz_getlimbn(mask,0);
                std::uint64_t following=0;
                for(std::size_t i=0;i<s.n;++i){
                    if(mpz_getlimbn(s.rows[i].v,0)&input)following|=std::uint64_t{1}<<i;
                }
                set64(out,following);
                return out;
            }
        }
        Z overlap;
        for(std::size_t i=0;i<s.n;++i){
            mpz_and(overlap.v,s.rows[i].v,mask);
            if(!zero(overlap))setbit(out.v,i);
        }
        return out;
    }
#ifdef D0_SQLITE
    void validate_graph(Support& support,GuardFlow* guard=nullptr){
        for(const auto& pair:support.nodes){const auto& node=pair.second;
            if(guard&&guard->resolved.find(pair.first)==guard->resolved.end())throw std::invalid_argument("guard graph node has no selected leaf");
            auto mask=mask_value(pair.first);auto actual=successor(support,mask.v,guard);if(mpz_cmp(actual.v,node.successor.v))throw std::invalid_argument("cached successor disagrees with support");
            auto next=support.nodes.find(mask_key(node.successor.v));if(next==support.nodes.end())throw std::invalid_argument("incomplete cached trajectory");
            if(node.distance){if(next->second.distance+1!=node.distance||next->second.cycle!=node.cycle||next->second.phase!=node.phase)throw std::invalid_argument("inconsistent cached prefix");}
            else if(mpz_cmp(mask.v,node.cycle->states[node.phase].v)||mpz_cmp(node.successor.v,node.cycle->states[(node.phase+1)%node.cycle->states.size()].v))throw std::invalid_argument("inconsistent cached cycle");
        }
        constexpr auto never=std::numeric_limits<std::size_t>::max();
        for(const auto& variable:support.zero_times){const auto v=variable.first;const auto& cache=variable.second;if(v>=support.n)throw std::invalid_argument("cached stop variable outside support");
            for(const auto& item:cache){const auto byte=v>>3;const bool positive=byte<item.first.size()&&(static_cast<unsigned char>(item.first[byte])&(1u<<(v&7)));
                if(!positive){if(item.second)throw std::invalid_argument("initial zero has a nonzero cached date");continue;}
                if(item.second==never&&universal_never(support,guard,v))continue;
                auto node=support.nodes.find(item.first);if(node==support.nodes.end())throw std::invalid_argument("cached first zero lacks a trajectory");std::size_t expected=1;
                if(tstbit(node->second.successor.v,v)){auto next=cache.find(mask_key(node->second.successor.v));if(next==cache.end())throw std::invalid_argument("cached first zero lacks its positive suffix");
                    if(next->second==never)expected=never;else{if(next->second>=never-1)throw std::invalid_argument("cached first zero date overflows");expected=next->second+1;}}
                if(item.second!=expected)throw std::invalid_argument("cached first zero disagrees with successor");
            }
        }
    }
#endif
    Node& populate(Support& s,const Z& start,GuardFlow* guard=nullptr){
        auto key=mask_key(start.v);
        const auto found=s.nodes.find(key);
        if(found!=s.nodes.end())return found->second;
        if(guard)console_guard_changed(*guard);

        // The graph owns the masks while the orbit is being constructed.
        // Until a cycle is known, distance records an index into this path.
        using Entry=decltype(s.nodes)::value_type;
        std::vector<Entry*> path;
        auto* current=&*s.nodes.try_emplace(std::move(key)).first;
        Entry* unrecorded=current;
        std::size_t cycle_bytes=0;
        try{
            mpz_srcptr mask=start.v;
            while(unrecorded){
                path.push_back(current);
                unrecorded=nullptr;
                current->second.distance=path.size()-1;
                current->second.successor=successor(s,mask,guard);
                mask=current->second.successor.v;
                const auto [next,inserted]=s.nodes.try_emplace(mask_key(mask));
                current=&*next;
                if(inserted)unrecorded=current;
            }

            std::size_t prefix=path.size();
            if(!current->second.cycle){
                prefix=current->second.distance;
                const auto period=path.size()-prefix;
                auto cycle=std::make_shared<Cycle>();
                cycle->states.reserve(period);
                auto state=[&](std::size_t i)->const Z&{
                    return i?path[i-1]->second.successor:start;
                };
                auto least=prefix;
                for(std::size_t i=prefix+1;i<path.size();++i){
                    if(mpz_cmp(state(i).v,state(least).v)<0)least=i;
                }
                for(std::size_t i=least;i<path.size();++i)cycle->states.push_back(state(i));
                for(std::size_t i=prefix;i<least;++i)cycle->states.push_back(state(i));
                if(console&&!guard)cycle_bytes=sizeof(Cycle)+console_integers(cycle->states);
                for(std::size_t i=prefix;i<path.size();++i){
                    auto& node=path[i]->second;
                    node.distance=0;
                    node.phase=i>=least?i-least:period-(least-i);
                    node.cycle=cycle;
                }
            }
            const auto* tail=&current->second;
            while(prefix){
                auto& node=path[--prefix]->second;
                node.distance=tail->distance+1;
                node.phase=tail->phase;
                node.cycle=tail->cycle;
                tail=&node;
            }
        }catch(...){
            if(unrecorded)s.nodes.erase(unrecorded->first);
            for(auto* entry:path)s.nodes.erase(entry->first);
            throw;
        }
        if(console&&!guard){
            auto bytes=cycle_bytes;
            for(const auto* entry:path)bytes+=console_entry(s.nodes)+entry->first.size()+console_integer(entry->second.successor);
            console->increase(bytes);
            console->record([&]{
                console->nodes.reserve(console->nodes.size()+path.size());
                for(const auto* entry:path)console->nodes.emplace_back(&s,entry);
            });
        }
        return path.front()->second;
    }
    std::shared_ptr<Core> guard_suffix_product(GuardFlow& g,const Z& start,std::size_t count){auto current=start;std::vector<std::pair<Z,std::size_t>> path;std::shared_ptr<Core> result;
        auto remaining=count;while(remaining){auto found=g.products.find({mask_key(current.v),index_mask_key(remaining)});if(found!=g.products.end()){result=found->second;break;}path.emplace_back(current,remaining);current=g.graph.nodes.at(mask_key(current.v)).successor;--remaining;}
        if(!result)result=intern(identity(g.width));for(std::size_t i=path.size();i>0;--i){auto leaf=guard_matrix(g,path[i-1].first.v);result=path[i-1].second==1?leaf:product(result,leaf);g.products.emplace(std::make_pair(mask_key(path[i-1].first.v),index_mask_key(path[i-1].second)),result);console_guard_changed(g);}return result;
    }

    std::shared_ptr<Core> guard_cycle_product(GuardFlow& g,const Vector& states,std::size_t phase,std::size_t count){
        const auto& start=states[phase];
        auto key=std::make_pair(mask_key(start.v),index_mask_key(count));
        if(const auto hit=g.products.find(key);hit!=g.products.end())return hit->second;
        if(count==1)return guard_matrix(g,start.v);
        const auto period=states.size();
        auto left=period-phase;
        if(count<=left){
            // The largest aligned boundary strictly inside the span.
            std::size_t edge=1;
            for(auto differing=phase^(phase+count-1);differing>1;differing>>=1)edge<<=1;
            left=edge-(phase&(edge-1));
        }
        auto first=guard_cycle_product(g,states,phase,left);
        auto last=guard_cycle_product(g,states,(phase+left)%period,count-left);
        auto result=product(last,first);
        g.products.emplace(std::move(key),result);
        console_guard_changed(g);
        return result;
    }

    std::shared_ptr<Core> guard_product(GuardFlow& g,const Z& start,std::size_t count){
        const auto key=std::make_pair(mask_key(start.v),index_mask_key(count));
        if(const auto hit=g.products.find(key);hit!=g.products.end())return hit->second;
        if(count>=16){
            const auto& node=g.graph.nodes.at(key.first);
            const auto& states=node.cycle->states;
            if(!node.distance&&states.size()>=64&&count<=states.size()){
                try{return guard_cycle_product(g,states,node.phase,count);}
                catch(const numeric_limit::Exceeded&){
                    // The old suffix order can eliminate a large intermediate.
                }
            }
        }
        return guard_suffix_product(g,start,count);
    }
    GuardPathCache::Route& guard_route_slot(const GuardFlow& guard,std::uint64_t support){
        std::size_t index=reinterpret_cast<std::uintptr_t>(&guard)>>4;
        mix_hash(index,static_cast<std::size_t>(support^(support>>32)^(support>>16)^(support>>8)));
        return guard_paths->routes[index%guard_paths->routes.size()];
    }
    GuardPathCache::Route* known_guard_route(const GuardFlow& guard,std::uint64_t support){
        if(!guard_paths)return nullptr;
        auto& route=guard_route_slot(guard,support);
        return route.guard==&guard&&route.support==support?&route:nullptr;
    }
    GuardPathCache::Route& remember_guard_route(const GuardFlow& guard,std::uint64_t support,const Node& node){
        if(!guard_paths){
            guard_paths=std::make_unique<GuardPathCache>();
            if(console)console->increase(sizeof(GuardPathCache));
        }
        // populate publishes a complete node. Inserting other masks does
        // not invalidate it, and the Engine owns all referenced cores.
        auto& route=guard_route_slot(guard,support);
        route={&guard,support,&node};
        return route;
    }
    Core& guard_remainder(GuardFlow& guard,const SupportCycle& cycle,std::size_t wanted,bool resident){
        if(!resident)return *guard_product(guard,cycle.states[0],wanted);
        std::size_t index=reinterpret_cast<std::uintptr_t>(&cycle)>>4;
        mix_hash(index,wanted);
        auto& slot=guard_paths->remainders[index%guard_paths->remainders.size()];
        if(slot.cycle!=&cycle||slot.steps!=wanted)
            slot={&cycle,wanted,guard_product(guard,cycle.states[0],wanted).get()};
        return *slot.matrix;
    }

    template<class Start>
    Vector apply_guard_route(GuardFlow& guard,const Node& node,Start start,const Vector& values,
                             mpz_srcptr steps,GuardPathCache::Route* route){
        const auto segment=[&](Core** saved,auto entry,std::size_t count)->Core&{
            if(saved&&*saved)return **saved;
            auto& core=*guard_product(guard,entry(),count);
            if(saved)*saved=&core;
            return core;
        };
        Z remaining;
        auto left=steps;
        Vector result;
        const Vector* state=&values;
        if(node.distance){
            const auto before=compare_size(left,node.distance);
            if(before<0)return mv(guard_product(guard,start(),size_value(copy(left)))->matrix,values);
            result=mv(segment(route?&route->prefix:nullptr,start,node.distance).matrix,values);
            if(!before)return result;
            state=&result;
            subtract_size(remaining.v,left,node.distance);
            left=remaining.v;
        }
        const auto& orbit=*node.cycle;
        const auto& cycle=orbit.states;
        const auto origin=[&]()->const Z&{return cycle[0];};
        const auto period=cycle.size();
        if(node.phase){
            const auto suffix=period-node.phase;
            const auto phase_start=[&]()->const Z&{return cycle[node.phase];};
            const auto before=compare_size(left,suffix);
            if(before<0)return mv(guard_product(guard,phase_start(),size_value(copy(left)))->matrix,*state);
            result=mv(segment(route?&route->alignment:nullptr,phase_start,suffix).matrix,*state);
            if(!before)return result;
            state=&result;
            subtract_size(remaining.v,left,suffix);
            left=remaining.v;
        }
        if(period==1)
            return checked_state(apply_guard_numeric(segment(route?&route->period:nullptr,origin,1),*state,left));

        Z turns;
        std::size_t tail;
        if(period<=std::numeric_limits<unsigned long>::max()){
            tail=mpz_fdiv_q_ui(turns.v,left,static_cast<unsigned long>(period));
        }else{
            Z remainder;
            mpz_fdiv_qr(turns.v,remainder.v,left,size_number(period).v);
            tail=size_value(remainder);
        }
        if(zero(turns))return mv(guard_remainder(guard,orbit,tail,route!=nullptr).matrix,*state);
        result=apply_guard_numeric(segment(route?&route->period:nullptr,origin,period),*state,turns.v);
        if(tail)result=mv(guard_remainder(guard,orbit,tail,route!=nullptr).matrix,result);
        return checked_state(std::move(result));
    }

    bool guard_invariant(GuardFlow& g,std::size_t id){auto& state=g.states[id];if(state.certificate>=0)return state.certificate!=0;const auto& rows=g.rows[state.rows];const auto& facts=g.facts[state.facts];auto pull=[&](const Z& symbols){Z out;for(std::size_t i=0;i<g.width;++i)if(tstbit(symbols.v,i)){auto s=row_support(*rows[i]);mpz_ior(out.v,out.v,s.v);}return out;};bool closed=fact_status(facts,pull(facts.zeros))==0;
        if(closed)for(const auto& clause:facts.positive)if(fact_status(facts,pull(clause))!=1){closed=false;break;}
        if(closed)for(const auto& pair:facts.negative){auto a=pull(pair.first),b=pull(pair.second);if(fact_status(facts,a)==0||fact_status(facts,b)==0)continue;bool covered=false;for(const auto& p:facts.negative)if((subset(a,p.first)&&subset(b,p.second))||(subset(a,p.second)&&subset(b,p.first))){covered=true;break;}if(!covered){closed=false;break;}}
        state.certificate=closed?1:0;console_guard_changed(g);return closed;
    }
#ifdef D0_SQLITE
    static pid_row read_row_tree(const Tree& tree,std::size_t width,bool call){const auto& roles=fields(tree,3);pid_row row={};std::set<std::size_t> used;for(unsigned role=0;role<3;++role){const auto& vars=fields(roles[role]);auto maximum=call?1u:2u;if(vars.size()>maximum||(role==0&&vars.empty()))throw std::invalid_argument("invalid word instruction");row.size[role]=static_cast<unsigned>(vars.size());for(std::size_t i=0;i<vars.size();++i){auto v=tree_size(vars[i]);if(v>=width||v>std::numeric_limits<unsigned long>::max()||!used.insert(v).second)throw std::invalid_argument("invalid word variable");row.variable[role][i]=static_cast<unsigned long>(v);}}return row;}
    std::shared_ptr<Word> read_word_identity(const Tree& tree,bool calls){
        const auto& top=fields(tree,3);
        if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported word version");
        const auto width=tree_size(top[1]);
        const auto& syntax=fields(top[2]);
        if(!width||syntax.empty())throw std::invalid_argument("empty component word");
        if((width-1)/6>=syntax.size())
            throw InvalidCacheData("component word width exceeds its event operands");
        std::vector<Event> events;
        std::vector<std::size_t> blocked(width,0),local(width,pending),map;
        struct Frame{std::vector<std::size_t> controls;bool nonempty=false;};
        std::vector<Frame> stack;
        bool has_call=false,delta=false,guards=false;
        for(const auto& t:syntax){Event e;if(calls){const auto& p=fields(t,2);auto kind=tree_size(p[0]);if(kind>2)throw std::invalid_argument("invalid word event");e.kind=static_cast<int>(kind);if(e.kind==2){if(p[1].kind||stack.empty()||!stack.back().nonempty)throw std::invalid_argument("invalid word return or empty body");for(auto v:stack.back().controls)--blocked[v];stack.pop_back();events.push_back(e);continue;}e.row=read_row_tree(p[1],width,e.kind==1);}else e.row=read_row_tree(t,width,false);
            for(unsigned role=0;role<3;++role)for(unsigned i=0;i<e.row.size[role];++i)if(blocked[e.row.variable[role][i]])throw std::invalid_argument("call body touches blocked controls");auto canonical=e.row;normalize_row(canonical,local,map);for(unsigned role=0;role<3;++role)for(unsigned i=0;i<e.row.size[role];++i)if(canonical.variable[role][i]!=e.row.variable[role][i])throw std::invalid_argument("noncanonical local word");
            if(!stack.empty())stack.back().nonempty=true;if(e.kind==1){has_call=true;Frame frame;frame.controls.push_back(e.row.variable[0][0]);if(e.row.size[2])frame.controls.push_back(e.row.variable[2][0]);for(auto v:frame.controls)++blocked[v];stack.push_back(std::move(frame));}else{if(e.row.size[0]==2)delta=true;if(e.row.size[1])guards=true;}events.push_back(e);
        }if(!stack.empty()||map.size()!=width||calls!=has_call||(!calls&&!delta&&guards))throw std::invalid_argument("invalid word type/width");for(std::size_t i=0;i<map.size();++i)if(map[i]!=i)throw std::invalid_argument("noncanonical word coordinates");return word_events(width,std::move(events));
    }
    static Tree guard_identity(const GuardFlow& g){std::vector<Tree> program;for(const auto& ins:g.program){std::vector<Tree> roles;for(unsigned role=0;role<3;++role){std::vector<Tree> vars;for(unsigned i=0;i<ins.size[role];++i)vars.emplace_back(static_cast<std::size_t>(ins.variable[role][i]));roles.emplace_back(std::move(vars));}program.emplace_back(std::move(roles));}return tuple({Tree(std::size_t(1)),Tree(g.width),Tree(std::move(program))});}
    static void validate_child(const Word& word,std::size_t call,const Recipe& recipe,
                               const std::vector<std::size_t>& map){
        const auto span=word.call_spans.at(call);
        std::vector<bool> written(word.width,false);
        std::vector<std::size_t> owner(word.width,pending),cursor(recipe.parts.size());
        for(auto at=span.first+1;at+1<span.second;++at){
            const auto e=word.event_at(at);
            if(e.kind!=2)for(unsigned role:{0,2})for(unsigned i=0;i<e.row.size[role];++i)
                written[e.row.variable[role][i]]=true;
        }
        for(std::size_t i=0;i<recipe.parts.size();++i)
            for(auto v:recipe.parts[i].word->owned)owner[map[recipe.parts[i].map[v]]]=i;
        for(auto at=span.first+1;at+1<span.second;){
            const auto begin=at++;
            const auto e=word.event_at(begin);
            if(e.kind==1){
                std::size_t depth=1;
                while(depth){
                    const auto tag=word.event_at(at++).kind;
                    if(tag==1)++depth;
                    else if(tag==2)--depth;
                }
            }
            const auto pi=owner[e.row.variable[0][0]];
            if(pi==pending)throw std::invalid_argument("child atom has no owner");
            const auto& part=recipe.parts[pi];
            const bool calls=part.word->calls!=0;
            const auto count=calls?part.word->event_count():part.word->rows().size();
            for(auto i=begin;i<at;++i){
                const auto expected=word.event_at(i);
                if(expected.kind!=2)for(unsigned role=0;role<3;++role)for(unsigned j=0;j<expected.row.size[role];++j){
                    const auto v=expected.row.variable[role][j];
                    if(written[v]&&owner[v]!=pi)throw std::invalid_argument("child recipe splits a dependent atom");
                }
                const auto pc=cursor[pi]++;
                if(pc>=count)throw std::invalid_argument("child program length disagrees");
                const auto actual=calls?part.word->event_at(pc):Event{0,part.word->rows()[pc]};
                if(actual.kind!=expected.kind)throw std::invalid_argument("child event disagrees");
                if(actual.kind==2)continue;
                for(unsigned role=0;role<3;++role){
                    if(actual.row.size[role]!=expected.row.size[role])throw std::invalid_argument("child role disagrees");
                    std::size_t a[2]={0,0},b[2]={0,0};
                    for(unsigned j=0;j<actual.row.size[role];++j){
                        a[j]=map[part.map[actual.row.variable[role][j]]];
                        b[j]=expected.row.variable[role][j];
                    }
                    if(actual.row.size[role]==2){
                        if(a[0]>a[1])std::swap(a[0],a[1]);
                        if(b[0]>b[1])std::swap(b[0],b[1]);
                    }
                    if(a[0]!=b[0]||a[1]!=b[1])throw std::invalid_argument("child instruction disagrees with body");
                }
            }
        }
        for(std::size_t i=0;i<cursor.size();++i){
            const auto& part=*recipe.parts[i].word;
            if(cursor[i]!=(part.calls?part.event_count():part.rows().size()))
                throw std::invalid_argument("child program length disagrees");
        }
    }
    using GuardIdentity=std::pair<std::size_t,std::vector<pid_row>>;
    static GuardIdentity read_guard_identity(const Tree& tree){
        const auto& record=fields(tree,3);
        if(tree_size(record[0])!=1)throw std::invalid_argument("unsupported guarded program version");
        const auto width=tree_size(record[1]);
        const auto& syntax=fields(record[2]);
        // A guarded D0 row contributes at most five distinct coordinates.
        if(!width||(width-1)/5>=syntax.size())
            throw std::invalid_argument("invalid guarded program width");
        std::unordered_set<std::size_t> mentioned;
        std::vector<pid_row> program;
        program.reserve(syntax.size());
        bool has_guard=false;
        for(const auto& item:syntax){
            const auto row=read_row_tree(item,width,false);
            if(row.size[0]!=1)throw std::invalid_argument("invalid guarded instruction");
            has_guard|=row.size[1]!=0;
            for(unsigned role=0;role<3;++role)
                for(unsigned i=0;i<row.size[role];++i)mentioned.insert(row.variable[role][i]);
            program.push_back(row);
        }
        if(mentioned.size()!=width)throw std::invalid_argument("invalid guarded program width");
        if(!has_guard)throw std::invalid_argument("guarded program has no guard");
        return {width,std::move(program)};
    }
    // Validate symbolic origin without trusting restored states or aliases.
    // Only sparse symbolic rows/Facts are evaluated: no matrices or powers.
    void validate_guard_compiler(GuardFlow& g){
        if(g.root==pending){
            if(!g.rows.empty()||!g.facts.empty()||!g.states.empty()||!g.aliases.empty()||!g.resolved.empty()||!g.graph.nodes.empty()||!g.products.empty())
                throw std::invalid_argument("guarded compiler data without root");
            return; // Initial-zero and structurally monotone answers need no compiler node.
        }
        struct RestoreCounter{std::size_t& value;std::size_t saved;~RestoreCounter(){value=saved;}} restore{counters.symbolic_advances,counters.symbolic_advances};
        GuardFlow check;check.width=g.width;check.program=g.program;
        std::vector<std::size_t> rows,facts;
        rows.reserve(g.rows.size());facts.reserve(g.facts.size());
        for(const auto& r:g.rows)rows.push_back(guard_rows(check,r));
        for(const auto& f:g.facts)facts.push_back(guard_facts(check,f));
        SparseRows identity_rows;identity_rows.reserve(g.width);
        for(std::size_t i=0;i<g.width;++i){auto r=std::make_shared<SparseRow>();r->emplace_back(i,Z(1ul));identity_rows.push_back(std::move(r));}
        auto truth_root=guard_state(check,0,guard_rows(check,std::move(identity_rows)),guard_facts(check,Facts{}));
        std::vector<std::size_t> expected(g.states.size(),pending),queue;
        auto bind=[&](std::size_t actual,std::size_t truth){
            const auto& a=g.states.at(actual);const auto& b=check.states.at(truth);
            if(a.pc!=b.pc||rows.at(a.rows)!=b.rows||facts.at(a.facts)!=b.facts)
                throw std::invalid_argument("guarded state disagrees with symbolic replay");
            if(expected[actual]!=pending){if(expected[actual]!=truth)throw std::invalid_argument("inconsistent guarded replay");return;}
            expected[actual]=truth;queue.push_back(actual);
        };
        bind(g.root,truth_root);
        for(std::size_t at=0;at<queue.size();++at){
            const auto actual=queue[at];const auto parent=g.states[actual];
            for(unsigned branch=0;branch<2;++branch){
                if(parent.children[branch]==pending)continue;
                const auto truth=check.states[expected[actual]];
                if(truth.pc>=check.program.size())throw std::invalid_argument("guarded terminal has children");
                const auto& ins=check.program[truth.pc];auto refined=check.facts[truth.facts];Vector tests;
                for(unsigned k=0;k<ins.size[1];++k)tests.push_back(row_support(*check.rows[truth.rows][ins.variable[1][k]]));
                if(branch){for(const auto& test:tests)refined.positive.push_back(test);}
                else if(tests.size()==1)mpz_ior(refined.zeros.v,refined.zeros.v,tests[0].v);
                else if(tests.size()==2)refined.negative.emplace_back(tests[0],tests[1]);
                else throw std::invalid_argument("guarded branch lacks an unknown guard");
                auto refined_id=guard_facts(check,std::move(refined));auto next_rows=check.rows[truth.rows];
                if(branch)next_rows=guard_move(next_rows,ins);
                auto child=guard_state(check,truth.pc+1,guard_rows(check,std::move(next_rows)),refined_id);
                bind(parent.children[branch],child);
            }
        }
        for(std::size_t i=0;i<g.states.size();++i){
            if(expected[i]==pending)throw std::invalid_argument("unreachable guarded state");
            if(g.states[i].certificate==1&&!guard_invariant(check,expected[i]))
                throw std::invalid_argument("invalid guarded invariant certificate");
        }
        for(const auto& entry:g.aliases){
            const auto [pc,r,f]=entry.first;
            auto truth=guard_state(check,pc,rows.at(r),facts.at(f));
            if(truth!=expected.at(entry.second))throw std::invalid_argument("guarded alias disagrees with symbolic replay");
        }
        for(const auto& selected:g.resolved){
            const auto mask=mask_value(selected.first);auto at=g.root;
            while(g.states.at(at).pc<g.program.size()){
                const auto& s=g.states[at];const auto& ins=g.program[s.pc];bool branch=true;
                for(unsigned k=0;k<ins.size[1];++k){auto support=row_support(*g.rows[s.rows][ins.variable[1][k]]);if(!intersects(support.v,mask.v))branch=false;}
                at=s.children[branch?1:0];if(at==pending)throw std::invalid_argument("guard selection crosses an open branch");
            }
            if(at!=selected.second)throw std::invalid_argument("guard selection disagrees with root traversal");
        }
    }

    void restore_guard(GuardFlow& g,const Tree& snapshot,
            const std::function<std::shared_ptr<Core>(std::size_t)>& matrix,bool intern_rows=false){
        const auto& top=fields(snapshot,11);if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported guarded snapshot version");auto mask_valid=[&](const Z& m){if(!zero(m)&&mpz_sizeinbase(m.v,2)>g.width)throw std::invalid_argument("guarded mask outside width");};std::vector<std::size_t> rid,fid,sid;std::vector<std::shared_ptr<Cycle>> cycles;
        {
            // Share row payloads during this restore only. Sparse coordinates
            // and positive coefficients must match even on a hash collision.
            std::unordered_multimap<std::size_t,std::shared_ptr<const SparseRow>> atoms;
            std::vector<std::pair<std::size_t,const Z*>> terms;
            for(const auto& t:fields(top[2])){
                const auto& rr=fields(t,g.width);
                SparseRows rows;
                rows.reserve(rr.size());
                for(const auto& r:rr){
                    const auto& source=fields(r);
                    terms.clear();
                    std::size_t hash=source.size();
                    for(const auto& term:source){
                        const auto& p=fields(term,2);
                        const auto col=tree_size(p[0]);
                        const auto& coefficient=natural_tree(p[1]);
                        if(col>=g.width||zero(coefficient)||(!terms.empty()&&col<=terms.back().first))
                            throw std::invalid_argument("invalid guarded sparse row");
                        if(intern_rows){
                            mix_hash(hash,col);
                            hash_integer(hash,coefficient);
                        }
                        terms.emplace_back(col,&coefficient);
                    }
                    if(intern_rows){
                        const auto candidates=atoms.equal_range(hash);
                        const auto known=std::find_if(candidates.first,candidates.second,[&](const auto& candidate){
                            const auto& row=*candidate.second;
                            return row.size()==terms.size()&&std::equal(row.begin(),row.end(),terms.begin(),
                                [](const auto& a,const auto& b){
                                    return a.first==b.first&&mpz_cmp(a.second.v,b.second->v)==0;
                                });
                        });
                        if(known!=candidates.second){
                            rows.push_back(known->second);
                            continue;
                        }
                    }
                    auto row=std::make_shared<SparseRow>();
                    row->reserve(terms.size());
                    for(const auto& term:terms)row->emplace_back(term.first,*term.second);
                    if(intern_rows)atoms.emplace(hash,row);
                    rows.push_back(std::move(row));
                }
                rid.push_back(guard_rows(g,std::move(rows)));
            }
        }
        for(const auto& t:fields(top[3])){const auto& p=fields(t,3);Facts f;f.zeros=natural_tree(p[0]);mask_valid(f.zeros);for(const auto& v:fields(p[1])){auto z=natural_tree(v);mask_valid(z);f.positive.push_back(std::move(z));}for(const auto& v:fields(p[2])){const auto& pair=fields(v,2);auto a=natural_tree(pair[0]),b=natural_tree(pair[1]);mask_valid(a);mask_valid(b);f.negative.emplace_back(std::move(a),std::move(b));}fid.push_back(guard_facts(g,std::move(f)));}
        const auto& records=fields(top[4]);
        for(const auto& t:records){
            const auto& p=fields(t,7);
            const auto pc=tree_size(p[0]);
            if(pc>g.program.size())throw std::invalid_argument("invalid guarded program counter");
            sid.push_back(guard_state_id(g,{pc,rid.at(tree_size(p[1])),fid.at(tree_size(p[2]))}));
        }
        for(std::size_t i=0;i<records.size();++i){const auto& p=fields(records[i],7);auto& s=g.states[sid[i]];for(unsigned branch=0;branch<2;++branch)if(p[3+branch].kind){auto target=sid.at(tree_size(p[3+branch]));if(s.pc==g.program.size()||g.states[target].pc<=s.pc)throw std::invalid_argument("invalid guarded child edge");if(s.children[branch]!=pending&&s.children[branch]!=target)throw std::invalid_argument("conflicting guarded child");s.children[branch]=target;}
            if(p[5].kind){auto value=matrix(tree_size(p[5]));if(s.pc!=g.program.size()||value->matrix.n!=g.width)throw std::invalid_argument("invalid guarded leaf matrix");for(std::size_t row=0;row<g.width;++row){std::size_t at=0;const auto& sparse=*g.rows[s.rows][row];for(std::size_t col=0;col<g.width;++col){const auto& v=value->matrix.a[row*g.width+col];if(at<sparse.size()&&sparse[at].first==col){if(mpz_cmp(v.v,sparse[at++].second.v))throw std::invalid_argument("guarded matrix disagrees with rows");}else if(!zero(v))throw std::invalid_argument("guarded matrix disagrees with rows");}}if(s.matrix&&!identical(s.matrix->matrix,value->matrix))throw std::invalid_argument("conflicting guarded leaf matrix");s.matrix=std::move(value);}
            if(p[6].kind){auto certificate=tree_size(p[6]);if(s.pc!=g.program.size()||certificate>1)throw std::invalid_argument("invalid guarded certificate");s.certificate=std::max(s.certificate,static_cast<std::int8_t>(certificate));}}
        for(auto id:sid){const auto& s=g.states[id];for(unsigned branch=0;branch<2;++branch)if(s.children[branch]!=pending){const auto& parent=g.facts[s.facts];const auto& child=g.facts[g.states[s.children[branch]].facts];if(!subset(parent.zeros,child.zeros))throw std::invalid_argument("guarded child lost zero facts");for(const auto& p:parent.positive)if(fact_status(child,p)!=1)throw std::invalid_argument("guarded child lost positive facts");for(const auto& p:parent.negative)if(!facts_false(child,Vector{p.first,p.second}))throw std::invalid_argument("guarded child lost negative facts");Vector tests;const auto& ins=g.program[s.pc];for(unsigned k=0;k<ins.size[1];++k)tests.push_back(row_support(*g.rows[s.rows][ins.variable[1][k]]));if(branch){for(const auto& test:tests)if(fact_status(child,test)!=1)throw std::invalid_argument("guarded true child does not prove guard");}else if(!facts_false(child,std::move(tests)))throw std::invalid_argument("guarded false child does not refute guard");}}
        if(top[1].kind){auto root=sid.at(tree_size(top[1]));const auto& f=g.facts[g.states[root].facts];if(!zero(f.zeros)||!f.positive.empty()||!f.negative.empty())throw std::invalid_argument("guarded root has nonempty facts");if(g.root!=pending&&g.root!=root)throw std::invalid_argument("conflicting guarded root");g.root=root;}
        for(const auto& t:fields(top[5])){const auto& p=fields(t,2);auto mask=natural_tree(p[0]);mask_valid(mask);auto id=sid.at(tree_size(p[1]));if(g.states[id].pc!=g.program.size()||!facts_accept(g.facts[g.states[id].facts],mask))throw std::invalid_argument("guard selection is not an accepting leaf");auto inserted=g.resolved.emplace(mask_key(mask.v),id);if(!inserted.second&&inserted.first->second!=id)throw std::invalid_argument("conflicting guard selection");}
        std::unordered_map<std::string,std::shared_ptr<Cycle>> known;auto cycle_key=[](const Cycle& c){std::string key;for(const auto& m:c.states)key+=m.str()+",";return key;};for(const auto& p:g.graph.nodes)known.emplace(cycle_key(*p.second.cycle),p.second.cycle);
        for(const auto& t:fields(top[6])){auto cycle=std::make_shared<Cycle>();cycle->states.reserve(fields(t).size());std::set<std::string> seen;for(const auto& v:fields(t)){auto mask=natural_tree(v);mask_valid(mask);if((!cycle->states.empty()&&mpz_cmp(mask.v,cycle->states[0].v)<0)||!seen.insert(mask.str()).second)throw std::invalid_argument("noncanonical guarded cycle");cycle->states.push_back(std::move(mask));}if(cycle->states.empty())throw std::invalid_argument("empty guarded cycle");auto inserted=known.emplace(cycle_key(*cycle),cycle);cycles.push_back(inserted.first->second);}
        for(const auto& t:fields(top[7])){const auto& p=fields(t,5);auto mask=natural_tree(p[0]);mask_valid(mask);Node n;n.successor=natural_tree(p[1]);mask_valid(n.successor);n.distance=tree_size(p[2]);n.cycle=cycles.at(tree_size(p[3]));n.phase=tree_size(p[4]);if(n.phase>=n.cycle->states.size())throw std::invalid_argument("invalid guarded cycle phase");auto old=g.graph.nodes.find(mask_key(mask.v));if(old!=g.graph.nodes.end()){const auto& prior=old->second;if(mpz_cmp(prior.successor.v,n.successor.v)||prior.distance!=n.distance||prior.phase!=n.phase||prior.cycle!=n.cycle)throw std::invalid_argument("conflicting guarded graph node");}else g.graph.nodes.emplace(mask_key(mask.v),std::move(n));}
        for(const auto& t:fields(top[8])){const auto& p=fields(t,3);auto mask=natural_tree(p[0]);mask_valid(mask);auto var=tree_size(p[1]),answer=p[2].kind?tree_size(p[2]):pending;if(var>=g.width||((answer==0)==tstbit(mask.v,var))||(answer!=0&&g.graph.nodes.find(mask_key(mask.v))==g.graph.nodes.end()&&!(answer==pending&&universal_never(g.graph,&g,var))))throw std::invalid_argument("invalid guarded first zero");auto inserted=g.graph.zero_times[var].emplace(mask_key(mask.v),answer);if(!inserted.second&&inserted.first->second!=answer)throw std::invalid_argument("conflicting guarded first zero");}
        for(const auto& t:fields(top[9])){const auto& p=fields(t,3);auto mask=natural_tree(p[0]);mask_valid(mask);const auto& count=natural_tree(p[1]);auto value=matrix(tree_size(p[2]));if(value->matrix.n!=g.width)throw std::invalid_argument("invalid guarded product shape");auto inserted=g.products.emplace(std::make_pair(mask_key(mask.v),mask_key(count.v)),value);if(!inserted.second&&!identical(inserted.first->second->matrix,value->matrix))throw std::invalid_argument("conflicting guarded product");}
        for(const auto& t:fields(top[10])){
            const auto& p=fields(t,4);
            const GuardStateKey key{tree_size(p[0]),rid.at(tree_size(p[1])),fid.at(tree_size(p[2]))};
            if(key.pc>g.program.size())throw std::invalid_argument("invalid guarded alias pc");
            const auto target=sid.at(tree_size(p[3]));
            if(g.states[target].facts!=key.facts||g.states[target].pc<key.pc)
                throw std::invalid_argument("guarded alias changed facts or moved backwards");
            const auto inserted=g.aliases.emplace(key,target);
            if(!inserted.second&&inserted.first->second!=target)
                throw std::invalid_argument("conflicting guarded alias");
        }
        if(!top[1].kind){for(auto slot:{2u,3u,4u,5u,6u,7u,9u,10u})if(!fields(top[slot]).empty())throw std::invalid_argument("guarded snapshot data without root");}
        validate_guard_compiler(g);
        validate_graph(g.graph,&g);
    }
#endif
    Support& graph(Handle& h){return h.guard?h.guard->graph:*h.support;}
    /* Positive masks only. 0=not cached, 1=finite date, -1=proved never. */
    static bool universal_never(const Support& support,const GuardFlow* guard,std::size_t variable){
        if(!guard)return tstbit(support.rows[variable].v,variable);
        if(guard->width<=64)return !(guard->consumed&(std::uint64_t{1}<<variable));
        for(const auto& row:guard->program)if(row.variable[0][0]==variable)return false;
        return true;
    }
    static std::optional<std::size_t> stored_zero(const SupportGraph& graph,const std::string& key,
                                                  std::size_t variable){
        const auto dates=graph.zero_times.find(variable);
        if(dates!=graph.zero_times.end()){
            const auto hit=dates->second.find(key);
            if(hit!=dates->second.end())return hit->second;
        }
        return std::nullopt;
    }
    static int cached_zero(const SupportGraph& graph,mpz_srcptr mask,std::size_t variable,
                           std::size_t& step,std::string* retained=nullptr,std::uint64_t small=0){
        const auto stored=graph.zero_times.find(variable);
        if(stored==graph.zero_times.end())return 0;
        auto key=small?small_mask_key(small):mask_key(mask);
        const auto hit=stored->second.find(key);
        if(hit==stored->second.end()){
            if(retained)*retained=std::move(key);
            return 0;
        }
        if(hit->second==pending)return -1;
        step=hit->second;
        return 1;
    }
    template<class Mask,class Next,class Subset,class Meets,class Crowded,class Bytes>
    int ancestor_date(AncestorReaders<Mask>& readers,const Mask& input,const Mask& start,
            std::size_t width,std::size_t variable,std::size_t& step,
            Next next,Subset subset_of,Meets meets,Crowded crowded,Bytes bytes){
        auto found=readers.find(variable);
        if(found==readers.end()){
            auto current=start;
            std::vector<Mask> tests;
            bool complete=false;
            for(std::size_t elapsed=1;elapsed<=std::min<std::size_t>(64,2*width);++elapsed){
                auto following=next(current);
                // The ancestor map preserves inclusion, so a dominated row
                // proves that the remaining masks cannot give an earlier zero.
                if(subset_of(start,following)||std::any_of(tests.begin(),tests.end(),
                       [&](const Mask& prior){return subset_of(prior,following);})){
                    complete=true;
                    break;
                }
                tests.push_back(following);
                if(!meets(following,following)){
                    complete=true;
                    break;
                }
                if(elapsed>=16&&crowded(following))break;
                current=std::move(following);
            }
            if(!complete)std::vector<Mask>().swap(tests);
            found=readers.emplace(variable,std::move(tests)).first;
            if(console)console->increase(console_entry(readers)+bytes(found->second));
        }
        const auto& tests=found->second;
        if(tests.empty())return 0;
        for(std::size_t i=0;i<tests.size();++i)if(!meets(input,tests[i])){
            step=i+1;
            return 1;
        }
        return -1;
    }
    static bool ancestor_intersects(mpz_srcptr input,mpz_srcptr tests){
        const auto count=std::min(mpz_size(input),mpz_size(tests));
        if(!count)return false;
        const auto a=mpz_limbs_read(input),b=mpz_limbs_read(tests);
        for(std::size_t i=0;i<count;++i)if(a[i]&b[i])return true;
        return false;
    }
    int ancestor_zero(Support& support,mpz_srcptr mask,std::size_t variable,std::size_t& step){
        if(support.n>256)return 0;
        if(!support.ancestors){
            auto cache=std::make_shared<AncestorCache>();
            if(support.n>64){
                auto& wide=cache->emplace<WideAncestorReaders>();
                std::size_t edges=0;
                for(const auto& row:support.rows)edges+=mpz_popcount(row.v);
                wide.allowed=edges<=4096;
            }
            if(console)console->increase(sizeof(AncestorCache));
            support.ancestors=std::move(cache);
        }
        if(auto* readers=std::get_if<AncestorReaders<std::uint64_t>>(support.ancestors.get())){
            const auto input=get64(mask);
            const auto start=std::uint64_t{1}<<variable;
            const auto next=[&](std::uint64_t selected){
                std::uint64_t following=0;
                for(;selected;selected&=selected-1)
                    following|=get64(support.rows[low_bit_index(selected)]);
                return following;
            };
            return ancestor_date(*readers,input,start,support.n,variable,step,next,
                [](auto a,auto b){return (a&b)==a;},[](auto a,auto b){return (a&b)!=0;},
                [](auto mask){mask&=mask-1;return (mask&(mask-1))!=0;},
                [](const auto& tests){return console_vector(tests);});
        }
        auto& wide=std::get<WideAncestorReaders>(*support.ancestors);
        if(!wide.allowed)return 0;
        auto found=wide.readers.find(variable);
        if(found==wide.readers.end()){
            Z start,overlap;setbit(start.v,variable);
            Vector tests;
            bool complete=false;
            for(std::size_t elapsed=1;elapsed<=64;++elapsed){
                const auto& current=tests.empty()?start:tests.back();
                Z following;
                for(auto b=mpz_scan1(current.v,0);b<support.n;b=mpz_scan1(current.v,b+1))
                    mpz_ior(following.v,following.v,support.rows[b].v);
                if(tstbit(following.v,variable)||std::any_of(tests.begin(),tests.end(),
                       [&](const Z& prior){mpz_and(overlap.v,prior.v,following.v);return !mpz_cmp(overlap.v,prior.v);})){
                    complete=true;
                    break;
                }
                if(elapsed>=8&&mpz_popcount(following.v)>2)break;
                tests.push_back(std::move(following));
                if(zero(tests.back())){complete=true;break;}
            }
            if(!complete)Vector().swap(tests);
            found=wide.readers.emplace(variable,std::move(tests)).first;
            if(console)console->increase(console_entry(wide.readers)+console_integers(found->second));
        }
        const auto& tests=found->second;
        if(tests.empty())return 0;
        for(std::size_t i=0;i<tests.size();++i)if(!ancestor_intersects(mask,tests[i].v)){
            step=i+1;
            return 1;
        }
        return -1;
    }
    int unlearned_ancestor_zero(Support& support,mpz_srcptr mask,std::size_t variable,
            std::size_t& step,std::string& key){
        if(support.n>256)return 0;
        if(key.empty()&&!support.nodes.empty())key=mask_key(mask);
        if(!key.empty()&&support.nodes.find(key)!=support.nodes.end())return 0;
        return ancestor_zero(support,mask,variable,step);
    }
    Node& populate(Handle& h,const Z& mask){return populate(graph(h),mask,h.guard.get());}
    std::size_t read_cycle_row(const Node& start,std::size_t variable,const CycleZeroRow& row){
        const auto phase=start.phase;
        std::size_t date=pending;
        if(row.first!=CycleZeroRow::no_zero){
            if(phase>row.last)date=start.cycle->states.size()-phase+row.first;
            else if(phase<=row.first)date=row.first-phase;
            else{
                const auto* bits=row.bits.get();
                auto word=phase/64;
                auto next=bits[word]&(~std::uint64_t{0}<<(phase%64));
                // The final zero is at or after this phase.
                if(!next){
#if UINTPTR_MAX == UINT64_MAX
                    if(row.occupied){
                        const auto later=(row.occupied>>word)&~std::uint64_t{1};
                        word+=low_bit_index(later);
                        next=bits[word];
                    }else
#endif
                    {
                        do next=bits[++word]; while(!next);
                    }
                }
                date=word*64+low_bit_index(next)-phase;
            }
        }
        cycle_zeros->last=&start;
        cycle_zeros->observer=variable;
        cycle_zeros->date=date;
        return date;
    }
    std::optional<std::size_t> read_cycle_zero(const Node& start,std::size_t variable){
        if(!cycle_zeros||start.distance)return std::nullopt;
        if(cycle_zeros->last==&start&&cycle_zeros->observer==variable)return cycle_zeros->date;
        if(const auto* group=cycle_zeros->primary.get();
                group&&group->cycle==start.cycle.get()&&variable<group->offsets.size()){
            const auto offset=group->offsets[variable];
            if(!offset)return std::nullopt;
            return read_cycle_row(start,variable,group->rows[offset-1]);
        }
        if(cycle_zeros->rows.empty()||start.cycle->states.size()<64)return std::nullopt;
        const auto found=cycle_zeros->rows.find({start.cycle.get(),variable});
        if(found==cycle_zeros->rows.end())return std::nullopt;
        return read_cycle_row(start,variable,found->second);
    }
    std::optional<std::size_t> cycle_zero(const Node& start,std::size_t variable){
        if(const auto date=read_cycle_zero(start,variable))return date;
        return build_cycle_zero(start,variable);
    }
    std::optional<std::size_t> build_cycle_zero(const Node& start,std::size_t variable){
        if(start.distance)return std::nullopt;
        const auto& cycle=*start.cycle;
        const auto period=cycle.states.size();
        if(period<64||period>(1u<<17))return std::nullopt;
        const auto* primary=cycle_zeros?cycle_zeros->primary.get():nullptr;
        const bool grouped=variable<64&&(!primary||primary->cycle==&cycle);
        const auto group_charge=grouped&&!primary?sizeof(CycleZeroGroup):0;
        const auto row_charge=128+group_charge;
        auto charge=row_charge+2*((period+7)/8);
        if(charge>(32u<<10)-(cycle_zeros?cycle_zeros->charged:0))return std::nullopt;
        // Learn nearby zeros with the ordinary path; scan a longer cycle
        // only if the first phases suggest the index has work to save.
        const auto probe=std::max(std::min<std::size_t>(period/8,64),period/16);
        for(std::size_t i=1;i<=probe;++i)
            if(!tstbit(cycle.states[(start.phase+i)%period].v,variable))return std::nullopt;
        CycleZeroRow packed;
        for(auto phase=static_cast<std::uint32_t>(period);phase--!=0;){
            if(tstbit(cycle.states[phase].v,variable))continue;
            if(packed.first==CycleZeroRow::no_zero)packed.last=phase;
            else{
                if(!packed.bits){
                    packed.bits=std::make_unique<std::uint64_t[]>(packed.last/64+1);
                    packed.bits[packed.last/64]=std::uint64_t{1}<<(packed.last%64);
                }
                packed.bits[phase/64]|=std::uint64_t{1}<<(phase%64);
            }
            packed.first=phase;
        }
        if(!packed.bits)charge=row_charge;
#if UINTPTR_MAX == UINT64_MAX
        else if(period<=4096){
            for(std::size_t word=0;word<=packed.last/64;++word)
                packed.occupied|=std::uint64_t{packed.bits[word]!=0}<<word;
        }
#endif
        const auto fresh=!cycle_zeros;
        if(fresh)cycle_zeros=std::make_unique<CycleZeros>();
        auto& index=*cycle_zeros;
        const CycleZeroRow* row;
        std::size_t storage=group_charge+(fresh?sizeof(CycleZeros):0);
        if(grouped){
            if(!index.primary){
                index.primary=std::make_unique<CycleZeroGroup>();
                index.primary->cycle=&cycle;
            }
            auto& group=*index.primary;
            const auto before=console_vector(group.rows);
            group.rows.push_back(std::move(packed));
            group.offsets[variable]=static_cast<std::uint8_t>(group.rows.size());
            row=&group.rows.back();
            storage+=console_vector(group.rows)-before;
        }else{
            const auto before=index.rows.empty()?0:index.rows.bucket_count();
            row=&index.rows.emplace(CycleZeroKey{&cycle,variable},std::move(packed)).first->second;
            storage+=console_entry(index.rows)+(index.rows.bucket_count()-before)*sizeof(void*);
        }
        index.charged+=charge;
        if(console)console->increase(storage+row->bit_bytes());
        return read_cycle_row(start,variable,*row);
    }
    std::optional<std::size_t> phase_zero(Support& support,mpz_srcptr mask,std::size_t variable,
                                           std::string& initial,const Node*& resident){
        if(support.nodes.size()>=64){
            if(initial.empty())initial=mask_key(mask);
            const auto found=support.nodes.find(initial);
            if(found!=support.nodes.end()){
                resident=&found->second;
                return cycle_zero(*resident,variable);
            }
        }
        return std::nullopt;
    }
    bool walk_zero(Handle& handle,mpz_srcptr mask,std::size_t variable,
            std::size_t& step,std::string initial){
        auto& support=graph(handle);
        const Node* resident=nullptr;
        if(const auto date=phase_zero(support,mask,variable,initial,resident)){
            if(*date==pending)return false;
            step=*date;return true;
        }
        return walk_zero_suffix(handle,support,mask,variable,step,std::move(initial),resident);
    }
    bool walk_zero_suffix(Handle& handle,Support& support,mpz_srcptr mask,std::size_t variable,
            std::size_t& step,std::string initial,const Node* resident){
        const auto& start=resident?*resident:populate(handle,copy(mask));
        const auto distinct=start.distance+start.cycle->states.size();
        auto dates=support.zero_times.try_emplace(variable);
        auto& cache=dates.first->second;
        if(console&&!handle.guard&&dates.second)console->increase(console_entry(support.zero_times));
        if(initial.empty())initial=mask_key(mask);

        std::vector<std::string> path;
        std::size_t suffix=0;
        const auto* node=&start;
        for(;;){
            path.push_back(std::move(initial));
            if(!tstbit(node->successor.v,variable))break;
            if(path.size()==distinct){suffix=pending;break;}
            initial=mask_key(node->successor.v);
            const auto known=cache.find(initial);
            if(known!=cache.end()){suffix=known->second;break;}
            node=&support.nodes.at(initial);
        }
        for(auto at=path.rbegin();at!=path.rend();++at){
            if(suffix!=pending)++suffix;
            const auto added=cache.emplace(std::move(*at),suffix);
            if(!console||!added.second)continue;
            if(handle.guard)console_guard_changed(*handle.guard);
            else{
                const auto& key=added.first->first;
                console->increase(console_entry(cache)+key.size());
                console->record([&]{console->zero_dates.emplace_back(handle.support.get(),variable,&key);});
            }
        }
        if(suffix==pending)return false;
        step=suffix;return true;
    }

    // These caches borrow identities from the engine and must die first.
    std::unique_ptr<ConsoleCache> console;
    std::unique_ptr<ConsoleCache> service_checkpoint;
};
Engine::Engine():impl(new Impl){} Engine::~Engine()=default;
bool Engine::empty()const noexcept{
    if(impl->sessions||!impl->cores.empty()||!impl->supports.empty()||!impl->identities.empty()||
       !impl->handles.empty()||!impl->compiled.empty()||!impl->guarded.empty()||!impl->words.empty()||
       !impl->recipes.empty()||!impl->l0_compiled.empty()||!impl->delta_operators.empty())return false;
#ifdef D0_SQLITE
    if(!impl->extra_matrices.empty()||!impl->foreign.empty())return false;
#endif
    return true;
}
void Engine::swap(Engine& other)noexcept{
    impl.swap(other.impl);
    if(impl->console&&impl->console->active==&other)impl->console->active=this;
    if(other.impl->console&&other.impl->console->active==this)other.impl->console->active=&other;
}
std::size_t Engine::hierarchy_workers()const noexcept{return impl->hierarchy_workers;}
void Engine::set_hierarchy_workers(std::size_t workers){
    if(!workers)throw std::invalid_argument("hierarchy workers must be positive");
#ifdef D0_WEB
    if(workers!=1)throw std::invalid_argument("the web engine is sequential");
#endif
    impl->hierarchy_workers=workers;
#ifndef D0_WEB
    if(impl->hierarchy_work&&impl->hierarchy_work->lanes.size()>=workers)
        impl->hierarchy_work->lanes.resize(workers-1);
#endif
    if(impl->sessions)for(const auto& session:impl->sessions->owners)
        session->engine->set_hierarchy_workers(workers);
}
Prepared Engine::from_matrix(const Matrix& m) {
    if(m.n && m.n>std::numeric_limits<std::size_t>::max()/m.n)throw std::length_error("matrix dimension overflow");
    if(m.a.size()!=m.n*m.n)throw std::invalid_argument("matrix size mismatch");
    for(const auto& x:m.a)if(mpz_sgn(x.v)<0)throw std::invalid_argument("negative matrix entry");
    return describe(impl->prepare_matrix(m));
}
struct BoundedDecoder {
    std::size_t remaining;
    pid_emit collect;
    void* context;
    bool exceeded=false;

    static int emit(int kind,const pid_row* row,void* context) {
        auto& walk=*static_cast<BoundedDecoder*>(context);
        if(kind>=0) {
            if(!walk.remaining) {
                walk.exceeded=true;
                return 1;
            }
            --walk.remaining;
        }
        return walk.collect(kind,row,walk.context);
    }
};

static int decode_instructions(mpz_srcptr pid,const pid_limits* limits,pid_emit emit,void* context) {
    const auto budget=instruction_limit::max_instructions;
    if(!budget) return pid_decode(pid,limits,emit,context);
    if(limits&&(limits->mask&(1u<<PID_VARIABLES))&&limits->value[PID_VARIABLES]==1) {
        // V1 has exactly PID instructions, independently of the other bounds.
        if(compare_size(pid,budget)>0) throw instruction_limit::Exceeded();
        return pid_decode(pid,limits,emit,context);
    }
    BoundedDecoder walk{budget,emit,context};
    const auto status=pid_decode(pid,limits,BoundedDecoder::emit,&walk);
    if(walk.exceeded) throw instruction_limit::Exceeded();
    return status;
}

struct Build {std::vector<pid_row> rows;std::size_t width=0;bool rejected=false,allow_deltas=false;};
static int collect(int kind,const pid_row* row,void* context) {
    auto& b=*static_cast<Build*>(context);
    if(kind!=0||row->size[0]<1||row->size[0]>(b.allow_deltas?2u:1u)){b.rejected=true;return 1;}
    try{b.rows.push_back(*row);for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row->size[role];++i){auto original=row->variable[role][i];auto v=static_cast<std::size_t>(original);if(static_cast<unsigned long>(v)!=original||v==std::numeric_limits<std::size_t>::max())throw std::length_error("variable overflow");b.width=std::max(b.width,v+1);}}catch(...){b.rejected=true;return 1;}
    return 0;
}
Prepared Engine::cook(mpz_srcptr pid,const pid_limits* limits) {
    auto key=pid_key(pid,limits);
    auto found=impl->compiled.find(key);if(found!=impl->compiled.end()){++impl->counters.cook_hits;return describe(found->second);}
    Build b;int status=decode_instructions(pid,limits,collect,&b);
    if(b.rejected)throw std::invalid_argument("expected L0 D0");if(status)throw std::invalid_argument(pid_error(status));
    auto word=impl->word(b.width,std::move(b.rows));
    auto id=prepare_word(word->id);
    const auto& binding=*impl->compiled.emplace(std::move(key),id).first;
    if(impl->console){
        impl->console->increase(Impl::console_entry(impl->compiled)+binding.first.size());
        if(impl->console->recovery)
            impl->console->record([&]{impl->console->recovery_prepared_keys.push_back(&binding.first);});
    }
    ++impl->counters.compiles;
    return describe(id);
}
std::size_t Engine::prepare_word(std::size_t id){
    auto& word=*impl->word_by_id(id);
    if(word.prepared_id!=pending)return word.prepared_id;
    if(word.family==Family::pending_delta||word.family==Family::pending_call)
        throw std::invalid_argument("component is pending");
    if(word.family==Family::guarded){
        Handle handle;handle.width=word.width;handle.guard=word.guard;
        handle.active.resize(word.width);
        std::iota(handle.active.begin(),handle.active.end(),std::size_t{0});
        word.prepared_id=impl->prepared(std::move(handle));
    }else{
        Matrix matrix=identity(word.width);
        for(const auto& row:word.rows()){
            const auto source=row.variable[0][0]*matrix.n;
            for(std::size_t col=0;col<matrix.n;++col){
                auto& value=matrix.a[source+col];
                if(zero(value))continue;
                for(unsigned k=0;k<row.size[2];++k){
                    auto& target=matrix.a[row.variable[2][k]*matrix.n+col];
                    mpz_add(target.v,target.v,value.v);
                }
                value=Z();
            }
        }
        word.prepared_id=impl->prepare_matrix(matrix,&matrix);
    }
    ++impl->counters.word_compiles;
    if(impl->console&&word.family==Family::uniform)
        impl->console->record([&]{impl->console->prepared_words.push_back(&word);});
    if(impl->console&&impl->console->preserve_guard_preparation&&word.family==Family::guarded)
        impl->console->record([&]{impl->console->recovery_guard_prepared.push_back(&word);});
    return word.prepared_id;
}
struct TreeBuild {std::vector<Event> events;std::size_t width=0;bool failed=false;};
static int collect_tree(int kind,const pid_row* row,void* context){auto& b=*static_cast<TreeBuild*>(context);try{Event e;e.kind=kind<0?2:kind;if(kind>=0){if(!row||kind>1)throw std::invalid_argument("invalid decoder event");e.row=*row;for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row->size[role];++i){auto original=row->variable[role][i];auto v=static_cast<std::size_t>(original);if(static_cast<unsigned long>(v)!=original||v==pending)throw std::length_error("variable overflow");b.width=std::max(b.width,v+1);}}b.events.push_back(e);}catch(...){b.failed=true;return 1;}return 0;}
Analysis Engine::analyze(mpz_srcptr pid,const pid_limits* limits){
    auto key=pid_key(pid,limits);
    if(impl->console)impl->console->active=this;
    auto old=impl->l0_compiled.find(key);
    if(old!=impl->l0_compiled.end()){++impl->counters.analysis_hits;return describe_analysis(old->second);}
    if(impl->sessions){
        auto mounted=impl->sessions->roots.find(key);
        if(mounted!=impl->sessions->roots.end()){
            auto& session=*mounted->second;
            if(impl->console)impl->console->active=session.engine.get();
            return impl->publish(session,session.engine->analyze(pid,limits));
        }
    }
    TreeBuild b;auto status=decode_instructions(pid,limits,collect_tree,&b);
    if(b.failed)throw std::invalid_argument("invalid program tree");
    if(status)throw std::invalid_argument(pid_error(status));
    auto recipe=impl->decompose_events(b.width,std::move(b.events),true);
    const auto& binding=*impl->l0_compiled.emplace(std::move(key),recipe->id).first;
    if(impl->console){
        impl->console->increase(Impl::console_entry(impl->l0_compiled)+binding.first.size());
        if(impl->console->recovery)
            impl->console->record([&]{impl->console->recovery_analysis_keys.push_back(&binding.first);});
    }
    ++impl->counters.analyses;
    return describe_analysis(recipe->id);
}
Analysis Engine::resolve(mpz_srcptr pid,const pid_limits* limits,const std::string& path,
                         bool learned,ResolveSource* source,SqliteWindow* window){
    const auto key=pid_key(pid,limits);
    if(impl->l0_compiled.count(key)||(impl->sessions&&impl->sessions->roots.count(key))){
        if(source)*source=ResolveSource::ram;
        return analyze(pid,limits);
    }
#ifdef D0_SQLITE
    if(!path.empty()&&cache_file_exists(path)){
        const auto observed=cache_file_id(path);
        const auto* proof_source=observed&&impl->ledger_snapshot&&impl->ledger_snapshot->file==observed?this:nullptr;
        auto session=std::make_unique<Impl::Session>();
        session->engine=std::make_unique<Engine>();
        auto& candidate=*session->engine;
        candidate.set_hierarchy_workers(impl->hierarchy_workers);
        ProgramRequest request;
        request.pid=copy(pid);
        if(limits)request.limits=*limits;
        const std::vector<ProgramRequest> requests{std::move(request)};
        std::unique_ptr<GuardImage> guard_image;
        auto* restore_guard_image=impl->console&&impl->console->persist&&learned?&guard_image:nullptr;
        if(candidate.load_impl(path,&requests,learned,true,proof_source,window,restore_guard_image)){
            const bool restored=candidate.impl->l0_compiled.count(key)!=0;
            const bool reused=!candidate.impl->owns_ledger_base;
            auto snapshot=std::move(candidate.impl->ledger_snapshot);
            if((impl->console||snapshot||reused)&&observed!=cache_file_id(path))
                throw std::runtime_error("SQLite file changed during restore");
            if(impl->console){
                if(!observed)throw std::runtime_error("SQLite file changed during restore");
                impl->console->observe_file(observed);
                candidate.track_console_cache(impl->console->persist);
                auto& tracking=*candidate.impl->console;
                tracking.saved_generation=impl->console->database_generation;
                using Cache=Impl::ConsoleCache;
                const unsigned kinds=(restored?Cache::bind_analysis:0u)|
                    (candidate.impl->compiled.count(key)?Cache::bind_prepared:0u);
                if(kinds)tracking.stored_bindings.emplace(key,Cache::Binding{tracking.saved_generation,kinds});
            }
            auto analysis=candidate.analyze(pid,limits);
            if(!impl->sessions){
                impl->sessions=std::make_unique<Impl::Sessions>();
                if(impl->console)impl->console->increase(sizeof(Impl::Sessions));
            }
            auto& sessions=*impl->sessions;
            auto* owner=session.get();
            const bool use_for_cooking=sessions.owners.empty()&&impl->l0_compiled.empty();
            sessions.owners.push_back(std::move(session));
            sessions.roots.emplace(key,owner);
            if(impl->console){
                auto& tracking=*candidate.impl->console;
                tracking.parent=impl->console.get();
                impl->console->bytes+=tracking.bytes;
                impl->console->active=&candidate;
                impl->console->increase(sizeof(Impl::Session)+sizeof(std::unique_ptr<Impl::Session>)+
                    Impl::console_entry(sessions.roots)+key.size());
            }
            if(use_for_cooking)sessions.cooking=owner;
            if(observed&&(snapshot||(impl->ledger_snapshot&&impl->ledger_snapshot->file!=observed))){
                const auto before=impl->ledger_snapshot?impl->ledger_snapshot->retained_bytes():0;
                if(snapshot)snapshot->file=observed;
                impl->ledger_snapshot=std::move(snapshot);
                if(impl->console){
                    if(impl->ledger_snapshot){
                        impl->console->increase(impl->ledger_snapshot->retained_bytes());
                        ++impl->console->stats.ledger_validations;
                    }
                    impl->console->decrease(before);
                }
            }
            if(reused&&impl->console)++impl->console->stats.ledger_reuses;
            if(source)*source=restored?ResolveSource::sqlite:ResolveSource::cooked;
            auto routed=impl->publish(*owner,std::move(analysis));
            if(restored&&guard_image)impl->console->confirm_guard(std::move(guard_image));
            return routed;
        }
    }
#else
    (void)path;(void)learned;(void)window;
#endif
    if(source)*source=ResolveSource::cooked;
    if(impl->sessions&&impl->sessions->cooking){
        auto& owner=*impl->sessions->cooking;
        auto analysis=owner.engine->analyze(pid,limits);
        impl->sessions->roots.emplace(key,&owner);
        if(impl->console){
            impl->console->active=owner.engine.get();
            impl->console->increase(Impl::console_entry(impl->sessions->roots)+key.size());
        }
        return impl->publish(owner,std::move(analysis));
    }
    return analyze(pid,limits);
}
Analysis Engine::describe_analysis(std::size_t id)const{
    if(const auto* routed=impl->route(id))
        return impl->publish(*routed->session,routed->session->engine->describe_analysis(routed->local));
    auto& r=impl->recipe(id);Analysis a;a.id=id;a.width=r.width;
    a.complete=r.complete||impl->runtime_recipe(r).complete;a.readonly=r.readonly_variables();
    for(const auto& p:r.parts){
        Component c;c.word_id=p.word->id;c.prepared_id=p.word->prepared_id;c.family=p.word->family;
        c.supported=p.word->supported();c.nonrenewable=p.word->nonrenewable;c.finitely_replenished=p.word->finitely_replenished;
        c.deltas=p.word->deltas;c.calls=p.word->calls;c.direct_calls=p.word->call_spans.size();
        c.map=p.map;c.owned_local=p.word->owned;c.parameters_local=p.word->parameters;
        for(auto i:c.owned_local)c.owned.push_back(p.map[i]);
        for(auto i:c.parameters_local)c.parameters.push_back(p.map[i]);
        a.components.push_back(std::move(c));
    }
    return a;
}
template<class ApplyMapped>
static Vector apply_d0_parts(Engine& engine,const Recipe& r,const Vector& values,mpz_srcptr steps,
                            ApplyMapped mapped){
    Vector out(r.known.size());
    for(std::size_t i=0;i<r.readonly.size();++i)out[r.readonly_scatter[i]]=values[r.readonly[i]];
    auto evaluate=[&](const Part& p){
        Vector input;
        input.reserve(p.map.size());
        for(auto i:p.map)input.push_back(values[i]);
        return engine.apply(p.word->prepared_id,input,steps);
    };
    auto scatter=[&](const Part& p,Vector& result,bool last){
        for(std::size_t i=0;i<p.word->owned.size();++i){
            auto& value=result[p.word->owned[i]];
            if(last)out[p.scatter[i]]=std::move(value);
            else out[p.scatter[i]]=value;
        }
    };
    std::size_t begin=0;
    for(auto end:r.group_ends){
        const auto& first=r.parts[r.group_parts[begin]];
        if(end==begin+1&&mapped(first,out)){begin=end;continue;}
        bool same=true;
        for(auto at=begin+1;at<end&&same;++at){
            const auto& p=r.parts[r.group_parts[at]];
            for(std::size_t i=0;i<p.map.size();++i)if(mpz_cmp(values[p.map[i]].v,values[first.map[i]].v)){
                same=false;
                break;
            }
        }
        if(same){
            auto result=evaluate(first);
            for(auto at=begin;at<end;++at)scatter(r.parts[r.group_parts[at]],result,at+1==end);
        }else for(auto at=begin;at<end;++at){
            const auto& p=r.parts[r.group_parts[at]];
            auto result=evaluate(p);
            scatter(p,result,true);
        }
        begin=end;
    }
    return out;
}

Vector Engine::apply_short_d0_parts(std::size_t id,const Vector& values,mpz_srcptr steps){
    return checked_state(apply_d0_parts(*this,impl->recipe(id),values,steps,[&](const Part& part,Vector& result){
        auto& word=*part.word;
        if(!word.guard||word.width<4)return false;
        auto& guard=*word.guard;
        std::uint64_t bits=0;
        for(std::size_t i=0;i<word.width;++i)
            bits|=std::uint64_t(!zero(values[part.map[i]]))<<i;
        if(!bits)return false;
        const auto leaf=impl->numeric_guard_leaf(guard,bits);
        auto& state=guard.states[leaf];
        if(state.matrix)return false;
        std::array<Z*,16> output{};
        for(std::size_t i=0;i<word.owned.size();++i)
            output[word.owned[i]]=&result[part.scatter[i]];
        Impl::write_guard_rows(state,guard.rows[state.rows],word.width,
            [&](auto i)->const Z&{return values[part.map[i]];},
            [&](auto i){return output[i];});
        return true;
    }));
}

Projection Engine::apply_d0(std::size_t id,const Vector& values,mpz_srcptr steps){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->apply_d0(routed->local,values,steps);

    auto& base=impl->recipe(id);
    if(values.size()!=base.width)throw std::invalid_argument("input width mismatch");if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");for(const auto& v:values)if(mpz_sgn(v.v)<0)throw std::invalid_argument("negative input");
    numeric_limit::check_state(values);
    Projection out;out.width=base.width;out.steps=copy(steps);if(!mpz_sgn(steps)){out.complete=true;out.values=values;out.indices.resize(base.width);for(std::size_t i=0;i<base.width;++i)out.indices[i]=i;return out;}
    const auto& split=impl->runtime_recipe(base);
    const auto& r=split.has_shared_sinks&&impl->resident_flat_recipe(base,values)?base:split;
    out.complete=r.d0_complete;
    if(r.has_shared_sinks){
        out.indices=r.known;
        auto& additive=*base.additive_recipe;
        out.values=additive.uniform?impl->apply_uniform_additive(*this,additive,values,steps):
            impl->apply_additive(*this,r,values,steps,Impl::AdditiveOutput::d0);
        numeric_limit::check_state(out.values);
        return out;
    }
    if(r.identity_part){
        if(r.d0_complete){
            auto& word=*r.parts.front().word;
            out.values=word.prepared_id==pending&&mpz_cmp_ui(steps,1)==0&&impl->cold_d0_pass(word)?
                Impl::run_cold_d0_pass(word,values):apply(prepare_word(word.id),values,steps);
            out.indices=r.parts.front().map;
        }else{
            out.indices=r.readonly_variables();
            out.values.reserve(out.indices.size());
            for(auto v:out.indices)out.values.push_back(values[v]);
        }
        numeric_limit::check_state(out.values);
        return out;
    }
    if(!r.grouped){std::map<std::size_t,std::vector<std::size_t>> groups;for(std::size_t i=0;i<r.parts.size();++i){const auto& w=*r.parts[i].word;if(w.family==Family::uniform||w.family==Family::guarded)groups[prepare_word(w.id)].push_back(i);}for(const auto& group:groups){r.group_parts.insert(r.group_parts.end(),group.second.begin(),group.second.end());r.group_ends.push_back(r.group_parts.size());}r.grouped=true;
        if(impl->console)impl->console->increase(Impl::console_vector(r.group_parts)+Impl::console_vector(r.group_ends));}
    out.indices=r.known;
    out.values=apply_d0_parts(*this,r,values,steps,[](const auto&,auto&){return false;});
    numeric_limit::check_state(out.values);
    return out;
}
Projection Engine::apply_known(std::size_t id,const Vector& values,mpz_srcptr steps){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->apply_known(routed->local,values,steps);
    auto& base=impl->recipe(id);
    const auto& r=mpz_sgn(steps)>0?impl->runtime_recipe(base):base;
    if(r.has_shared_sinks&&!r.d0_complete&&mpz_sgn(steps)>0){
        if(values.size()!=r.width)throw std::invalid_argument("input width mismatch");
        for(const auto& value:values)if(mpz_sgn(value.v)<0)throw std::invalid_argument("negative input");
        numeric_limit::check_state(values);
        Projection out;
        out.width=r.width;
        out.steps=copy(steps);
        out.complete=r.complete;
        out.indices=r.supported_indices;
        out.values=impl->apply_additive(*this,r,values,steps,Impl::AdditiveOutput::known);
        numeric_limit::check_state(out.values);
        return out;
    }
    if(r.identity_part&&!r.d0_complete&&r.complete&&mpz_sgn(steps)>0){
        if(values.size()!=r.width)throw std::invalid_argument("input width mismatch");
        for(const auto& value:values)if(mpz_sgn(value.v)<0)throw std::invalid_argument("negative input");
        Projection out;
        out.width=r.width;
        out.steps=copy(steps);
        out.complete=true;
        out.indices=r.parts.front().map;
        out.values=impl->apply_word(*this,*r.parts.front().word,values,steps);
        numeric_limit::check_state(out.values);
        return out;
    }
    auto d0=apply_d0(id,values,steps);
    if(r.identity_part||!mpz_sgn(steps)||r.known.size()==r.supported_indices.size())return d0;
    Projection out;out.width=r.width;out.steps=copy(steps);out.indices=r.supported_indices;out.values.resize(out.indices.size());out.complete=r.complete;std::size_t at=0;for(std::size_t i=0;i<d0.indices.size();++i){while(out.indices[at]!=d0.indices[i])++at;out.values[at]=std::move(d0.values[i]);}for(const auto& p:r.parts)if(p.word->family==Family::pending_delta&&p.word->supported()){Vector input;input.reserve(p.map.size());for(auto i:p.map)input.push_back(values[i]);auto result=impl->apply_word(*this,*p.word,std::move(input),steps);for(std::size_t i=0;i<p.word->owned.size();++i)out.values[p.known_scatter[i]]=std::move(result[p.word->owned[i]]);}
    numeric_limit::check_state(out.values);
    return out;
}
Vector Engine::apply_analyzed(std::size_t id,const Vector& values,mpz_srcptr steps){
    if(const auto* routed=impl->route(id)){
        if(impl->console)impl->console->active=routed->session->engine.get();
        return routed->session->engine->apply_analyzed(routed->local,values,steps);
    }

    auto& base=impl->recipe(id);
    const auto& split=mpz_sgn(steps)<=0||
        (base.identity_part&&base.d0_complete&&mpz_cmp_ui(steps,1)==0)?base:impl->runtime_recipe(base);
    const auto& r=split.has_shared_sinks&&impl->resident_flat_recipe(base,values)?base:split;
    if(impl->console)impl->console->active=this;
    if(r.identity_part&&r.d0_complete&&mpz_sgn(steps)>0){
        auto& w=*r.parts[0].word;
        if(w.prepared_id==pending){
            if(values.size()!=r.width)throw std::invalid_argument("input width mismatch");
            for(const auto& v:values)if(mpz_sgn(v.v)<0)throw std::invalid_argument("negative input");
            numeric_limit::check_state(values);
            if(mpz_cmp_ui(steps,1)==0&&impl->cold_d0_pass(w))return checked_state(Impl::run_cold_d0_pass(w,values));
        }
        return apply(prepare_word(w.id),values,steps);
    }
    if(values.size()!=r.width)throw std::invalid_argument("input width mismatch");
    if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");
    for(const auto& v:values)if(mpz_sgn(v.v)<0)throw std::invalid_argument("negative input");
    numeric_limit::check_state(values);
    if(!mpz_sgn(steps))return values;
    if(r.has_shared_sinks)return impl->apply_uniform_additive(*this,*base.additive_recipe,values,steps);
    if(!r.complete)return checked_state(impl->apply_total(*this,r,values,steps));
    if(r.identity_part)return checked_state(impl->apply_word(*this,*r.parts.front().word,values,steps));
    if(r.width<=16&&r.d0_complete&&r.grouped&&mpz_cmp_ui(steps,1)==0)
        return apply_short_d0_parts(id,values,steps);
    return (r.d0_complete?apply_d0(id,values,steps):apply_known(id,values,steps)).values;
}
Z Engine::mask_after_analyzed(std::size_t id,mpz_srcptr mask,mpz_srcptr steps){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->mask_after_analyzed(routed->local,mask,steps);
    auto& base=impl->recipe(id);
    const auto& r=mpz_sgn(steps)>0?impl->runtime_recipe(base):base;
    if(mpz_sgn(mask)<0||(mpz_sgn(mask)&&mpz_sizeinbase(mask,2)>r.width))throw std::invalid_argument("mask outside analysis width");
    if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");
    if(!mpz_sgn(steps))return copy(mask);
    if(!r.d0_complete)throw std::invalid_argument("full mask evaluation requires D0 components");
    Z out;
    for(auto i:r.readonly_variables())if(tstbit(mask,i))setbit(out.v,i);
    for(const auto& p:r.parts){
        Z input;
        for(std::size_t i=0;i<p.map.size();++i)if(tstbit(mask,p.map[i])){
            if(r.shared_sink(p.map[i]))setbit(out.v,p.map[i]);
            else setbit(input.v,i);
        }
        auto next=mask_after(prepare_word(p.word->id),input.v,steps);
        for(auto i:p.word->owned)if(tstbit(next.v,i))setbit(out.v,p.map[i]);
    }
    return out;
}
ChildAnalysis Engine::child(std::size_t id,std::size_t part,std::size_t call){
    if(const auto* routed=impl->route(id)){
        auto& session=*routed->session;
        auto result=session.engine->child(routed->local,part,call);
        result.analysis=impl->publish(session,std::move(result.analysis));
        return result;
    }

    const auto& recipe=impl->recipe(id);
    if(part>=recipe.parts.size())throw std::out_of_range("part index outside analysis");
    const auto& parent=recipe.parts[part];
    auto& word=*parent.word;
    const auto& link=impl->child_link(word,call);
    ChildAnalysis out;
    out.analysis=describe_analysis(link.recipe->id);
    out.header=word.event_at(word.call_spans[call].first).row;
    if(recipe.identity_part)out.map=link.map;
    else{
        out.map.reserve(link.map.size());
        for(auto coordinate:link.map)out.map.push_back(parent.map[coordinate]);
        for(unsigned role=0;role<3;++role)for(unsigned i=0;i<out.header.size[role];++i)
            out.header.variable[role][i]=static_cast<unsigned long>(parent.map[out.header.variable[role][i]]);
    }
    return out;
}
std::size_t Engine::prepare_children(std::size_t id,std::size_t max_links){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->prepare_children(routed->local,max_links);

    const auto& root=impl->recipe(id);
    std::vector<Word*> queue;
    std::unordered_set<Word*> seen;
    const auto enqueue=[&](const Recipe& recipe){
        for(const auto& part:recipe.parts){
            if(queue.size()==max_links)break;
            if(part.word->calls&&seen.emplace(part.word.get()).second)queue.push_back(part.word.get());
        }
    };
    enqueue(root);
    std::size_t visited=0,prepared=0;
    for(std::size_t at=0;at<queue.size()&&visited<max_links;++at){
        auto& word=*queue[at];
        for(std::size_t call=0;call<word.call_spans.size()&&visited<max_links;++call){
            if(word.children.find(call)==word.children.end())++prepared;
            const auto& link=impl->child_link(word,call);
            if(++visited<max_links)enqueue(*link.recipe);
        }
    }
    return prepared;
}
bool Engine::first_zero_analyzed(std::size_t id,mpz_srcptr mask,std::size_t variable,std::size_t& step){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->first_zero_analyzed(routed->local,mask,variable,step);
    Z exact;
    if(!first_zero_analyzed_exact(id,mask,variable,exact))return false;
    step=size_value(exact);
    return true;
}
bool Engine::first_event(std::size_t word,mpz_srcptr mask,Z& delay,std::size_t& pc,mpz_srcptr horizon){
    if(const auto* routed=impl->route(word,Impl::IdKind::word))
        return routed->session->engine->first_event(routed->local,mask,delay,pc,horizon);
auto& w=*impl->word_by_id(word);if(!w.nonrenewable&&!w.finitely_replenished)throw std::invalid_argument("word has no finite delta solver");if(mpz_sgn(mask)<0||(mpz_sgn(mask)&&mpz_sizeinbase(mask,2)>w.width))throw std::invalid_argument("mask outside word width");if(horizon&&mpz_sgn(horizon)<0)throw std::invalid_argument("negative horizon");if(horizon&&!mpz_sgn(horizon))return false;auto p=impl->events(w);return impl->query_event(*this,*p,mask,delay,pc,horizon);}
std::vector<std::size_t> Engine::finite_delta_rows(std::size_t word)const{
    if(const auto* routed=impl->route(word,Impl::IdKind::word))
        return routed->session->engine->finite_delta_rows(routed->local);
const auto& w=*impl->word_by_id(word);std::vector<bool> derived;const std::vector<bool>* selected;if(w.finitely_replenished)selected=w.event_plan?&w.event_plan->d->selected:&impl->delta_certificates.at(w.id);else{derived=Impl::finite_closure(w.width,w.rows());selected=&derived;}std::vector<std::size_t> out;for(std::size_t pc=0;pc<selected->size();++pc)if((*selected)[pc])out.push_back(pc);return out;}
std::vector<std::size_t> Engine::finite_delta_projection(std::size_t word)const{
    if(const auto* routed=impl->route(word,Impl::IdKind::word))
        return routed->session->engine->finite_delta_projection(routed->local);
const auto& w=*impl->word_by_id(word);if(!w.finitely_replenished)return {};return Impl::delta_projection(w);}
bool Engine::finite_event(std::size_t word,mpz_srcptr mask,Z& delay,std::size_t& pc,mpz_srcptr horizon){
    if(const auto* routed=impl->route(word,Impl::IdKind::word))
        return routed->session->engine->finite_event(routed->local,mask,delay,pc,horizon);
auto& w=*impl->word_by_id(word);if(mpz_sgn(mask)<0||(mpz_sgn(mask)&&mpz_sizeinbase(mask,2)>w.width))throw std::invalid_argument("mask outside word width");if(horizon&&mpz_sgn(horizon)<0)throw std::invalid_argument("negative horizon");auto p=impl->finite(w);if(!p||(horizon&&!mpz_sgn(horizon)))return false;return impl->query_event(*this,*p,mask,delay,pc,horizon);}
bool Engine::supply_finite(std::size_t word,std::size_t variable){
    if(const auto* routed=impl->route(word,Impl::IdKind::word))
        return routed->session->engine->supply_finite(routed->local,variable);
auto& w=*impl->word_by_id(word);if(variable>=w.width)throw std::out_of_range("variable outside word width");auto p=impl->finite(w);if(p)return p->f->supply_finite[variable];for(const auto& row:w.rows())for(unsigned i=0;i<row.size[2];++i)if(row.variable[2][i]==variable)return false;return true;}
bool Engine::last_supply(std::size_t word,mpz_srcptr mask,std::size_t variable,Z& pass,std::size_t& pc){
    if(const auto* routed=impl->route(word,Impl::IdKind::word))
        return routed->session->engine->last_supply(routed->local,mask,variable,pass,pc);
auto& w=*impl->word_by_id(word);if(mpz_sgn(mask)<0||(mpz_sgn(mask)&&mpz_sizeinbase(mask,2)>w.width))throw std::invalid_argument("mask outside word width");if(!supply_finite(word,variable))throw std::invalid_argument("variable has an uncertified supplier");auto p=impl->finite(w);if(!p||!p->f->produced[variable]){pass=Z();pc=pending;return false;}auto result=impl->last_supply(*this,*p,copy(mask),variable);pass=result.pass;pc=result.pc;return pc!=pending;}
bool Engine::first_zero_analyzed_exact(std::size_t id,mpz_srcptr mask,std::size_t variable,Z& step){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->first_zero_analyzed_exact(routed->local,mask,variable,step);
    auto& base=impl->recipe(id);
    if(variable>=base.width)throw std::out_of_range("variable outside analysis width");
    if(mpz_sgn(mask)<0||(mpz_sgn(mask)&&mpz_sizeinbase(mask,2)>base.width))throw std::invalid_argument("mask outside analysis width");
    if(!tstbit(mask,variable)){step=Z();return true;}
    const auto& r=impl->runtime_recipe(base);
    const auto owner=r.owner(variable);
    if(owner.part==pending)return false;
    const auto& p=r.parts[owner.part];
    if(p.word->family==Family::pending_delta||p.word->family==Family::pending_call)
        throw std::invalid_argument("stop variable belongs to a pending component");
    Z input;
    for(std::size_t i=0;i<p.map.size();++i)if(!r.shared_sink(p.map[i])&&tstbit(mask,p.map[i]))setbit(input.v,i);
    return first_zero_exact(prepare_word(p.word->id),input.v,owner.local,step);
}
bool Engine::first_zero_known(std::size_t id,const Vector& values,std::size_t variable,Z& step){
    numeric_limit::check_state(values);
    return first_zero_known_from_state(id,values,variable,step);
}
bool Engine::first_zero_known_from_state(std::size_t id,const Vector& values,std::size_t variable,Z& step){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->first_zero_known_from_state(routed->local,values,variable,step);
    auto& base=impl->recipe(id);
    if(values.size()!=base.width)throw std::invalid_argument("input width mismatch");
    for(const auto& v:values)if(mpz_sgn(v.v)<0)throw std::invalid_argument("negative input");
    if(variable>=base.width)throw std::out_of_range("variable outside analysis width");
    if(zero(values[variable])){step=Z();return true;}
    const auto& r=impl->runtime_recipe(base);
    const auto owner=r.owner(variable);
    if(owner.part==pending)return false;
    const auto& p=r.parts[owner.part];
    auto& word=*p.word;
    if(word.nonrenewable||word.finitely_replenished)
        return impl->first_zero_events(*this,word,values,p.map,owner.local,step,r);
    if(word.resource()||word.reduction()||word.extension()){
        auto input=r.has_shared_sinks?Impl::gather_additive(r,p,values):Impl::gather_part(p,values);
        return impl->zero_word(*this,word,input,owner.local,step);
    }
    if(!word.supported())throw std::invalid_argument("stop variable belongs to a pending component");
    Z mask;
    if(word.guard&&word.prepared_id!=pending&&word.width<=64){
        const auto& guard=*word.guard;
        if(Impl::universal_never(guard.graph,&guard,owner.local))return false;
        std::uint64_t bits=0;
        for(std::size_t i=0;i<p.map.size();++i)bits|=std::uint64_t(!r.shared_sink(p.map[i])&&!zero(values[p.map[i]]))<<i;
        const auto dates=guard.graph.zero_times.find(owner.local);
        if(dates!=guard.graph.zero_times.end()){
            const auto known=dates->second.find(small_mask_key(bits));
            if(known!=dates->second.end()){
                if(known->second==pending)return false;
                step=size_number(known->second);
                return true;
            }
        }
        set64(mask,bits);
    }else for(std::size_t i=0;i<p.map.size();++i)if(!r.shared_sink(p.map[i])&&!zero(values[p.map[i]]))setbit(mask.v,i);
    return first_zero_exact(prepare_word(word.id),mask.v,owner.local,step);
}
std::optional<BoundedZero> Engine::first_zero_global(std::size_t id,const Vector& values,std::size_t variable){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->first_zero_global(routed->local,values,variable);

    auto& base=impl->recipe(id);if(values.size()!=base.width)throw std::invalid_argument("input width mismatch");
    for(const auto& value:values)if(mpz_sgn(value.v)<0)throw std::invalid_argument("negative input");
    if(variable>=base.width)throw std::out_of_range("variable outside analysis width");
    numeric_limit::check_state(values);
    BoundedZero answer;if(zero(values[variable])){answer.status=BoundedStatus::found;return answer;}
    const auto& r=impl->runtime_recipe(base);
    const auto owner=r.owner(variable);if(owner.part==pending){answer.status=BoundedStatus::never;return answer;}
    const auto& part=r.parts[owner.part];if(part.word->supported()){
        answer.status=first_zero_known_from_state(id,values,variable,answer.steps)?BoundedStatus::found:BoundedStatus::never;return answer;}
    if(part.word->calls){
        const auto& word=*part.word;
        if(word.deltas)return std::nullopt;
        if(Impl::hierarchy_root_blocked(part,values)||
           (!word.packed_chain&&!Impl::hierarchy_d0_consumes(word,owner.local)))
            return BoundedZero{BoundedStatus::never,{}};
        if(!word.single_root_call()){
            if(auto proof=impl->hierarchy_support_date(word,values,owner.local,nullptr,&part.map))return proof;
            return impl->hierarchy_mass_zero(part,values,owner.local);
        }
        // On return, either the timer is spent or the guard is zero.
        // With no later root operation, the call cannot run again.
        const Z once(1ul);
        auto boundary=first_zero_known_until_from_state(id,values,once.v,variable);
        if(boundary.status==BoundedStatus::found)return boundary;
        return BoundedZero{BoundedStatus::never,{}};
    }
    auto projected=r.has_shared_sinks?Impl::gather_additive(r,part,values):Impl::gather_part(part,values);
    if(auto quotient=impl->return_quotient_zero(*this,*part.word,projected,owner.local))return quotient;
    auto result=impl->with_generic(*part.word,[&](auto& program){
        return program.first_zero_global(projected,owner.local);
    });
    if(!result)return std::nullopt;
    if(result->status==l0::Status::up_to)throw std::logic_error("global first zero returned a bounded negative");
    answer.status=result->status==l0::Status::found?BoundedStatus::found:BoundedStatus::never;answer.steps=std::move(result->steps);return answer;
}
ExactEvaluation Engine::evaluate_analyzed(std::size_t id,const Vector& values,mpz_srcptr steps,std::size_t variable){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->evaluate_analyzed(routed->local,values,steps,variable);

    auto& base=impl->recipe(id);
    if(values.size()!=base.width)throw std::invalid_argument("input width mismatch");
    if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");
    for(const auto& v:values)if(mpz_sgn(v.v)<0)throw std::invalid_argument("negative input");
    if(variable>=base.width)throw std::out_of_range("variable outside analysis width");
    numeric_limit::check_state(values);
    ExactEvaluation out;out.steps=copy(steps);
    if(zero(values[variable])){out.values=values;out.steps=Z();out.has_first_zero=true;out.terminated=true;return out;}
    const auto& r=base.identity_part&&base.d0_complete&&mpz_cmp_ui(steps,1)==0?base:impl->runtime_recipe(base);
    const auto owner=r.owner(variable);
    if(r.identity_part&&r.d0_complete&&mpz_cmp_ui(steps,1)==0){
        auto& word=*r.parts.front().word;
        if(impl->cold_d0_pass(word)){
            out.values=Impl::run_cold_d0_pass(word,values);
            numeric_limit::check_state(out.values);
            if(zero(out.values[variable])){
                out.first_zero=out.steps;
                out.has_first_zero=out.terminated=true;
            }else if(owner.part!=pending){
                // The public exact API also reports known dates after T.
                out.has_first_zero=first_zero_known_from_state(id,values,variable,out.first_zero);
            }
            return out;
        }
    }
    if(r.has_calls){
        if(!mpz_sgn(steps)){out.values=values;return out;}
        std::size_t evaluated=pending;
        Vector ready;
        if(owner.part!=pending){
            const auto& part=r.parts[owner.part];
            if(part.word->calls){
                auto result=impl->run_hierarchy(*this,*part.word,Impl::gather_part(part,values),steps,owner.local);
                out.steps=std::move(result.steps);
                out.terminated=result.terminated;
                evaluated=owner.part;
                ready=std::move(result.values);
            }else if(!part.word->supported()){
                auto result=impl->evaluate_pending(*this,*part.word,Impl::gather_part(part,values),steps,owner.local);
                if(result.terminated)out.steps=result.steps;
                out.terminated=result.terminated;
                if(!mpz_cmp(out.steps.v,result.steps.v)){
                    evaluated=owner.part;
                    ready=std::move(result.values);
                }
            }else{
                auto date=first_zero_known_until_from_state(id,values,steps,variable);
                if(date.status==BoundedStatus::found){out.steps=std::move(date.steps);out.terminated=true;}
            }
        }
        if(out.terminated){out.has_first_zero=true;out.first_zero=out.steps;}
        out.values=impl->apply_total(*this,r,values,out.steps.v,evaluated,&ready);
        numeric_limit::check_state(out.values);
        return out;
    }
    if(!r.complete&&!mpz_sgn(steps)){
        if(owner.part==pending||r.parts[owner.part].word->supported())out.has_first_zero=first_zero_known_from_state(id,values,variable,out.first_zero);
        out.values=values;return out;
    }
    if(!r.complete&&owner.part!=pending&&!r.parts[owner.part].word->supported()){
        const auto& p=r.parts[owner.part];
        auto input=r.has_shared_sinks?Impl::gather_additive(r,p,values):Impl::gather_part(p,values);
        auto result=impl->evaluate_pending(*this,*p.word,std::move(input),steps,owner.local);
        out.steps=result.steps;out.terminated=result.terminated;
        out.has_first_zero=result.status==l0::Status::found;
        if(out.has_first_zero)out.first_zero=result.first_zero;
        out.values=impl->apply_total(*this,r,values,out.steps.v,owner.part,&result.values);
        numeric_limit::check_state(out.values);
        return out;
    }
    out.has_first_zero=first_zero_known_from_state(id,values,variable,out.first_zero);
    if(out.has_first_zero&&mpz_cmp(steps,out.first_zero.v)>=0){out.steps=out.first_zero;out.terminated=true;}
    if(r.d0_complete&&r.grouped&&r.width<=16&&mpz_cmp_ui(out.steps.v,1)==0){
        if(impl->console)impl->console->active=this;
        out.values=apply_short_d0_parts(id,values,out.steps.v);
    }else out.values=apply_analyzed(id,values,out.steps.v);
    return out;
}
BoundedZero Engine::first_zero_known_until(std::size_t id,const Vector& values,mpz_srcptr steps,std::size_t variable){
    numeric_limit::check_state(values);
    return first_zero_known_until_from_state(id,values,steps,variable);
}
BoundedZero Engine::first_zero_known_until_from_state(std::size_t id,const Vector& values,mpz_srcptr steps,std::size_t variable){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->first_zero_known_until_from_state(routed->local,values,steps,variable);

    auto& base=impl->recipe(id);
    if(values.size()!=base.width)throw std::invalid_argument("input width mismatch");
    if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");
    for(const auto& v:values)if(mpz_sgn(v.v)<0)throw std::invalid_argument("negative input");
    if(variable>=base.width)throw std::out_of_range("variable outside analysis width");
    BoundedZero out;
    if(zero(values[variable])){out.status=BoundedStatus::found;return out;}
    const auto& r=base.d0_complete&&mpz_cmp_ui(steps,1)==0?base:impl->runtime_recipe(base);
    const auto owner=r.owner(variable);
    if(owner.part==pending){out.status=BoundedStatus::never;return out;}
    if(!mpz_sgn(steps))return out;
    const auto& p=r.parts[owner.part];
    const auto& word=*p.word;
    if(word.packed_chain)
        return Impl::private_chain_date(static_cast<const ChainWord&>(word),p,values,steps,owner.local);
    Vector input;
    Z remaining;
    mpz_srcptr horizon=steps;
    unsigned long advanced=0;
    if(word.family==Family::uniform||word.family==Family::guarded){
        Z mask;
        std::uint64_t bits=0;
        if(word.width<=64){
            for(std::size_t i=0;i<p.map.size();++i)
                bits|=std::uint64_t(!r.shared_sink(p.map[i])&&!zero(values[p.map[i]]))<<i;
        }
        if(word.prepared_id!=pending){
            auto& handle=impl->handle(word.prepared_id);
            auto& graph=impl->graph(handle);
            if(!handle.guard&&impl->permutation_tail(*handle.core)){
                if(word.width<=64&&bits)set64(mask,bits);
                else if(word.width>64)for(std::size_t i=0;i<p.map.size();++i)
                    if(!r.shared_sink(p.map[i])&&!zero(values[p.map[i]]))setbit(mask.v,i);
                std::size_t date=0;
                if(!impl->permutation_zero(handle,mask.v,owner.local,date)){
                    out.status=BoundedStatus::never;return out;
                }
                if(compare_size(steps,date)>=0){
                    out.status=BoundedStatus::found;out.steps=size_number(date);
                }else out.steps=copy(steps);
                return out;
            }
            std::string key;
            if(word.width<=64)key=small_mask_key(bits);
            else{
                for(std::size_t i=0;i<p.map.size();++i)
                    if(!r.shared_sink(p.map[i])&&!zero(values[p.map[i]]))setbit(mask.v,i);
                key=mask_key(mask.v);
            }
            const auto stored=Impl::stored_zero(graph,key,owner.local);
            const auto node=stored?graph.nodes.end():graph.nodes.find(key);
            if(stored||node!=graph.nodes.end()){
                const bool positive=word.width<=64 ? (bits&(std::uint64_t{1}<<owner.local))!=0 :
                    tstbit(mask.v,owner.local);
                if(!positive){out.status=BoundedStatus::found;return out;}
                if(Impl::universal_never(graph,handle.guard.get(),owner.local)){
                    out.status=BoundedStatus::never;return out;
                }
                // Finite guarded plans still learn their own exact dates on a miss.
                const auto date=stored?stored:
                    (!handle.guard||(handle.guard->finite_checked&&!handle.guard->finite) ?
                        impl->read_cycle_zero(node->second,owner.local):std::nullopt);
                if(date){
                    if(*date==pending)out.status=BoundedStatus::never;
                    else if(compare_size(steps,*date)>=0){
                        out.status=BoundedStatus::found;out.steps=size_number(*date);
                    }else out.steps=copy(steps);
                    return out;
                }
                if(word.width<=64&&bits)set64(mask,bits);
                Z exact;
                if(!first_zero_exact(word.prepared_id,mask.v,owner.local,exact)){
                    out.status=BoundedStatus::never;return out;
                }
                if(mpz_cmp(exact.v,steps)<=0){out.status=BoundedStatus::found;out.steps=std::move(exact);return out;}
                out.steps=copy(steps);return out;
            }
        }
        if(word.width<=64&&word.rows().size()<=Impl::d0_scalar_rows){
            if(auto result=Impl::probe_d0_date(word,steps,bits,owner.local,advanced))return std::move(*result);
            if(bits)set64(mask,bits);
        }else{
            if(word.width<=64){if(bits)set64(mask,bits);}
            else if(zero(mask))for(std::size_t i=0;i<p.map.size();++i)
                if(!r.shared_sink(p.map[i])&&!zero(values[p.map[i]]))setbit(mask.v,i);
            if(auto result=Impl::probe_wide_d0_date(word,steps,mask,owner.local,advanced))
                return std::move(*result);
        }
        if(advanced){
            input.resize(word.width);
            for(std::size_t i=0;i<input.size();++i)if(tstbit(mask.v,i))mpz_set_ui(input[i].v,1);
            mpz_sub_ui(remaining.v,steps,advanced);
            horizon=remaining.v;
        }
    }

    if(auto projected=impl->projected_zero_until(word,values,p.map,steps,owner.local))return std::move(*projected);
    if(input.empty())input=r.has_shared_sinks?Impl::gather_additive(r,p,values):Impl::gather_part(p,values);
    if(word.calls){
        auto& plan=impl->hierarchy_plan(*p.word,impl->console.get());
        if(!impl->hierarchy_consumes(word,plan,0,word.events.size(),owner.local)){
            out.status=BoundedStatus::never;
            return out;
        }
        bool never=false;
        auto result=impl->run_hierarchy(*this,*p.word,std::move(input),steps,owner.local,true,true,&never);
        out.steps=std::move(result.steps);
        if(result.terminated)out.status=BoundedStatus::found;
        else if(never)out.status=BoundedStatus::never;
        return out;
    }
    if(mpz_cmp_ui(steps,256)>=0){
        if(auto quotient=impl->return_quotient_zero(*this,word,input,owner.local)){
            out=std::move(*quotient);
            if(out.status==BoundedStatus::found&&mpz_cmp(out.steps.v,steps)>0){
                out.status=BoundedStatus::up_to;
                out.steps=copy(steps);
            }
            return out;
        }
    }
    if(mpz_cmp_ui(horizon,64)>=0){
        const auto* extension=word.extension();
        if(extension&&extension->returns&&extension->returns->monomial){
            // Prefer a prepared generic reader and leave cold monomials alone.
            // A prior sparse miss can create a generic plan without a reader.
            const auto previous=impl->generic.find(word.id);
            if(previous==impl->generic.end()||(!previous->second->flat_available()&&
                    !previous->second->linear_depth()&&!previous->second->next_stage()&&
                    !previous->second->phase_kind()&&!previous->second->extended_depth(2)&&
                    !previous->second->extended_depth(3)))
                if(auto date=extension->returns->monomial->bounded_zero(input,horizon,owner.local))return std::move(*date);
        }
    }
    auto result=impl->with_generic(*p.word,[&](auto& program){
        return program.first_zero(input,horizon,owner.local);
    });
    impl->note_projected_zero(word,steps,owner.local,result);
    mpz_add_ui(out.steps.v,result.steps.v,advanced);
    out.status=result.status==l0::Status::found?BoundedStatus::found:
               result.status==l0::Status::never?BoundedStatus::never:BoundedStatus::up_to;
    return out;
}
ProjectionEvaluation Engine::evaluate_known(std::size_t id,const Vector& values,mpz_srcptr steps,std::size_t variable){
    if(const auto* routed=impl->route(id))
        return routed->session->engine->evaluate_known(routed->local,values,steps,variable);
if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");ProjectionEvaluation out;out.has_first_zero=first_zero_known(id,values,variable,out.first_zero);auto actual=copy(steps);if(out.has_first_zero&&mpz_cmp(steps,out.first_zero.v)>=0){actual=out.first_zero;out.terminated=true;}out.projection=apply_known(id,values,actual.v);return out;}

static Matrix describe_uniform_matrix(const Handle& handle, Vector* support = nullptr) {
    const auto width=handle.width;
    numeric_limit::check_matrix_cells(width);
    const auto& compact=handle.core->matrix;
    const auto& matrix=numeric_limit::check_matrix(compact,true,width*width-compact.a.size());
    if(handle.active.size()==width){
        if(support)*support=handle.core->columns;
        Matrix result;
        result.n=width;
        result.a=matrix.a;
        return result;
    }
    if(support)support->resize(width);
    auto result=blank(width);
    for(std::size_t i=0;i<matrix.n;++i)for(std::size_t j=0;j<matrix.n;++j){
        const auto& value=matrix.a[i*matrix.n+j];
        if(zero(value))continue;
        result.a[handle.active[i]*width+handle.active[j]]=value;
        if(support)setbit((*support)[handle.active[j]].v,handle.active[i]);
    }
    return result;
}

Prepared Engine::describe(std::size_t id)const {
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared)){
        auto result=routed->session->engine->describe(routed->local);
        result.id=id;
        return result;
    }

    const auto& h=impl->handle(id);
    Prepared result;result.id=id;result.width=h.width;result.active=h.active;
    if(h.guard){result.guarded=true;return result;}
    result.matrix_id=h.core->id;result.support_id=h.support->id;
    result.matrix=describe_uniform_matrix(h,&result.support);
    return result;
}
Vector Engine::apply(std::size_t id,const Vector& values,mpz_srcptr steps) {
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->apply(routed->local,values,steps);

    auto& h=impl->handle(id);
    if(values.size()!=h.width)throw std::invalid_argument("input width mismatch");
    if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");
    numeric_limit::check_state(values);
    if(!mpz_sgn(steps)){
        for(const auto& value:values)if(mpz_sgn(value.v)<0)throw std::invalid_argument("negative input");
        return values;
    }

    const bool small=h.width<=64;
    std::uint64_t bits=0;
    std::optional<Z> mask;
    if(small){
        for(std::size_t i=0;i<h.width;++i){
            const auto sign=mpz_sgn(values[i].v);
            if(sign<0)throw std::invalid_argument("negative input");
            bits|=std::uint64_t(sign>0)<<i;
        }
    }else{
        mask.emplace();
        for(std::size_t i=0;i<h.width;++i){
            const auto sign=mpz_sgn(values[i].v);
            if(sign<0)throw std::invalid_argument("negative input");
            if(sign)setbit(mask->v,i);
        }
    }
    const auto positive=small?bits!=0:!zero(*mask);
    const auto& full_mask=[&]()->const Z&{
        if(!mask){
            mask.emplace();
            if(bits)set64(*mask,bits);
        }
        return *mask;
    };
    if(!h.guard){
        if(!positive){impl->populate(h,full_mask());return Vector(h.width);}
        const bool onepass=h.core->matrix.n>=17&&mpz_cmp_ui(steps,1)==0;
        // The prepared scatter map and its numeric tail do not need a mask orbit.
        const bool scatter=h.core->scatter&&h.core->scatter->accepted;
        if(!onepass&&!scatter&&!impl->permutation_tail(*h.core)&&
           (!small||h.support->nodes.find(small_mask_key(bits))==h.support->nodes.end()))
            impl->populate(h,full_mask());
        if(h.active.size()==h.width)return checked_state(impl->apply_numeric(*h.core,values,steps));
        Vector compact;compact.reserve(h.active.size());
        for(auto i:h.active)compact.push_back(values[i]);
        auto result=impl->apply_numeric(*h.core,compact,steps);
        Vector out(h.width);
        for(std::size_t i=0;i<h.active.size();++i)out[h.active[i]]=std::move(result[i]);
        return checked_state(std::move(out));
    }
    if(!positive){impl->populate(h,full_mask());return Vector(h.width);}

    auto& guard=*h.guard;
    const auto find_leaf=[&](){
        return small?impl->numeric_guard_leaf(guard,bits):impl->guard_leaf(guard,full_mask().v);
    };
    if(mpz_cmp_ui(steps,1)==0)return checked_state(impl->apply_guard_leaf(guard,find_leaf(),values));
    if(small&&guard.finite_checked&&!guard.finite)
        if(auto* route=impl->known_guard_route(guard,bits))
            return impl->apply_guard_route(guard,*route->node,full_mask,values,steps,route);
    if(guard.finite){
        auto key=small?small_mask_key(bits):mask_key(full_mask().v);
        if(guard.finite->f->prefixes.find(key)!=guard.finite->f->prefixes.end()||
           guard.finite->f->fusions.find(key)!=guard.finite->f->fusions.end())
            return checked_state(impl->apply_finite(*this,*guard.finite,values,steps,full_mask()));
    }
    const auto leaf=find_leaf();
    if(impl->guard_invariant(guard,leaf))
        return checked_state(impl->apply_guard_numeric(*impl->guard_matrix(guard,leaf),values,steps));
    if(auto finite=impl->finite_guard(guard))return checked_state(impl->apply_finite(*this,*finite,values,steps,full_mask()));

    const auto& start=full_mask();
    const auto& node=impl->populate(h,start);
    auto* route=small?&impl->remember_guard_route(guard,bits,node):nullptr;
    return impl->apply_guard_route(guard,node,full_mask,values,steps,route);
}
Matrix Engine::power(std::size_t id,mpz_srcptr steps) {
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->power(routed->local,steps);

    auto& h=impl->handle(id);if(h.guard)throw std::invalid_argument("guarded power requires an input mask");if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");
    numeric_limit::check_matrix_cells(h.width);
    if(!mpz_sgn(steps))return *impl->unit_matrix(h.width);
    const auto p=impl->power(*h.core,steps);
    numeric_limit::check_matrix(*p,true,h.width*h.width-p->a.size());
    Matrix out=blank(h.width);
    for(std::size_t i=0;i<h.active.size();++i)for(std::size_t j=0;j<h.active.size();++j)
        out.a[h.active[i]*h.width+h.active[j]]=p->a[i*h.active.size()+j];
    return out;
}
Matrix Engine::matrix_for(std::size_t id,mpz_srcptr mask){
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->matrix_for(routed->local,mask);
    auto& h=impl->handle(id);
    Impl::valid_mask(h,mask);
    if(h.guard)return numeric_limit::check_matrix(impl->guard_matrix(*h.guard,mask)->matrix,true);
    return describe_uniform_matrix(h);
}
Matrix Engine::power_for(std::size_t id,mpz_srcptr mask,mpz_srcptr steps){
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->power_for(routed->local,mask,steps);
    auto& h=impl->handle(id);
    Impl::valid_mask(h,mask);
    if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");
    if(!h.guard)return power(id,steps);
    if(!mpz_sgn(steps))return identity(h.width);
    auto& g=*h.guard;
    auto key=std::make_pair(mask_key(mask),mask_key(steps));
    auto found=g.products.find(key);
    if(found!=g.products.end())return numeric_limit::check_matrix(found->second->matrix,true);
    auto leaf=impl->guard_leaf(g,mask);
    if(impl->guard_invariant(g,leaf))
        return numeric_limit::check_matrix(*impl->power(*impl->guard_matrix(g,mask,leaf),steps),true);
    if(auto finite=impl->finite_guard(g)){
        auto result=impl->power_finite(*this,*finite,copy(mask),steps);
        numeric_limit::check_matrix(result);
        return result;
    }
    auto& node=impl->populate(h,copy(mask));
    auto remaining=copy(steps),current=copy(mask);
    auto result=impl->intern(identity(h.width));
    auto segment=[&](std::size_t count){if(count){auto p=impl->guard_product(g,current,count);result=impl->product(p,result);for(std::size_t i=0;i<count;++i)current=g.graph.nodes.at(mask_key(current.v)).successor;mpz_sub(remaining.v,remaining.v,size_number(count).v);}};auto prefix=size_number(node.distance);
    if(mpz_cmp(remaining.v,prefix.v)<=0)segment(size_value(remaining));else{segment(node.distance);auto phase=g.graph.nodes.at(mask_key(current.v)).phase;auto period=node.cycle->states.size();auto suffix=phase?period-phase:0;if(mpz_cmp(remaining.v,size_number(suffix).v)<0)segment(size_value(remaining));else{segment(suffix);Z q,r,d=size_number(period);mpz_fdiv_qr(q.v,r.v,remaining.v,d.v);if(!zero(q)){auto cycle=impl->guard_product(g,node.cycle->states[0],period);result=impl->product(impl->intern(*impl->power(*cycle,q.v)),result);}if(!zero(r)){auto end=impl->guard_product(g,node.cycle->states[0],size_value(r));result=impl->product(end,result);}}}
    g.products[key]=result;
    impl->console_guard_changed(g);
    return numeric_limit::check_matrix(result->matrix,true);
}
Matrix Engine::initial_matrix(std::size_t id,mpz_srcptr mask) {
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->initial_matrix(routed->local,mask);

    auto& h=impl->handle(id);Impl::valid_mask(h,mask);auto start=copy(mask);const auto& node=impl->populate(h,start);
    if(h.guard)return numeric_limit::check_matrix(impl->guard_product(*h.guard,start,node.distance)->matrix,true);
    auto steps=size_number(node.distance);return power(id,steps.v);
}
Matrix Engine::cycle_matrix(std::size_t id,mpz_srcptr mask) {
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->cycle_matrix(routed->local,mask);

    auto& h=impl->handle(id);Impl::valid_mask(h,mask);auto start=copy(mask);const auto& node=impl->populate(h,start);
    if(h.guard)return numeric_limit::check_matrix(impl->guard_product(*h.guard,node.cycle->states[node.phase],node.cycle->states.size())->matrix,true);
    auto steps=size_number(node.cycle->states.size());return power(id,steps.v);
}
ActivitySupply Engine::activity_supply(std::size_t word,mpz_srcptr mask,std::size_t variable){
    if(const auto* routed=impl->route(word,Impl::IdKind::word))
        return routed->session->engine->activity_supply(routed->local,mask,variable);

    auto& calendar=impl->activity(*this,word);
    const auto count=calendar.cycle_entries()+calendar.supply_entries();
    auto supplied=calendar.last_supply(mask,variable);
    if(count!=calendar.cycle_entries()+calendar.supply_entries())impl->specialized_changed(*impl->word_by_id(word));
    ActivitySupply out;out.infinite=supplied.infinite;out.pass=size_number(supplied.steps);out.pc=supplied.pc;return out;
}
Z Engine::activity_cycle(std::size_t word,mpz_srcptr mask){
    if(const auto* routed=impl->route(word,Impl::IdKind::word))
        return routed->session->engine->activity_cycle(routed->local,mask);
    auto& calendar=impl->activity(*this,word);
    const auto count=calendar.cycle_entries();
    const auto& result=calendar.cycle_activity(mask);
    if(count!=calendar.cycle_entries())impl->specialized_changed(*impl->word_by_id(word));
    return result;
}
std::vector<std::size_t> Engine::finite_activity_rows(std::size_t word)const{
    if(const auto* routed=impl->route(word,Impl::IdKind::word))
        return routed->session->engine->finite_activity_rows(routed->local);
return pid_d0_activity::finite_pcs(impl->word_by_id(word)->rows());}
Route Engine::trajectory(std::size_t id,mpz_srcptr mask) {
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->trajectory(routed->local,mask);

    auto& h=impl->handle(id);Impl::valid_mask(h,mask);auto current=copy(mask);auto& s=impl->graph(h);auto* node=&impl->populate(h,current);
    Route r;r.prefix=node->distance;r.phase=node->phase;r.cycle=node->cycle->states;
    const auto length=node->distance+node->cycle->states.size();for(std::size_t i=0;i<length;++i){r.states.push_back(current);current=s.nodes.at(mask_key(current.v)).successor;}
    return r;
}
Z Engine::mask_after(std::size_t id,mpz_srcptr mask,mpz_srcptr steps) {
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->mask_after(routed->local,mask,steps);

    if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");
    auto& handle=impl->handle(id);Impl::valid_mask(handle,mask);
    if(!mpz_sgn(steps))return copy(mask);
    if(!handle.guard&&impl->permutation_tail(*handle.core))
        return impl->permutation_mask(handle,mask,steps);
    auto current=copy(mask);
    if(handle.guard){
        if(auto finite=impl->finite_guard(*handle.guard))
            return impl->mask_finite(*this,*finite,current,steps);
    }
    auto& support=impl->graph(handle);
    const auto& node=impl->populate(handle,current);
    if(compare_size(steps,node.distance)<0){
        const auto count=size_value(copy(steps));
        for(std::size_t i=0;i<count;++i)current=support.nodes.at(mask_key(current.v)).successor;
        return current;
    }
    if(node.cycle->states.size()==1)return node.cycle->states[0];
    Z remaining=copy(steps);
    subtract_size(remaining.v,remaining.v,node.distance);
    const auto phase=size_remainder(remaining.v,node.cycle->states.size());
    return node.cycle->states[(node.phase+phase)%node.cycle->states.size()];
}
bool Engine::first_zero(std::size_t id,mpz_srcptr mask,std::size_t variable,std::size_t& step){
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->first_zero(routed->local,mask,variable,step);

    auto& handle=impl->handle(id);
    if(variable>=handle.width)throw std::out_of_range("variable outside matrix width");
    Impl::valid_mask(handle,mask);
    if(!tstbit(mask,variable)){step=0;return true;}
    auto& graph=impl->graph(handle);
    if(Impl::universal_never(graph,handle.guard.get(),variable))return false;
    std::string initial;
    if(const auto known=Impl::cached_zero(graph,mask,variable,step,&initial))return known>0;
    if(!handle.guard){
        if(impl->permutation_tail(*handle.core))
            return impl->permutation_zero(handle,mask,variable,step);
        if(const auto known=impl->unlearned_ancestor_zero(graph,mask,variable,step,initial))return known>0;
    }
    if(handle.guard){
        if(auto finite=impl->finite_guard(*handle.guard)){
            Z date;
            if(!impl->zero_finite(*this,*finite,copy(mask),variable,date))return false;
            step=size_value(date);return true;
        }
    }
    return impl->walk_zero(handle,mask,variable,step,std::move(initial));
}
bool Engine::first_zero_exact(std::size_t id,mpz_srcptr mask,std::size_t variable,Z& step){
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->first_zero_exact(routed->local,mask,variable,step);

    std::size_t date=0;
    auto& handle=impl->handle(id);
    if(variable>=handle.width)throw std::out_of_range("variable outside matrix width");
    std::uint64_t small=0;
    if(GMP_NUMB_BITS==64&&handle.guard&&handle.width<=64){
        if(mpz_sgn(mask)<0||mpz_size(mask)>1)throw std::invalid_argument("mask outside matrix width");
        small=get64(mask);
        if(handle.width<64&&(small>>handle.width))throw std::invalid_argument("mask outside matrix width");
        if(!(small&(std::uint64_t{1}<<variable))){mpz_set_ui(step.v,0);return true;}
    }else{
        Impl::valid_mask(handle,mask);
        if(!tstbit(mask,variable)){mpz_set_ui(step.v,0);return true;}
    }
    auto& graph=impl->graph(handle);
    if(Impl::universal_never(graph,handle.guard.get(),variable))return false;
    std::string initial;
    if(const auto known=Impl::cached_zero(graph,mask,variable,date,&initial,small)){
        if(known<0)return false;
        if(date<=std::numeric_limits<unsigned long>::max())mpz_set_ui(step.v,static_cast<unsigned long>(date));
        else step=size_number(date);
        return true;
    }
    if(!handle.guard){
        if(impl->permutation_tail(*handle.core)){
            if(!impl->permutation_zero(handle,mask,variable,date))return false;
            step=size_number(date);return true;
        }
        if(const auto known=impl->unlearned_ancestor_zero(graph,mask,variable,date,initial)){
            if(known<0)return false;
            step=size_number(date);return true;
        }
    }
    if(handle.guard){
        if(auto finite=impl->finite_guard(*handle.guard))
            return impl->zero_finite(*this,*finite,copy(mask),variable,step);
    }
    if(small&&initial.empty()&&graph.nodes.size()>=64)initial=small_mask_key(small);
    const Node* resident=nullptr;
    if(const auto indexed=impl->phase_zero(graph,mask,variable,initial,resident)){
        if(*indexed==pending)return false;
        mpz_set_ui(step.v,static_cast<unsigned long>(*indexed));
        return true;
    }
    if(!impl->walk_zero_suffix(handle,graph,mask,variable,date,std::move(initial),resident))return false;
    step=size_number(date);return true;
}
ExactEvaluation Engine::evaluate_exact(std::size_t id,const Vector& values,mpz_srcptr steps,std::size_t variable){
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->evaluate_exact(routed->local,values,steps,variable);
auto& h=impl->handle(id);if(values.size()!=h.width)throw std::invalid_argument("input width mismatch");if(mpz_sgn(steps)<0)throw std::invalid_argument("negative steps");Z mask;for(std::size_t i=0;i<values.size();++i){if(mpz_sgn(values[i].v)<0)throw std::invalid_argument("negative input");if(!zero(values[i]))setbit(mask.v,i);}ExactEvaluation out;out.steps=copy(steps);out.has_first_zero=first_zero_exact(id,mask.v,variable,out.first_zero);if(out.has_first_zero&&mpz_cmp(steps,out.first_zero.v)>=0){out.steps=out.first_zero;out.terminated=true;}out.values=apply(id,values,out.steps.v);return out;}
Evaluation Engine::evaluate(std::size_t id,const Vector& values,mpz_srcptr steps,std::size_t variable) {
    if(const auto* routed=impl->route(id,Impl::IdKind::prepared))
        return routed->session->engine->evaluate(routed->local,values,steps,variable);

    auto& h=impl->handle(id);if(values.size()!=h.width)throw std::invalid_argument("input width mismatch");Z mask;for(std::size_t i=0;i<values.size();++i){if(mpz_sgn(values[i].v)<0)throw std::invalid_argument("negative input");if(mpz_sgn(values[i].v))setbit(mask.v,i);}
    Evaluation r;r.steps=copy(steps);r.has_first_zero=first_zero(id,mask.v,variable,r.first_zero);
    auto first=size_number(r.first_zero);if(r.has_first_zero&&mpz_cmp(steps,first.v)>=0){mpz_set(r.steps.v,first.v);r.terminated=true;}
    r.values=apply(id,values,r.steps.v);return r;
}
Stats Engine::own_stats()const{auto r=impl->counters;r.handles=impl->handles.size();r.matrices=impl->cores.size();r.supports=impl->supports.size();for(const auto& p:impl->supports)r.nodes+=p.second->nodes.size();r.guarded_programs=impl->guarded.size();r.words=impl->words.size();r.recipes=impl->recipes.size();for(const auto& p:impl->guarded){r.nodes+=p.second->graph.nodes.size();r.symbolic_states+=p.second->states.size();}for(const auto& w:impl->words)if(w->event_plan&&!w->event_plan->finite&&!w->event_plan->d){++r.event_plans;r.event_hits+=w->event_plan->answers.size();r.observations+=w->event_plan->observations.size();}for(const auto& w:impl->words)if(w->event_plan&&w->event_plan->finite){const auto& p=*w->event_plan;++r.finite_plans;r.finite_hits+=p.answers.size();r.finite_observations+=p.observations.size();r.finite_links+=p.f->links.size();r.finite_prefixes+=p.f->prefixes.size();for(const auto& item:p.f->supplies)r.finite_supplies+=item.second.size();r.finite_fusions+=p.f->fusions.size();for(const auto& item:p.f->zeros)r.finite_zeros+=item.second.size();}for(const auto& item:impl->cores)if(item.second->transient){++r.transient_plans;r.transient_rows+=item.second->transient->prefix.size();}for(const auto& w:impl->words)if(w->event_plan&&w->event_plan->d){const auto& p=*w->event_plan;++r.finite_delta_plans;r.finite_delta_hits+=p.answers.size();r.finite_delta_observations+=p.observations.size();r.finite_delta_projections+=p.d->transitions.size();r.finite_delta_endpoints+=p.d->endpoint_count;}r.finite_delta_operators=impl->delta_operators.size();r.gather_graphs=impl->gathers.size();r.resource_operators=impl->resource_operators.size();for(const auto& w:impl->words){if(w->resource()){++r.resources;r.resource_nodes+=w->resource()->nodes.size();}if(w->reduction()){++r.reductions;r.reduction_modes+=w->reduction()->modes.size();}}for(const auto& item:impl->generic){auto g=item.second->statistics();++r.generic_plans;r.generic_regions+=g.cache_regions;r.generic_cache_bytes+=g.cache_bytes;r.dynamic_queries+=g.dynamic_queries;r.dynamic_jumps+=g.dynamic_jumps;r.dynamic_proofs+=g.dynamic_proofs;}if(impl->generic_ledger){r.generic_ledger_nodes=impl->generic_ledger->nodes();r.generic_ledger_bytes=impl->generic_ledger->bytes();}return r;}

Stats Engine::stats_for(std::size_t analysis)const{
    if(const auto* routed=impl->route(analysis))
        return routed->session->engine->own_stats();
    impl->recipe(analysis);
    return own_stats();
}
Stats Engine::stats()const{
    auto total=own_stats();
    if(!impl->sessions)return total;
    using Field=std::size_t Stats::*;
    static constexpr Field fields[]={
        &Stats::handles, &Stats::matrices, &Stats::supports,
        &Stats::nodes, &Stats::successor_computations, &Stats::matrix_products,
        &Stats::power_hits, &Stats::power_misses, &Stats::compiles,
        &Stats::cook_hits, &Stats::guarded_programs, &Stats::symbolic_states,
        &Stats::symbolic_advances, &Stats::words, &Stats::recipes,
        &Stats::analysis_hits, &Stats::analyses, &Stats::word_hits,
        &Stats::word_compiles, &Stats::child_hits, &Stats::child_analyses,
        &Stats::child_body_hits, &Stats::event_plans, &Stats::event_searches,
        &Stats::event_hits, &Stats::event_cache_hits, &Stats::observations,
        &Stats::observation_hits, &Stats::finite_plans, &Stats::finite_hits,
        &Stats::finite_observations, &Stats::finite_links, &Stats::finite_prefixes,
        &Stats::finite_supplies, &Stats::transient_plans, &Stats::transient_rows,
        &Stats::finite_fusions, &Stats::finite_zeros, &Stats::gather_graphs,
        &Stats::finite_delta_plans, &Stats::finite_delta_hits, &Stats::finite_delta_observations,
        &Stats::finite_delta_projections, &Stats::finite_delta_operators, &Stats::finite_delta_endpoints,
        &Stats::resources, &Stats::resource_nodes, &Stats::resource_operators,
        &Stats::reductions, &Stats::reduction_modes, &Stats::generic_plans,
        &Stats::generic_regions, &Stats::generic_cache_bytes, &Stats::generic_ledger_nodes,
        &Stats::generic_ledger_bytes, &Stats::dynamic_queries, &Stats::dynamic_jumps,
        &Stats::dynamic_proofs,
    };
    for(const auto& session:impl->sessions->owners){
        const auto current=session->engine->own_stats();
        for(auto field:fields)total.*field+=current.*field;
    }
    return total;
}
std::size_t Engine::own_retained_bytes(bool seed_guards,EngineMemoryProfile* profile)const{
    const auto vector_bytes=[](const auto& items){
        return items.capacity()*sizeof(typename std::decay_t<decltype(items)>::value_type);
    };
    const auto map_bytes=[](const auto& items){
        return items.size()*(sizeof(typename std::decay_t<decltype(items)>::value_type)+sizeof(void*));
    };
    const auto hash_bytes=[&](const auto& items){
        return map_bytes(items)+(items.empty()?0:items.bucket_count()*sizeof(void*));
    };
    const auto strings=[&](const auto& items){
        auto bytes=hash_bytes(items);
        for(const auto& item:items)bytes+=item.first.size();
        return bytes;
    };
    const auto limbs=[](const Z& value){return mpz_size(value.v)*sizeof(mp_limb_t);};
    const auto integers=[&](const Vector& items){
        auto bytes=vector_bytes(items);
        for(const auto& value:items)bytes+=limbs(value);
        return bytes;
    };
    const auto indexes=hash_bytes(impl->cores)+hash_bytes(impl->supports)+hash_bytes(impl->products)
        +strings(impl->compiled)+strings(impl->guarded)
        +strings(impl->descriptors)+strings(impl->word_ids)+strings(impl->recipe_ids)
        +strings(impl->l0_compiled)+hash_bytes(impl->generic)+impl->child_body_bytes
        +(impl->child_body_ids.empty()?0:impl->child_body_ids.bucket_count()*sizeof(void*))
        +hash_bytes(impl->rank_recipes)+strings(impl->gathers)+strings(impl->delta_operators)
        +hash_bytes(impl->delta_certificates)+hash_bytes(impl->resource_operators);
    auto total=sizeof(Engine)+sizeof(Impl)+vector_bytes(impl->handles)+vector_bytes(impl->words)
        +vector_bytes(impl->recipes)+indexes;
    if(profile)profile->indexes+=indexes;
    auto activities=hash_bytes(impl->activities);
    for(const auto& item:impl->activities)activities+=item.second->retained_bytes();
    total+=activities;
    if(profile)profile->activities+=activities;
    if(impl->projected_stops){
        const auto& store=*impl->projected_stops;
        total+=sizeof(store)+map_bytes(store.plans);
        if(store.ledger)total+=store.ledger->bytes()+store.ledger->rejected_clock_bytes();
        for(const auto& entry:store.plans){
            const auto& plan=entry.second;
            total+=vector_bytes(plan.coordinates);
            if(plan.program)total+=sizeof(l0::Program)+plan.program->retained_bytes();
        }
    }
    if(impl->legacy_polynomials)
        total+=sizeof(LegacyIndex)+hash_bytes(*impl->legacy_polynomials);
    if(impl->small_polynomials)
        total+=sizeof(SmallIndex)+hash_bytes(*impl->small_polynomials);
#ifdef D0_SQLITE
    total+=vector_bytes(impl->foreign)+hash_bytes(impl->extra_matrices);
    for(const auto& entry:impl->foreign)
        total+=entry.key.size()+entry.value.size()+vector_bytes(entry.indices);
    for(const auto& matrix:impl->extra_matrices)total+=matrix.size();
#endif
    for(const auto& item:impl->rank_recipes){
        const auto& recipe=*item.second;
        total+=sizeof(recipe)+integers(recipe.u)+integers(recipe.v)+vector_bytes(recipe.us)+vector_bytes(recipe.vs);
    }
    for(const auto& item:impl->gathers){
        const auto& graph=*item.second;
        total+=sizeof(graph)+vector_bytes(graph.pred)+vector_bytes(graph.order)+vector_bytes(graph.starts)
            +(graph.cyclic.capacity()+7)/8;
    }
    for(const auto& item:impl->delta_certificates)total+=(item.second.capacity()+7)/8;
    std::unordered_set<const SparseRow*> operator_rows;
    for(const auto& item:impl->delta_operators){
        const auto& op=*item.second;
        total+=sizeof(op)+vector_bytes(op.rows);
        for(const auto& row:op.rows)if(operator_rows.insert(row.second.get()).second){
            total+=sizeof(SparseRow)+vector_bytes(*row.second);
            for(const auto& term:*row.second)total+=limbs(term.second);
        }
    }
    for(const auto& item:impl->resource_operators){
        const auto& op=*item.second;
        total+=sizeof(op)+Impl::console_rect_rows(op.debit)+vector_bytes(op.powers);
    }
    if(impl->projected_observers){
        const auto& store=*impl->projected_observers;
        total+=sizeof(store)+Impl::console_tree(store.readers)+store.row_bytes;
    }
    if(impl->child_guard_proofs){
        const auto& proofs=*impl->child_guard_proofs;
        total+=sizeof(proofs)+Impl::console_tree(proofs);
        for(const auto& item:proofs)if(item.second)total+=vector_bytes(item.second->rows);
    }
    if(impl->guard_cycles){
        total+=sizeof(GuardCycleCache);
        for(const auto& entry:impl->guard_cycles->entries)if(entry.plan)
            total+=Impl::guard_cycle_storage(*entry.plan);
    }
    if(impl->guard_paths)total+=sizeof(GuardPathCache);
    if(impl->cycle_zeros){
        const auto& readers=impl->cycle_zeros->rows;
        total+=sizeof(CycleZeros)+hash_bytes(readers);
        for(const auto& reader:readers)total+=reader.second.bit_bytes();
        if(const auto* group=impl->cycle_zeros->primary.get()){
            total+=sizeof(CycleZeroGroup)+vector_bytes(group->rows);
            for(const auto& reader:group->rows)total+=reader.bit_bytes();
        }
    }
    for(const auto& handle:impl->handles)total+=vector_bytes(handle.active);
    std::unordered_set<const Matrix*> matrices;
    for(const auto& item:impl->cores){
        const auto& core=*item.second;
        matrices.insert(&core.matrix);
        total+=sizeof(Core)+integers(core.matrix.a)+integers(core.rows)+integers(core.columns)
            +vector_bytes(core.squares)+vector_bytes(core.coefficients)+vector_bytes(core.cubic_coefficients)
            +limbs(core.trace)+limbs(core.second)+limbs(core.determinant);
        for(const auto& pair:core.coefficients)total+=limbs(pair.first)+limbs(pair.second);
        for(const auto& cubic:core.cubic_coefficients)for(const auto& value:cubic)total+=limbs(value);
    }
    const auto matrix_bytes=[&](const std::shared_ptr<const Matrix>& value){
        if(value&&matrices.emplace(value.get()).second)
            total+=Impl::console_power_matrix(value);
    };
    total+=hash_bytes(impl->identities);
    for(const auto& item:impl->identities)matrix_bytes(item.second);
    for(const auto& item:impl->cores){
        const auto& core=*item.second;
        for(const auto& square:core.squares)matrix_bytes(square);
        matrix_bytes(core.zero_power);
        if(core.powers){
            total+=sizeof(Core::PowerCache)+strings(*core.powers);
            for(const auto& entry:*core.powers)matrix_bytes(entry.second);
        }
        if(core.rank_factors){
            total+=sizeof(Core::RankCache)+strings(*core.rank_factors);
            for(const auto& entry:*core.rank_factors)total+=limbs(entry.second);
        }
        if(core.projection){
            total+=sizeof(ProjectionCache)+strings(core.projection->reaches)+strings(core.projection->plans);
            for(const auto& entry:core.projection->reaches)total+=entry.second.size();
            for(const auto& entry:core.projection->plans)total+=vector_bytes(entry.second.indices);
        }
        if(core.live)total+=sizeof(Plan)+vector_bytes(core.live->indices);
        if(core.transient)total+=sizeof(FixedTransient)+vector_bytes(core.transient->active)+Impl::console_rect_rows(core.transient->prefix);
        if(core.scatter){
            total+=sizeof(Scatter)+vector_bytes(core.scatter->squares)+map_bytes(core.scatter->powers);
            for(const auto& row:core.scatter->squares)total+=vector_bytes(row);
            for(const auto& power:core.scatter->powers)total+=vector_bytes(power.second);
        }
    }
    total+=hash_bytes(impl->small_powers);
    for(const auto& item:impl->small_powers){
        const auto& plan=*item.second;
        total+=sizeof(SmallPower)+integers(plan.modulus)+vector_bytes(plan.basis)+vector_bytes(plan.ladder);
        for(const auto& row:plan.ladder)total+=integers(row);
    }
    std::unordered_set<const Cycle*> cycles;
    const auto support_bytes=[&](const Support& support){
        total+=integers(support.rows)+strings(support.nodes)+hash_bytes(support.zero_times);
        if(support.ancestors){
            total+=sizeof(AncestorCache);
            if(const auto* compact=std::get_if<AncestorReaders<std::uint64_t>>(support.ancestors.get())){
                total+=hash_bytes(*compact);
                for(const auto& reader:*compact)total+=vector_bytes(reader.second);
            }else{
                const auto& wide=std::get<WideAncestorReaders>(*support.ancestors);
                total+=hash_bytes(wide.readers);
                for(const auto& reader:wide.readers)total+=integers(reader.second);
            }
        }
        for(const auto& dates:support.zero_times)total+=strings(dates.second);
        for(const auto& item:support.nodes){
            total+=limbs(item.second.successor);
            const auto& cycle=item.second.cycle;
            if(cycle&&cycles.emplace(cycle.get()).second)total+=sizeof(Cycle)+integers(cycle->states);
        }
    };
    for(const auto& item:impl->supports){total+=sizeof(Support);support_bytes(*item.second);}
    for(const auto& item:impl->guarded){
        auto& guard=*item.second;
        const auto bytes=Impl::console_guard_storage(guard);
        const auto instructions=vector_bytes(guard.program);
        total+=sizeof(GuardFlow)+instructions+bytes;
        if(profile)profile->instruction_rows+=instructions;
        if(seed_guards){
            guard.console_bytes=bytes;
            guard.console_memory_dirty=false;
        }
    }
    std::unordered_set<const ChainSyntax*> chains;
    std::unordered_set<const std::vector<Event>*> event_backings;
    for(const auto& word:impl->words){
        const auto instructions=vector_bytes(word->program), events=vector_bytes(word->events);
        total+=sizeof(Word)+instructions+events
            +vector_bytes(word->owned)+vector_bytes(word->parameters)+vector_bytes(word->call_spans)
            +map_bytes(word->children);
        if(profile){
            profile->instruction_rows+=instructions;
            profile->hierarchy_events+=events;
        }
        if(word->event_plan){
            const auto& plan=*word->event_plan;
            total+=Impl::console_event_storage(plan)+strings(plan.answers);
            for(const auto& entry:plan.answers)total+=limbs(entry.second.value);
        }
        if(word->resource()){
            const auto& nodes=word->resource()->nodes;
            total+=map_bytes(nodes);
            for(const auto& item:nodes){
                const auto& edge=item.second;
                total+=item.first.size()+limbs(edge.next);
                if(!edge.sparse)continue;
                const auto& sparse=*edge.sparse;
                total+=sizeof(sparse)+Impl::console_rect_rows(sparse.debit)+vector_bytes(sparse.state.rows);
                for(const auto& row:sparse.state.rows)if(operator_rows.insert(row.second.get()).second){
                    total+=sizeof(SparseRow)+vector_bytes(*row.second);
                    for(const auto& term:*row.second)total+=limbs(term.second);
                }
            }
        }
        for(const auto& child:word->children)total+=vector_bytes(child.second.map);
        if(word->packed_chain){
            const auto& chain=*static_cast<const ChainWord&>(*word).chain;
            total+=sizeof(ChainWord)-sizeof(Word);
            if(chains.emplace(&chain).second)total+=sizeof(ChainSyntax)+vector_bytes(chain.offsets);
        }
        if(word->event_view){
            const auto& view=*word->event_view;
            total+=sizeof(EventView)+vector_bytes(view.runs);
            if(event_backings.emplace(view.backing.get()).second){
                const auto backing=vector_bytes(*view.backing);
                total+=sizeof(std::vector<Event>)+backing;
                if(profile)profile->hierarchy_events+=backing;
            }
        }
        if(word->hierarchy){
            auto& plan=*word->hierarchy;
            const auto bytes=Impl::console_hierarchy_storage(plan);
            total+=bytes;
            if(seed_guards){
                plan.console_bytes=bytes;
                plan.console_memory_dirty=false;
            }
        }
    }
    for(const auto& recipe:impl->recipes){
        const auto bytes=Impl::recipe_storage(*recipe);
        total+=bytes;
        if(profile)profile->recipes+=bytes;
        if(recipe->additive_recipe)total+=Impl::recipe_storage(*recipe->additive_recipe);
    }
    if(impl->generic_ledger){
        total+=impl->generic_ledger->bytes()+impl->generic_ledger->rejected_clock_bytes();
        if(!impl->owns_ledger_base)total-=impl->generic_ledger->base_bytes();
    }
#ifdef D0_SQLITE
    if(impl->ledger_snapshot)total+=impl->ledger_snapshot->retained_bytes();
#endif
    for(const auto& item:impl->generic)total+=sizeof(l0::Program)+item.second->retained_bytes();
    if(impl->hierarchy_date_slices)total+=impl->hierarchy_date_slices->bytes();
    if(impl->hierarchy_support_orbits){
        total+=sizeof(Impl::SupportOrbits)+Impl::console_tree(*impl->hierarchy_support_orbits);
        for(const auto& item:*impl->hierarchy_support_orbits)total+=vector_bytes(item.second);
    }
    total+=impl->return_quotient_bytes;
    if(impl->sessions){
        const auto& sessions=*impl->sessions;
        total+=sizeof(Impl::Sessions)+vector_bytes(sessions.owners)+strings(sessions.roots);
        for(const auto& table:sessions.ids)total+=vector_bytes(table);
        for(const auto& session:sessions.owners){
            total+=sizeof(Impl::Session);
            for(const auto& table:session->ids)total+=hash_bytes(table);
        }
    }
    // The console maintains its own running estimate. Inspect checkpoint metadata
    // only for an explicit retained-memory query, without seeding its counters.
    if(!seed_guards){
        const auto checkpoint_bytes=[&](const Impl::ConsoleCache& cache){
            const auto storage=[&](const auto& items){
                using Items=std::decay_t<decltype(items)>;
                if constexpr(std::is_same_v<Items,std::vector<typename Items::value_type>>)
                    return vector_bytes(items);
                else
                    return hash_bytes(items)+(items.empty()&&items.bucket_count()>1
                        ?items.bucket_count()*sizeof(void*):0);
            };
            auto bytes=sizeof(cache)+storage(cache.stored_bindings)+vector_bytes(cache.memory_guards)
                +vector_bytes(cache.memory_hierarchy)+vector_bytes(cache.recovery_matrices)
                +vector_bytes(cache.recovery_supports);
            for(const auto& binding:cache.stored_bindings)bytes+=binding.first.size();
            std::apply([&](const auto&... items){((bytes+=storage(items)),...);},
                       Impl::ConsoleCache::pending_facts(cache));
            for(const auto& item:cache.events)bytes+=storage(item.second);
            for(const auto& item:cache.children)bytes+=vector_bytes(item.second);
#ifdef D0_SQLITE
            if(cache.confirmed_guard)bytes+=cache.confirmed_guard->bytes();
            if(cache.legacy_representatives)bytes+=sizeof(*cache.legacy_representatives)+storage(*cache.legacy_representatives);
            if(cache.small_representatives)bytes+=sizeof(*cache.small_representatives)+storage(*cache.small_representatives);
#endif
            return bytes;
        };
        if(impl->console)total+=checkpoint_bytes(*impl->console);
        if(impl->service_checkpoint)total+=checkpoint_bytes(*impl->service_checkpoint);
    }
    return total;
}
std::size_t Engine::retained_bytes()const{
    auto bytes=own_retained_bytes();
    if(impl->sessions)for(const auto& session:impl->sessions->owners)
        bytes+=session->engine->own_retained_bytes();
    return bytes;
}
EngineMemoryProfile Engine::memory_profile()const{
    EngineMemoryProfile profile;
    profile.retained=own_retained_bytes(false,&profile);
    if(impl->sessions)for(const auto& session:impl->sessions->owners)
        profile.retained+=session->engine->own_retained_bytes(false,&profile);
    return profile;
}
void Engine::track_console_cache(bool persist){
    if(impl->console)return;
    auto state=std::make_unique<Impl::ConsoleCache>();
    state->persist=persist;
    state->complete_manifest=persist&&empty();
    state->active=this;
    state->saved_ledger=impl->generic_ledger&&impl->generic_ledger->has_shared_base()&&!impl->needs_ledger_profile;
    state->increase(own_retained_bytes(true)+sizeof(Impl::ConsoleCache));
    impl->console=std::move(state);
}
void Engine::track_recovery_cache(bool preserve_guard_preparation){
    if(impl->console&&impl->console->recovery)return;
    track_console_cache(true);
    impl->console->recovery=true;
    impl->console->persist=true;
    auto& cache=*impl->console;
    cache.preserve_guard_preparation=preserve_guard_preparation;
    cache.full_checkpoint=!empty();
    cache.recovery_matrices.resize(impl->cores.size());
    for(const auto& entry:impl->cores)
        cache.recovery_matrices[entry.second->id]=&entry.second->matrix;
    cache.recovery_supports.resize(impl->supports.size());
    for(const auto& entry:impl->supports)
        cache.recovery_supports[entry.second->id]=entry.second.get();
    cache.increase(Impl::console_vector(cache.recovery_matrices)+Impl::console_vector(cache.recovery_supports));
}
void Engine::require_console_checkpoint(){
    track_console_cache(true);
    impl->console->persist=true;
    impl->console->require_snapshot();
}
std::size_t Engine::console_retained_bytes(){
    if(!impl->console)return retained_bytes();
    auto& state=*impl->console;
    auto& owner=*state.active;
    auto& current=*owner.impl->console;
    if(current.full_memory){
        ++state.stats.memory_walks;
        current.recount(owner.own_retained_bytes(true)+sizeof(Impl::ConsoleCache));
#ifdef D0_SQLITE
        if(current.confirmed_guard)current.increase(current.confirmed_guard->bytes());
#endif
    }else{
        for(auto* guard:current.memory_guards){
            ++state.stats.guard_memory_walks;
            const auto bytes=Impl::console_guard_storage(*guard);
            if(bytes>=guard->console_bytes)current.increase(bytes-guard->console_bytes);
            else current.decrease(guard->console_bytes-bytes);
            guard->console_bytes=bytes;
            guard->console_memory_dirty=false;
        }
        for(auto* plan:current.memory_hierarchy){
            const auto bytes=Impl::console_hierarchy_storage(*plan);
            if(bytes>=plan->console_bytes)current.increase(bytes-plan->console_bytes);
            else current.decrease(plan->console_bytes-bytes);
            plan->console_bytes=bytes;
            plan->console_memory_dirty=false;
        }
    }
    current.memory_guards.clear();
    current.memory_hierarchy.clear();
    return state.bytes;
}
ConsoleCacheStats Engine::console_cache_stats()const noexcept{
    return impl->console?impl->console->stats:ConsoleCacheStats{};
}

bool Engine::console_checkpoint_pending()const noexcept{
    const auto* state=impl->console.get();
    if(!state||!state->persist)return true;
    const auto& owner=*state->active->impl;
    const auto& changes=*owner.console;
    if(changes.saved_generation!=state->database_generation||changes.changed()||
        (changes.recovery_baseline_pending&&!state->database))return true;
    const auto* ledger=owner.generic_ledger.get();
    return changes.ledger_changed(ledger,ledger?ledger->local_proof_count():0);
}

#ifdef D0_SQLITE
namespace {
using Blob=std::string;
struct Writer {
    Blob data;
    void u(std::uint64_t x){do{auto b=static_cast<unsigned char>(x&127);x>>=7;data.push_back(static_cast<char>(b|(x?128:0)));}while(x);}
    void n(mpz_srcptr x){if(mpz_sgn(x)<0)throw std::invalid_argument("negative unsigned cache integer");auto count=mpz_sgn(x)?(mpz_sizeinbase(x,2)+7)/8:0;u(count);const auto start=data.size();data.resize(start+count);if(count)mpz_export(&data[start],&count,-1,1,0,0,x);}
    void s(mpz_srcptr x){Z z;mpz_mul_2exp(z.v,x,1);if(mpz_sgn(z.v)<0){mpz_neg(z.v,z.v);mpz_sub_ui(z.v,z.v,1);}n(z.v);}
    void fixed(std::uint64_t x,unsigned bytes){for(unsigned i=0;i<bytes;++i){data.push_back(static_cast<char>(x&255));x>>=8;}}
};
struct Reader {
    std::string_view data;std::size_t at=0;
    explicit Reader(std::string_view b):data(b){}
    std::uint64_t u(){std::uint64_t out=0;unsigned shift=0,count=0,b;do{if(at==data.size()||shift>63)throw InvalidCacheData("truncated/overflow cache varint");b=static_cast<unsigned char>(data[at++]);if(shift==63&&(b&127)>1)throw InvalidCacheData("overflow cache varint");out|=static_cast<std::uint64_t>(b&127)<<shift;shift+=7;++count;}while(b&128);if(count>1&&!(b&127))throw InvalidCacheData("noncanonical cache varint");return out;}
    std::size_t size(){auto x=u();if(x>std::numeric_limits<std::size_t>::max())throw std::length_error("cache size overflow");return static_cast<std::size_t>(x);}
    std::size_t left()const{return data.size()-at;}
    std::size_t items(std::size_t minimum=1,std::size_t trailer=0,std::size_t maximum=pending){
        const auto count=size();
        if(trailer>left()||count>(left()-trailer)/minimum||count>maximum)
            throw InvalidCacheData("invalid cache item count");
        return count;
    }
    std::string_view magnitude(){
        const auto count=size();
        if(count>left()||(count&&data[at+count-1]=='\0'))throw InvalidCacheData("invalid cache magnitude");
        const auto bytes=data.substr(at,count);at+=count;return bytes;
    }
    Z n(){const auto bytes=magnitude();Z z;if(!bytes.empty())mpz_import(z.v,bytes.size(),-1,1,0,0,bytes.data());return z;}
    Z s(){auto z=n();if(mpz_odd_p(z.v)){mpz_add_ui(z.v,z.v,1);mpz_fdiv_q_2exp(z.v,z.v,1);mpz_neg(z.v,z.v);}else mpz_fdiv_q_2exp(z.v,z.v,1);return z;}
    std::uint64_t fixed(unsigned count){if(count>data.size()-at)throw InvalidCacheData("truncated cache word");std::uint64_t x=0;for(unsigned i=0;i<count;++i)x|=static_cast<std::uint64_t>(static_cast<unsigned char>(data[at++]))<<(i*8);return x;}
    void end(){if(at!=data.size())throw InvalidCacheData("trailing cache bytes");}
};
static void write_tree(Writer& w,const Tree& t){if(t.kind==0){w.u(0);return;}if(t.kind==3){w.u(3);w.u(t.items.size());for(const auto& v:t.items)write_tree(w,v);return;}if(mpz_sgn(t.value.v)>=0){w.u(1);w.n(t.value.v);}else{w.u(2);Z z;mpz_neg(z.v,t.value.v);mpz_sub_ui(z.v,z.v,1);w.n(z.v);}}
static Blob tree_blob(const Tree& tree){Writer w;write_tree(w,tree);return w.data;}
struct GuardWriter : Writer {
    void group(std::size_t size){u(3);u(size);}
    void integer(const Z& value){u(1);n(value.v);}
    void integer(std::size_t value){
        unsigned bytes=0;
        for(auto rest=value;rest;rest>>=8)++bytes;
        u(1);u(bytes);fixed(value,bytes);
    }
    void optional(std::size_t value){if(value==pending)u(0);else integer(value);}
    // Mask keys already hold the minimal little-endian magnitude.
    void mask(const std::string& key){u(1);u(key.size());data+=key;}
};
static Blob word_blob(const Word& word){
    GuardWriter out;
    const auto row=[&](const pid_row& value){
        out.group(3);
        for(unsigned role=0;role<3;++role){
            out.group(value.size[role]);
            for(unsigned i=0;i<value.size[role];++i)
                out.integer(static_cast<std::size_t>(value.variable[role][i]));
        }
    };
    out.group(3);
    out.integer(std::size_t{1});
    out.integer(word.width);
    if(word.calls){
        out.group(word.event_count());
        for(std::size_t pc=0;pc<word.event_count();++pc){
            const auto event=word.event_at(pc);
            out.group(2);
            out.integer(static_cast<std::size_t>(event.kind));
            if(event.kind==2)out.u(0);
            else row(event.row);
        }
    }else{
        out.group(word.rows().size());
        for(const auto& item:word.rows())row(item);
    }
    return std::move(out.data);
}
template<class MatrixId>
static Blob write_guard(const GuardFlow& g,MatrixId matrix_id,std::size_t prior_size=0){
    GuardWriter out;
    if(prior_size)out.data.reserve(prior_size);
    out.group(11);
    out.integer(std::size_t{1});
    out.optional(g.root);
    out.group(g.rows.size());
    for(const auto& rows:g.rows){
        out.group(rows.size());
        for(const auto& row:rows){
            out.group(row->size());
            for(const auto& term:*row){out.group(2);out.integer(term.first);out.integer(term.second);}
        }
    }
    out.group(g.facts.size());
    for(const auto& facts:g.facts){
        out.group(3);
        out.integer(facts.zeros);
        out.group(facts.positive.size());
        for(const auto& mask:facts.positive)out.integer(mask);
        out.group(facts.negative.size());
        for(const auto& masks:facts.negative){out.group(2);out.integer(masks.first);out.integer(masks.second);}
    }
    out.group(g.states.size());
    for(const auto& state:g.states){
        out.group(7);
        out.integer(state.pc);out.integer(state.rows);out.integer(state.facts);
        out.optional(state.children[0]);out.optional(state.children[1]);
        if(state.matrix)out.integer(matrix_id(state.matrix->matrix));else out.u(0);
        out.optional(state.certificate<0?pending:static_cast<std::size_t>(state.certificate));
    }
    out.group(g.resolved.size());
    for(const auto& resolved:g.resolved){out.group(2);out.mask(resolved.first);out.integer(resolved.second);}

    std::unordered_map<const Cycle*,std::size_t> cycle_ids;
    std::vector<const Cycle*> cycles;
    for(const auto& item:g.graph.nodes){
        const auto* cycle=item.second.cycle.get();
        if(cycle_ids.emplace(cycle,cycles.size()).second)cycles.push_back(cycle);
    }
    out.group(cycles.size());
    for(const auto* cycle:cycles){
        out.group(cycle->states.size());
        for(const auto& mask:cycle->states)out.integer(mask);
    }
    out.group(g.graph.nodes.size());
    for(const auto& item:g.graph.nodes){
        const auto& node=item.second;
        out.group(5);out.mask(item.first);out.integer(node.successor);out.integer(node.distance);
        out.integer(cycle_ids.at(node.cycle.get()));out.integer(node.phase);
    }
    std::size_t zero_count=0;
    for(const auto& answers:g.graph.zero_times)zero_count+=answers.second.size();
    out.group(zero_count);
    for(const auto& answers:g.graph.zero_times)
        for(const auto& answer:answers.second){
            out.group(3);out.mask(answer.first);out.integer(answers.first);out.optional(answer.second);
        }
    out.group(g.products.size());
    for(const auto& product:g.products){
        out.group(3);out.mask(product.first.first);out.mask(product.first.second);
        out.integer(matrix_id(product.second->matrix));
    }
    out.group(g.aliases.size());
    for(const auto& alias:g.aliases){
        const auto& key=alias.first;
        out.group(4);
        out.integer(key.pc);out.integer(key.rows);out.integer(key.facts);
        out.integer(alias.second);
    }
    return std::move(out.data);
}
static Tree read_tree(Reader& r,unsigned depth=0){if(depth>32)throw std::invalid_argument("guarded tree nesting overflow");auto code=r.u();if(code==0)return Tree();if(code==1)return Tree(r.n());if(code==2){auto z=r.n();mpz_add_ui(z.v,z.v,1);mpz_neg(z.v,z.v);return Tree(z);}if(code!=3)throw std::invalid_argument("invalid guarded tree tag");auto count=r.size();if(count>r.data.size()-r.at)throw InvalidCacheData("truncated guarded tuple");std::vector<Tree> items;items.reserve(count);for(std::size_t i=0;i<count;++i)items.push_back(read_tree(r,depth+1));return Tree(std::move(items));}
static Tree read_tree(std::string_view b){Reader r(b);auto t=read_tree(r);r.end();return t;}
using ReaderRecipe=l0::Program::ReaderSelector;
static ReaderRecipe reader_recipe(const Tree& tree){
    const auto& f=fields(tree,3);
    const auto stage=tree_size(f[0]),depth=tree_size(f[1]),kind=tree_size(f[2]);
    if(!stage||stage>l0::next_stages||!kind||kind>3||
       (stage==4?depth!=3:depth<1||depth>(stage>=5?3u:2u))||
       ((stage==1||stage==3||stage>=5)&&kind!=3))
        throw std::invalid_argument("invalid SQLite L0 reader selector");
    return {stage,depth,kind};
}
static Tree reader_recipe_tree(const ReaderRecipe& recipe){
    return tuple({Tree(recipe[0]),Tree(recipe[1]),Tree(recipe[2])});
}
static bool reader_extension(const Tree& extension){
    const auto& f=fields(extension,5);
    return tree_size(f[0])||tree_size(f[3])||tree_size(f[4]);
}
// Attach the optional reader to the declarative snapshot before verification.
static bool attach_cached_reader(Tree& tree,const ReaderRecipe& recipe){
    const auto& fields_at_root=fields(tree);
    if(fields_at_root.empty())throw std::invalid_argument("empty L0 generic snapshot");
    auto& top=tree.items;
    auto version=tree_size(top[0]);
    if(version==7){
        const auto legacy=reader_recipe(fields(tree,8)[7]);
        if(legacy<=recipe)return false;
        top[7]=reader_recipe_tree(recipe);
        return true;
    }
    const Tree zero(std::size_t(0)),empty(std::vector<Tree>{});
    if(version==1||version==2){
        fields(tree,version+4);
        if(version==1){
            const auto leaves=fields(top[3]).size();
            top[0]=Tree(std::size_t(2));
            top.emplace_back(std::vector<Tree>(leaves,zero));
        }
        tree=tuple({Tree(std::size_t(4)),std::move(tree),tuple({zero}),
                    tuple({Tree(std::size_t(1)),empty,empty,empty}),tuple({zero})});
        version=4;
    }else if(version>=3&&version<=6){
        fields(tree,version+1);
        if(version==3){top.push_back(tuple({zero}));version=4;}
    }else throw std::invalid_argument("invalid L0 generic snapshot version");
    if(version==5&&!tree_size(fields(top[5],1)[0]))
        throw std::invalid_argument("invalid L0 linear snapshot depth");
    if(version==6&&!reader_extension(top[6]))
        throw std::invalid_argument("empty L0 extension snapshot");
    if(version==4)top.push_back(tuple({zero}));
    if(version<=5)top.push_back(tuple({zero,zero,empty,zero,zero}));
    top.push_back(reader_recipe_tree(recipe));
    top[0]=Tree(std::size_t(7));
    return true;
}
static l0::Limits generic_profile(Blob& data,std::size_t width,const std::optional<ReaderRecipe>& recipe){
    auto tree=read_tree(data);
    if(recipe&&attach_cached_reader(tree,*recipe))data=tree_blob(tree);
    const auto& top=fields(tree);
    if(top.empty())throw std::invalid_argument("empty L0 generic snapshot");
    const auto version=tree_size(top[0]);
    const Tree& numeric=version>=3&&version<=7?fields(tree,version+1)[1]:tree;
    const auto& nf=fields(numeric);
    if(nf.size()<3)throw std::invalid_argument("invalid L0 numeric snapshot");
    const auto& p=fields(nf[2],6);l0::Limits out;
    out.regions=tree_size(p[0]);out.cache_bytes=tree_size(p[1]);out.matrix_cells=tree_size(p[2]);
    out.coefficient_bits=tree_size(p[3]);out.work=tree_size(p[4]);out.cycle_states=tree_size(p[5]);
    out.matrix_width=width;return out;
}
static Blob merge_generic_proofs(const Blob& left,const Blob& right){
    return l0::Ledger::merge_states(left,right);
}
static Tree small_vector_tree(const Vector& values){std::vector<Tree> out;out.reserve(values.size());for(const auto& value:values)out.emplace_back(value);return Tree(std::move(out));}
static Vector small_vector(const Tree& tree,std::size_t n){Vector out;for(const auto& value:fields(tree,n)){if(value.kind!=1)throw std::invalid_argument("invalid small-power integer");out.push_back(value.value);}return out;}
static std::vector<Vector> small_ladder(const Tree& tree,const Vector& modulus,const std::vector<Vector>* known=nullptr){
    std::vector<Vector> out;for(const auto& row:fields(tree))out.push_back(small_vector(row,modulus.size()));
    if(modulus.empty()||modulus.size()>16||(modulus.size()==1&&!out.empty())||(modulus.size()>1&&out.empty()))throw std::invalid_argument("invalid small-power square identity");
    if(modulus.size()==1)return out;
    const auto common=known?std::min(known->size(),out.size()):0;
    for(std::size_t i=0;i<common;++i)if(!small_power::detail::same((*known)[i],out[i]))throw std::invalid_argument("conflicting shared small-power prefix");
    if(!common&&!small_power::detail::same(out[0],small_power::detail::unit(modulus.size(),1)))throw std::invalid_argument("invalid small-power first square");
    for(std::size_t i=std::max<std::size_t>(1,common);i<out.size();++i)if(!small_power::detail::same(small_power::square_mod(out[i-1],modulus),out[i]))throw std::invalid_argument("invalid small-power square identity");
    return out;
}
static Tree merge_small_power(const Tree& left,const Tree& right){
    const auto& a=fields(left,4);const auto& b=fields(right,4);
    const auto version=tree_size(a[0]);if((version!=1&&version!=2)||tree_size(b[0])!=version)throw std::invalid_argument("invalid small-power version");
    const auto n=fields(a[1]).size();auto modulus=small_vector(a[1],n);
    if((version==1&&(n<4||n>6))||(version==2&&(!n||n>16)))throw std::invalid_argument("invalid small-power degree");
    for(unsigned i=0;i<3;++i)if(tree_blob(a[i])!=tree_blob(b[i]))throw std::invalid_argument("conflicting small-power basis");
    for(const auto& id:fields(a[2],n))if(!tree_size(id))throw std::invalid_argument("invalid small-power basis reference");
    const auto& x=fields(a[3]);const auto& y=fields(b[3]);
    for(std::size_t i=0;i<std::min(x.size(),y.size());++i)if(tree_blob(x[i])!=tree_blob(y[i]))throw std::invalid_argument("conflicting small-power ladder");
    const auto& longer=x.size()>=y.size()?left:right;
    small_ladder(fields(longer,4)[3],modulus);return longer;
}
static Blob natural(mpz_srcptr z){Writer w;w.n(z);return w.data;}
static Blob uint_blob(std::uint64_t x){Writer w;w.u(x);return w.data;}
static Blob encode_matrix(const Matrix& m){
    bool all_zero=true,is_identity=true,binary=true;std::size_t bits=0,nnz=0;
    for(std::size_t i=0;i<m.a.size();++i){const auto& z=m.a[i];if(mpz_sgn(z.v)<0)throw std::invalid_argument("negative cache matrix");if(!zero(z)){all_zero=false;++nnz;bits=std::max(bits,mpz_sizeinbase(z.v,2));}if(!zero(z)&&!one(z))binary=false;if(i/m.n==i%m.n?!one(z):!zero(z))is_identity=false;}
    Writer dense;dense.u(m.n);if(all_zero){dense.u(0);return dense.data;}if(is_identity){dense.u(1);return dense.data;}
    unsigned bytes=0,code=2;if(!binary){bytes=bits<=8?1:bits<=16?2:bits<=32?4:bits<=64?8:0;code=bytes==1?3:bytes==2?4:bytes==4?5:bytes==8?6:7;}dense.u(code);
    if(binary){const auto start=dense.data.size();dense.data.resize(start+(m.a.size()+7)/8,'\0');for(std::size_t i=0;i<m.a.size();++i)if(!zero(m.a[i]))dense.data[start+i/8]=static_cast<char>(static_cast<unsigned char>(dense.data[start+i/8])|(1u<<(i%8)));}
    else for(const auto& z:m.a)if(bytes)dense.fixed(get64(z),bytes);else dense.n(z.v);
    Writer sparse;sparse.u(m.n);sparse.u(8);sparse.u(nnz);std::size_t previous=0;bool first=true;
    for(std::size_t i=0;i<m.a.size();++i)if(!zero(m.a[i])){sparse.u(first?i:i-previous-1);sparse.n(m.a[i].v);previous=i;first=false;}
    return sparse.data.size()<dense.data.size()?sparse.data:dense.data;
}
// Compact zero and identity records can expand independently of their payload.
// Use the same structural ceiling as d0_binary, even under a different query quota.
static std::size_t restore_matrix_cells(std::size_t width){
    constexpr std::size_t max_cells=std::size_t{1}<<22;
    if(width&&width>max_cells/width)throw std::invalid_argument("cache matrix dimensions exceed restore limit");
    return width*width;
}
static void check_packed_bits(const Reader& r,std::size_t cells){
    if(r.left()!=(cells+7)/8)throw InvalidCacheData("invalid binary cache length");
    if(cells%8&&static_cast<unsigned char>(r.data.back())>>(cells%8))
        throw InvalidCacheData("nonzero binary cache padding");
}
static std::size_t cache_varint_bytes(std::size_t value){
    std::size_t size=1;
    for(;value>=128;value>>=7)++size;
    return size;
}
struct MatrixWireLayout {
    std::size_t width,cells;
    std::size_t count=0,next=0,maximum_bytes=0,sparse_bytes=0,natural_bytes=0;
    bool binary=true,diagonal=true;

    void see(std::size_t position,std::size_t bytes,bool unit){
        ++count;
        maximum_bytes=std::max(maximum_bytes,bytes);
        binary&=unit;
        diagonal=diagonal&&unit&&position%(width+1)==0;
        const auto natural=cache_varint_bytes(bytes)+bytes;
        natural_bytes+=natural;
        sparse_bytes+=cache_varint_bytes(position-next)+natural;
        next=position+1;
    }
    void see(std::size_t position,std::string_view bytes){
        if(!bytes.empty())see(position,bytes.size(),bytes.size()==1&&bytes[0]=='\1');
    }
    void check(std::uint64_t code)const{
        std::uint64_t expected=0;
        if(count){
            if(binary&&count==width&&diagonal)expected=1;
            else{
                const auto bytes=maximum_bytes<=1?1u:maximum_bytes<=2?2u:maximum_bytes<=4?4u:8u;
                expected=binary?2:maximum_bytes>8?7:bytes==1?3:bytes==2?4:bytes==4?5:6;
                const auto dense=binary?(cells+7)/8:expected==7?cells-count+natural_bytes:cells*bytes;
                if(cache_varint_bytes(count)+sparse_bytes<dense)expected=8;
            }
        }
        if(code!=expected)throw InvalidCacheData("noncanonical cache matrix");
    }
};
static void check_sparse_terms(Reader r,std::size_t cells,bool binary,MatrixWireLayout* layout=nullptr){
    const auto count=r.items(3,0,cells);
    std::size_t next=0;
    for(std::size_t i=0;i<count;++i){
        const auto gap=r.size();
        if(gap>=cells-next)throw InvalidCacheData("cache sparse position out of range");
        const auto bytes=r.magnitude();
        if(bytes.empty()||(binary&&bytes!=std::string_view("\x01",1)))
            throw InvalidCacheData("invalid sparse cache coefficient");
        if(layout)layout->see(next+gap,bytes);
        next+=gap+1;
    }
    r.end();
}
static Matrix decode_matrix(std::string_view data){
    Reader r(data);
    const auto width=r.size(),cells=restore_matrix_cells(width);
    const auto code=r.u();
    MatrixWireLayout layout{width,cells};
    unsigned bytes=0;
    if(code<=1){
        r.end();
        if(code==1&&!width)throw InvalidCacheData("noncanonical cache identity");
    }else if(code==2){
        check_packed_bits(r,cells);
    }else if(code<=6){
        bytes=1u<<static_cast<unsigned>(code-3);
        if(r.left()!=cells*bytes)throw InvalidCacheData("invalid fixed cache matrix length");
    }else if(code==7){
        if(cells>r.left())throw InvalidCacheData("truncated cache magnitude matrix");
        auto check=r;
        for(std::size_t i=0;i<cells;++i)layout.see(i,check.magnitude());
        check.end();
        layout.check(code);
    }else if(code==8){
        check_sparse_terms(r,cells,false,&layout);
        layout.check(code);
    }else throw std::invalid_argument("unknown cache matrix code");
    Matrix result=blank(width);
    if(code==0)return result;
    if(code==1){
        for(std::size_t i=0;i<width;++i)mpz_set_ui(result.a[i*width+i].v,1);
        return result;
    }
    if(code==2){
        for(std::size_t i=0;i<cells;++i)
            if(static_cast<unsigned char>(data[r.at+i/8])&(1u<<(i%8))){
                layout.see(i,1,true);
                mpz_set_ui(result.a[i].v,1);
            }
        layout.check(code);
    }else if(bytes){
        for(std::size_t i=0;i<cells;++i){
            const auto value=r.fixed(bytes);
            if(!value)continue;
            unsigned size=1;
            for(auto high=value>>8;high;high>>=8)++size;
            layout.see(i,size,value==1);
            set64(result.a[i],value);
        }
        layout.check(code);
    }else if(code==7){
        for(auto& z:result.a)z=r.n();
    }else{
        const auto count=r.size();
        std::size_t next=0;
        for(std::size_t i=0;i<count;++i){
            const auto position=next+r.size();
            result.a[position]=r.n();
            next=position+1;
        }
    }
    return result;
}
static Blob fingerprint(std::string_view data){std::uint64_t hash=UINT64_C(14695981039346656037);for(unsigned char c:data){hash^=c;hash*=UINT64_C(1099511628211);}Writer w;w.fixed(hash,8);return w.data;}
static std::size_t support_cells(std::size_t width){
    if(width&&width>pending/width)throw std::length_error("support width overflow");
    return width*width;
}
template<class GetMask>
static Blob encode_support(std::size_t width,const GetMask& get,bool columns=false){
    const auto cells=support_cells(width);
    const auto bytes=cells/8+(cells%8!=0);
    std::size_t count=0;
    bool identity=true;
    for(std::size_t i=0;i<width;++i){
        const auto& mask=get(i);
        if(mpz_sgn(mask.v)<0||(!zero(mask)&&mpz_sizeinbase(mask.v,2)>width))
            throw std::invalid_argument("cached support mask outside width");
        const auto ones=mpz_popcount(mask.v);
        count+=static_cast<std::size_t>(ones);
        identity&=ones==1&&tstbit(mask.v,i);
    }
    Writer out;
    out.u(width);
    if(!count||identity){
        out.u(count?1:0);
        return std::move(out.data);
    }
    const auto positions=[&](const auto& add){
        for(std::size_t i=0;i<width;++i)
            for(auto bit=mpz_scan1(get(i).v,0);bit!=std::numeric_limits<mp_bitcnt_t>::max();
                bit=mpz_scan1(get(i).v,bit+1)){
                const auto j=static_cast<std::size_t>(bit);
                add(columns?j*width+i:i*width+j);
            }
    };
    if(count<=(bytes-1)/3){
        Writer values;values.u(count);
        std::size_t next=0;
        const auto write=[&](std::size_t at){
            values.u(at-next);values.u(1);values.u(1);next=at+1;
        };
        if(columns){
            std::vector<std::size_t> sparse;
            sparse.reserve(count);
            positions([&](std::size_t at){sparse.push_back(at);});
            std::sort(sparse.begin(),sparse.end());
            for(auto at:sparse)write(at);
        }else positions(write);
        if(values.data.size()<bytes){
            out.u(8);out.data+=values.data;return std::move(out.data);
        }
    }
    out.u(2);
    const auto begin=out.data.size();
    out.data.append(bytes,'\0');
    positions([&](std::size_t at){
        auto& value=out.data[begin+at/8];
        value=static_cast<char>(static_cast<unsigned char>(value)|(1u<<(at%8)));
    });
    return std::move(out.data);
}
static Blob support_blob(const Support& support){
    return encode_support(support.n,[&](std::size_t i)->const Z&{return support.rows[i];});
}
static Vector decode_support(const Blob& data){
    Reader reader(data);
    const auto width=reader.size(),cells=restore_matrix_cells(width);
    const auto code=reader.u();
    const auto bytes=cells/8+(cells%8!=0);
    MatrixWireLayout layout{width,cells};
    if(code<=1){
        reader.end();
        if(code==1&&!width)throw InvalidCacheData("noncanonical cached support");
    }else if(code==2)check_packed_bits(reader,cells);
    else if(code==8){
        check_sparse_terms(reader,cells,true,&layout);
        layout.check(code);
    }
    else throw std::invalid_argument("nonbinary cached support");
    Vector rows(width);
    if(code==0)return rows;
    if(code==1){
        for(std::size_t i=0;i<width;++i)setbit(rows[i].v,i);
        return rows;
    }
    else if(code==2){
        if(cells%8==0&&width%8==0){
            const auto stride=width/8;
            for(std::size_t i=0;i<width;++i)
                mpz_import(rows[i].v,stride,-1,1,0,0,data.data()+reader.at+i*stride);
        }else for(std::size_t i=0;i<bytes;++i){
            auto value=static_cast<unsigned char>(data[reader.at+i]);
            for(unsigned bit=0;value;++bit,value>>=1)if(value&1){
                const auto at=i*8+bit;
                if(at>=cells)throw InvalidCacheData("nonzero binary support padding");
                setbit(rows[at/width].v,at%width);
            }
        }
        reader.at+=bytes;
        std::size_t count=0;
        bool identity=true;
        for(std::size_t i=0;i<width;++i){
            const auto ones=static_cast<std::size_t>(mpz_popcount(rows[i].v));
            count+=ones;
            identity=identity&&ones==1&&tstbit(rows[i].v,i);
        }
        if(!count||identity)throw InvalidCacheData("noncanonical cached support");
        if(1+3*count<bytes){
            for(std::size_t i=0;i<width;++i)
                for(auto bit=mpz_scan1(rows[i].v,0);bit!=std::numeric_limits<mp_bitcnt_t>::max();
                    bit=mpz_scan1(rows[i].v,bit+1))layout.see(i*width+static_cast<std::size_t>(bit),1,true);
            layout.check(code);
        }
    }else if(code==8){
        const auto count=reader.size();
        std::size_t next=0;
        for(std::size_t i=0;i<count;++i){
            const auto gap=reader.size();
            if(gap>=cells-next||reader.u()!=1||reader.u()!=1)
                throw InvalidCacheData("invalid sparse support position/value");
            const auto at=next+gap;
            setbit(rows[at/width].v,at%width);
            next=at+1;
        }
    }else if(code!=0)throw std::invalid_argument("nonbinary cached support");
    reader.end();
    return rows;
}
static Blob coefficients(const Vector& values){Writer w;w.u(values.size());for(const auto& z:values){w.u(1);w.s(z.v);}return w.data;}
static bool diagonal_coefficients(const Core& core){
    for(std::size_t i=0;i<core.rows.size();++i)
        if(mpz_popcount(core.rows[i].v)!=static_cast<unsigned>(tstbit(core.rows[i].v,i)))return false;
    return true;
}
static void validate_scalar_coefficient(const Core& core,const Z& exponent,const Z& value,bool complete){
    if(!complete||mpz_sgn(value.v)<0||(core.matrix.n!=1&&!core.rank_one))
        throw InvalidCacheData("invalid cached scalar coefficient");
    if(core.matrix.n==1){
        if((zero(exponent)&&!one(value))||(one(exponent)&&mpz_cmp(value.v,core.matrix.a[0].v)))
            throw InvalidCacheData("cached base power coefficient disagrees");
    }else if(diagonal_coefficients(core)&&(zero(exponent)||zero(value))){
        throw InvalidCacheData("invalid cached rank-one diagonal coefficient");
    }
}
struct StoredCoefficient {
    unsigned role;
    std::vector<std::optional<Z>> values;
};
static StoredCoefficient stored_coefficient(const Blob& blob,const Core& core,const Z& exponent){
    Reader r(blob);
    const auto role=r.u();
    const auto width=core.matrix.n;
    if(role>3||(role>=2&&role!=width))throw InvalidCacheData("invalid cached coefficient role");
    const auto expected=role==1?width:role?static_cast<std::size_t>(role):1u;
    if(r.items(1,0,expected)!=expected)throw InvalidCacheData("invalid cached coefficient count");
    StoredCoefficient result{static_cast<unsigned>(role),{}};
    result.values.reserve(expected);
    for(std::size_t i=0;i<expected;++i){
        const auto present=r.u();
        if(present==1)result.values.emplace_back(r.s());
        else if(!present&&role==1)result.values.emplace_back();
        else throw InvalidCacheData("invalid cached coefficient presence");
    }
    r.end();
    if(!role)validate_scalar_coefficient(core,exponent,*result.values[0],true);
    return result;
}
static std::vector<std::optional<Z>> diagonal_factors(StoredCoefficient record,const Core& core){
    if(record.role==1)return std::move(record.values);
    const auto width=core.matrix.n;
    if(!record.role&&width==1)return std::move(record.values);
    const auto& v=record.values;
    std::vector<std::optional<Z>> factors;
    factors.reserve(width);
    for(std::size_t i=0;i<width;++i){
        const auto& base=core.matrix.a[i*width+i];
        Z factor;
        if(record.role==3){
            mpz_mul(factor.v,v[2]->v,base.v);
            mpz_add(factor.v,factor.v,v[1]->v);
            mpz_mul(factor.v,factor.v,base.v);
            mpz_add(factor.v,factor.v,v[0]->v);
        }else{
            mpz_mul(factor.v,v[0]->v,base.v);
            if(record.role==2)mpz_add(factor.v,factor.v,v[1]->v);
        }
        factors.emplace_back(std::move(factor));
    }
    return factors;
}
static Blob merge_coefficient(const Core& core,const Blob& key,const Blob& old,const Blob& next){
    Reader reader(key);
    const auto exponent=reader.n();
    reader.end();
    auto left=stored_coefficient(old,core,exponent),right=stored_coefficient(next,core,exponent);
    if(!diagonal_coefficients(core))throw std::invalid_argument("conflicting cached coefficients");
    const auto old_role=left.role,new_role=right.role;
    auto previous=diagonal_factors(std::move(left),core),incoming=diagonal_factors(std::move(right),core);
    Writer out;
    out.u(1);
    out.u(previous.size());
    bool added=false;
    for(std::size_t i=0;i<previous.size();++i){
        const auto& a=previous[i];
        const auto& b=incoming[i];
        if((a&&mpz_sgn(a->v)<0)||(b&&mpz_sgn(b->v)<0))
            throw InvalidCacheData("negative cached diagonal coefficient");
        if(a&&b&&mpz_cmp(a->v,b->v))throw std::invalid_argument("conflicting cached diagonal coefficient");
        const auto& known=a?a:b;
        added=added||(!a&&b);
        out.u(known.has_value());
        if(known)out.s(known->v);
    }
    // Keep the reusable GMP scalar whenever it agrees with all known factors.
    if(!old_role)return old;
    if(!new_role)return next;
    return added?out.data:old;
}
static Vector read_coefficients(Reader& r,bool& complete,std::size_t maximum){
    const auto count=r.items(1,0,maximum);
    Vector out(count);
    complete=true;
    for(auto& z:out){
        const auto present=r.u();
        if(present==1)z=r.s();
        else if(present==0)complete=false;
        else throw std::invalid_argument("invalid coefficient presence");
    }
    return out;
}
static bool sqlite_transient(int result)noexcept{
    const auto code=result&0xff;
    return code==SQLITE_BUSY||code==SQLITE_LOCKED;
}
static bool sqlite_write_denied(int result)noexcept{
    const auto code=result&0xff;
    return code==SQLITE_READONLY||code==SQLITE_PERM||code==SQLITE_AUTH;
}
static bool sqlite_checkpoint_blocked(int result)noexcept{
    const auto code=result&0xff;
    return code==SQLITE_FULL||code==SQLITE_ABORT||result==SQLITE_CONSTRAINT_TRIGGER;
}

class SqliteBusy:public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};
struct SqlRetry {
    using Clock=std::chrono::steady_clock;
    Clock::time_point until=Clock::time_point::min();
    unsigned failures=0;

    void check()const{
        if(Clock::now()<until)throw SqliteBusy("SQLite database is locked (retry delayed)");
    }
    void failed()noexcept{
        const auto delay=std::min(250u,25u<<std::min(failures,4u));
        failures=std::min(4u,failures+1);
        until=Clock::now()+std::chrono::milliseconds(delay);
    }
    void confirmed()noexcept{*this=SqlRetry{};}
};
class Sql {
    std::vector<sqlite3_stmt*> idle;
    bool retain_statements;
    bool write_access;
    SqlRetry* retry;
public:
    sqlite3* db=nullptr;
    bool selected_ready=false;
    bool write_denied=false;
    Sql(const std::string& path,bool write,bool reuse=false,bool create=true,SqlRetry* pressure=nullptr):
        retain_statements(reuse),write_access(write),retry(pressure){
        int flags=write?(SQLITE_OPEN_READWRITE|(create?SQLITE_OPEN_CREATE:0)):SQLITE_OPEN_READONLY;
        const char* vfs=nullptr;
#ifdef D0_WEB
        const bool opfs=path==PID_OPFS_PATH;
        if(opfs){
            vfs=PID_OPFS_VFS;
            // Selection may need to recover a hot rollback journal.
            if(!write)flags=SQLITE_OPEN_READWRITE;
        }
#endif
        int rc=sqlite3_open_v2(path.c_str(),&db,flags,vfs);
        if(rc!=SQLITE_OK){
            if((rc&0xff)==SQLITE_NOMEM){
                if(db)sqlite3_close(db);
                db=nullptr;
                throw std::bad_alloc();
            }
            std::string message=db?sqlite3_errmsg(db):"cannot open SQLite cache";
            if(db)sqlite3_close(db);
            db=nullptr;
            if(sqlite_transient(rc)){
                if(retry)retry->failed();
                throw SqliteBusy(message);
            }
            if(write_access&&sqlite_write_denied(rc))throw SqliteWriteDenied(message);
            if(write_access&&sqlite_checkpoint_blocked(rc))throw SqliteCheckpointBlocked(message);
            throw std::runtime_error(message);
        }
        sqlite3_busy_timeout(db,retry?10:5000);
        try{
#ifdef D0_WEB
            if(opfs&&write)exec("PRAGMA journal_mode=TRUNCATE;PRAGMA synchronous=FULL;PRAGMA temp_store=MEMORY");
#endif
            if(reuse)idle.reserve(40);
        }catch(...){sqlite3_close(db);throw;}
    }
    ~Sql(){clear_statements();if(db)sqlite3_close(db);}
    Sql(const Sql&)=delete;
    Sql& operator=(const Sql&)=delete;
    void clear_statements()noexcept{
        for(auto* statement:idle)sqlite3_finalize(statement);
        idle.clear();
    }
    sqlite3_stmt* prepare(const char* query){
        for(auto at=idle.begin();at!=idle.end();++at){
            auto* statement=*at;
            if(std::strcmp(sqlite3_sql(statement),query)==0){
                *at=idle.back();idle.pop_back();return statement;
            }
        }
        sqlite3_stmt* statement=nullptr;
        check(sqlite3_prepare_v2(db,query,-1,&statement,nullptr));
        return statement;
    }
    void release(sqlite3_stmt* statement)noexcept{
        if(retain_statements&&idle.size()<40&&sqlite3_reset(statement)==SQLITE_OK&&
           sqlite3_clear_bindings(statement)==SQLITE_OK){
            idle.push_back(statement);
        }else sqlite3_finalize(statement);
    }
    void rollback()noexcept{
        if(!sqlite3_get_autocommit(db))sqlite3_exec(db,"ROLLBACK",nullptr,nullptr,nullptr);
    }
    void check(int rc){
        if(rc!=SQLITE_OK){
            if((rc&0xff)==SQLITE_NOMEM)throw std::bad_alloc();
            if(sqlite_transient(rc)){
                if(retry)retry->failed();
                throw SqliteBusy(sqlite3_errmsg(db));
            }
            if(write_access&&sqlite_write_denied(rc)){
                write_denied=true;
                throw SqliteWriteDenied(sqlite3_errmsg(db));
            }
            if(write_access&&sqlite_checkpoint_blocked(sqlite3_extended_errcode(db)))
                throw SqliteCheckpointBlocked(sqlite3_errmsg(db));
            throw std::runtime_error(sqlite3_errmsg(db));
        }
    }
    void confirmed()noexcept{if(retry)retry->confirmed();}
    void exec(const char* sql){check(sqlite3_exec(db,sql,nullptr,nullptr,nullptr));}
    void create_selection_tables(){
        exec("CREATE TEMP TABLE IF NOT EXISTS selected_programs(key BLOB PRIMARY KEY) WITHOUT ROWID;"
             "CREATE TEMP TABLE IF NOT EXISTS selected_objects(id INTEGER PRIMARY KEY)");
    }
    void prepare_selection(){
        if(!selected_ready){create_selection_tables();selected_ready=true;}
    }
    void clear_selection(){
        exec("DELETE FROM temp.selected_programs;DELETE FROM temp.selected_objects");
    }
};
struct Transaction {
    Sql& sql;
    Transaction(Sql& sql,const char* begin):sql(sql){
        if(!sqlite3_get_autocommit(sql.db))throw std::logic_error("SQLite connection already in a transaction");
        sql.exec(begin);
    }
    ~Transaction(){sql.rollback();}
};
struct Statement {
    Sql& sql;sqlite3_stmt* p=nullptr;
    Statement(Sql& s,const char* query):sql(s),p(s.prepare(query)){}
    ~Statement(){sql.release(p);}
    Statement(const Statement&)=delete;
    Statement& operator=(const Statement&)=delete;
    void reset(){sql.check(sqlite3_reset(p));sql.check(sqlite3_clear_bindings(p));}
    void blob(int i,const Blob& b){sql.check(sqlite3_bind_blob64(p,i,b.data(),b.size(),SQLITE_TRANSIENT));}
    struct Bindings {
        Statement& statement;
        explicit Bindings(Statement& stmt):statement(stmt){}
        Bindings(const Bindings&)=delete;
        ~Bindings(){
            sqlite3_reset(statement.p);
            sqlite3_clear_bindings(statement.p);
        }
        void blob(int i,const Blob& b){
            statement.sql.check(sqlite3_bind_blob64(statement.p,i,b.data(),b.size(),SQLITE_STATIC));
        }
    };
    void text(int i,const Blob& b){sql.check(sqlite3_bind_text64(p,i,b.data(),b.size(),SQLITE_TRANSIENT,SQLITE_UTF8));}
    void id(int i,sqlite3_int64 x){sql.check(sqlite3_bind_int64(p,i,x));}
    int step(){int rc=sqlite3_step(p);if(rc!=SQLITE_ROW&&rc!=SQLITE_DONE)sql.check(rc);return rc;}
    sqlite3_int64 id(int i){if(sqlite3_column_type(p,i)!=SQLITE_INTEGER)throw InvalidCacheData("noninteger cache identifier");return sqlite3_column_int64(p,i);}
    // SQLite owns this buffer until the next step/reset, or conversion of the column.
    std::string_view blob_view(int i){
        const auto* data=static_cast<const char*>(sqlite3_column_blob(p,i));
        const auto size=sqlite3_column_bytes(p,i);
        return size?std::string_view(data,static_cast<std::size_t>(size)):std::string_view();
    }
    Blob blob(int i){return Blob(blob_view(i));}
    std::string_view cache_blob(int i){
        if(sqlite3_column_type(p,i)!=SQLITE_BLOB)throw InvalidCacheData("non-BLOB cache field");
        const auto value=blob_view(i);
        if(value.empty()&&(sqlite3_errcode(sql.db)&0xff)==SQLITE_NOMEM)throw std::bad_alloc();
        return value;
    }
    bool blob_equals(int i,const Blob& value){
        const auto* data=sqlite3_column_blob(p,i);
        const auto count=static_cast<std::size_t>(sqlite3_column_bytes(p,i));
        return count==value.size()&&(!count||std::memcmp(data,value.data(),count)==0);
    }
};
static void check_object_hash(Statement& row,int hash,int data){
    if(sqlite3_column_type(row.p,hash)!=SQLITE_BLOB||sqlite3_column_type(row.p,data)!=SQLITE_BLOB||
       row.blob_view(hash)!=fingerprint(row.blob_view(data)))
        throw InvalidCacheData("invalid cache object hash");
}
static const char* reader_lookup_sql="SELECT value FROM l0_runtime WHERE key='reader:v1:'||?1";
static std::optional<ReaderRecipe> load_cached_reader(Statement& lookup,sqlite3_int64 owner){
    lookup.id(1,owner);
    std::optional<ReaderRecipe> recipe;
    if(lookup.step()==SQLITE_ROW){
        if(sqlite3_column_type(lookup.p,0)!=SQLITE_BLOB)
            throw std::invalid_argument("expected an L0 reader BLOB");
        recipe=reader_recipe(read_tree(lookup.blob(0)));
    }
    lookup.reset();
    return recipe;
}
static const char* schema="CREATE TABLE IF NOT EXISTS d0_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;CREATE TABLE IF NOT EXISTS d0_objects(id INTEGER PRIMARY KEY,kind INTEGER NOT NULL,hash BLOB NOT NULL,data BLOB NOT NULL);CREATE INDEX IF NOT EXISTS d0_object_hash ON d0_objects(kind,hash);CREATE TABLE IF NOT EXISTS d0_entries(owner INTEGER NOT NULL,slot INTEGER NOT NULL,key BLOB NOT NULL,value BLOB NOT NULL,PRIMARY KEY(owner,slot,key)) WITHOUT ROWID;CREATE TABLE IF NOT EXISTS d0_programs(key BLOB PRIMARY KEY,value INTEGER NOT NULL) WITHOUT ROWID;CREATE TABLE IF NOT EXISTS d0_guard_programs(key BLOB PRIMARY KEY,value INTEGER NOT NULL) WITHOUT ROWID;CREATE TABLE IF NOT EXISTS l0_programs(key BLOB PRIMARY KEY,value INTEGER NOT NULL) WITHOUT ROWID;CREATE TABLE IF NOT EXISTS l0_runtime(key TEXT PRIMARY KEY,value BLOB NOT NULL) WITHOUT ROWID;";
static void gate(Sql& sql,bool create){
    Statement tables(sql,"SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'");tables.step();auto count=tables.id(0);
    if(!count&&create){sql.exec(schema);sql.exec("INSERT INTO d0_meta VALUES('format','pid-d0-sqlite-v1'),('enumeration','pid-tree-v1')");return;}
    Statement meta(sql,"SELECT key,value FROM d0_meta");bool format=false,enumeration=false;while(meta.step()==SQLITE_ROW){auto key=meta.blob(0),value=meta.blob(1);if(key=="format")format=value=="pid-d0-sqlite-v1"||value=="pid-d0-sqlite-v2"||value=="pid-d0-sqlite-v3";if(key=="enumeration")enumeration=value=="pid-tree-v1";}if(!format||!enumeration)throw std::invalid_argument("incompatible D0 SQLite format/enumeration");if(create)sql.exec(schema);
}
static Tree merge_scatter(const Tree& old,const Tree& next){const auto& a=fields(old,4);const auto& b=fields(next,4);if(tree_size(a[0])!=1||tree_size(b[0])!=1||tree_blob(a[1])!=tree_blob(b[1]))throw std::invalid_argument("conflicting scatter descriptor");const auto& sa=fields(a[2]);const auto& sb=fields(b[2]);for(std::size_t i=0;i<std::min(sa.size(),sb.size());++i)if(tree_blob(sa[i])!=tree_blob(sb[i]))throw std::invalid_argument("conflicting scatter square");std::map<std::size_t,Tree> powers;for(const auto* set:{&a[3],&b[3]})for(const auto& entry:fields(*set)){const auto& pair=fields(entry,2);auto t=tree_size(pair[0]);auto old_power=powers.find(t);if(old_power!=powers.end()&&tree_blob(old_power->second)!=tree_blob(pair[1]))throw std::invalid_argument("conflicting scatter power");powers[t]=pair[1];}std::vector<Tree> out;for(const auto& item:powers)out.push_back(tuple({Tree(item.first),item.second}));return tuple({a[0],a[1],sa.size()>=sb.size()?a[2]:b[2],Tree(std::move(out))});}
#include "extensions_sqlite.inc"
#include "finite_returns_sqlite.inc"
struct Store {
    Sql& sql;
    std::size_t payload=0, objects_visited=0, facts_visited=0;
    std::unordered_map<Blob,sqlite3_int64> ids;
    Statement lookup_object,insert_object,lookup_entry,insert_entry,update_entry;
    explicit Store(Sql& db):sql(db),
        lookup_object(db,"SELECT id,data FROM d0_objects WHERE kind=?1 AND hash=?2"),
        insert_object(db,"INSERT INTO d0_objects(kind,hash,data) VALUES(?1,?2,?3)"),
        lookup_entry(db,"SELECT value FROM d0_entries WHERE owner=?1 AND slot=?2 AND key=?3"),
        insert_entry(db,"INSERT INTO d0_entries(owner,slot,key,value) VALUES(?1,?2,?3,?4)"),
        update_entry(db,"UPDATE d0_entries SET value=?4 WHERE owner=?1 AND slot=?2 AND key=?3"){}

    sqlite3_int64 object(unsigned kind,const Blob& data){
        ++objects_visited;
        Blob key(1,static_cast<char>(kind));key+=data;
        const auto found=ids.find(key);
        if(found!=ids.end())return found->second;
        const auto hash=fingerprint(data);
        sqlite3_int64 id=0;
        {
            Statement::Bindings bindings(lookup_object);
            lookup_object.id(1,kind);bindings.blob(2,hash);
            while(lookup_object.step()==SQLITE_ROW)if(lookup_object.blob_equals(1,data)){
                id=lookup_object.id(0);break;
            }
        }
        if(!id){
            Statement::Bindings bindings(insert_object);
            insert_object.id(1,kind);bindings.blob(2,hash);bindings.blob(3,data);
            insert_object.step();id=sqlite3_last_insert_rowid(sql.db);
            written(hash.size());written(data.size());
        }
        ids.emplace(std::move(key),id);
        return id;
    }
    static void bind_fact(Statement::Bindings& bindings,sqlite3_int64 owner,unsigned slot,const Blob& key){
        bindings.statement.id(1,owner);bindings.statement.id(2,slot);bindings.blob(3,key);
    }
    static void emit(Statement& statement,sqlite3_int64 owner,unsigned slot,const Blob& key,const Blob& value){
        Statement::Bindings bindings(statement);
        bind_fact(bindings,owner,slot,key);
        bindings.blob(4,value);
        statement.step();
    }
    void written(std::size_t count){payload+=std::min(count,pending-payload);}
    template<class Merge>void entry_merge(sqlite3_int64 owner,unsigned slot,const Blob& key,
                                          const Blob& value,Merge merge,const Blob* confirmed=nullptr){
        ++facts_visited;
        bool known=false;
        std::optional<Blob> old;
        {
            Statement::Bindings bindings(lookup_entry);
            bind_fact(bindings,owner,slot,key);
            if(lookup_entry.step()==SQLITE_ROW){
                if(lookup_entry.blob_equals(0,value))return;
                known=confirmed&&sqlite3_column_type(lookup_entry.p,0)==SQLITE_BLOB&&
                      lookup_entry.blob_equals(0,*confirmed);
                if(!known)old=lookup_entry.blob(0);
            }
        }
        if(known){
            emit(update_entry,owner,slot,key,value);written(value.size());return;
        }
        if(!old){
            emit(insert_entry,owner,slot,key,value);written(key.size());written(value.size());return;
        }
        auto combined=merge(*old,value);
        if(combined!=*old){
            emit(update_entry,owner,slot,key,combined);written(combined.size());
        }
    }
    void entry(sqlite3_int64 owner,unsigned slot,const Blob& key,const Blob& value){
        entry_merge(owner,slot,key,value,[slot](const Blob& old,const Blob& next){
            if(slot==141)return tree_blob(merge_small_power(read_tree(old),read_tree(next)));
            if(slot==112)return tree_blob(merge_activity(read_tree(old),read_tree(next)));
            if(slot==99)return tree_blob(merge_scatter(read_tree(old),read_tree(next)));
            if(slot==90){
                const auto left=read_tree(old),right=read_tree(next);
                const auto& a=fields(left,5);const auto& b=fields(right,5);
                for(unsigned i=0;i<3;++i)if(tree_blob(a[i])!=tree_blob(b[i]))
                    throw std::invalid_argument("conflicting transient descriptor");
                const bool pa=a[2].items.size()&&!a[3].kind&&!a[4].kind;
                const bool pb=b[2].items.size()&&!b[3].kind&&!b[4].kind;
                if(!pa&&!pb)throw std::invalid_argument("conflicting transient prefix");
                return pa&&!pb?next:old;
            }
            if(slot!=83&&slot!=85&&slot!=95)throw std::invalid_argument("conflicting cached fact");
            return tree_blob(event_tree(merge_event(read_event(read_tree(old)),read_event(read_tree(next)))));
        });
    }
    void coefficient(sqlite3_int64 owner,const Core& core,const Blob& key,const Blob& value){
        entry_merge(owner,3,key,value,[&](const Blob& old,const Blob& next){
            return merge_coefficient(core,key,old,next);
        });
    }
    sqlite3_int64 matrix(const Matrix& matrix){return object(1,encode_matrix(matrix));}
};
static Blob program_key(Blob blob,bool stored=false){
    const auto reject=[stored](const char* message){
        if(stored)throw InvalidCacheData(message);
        throw std::invalid_argument(message);
    };
    Reader r(blob);
    const auto pid=r.n();
    const auto mask=r.u();
    if(mask>15)throw std::invalid_argument("unsupported cached program limits");
    if(zero(pid))reject("invalid cached program");
    for(unsigned i=0;i<4;++i)if(mask&(UINT64_C(1)<<i)){
        const auto bound=r.u();
        if(i==PID_VARIABLES&&!bound)reject("invalid cached variable limit");
    }
    r.end();
    return blob;
}
static sqlite3_int64 cache_object_id(std::uint64_t id){
    if(!id||id>static_cast<std::uint64_t>(std::numeric_limits<sqlite3_int64>::max()))
        throw InvalidCacheData("invalid cache object reference");
    return static_cast<sqlite3_int64>(id);
}
template<class Map>
static auto& cache_reference(Map& records,sqlite3_int64 id,const char* missing){
    const auto found=records.find(id);
    if(found==records.end())throw InvalidCacheData(missing);
    return found->second;
}
#include "recovery_sqlite.inc"
static std::size_t select_structure(Sql& sql,const std::vector<ProgramRequest>& requests,
                                    bool guard_table,bool l0_table,
                                    std::unordered_set<sqlite3_int64>& verified){
    Statement d0(sql,"SELECT value FROM d0_programs WHERE key=?1");
    std::optional<Statement> guarded,l0,wanted,object;
    if(guard_table)guarded.emplace(sql,"SELECT value FROM d0_guard_programs WHERE key=?1");
    if(l0_table)l0.emplace(sql,"SELECT value FROM l0_programs WHERE key=?1");
    std::vector<sqlite3_int64> queue;
    std::unordered_set<sqlite3_int64> seen;
    const auto enqueue=[&](sqlite3_int64 id){
        if(id<=0)throw InvalidCacheData("invalid selected object reference");
        if(seen.emplace(id).second){
            queue.push_back(id);
            object->id(1,id);object->step();object->reset();
        }
    };
    std::unordered_set<Blob> keys;
    std::size_t matched=0;
    for(const auto& request:requests){
        auto key=program_key(pid_key(request.pid.v,&request.limits));
        if(!keys.emplace(key).second)continue;
        bool found=false;
        for(auto* s:{&d0,guarded?&*guarded:nullptr,l0?&*l0:nullptr})if(s){
            s->blob(1,key);
            const bool bound=s->step()==SQLITE_ROW;
            const auto id=bound?s->id(0):0;
            s->reset();
            if(!bound)continue;
            if(!object){
                if(!sql.selected_ready)sql.create_selection_tables();
                wanted.emplace(sql,"INSERT INTO temp.selected_programs VALUES(?1)");
                object.emplace(sql,"INSERT INTO temp.selected_objects VALUES(?1)");
            }
            enqueue(id);
            found=true;
        }
        if(found){++matched;wanted->blob(1,key);wanted->step();wanted->reset();}
    }
    Statement data(sql,"SELECT kind,CASE WHEN kind IN (3,7) THEN hash END,"
                       "CASE WHEN kind IN (3,7) THEN data END FROM d0_objects WHERE id=?1");
    Statement entry(sql,"SELECT value FROM d0_entries WHERE owner=?1 AND slot=?2 AND key=X''");
    if(!matched)return 0;
    for(std::size_t at=0;at<queue.size();++at){
        const auto id=queue[at];
        data.id(1,id);
        if(data.step()!=SQLITE_ROW)throw InvalidCacheData("missing selected object");
        const auto kind=data.id(0);
        if((kind==3||kind==7)&&verified.insert(id).second)check_object_hash(data,1,2);
        if(kind==3){
            Reader r(data.blob_view(2));
            const auto width=r.size(),count=r.items(1,2,width);
            for(std::size_t i=0;i<count;++i)r.size();
            enqueue(cache_object_id(r.u()));enqueue(cache_object_id(r.u()));r.end();
        }else if(kind==7){
            const auto tree=read_tree(data.blob_view(2));
            for(const auto& part:fields(fields(tree,3)[2]))
                enqueue(cache_object_id(tree_size(fields(part,2)[0])));
        }else if(kind>17)throw std::invalid_argument("invalid selected structural object");
        else if(kind<1||kind>8||kind==4)throw InvalidCacheData("invalid selected structural object");
        data.reset();
        if(kind!=6&&kind!=8)continue;
        entry.id(1,id);entry.id(2,kind==6?81:82);
        if(entry.step()==SQLITE_ROW){
            const auto blob=entry.cache_blob(0);
            if(kind==6){Reader r(blob);enqueue(cache_object_id(r.u()));r.end();}
            else{
                const auto tree=read_tree(blob);
                for(const auto& link:fields(fields(tree,2)[1]))
                    enqueue(cache_object_id(tree_size(fields(link,3)[1])));
            }
        }
        entry.reset();
    }
    return matched;
}
#include "hierarchy_learned_sqlite.inc"
static void recipe_limits(const Blob& key,const Recipe& recipe){Reader r(key);r.n();auto mask=r.u();std::uint64_t bounds[4]={0,0,0,0},counts[4]={0,0,static_cast<std::uint64_t>(recipe.width),0};for(unsigned i=0;i<4;++i)if(mask&(UINT64_C(1)<<i))bounds[i]=r.u();r.end();
    for(const auto& p:recipe.parts){
        for(unsigned i:{PID_DELTAS,PID_CHILDREN})if(mask&(UINT64_C(1)<<i)){
            const auto amount=i==PID_DELTAS?p.word->deltas:p.word->calls;
            if(amount>bounds[i]-counts[i])throw std::invalid_argument("component recipe exceeds source limits");
            counts[i]+=amount;
        }
        if(mask&(1u<<PID_DEPTH)){
            if(p.word->packed_chain)counts[PID_DEPTH]=std::max(counts[PID_DEPTH],static_cast<std::uint64_t>(p.word->calls));
            else{
                std::uint64_t depth=0;
                for(std::size_t pc=0;pc<p.word->event_count();++pc){
                    const auto kind=p.word->event_at(pc).kind;
                    if(kind==1){
                        ++depth;
                        counts[PID_DEPTH]=std::max(counts[PID_DEPTH],depth);
                    }else if(kind==2)--depth;
                }
            }
        }
    }
    for(unsigned i=0;i<4;++i)if((mask&(UINT64_C(1)<<i))&&counts[i]>bounds[i])throw std::invalid_argument("component recipe exceeds source limits");
}
}
static std::string packed_matrix_key(const Matrix& matrix){return encode_matrix(matrix);}
#endif
struct SqliteWindow::Impl {
    const std::string path;
    const Mode mode;
#ifdef D0_SQLITE
    const bool fixed_wal=SqliteWindow::wal_full_available();
    SqlRetry read_retry,write_retry;
    std::optional<Sql> reader,writer;
    std::optional<CacheFileId> identity;
    std::filesystem::path wal_path;
    unsigned batch_pids=0,wal_retry_pid=0;
    bool restore_delete=false;
    bool legacy_wal=false;

    void close(){
        reader.reset();
        if(!writer){reset();return;}
        try{
            writer->clear_statements();
            if(restore_delete&&cache_file_id(path)==identity){
                // A live reader can keep WAL pinned. Closing the window must
                // not wait for a reader that can outlive the window.
                writer->check(sqlite3_busy_timeout(writer->db,0));
                const auto checkpoint=sqlite3_wal_checkpoint_v2(writer->db,"main",SQLITE_CHECKPOINT_TRUNCATE,nullptr,nullptr);
                if(!sqlite_transient(checkpoint))writer->check(checkpoint);
                if(checkpoint==SQLITE_OK){
                    // A writer/reader can take the lock between drain and
                    // journal switch. The committed WAL is durable either way.
                    const auto result=sqlite3_exec(writer->db,"PRAGMA journal_mode=DELETE",nullptr,nullptr,nullptr);
                    if(!sqlite_transient(result))writer->check(result);
                }
            }
        }catch(...){reset();throw;}
        reset();
    }
    void reset()noexcept{
        reader.reset();writer.reset();identity.reset();wal_path.clear();batch_pids=wal_retry_pid=0;
        read_retry.confirmed();write_retry.confirmed();restore_delete=false;legacy_wal=false;
    }
    void finish_batch_pid(bool final){
        for(const auto* sql:{reader?&*reader:nullptr,writer?&*writer:nullptr})
            if(sql&&!sqlite3_get_autocommit(sql->db))throw std::logic_error("SQLite connection already in a transaction");
        ++batch_pids;
        const bool wal=!wal_path.empty();
        if(wal&&batch_pids>=wal_retry_pid){
            std::error_code error;
            const auto bytes=std::filesystem::file_size(wal_path,error);
            if(!error&&bytes>=(4u<<20)&&writer&&cache_file_id(path)==identity){
                writer->check(sqlite3_busy_timeout(writer->db,0));
                const auto checkpoint=sqlite3_wal_checkpoint_v2(writer->db,"main",SQLITE_CHECKPOINT_TRUNCATE,nullptr,nullptr);
                writer->check(sqlite3_busy_timeout(writer->db,10));
                if(sqlite_transient(checkpoint))wal_retry_pid=batch_pids+16;
                else writer->check(checkpoint);
            }
        }
        if(final||batch_pids>=(wal?64u:32u))close();
    }
    void verify_file()const{
        if(cache_file_id(path)!=identity)throw std::runtime_error("SQLite file changed during window operation");
    }
    static Blob journal_mode(Sql& sql){
        Statement query(sql,"PRAGMA journal_mode");
        return query.step()==SQLITE_ROW?query.blob(0):Blob{};
    }
    void use_legacy_wal()noexcept{
        reader.reset();
        writer.reset();
        legacy_wal=true;
    }
    void release(bool write)noexcept{
        auto& sql=write?writer:reader;
        if(!sql)return;
        if(write&&sql->write_denied){
            // Keep the window's journal-mode obligation, but reopen this
            // handle after a caller repairs the file's permissions.
            writer.reset();
            return;
        }
        if(fixed_wal)return;
        // SQLite refreshes the journal mode during the transaction. An idle
        // handle may still report DELETE just before a peer switches to WAL.
        try{
            if(journal_mode(*sql)=="wal")use_legacy_wal();
        }catch(...){sql.reset();}
    }
    struct Borrowed {
        Impl* window;
        bool write;
        Sql* sql;
        Borrowed(Impl* window,const std::string& path,bool write):
            window(window),write(write),sql(window?window->borrow(path,write):nullptr){}
        ~Borrowed(){if(sql)window->release(write);}
        Borrowed(const Borrowed&)=delete;
    };
    Sql* borrow(const std::string& requested,bool write){
        if(requested!=path)throw std::invalid_argument("SQLite window path differs");
        const auto before=cache_file_id(path);
        if(before!=identity){close();identity=before;}
        auto& pressure=write?write_retry:read_retry;
        pressure.check();
        auto& sql=write?writer:reader;
        if(sql)return &*sql;
        if(legacy_wal||(!before&&!write))return nullptr;
        try{
            sql.emplace(path,write,true,write,&pressure);
            const auto opened=cache_file_id(path);
            if(!opened||(before&&before!=opened))throw std::runtime_error("SQLite file changed while opening window");
            identity=opened;
            sql->exec("PRAGMA temp_store=MEMORY;PRAGMA cache_size=-128");
            if(!write)return &*sql;
            const auto journal=journal_mode(*sql);
            if(journal=="wal"&&!fixed_wal){
                use_legacy_wal();
                return nullptr;
            }
            if(mode==Mode::wal_full&&fixed_wal&&journal=="delete"){
                sql->exec("PRAGMA synchronous=FULL");
                Statement enable(*sql,"PRAGMA journal_mode=WAL");
                if(enable.step()==SQLITE_ROW)restore_delete=enable.blob(0)=="wal";
            }
            // Existing WAL sessions are safe to borrow only on a fixed runtime.
            if(journal=="wal")sql->exec("PRAGMA synchronous=FULL");
            if(journal=="wal"||restore_delete)
                if(const auto* filename=sqlite3_db_filename(sql->db,"main")){
                    wal_path=std::filesystem::u8path(filename);
                    wal_path+="-wal";
                }
            return &*sql;
        }catch(...){
            sql.reset();
            throw;
        }
    }
#endif
    explicit Impl(const std::string& path,Mode mode):path(path),mode(mode){}
};
SqliteWindow::SqliteWindow(const std::string& path,Mode mode):impl(std::make_unique<Impl>(path,mode)){}
SqliteWindow::~SqliteWindow(){try{close();}catch(...){}}
bool SqliteWindow::wal_full_available()noexcept{
#ifdef D0_SQLITE
    // SQLite's fix for the concurrent WAL-reset race and published backports.
    const auto version=sqlite3_libversion_number();
    return version>=3051003||(version>=3050007&&version<3051000)||
           (version>=3044006&&version<3045000);
#else
    return false;
#endif
}
void SqliteWindow::close(){
#ifdef D0_SQLITE
    impl->close();
#endif
}
void SqliteWindow::finish_batch_pid(bool final){
#ifdef D0_SQLITE
    impl->finish_batch_pid(final);
#else
    (void)final;
#endif
}
void SqliteWindow::retry_write()noexcept{
#ifdef D0_SQLITE
    impl->write_retry.until=SqlRetry::Clock::time_point::min();
#endif
}
#ifdef D0_SQLITE
static std::size_t sqlite_retained_bytes(sqlite3* db)noexcept{
    std::size_t result=0;
    for(const auto kind:{SQLITE_DBSTATUS_CACHE_USED,SQLITE_DBSTATUS_SCHEMA_USED,SQLITE_DBSTATUS_STMT_USED}){
        int used=0,peak=0;
        if(sqlite3_db_status(db,kind,&used,&peak,0)==SQLITE_OK&&used>0)
            result+=static_cast<std::size_t>(used);
    }
    return result;
}
#endif
std::size_t SqliteWindow::retained_bytes()const noexcept{
    std::size_t result=0;
#ifdef D0_SQLITE
    for(const auto* sql:{impl->reader?&*impl->reader:nullptr,impl->writer?&*impl->writer:nullptr}){
        if(sql)result+=sqlite_retained_bytes(sql->db);
    }
#endif
    return result;
}
struct RecoveryCache::Impl {
#ifdef D0_SQLITE
    RecoveryCapture capture;
    Sql sql;
    bool memory;
    explicit Impl(const std::string& path):sql(path.empty()?":memory:":path,true,true),
                                           memory(path.empty()){
        sql.exec("PRAGMA temp_store=MEMORY");
        if(!memory)sql.exec("PRAGMA synchronous=FULL");
        if(memory){
            gate(sql,true);
            capture.install(sql);
        }
    }
#else
    explicit Impl(const std::string&){
        throw std::runtime_error("SQLite support was disabled at build time");
    }
#endif
};
RecoveryCache::RecoveryCache(const std::string& path):impl(std::make_unique<Impl>(path)){}
RecoveryCache::~RecoveryCache()=default;
std::size_t RecoveryCache::retained_bytes()const noexcept{
#ifdef D0_SQLITE
    return sqlite_retained_bytes(impl->sql.db);
#else
    return 0;
#endif
}
bool RecoveryCache::available()noexcept{
#ifdef D0_SQLITE
    return true;
#else
    return false;
#endif
}
void RecoveryCache::replay(std::string_view changes){
#ifdef D0_SQLITE
    if(!impl->memory)throw std::logic_error("expected an in-memory recovery cache");
    replay_recovery_rows(impl->sql,changes);
#else
    (void)changes;
    throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
void RecoveryCache::save_base(const std::string& path){
#ifdef D0_SQLITE
    Sql destination(path,true);
    destination.exec("PRAGMA synchronous=FULL");
    backup_recovery_base(impl->sql,destination);
    gate(destination,false);
#else
    (void)path;
    throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
void RecoveryCache::restore_base(const std::string& path){
#ifdef D0_SQLITE
    if(!impl->memory)throw std::logic_error("expected an in-memory recovery cache");
    Sql source(path,false);
    gate(source,false);
    impl->sql.clear_statements();
    backup_recovery_base(source,impl->sql);
#else
    (void)path;
    throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
#ifdef D0_SQLITE
struct Engine::Checkpoint {
    enum class ProgramTable { analysis, prepared, guarded };
    struct ProgramQueries {
        Statement lookup,insert;
        ProgramQueries(Sql& sql,const char* find,const char* put):lookup(sql,find),insert(sql,put){}
    };
    std::optional<Sql> connection;
    Sql& sql;
    Transaction transaction;
    Store store;
    std::optional<Statement> reader_lookup,reader_write;
    std::array<std::optional<ProgramQueries>,3> program_queries;
    const GuardImage* guard_image_before=nullptr;
    std::unique_ptr<GuardImage> pending_guard_image;
    bool keep_guard_image=false;
    explicit Checkpoint(const std::string& path,Sql* borrowed=nullptr,SqlRetry* retry=nullptr):
        sql(borrowed?*borrowed:connection.emplace(path,true,true,true,retry)),
        transaction(sql,"BEGIN IMMEDIATE"),store(start(sql)){}
    static Sql& start(Sql& sql){gate(sql,true);return sql;}
    std::size_t commit(){
        if(store.payload)prepare_plan_owner_index(sql);
        sql.exec("COMMIT");
        sql.confirmed();
        return store.payload;
    }
    void bind_program(ProgramTable table,const Blob& key,sqlite3_int64 target){
        constexpr const char* find[]={
            "SELECT value FROM l0_programs WHERE key=?1",
            "SELECT value FROM d0_programs WHERE key=?1",
            "SELECT value FROM d0_guard_programs WHERE key=?1"};
        constexpr const char* put[]={
            "INSERT INTO l0_programs VALUES(?1,?2)",
            "INSERT INTO d0_programs VALUES(?1,?2)",
            "INSERT INTO d0_guard_programs VALUES(?1,?2)"};
        const auto index=static_cast<unsigned>(table);
        auto& cached=program_queries[index];
        if(!cached)cached.emplace(sql,find[index],put[index]);
        ++store.facts_visited;
        {
            Statement::Bindings bindings(cached->lookup);
            bindings.blob(1,key);
            if(cached->lookup.step()==SQLITE_ROW){
                if(cached->lookup.id(0)!=target)
                    throw std::invalid_argument(table==ProgramTable::analysis?
                        "conflicting analysis PID binding":"conflicting cached PID binding");
                return;
            }
        }
        Statement::Bindings bindings(cached->insert);
        bindings.blob(1,key);cached->insert.id(2,target);cached->insert.step();
        store.written(key.size());
    }
    static Tree child_record(std::size_t index,const ChildPlan& child,sqlite3_int64 recipe){
        std::vector<Tree> map;
        map.reserve(child.map.size());
        for(auto i:child.map)map.emplace_back(i);
        return tuple({Tree(index),Tree(static_cast<std::size_t>(recipe)),Tree(std::move(map))});
    }
    void child_snapshot(sqlite3_int64 id,std::vector<Tree> children){
        auto snapshot=tree_blob(tuple({Tree(std::size_t(1)),Tree(std::move(children))}));
        store.entry_merge(id,82,Blob(),snapshot,[](const Blob& old,const Blob& next){
            std::map<std::size_t,Tree> entries;
            for(const auto* blob:{&old,&next}){
                const auto tree=read_tree(*blob);const auto& top=fields(tree,2);
                if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported child plan version");
                std::unordered_set<std::size_t> seen;
                for(const auto& child:fields(top[1])){
                    const auto index=tree_size(fields(child,3)[0]);
                    if(!seen.emplace(index).second)throw std::invalid_argument("duplicate child plan");
                    const auto prior=entries.find(index);
                    if(prior==entries.end())entries.emplace(index,child);
                    else if(tree_blob(prior->second)!=tree_blob(child))throw std::invalid_argument("conflicting child plan");
                }
            }
            std::vector<Tree> merged;
            merged.reserve(entries.size());
            for(auto& child:entries)merged.push_back(std::move(child.second));
            return tree_blob(tuple({Tree(std::size_t(1)),Tree(std::move(merged))}));
        });
    }
    void generic_snapshot(sqlite3_int64 owner,const l0::Program& plan){
        ReaderRecipe recipe{};
        const auto state=plan.export_state(&recipe);
        store.entry_merge(owner,140,Blob(),state,[&](const Blob& old,const Blob&){
            return plan.merge_state(old,&recipe);
        });
        if(!recipe[0])return;
        if(!reader_lookup)reader_lookup.emplace(sql,reader_lookup_sql);
        const auto prior=load_cached_reader(*reader_lookup,owner);
        if(prior&&*prior<=recipe){
            if(*prior<recipe&&!plan.valid_reader(*prior))
                throw std::invalid_argument("uncertified SQLite L0 reader selector");
            return;
        }
        if(!reader_write)reader_write.emplace(sql,
            "INSERT INTO l0_runtime VALUES('reader:v1:'||?1,?2) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value");
        const auto value=tree_blob(reader_recipe_tree(recipe));
        reader_write->id(1,owner);reader_write->blob(2,value);
        reader_write->step();reader_write->reset();
        store.written(sizeof("reader:v1:")-1+std::to_string(owner).size()+value.size());
    }
    void ledger_snapshot(const l0::Ledger& ledger,std::optional<std::size_t> since=std::nullopt){
        Statement previous(sql,"SELECT value FROM l0_runtime WHERE key='proofs'");
        const bool known=previous.step()==SQLITE_ROW;
        auto proofs=since&&known?ledger.export_local_state(*since):ledger.export_state();
        auto nodes=ledger.max_nodes(),bytes=ledger.max_bytes();
        if(known&&!previous.blob_equals(0,proofs)){
            proofs=merge_generic_proofs(previous.blob(0),proofs);
            // The merge validates both inputs and emits canonical v2.
            Reader profile(proofs);
            if(profile.u()!=3||profile.u()!=7||profile.u()!=1||mpz_cmp_ui(profile.n().v,2)!=0)
                throw std::invalid_argument("invalid shared L0 proof header");
            const auto read_limit=[&](){
                if(profile.u()!=1)throw std::invalid_argument("invalid shared L0 proof limit");
                const auto value=profile.n();
                return tree_size(Tree(value));
            };
            nodes=read_limit();bytes=read_limit();
        }
        previous.reset();
        const auto limits=tree_blob(tuple({Tree(std::size_t(1)),Tree(nodes),Tree(bytes)}));
        const auto put=[&](const char* query,const Blob& data){
            Statement statement(sql,query);
            statement.blob(1,data);statement.step();
            if(sqlite3_changes(sql.db))store.written(data.size());
        };
        put("INSERT INTO l0_runtime VALUES('proofs',?1) ON CONFLICT(key) DO UPDATE SET "
            "value=excluded.value WHERE l0_runtime.value<>excluded.value",proofs);
        put("INSERT INTO l0_runtime VALUES('ledger',?1) ON CONFLICT(key) DO UPDATE SET "
            "value=excluded.value WHERE l0_runtime.value<>excluded.value",limits);
    }
    void guard_snapshot(Impl& impl,sqlite3_int64 id,const GuardFlow& guard){
        constexpr auto image_budget=GuardImage::budget;
        const auto* known=guard_image_before&&guard_image_before->guard==&guard&&
            guard_image_before->owner==id?guard_image_before:nullptr;
        GuardImage candidate;
        candidate.guard=&guard;
        candidate.owner=id;
        std::map<const Matrix*,sqlite3_int64> references;
        bool record=keep_guard_image;
        const auto matrix_id=[&](const Matrix& matrix){
            if(record){
                const auto found=references.find(&matrix);
                if(found!=references.end())return static_cast<std::size_t>(found->second);
            }
            const auto mid=store.matrix(matrix);
            if(record){
                constexpr auto max_refs=GuardImage::budget/sizeof(std::pair<const Matrix*,sqlite3_int64>);
                if(references.size()==max_refs){references.clear();record=false;}
                else references.emplace(&matrix,mid);
            }
            return static_cast<std::size_t>(mid);
        };
        auto snapshot=write_guard(guard,matrix_id,known?known->image.size():0);
        const auto same_ref=[&](const auto& ref){
            const auto found=references.find(ref.first);
            return found!=references.end()&&found->second==ref.second;
        };
        const auto* confirmed=known&&record&&
            std::all_of(known->matrices.begin(),known->matrices.end(),same_ref)?&known->image:nullptr;
        bool complete=true;
        store.entry_merge(id,80,Blob(),snapshot,[&](const Blob& old,const Blob& next){
            GuardFlow merged=guard;
            std::unordered_map<std::size_t,std::shared_ptr<Core>> decoded;
            Statement matrix(sql,"SELECT data FROM d0_objects WHERE id=?1 AND kind=1");
            const auto lookup=[&](std::size_t mid){
                const auto found=decoded.find(mid);
                if(found!=decoded.end())return found->second;
                matrix.id(1,cache_object_id(mid));
                if(matrix.step()!=SQLITE_ROW)throw std::invalid_argument("missing guarded matrix reference");
                auto c=std::make_shared<Core>();c->matrix=decode_matrix(matrix.blob_view(0));
                matrix.reset();decoded.emplace(mid,c);return c;
            };
            impl.restore_guard(merged,read_tree(old),lookup);
            const auto merged_matrix=[&](const Matrix& m){return static_cast<std::size_t>(store.matrix(m));};
            auto result=write_guard(merged,merged_matrix);
            complete=result==next;
            return result;
        },confirmed);
        if(keep_guard_image){
            pending_guard_image.reset();
            if(record&&complete&&snapshot.size()<=image_budget&&
               references.size()<=(image_budget-snapshot.size())/sizeof(candidate.matrices.front())){
                // Keep the image exact without retaining the growth buffer.
                if(snapshot.capacity()>image_budget||snapshot.capacity()-snapshot.size()>15)
                    candidate.image.assign(snapshot.data(),snapshot.size());
                else candidate.image=std::move(snapshot);
                candidate.matrices.assign(references.begin(),references.end());
                if(candidate.bytes()<=image_budget)
                    pending_guard_image=std::make_unique<GuardImage>(std::move(candidate));
            }
        }
    }
    void publish_guard_image(Impl::ConsoleCache& cache) noexcept{
        if(pending_guard_image)cache.confirm_guard(std::move(pending_guard_image));
    }
    template<class MatrixId>
    void matrix_cache(const Impl& impl,const Core& core,sqlite3_int64 id,unsigned changed,bool base,
                      const Core& legacy,bool legacy_full,bool small_full,const MatrixId& matrix_id){
        using Cache=Impl::ConsoleCache;
        const auto power=[&](mpz_srcptr exponent,const Matrix& matrix,sqlite3_int64 target){
            const auto key=natural(exponent);
            store.entry(id,1,key,uint_blob(target));
            if(core.matrix.n==1){
                Writer coefficients_blob;
                coefficients_blob.u(0);
                coefficients_blob.data+=coefficients(Vector{matrix.a[0]});
                store.coefficient(id,core,key,coefficients_blob.data);
            }
        };
        if(base)power(impl.rank_unit.v,core.matrix,id);
        if((changed&Cache::matrix_powers)&&core.powers)for(const auto& entry:*core.powers){
            const auto exponent=mask_value(entry.first);
            power(exponent.v,*entry.second,matrix_id(*entry.second));
        }
        const auto squares=(changed&Cache::matrix_squares)?core.squares.size():std::min<std::size_t>(base,core.squares.size());
        for(std::size_t i=0;i<squares;++i)store.entry(id,2,uint_blob(i),uint_blob(matrix_id(*core.squares[i])));
        if(base||(changed&Cache::matrix_legacy)){
            const auto count=[&](std::size_t n){return (changed&Cache::matrix_legacy)&&legacy_full?n:std::min<std::size_t>(1,n);};
            for(std::size_t i=0;i<count(legacy.coefficients.size());++i){
                const auto& row=legacy.coefficients[i];
                store.entry(id,4,uint_blob(i),coefficients(Vector{row.first,row.second}));
            }
            for(std::size_t i=0;i<count(legacy.cubic_coefficients.size());++i){
                const auto& row=legacy.cubic_coefficients[i];
                store.entry(id,4,uint_blob(i),coefficients(Vector(row.begin(),row.end())));
            }
        }
        if((changed&Cache::matrix_rank)&&core.rank_factors)for(const auto& factor:*core.rank_factors){
            const auto exponent=mask_value(factor.first);
            const auto key=natural(exponent.v);
            if(std::any_of(impl.foreign.begin(),impl.foreign.end(),[&](const auto& fact){
                return fact.slot==3&&fact.owner.get()==&core&&fact.key==key;
            }))continue;
            Writer value;
            value.u(0);
            value.data+=coefficients(Vector{factor.second});
            store.coefficient(id,core,key,value.data);
        }
        if((changed&Cache::matrix_live)&&core.live){
            const auto kernel=core.live->core.lock();
            if(!kernel)throw std::logic_error("expired live kernel");
            store.entry(id,8,Blob(),uint_blob(matrix_id(kernel->matrix)));
        }
        if((changed&Cache::matrix_scatter)&&core.scatter&&core.has_zero_rows)
            store.entry(id,99,Blob(),tree_blob(scatter_tree(*core.scatter)));
        if((changed&Cache::matrix_transient)&&core.transient){
            const auto& transient=*core.transient;
            std::vector<Tree> active;
            for(auto i:transient.active)active.emplace_back(i);
            Tree rows;
            if(transient.ready){
                std::vector<Tree> outer;
                for(const auto& row:transient.prefix){
                    std::vector<Tree> terms;
                    for(const auto& term:row)terms.push_back(tuple({Tree(term.first),Tree(term.second)}));
                    outer.emplace_back(std::move(terms));
                }
                rows=Tree(std::move(outer));
            }
            const auto target=transient.kernel?Tree(static_cast<std::size_t>(matrix_id(transient.kernel->matrix))):Tree();
            store.entry(id,90,Blob(),tree_blob(tuple({Tree(std::size_t(1)),Tree(transient.steps),
                Tree(std::move(active)),target,std::move(rows)})));
        }
        if(changed&Cache::matrix_small){
            const auto found=impl.small_powers.find(core.id);
            if(found!=impl.small_powers.end()){
                const auto& plan=*found->second;
                std::vector<Tree> basis,ladder;
                for(const auto& matrix:plan.basis)basis.emplace_back(static_cast<std::size_t>(matrix_id(*matrix)));
                const auto& scalar=plan.scalar_ladder();
                const auto count=small_full?scalar.size():std::min<std::size_t>(1,scalar.size());
                for(std::size_t i=0;i<count;++i)ladder.push_back(small_vector_tree(scalar[i]));
                store.entry(id,141,Blob(),tree_blob(tuple({Tree(std::size_t(core.matrix.n<=6?1:2)),
                    small_vector_tree(plan.modulus),Tree(std::move(basis)),Tree(std::move(ladder))})));
            }
        }
    }
    void zero_date(sqlite3_int64 owner,std::size_t variable,const std::string& mask,std::size_t date){
        Writer key,value;
        key.u(variable);
        key.n(mask_value(mask).v);
        value.u(date!=pending);
        if(date!=pending)value.n(size_number(date).v);
        store.entry(owner,6,key.data,value.data);
    }
    void support_node(sqlite3_int64 id,const Impl::SupportEntry& entry,
                      std::unordered_map<const Cycle*,sqlite3_int64>& cycles){
        const auto& node=entry.second;
        auto cycle=cycles.find(node.cycle.get());
        if(cycle==cycles.end()){
            Writer data;
            data.u(id);
            data.u(node.cycle->states.size());
            for(const auto& mask:node.cycle->states)data.n(mask.v);
            cycle=cycles.emplace(node.cycle.get(),store.object(4,data.data)).first;
        }
        Writer data;
        data.n(node.successor.v);
        data.u(node.distance);
        data.u(cycle->second);
        data.u(node.phase);
        store.entry(id,5,natural(mask_value(entry.first).v),data.data);
    }
    void support_cache(sqlite3_int64 id,const Support& support){
        std::unordered_map<const Cycle*,sqlite3_int64> cycles;
        for(const auto& entry:support.nodes)support_node(id,entry,cycles);
        for(const auto& variable:support.zero_times)for(const auto& entry:variable.second)
            zero_date(id,variable.first,entry.first,entry.second);
    }
    static Blob handle_blob(const Handle& handle,sqlite3_int64 matrix,sqlite3_int64 support){
        Writer data;
        data.u(handle.width);
        data.u(handle.active.size());
        for(auto index:handle.active)data.u(index);
        data.u(matrix);
        data.u(support);
        return data.data;
    }
    template<class MatrixId>
    void product(const Product& product,const MatrixId& matrix_id){
        store.entry(matrix_id(product.left->matrix),7,uint_blob(matrix_id(product.right->matrix)),
                    uint_blob(matrix_id(product.result->matrix)));
    }
#include "specialized_sqlite.inc"
};

void Engine::write_checkpoint(Checkpoint& checkpoint,const std::vector<std::string>* keys,bool write_ledger,
                              std::vector<RecoveryId>* recovery_ids)const{
        auto& sql=checkpoint.sql;
        auto& store=checkpoint.store;
        const auto wanted=[&](const std::string& key){return !keys||std::binary_search(keys->begin(),keys->end(),key);};
        std::unordered_map<const Core*,sqlite3_int64> mids;std::unordered_map<const Support*,sqlite3_int64> sids;
        for(const auto& item:impl->cores)mids.emplace(item.second.get(),store.matrix(item.second->matrix));for(const auto& item:impl->identities)store.matrix(*item.second);for(const auto& blob:impl->extra_matrices)store.object(1,blob);
        for(const auto& item:impl->supports)sids.emplace(item.second.get(),store.object(2,support_blob(*item.second)));
        std::vector<sqlite3_int64> prepared;prepared.reserve(impl->handles.size());
        std::unordered_map<const GuardFlow*,sqlite3_int64> guards;for(const auto& item:impl->guarded)guards.emplace(item.second.get(),store.object(5,tree_blob(Impl::guard_identity(*item.second))));
        for(const auto& handle:impl->handles){
            if(handle.guard)prepared.push_back(guards.at(handle.guard.get()));
            else prepared.push_back(store.object(3,checkpoint.handle_blob(handle,mids.at(handle.core.get()),
                                                                            sids.at(handle.support.get()))));
        }
        std::vector<sqlite3_int64> words;words.reserve(impl->words.size());for(const auto& w:impl->words){auto id=w->family==Family::guarded?guards.at(w->guard.get()):store.object(w->family==Family::pending_call?8u:6u,word_blob(*w));words.push_back(id);if(w->family==Family::uniform&&w->prepared_id!=pending)store.entry(id,81,Blob(),uint_blob(prepared.at(w->prepared_id)));}
        std::vector<sqlite3_int64> recipes;recipes.reserve(impl->recipes.size());for(const auto& r:impl->recipes){std::vector<Tree> parts;for(const auto& p:r->parts){std::vector<Tree> map;for(auto i:p.map)map.emplace_back(i);parts.push_back(tuple({Tree(static_cast<std::size_t>(words.at(p.word->id))),Tree(std::move(map))}));}recipes.push_back(store.object(7,tree_blob(tuple({Tree(std::size_t(1)),Tree(r->width),Tree(std::move(parts))}))));}
        std::vector<const Word*> specialized_words;
        for(const auto& word:impl->words)if(word->event_plan||word->resource()||word->reduction()||
                word->extension()||impl->activities.count(word->id))specialized_words.push_back(word.get());
        std::vector<const ResourceOperator*> resource_ops;
        resource_ops.reserve(impl->resource_operators.size());
        for(const auto& item:impl->resource_operators)resource_ops.push_back(item.second.get());
        std::vector<const SparseOperator*> delta_ops;
        delta_ops.reserve(impl->delta_operators.size());
        for(const auto& item:impl->delta_operators)delta_ops.push_back(item.second.get());
        checkpoint.specialized(*impl,specialized_words,resource_ops,delta_ops,
            [&](const Word& word){return words.at(word.id);},
            [&](const Recipe& recipe){return recipes.at(recipe.id);});
        if(!impl->generic.empty()||!impl->small_powers.empty())sql.exec("UPDATE d0_meta SET value='pid-d0-sqlite-v3' WHERE key='format' AND value<>'pid-d0-sqlite-v3'");
        for(const auto& item:impl->generic)
            checkpoint.generic_snapshot(words.at(item.first),*item.second);
        if(write_ledger&&impl->generic_ledger)checkpoint.ledger_snapshot(*impl->generic_ledger);
        for(const auto& item:impl->l0_compiled)if(wanted(item.first))
            checkpoint.bind_program(Checkpoint::ProgramTable::analysis,item.first,recipes.at(item.second));
        for(const auto& w:impl->words)if(!w->children.empty()){
            std::vector<Tree> children;
            children.reserve(w->children.size());
            for(const auto& child:w->children)
                children.push_back(checkpoint.child_record(child.first,child.second,recipes.at(child.second.recipe->id)));
            checkpoint.child_snapshot(words.at(w->id),std::move(children));
        }
        for(const auto& item:impl->compiled)if(wanted(item.first)){
            const auto table=impl->handles.at(item.second).guard?
                Checkpoint::ProgramTable::guarded:Checkpoint::ProgramTable::prepared;
            checkpoint.bind_program(table,item.first,prepared.at(item.second));
        }
        std::unordered_map<SupportKey,std::pair<Blob,std::size_t>,SupportKeyHash,SupportKeyEqual> small_representatives;
        for(const auto& item:impl->cores){const auto owner=item.second;auto found=impl->small_powers.find(owner->id);if(found==impl->small_powers.end())continue;
            const auto& plan=*found->second;if(plan.modulus.size()<=1)continue;const auto key=support_ref(plan.modulus);auto blob=matrix_key(owner->matrix);
            auto known=small_representatives.find(key);if(known==small_representatives.end())small_representatives.emplace(key,std::make_pair(std::move(blob),owner->id));
            else if(blob<known->second.first)known->second=std::make_pair(std::move(blob),owner->id);
        }
        std::unordered_map<LegacyKey,std::pair<Blob,std::size_t>,LegacyKeyHash,LegacyKeyEqual> legacy_representatives;
        for(const auto& item:impl->cores){auto& c=*item.second;
            if(c.matrix.n!=2&&(c.matrix.n!=3||c.rank_one))continue;
            const auto key=legacy_key(c);if(!impl->legacy_polynomials||impl->legacy_polynomials->find(key)==impl->legacy_polynomials->end())continue;
            auto blob=matrix_key(c.matrix);auto old=legacy_representatives.find(key);
            if(old==legacy_representatives.end())legacy_representatives.emplace(key,std::make_pair(std::move(blob),c.id));
            else if(blob<old->second.first)old->second=std::make_pair(std::move(blob),c.id);
        }
        const auto matrix_id=[&](const Matrix& matrix){return store.matrix(matrix);};
        for(const auto& item:impl->cores){const auto& c=*item.second;auto id=mids.at(&c);
            const auto small=impl->small_powers.find(c.id);
            const bool small_full=small==impl->small_powers.end()||small->second->modulus.size()<=1||
                small_representatives.at(support_ref(small->second->modulus)).second==c.id;
            const Core* legacy=&c;bool legacy_full=true;
            if(impl->legacy_polynomials&&(c.matrix.n==2||(c.matrix.n==3&&!c.rank_one))){
                const auto key=legacy_key(c);auto found=impl->legacy_polynomials->find(key);
                if(found!=impl->legacy_polynomials->end()){legacy=found->second;legacy_full=legacy_representatives.at(key).second==c.id;}
            }
            checkpoint.matrix_cache(*impl,c,id,~0u,true,*legacy,legacy_full,small_full,matrix_id);
            if(c.projection)for(const auto& reach:c.projection->reaches){const auto mask=mask_value(reach.first),seen=mask_value(reach.second);store.entry(id,64,natural(mask.v),natural(seen.v));}
            if(c.projection)for(const auto& plan:c.projection->plans){const auto mask=mask_value(plan.first);Writer w;w.u(plan.second.indices.size());for(auto i:plan.second.indices)w.u(i);auto core=plan.second.core.lock();if(!core)throw std::logic_error("expired matrix plan");w.u(mids.at(core.get()));store.entry(id,65,natural(mask.v),w.data);}
        }
        for(const auto& item:impl->supports)checkpoint.support_cache(sids.at(item.second.get()),*item.second);
        for(const auto& f:impl->foreign){
            auto key=f.key,value=f.value;
            if(f.slot==7){key=uint_blob(store.matrix(f.other->matrix));value=uint_blob(store.matrix(f.result->matrix));}
            else if(f.slot==8)value=uint_blob(store.matrix(f.result->matrix));
            else if(f.slot==32){Writer w;w.u(f.indices.size());for(auto i:f.indices)w.u(i);w.u(store.matrix(f.result->matrix));value=w.data;}
            const auto owner=store.matrix(f.owner->matrix);
            if(f.slot==3)store.coefficient(owner,*f.owner,key,value);
            else store.entry(owner,f.slot,key,value);
        }
        for(const auto& p:impl->products)checkpoint.product(p.second,matrix_id);
        for(const auto& item:impl->guarded)
            checkpoint.guard_snapshot(*impl,guards.at(item.second.get()),*item.second);
        if(recovery_ids)for(auto& reference:*recovery_ids){
            const auto id=reference.id;
            sqlite3_int64 owner;
            switch(reference.kind){
            case RecoveryKind::analysis:owner=recipes.at(id);break;
            case RecoveryKind::word:owner=words.at(id);break;
            case RecoveryKind::guarded_word_prepared:owner=words.at(id);break;
            case RecoveryKind::prepared:owner=prepared.at(id);break;
            case RecoveryKind::matrix:owner=mids.at(impl->cores.at(matrix_ref(*impl->console->recovery_matrices.at(id))).get());break;
            case RecoveryKind::support:owner=sids.at(impl->console->recovery_supports.at(id));break;
            default:throw std::invalid_argument("invalid recovery ID kind");
            }
            reference.id=static_cast<std::size_t>(owner);
        }
}
void Engine::write_console_checkpoint(Checkpoint& checkpoint,const std::string& key,unsigned bindings,
                                      std::vector<RecoveryId>* recovery_ids,bool service)const{
    const auto& changes=*(service?impl->service_checkpoint:impl->console);
    auto& store=checkpoint.store;
    std::unordered_map<const Matrix*,sqlite3_int64> matrices;
    std::unordered_map<const Support*,sqlite3_int64> supports;
    std::unordered_map<const Word*,sqlite3_int64> words;
    std::unordered_map<const GuardFlow*,sqlite3_int64> guards;
    std::unordered_map<const Recipe*,sqlite3_int64> recipes;
    const auto matrix_id=[&](const Matrix& matrix){
        auto found=matrices.find(&matrix);
        if(found!=matrices.end())return found->second;
        return matrices.emplace(&matrix,store.matrix(matrix)).first->second;
    };
    const auto support_id=[&](const Support& support){
        auto found=supports.find(&support);
        if(found!=supports.end())return found->second;
        return supports.emplace(&support,store.object(2,support_blob(support))).first->second;
    };
    const auto guard_id=[&](const GuardFlow& guard){
        auto found=guards.find(&guard);
        if(found!=guards.end())return found->second;
        return guards.emplace(&guard,store.object(5,tree_blob(Impl::guard_identity(guard)))).first->second;
    };
    const auto word_id=[&](const Word& word){
        auto found=words.find(&word);
        if(found!=words.end())return found->second;
        const auto id=word.guard?guard_id(*word.guard):store.object(word.family==Family::pending_call?8u:6u,
                                                                  word_blob(word));
        return words.emplace(&word,id).first->second;
    };
    const auto recipe_id=[&](const Recipe& recipe){
        auto found=recipes.find(&recipe);
        if(found!=recipes.end())return found->second;
        std::vector<Tree> parts;
        for(const auto& part:recipe.parts){
            std::vector<Tree> map;
            for(auto index:part.map)map.emplace_back(index);
            parts.push_back(tuple({Tree(static_cast<std::size_t>(word_id(*part.word))),Tree(std::move(map))}));
        }
        const auto id=store.object(7,tree_blob(tuple({Tree(std::size_t(1)),Tree(recipe.width),Tree(std::move(parts))})));
        return recipes.emplace(&recipe,id).first->second;
    };
    using Cache=Impl::ConsoleCache;
    auto matrix_facts=changes.matrix_facts;
    for(const auto& change:changes.matrix_facts){
        const auto& core=*change.first;
        if(change.second&Cache::matrix_legacy){
            const auto& representative=impl->console_legacy_representative(core);
            if(&representative!=&core)matrix_facts[&representative]|=Cache::matrix_legacy;
        }
        if(change.second&Cache::matrix_small){
            const auto plan=impl->small_powers.find(core.id);
            if(plan!=impl->small_powers.end()){
                const auto& representative=impl->console_small_representative(core,*plan->second);
                if(&representative!=&core)matrix_facts[&representative]|=Cache::matrix_small;
            }
        }
    }
    const auto matrix_cache=[&](const Core& core,unsigned facts,bool base){
        auto* legacy=(core.matrix.n==2||(core.matrix.n==3&&!core.rank_one))?impl->legacy_prior(core):nullptr;
        const bool legacy_full=!(facts&Cache::matrix_legacy)||!legacy||
            &impl->console_legacy_representative(core)==&core;
        bool small_full=true;
        if(facts&Cache::matrix_small){
            const auto plan=impl->small_powers.find(core.id);
            if(plan!=impl->small_powers.end())
                small_full=&impl->console_small_representative(core,*plan->second)==&core;
        }
        checkpoint.matrix_cache(*impl,core,matrix_id(core.matrix),facts,base,legacy?*legacy:core,
                                legacy_full,small_full,matrix_id);
    };
    const std::unordered_set<const Core*> born(changes.cores.begin(),changes.cores.end());
    for(const auto* core:changes.cores){
        const auto found=matrix_facts.find(core);
        matrix_cache(*core,found==matrix_facts.end()?0u:found->second,true);
    }
    for(const auto& change:matrix_facts)if(!born.count(change.first))
        matrix_cache(*change.first,change.second,false);
    for(const auto* matrix:changes.matrix_objects)matrix_id(*matrix);
    for(const auto* support:changes.new_supports)support_id(*support);
    for(const auto* word:changes.words)word_id(*word);
    for(const auto* recipe:changes.recipes)recipe_id(*recipe);
    const auto handle_id=[&](const Handle& handle){
        if(handle.guard)return guard_id(*handle.guard);
        return store.object(3,checkpoint.handle_blob(handle,matrix_id(handle.core->matrix),support_id(*handle.support)));
    };
    for(auto handle:changes.handles)handle_id(impl->handles.at(handle));
    for(const auto* word:changes.prepared_words){
        const auto& handle=impl->handles.at(word->prepared_id);
        store.entry(word_id(*word),81,Blob(),uint_blob(handle_id(handle)));
    }
    for(const auto& change:changes.children){
        auto indices=change.second;
        std::sort(indices.begin(),indices.end());
        if(service)indices.erase(std::unique(indices.begin(),indices.end()),indices.end());
        std::vector<Tree> children;
        children.reserve(indices.size());
        for(auto index:indices){
            const auto& child=change.first->children.at(index);
            children.push_back(checkpoint.child_record(index,child,recipe_id(*child.recipe)));
        }
        checkpoint.child_snapshot(word_id(*change.first),std::move(children));
    }
    if(!changes.generic_words.empty()||std::any_of(changes.matrix_facts.begin(),changes.matrix_facts.end(),
            [](const auto& item){return (item.second&Cache::matrix_small)!=0;}))
        checkpoint.sql.exec("UPDATE d0_meta SET value='pid-d0-sqlite-v3' WHERE key='format' AND value<>'pid-d0-sqlite-v3'");
    for(const auto* word:changes.generic_words)
        checkpoint.generic_snapshot(word_id(*word),*impl->generic.at(word->id));
    if((bindings&Cache::bind_analysis)||!changes.recovery_analysis_keys.empty()){
        const auto binding=[&](const std::string& analysis_key){
            const auto& recipe=*impl->recipes.at(impl->l0_compiled.at(analysis_key));
            checkpoint.bind_program(Checkpoint::ProgramTable::analysis,analysis_key,recipe_id(recipe));
        };
        if(bindings&Cache::bind_analysis)binding(key);
        for(const auto* added:changes.recovery_analysis_keys)binding(*added);
    }
    if((bindings&Cache::bind_prepared)||!changes.recovery_prepared_keys.empty()){
        const auto binding=[&](const std::string& prepared_key){
            const auto& handle=impl->handles.at(impl->compiled.at(prepared_key));
            const auto table=handle.guard?Checkpoint::ProgramTable::guarded:Checkpoint::ProgramTable::prepared;
            checkpoint.bind_program(table,prepared_key,handle_id(handle));
        };
        if(bindings&Cache::bind_prepared)binding(key);
        for(const auto* added:changes.recovery_prepared_keys)binding(*added);
    }
    std::unordered_map<const Cycle*,sqlite3_int64> cycles;
    for(const auto* support:changes.full_supports)checkpoint.support_cache(support_id(*support),*support);
    for(const auto& change:changes.nodes)if(!changes.full_supports.count(change.first))
        checkpoint.support_node(support_id(*change.first),*change.second,cycles);
    for(const auto& change:changes.zero_dates){
        const auto [support,variable,mask]=change;
        if(!changes.full_supports.count(support))
            checkpoint.zero_date(support_id(*support),variable,*mask,support->zero_times.at(variable).at(*mask));
    }
    for(const auto* product:changes.matrix_products)checkpoint.product(*product,matrix_id);
    for(const auto& change:changes.reaches){
        const auto& core=*change.first;
        const auto& entry=core.projection->reaches.at(*change.second);
        store.entry(matrix_id(core.matrix),64,natural(mask_value(*change.second).v),natural(mask_value(entry).v));
    }
    for(const auto& change:changes.plans){
        const auto& core=*change.first;
        const auto& plan=core.projection->plans.at(*change.second);
        const auto target=plan.core.lock();
        if(!target)throw std::logic_error("expired matrix plan");
        Writer data;data.u(plan.indices.size());
        for(auto index:plan.indices)data.u(index);
        data.u(matrix_id(target->matrix));
        store.entry(matrix_id(core.matrix),65,natural(mask_value(*change.second).v),data.data);
    }
    for(const auto* guard:changes.guards)checkpoint.guard_snapshot(*impl,guard_id(*guard),*guard);
    checkpoint.specialized(*impl,changes.specialized_words,changes.resource_operators,changes.delta_operators,
                           word_id,recipe_id);
    for(const auto& change:changes.events){
        const auto& plan=*change.first;
        if(changes.specialized_words.count(plan.word))continue;
        const auto id=checkpoint.event_owner(plan,word_id,recipe_id);
        for(const auto* mask:change.second)checkpoint.event_answer(id,plan,*mask,plan.answers.at(*mask));
    }
    if(recovery_ids)for(auto& reference:*recovery_ids){
        const auto id=reference.id;
        sqlite3_int64 owner;
        switch(reference.kind){
        case RecoveryKind::analysis:owner=recipe_id(*impl->recipes.at(id));break;
        case RecoveryKind::word:owner=word_id(*impl->words.at(id));break;
        case RecoveryKind::guarded_word_prepared:owner=word_id(*impl->words.at(id));break;
        case RecoveryKind::prepared:owner=handle_id(impl->handles.at(id));break;
        case RecoveryKind::matrix:owner=matrix_id(*changes.recovery_matrices.at(id));break;
        case RecoveryKind::support:owner=support_id(*changes.recovery_supports.at(id));break;
        default:throw std::invalid_argument("invalid recovery ID kind");
        }
        reference.id=static_cast<std::size_t>(owner);
    }
}
#endif
void Engine::save(const std::string& path)const {
#ifdef D0_SQLITE
    const numeric_limit::Scope persisted_values(0);
    Checkpoint checkpoint(path);
    write_checkpoint(checkpoint,nullptr);
    if(impl->sessions)for(const auto& session:impl->sessions->owners)
        session->engine->write_checkpoint(checkpoint,nullptr);
    checkpoint.commit();
#else
    (void)path;throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
ServiceCheckpoint Engine::checkpoint_service(const std::string& path){
#ifdef D0_SQLITE
    if(!impl->console||!impl->console->recovery||impl->sessions)
        throw std::logic_error("service checkpoint requires one supervised engine");
    const auto before=cache_file_id(path);
    if(!impl->service_checkpoint)impl->service_checkpoint=std::make_unique<Impl::ConsoleCache>();
    auto& changes=*impl->service_checkpoint;
    changes.remember(*impl->console);
    const bool rebase=!before||changes.database!=before;
    const bool full=rebase||changes.full_checkpoint;
    const auto& ledger=impl->generic_ledger;
    const auto proofs=ledger?ledger->local_proof_count():0;
    const bool ledger_changed=changes.ledger_changed(ledger.get(),proofs);
    if(!full&&!ledger_changed&&!changes.changed())return {};
    const numeric_limit::Scope persisted_values(0);
    Checkpoint checkpoint(path);
    const auto opened=cache_file_id(path);
    if(!opened||(before&&opened!=before))throw std::runtime_error("SQLite file changed during checkpoint");
    checkpoint.keep_guard_image=!full;
    checkpoint.guard_image_before=changes.confirmed_guard.get();
    if(full)write_checkpoint(checkpoint,nullptr,false);
    else write_console_checkpoint(checkpoint,{},0,nullptr,true);
    if(ledger&&(full||ledger_changed))
        checkpoint.ledger_snapshot(*ledger,!rebase&&changes.saved_ledger?
            std::optional<std::size_t>(changes.saved_proofs):std::nullopt);
    const auto bytes=checkpoint.commit();
    if(cache_file_id(path)!=opened)throw std::runtime_error("SQLite file changed during checkpoint");
    if(full)changes.confirm_guard(nullptr);
    checkpoint.publish_guard_image(changes);
    changes.database=opened;
    changes.saved_ledger=static_cast<bool>(ledger);
    changes.saved_proofs=proofs;
    changes.committed();
    return {bytes,true,full};
#else
    (void)path;throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
std::size_t Engine::save_selected(const std::string& path,const std::vector<ProgramRequest>& programs,
                                  SqliteWindow* window)const{
#ifdef D0_SQLITE
    std::unordered_map<const Engine*,std::vector<std::string>> chosen;
    for(const auto& request:programs){
        auto key=program_key(pid_key(request.pid.v,&request.limits));
        if(impl->sessions){
            const auto hit=impl->sessions->roots.find(key);
            if(hit!=impl->sessions->roots.end()){
                chosen[hit->second->engine.get()].push_back(std::move(key));
                continue;
            }
        }
        if(impl->l0_compiled.count(key)||impl->compiled.count(key))chosen[this].push_back(std::move(key));
    }
    if(chosen.empty())return 0;
    const SqliteWindow::Impl::Borrowed borrowed(window?window->impl.get():nullptr,path,true);
    Checkpoint checkpoint(path,borrowed.sql,window?&window->impl->write_retry:nullptr);
    for(auto& item:chosen){
        auto& keys=item.second;
        std::sort(keys.begin(),keys.end());
        item.first->write_checkpoint(checkpoint,&keys);
    }
    if(window)window->impl->verify_file();
    const auto bytes=checkpoint.commit();
    if(window)window->impl->verify_file();
    return bytes;
#else
    (void)path;(void)programs;(void)window;throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
std::size_t Engine::checkpoint_console(const std::string& path,const ProgramRequest& program,
                                        SqliteWindow* window){
#ifdef D0_SQLITE
    if(!impl->console||!impl->console->persist)return save_selected(path,{program},window);
    auto& state=*impl->console;
    const auto key=pid_key(program.pid.v,&program.limits);
    Engine* owner=this;
    if(impl->sessions){
        const auto found=impl->sessions->roots.find(key);
        if(found!=impl->sessions->roots.end())owner=found->second->engine.get();
    }
    using Cache=Impl::ConsoleCache;
    const unsigned kinds=(owner->impl->l0_compiled.count(key)?Cache::bind_analysis:0u)|
        (owner->impl->compiled.count(key)?Cache::bind_prepared:0u);
    if(!kinds)return 0;
    auto& changes=*owner->impl->console;
    const auto before=cache_file_id(path);
    state.observe_file(before);
    const auto known=changes.stored_bindings.find(key);
    const unsigned confirmed=(known!=changes.stored_bindings.end()&&
        known->second.generation==state.database_generation)?known->second.kinds:0u;
    const unsigned bindings=kinds&~confirmed;
    const bool rebase=changes.saved_generation!=state.database_generation;
    // A late tracker cannot enumerate knowledge learned before it was enabled.
    const bool full=changes.full_checkpoint||rebase||(changes.recovery_baseline_pending&&bindings)||
        ((bindings&Cache::bind_prepared)&&!changes.complete_manifest);
    const auto& ledger=owner->impl->generic_ledger;
    const auto proofs=ledger?ledger->local_proof_count():0;
    const bool ledger_changed=changes.ledger_changed(ledger.get(),proofs);
    if(!full&&!bindings&&!ledger_changed&&!changes.changed()){
        ++state.stats.empty_checkpoints;
        return 0;
    }
    auto& stored=changes.stored_bindings.try_emplace(key).first->second;
    const SqliteWindow::Impl::Borrowed borrowed(window?window->impl.get():nullptr,path,true);
    Checkpoint checkpoint(path,borrowed.sql,window?&window->impl->write_retry:nullptr);
    const auto opened=cache_file_id(path);
    if(!opened||(before&&opened!=before))throw std::runtime_error("SQLite file changed during checkpoint");
    checkpoint.keep_guard_image=!full;
    checkpoint.guard_image_before=state.confirmed_guard.get();
    if(full){
        const std::vector<std::string> keys{key};
        owner->write_checkpoint(checkpoint,&keys,false);
    }else owner->write_console_checkpoint(checkpoint,key,bindings);
    if(ledger&&(rebase||ledger_changed))
        checkpoint.ledger_snapshot(*ledger,!rebase&&changes.saved_ledger?
            std::optional<std::size_t>(changes.saved_proofs):std::nullopt);
    const auto bytes=checkpoint.commit();
    if(cache_file_id(path)!=opened)throw std::runtime_error("SQLite file changed during checkpoint");
    checkpoint.publish_guard_image(state);
    state.stats.objects_visited+=checkpoint.store.objects_visited;
    state.stats.facts_visited+=checkpoint.store.facts_visited;
    ++state.stats.checkpoints;
    if(full)++state.stats.full_checkpoints;
    state.database=opened;
    changes.saved_generation=state.database_generation;
    stored={state.database_generation,kinds};
    changes.saved_ledger=static_cast<bool>(ledger);
    changes.saved_proofs=proofs;
    if(owner->impl->service_checkpoint)owner->impl->service_checkpoint->remember(changes);
    changes.committed();
    return bytes;
#else
    (void)path;(void)program;(void)window;throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
RecoveryCheckpoint Engine::checkpoint_recovery(RecoveryCache& storage,const std::vector<RecoveryId>& ids,
                                                std::size_t remaining_bytes,bool capture_changes){
#ifdef D0_SQLITE
    track_recovery_cache();
    if(impl->sessions)throw std::logic_error("checkpoint requires a single recovery engine");
    auto& cache=*impl->console;
    const auto& ledger=impl->generic_ledger;
    const auto proofs=ledger?ledger->local_proof_count():0;
    const bool ledger_changed=cache.ledger_changed(ledger.get(),proofs);
    RecoveryCheckpoint result;
    if(!cache.recovery_baseline_pending&&!cache.changed()&&!ledger_changed&&ids.empty())return result;
    const numeric_limit::Scope persisted_values(0);
    auto& recovery=*storage.impl;
    auto& capture=recovery.capture;
    capture.writer.data.clear();
    capture.maximum=remaining_bytes;
    capture.active=recovery.memory&&capture_changes;
    capture.journal_full=false;
    try{
        Checkpoint checkpoint("",&recovery.sql);
        result.ids=ids;
        const bool full=cache.full_checkpoint||cache.recovery_baseline_pending;
        if(cache.preserve_guard_preparation){
            const auto remember=[&](const Word& word){
                result.ids.push_back({RecoveryKind::guarded_word_prepared,word.id});
            };
            if(full){
                for(const auto& word:impl->words)
                    if(word->family==Family::guarded&&word->prepared_id!=pending)remember(*word);
            }else for(const auto* word:cache.recovery_guard_prepared)remember(*word);
        }
        checkpoint.keep_guard_image=!full;
        checkpoint.guard_image_before=cache.confirmed_guard.get();
        if(full)write_checkpoint(checkpoint,nullptr,false,&result.ids);
        else write_console_checkpoint(checkpoint,{},0,&result.ids);
        if(ledger&&(full||ledger_changed))
            checkpoint.ledger_snapshot(*ledger,!full&&cache.saved_ledger?
                std::optional<std::size_t>(cache.saved_proofs):std::nullopt);
        result.bytes=checkpoint.commit();
        checkpoint.publish_guard_image(cache);
        ++cache.stats.checkpoints;
        if(full)++cache.stats.full_checkpoints;
        cache.stats.objects_visited+=checkpoint.store.objects_visited;
        cache.stats.facts_visited+=checkpoint.store.facts_visited;
        cache.saved_ledger=static_cast<bool>(ledger);
        cache.saved_proofs=proofs;
        if(impl->service_checkpoint)impl->service_checkpoint->remember(cache);
        cache.committed();
        cache.recovery_baseline_pending=false;
    }catch(...){
        capture.active=false;
        std::string{}.swap(capture.writer.data);
        if(capture.journal_full){
            result.ids.clear();
            result.journal_full=true;
            return result;
        }
        throw;
    }
    capture.active=false;
    result.changes=std::move(capture.writer.data);
    return result;
#else
    (void)storage;(void)ids;(void)remaining_bytes;(void)capture_changes;
    throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
std::vector<RecoveryId> Engine::restore_recovery(RecoveryCache& storage,std::vector<RecoveryId> ids,
                                                bool preserve_guard_preparation){
    load_impl("",nullptr,true,true,nullptr,nullptr,nullptr,&storage,&ids);
    if(preserve_guard_preparation){
        // The SQLite guard object provides a handle for the loaded program.
        // Only the recovery manifest knows whether its Word was prepared.
        std::vector<bool> prepared(impl->words.size());
        for(const auto& reference:ids)if(reference.kind==RecoveryKind::guarded_word_prepared)
            prepared.at(reference.id)=true;
        for(const auto& word:impl->words)
            if(word->family==Family::guarded&&!prepared[word->id])word->prepared_id=pending;
    }
    track_recovery_cache(preserve_guard_preparation);
    impl->console->full_checkpoint=false;
    return ids;
}
RecoveryCheckpoint Engine::checkpoint_recovery_for(RecoveryCache& storage,mpz_srcptr pid,
                                                    const pid_limits* limits,
                                                    std::size_t remaining_bytes){
#ifdef D0_SQLITE
    auto& recovery=*storage.impl;
    if(!recovery.memory)throw std::logic_error("expected an in-memory recovery cache");
    const auto key=pid_key(pid,limits);
    const Engine* owner=this;
    if(impl->sessions){
        const auto found=impl->sessions->roots.find(key);
        if(found!=impl->sessions->roots.end())owner=found->second->engine.get();
    }
    if(!owner->impl->l0_compiled.count(key)&&!owner->impl->compiled.count(key))
        throw std::invalid_argument("unknown recovery program");
    const numeric_limit::Scope persisted_values(0);
    auto& capture=recovery.capture;
    capture.writer.data.clear();
    capture.maximum=remaining_bytes;
    capture.journal_full=false;
    capture.active=true;
    RecoveryCheckpoint result;
    try{
        Checkpoint checkpoint("",&recovery.sql);
        const std::vector<std::string> keys{key};
        owner->write_checkpoint(checkpoint,&keys);
        result.bytes=checkpoint.commit();
    }catch(...){
        capture.active=false;
        std::string{}.swap(capture.writer.data);
        if(!capture.journal_full)throw;
        result.journal_full=true;
        return result;
    }
    capture.active=false;
    result.changes=std::move(capture.writer.data);
    return result;
#else
    (void)storage;(void)pid;(void)limits;(void)remaining_bytes;
    throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
void Engine::load(const std::string& path){load_impl(path,nullptr,true);}
std::size_t Engine::load_selected(const std::string& path,const std::vector<ProgramRequest>& programs,bool learned,
                                  SqliteWindow* window){
    return load_impl(path,&programs,learned,false,nullptr,window);
}
std::size_t Engine::load_impl(const std::string& path,const std::vector<ProgramRequest>* programs,bool learned,
                              bool accept_empty,const Engine* proof_source,SqliteWindow* window,
                              std::unique_ptr<GuardImage>* guard_image,RecoveryCache* recovery,
                              std::vector<RecoveryId>* recovery_ids) {
    if(!empty())throw std::invalid_argument("load requires an empty engine");
#ifdef D0_SQLITE
    // Existing snapshots can contain quantities from an unlimited engine.
    const numeric_limit::Scope persisted_values(0);
    const auto service_base=!programs&&!recovery&&impl->console&&impl->console->recovery?
        cache_file_id(path):std::nullopt;
    std::optional<Sql> connection;
    const SqliteWindow::Impl::Borrowed borrowed(window?window->impl.get():nullptr,path,false);
    auto& sql=recovery?recovery->impl->sql:borrowed.sql?*borrowed.sql:
        connection.emplace(path,false,false,false,window?&window->impl->read_retry:nullptr);
    if(window&&!borrowed.sql)window->impl->verify_file();
    if(programs){
        if(borrowed.sql)sql.prepare_selection();
        else sql.exec("PRAGMA temp_store=MEMORY");
    }
    Transaction transaction(sql,"BEGIN");
    if(accept_empty){
        Statement present(sql,"SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1");
        if(present.step()!=SQLITE_ROW){
            if(recovery_ids&&!recovery_ids->empty())throw std::invalid_argument("missing recovery IDs");
            sql.confirmed();
            return 0;
        }
    }
    gate(sql,false);
    const auto table_exists=[&](const char* query){Statement s(sql,query);return s.step()==SQLITE_ROW;};
    const bool guard_table=table_exists("SELECT 1 FROM sqlite_master WHERE type='table' AND name='d0_guard_programs'");
    const bool l0_table=table_exists("SELECT 1 FROM sqlite_master WHERE type='table' AND name='l0_programs'");
    std::unordered_set<sqlite3_int64> verified;
    const auto matched=programs?select_structure(sql,*programs,guard_table,l0_table,verified):0;
    if(programs&&!matched){
        if(window)window->impl->verify_file();
        sql.confirmed();return 0;
    }
    Engine fresh;
    std::unique_ptr<GuardImage> pending_guard;
    std::unordered_map<sqlite3_int64,Impl::GuardIdentity> selected_guards;
    if(programs&&learned&&matched)select_learned(sql,verified,[&](sqlite3_int64 owner,sqlite3_int64 kind,
                                                                std::string_view data,bool derive_lanes){
        std::vector<std::pair<unsigned,Blob>> identities;
        Impl::GuardIdentity delta;
        const auto* identity=&delta;
        if(kind==5){
            const auto found=selected_guards.emplace(owner,Impl::read_guard_identity(read_tree(data)));
            identity=&found.first->second;
            if(!derive_lanes||data.size()>65536||identity->second.size()<2)return identities;
        }else{
            Reader header(data);
            if(header.u()!=3||header.u()!=3||tree_size(read_tree(header))!=1)return identities;
            delta.first=tree_size(read_tree(header));
            if(header.u()!=3)return identities;
            const auto count=header.size();
            if(count<2||!delta.first||(delta.first-1)/6>=count)return identities;
            const auto tree=read_tree(data);
            for(const auto& row:fields(fields(tree,3)[2]))delta.second.push_back(Impl::read_row_tree(row,delta.first,false));
        }
        for(const auto& lane:flat_additive_lanes(identity->first,identity->second)){
            GuardWriter wire;
            wire.group(3);wire.integer(std::size_t{1});wire.integer(lane.map.size());wire.group(lane.rows.size());
            bool deltas=false,guards=false;
            for(const auto& row:lane.rows){
                deltas|=row.size[0]==2;
                guards|=row.size[1]!=0;
                wire.group(3);
                for(unsigned role=0;role<3;++role){
                    wire.group(row.size[role]);
                    for(unsigned i=0;i<row.size[role];++i)wire.integer(static_cast<std::size_t>(row.variable[role][i]));
                }
            }
            identities.emplace_back(!deltas&&guards?5u:6u,std::move(wire.data));
        }
        return identities;
    });
    const bool restore_runtime=!programs||(learned&&matched&&table_exists(
        "SELECT 1 FROM temp.selected_objects AS r CROSS JOIN d0_entries AS e ON e.owner=r.id WHERE e.slot=140 LIMIT 1"));
    bool have_readers=false;
    std::optional<std::size_t> service_proofs;
    if(restore_runtime&&table_exists("SELECT 1 FROM sqlite_master WHERE type='table' AND name='l0_runtime'")){
        Statement records(sql,"SELECT (SELECT value FROM l0_runtime WHERE key='ledger'),"
                              "(SELECT value FROM l0_runtime WHERE key='proofs'),"
                              "EXISTS(SELECT 1 FROM l0_runtime WHERE key='ledger'),"
                              "EXISTS(SELECT 1 FROM l0_runtime WHERE key GLOB 'reader:v1:*')");
        records.step();
        have_readers=records.id(3)!=0;
        const auto* previous=proof_source?proof_source->impl->ledger_snapshot.get():nullptr;
        const auto profile_type=sqlite3_column_type(records.p,0),proof_type=sqlite3_column_type(records.p,1);
        const bool profile_present=records.id(2)!=0;
        if(previous&&previous->profile_present==profile_present&&previous->profile_type==profile_type&&
           previous->proof_type==proof_type&&records.blob_equals(0,previous->profile)&&
           records.blob_equals(1,previous->proofs)){
            fresh.impl->generic_ledger=previous->base->mount();
            fresh.impl->owns_ledger_base=false;
            fresh.impl->needs_ledger_profile=previous->profile.empty()||profile_type!=SQLITE_BLOB||proof_type!=SQLITE_BLOB;
        }else if(profile_present||proof_type!=SQLITE_NULL){
            auto profile=records.blob(0),proofs=records.blob(1);
            std::size_t nodes=65536,bytes=8u<<20;
            if(!profile.empty()){const auto tree=read_tree(profile);const auto& f=fields(tree,3);if(tree_size(f[0])!=1)throw std::invalid_argument("invalid L0 ledger profile");nodes=tree_size(f[1]);bytes=tree_size(f[2]);}
            const bool complete_profile=!profile.empty()&&!proofs.empty()&&
                profile_type==SQLITE_BLOB&&proof_type==SQLITE_BLOB;
            if(accept_empty&&!proofs.empty()){
                auto base=l0::Ledger::validated_base(proofs,nodes,bytes,previous?previous->base.get():nullptr);
                fresh.impl->generic_ledger=base->mount();
                fresh.impl->needs_ledger_profile=profile.empty()||profile_type!=SQLITE_BLOB||proof_type!=SQLITE_BLOB;
                fresh.impl->ledger_snapshot=std::make_unique<Impl::LedgerSnapshot>(
                    Impl::LedgerSnapshot{std::nullopt,std::move(profile),std::move(proofs),std::move(base),
                                         profile_type,proof_type,profile_present});
            }else{
                fresh.impl->generic_ledger=std::make_shared<l0::Ledger>(nodes,bytes);
                if(!proofs.empty()){
                    fresh.impl->generic_ledger->import_state(proofs);
                    if(fresh.impl->generic_ledger->max_nodes()!=nodes||fresh.impl->generic_ledger->max_bytes()!=bytes)
                        throw std::invalid_argument("conflicting L0 global ledger profile");
                }
            }
            if(service_base&&complete_profile)
                service_proofs=fresh.impl->generic_ledger->local_proof_count();
        }
    }
    struct Object {unsigned kind;Blob data;};std::unordered_map<sqlite3_int64,Object> objects;
    std::unordered_map<sqlite3_int64,std::shared_ptr<Matrix>> matrices;
    std::unordered_map<sqlite3_int64,std::shared_ptr<Core>> cores;
    std::unordered_map<sqlite3_int64,std::shared_ptr<Support>> supports;
    std::unordered_map<sqlite3_int64,std::shared_ptr<Cycle>> cycles;
    std::unordered_map<sqlite3_int64,sqlite3_int64> cycle_support;
    std::unordered_map<sqlite3_int64,std::size_t> prepared;
    std::unordered_map<sqlite3_int64,std::shared_ptr<GuardFlow>> guards;
    std::unordered_map<sqlite3_int64,std::shared_ptr<Word>> words;
    std::unordered_map<sqlite3_int64,std::shared_ptr<Recipe>> recipes;
    std::unordered_map<sqlite3_int64,std::shared_ptr<EventPlan>> plans;
    std::unordered_map<sqlite3_int64,std::shared_ptr<SparseOperator>> delta_ops;
    struct SavedResourceOperator {
        sqlite3_int64 matrix;
        RectRows debit;
        std::shared_ptr<ResourceOperator> dense;
        bool sparse_edge=false;
    };
    std::unordered_map<sqlite3_int64,SavedResourceOperator> resource_ops;
    std::unordered_map<sqlite3_int64,std::shared_ptr<Word>> resource_plans,reduction_plans,extension_plans;
    std::unordered_map<sqlite3_int64,std::vector<ReturnRecord>> return_loaded;
    std::vector<std::tuple<std::shared_ptr<ResourceOperator>,std::size_t,std::shared_ptr<ResourceOperator>>> resource_powers;
    std::unordered_map<Core*,std::map<std::size_t,std::shared_ptr<Matrix>>> square_records;
    std::unordered_map<Core*,std::map<std::size_t,Vector>> coefficient_records;
    const auto check_ladder=[](const auto& records){
        std::size_t next=1; // The base is already present in an interned Core.
        for(const auto& item:records)
            if(item.first&&item.first!=next++)throw InvalidCacheData("missing cached square prefix");
    };
    const auto restore_squares=[&]{
        for(auto& record:square_records){
            auto& squares=record.first->squares;
            check_ladder(record.second);
            for(auto& item:record.second)
                if(item.first<squares.size())squares[item.first]=std::move(item.second);
                else squares.push_back(std::move(item.second));
        }
        square_records.clear();
    };
    std::unordered_set<sqlite3_int64> claimed_matrices;
    const auto object_id=cache_object_id;
    auto matrix=[&](sqlite3_int64 id)->std::shared_ptr<Matrix>{auto found=matrices.find(id);if(found==matrices.end())throw InvalidCacheData("missing cache matrix");claimed_matrices.insert(id);return found->second;};
    auto core=[&](sqlite3_int64 id)->std::shared_ptr<Core>{
        if(auto found=cores.find(id);found!=cores.end())return found->second;
        auto source=matrices.find(id);
        if(source==matrices.end())throw InvalidCacheData("missing cache matrix");
        claimed_matrices.insert(id);
        auto c=source->second.use_count()==1?
            fresh.impl->intern(std::move(*source->second)):fresh.impl->intern(*source->second);
        // The alias stays within this Impl, which owns the Core for its lifetime.
        // Consumers that arrived first keep their original owning reference.
        source->second=c->squares[0];
        cores.emplace(id,c);
        return c;
    };
    const auto resource_op=[&](sqlite3_int64 id)->const std::shared_ptr<ResourceOperator>&{
        auto& saved=resource_ops.at(id);
        if(!saved.dense)saved.dense=fresh.impl->resource_operator(core(saved.matrix),std::move(saved.debit));
        return saved.dense;
    };
    auto valid_mask=[](mpz_srcptr mask,std::size_t n){if(mpz_sgn(mask)&&mpz_sizeinbase(mask,2)>n)throw InvalidCacheData("cached mask outside matrix width");};
    bool foreign_objects=false;
    {Statement s(sql,programs?
        "SELECT o.id,o.kind,CASE WHEN o.kind BETWEEN 1 AND 17 AND NOT (?1 AND o.kind=5) THEN o.hash END,"
        "CASE WHEN o.kind BETWEEN 1 AND 17 AND NOT (?1 AND o.kind=5) THEN o.data END "
        "FROM temp.selected_objects AS r CROSS JOIN d0_objects AS o ON o.id=r.id":
        "SELECT id,kind,CASE WHEN kind BETWEEN 1 AND 17 THEN hash END,"
        "CASE WHEN kind BETWEEN 1 AND 17 THEN data END FROM d0_objects");
        if(programs)s.id(1,learned);
        while(s.step()==SQLITE_ROW){
            const auto id=s.id(0),kind=s.id(1);
            if(id<=0||kind<1)throw InvalidCacheData("invalid cache object");
            foreign_objects|=kind>17;
            if(kind<=17&&!verified.count(id))check_object_hash(s,2,3);
            const auto type=static_cast<unsigned>(std::min<sqlite3_int64>(kind,std::numeric_limits<unsigned>::max()));
            // A foreign owner is needed to skip its facts, but its payload
            // belongs to the other cache and stays in the original file.
            const bool has_data=kind<=17&&!(programs&&learned&&kind==5);
            objects.emplace(id,Object{type,has_data?s.blob(3):Blob()});
        }}
    for(const auto& item:objects){
        if(item.second.kind==1)matrices.emplace(item.first,std::make_shared<Matrix>(decode_matrix(item.second.data)));
        else if(item.second.kind==2)supports.emplace(item.first,fresh.impl->intern_support(decode_support(item.second.data)));
    }
    for(const auto& item:objects)if(item.second.kind==4){
        Reader r(item.second.data);
        const auto owner=object_id(r.u());
        const auto& support=cache_reference(supports,owner,"missing cached cycle support");
        const auto count=r.items();
        if(!count)throw InvalidCacheData("empty cached cycle");
        auto cycle=std::make_shared<Cycle>();cycle->states.reserve(count);
        std::unordered_map<std::string,bool> seen;
        for(std::size_t i=0;i<count;++i){
            auto state=r.n();valid_mask(state.v,support->n);
            if((i&&mpz_cmp(state.v,cycle->states[0].v)<0)||!seen.emplace(state.str(),true).second)
                throw InvalidCacheData("noncanonical cached cycle");
            cycle->states.push_back(std::move(state));
        }
        r.end();cycles.emplace(item.first,std::move(cycle));cycle_support.emplace(item.first,owner);
    }
    for(const auto& item:objects)if(item.second.kind==3){
        Reader r(item.second.data);
        Handle h;h.width=r.size();
        const auto count=r.items(1,2,h.width);
        for(std::size_t i=0;i<count;++i){
            const auto at=r.size();
            if(at>=h.width||(!h.active.empty()&&at<=h.active.back()))
                throw InvalidCacheData("invalid cached active map");
            h.active.push_back(at);
        }
        h.core=core(object_id(r.u()));
        h.support=cache_reference(supports,object_id(r.u()),"missing cached prepared support");
        r.end();
        if(h.core->matrix.n!=count||h.support->n!=h.width)
            throw InvalidCacheData("cached prepared dimensions disagree");
        Vector expected(h.width);
        for(std::size_t i=0;i<count;++i)for(std::size_t j=0;j<count;++j)
            if(!zero(h.core->matrix.a[i*count+j]))setbit(expected[h.active[i]].v,h.active[j]);
        for(std::size_t i=0;i<h.width;++i)if(mpz_cmp(expected[i].v,h.support->rows[i].v))
            throw InvalidCacheData("cached prepared support disagrees");
        prepared.emplace(item.first,fresh.impl->prepared(std::move(h)));
    }
    for(const auto& item:objects)if(item.second.kind==5){
        auto [guard_width,guard_rows]=programs&&learned?std::move(selected_guards.at(item.first)):
                                                       Impl::read_guard_identity(read_tree(item.second.data));
        auto g=fresh.impl->guard_flow(guard_width,std::move(guard_rows));
        guards.emplace(item.first,g);
        Handle h;h.width=g->width;h.guard=g;
        h.active.resize(h.width);
        std::iota(h.active.begin(),h.active.end(),std::size_t{0});
        const auto id=fresh.impl->prepared(std::move(h));
        prepared.emplace(item.first,id);
        auto w=fresh.impl->word(g->width,g->program);
        w->prepared_id=id;
        words.emplace(item.first,std::move(w));
    }
    for(const auto& item:objects)if(item.second.kind==6||item.second.kind==8)words.emplace(item.first,fresh.impl->read_word_identity(read_tree(item.second.data),item.second.kind==8));
    for(const auto& item:objects)if(item.second.kind==7){
        const auto tree=read_tree(item.second.data);
        const auto& top=fields(tree,3);
        if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported recipe version");
        const auto width=tree_size(top[1]);
        std::size_t missing=width;
        std::vector<Part> parts;
        for(const auto& t:fields(top[2])){
            const auto& p=fields(t,2);
            const auto word=words.find(object_id(tree_size(p[0])));
            if(word==words.end())throw InvalidCacheData("missing recipe word");
            Part part;
            part.word=word->second;
            const auto& mapping=fields(p[1],part.word->width);
            for(const auto& v:mapping)part.map.push_back(tree_size(v));
            missing-=std::min(missing,mapping.size());
            parts.push_back(std::move(part));
        }
        if(missing)throw InvalidCacheData("component recipe width exceeds its mapped coordinates");
        recipes.emplace(item.first,fresh.impl->intern_recipe(width,std::move(parts)));
    }
    for(const auto& item:objects)if(item.second.kind==12){const auto tree=read_tree(item.second.data);const auto& top=fields(tree,3);if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported sparse delta operator version");auto width=tree_size(top[1]);if(!width)throw std::invalid_argument("empty sparse delta operator width");ChangedRows rows;auto empty=std::make_shared<const SparseRow>();std::size_t prior=pending;for(const auto& record:fields(top[2])){const auto& row=fields(record,2);auto index=tree_size(row[0]);if(index>=width||(prior!=pending&&index<=prior))throw std::invalid_argument("invalid sparse delta row order");prior=index;SparseRow terms;for(const auto& record_term:fields(row[1])){const auto& term=fields(record_term,2);auto col=tree_size(term[0]);auto coefficient=natural_tree(term[1]);if(col>=width||zero(coefficient)||(!terms.empty()&&col<=terms.back().first))throw std::invalid_argument("invalid sparse delta term");terms.emplace_back(col,coefficient);}if(terms.size()==1&&terms.front().first==index&&one(terms.front().second))throw std::invalid_argument("sparse delta operator stores an identity row");rows.emplace(index,terms.empty()?empty:std::make_shared<const SparseRow>(std::move(terms)));}delta_ops.emplace(item.first,fresh.impl->intern_delta_operator(width,std::move(rows)));}
    for(const auto& item:objects)if(item.second.kind==15){
        const auto tree=read_tree(item.second.data);const auto& top=fields(tree,3);
        if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported resource operator version");
        const auto matrix_id=object_id(tree_size(top[1]));
        const auto n=matrix(matrix_id)->n;
        const auto& records=fields(top[2]);
        if(!n||records.empty())throw std::invalid_argument("empty resource operator");
        RectRows debit;debit.reserve(records.size());
        for(const auto& record:records){
            auto& row=debit.emplace_back();const auto& terms=fields(record);row.reserve(terms.size());
            for(const auto& entry:terms){
                const auto& term=fields(entry,2);auto col=tree_size(term[0]);auto coefficient=natural_tree(term[1]);
                if(col>=n||zero(coefficient)||(!row.empty()&&col<=row.back().first))throw std::invalid_argument("invalid resource observer row");
                row.emplace_back(col,std::move(coefficient));
            }
        }
        resource_ops.emplace(item.first,SavedResourceOperator{matrix_id,std::move(debit),{}});
    }
    for(const auto& item:objects)if(item.second.kind==14){const auto tree=read_tree(item.second.data);const auto& top=fields(tree,4);if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported finite source plan version");auto wid=object_id(tree_size(top[1]));auto w=words.at(wid);if(objects.at(wid).kind!=6||!w->resource())throw std::invalid_argument("word has no finite source certificate");std::vector<std::size_t> resources;for(const auto& t:fields(top[2]))resources.push_back(tree_size(t));if(resources!=w->resource()->resources||fields(top[3]).size()!=w->width)throw std::invalid_argument("resource certificate differs");for(std::size_t i=0;i<w->width;++i)if(mpz_cmp(natural_tree(fields(top[3])[i]).v,w->resource()->weights[i].v))throw std::invalid_argument("finite source potential differs");resource_plans.emplace(item.first,w);}
    for(const auto& item:objects)if(item.second.kind==13){const auto tree=read_tree(item.second.data);const auto& top=fields(tree,4);if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported reduction version");auto wid=object_id(tree_size(top[1]));auto w=words.at(wid);if(objects.at(wid).kind!=6||!w->reduction())throw std::invalid_argument("word has no reduction certificate");std::vector<std::size_t> dead;std::vector<std::pair<std::size_t,std::size_t>> pairs;for(const auto& t:fields(top[2]))dead.push_back(tree_size(t));for(const auto& t:fields(top[3])){const auto& pair=fields(t,2);pairs.emplace_back(tree_size(pair[0]),tree_size(pair[1]));}if(dead!=w->reduction()->dead||pairs!=w->reduction()->pairs)throw std::invalid_argument("reduction certificate differs");reduction_plans.emplace(item.first,w);}
    for(const auto& item:objects)if(item.second.kind==16){
        const auto t=read_tree(item.second.data);const auto& f=fields(t,4);if(tree_size(f[0])!=1)throw std::invalid_argument("unsupported extension version");auto wid=object_id(tree_size(f[1]));auto w=words.at(wid);auto tag=tree_size(f[2]);if(objects.at(wid).kind!=6||!w->extension()||w->extension()->kind!=tag)throw std::invalid_argument("extension family differs from source");
        const auto& p=*w->extension();Tree expected;
        if(tag==1){std::vector<sqlite3_int64> rids(fresh.impl->recipes.size());for(const auto& r:recipes)rids.at(r.second->id)=r.first;expected=prefix_tree(p,rids);}
        else if(tag==2)expected=pair_tree(*p.pair);
        else if(tag==3)expected=return_spec_tree(fresh.impl->returns_plan(*w));
        // EXTENSION_LOAD_CERTIFICATE
        else throw std::invalid_argument("unknown extension persistence family");
        if(tree_blob(expected)!=tree_blob(f[3]))throw std::invalid_argument("extension certificate differs from source");extension_plans.emplace(item.first,w);
    }
    for(const auto& item:objects)if(item.second.kind==9){const auto tree=read_tree(item.second.data);const auto& top=fields(tree,4);if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported event plan version");auto wid=object_id(tree_size(top[1]));if(objects.at(wid).kind!=6)throw std::invalid_argument("event plan requires a delta word");auto word=words.at(wid);std::shared_ptr<Recipe> background;if(top[2].kind){auto rid=object_id(tree_size(top[2]));if(objects.at(rid).kind!=7)throw std::invalid_argument("event plan requires a background recipe");background=recipes.at(rid);}std::vector<std::size_t> map;for(const auto& v:fields(top[3]))map.push_back(tree_size(v));plans.emplace(item.first,fresh.impl->adopt_events(*word,std::move(background),std::move(map)));}
    for(const auto& item:objects)if(item.second.kind==10){const auto tree=read_tree(item.second.data);const auto& top=fields(tree,5);if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported finite plan version");auto wid=object_id(tree_size(top[1]));auto kind=objects.at(wid).kind;if(kind!=5&&kind!=6)throw std::invalid_argument("finite plan requires D0 word");auto word=words.at(wid);auto selected=Impl::finite_rows(*word);std::vector<bool> stored(selected.size(),false);std::size_t previous=pending;for(const auto& index:fields(top[4])){auto pc=tree_size(index);if(pc>=stored.size()||(previous!=pending&&pc<=previous))throw std::invalid_argument("invalid finite transfer certificate");stored[pc]=true;previous=pc;}if(stored!=selected||std::find(stored.begin(),stored.end(),true)==stored.end())throw std::invalid_argument("finite transfer certificate differs");std::shared_ptr<Recipe> background;if(top[2].kind){auto rid=object_id(tree_size(top[2]));if(objects.at(rid).kind!=7)throw std::invalid_argument("finite plan requires background recipe");background=recipes.at(rid);}std::vector<std::size_t> map;for(const auto& v:fields(top[3]))map.push_back(tree_size(v));auto plan=fresh.impl->adopt_events(*word,std::move(background),std::move(map),&selected);if(word->guard)word->guard->finite_checked=true;plans.emplace(item.first,std::move(plan));}
    for(const auto& item:objects)if(item.second.kind==11){const auto tree=read_tree(item.second.data);const auto& top=fields(tree,5);if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported finite delta plan version");auto wid=object_id(tree_size(top[1]));if(objects.at(wid).kind!=6)throw std::invalid_argument("finite delta plan requires a delta word");auto word=words.at(wid);if(!word->finitely_replenished)throw std::invalid_argument("word has no finite delta certificate");const auto& selected=fresh.impl->delta_certificates.at(word->id);std::vector<bool> stored(selected.size(),false);std::size_t prior=pending;for(const auto& record:fields(top[4])){auto pc=tree_size(record);if(pc>=stored.size()||(prior!=pending&&pc<=prior))throw std::invalid_argument("invalid finite delta certificate");stored[pc]=true;prior=pc;}if(stored!=selected)throw std::invalid_argument("finite delta certificate differs");std::shared_ptr<Recipe> background;if(top[2].kind){auto rid=object_id(tree_size(top[2]));if(objects.at(rid).kind!=7)throw std::invalid_argument("finite delta plan requires a background recipe");background=recipes.at(rid);}std::vector<std::size_t> map;for(const auto& v:fields(top[3]))map.push_back(tree_size(v));plans.emplace(item.first,fresh.impl->adopt_events(*word,std::move(background),std::move(map),nullptr,true));}
    std::unordered_map<sqlite3_int64,Blob> activity_records;
    const char* full_entries=foreign_objects?
        "SELECT e.owner,e.slot,e.key,e.value FROM d0_entries AS e "
        "WHERE NOT EXISTS(SELECT 1 FROM d0_objects AS o WHERE o.id=e.owner AND o.kind>17) "
        "ORDER BY e.slot,e.owner":
        "SELECT owner,slot,key,value FROM d0_entries ORDER BY slot,owner";
    {Statement s(sql,!programs?full_entries:
        learned?"SELECT e.owner,e.slot,e.key,e.value FROM temp.selected_objects AS r CROSS JOIN d0_entries AS e ON e.owner=r.id ORDER BY e.slot,e.owner":
        "SELECT e.owner,e.slot,e.key,e.value FROM temp.selected_objects AS r CROSS JOIN d0_entries AS e ON e.owner=r.id WHERE e.slot IN (81,82) ORDER BY e.slot,e.owner");
        std::optional<Statement> reader_lookup;
        if(have_readers)reader_lookup.emplace(sql,reader_lookup_sql);
        while(s.step()==SQLITE_ROW){auto owner=s.id(0),slot=s.id(1);auto kind=cache_reference(objects,owner,"missing cache entry owner").kind;if(kind>17)continue;
        if(slot>2&&!square_records.empty())restore_squares();
        const bool guard_blob=guard_image&&kind==5&&slot==80;
        const auto key=s.cache_blob(2),value=s.cache_blob(3);Reader k(key),v(value);
        if(slot==140){
            if((kind!=5&&kind!=6)||!key.empty())throw std::invalid_argument("invalid generic L0 owner/key");
            const auto recipe=reader_lookup?load_cached_reader(*reader_lookup,owner):std::nullopt;
            const auto word=words.at(owner);
            if(!fresh.impl->generic_ledger)fresh.impl->generic_ledger=std::make_shared<l0::Ledger>();
            Blob snapshot(value);
            const auto profile=generic_profile(snapshot,word->width,recipe);
            auto plan=std::make_unique<l0::Program>(word->width,word->rows(),profile,fresh.impl->generic_ledger);
            plan->import_state(snapshot);
            if(!fresh.impl->generic.emplace(word->id,std::move(plan)).second)throw std::invalid_argument("duplicate generic L0 word");
            continue;
        }
        if(slot==141){
            if(kind!=1||!key.empty())throw std::invalid_argument("invalid small-power owner/key");
            const auto c=core(owner);const auto tree=read_tree(value);const auto& f=fields(tree,4);
            const auto version=tree_size(f[0]),degree=fields(f[1]).size();
            if((version!=1&&version!=2)||(version==1&&(c->matrix.n<4||c->matrix.n>6||degree!=c->matrix.n))||(version==2&&(c->matrix.n<7||c->matrix.n>16||!degree||degree>c->matrix.n)))throw std::invalid_argument("invalid small-power version/width");
            auto plan=std::make_unique<SmallPower>();plan->modulus=small_vector(f[1],degree);
            for(const auto& id:fields(f[2],degree))plan->basis.push_back(matrix(object_id(tree_size(id))));
            const bool valid=version==1?small_power::validate_basis(c->matrix,plan->modulus,plan->basis):small_power::validate_annihilator(c->matrix,plan->modulus,plan->basis);
            if(!valid)throw std::invalid_argument("invalid small-power basis identity");
            auto prior=fresh.impl->small_prior(plan->modulus);
            plan->ladder=small_ladder(f[3],plan->modulus,prior?&prior->scalar_ladder():nullptr);
            auto inserted=fresh.impl->small_powers.emplace(c->id,std::move(plan));
            if(!inserted.second)throw std::invalid_argument("duplicate small-power plan");fresh.impl->share_small_power(*inserted.first->second);
            continue;
        }
        if(kind==16){
            auto w=extension_plans.at(owner);auto& extension=*w->extension();
            if(extension.kind==2){if(slot!=110&&slot!=111)throw std::invalid_argument("invalid pair cache slot");auto kt=read_tree(key),vt=read_tree(value);const auto& f=fields(kt,3);auto& p=*extension.pair;auto mode=read_signs(f[0],p.pairs.size());auto active=natural_tree(f[1]);valid_mask(active.v,p.resources.size());auto phasekey=std::make_pair(mode,active.str());auto at=p.phases.find(phasekey);if(at==p.phases.end()){auto phase=std::make_shared<PairPhase>();phase->mode=mode;phase->active=active;at=p.phases.emplace(std::move(phasekey),std::move(phase)).first;}auto& phase=*at->second;
                if(slot==110){auto mask=natural_tree(f[2]);valid_mask(mask.v,w->width);const auto& fields2=fields(vt,3);auto next=natural_tree(fields2[0]);auto barrier=fields2[1].kind?tree_size(fields2[1]):pending;auto oid=object_id(tree_size(fields2[2]));if(objects.at(oid).kind!=15)throw std::invalid_argument("pair edge requires observer operator");auto& expected=fresh.impl->pair_edge(*w,p,phase,mask);if(mpz_cmp(expected.next.v,next.v)||expected.barrier!=barrier||expected.op!=resource_op(oid))throw std::invalid_argument("pair edge differs from original cuts");}
                else{std::vector<Z> masks;for(const auto& t:fields(f[2])){masks.push_back(natural_tree(t));valid_mask(masks.back().v,w->width);}if(masks.empty())throw std::invalid_argument("empty pair block");for(std::size_t i=0;i+1<masks.size();++i){auto edge=phase.nodes.find(mask_key(masks[i].v));if(edge==phase.nodes.end()||edge->second.barrier!=pending||mpz_cmp(edge->second.next.v,masks[i+1].v))throw std::invalid_argument("disconnected pair block");}auto oid=object_id(tree_size(vt));if(objects.at(oid).kind!=15||fresh.impl->pair_block(*w,p,phase,masks).op!=resource_op(oid))throw std::invalid_argument("pair block differs from exact composition");}continue;
            }
            if(extension.kind==3){if(slot<120||slot>129)throw std::invalid_argument("invalid return cache slot");return_loaded[owner].push_back(ReturnRecord{static_cast<unsigned>(slot),read_tree(key),read_tree(value)});continue;}
            // EXTENSION_LOAD_RECORDS
            throw std::invalid_argument("unexpected extension cache entry");
        }
        if(kind==17){
            if(slot!=112||!key.empty())throw std::invalid_argument("invalid activity entry");
            activity_records.emplace(owner,Blob(value));
            continue;
        }
        if(kind==15){if(slot!=102)throw std::invalid_argument("invalid resource operator slot");auto bit=k.size();k.end();auto target=object_id(v.u());v.end();if(!bit||objects.at(target).kind!=15)throw std::invalid_argument("invalid resource square");resource_powers.emplace_back(resource_op(owner),bit,resource_op(target));continue;}
        if(kind==14){
            auto w=resource_plans.at(owner);
            auto& p=*w->resource();
            if(slot==101){
                const auto kt=read_tree(key),vt=read_tree(value);
                const auto& a=fields(kt,2);
                const auto& b=fields(vt,4);
                auto active=natural_tree(a[0]),mask=natural_tree(a[1]);
                valid_mask(mask.v,w->width);
                if(mpz_cmp(active.v,p.phase(mask).v)||tree_size(b[0])!=1)
                    throw std::invalid_argument("invalid resource phase mask");
                auto next=natural_tree(b[1]);
                valid_mask(next.v,w->width);
                auto barrier=tree_size(b[2]);
                auto oid=object_id(tree_size(b[3]));
                if(objects.at(oid).kind!=15)throw std::invalid_argument("resource edge requires observer operator");
                auto& derived=fresh.impl->resource_node(*w,mask,mask.str());
                if(mpz_cmp(next.v,derived.next.v)||barrier!=(derived.barrier==pending?0:derived.barrier+1))
                    throw std::invalid_argument("resource edge differs from original cuts");
                if(derived.sparse){
                    auto& saved=resource_ops.at(oid);
                    const auto& debit=saved.dense?saved.dense->debit:saved.debit;
                    if(!Impl::resource_matrix_matches(derived.sparse->state,*matrices.at(saved.matrix))||
                       !same_resource_debit(derived.sparse->debit,debit))
                        throw std::invalid_argument("resource edge differs from original cuts");
                    saved.sparse_edge=true;
                }else if(derived.op!=resource_op(oid))
                    throw std::invalid_argument("resource edge differs from original cuts");
            }
            else if(slot==103){
                const auto kt=read_tree(key);
                const auto& a=fields(kt,2);
                auto active=natural_tree(a[0]);
                if(mpz_cmp(active.v,p.phase(active).v))throw std::invalid_argument("invalid resource block phase");
                ResourceCycle cycle;
                for(const auto& t:fields(a[1])){
                    auto mask=natural_tree(t);
                    valid_mask(mask.v,w->width);
                    if(mpz_cmp(active.v,p.phase(mask).v))throw std::invalid_argument("invalid resource block phase");
                    cycle.masks.push_back(std::move(mask));
                }
                auto oid=object_id(v.u());
                v.end();
                if(objects.at(oid).kind!=15)throw std::invalid_argument("resource block requires observer operator");
                std::set<std::string> distinct;
                Z ending;
                bool sparse_block=w->width>=32&&!cycle.masks.empty();
                Matrix block_state;
                RectRows block_debit;
                for(std::size_t i=0;i<cycle.masks.size();++i){
                    auto mask=cycle.masks[i].str();
                    auto found=p.nodes.find(mask);
                    if(found==p.nodes.end()||found->second.barrier!=pending||(i&&mpz_cmp(ending.v,cycle.masks[i].v)))
                        throw std::invalid_argument("resource block lacks exact linked edges");
                    auto& node=found->second;
                    if(sparse_block&&!node.sparse){
                        // A dense edge needs the usual composition path.
                        if(i)cycle.op=fresh.impl->resource_operator(
                            fresh.impl->intern(std::move(block_state)),std::move(block_debit));
                        sparse_block=false;
                    }
                    if(sparse_block){
                        // The block owns its verified result, not dense copies of its source edges.
                        const auto& edge=*node.sparse;
                        if(i)Impl::append_resource_block(block_state,block_debit,edge);
                        else{
                            block_state=Impl::resource_matrix(edge.state);
                            block_debit=edge.debit;
                        }
                    }else{
                        const auto& edge=fresh.impl->resource_dense(node);
                        cycle.op=i?fresh.impl->compose_resource(cycle.op,edge):edge;
                    }
                    ending=found->second.next;
                    distinct.insert(std::move(mask));
                }
                if(cycle.masks.empty())
                    cycle.op=fresh.impl->resource_operator(fresh.impl->intern(identity(w->width)),Vector(p.resources.size()*w->width));
                const auto& saved=resource_op(oid);
                if(sparse_block){
                    if(!identical(block_state,saved->matrix->matrix)||!same_resource_debit(block_debit,saved->debit))
                        throw std::invalid_argument("resource block operator differs");
                    cycle.op=saved;
                }else if(cycle.op!=saved)throw std::invalid_argument("resource block operator differs");
                bool closed=!cycle.masks.empty()&&distinct.size()==cycle.masks.size()&&!mpz_cmp(ending.v,cycle.masks.front().v);
                // The decimal empty-block phase has no comma, unlike mask sequences.
                auto block=cycle.masks.empty()?active.str():resource_block_key(cycle.masks);
                auto shared=p.blocks.emplace(std::move(block),std::move(cycle));
                const auto& masks=shared.first->second.masks;
                bool canonical=closed;
                for(const auto& state:masks)if(mpz_cmp(state.v,masks.front().v)<0)canonical=false;
                if(canonical){
                    p.cycles.emplace(masks.front().str(),&shared.first->second);
                    for(std::size_t i=0;i<masks.size();++i){
                        auto& node=p.nodes.at(masks[i].str());
                        node.cycle=&shared.first->second;
                        node.phase=i;
                    }
                }else if(!closed&&!masks.empty()){
                    auto prefix_key=masks.front().str();
                    auto old=p.prefixes.find(prefix_key);
                    if(old==p.prefixes.end()||old->second->masks.size()<masks.size())
                        p.prefixes[std::move(prefix_key)]=&shared.first->second;
                }
            }
            else if(slot==104){if(!key.empty())throw std::invalid_argument("invalid finite source tail key");const auto record=read_tree(value);const auto& f=fields(record,3);if(tree_size(f[0])!=1)throw std::invalid_argument("unsupported finite source tail version");std::shared_ptr<Recipe> recipe;if(f[1].kind){auto rid=object_id(tree_size(f[1]));if(objects.at(rid).kind!=7)throw std::invalid_argument("finite source tail requires ordinary recipe");recipe=recipes.at(rid);}std::vector<std::size_t> map;for(const auto& t:fields(f[2]))map.push_back(tree_size(t));Impl::validate_resource_recipe(*w,true,recipe,map);p.tail=std::move(recipe);p.tail_map=std::move(map);p.tail_ready=true;}
            else if(slot==105){if(!key.empty())throw std::invalid_argument("invalid finite source calendar key");const auto record=read_tree(value);const auto& f=fields(record,3);if(tree_size(f[0])!=1)throw std::invalid_argument("unsupported finite source calendar version");std::shared_ptr<Recipe> recipe;if(f[1].kind){auto rid=object_id(tree_size(f[1]));if(objects.at(rid).kind!=7)throw std::invalid_argument("finite source calendar requires ordinary recipe");recipe=recipes.at(rid);}std::vector<std::size_t> map;for(const auto& t:fields(f[2]))map.push_back(tree_size(t));Impl::validate_resource_recipe(*w,false,recipe,map);p.ordinary=std::move(recipe);p.ordinary_map=std::move(map);p.ordinary_ready=true;for(const auto& row:w->rows())if(row.size[0]==1&&row.size[2]>1)p.noninflating=false;}
            else throw std::invalid_argument("invalid resource plan slot");continue;}
        if(kind==13){if(slot!=100)throw std::invalid_argument("invalid reduction slot");auto w=reduction_plans.at(owner);auto kt=read_tree(key),vt=read_tree(value);std::string signs;for(const auto& t:fields(kt)){if(t.kind!=1||mpz_cmp_si(t.value.v,-1)<0||mpz_cmp_si(t.value.v,1)>0)throw std::invalid_argument("invalid synchronized sign");signs.push_back(static_cast<char>('1'+mpz_get_si(t.value.v)));}const auto& b=fields(vt,3);if(tree_size(b[0])!=1)throw std::invalid_argument("invalid quotient mode version");std::vector<std::size_t> map;for(const auto& t:fields(b[2]))map.push_back(tree_size(t));auto& derived=fresh.impl->derived_mode(*w,signs);std::shared_ptr<Recipe> r;if(b[1].kind)r=recipes.at(object_id(tree_size(b[1])));if(r!=derived.recipe||map!=derived.map)throw std::invalid_argument("quotient mode differs from original cuts");continue;}
        if(kind==11){auto p=plans.at(owner);auto valid=[&](const Z& mask,std::size_t width){if(!zero(mask)&&mpz_sizeinbase(mask.v,2)>width)throw std::invalid_argument("cached finite delta mask exceeds width");};if(slot==95){auto mask=k.n();k.end();valid(mask,p->word->width);auto answer=read_event(read_tree(value));if(answer.kind==1&&(answer.pc>=p->word->rows().size()||p->word->rows()[answer.pc].size[0]!=2))throw std::invalid_argument("cached finite delta event is not a delta");if(answer.kind==2)valid(answer.value,p->word->width);p->answers.emplace(mask_key(mask.v),std::move(answer));}else if(slot==96){auto mask=k.n();k.end();valid(mask,p->word->width);auto id=object_id(v.u());v.end();auto op=delta_ops.find(id);if(op==delta_ops.end()||op->second->width!=p->sources.size())throw std::invalid_argument("finite delta projection width/reference differs");auto hit=p->answers.find(mask_key(mask.v));if(hit==p->answers.end()||hit->second.kind!=1||(zero(hit->second.value)&&!op->second->rows.empty()))throw std::invalid_argument("finite delta projection lacks a safe event");if(!zero(hit->second.value)){for(std::size_t i=0;i<p->sources.size();++i)if(!tstbit(mask.v,p->sources[i])&&op->second->row(i)==op->second->rows.end())throw std::invalid_argument("finite delta projection has an implicit inactive identity");for(const auto& row:op->second->rows)for(const auto& term:*row.second)if(!tstbit(mask.v,p->sources[term.first]))throw std::invalid_argument("finite delta projection has an inactive input column");}p->d->transitions[mask_key(mask.v)].projection=op->second.get();}else if(slot==97){const auto tree=read_tree(key);const auto& f=fields(tree,3);auto cut=tree_size(f[0]),variable=tree_size(f[1]);auto mask=natural_tree(f[2]);if(cut>=p->word->rows().size()||variable>=p->word->width||p->word->rows()[cut].size[0]!=2)throw std::invalid_argument("invalid finite delta observation position");bool marker=false;const auto& row=p->word->rows()[cut];for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i)if(row.variable[role][i]==variable)marker=true;auto global=p->inverse[variable];if(!marker||global==pending||p->background->owner(global).part==pending)throw std::invalid_argument("finite delta observation has no owner");auto part=p->background->owner(global).part;valid(mask,p->background->parts[part].word->width);auto positive=tree_size(read_tree(value));if(positive>1)throw std::invalid_argument("invalid finite delta observation value");p->observations.emplace(std::make_tuple(cut,variable,mask_key(mask.v)),positive!=0);}else if(slot==98){auto mask=k.n(),endpoint=v.n();k.end();v.end();valid(mask,p->word->width);valid(endpoint,p->word->width);auto hit=p->answers.find(mask_key(mask.v));auto projection=p->d->transitions.find(mask_key(mask.v));if(hit==p->answers.end()||hit->second.kind!=1||zero(hit->second.value)||projection==p->d->transitions.end())throw std::invalid_argument("finite delta endpoint lacks a safe projection");for(std::size_t i=0;i<p->sources.size();++i){auto row=projection->second.projection->row(i);bool positive=row==projection->second.projection->rows.end()?tstbit(mask.v,p->sources[i]):!row->second->empty();if(positive!=tstbit(endpoint.v,p->sources[i]))throw std::invalid_argument("finite delta endpoint disagrees with quantitative support");}projection->second.endpoint=std::move(endpoint);projection->second.has_endpoint=true;++p->d->endpoint_count;}else throw std::invalid_argument("unknown finite delta plan slot");continue;}
        if(kind==12)throw std::invalid_argument("sparse delta operators have no slots");
        if(kind==10){auto p=plans.at(owner);auto valid=[&](const Z& mask){if(!zero(mask)&&mpz_sizeinbase(mask.v,2)>p->word->width)throw std::invalid_argument("cached finite mask exceeds width");};if(slot==85){auto mask=k.n();k.end();valid(mask);auto answer=read_event(read_tree(value));if(answer.kind==1&&(answer.pc>=p->f->markers.size()||!p->f->markers[answer.pc]))throw std::invalid_argument("cached finite event position is not a marker");if(answer.kind==2)valid(answer.value);p->answers.emplace(mask_key(mask.v),std::move(answer));}else if(slot==86){const auto tree=read_tree(key);const auto& f=fields(tree,3);auto cut=tree_size(f[0]),variable=tree_size(f[1]);auto mask=natural_tree(f[2]);if(cut>p->f->markers.size()||variable>=p->word->width)throw std::invalid_argument("invalid finite observation position");auto global=p->inverse[variable];if(global==pending||p->background->owner(global).part==pending)throw std::invalid_argument("finite observation has no background owner");auto part=p->background->owner(global).part;if(!zero(mask)&&mpz_sizeinbase(mask.v,2)>p->background->parts[part].word->width)throw std::invalid_argument("finite observation mask exceeds width");auto positive=tree_size(read_tree(value));if(positive>1)throw std::invalid_argument("invalid finite observation value");p->observations.emplace(std::make_tuple(cut,variable,mask_key(mask.v)),positive!=0);}else if(slot==87){auto mask=k.n();k.end();valid(mask);const auto tree=read_tree(value);const auto& f=fields(tree,3);FiniteLink link;link.delay=natural_tree(f[0]);link.next=natural_tree(f[1]);valid(link.next);std::size_t prior=pending;for(const auto& pair:fields(f[2])){const auto& t=fields(pair,2);auto variable=tree_size(t[0]),pc=tree_size(t[1]);if(variable>=p->word->width||!p->f->supply_finite[variable]||pc>=p->f->markers.size()||!p->f->markers[pc]||(prior!=pending&&variable<=prior))throw std::invalid_argument("invalid finite link supply");bool target=false;const auto& row=p->word->rows()[pc];for(unsigned i=0;i<row.size[2];++i)if(row.variable[2][i]==variable)target=true;if(!target)throw std::invalid_argument("finite link supply is not a target");prior=variable;link.supplies.emplace_back(variable,pc);}auto hit=p->answers.find(mask_key(mask.v));if(hit==p->answers.end()||hit->second.kind!=1||mpz_cmp(hit->second.value.v,link.delay.v))throw std::invalid_argument("finite link disagrees with event");p->f->links.emplace(mask_key(mask.v),std::move(link));}else if(slot==88){auto mask=k.n();k.end();valid(mask);const auto tree=read_tree(value);const auto& f=fields(tree,3);FinitePrefix prefix;prefix.steps=natural_tree(f[0]);if(zero(prefix.steps))throw std::invalid_argument("finite prefix must be positive");prefix.terminal=natural_tree(f[1]);valid(prefix.terminal);prefix.matrix=core(object_id(tree_size(f[2])));if(prefix.matrix->matrix.n!=p->word->width)throw std::invalid_argument("finite prefix matrix has wrong width");p->f->prefixes.emplace(mask_key(mask.v),std::move(prefix));}else if(slot==91){auto mask=k.n();k.end();valid(mask);const auto tree=read_tree(value);if(!tree.kind)p->f->fusions.emplace(mask_key(mask.v),nullptr);else{const auto& f=fields(tree,3);if(tree_size(f[0])!=1)throw std::invalid_argument("invalid fusion version");auto fusion=std::make_shared<Fusion>();for(const auto& entry:fields(f[1])){const auto& b=fields(entry,4);FusionBlock block;block.part=tree_size(b[0]);block.mask=natural_tree(b[1]);for(const auto& index:fields(b[2])){auto at=tree_size(index);if(!block.active.empty()&&at<=block.active.back())throw std::invalid_argument("invalid fusion active order");block.active.push_back(at);}block.matrix=core(object_id(tree_size(b[3]))).get();if((!zero(block.mask)&&mpz_sizeinbase(block.mask.v,2)>block.matrix->matrix.n)||(!block.active.empty()&&block.active.back()>=block.matrix->matrix.n))throw std::invalid_argument("fusion block coordinates exceed matrix");fusion->blocks.push_back(std::move(block));}std::vector<std::size_t> pred;for(const auto& index:fields(f[2],p->word->width)){if(index.kind==1&&mpz_cmp_si(index.value.v,-1)==0)pred.push_back(pending);else{auto at=tree_size(index);if(at>=p->word->width)throw std::invalid_argument("fusion predecessor exceeds width");pred.push_back(at);}}fusion->graph=fresh.impl->gather_graph(pred);fresh.impl->validate_fusion(*p,mask,*fusion);p->f->fusions.emplace(mask_key(mask.v),std::move(fusion));}}else if(slot==94){const auto tree=read_tree(key),record=read_tree(value);const auto& f=fields(tree,2);auto mask=natural_tree(f[0]);valid(mask);auto variable=tree_size(f[1]);if(variable>=p->word->width)throw std::invalid_argument("cached finite zero variable exceeds width");ZeroAnswer answer;if(record.kind){answer.finite=true;answer.step=natural_tree(record);if((zero(answer.step))==tstbit(mask.v,variable))throw std::invalid_argument("cached finite zero disagrees with input mask");}else if(!tstbit(mask.v,variable))throw std::invalid_argument("initial zero cannot be never");p->f->zeros[mask_key(mask.v)].emplace(variable,std::move(answer));}else if(slot==89){const auto tree=read_tree(key),record=read_tree(value);const auto& f=fields(tree,2);const auto& t=fields(record,2);auto mask=natural_tree(f[0]);valid(mask);auto variable=tree_size(f[1]);if(variable>=p->word->width||!p->f->supply_finite[variable])throw std::invalid_argument("uncertified cached last supply");Supply answer;answer.pass=natural_tree(t[0]);if(t[1].kind==1&&mpz_cmp_si(t[1].value.v,-1)==0){if(!zero(answer.pass))throw std::invalid_argument("invalid absent supply time");}else{answer.pc=tree_size(t[1]);if(zero(answer.pass)||answer.pc>=p->f->markers.size()||!p->f->markers[answer.pc])throw std::invalid_argument("invalid last supply position");bool target=false;const auto& row=p->word->rows()[answer.pc];for(unsigned i=0;i<row.size[2];++i)if(row.variable[2][i]==variable)target=true;if(!target)throw std::invalid_argument("last supply position is not a target");}p->f->supplies[mask_key(mask.v)].emplace(variable,std::move(answer));}else throw std::invalid_argument("unknown finite plan slot");continue;}
        if(kind==9){auto p=plans.at(owner);auto valid=[&](const Z& mask,std::size_t width){if(!zero(mask)&&mpz_sizeinbase(mask.v,2)>width)throw std::invalid_argument("cached event mask exceeds width");};if(slot==83){auto mask=k.n();k.end();valid(mask,p->word->width);auto answer=read_event(read_tree(value));if(answer.kind==1&&(answer.pc>=p->word->rows().size()||p->word->rows()[answer.pc].size[0]!=2))throw std::invalid_argument("cached event position is not a delta");if(answer.kind==2)valid(answer.value,p->word->width);p->answers.emplace(mask_key(mask.v),std::move(answer));}else if(slot==84){auto tree=read_tree(key);const auto& f=fields(tree,3);auto cut=tree_size(f[0]),variable=tree_size(f[1]);auto mask=natural_tree(f[2]);if(cut>=p->word->rows().size()||variable>=p->word->width||p->word->rows()[cut].size[0]!=2)throw std::invalid_argument("invalid cached observation position");bool marker=false;const auto& row=p->word->rows()[cut];for(unsigned role=0;role<2;++role)for(unsigned i=0;i<row.size[role];++i)if(row.variable[role][i]==variable)marker=true;auto global=p->inverse[variable];if(!marker||global==pending||p->background->owner(global).part==pending)throw std::invalid_argument("cached observation has no background owner");auto part=p->background->owner(global).part;valid(mask,p->background->parts[part].word->width);auto positive=tree_size(read_tree(value));if(positive>1)throw std::invalid_argument("invalid cached observation value");p->observations.emplace(std::make_tuple(cut,variable,mask_key(mask.v)),positive!=0);}else throw std::invalid_argument("unknown event plan slot");continue;}
        if(kind==5){
            if(slot!=80||!key.empty())throw std::invalid_argument("unknown guarded snapshot slot");
            auto& guard=*guards.at(owner);
            GuardImage candidate;
            const auto room=value.size()+sizeof(candidate);
            bool record=guard_blob&&value.size()>=GuardImage::restore_minimum&&room<=GuardImage::budget&&
                (!pending_guard||value.size()>pending_guard->image.size());
            std::map<const Matrix*,sqlite3_int64> references;
            const auto lookup=[&](std::size_t id){
                const auto mid=object_id(id);
                auto c=core(mid);
                if(record){
                    const auto stored=references.emplace(&c->matrix,mid);
                    record=stored.first->second==mid&&
                        references.size()<=(GuardImage::budget-room)/sizeof(candidate.matrices.front());
                    if(!record)references.clear();
                }
                return c;
            };
            fresh.impl->restore_guard(guard,read_tree(value),lookup,true);
            if(record){
                candidate.guard=&guard;
                candidate.owner=owner;
                candidate.image.assign(value);
                candidate.matrices.assign(references.begin(),references.end());
                if(candidate.bytes()<=GuardImage::budget)
                    pending_guard=std::make_unique<GuardImage>(std::move(candidate));
            }
            continue;
        }
        if(kind==6){auto w=words.at(owner);if(slot!=81||!key.empty()||w->family!=Family::uniform)throw std::invalid_argument("invalid word preparation slot");auto target=object_id(v.u());v.end();auto p=prepared.find(target);if(objects.at(target).kind!=3||p==prepared.end()||fresh.impl->handles[p->second].width!=w->width)throw std::invalid_argument("invalid prepared word reference");w->prepared_id=p->second;continue;}
        if(kind==8){
            auto w=words.at(owner);
            if(slot!=82||!key.empty())throw std::invalid_argument("invalid child plan slot");
            const auto snapshot=read_tree(value);
            const auto& top=fields(snapshot,2);
            if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported child plan version");
            for(const auto& t:fields(top[1])){
                const auto& p=fields(t,3);
                const auto ci=tree_size(p[0]);
                if(ci>=w->call_spans.size())throw std::invalid_argument("invalid direct call index");
                const auto r=recipes.find(object_id(tree_size(p[1])));
                if(r==recipes.end())throw std::invalid_argument("missing child recipe");
                std::vector<std::size_t> map;
                std::vector<bool> seen(w->width,false);
                for(const auto& point:fields(p[2])){
                    const auto at=tree_size(point);
                    if(at>=w->width||seen[at])throw std::invalid_argument("invalid child body map");
                    seen[at]=true;
                    map.push_back(at);
                }
                if(map.size()!=r->second->width)throw std::invalid_argument("child body width mismatch");
                std::string body_key;
                if(w->packed_chain){
                    const auto offset=1+w->event_at(0).row.size[2];
                    if(map.size()!=w->width-offset)throw std::invalid_argument("child body width mismatch");
                    for(std::size_t i=0;i<map.size();++i)
                        if(map[i]!=i+offset)throw std::invalid_argument("child map disagrees with body");
                }else{
                    std::vector<std::size_t> expected,local(w->width,pending);
                    const auto span=w->call_spans[ci];
                    key_uint(body_key,map.size());
                    for(auto at=span.first+1;at+1<span.second;++at){
                        auto event=w->event_at(at);
                        if(event.kind!=2)normalize_row(event.row,local,expected);
                        key_event(body_key,event);
                    }
                    if(map!=expected)throw std::invalid_argument("child map disagrees with body");
                }
                for(const auto& sub:r->second->parts)if(sub.word->calls&&sub.word->event_count()>=w->event_count())
                    throw std::invalid_argument("cyclic child recipe");
                if(!w->children.emplace(ci,ChildPlan{r->second,std::move(map)}).second)
                    throw std::invalid_argument("duplicate child plan");
                if(!body_key.empty())fresh.impl->remember_child_body(std::move(body_key),*r->second);
            }
            continue;
        }
        if(kind==7)throw std::invalid_argument("unknown recipe cache slot");
        if(slot==99){if(kind!=1||!key.empty())throw std::invalid_argument("invalid scatter owner or key");auto c=core(owner);const auto tree=read_tree(value);const auto& f=fields(tree,4);if(tree_size(f[0])!=1||c->matrix.n<8||!c->has_zero_rows)throw std::invalid_argument("invalid scatter version or matrix");auto derived=Impl::column_destinations(*c);auto result=std::make_unique<Scatter>();if(!f[1].kind){if(derived.size()==c->matrix.n||!fields(f[2]).empty()||!fields(f[3]).empty())throw std::invalid_argument("invalid rejected scatter descriptor");}else{auto base=read_destinations(f[1],c->matrix.n);if(base!=derived)throw std::invalid_argument("scatter base differs from matrix");result->accepted=true;for(const auto& item:fields(f[2])){auto map=read_destinations(item,c->matrix.n);if(map!=(result->squares.empty()?base:Impl::compose_destinations(result->squares.back(),result->squares.back())))throw std::invalid_argument("scatter square differs from composition");result->squares.push_back(std::move(map));}if(result->squares.empty())throw std::invalid_argument("scatter ladder is empty");auto limit=fresh.impl->fixed_transient(*c).steps;std::size_t prior=1;for(const auto& item:fields(f[3])){const auto& pair=fields(item,2);auto t=tree_size(pair[0]);if(t<=prior||t>=limit)throw std::invalid_argument("invalid scatter power index");prior=t;auto map=read_destinations(pair[1],c->matrix.n);std::vector<std::size_t> expected(c->matrix.n);for(std::size_t i=0;i<expected.size();++i)expected[i]=i;for(std::size_t bit=0,left=t;left;left>>=1,++bit){if(bit>=result->squares.size())throw std::invalid_argument("scatter power lacks ladder");if(left&1)expected=Impl::compose_destinations(expected,result->squares[bit]);}if(map!=expected)throw std::invalid_argument("scatter power differs from composition");result->powers.emplace(t,std::move(map));}}c->scatter=std::move(result);continue;}
        if(slot==90){if(kind!=1||!key.empty())throw std::invalid_argument("invalid transient owner or key");auto c=core(owner);const auto tree=read_tree(value);const auto& f=fields(tree,5);if(tree_size(f[0])!=1||!c->has_zero_rows)throw std::invalid_argument("invalid transient version or matrix");auto& t=fresh.impl->fixed_transient(*c);auto steps=tree_size(f[1]);std::vector<std::size_t> active;for(const auto& item:fields(f[2])){auto at=tree_size(item);if(at>=c->matrix.n||(!active.empty()&&at<=active.back()))throw std::invalid_argument("invalid transient active coordinates");active.push_back(at);}if(steps!=t.steps||active!=t.active)throw std::invalid_argument("transient support certificate differs");if(active.empty()){if(f[3].kind||fields(f[4]).size())throw std::invalid_argument("empty transient kernel has no prefix");t.ready=true;}else if(!f[3].kind&&!f[4].kind){t.ready=false;}else{if(!f[3].kind||f[4].kind!=3)throw std::invalid_argument("incomplete transient operator");auto kernel=core(object_id(tree_size(f[3])));if(kernel->matrix.n!=active.size())throw std::invalid_argument("transient kernel width differs");for(std::size_t i=0;i<active.size();++i)for(std::size_t j=0;j<active.size();++j)if(mpz_cmp(kernel->matrix.a[i*active.size()+j].v,c->matrix.a[active[i]*c->matrix.n+active[j]].v))throw std::invalid_argument("transient kernel differs from matrix");const auto& rows=fields(f[4],active.size());RectRows prefix;for(const auto& row:rows){std::vector<std::pair<std::size_t,Z>> terms;for(const auto& entry:fields(row)){const auto& term=fields(entry,2);auto col=tree_size(term[0]);auto coefficient=natural_tree(term[1]);if(col>=c->matrix.n||zero(coefficient)||(!terms.empty()&&col<=terms.back().first))throw std::invalid_argument("invalid transient rectangular row");terms.emplace_back(col,std::move(coefficient));}if(terms.empty())throw std::invalid_argument("transient surviving row is empty");prefix.push_back(std::move(terms));}t.kernel=kernel.get();t.prefix=std::move(prefix);t.ready=true;}continue;}
        if(slot==5){
            auto& support=cache_reference(supports,owner,"missing cached graph support");
            auto mask=k.n();k.end();valid_mask(mask.v,support->n);
            Node node;node.successor=v.n();valid_mask(node.successor.v,support->n);node.distance=v.size();
            const auto cid=object_id(v.u());
            node.cycle=cache_reference(cycles,cid,"missing cached graph cycle");
            node.phase=v.size();v.end();
            if(cycle_support.at(cid)!=owner||node.phase>=node.cycle->states.size())
                throw InvalidCacheData("cached graph cycle mismatch");
            support->nodes.emplace(mask_key(mask.v),std::move(node));continue;
        }
        if(slot==6){
            auto& support=cache_reference(supports,owner,"missing cached first zero support");
            const auto variable=k.size();auto mask=k.n();k.end();valid_mask(mask.v,support->n);
            if(variable>=support->n)throw InvalidCacheData("cached stop variable outside matrix");
            const auto present=v.u();auto step=std::numeric_limits<std::size_t>::max();
            if(present==1)step=size_value(v.n());
            else if(present)throw InvalidCacheData("invalid cached first zero");
            v.end();support->zero_times[variable].emplace(mask_key(mask.v),step);continue;
        }
        if(slot==7||slot==8||slot==32){ForeignEntry f;f.owner=core(owner);f.slot=static_cast<unsigned>(slot);f.key=key;f.value=value;
            if(slot==7){f.other=core(object_id(k.u()));k.end();f.result=core(object_id(v.u()));v.end();if(f.other->matrix.n!=f.owner->matrix.n||f.result->matrix.n!=f.owner->matrix.n)throw std::invalid_argument("invalid cached product shape");const ProductKey product_key{f.owner->id,f.other->id};fresh.impl->products.emplace(product_key,Product{f.owner.get(),f.other.get(),f.result});continue;}
            else if(slot==8){k.end();f.result=core(object_id(v.u()));v.end();for(std::size_t i=0;i<f.owner->matrix.n;++i)if(!zero(f.owner->rows[i]))f.indices.push_back(i);}
            else {auto mask=k.n();k.end();valid_mask(mask.v,f.owner->matrix.n);auto count=v.size();for(std::size_t i=0;i<count;++i){auto at=v.size();if(at>=f.owner->matrix.n||(!f.indices.empty()&&at<=f.indices.back()))throw std::invalid_argument("invalid foreign projection indices");f.indices.push_back(at);}f.result=core(object_id(v.u()));v.end();Z selected;for(auto i:f.indices)setbit(selected.v,i);if(!subset(mask,selected))throw std::invalid_argument("invalid foreign projection mask");for(auto j:f.indices)for(std::size_t i=0;i<f.owner->matrix.n;++i)if(!tstbit(selected.v,i)&&!zero(f.owner->matrix.a[i*f.owner->matrix.n+j]))throw std::invalid_argument("foreign projection is not closed");}
            if(slot!=7){if(f.result->matrix.n!=f.indices.size())throw std::invalid_argument("invalid foreign kernel size");for(std::size_t i=0;i<f.indices.size();++i)for(std::size_t j=0;j<f.indices.size();++j)if(mpz_cmp(f.result->matrix.a[i*f.indices.size()+j].v,f.owner->matrix.a[f.indices[i]*f.owner->matrix.n+f.indices[j]].v))throw std::invalid_argument("foreign kernel disagrees");}if(slot==8){auto live=std::make_unique<Plan>();live->indices=f.indices;live->core=f.result;f.owner->live=std::move(live);}fresh.impl->foreign.push_back(std::move(f));continue;
        }
        auto c=core(owner);
        // An explicit power can reference the same object as a square.
        if(slot==1||slot==2){
            std::size_t index=0;
            Z t;
            if(slot==1)t=k.n();else index=k.size();
            k.end();
            auto target=matrix(object_id(v.u()));
            v.end();
            if(target->n!=c->matrix.n)throw InvalidCacheData("cached power dimensions disagree");
            if(identical(*target,c->matrix))target=c->squares[0];
            if(slot==1){
                if(!one(t))c->power_cache()[mask_key(t.v)]=target;
                else if(target.get()!=&c->matrix)throw InvalidCacheData("cached first power disagrees");
            }else{
                if(!index&&target.get()!=&c->matrix)throw InvalidCacheData("cached initial square disagrees");
                square_records[c.get()].insert_or_assign(index,std::move(target));
            }
            continue;
        }
        if(slot==3||slot==4){
            Z t;
            std::size_t index=0;
            if(slot==3)t=k.n();else index=k.size();
            k.end();
            const auto role=slot==3?v.u():0;
            const auto width=c->matrix.n;
            if(role>3||(role>=2&&role!=width)||(slot==4&&width!=2&&width!=3))
                throw std::invalid_argument("invalid cached coefficient role");
            const auto expected=slot==4||role==1?width:role?static_cast<std::size_t>(role):1u;
            bool complete;
            auto values=read_coefficients(v,complete,expected);
            v.end();
            if(values.size()!=expected)throw std::invalid_argument("invalid cached coefficient count");
            if(slot==4){
                if(!complete)throw std::invalid_argument("incomplete coefficient ladder");
                coefficient_records[c.get()].insert_or_assign(index,std::move(values));
                continue;
            }
            if(!role)validate_scalar_coefficient(*c,t,values[0],complete);
            if(role==1&&(!diagonal_coefficients(*c)||std::any_of(values.begin(),values.end(),
                    [](const Z& factor){return mpz_sgn(factor.v)<0;})))
                throw InvalidCacheData("invalid cached diagonal coefficients");
            if(role){
                ForeignEntry f;f.owner=c;f.slot=3;f.key=key;f.value=value;
                fresh.impl->foreign.push_back(std::move(f));
            }
            if(!complete)continue;
            const auto restore_power=[&](std::shared_ptr<const Matrix> matrix){
                if(one(t)){
                    if(!identical(*matrix,c->matrix))throw std::invalid_argument("cached first power coefficient disagrees");
                }else c->power_cache()[mask_key(t.v)]=std::move(matrix);
            };
            if(role==0&&values.size()==1){
                if(c->matrix.n==1){
                    if(one(t)){
                        if(mpz_cmp(values[0].v,c->matrix.a[0].v))throw std::invalid_argument("cached first power coefficient disagrees");
                    }else{auto m=std::make_shared<Matrix>(blank(1));m->a[0]=values[0];restore_power(std::move(m));}
                }else if(c->rank_one)c->rank_cache()[mask_key(t.v)]=values[0];
            }else if(role==2&&values.size()==2&&c->matrix.n==2){auto m=std::make_shared<Matrix>(blank(2));for(std::size_t i=0;i<4;++i){mpz_mul(m->a[i].v,values[0].v,c->matrix.a[i].v);if(i%3==0)mpz_add(m->a[i].v,m->a[i].v,values[1].v);}restore_power(std::move(m));}
            else if(role==3&&values.size()==3&&c->matrix.n==3){Cubic coefficients{std::move(values[0]),std::move(values[1]),std::move(values[2])};restore_power(fresh.impl->cubic_power_matrix(*c,coefficients));}continue;
        }
        if(slot==64){auto mask=k.n(),reach=v.n();k.end();v.end();valid_mask(mask.v,c->matrix.n);valid_mask(reach.v,c->matrix.n);c->projection_cache().reaches[mask_key(mask.v)]=mask_key(reach.v);continue;}
        if(slot==65){auto mask=k.n();k.end();valid_mask(mask.v,c->matrix.n);Plan plan;auto count=v.size();for(std::size_t i=0;i<count;++i){auto index=v.size();if(index>=c->matrix.n||(!plan.indices.empty()&&index<=plan.indices.back()))throw std::invalid_argument("invalid cached projection");plan.indices.push_back(index);}auto target=core(object_id(v.u()));v.end();if(target->matrix.n!=count)throw std::invalid_argument("cached projection dimensions disagree");plan.core=target;c->projection_cache().plans[mask_key(mask.v)]=std::move(plan);continue;}
        throw std::invalid_argument("unknown cache entry slot");
    }}
    restore_squares();
    std::map<ResourceOperator*,std::map<std::size_t,std::shared_ptr<ResourceOperator>>> power_chains;for(const auto& item:resource_powers)if(!power_chains[std::get<0>(item).get()].emplace(std::get<1>(item),std::get<2>(item)).second)throw std::invalid_argument("duplicate resource power index");
    for(const auto& chain:power_chains){std::size_t bit=1;for(const auto& item:chain.second)if(item.first!=bit++)throw std::invalid_argument("incomplete resource power chain");}
    for(const auto& chain:power_chains){auto previous=fresh.impl->resource_operator(chain.first->matrix,chain.first->debit);for(const auto& item:chain.second){auto expected=fresh.impl->compose_resource(previous,previous);if(expected!=item.second)throw std::invalid_argument("resource square differs from exact composition");chain.first->powers.emplace_back(expected);previous=std::move(expected);}}
    {Statement s(sql,programs?
        "SELECT p.key,p.value FROM temp.selected_programs AS r CROSS JOIN d0_programs AS p ON p.key=r.key":
        "SELECT key,value FROM d0_programs");
        while(s.step()==SQLITE_ROW){
            auto key=program_key(Blob(s.cache_blob(0)),true);
            const auto owner=s.id(1);
            const auto target=prepared.find(owner);
            if(target==prepared.end()||objects.at(owner).kind!=3)throw InvalidCacheData("missing cached prepared program");
            fresh.impl->compiled.emplace(std::move(key),target->second);
        }}
    if(guard_table){Statement s(sql,programs?
        "SELECT p.key,p.value FROM temp.selected_programs AS r CROSS JOIN d0_guard_programs AS p ON p.key=r.key":
        "SELECT key,value FROM d0_guard_programs");
        while(s.step()==SQLITE_ROW){
            auto key=program_key(Blob(s.cache_blob(0)),true);
            const auto owner=s.id(1);
            if(guards.find(owner)==guards.end())throw InvalidCacheData("missing guarded prepared program");
            const auto id=prepared.at(owner);
            const auto inserted=fresh.impl->compiled.emplace(std::move(key),id);
            if(!inserted.second&&inserted.first->second!=id)throw InvalidCacheData("conflicting guarded PID binding");
        }}
    std::vector<ChainWord*> chain_parents;
    std::vector<Word*> view_parents;
    for(const auto& w:fresh.impl->words)for(const auto& child:w->children){
        const auto& body=*child.second.recipe;
        Impl::validate_child(*w,child.first,body,child.second.map);
        if(w->packed_chain&&body.parts.size()==1&&body.parts[0].word->packed_chain)
            chain_parents.push_back(static_cast<ChainWord*>(w.get()));
    }
    for(const auto& word:fresh.impl->words)if(!word->packed_chain&&
       std::any_of(word->children.begin(),word->children.end(),[](const auto& link){
           const auto& body=*link.second.recipe;
           return body.identity_part&&body.parts[0].word->calls&&
                  body.parts[0].word->event_count()>=Impl::view_min_events;
       }))view_parents.push_back(word.get());
    std::sort(chain_parents.begin(),chain_parents.end(),[](const auto* left,const auto* right){
        return left->calls>right->calls;
    });
    for(const auto* parent:chain_parents){
        auto& child=static_cast<ChainWord&>(*parent->children.begin()->second.recipe->parts[0].word);
        child.chain=parent->chain;
        child.layer=parent->layer+1;
    }
    std::sort(view_parents.begin(),view_parents.end(),[](const auto* left,const auto* right){
        return left->event_count()>right->event_count();
    });
    for(auto* parent:view_parents)for(const auto& link:parent->children){
        const auto& body=*link.second.recipe;
        if(!body.identity_part)continue;
        auto& child=*body.parts[0].word;
        const auto count=child.event_count();
        if(child.packed_chain||child.event_view||child.call_spans.size()!=1||
           child.call_spans[0]!=std::make_pair(std::size_t(0),count))continue;
        const auto span=parent->call_spans[link.first];
        if(count!=span.second-span.first-2)continue;
        if(auto view=Impl::child_event_view(*parent,span.first+1,count,link.second.map))
            fresh.impl->attach_event_view(*parent,child,std::move(view),!child.hierarchy);
    }
    if(l0_table){Statement s(sql,programs?
        "SELECT p.key,p.value FROM temp.selected_programs AS r CROSS JOIN l0_programs AS p ON p.key=r.key":
        "SELECT key,value FROM l0_programs");
        while(s.step()==SQLITE_ROW){
            auto key=program_key(Blob(s.cache_blob(0)),true);
            const auto r=recipes.find(s.id(1));
            if(r==recipes.end())throw InvalidCacheData("missing analysis recipe");
            recipe_limits(key,*r->second);
            fresh.impl->l0_compiled.emplace(std::move(key),r->second->id);
        }}
    for(const auto& w:fresh.impl->words)if(w->event_plan&&w->event_plan->finite){const auto& p=*w->event_plan;struct Ending{bool known=false;Z steps,terminal;};std::unordered_map<std::string,Ending> endings;for(const auto& item:p.f->links){auto current=item.first;std::vector<std::string> chain_path;std::unordered_set<std::string> seen;Ending suffix;for(;;){auto memo=endings.find(current);if(memo!=endings.end()){suffix=memo->second;break;}auto next=p.f->links.find(current);if(next==p.f->links.end()){auto hit=p.answers.find(current);if(hit!=p.answers.end()&&hit->second.kind==0){suffix.known=true;suffix.terminal=mask_value(current);}endings[current]=suffix;break;}if(!seen.insert(current).second)throw std::invalid_argument("cyclic finite event links");chain_path.push_back(current);current=mask_key(next->second.next.v);}for(auto it=chain_path.rbegin();it!=chain_path.rend();++it){if(suffix.known){mpz_add(suffix.steps.v,suffix.steps.v,p.f->links.at(*it).delay.v);mpz_add_ui(suffix.steps.v,suffix.steps.v,1);}endings[*it]=suffix;}}for(const auto& item:p.f->prefixes){auto end=endings.find(item.first);if(end==endings.end()||!end->second.known||mpz_cmp(end->second.steps.v,item.second.steps.v)||mpz_cmp(end->second.terminal.v,item.second.terminal.v))throw std::invalid_argument("finite prefix disagrees with event chain");}for(const auto& item:p.f->supplies)for(const auto& pair:item.second){Supply expected;auto link=p.f->links.find(item.first);if(link==p.f->links.end()){auto hit=p.answers.find(item.first);if(hit==p.answers.end()||hit->second.kind!=0)throw std::invalid_argument("last supply lacks linked terminal");}else{auto child=p.f->supplies.find(mask_key(link->second.next.v));if(child==p.f->supplies.end()||child->second.find(pair.first)==child->second.end())throw std::invalid_argument("last supply lacks cached suffix");expected=child->second.at(pair.first);if(expected.pc!=pending){mpz_add(expected.pass.v,expected.pass.v,link->second.delay.v);mpz_add_ui(expected.pass.v,expected.pass.v,1);}else for(auto supplied:link->second.supplies)if(supplied.first==pair.first){expected.pass=link->second.delay;mpz_add_ui(expected.pass.v,expected.pass.v,1);expected.pc=supplied.second;break;}}if(expected.pc!=pair.second.pc||mpz_cmp(expected.pass.v,pair.second.pass.v))throw std::invalid_argument("last supply disagrees with event chain");}}

    for(auto& record:coefficient_records){
        auto& owner=*record.first;
        check_ladder(record.second);
        for(auto& item:record.second){
            auto& values=item.second;
            if(owner.matrix.n==2){
                Pair pair(std::move(values[0]),std::move(values[1]));
                if(item.first<owner.coefficients.size())owner.coefficients[item.first]=std::move(pair);
                else owner.coefficients.push_back(std::move(pair));
            }else{
                Cubic cubic{std::move(values[0]),std::move(values[1]),std::move(values[2])};
                if(item.first<owner.cubic_coefficients.size())owner.cubic_coefficients[item.first]=std::move(cubic);
                else owner.cubic_coefficients.push_back(std::move(cubic));
            }
        }
        fresh.impl->restore_legacy(owner);
    }
    for(const auto& c:fresh.impl->cores)if(c.second->matrix.n==2||(c.second->matrix.n==3&&!c.second->rank_one)){
        auto old=fresh.impl->legacy_prior(*c.second);
        if(old&&old!=c.second.get()){
            if(c.second->matrix.n==2)merge_legacy(c.second->coefficients,old->coefficients);
            else merge_legacy(c.second->cubic_coefficients,old->cubic_coefficients);
        }
    }
    for(const auto& item:fresh.impl->supports)fresh.impl->validate_graph(*item.second);
    for(const auto& item:return_loaded){auto word=extension_plans.at(item.first);auto& plan=fresh.impl->returns_plan(*word);ReturnOperatorLoad load_operator=[&](ReturnNative& owner,std::size_t id){auto oid=object_id(id);if(objects.at(oid).kind!=15)throw std::invalid_argument("return kernel requires observer operator");auto op=resource_op(oid);return return_join_operator(owner,op->matrix->matrix,op->debit);};restore_return_records(plan,item.second,load_operator);}
    for(const auto& item:objects)if(item.second.kind==17){
        const auto t=read_tree(item.second.data);
        const auto& f=fields(t,2);
        if(tree_size(f[0])!=1)throw std::invalid_argument("unsupported activity version");
        auto w=words.at(object_id(tree_size(f[1])));
        if(w->family!=Family::uniform&&w->family!=Family::guarded)
            throw std::invalid_argument("activity requires D0 Word");
        const auto activity=activity_records.find(item.first);
        if(activity==activity_records.end())throw std::invalid_argument("activity snapshot missing");
        fresh.impl->activity(fresh,w->id).restore(read_activity(read_tree(activity->second)));
        activity_records.erase(activity);
    }
    if(recovery_ids)for(auto& reference:*recovery_ids){
        const auto owner=cache_object_id(reference.id);
        switch(reference.kind){
        case RecoveryKind::analysis:reference.id=recipes.at(owner)->id;break;
        case RecoveryKind::word:reference.id=words.at(owner)->id;break;
        case RecoveryKind::guarded_word_prepared:reference.id=words.at(owner)->id;break;
        case RecoveryKind::prepared:reference.id=prepared.at(owner);break;
        case RecoveryKind::matrix:reference.id=core(owner)->id;break;
        case RecoveryKind::support:reference.id=supports.at(owner)->id;break;
        default:throw std::invalid_argument("invalid recovery ID kind");
        }
    }
    // Sparse edges carry their verified operators. Keep standalone operators for later reuse.
    for(const auto& item:resource_ops)if(!item.second.sparse_edge)resource_op(item.first);
    for(auto& item:objects)if(item.second.kind==1){Reader r(item.second.data);auto n=r.size();if(r.u()==1){auto c=cores.find(item.first);fresh.impl->identities[n]=c==cores.end()?matrices.at(item.first):c->second->squares[0];}else if(claimed_matrices.find(item.first)==claimed_matrices.end())fresh.impl->extra_matrices.emplace(std::move(item.second.data));}
    fresh.impl->counters=Stats{};
    if(borrowed.sql&&programs)sql.clear_selection();
    sql.exec("COMMIT");
    if(window)window->impl->verify_file();
    sql.confirmed();
    fresh.impl->hierarchy_workers=impl->hierarchy_workers;
    for(const auto& handle:fresh.impl->handles){
        if(handle.guard){
            for(const auto& leaf:handle.guard->states)
                if(leaf.matrix&&leaf.matrix->unit_permutation&&!leaf.matrix->is_identity)
                    fresh.impl->permutation(*leaf.matrix);
        }else if(handle.core->support_permutation&&!handle.core->is_identity){
            fresh.impl->permutation(*handle.core);
        }
    }
    for(const auto& entry:fresh.impl->cores){
        const auto& stored=*entry.second;
        if(stored.transient&&stored.transient->ready&&stored.transient->kernel){
            auto& kernel=*stored.transient->kernel;
            if(kernel.unit_permutation&&!kernel.is_identity)fresh.impl->permutation(kernel);
        }
    }
    if(const auto* previous=impl->console.get()){
        if(previous->recovery)fresh.track_recovery_cache(previous->preserve_guard_preparation);
        else fresh.track_console_cache(previous->persist);
        auto& tracking=*fresh.impl->console;
        tracking.stats=previous->stats;
        // The loaded engine's objects were not recorded in the active journal.
        tracking.require_snapshot();
        if(service_base&&cache_file_id(path)==service_base){
            // The external file is already complete. The separate recovery
            // store still needs its initial snapshot, but this must not stop
            // recording new facts for incremental external checkpoints.
            tracking.recovery_baseline_pending=true;
            tracking.full_checkpoint=false;
            auto confirmed=std::make_unique<Impl::ConsoleCache>();
            confirmed->database=service_base;
            // Program restoration can admit further proofs. Anchor only the
            // proof prefix that came from the file's validated runtime rows.
            confirmed->saved_ledger=service_proofs.has_value();
            confirmed->saved_proofs=service_proofs.value_or(0);
            confirmed->staged_fact_revision=tracking.fact_revision;
            fresh.impl->service_checkpoint=std::move(confirmed);
        }
    }
    swap(fresh);
    if(guard_image)*guard_image=std::move(pending_guard);
    return matched;
#else
    (void)path;(void)programs;(void)learned;(void)accept_empty;(void)proof_source;(void)window;
    (void)guard_image;(void)recovery;(void)recovery_ids;
    throw std::runtime_error("SQLite support was disabled at build time");
#endif
}
}
