#include "finite_returns_monomial.hpp"
#include <fstream>
#include <iostream>
#include <chrono>
namespace d0 {
Z::Z(){mpz_init(v);}Z::Z(unsigned long n){mpz_init_set_ui(v,n);}Z::Z(const std::string&s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::runtime_error("test integer");}
Z::Z(const Z&x){mpz_init_set(v,x.v);}Z::Z(Z&&x)noexcept{mpz_init(v);mpz_swap(v,x.v);}Z::~Z(){mpz_clear(v);}
Z&Z::operator=(const Z&x){mpz_set(v,x.v);return *this;}Z&Z::operator=(Z&&x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string s(mpz_sizeinbase(v,10)+2,'\0');mpz_get_str(&s[0],10,v);s.resize(std::char_traits<char>::length(s.c_str()));return s;}
}
int main(int argc,char**argv)try{
    if(argc<2)throw std::runtime_error("fixture path required");std::ifstream in(argv[1]);if(!in)throw std::runtime_error("fixture missing");
    std::size_t cases=0,queries=0,zeros=0,n,m,pc,p,q,query_count;std::string a,b;
    auto begin=std::chrono::steady_clock::now();
    while(in>>n>>m>>pc>>p>>q>>a>>b>>query_count){
        std::vector<pid_row>rows(m);for(auto&r:rows)for(unsigned role=0;role<3;++role){in>>r.size[role];for(unsigned j=0;j<r.size[role];++j)in>>r.variable[role][j];}
        pid_finite_returns::MonomialDescriptor plan(rows,n,pc,p,q,d0::Z(a),d0::Z(b));
        for(std::size_t z=0;z<query_count;++z){d0::Vector x(n);std::string text;for(auto&v:x){in>>text;v=d0::Z(text);}in>>text;d0::Z T(text);auto actual=plan.apply(x,T);
            for(std::size_t i=0;i<n;++i){in>>text;d0::Z want(text);if(mpz_cmp(actual[i].v,want.v))throw std::runtime_error("monomial state mismatch case "+std::to_string(cases)+" coordinate "+std::to_string(i));}
            for(std::size_t i=0;i<n;++i){in>>text;d0::Z got;bool has=plan.first_zero(x,i,got);if((text=="-")!=!has||(has&&got.str()!=text))throw std::runtime_error("monomial first-zero mismatch case "+std::to_string(cases)+" coordinate "+std::to_string(i));++zeros;}++queries;
        }++cases;
    }
    std::cout<<"PASS monomial C++/GMP "<<cases<<" words "<<queries<<" states "<<zeros<<" first-zero, seconds "<<std::chrono::duration<double>(std::chrono::steady_clock::now()-begin).count()<<"\n";return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<"\n";return 1;}
