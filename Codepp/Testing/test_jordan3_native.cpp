/* Jordan-3 identities against independent polynomial convolution/division. */
#include "small_power.hpp"
#include "jordan3_power.hpp"
#include <iostream>
#include <random>
#include <stdexcept>
namespace d0 {
Z::Z(){mpz_init(v);} Z::Z(unsigned long n){mpz_init_set_ui(v,n);}
Z::Z(const std::string&s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::invalid_argument("integer");}
Z::Z(const Z&x){mpz_init_set(v,x.v);} Z::Z(Z&&x)noexcept{mpz_init(v);mpz_swap(v,x.v);} Z::~Z(){mpz_clear(v);}
Z& Z::operator=(const Z&x){mpz_set(v,x.v);return *this;} Z& Z::operator=(Z&&x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string out(mpz_sizeinbase(v,10)+3,'\0');mpz_get_str(&out[0],10,v);out.resize(std::char_traits<char>::length(out.c_str()));return out;}
}
using Triple=std::array<d0::Z,3>;
static d0::Vector ordinary(const d0::Vector& modulus,unsigned long t){
    auto result=d0::small_power::detail::unit(3,0),power=d0::small_power::detail::unit(3,1);
    while(t){if(t&1)result=d0::small_power::multiply_mod(result,power,modulus);t>>=1;
        if(t)power=d0::small_power::multiply_mod(power,power,modulus);}return result;
}
int main(){using d0::Z;std::mt19937_64 rng(202610220201);std::size_t checks=0,rows=0;
    auto scalar=[](const Z& root,mpz_srcptr t){if(mpz_sgn(t)<0)throw std::runtime_error("negative scalar exponent");Z out;mpz_pow_ui(out.v,root.v,mpz_get_ui(t));return out;};
    for(unsigned long c:{2ul,3ul,4ul,5ul,17ul,257ul,65537ul}){
        Z root(c);d0::Vector modulus(3);mpz_pow_ui(modulus[0].v,root.v,3);
        mpz_mul(modulus[1].v,root.v,root.v);mpz_mul_si(modulus[1].v,modulus[1].v,-3);mpz_mul_ui(modulus[2].v,root.v,3);
        Triple base;mpz_set_ui(base[1].v,1);std::vector<Triple> bank{base},old{base};
        std::vector<Triple> empty;
        const auto edge_scalar=[](const Z&,mpz_srcptr)->Z{
            throw std::runtime_error("unit coefficients do not call scalar power");
        };
        for(auto* ladder:{&bank,&empty}){
            const auto before=ladder->size();
            for(unsigned long t:{0ul,1ul}){
                const Z exponent(t);
                const auto got=d0::jordan3_power::coefficients(root,exponent.v,*ladder,edge_scalar);
                const auto expected=ordinary(modulus,t);
                for(std::size_t j=0;j<3;++j)if(mpz_cmp(got[j].v,expected[j].v))
                    throw std::runtime_error("unit Jordan coefficient");
                ++checks;
            }
            Z negative;
            mpz_set_si(negative.v,-1);
            bool rejected=false;
            try{d0::jordan3_power::coefficients(root,negative.v,*ladder,edge_scalar);}
            catch(const std::invalid_argument&){rejected=true;}
            if(!rejected||ladder->size()!=before)throw std::runtime_error("Jordan edge modified its ladder");
        }
        for(unsigned long t:{17ul,4096ul,4233ul}){
            const Z exponent(t);
            const auto got=d0::jordan3_power::coefficients(root,exponent.v,empty,scalar);
            const auto expected=ordinary(modulus,t);
            for(std::size_t j=0;j<3;++j)if(mpz_cmp(got[j].v,expected[j].v))
                throw std::runtime_error("Jordan coefficient from empty ladder");
            if((t<4096||mpz_popcount(root.v)==1)?!empty.empty():empty.size()!=13)
                throw std::runtime_error("unexpected Jordan ladder growth");
            ++checks;
        }
        for(std::size_t bit=0;bit<empty.size();++bit){
            const auto expected=ordinary(modulus,1ul<<bit);
            for(std::size_t j=0;j<3;++j)if(mpz_cmp(empty[bit][j].v,expected[j].v))
                throw std::runtime_error("Jordan seed is not canonical");
            ++rows;
        }
        for(unsigned long t=2;t<129;++t){Z count(t);const auto got=d0::jordan3_power::coefficients(root,count.v,bank,scalar);const auto expected=ordinary(modulus,t);
            for(std::size_t j=0;j<3;++j)if(mpz_cmp(got[j].v,expected[j].v))throw std::runtime_error("small Jordan coefficient");++checks;}
        for(unsigned i=0;i<18;++i){const auto exact=ordinary(modulus,1ul<<i);if(i==0)old.clear();else old.emplace_back();
            Triple row;for(std::size_t j=0;j<3;++j)row[j]=exact[j];if(i==0)old.push_back(row);else old.back()=row;}
        for(auto* ladder:{&bank,&old})for(unsigned long t:{4096ul,4233ul,65536ul,65673ul}){
            Z count(t);const auto got=d0::jordan3_power::coefficients(root,count.v,*ladder,scalar);const auto expected=ordinary(modulus,t);
            for(std::size_t j=0;j<3;++j)if(mpz_cmp(got[j].v,expected[j].v))throw std::runtime_error("large Jordan coefficient");++checks;
            for(std::size_t bit=0;bit<ladder->size();++bit){const auto expected_row=ordinary(modulus,1ul<<bit);
                for(std::size_t j=0;j<3;++j)if(mpz_cmp((*ladder)[bit][j].v,expected_row[j].v))throw std::runtime_error("Jordan changed an old canonical row");++rows;}
        }
        for(unsigned i=0;i<32;++i){const auto t=2+static_cast<unsigned long>(rng()%8192);Z count(t);
            const auto got=d0::jordan3_power::coefficients(root,count.v,bank,scalar);const auto expected=ordinary(modulus,t);
            for(std::size_t j=0;j<3;++j)if(mpz_cmp(got[j].v,expected[j].v))throw std::runtime_error("random Jordan coefficient");++checks;}
    }
    std::cout<<"PASS "<<checks<<" Jordan coefficients and "<<rows<<" canonical rows\n";
}
