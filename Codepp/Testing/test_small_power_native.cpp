#include "small_power.hpp"
#include <algorithm>
#include <chrono>
#include <iostream>
#include <random>
#include <stdexcept>

namespace d0 {
Z::Z(){mpz_init(v);}Z::Z(unsigned long n){mpz_init_set_ui(v,n);}
Z::Z(const std::string&s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::invalid_argument("bad integer");}
Z::Z(const Z&x){mpz_init_set(v,x.v);}Z::Z(Z&&x)noexcept{mpz_init(v);mpz_swap(v,x.v);}Z::~Z(){mpz_clear(v);}
Z&Z::operator=(const Z&x){mpz_set(v,x.v);return *this;}Z&Z::operator=(Z&&x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string out(mpz_sizeinbase(v,10)+3,'\0');mpz_get_str(&out[0],10,v);out.resize(std::char_traits<char>::length(out.c_str()));return out;}
}
using d0::Matrix;using d0::Vector;using d0::Z;
namespace power=d0::small_power;
static void require(bool value,const char*message){if(!value)throw std::runtime_error(message);}
static Matrix identity(std::size_t n){Matrix out;out.n=n;out.a.resize(n*n);for(std::size_t i=0;i<n;++i)mpz_set_ui(out.a[i*n+i].v,1);return out;}
static Matrix product(const Matrix&a,const Matrix&b){Matrix out;out.n=a.n;out.a.resize(a.n*a.n);for(std::size_t i=0;i<a.n;++i)for(std::size_t j=0;j<a.n;++j)for(std::size_t k=0;k<a.n;++k)mpz_addmul(out.a[i*a.n+j].v,a.a[i*a.n+k].v,b.a[k*a.n+j].v);return out;}
static Matrix old_power(Matrix value,unsigned long exponent){auto out=identity(value.n);while(exponent){if(exponent&1)out=product(out,value);exponent>>=1;if(exponent)value=product(value,value);}return out;}
static bool same(const Matrix&a,const Matrix&b){return a.n==b.n&&power::detail::same(a.a,b.a);}
static std::vector<Matrix> make_basis(const Matrix&a){std::vector<Matrix> out;out.reserve(a.n);out.push_back(identity(a.n));out.push_back(a);while(out.size()<a.n)out.push_back(product(out.back(),a));return out;}
static std::vector<const Matrix*> pointers(const std::vector<Matrix>&basis){std::vector<const Matrix*> out;for(const auto&matrix:basis)out.push_back(&matrix);return out;}
static void repeated_power_width_selftest(){
    Matrix repeated=identity(4);
    for(std::size_t i=0;i<repeated.n;++i)mpz_set_ui(repeated.a[i*repeated.n+i].v,3);
    const auto basis=make_basis(repeated);
    const auto reduction=power::modulus(repeated,pointers(basis));
    for(unsigned bits:{32u,64u})for(bool below:{true,false}){
        Z exponent;
        mpz_setbit(exponent.v,bits);
        if(below)mpz_sub_ui(exponent.v,exponent.v,1);
        std::vector<Vector> ladder;
        const d0::numeric_limit::Scope limit(128);
        bool rejected=false;
        try{power::coefficients(reduction,ladder,exponent.v);}
        catch(const std::runtime_error&){rejected=true;}
        require(rejected,"repeated root exceeded the arithmetic budget");
        const bool within_u64=bits<64||below;
        require((ladder.size()==1)==within_u64,"repeated root used the wrong exponent tier");
    }
}
static void native_quota_selftest(){
    namespace quota=d0::numeric_limit;
    const Z base(2), negative=[] { Z n; mpz_set_si(n.v,-1); return n; }();
    std::uint64_t converted=7;
    require(!quota::try_uint64(negative.v,converted)&&converted==7,"negative GMP value was converted");
    for(unsigned boundary:{32u,64u}){
        Z exponent;
        mpz_setbit(exponent.v,boundary);
        mpz_sub_ui(exponent.v,exponent.v,1);
        const auto below=boundary==64?UINT64_MAX:UINT32_MAX;
        require(quota::try_uint64(exponent.v,converted)&&converted==below,"GMP value below native boundary differs");
        mpz_add_ui(exponent.v,exponent.v,1);
        const bool fits=quota::try_uint64(exponent.v,converted);
        require(fits==(boundary==32),"GMP overflow was truncated");
        if(fits)require(converted==(std::uint64_t{1}<<32),"GMP value was truncated at LLP64 boundary");
        const quota::Scope scope(boundary==32?(std::uint64_t{1}<<32)+1:UINT64_MAX);
        bool rejected=false;
        try{quota::check_power(base.v,exponent.v);}
        catch(const quota::Exceeded&){rejected=true;}
        require(rejected==(boundary==64),"large bit-budget check differs at boundary");
        if(!rejected){
            mpz_add_ui(exponent.v,exponent.v,1);
            try{quota::check_power(base.v,exponent.v);}
            catch(const quota::Exceeded&){rejected=true;}
            require(rejected,"power just past the 32-bit quota was accepted");
        }
    }
}
static void selftest(){
    native_quota_selftest();
    repeated_power_width_selftest();
    std::mt19937_64 rng(202610220251);std::size_t queries=0;
    for(std::size_t trial=0;trial<1200;++trial){const auto n=std::size_t(4)+trial%3;Matrix a;a.n=n;a.a.resize(n*n);for(auto&value:a.a){auto small=static_cast<long>(rng()%5);if(trial%5==0)small-=2;mpz_set_si(value.v,small);}
        auto basis=make_basis(a);auto refs=pointers(basis);auto reduction=power::modulus(a,refs);require(power::validate_basis(a,reduction,refs),"canonical basis was rejected");std::vector<Vector> ladder;
        for(unsigned query=0;query<3;++query){unsigned long steps=static_cast<unsigned long>(rng()%257);Z t(steps);auto coefficients=power::coefficients(reduction,ladder,t.v);auto actual=power::materialize(coefficients,refs);require(same(actual,old_power(a,steps)),"Cayley--Hamilton power differs from binary squaring");require(power::validate_ladder(reduction,ladder),"valid coefficient ladder was rejected");++queries;}
        auto corrupt=reduction;mpz_add_ui(corrupt[0].v,corrupt[0].v,1);require(!power::validate_basis(a,corrupt,refs),"invalid characteristic polynomial was accepted");
        if(ladder.size()>1){auto corrupted=ladder;mpz_add_ui(corrupted.back()[0].v,corrupted.back()[0].v,1);require(!power::validate_ladder(reduction,corrupted),"invalid coefficient square was accepted");}
        Z negative;mpz_set_si(negative.v,-1);const auto before=ladder.size();bool rejected=false;try{power::coefficients(reduction,ladder,negative.v);}catch(const std::invalid_argument&){rejected=true;}require(rejected&&ladder.size()==before,"negative exponent changed the plan");
    }
    for(std::size_t n=4;n<=6;++n)for(mp_bitcnt_t bits:{mp_bitcnt_t(8192),mp_bitcnt_t(16384),mp_bitcnt_t(32768)}){
        Z exponent;mpz_setbit(exponent.v,bits);mpz_add_ui(exponent.v,exponent.v,12345);Matrix jordan=identity(n);for(std::size_t i=0;i+1<n;++i)mpz_set_ui(jordan.a[i*n+i+1].v,1);
        auto basis=make_basis(jordan);auto refs=pointers(basis);auto reduction=power::modulus(jordan,refs);std::vector<Vector> ladder;auto actual=power::materialize(power::coefficients(reduction,ladder,exponent.v),refs);
        for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){Z expected;if(j>=i)mpz_bin_ui(expected.v,exponent.v,static_cast<unsigned long>(j-i));require(mpz_cmp(expected.v,actual.a[i*n+j].v)==0,"large unipotent exponent differs from binomial identity");}
        require(ladder.size()==1,"unipotent fast path extended a redundant ladder");
        Matrix cycle;cycle.n=n;cycle.a.resize(n*n);for(std::size_t i=0;i<n;++i)mpz_set_ui(cycle.a[i*n+(i+1)%n].v,1);basis=make_basis(cycle);refs=pointers(basis);reduction=power::modulus(cycle,refs);ladder.clear();actual=power::materialize(power::coefficients(reduction,ladder,exponent.v),refs);require(same(actual,basis[mpz_fdiv_ui(exponent.v,static_cast<unsigned long>(n))]),"large periodic exponent differs from its residue");require(ladder.size()==1,"periodic fast path extended a redundant ladder");
        Matrix shift;shift.n=n;shift.a.resize(n*n);for(std::size_t i=0;i+1<n;++i)mpz_set_ui(shift.a[i*n+i+1].v,1);basis=make_basis(shift);refs=pointers(basis);reduction=power::modulus(shift,refs);ladder.clear();actual=power::materialize(power::coefficients(reduction,ladder,exponent.v),refs);for(const auto&value:actual.a)require(!mpz_sgn(value.v),"large nilpotent exponent did not vanish");require(ladder.size()==1,"nilpotent fast path extended a redundant ladder");
    }
    for(std::size_t n=4;n<=6;++n){auto a=identity(n);auto basis=make_basis(a);auto refs=pointers(basis);Vector alternate(n);mpz_set_ui(alternate[0].v,1);require(!power::validate_basis(a,alternate,refs),"noncanonical annihilator was accepted as characteristic");
        for(mp_bitcnt_t bits:{mp_bitcnt_t(1),mp_bitcnt_t(4096)}){Matrix repeated=identity(n);Z root;mpz_setbit(root.v,bits);mpz_add_ui(root.v,root.v,1);for(std::size_t i=0;i<n;++i){repeated.a[i*n+i]=root;if(i+1<n)mpz_set_ui(repeated.a[i*n+i+1].v,1);}basis=make_basis(repeated);refs=pointers(basis);auto reduction=power::modulus(repeated,refs);for(unsigned long t:{4ul,6ul,17ul,64ul}){std::vector<Vector> ladder;Z exponent(t);auto actual=power::materialize(power::coefficients(reduction,ladder,exponent.v),refs);require(same(actual,old_power(repeated,t)),"repeated nonunit root differs from binary power");require(ladder.size()==1,"repeated-root path extended a redundant ladder");}}
    }
    std::cout<<"{\"status\":\"PASS\",\"queries\":"<<queries<<",\"huge_exponents\":27}\n";
}
static void protocol(){std::size_t n;std::string ts;while(std::cin>>n>>ts){if(n<4||n>6)throw std::invalid_argument("width");Matrix a;a.n=n;a.a.resize(n*n);for(auto&value:a.a){std::string text;std::cin>>text;if(mpz_set_str(value.v,text.c_str(),10))throw std::invalid_argument("integer");}Z t(ts);auto basis=make_basis(a);auto refs=pointers(basis);auto reduction=power::modulus(a,refs);std::vector<Vector> ladder;auto coefficients=power::coefficients(reduction,ladder,t.v);auto matrix=power::materialize(coefficients,refs);for(const auto*values:{&reduction,&coefficients,&matrix.a}){for(std::size_t i=0;i<values->size();++i)std::cout<<(i?" ":"")<<(*values)[i].str();std::cout<<'\n';}std::cout<<power::validate_basis(a,reduction,refs)<<' '<<power::validate_ladder(reduction,ladder)<<' '<<ladder.size()<<'\n';}}
int main(int argc,char**argv){try{if(argc>1&&std::string(argv[1])=="--protocol")protocol();else selftest();return 0;}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
