#include "l0_control.hpp"
#include <iostream>
#include <stdexcept>

/* Standalone protocol for differential validation of structural certificates. */
namespace d0 {
Z::Z(){mpz_init(v);}Z::Z(unsigned long n){mpz_init_set_ui(v,n);}
Z::Z(const std::string&s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::invalid_argument("integer");}
Z::Z(const Z&x){mpz_init_set(v,x.v);}Z::Z(Z&&x)noexcept{mpz_init(v);mpz_swap(v,x.v);}Z::~Z(){mpz_clear(v);}
Z& Z::operator=(const Z&x){mpz_set(v,x.v);return *this;}Z& Z::operator=(Z&&x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string s(mpz_sizeinbase(v,10)+3,'\0');mpz_get_str(&s[0],10,v);s.resize(std::char_traits<char>::length(s.c_str()));return s;}
}
template<class C>static void sequence(const C&v){std::cout<<'[';bool first=true;for(const auto&x:v){if(!first)std::cout<<',';first=false;std::cout<<x;}std::cout<<']';}
static void row(const d0::Vector&v){std::cout<<'[';bool first=true;for(const auto&x:v){if(!first)std::cout<<',';first=false;std::cout<<x.str();}std::cout<<']';}
static void matrix(const d0::l0::ControlMatrix&m){std::cout<<'[';bool first=true;for(const auto&r:m){if(!first)std::cout<<',';first=false;row(r);}std::cout<<']';}
static void graph(const std::vector<std::vector<std::size_t>>&g){std::cout<<'[';bool first=true;for(const auto&r:g){if(!first)std::cout<<',';first=false;sequence(r);}std::cout<<']';}
int main(){try{
    std::size_t n=0,m=0;while(std::cin>>n>>m){std::vector<pid_row> rows(m);
        for(auto&r:rows)for(unsigned role=0;role<3;++role){std::cin>>r.size[role];if(r.size[role]>2)throw std::invalid_argument("arity");for(unsigned j=0;j<r.size[role];++j)std::cin>>r.variable[role][j];}
        const auto report=d0::l0::classify_control(n,rows);std::cout<<"[\""<<report.label<<"\",\""<<report.reason<<"\",";sequence(report.names);std::cout<<",[";bool first=true;
        for(const auto&r:report.regions){if(!first)std::cout<<',';first=false;std::cout<<'[';matrix(r.matrix);std::cout<<",[";bool initial=true;
            for(const auto&p:r.cone.inequalities){if(!initial)std::cout<<',';initial=false;std::cout<<'[';row(p.first);std::cout<<','<<(p.second?1:0)<<']';}
            std::cout<<"],[";initial=true;for(const auto&f:r.cone.equalities){if(!initial)std::cout<<',';initial=false;row(f);}std::cout<<"],[";initial=true;
            for(const auto&f:r.postwrite){if(!initial)std::cout<<',';initial=false;row(f);}std::cout<<"],[";initial=true;for(auto d:r.decisions){if(!initial)std::cout<<',';initial=false;std::cout<<static_cast<unsigned>(d);}std::cout<<"]]";}
        std::cout<<"],";row(report.adjacency);std::cout<<',';graph(report.components);std::cout<<',';graph(report.cycles);std::cout<<',';graph(report.complex_cycles);
        std::cout<<",[";first=true;for(const auto&r:report.recipes){if(!first)std::cout<<',';first=false;std::cout<<'['<<(r.admitted?1:0)<<','<<r.warm<<','<<r.period<<']';}
        std::cout<<"]]\n"<<std::flush;
    }return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
