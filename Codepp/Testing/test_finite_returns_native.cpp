#include "finite_returns.hpp"
#include <fstream>
#include <iostream>
#include <chrono>
namespace d0 {
Z::Z(){mpz_init(v);}Z::Z(unsigned long n){mpz_init_set_ui(v,n);}Z::Z(const std::string&s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::runtime_error("test integer");}
Z::Z(const Z&x){mpz_init_set(v,x.v);}Z::Z(Z&&x)noexcept{mpz_init(v);mpz_swap(v,x.v);}Z::~Z(){mpz_clear(v);}
Z&Z::operator=(const Z&x){mpz_set(v,x.v);return *this;}Z&Z::operator=(Z&&x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string s(mpz_sizeinbase(v,10)+2,'\0');mpz_get_str(&s[0],10,v);s.resize(std::char_traits<char>::length(s.c_str()));return s;}
}
static void check_invalid_roles() {
    using pid_finite_returns::recognize;
    using pid_finite_returns::Rows;
    const pid_row delta = {{2, 0, 1}, {{0, 1}, {0, 0}, {2, 0}}};
    if (!recognize(3, Rows{delta})) throw std::runtime_error("valid return row not admitted");
    for (unsigned role = 0; role < 3; ++role) {
        auto invalid = delta;
        invalid.size[role] = 3;
        if (recognize(3, Rows{delta, invalid})) throw std::runtime_error("oversized return role admitted");
        invalid.size[role] = 1;
        invalid.variable[role][0] = 3;
        if (recognize(3, Rows{delta, invalid})) throw std::runtime_error("return coordinate outside width admitted");
    }
    auto missing = delta;
    missing.size[0] = 0;
    if (recognize(3, Rows{delta, missing})) throw std::runtime_error("empty return source admitted");
}
static void check_guard_events(){
    using pid_finite_returns::Plan;
    using pid_finite_returns::Rows;
    using pid_finite_returns::Spec;
    const auto row=[](unsigned long from,unsigned long to){
        pid_row out={};
        out.size[0]=out.size[2]=1;
        out.variable[0][0]=from;
        out.variable[2][0]=to;
        return out;
    };
    const auto check=[](const Rows& rows,unsigned long mask,std::optional<std::size_t> expected){
        Spec spec;
        spec.kind=4;
        spec.width=5;
        spec.guards={4};
        Plan plan(rows,spec.width,spec);
        if(plan.guard_event_for(d0::Z(mask))!=expected)
            throw std::runtime_error("terminal guard activation mismatch");
    };
    check({row(0,1),row(1,0),row(3,4)},1ul,{});
    check({row(0,1),row(1,0),row(2,0),row(3,4)},5ul,{});
    check({row(0,4)},1ul,1);
    check({row(3,4),row(2,3),row(1,2),row(0,1)},1ul,4);
    check({row(0,2),row(1,0),row(2,1),row(3,4)},1ul,{});
}
int main(int argc,char**argv)try{
    check_invalid_roles();
    check_guard_events();
    if(argc<2)throw std::runtime_error("fixture path required");std::ifstream in(argv[1]);if(!in)throw std::runtime_error("fixture missing");
    std::size_t cases=0,queries=0,zeros=0,fir_profiles=0,n,m,kind,query_count;std::string text;
    auto begin=std::chrono::steady_clock::now();
    while(in>>n>>m>>kind>>query_count){
        std::vector<pid_row>rows(m);for(auto&r:rows)for(unsigned role=0;role<3;++role){in>>r.size[role];for(unsigned j=0;j<r.size[role];++j)in>>r.variable[role][j];}
        auto certificate=pid_finite_returns::recognize(n,rows);if((certificate?certificate->kind:0)!=kind)throw std::runtime_error("recognition mismatch case "+std::to_string(cases)+" expected "+std::to_string(kind)+" actual "+std::to_string(certificate?certificate->kind:0));
        if(!kind){++cases;continue;}
        pid_finite_returns::Plan plan(rows,n,*certificate);
        for(std::size_t z=0;z<query_count;++z){d0::Vector x(n);for(auto&v:x){in>>text;v=d0::Z(text);}in>>text;d0::Z T(text);auto actual=plan.apply(x,T);
            for(std::size_t i=0;i<n;++i){in>>text;d0::Z want(text);if(mpz_cmp(actual[i].v,want.v))throw std::runtime_error("return state mismatch case "+std::to_string(cases)+" kind "+std::to_string(kind)+" coordinate "+std::to_string(i)+" actual "+actual[i].str()+" want "+text);}
            for(std::size_t i=0;i<n;++i){in>>text;d0::Z got;bool has=plan.first_zero(x,i,got);if((text=="-")!=!has||(has&&got.str()!=text))throw std::runtime_error("return first-zero mismatch case "+std::to_string(cases)+" kind "+std::to_string(kind)+" coordinate "+std::to_string(i)+" actual "+(has?got.str():"-")+" want "+text);++zeros;}++queries;
        }for(const auto&mode:plan.modes)if(mode.second->fir)for(const auto&profile:*mode.second->fir)fir_profiles+=profile.second.has_value();++cases;
    }
    std::cout<<"PASS returns C++/GMP "<<cases<<" words "<<queries<<" states "<<zeros<<" first-zero "<<fir_profiles<<" FIR profiles, seconds "<<std::chrono::duration<double>(std::chrono::steady_clock::now()-begin).count()<<"\n";return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<"\n";return 1;}
