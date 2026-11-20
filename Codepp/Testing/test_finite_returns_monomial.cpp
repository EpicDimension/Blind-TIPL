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
static void check_profiles(){
    using namespace pid_finite_returns::mono_detail;
    const B unit=num(1);
    const auto fixed=simple(num(0),num(0),num(0),num(10));
    const auto slope=simple(num(0),num(0),num(2),num(0));
    const std::vector<Piece> gaps{{num(0),num(2),fixed},{num(5),num(7),fixed}};
    const auto check=[&](const std::vector<Piece>& left,const std::vector<Piece>& right,
                         const B& r=num(1),const B& z=num(1)){
        const auto merged=merge_profiles(left,right,r,z);
        for(long i=0;i<20;++i){
            B point=num(i);
            const auto* a=active(left,point);
            const auto* b=active(right,point);
            const auto* expected=!a?b:!b?a:value(*a,point,r,z)<=value(*b,point,r,z)?a:b;
            const auto* got=active(merged,point);
            if(bool(expected)!=bool(got)||(expected&&!equal(*expected,*got)))
                throw std::runtime_error("profile minimum mismatch at "+std::to_string(i));
        }
    };
    check(gaps,{});
    check({{num(0),num(10),fixed}},{{num(1),num(9),slope},{num(10),{},fixed}});
    check({{num(8),num(10),slope},{num(0),num(3),fixed},{num(2),num(10),slope},{num(4),num(4),slope}},
          {{num(6),{},fixed},{num(0),num(9),slope}});
    check({{num(0),{},fixed}},{{num(0),num(4),slope},{num(8),num(10),slope}});
    const auto ties=[&](const Curve& a,const Curve& b,const B& r,const B& z){
        for(const auto& bounds:{std::pair{0,10},std::pair{1,10},std::pair{0,3}}){
            const std::vector<Piece> left{{num(bounds.first),num(bounds.second),a}};
            const std::vector<Piece> right{{num(bounds.first),num(bounds.second),b}};
            check(left,right,r,z);
            check(right,left,r,z);
        }
    };
    const auto exponential=simple(num(0),unit,num(0),num(0));
    ties(exponential,simple(num(0),num(0),num(0),num(4)),unit,num(2));
    ties(exponential,slope,unit,num(2));
    ties(simple(num(3),num(0),num(0),num(0)),simple(num(0),unit,num(0),num(3)),num(2),num(3));
}
int main(int argc,char**argv)try{
    check_profiles();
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
