#ifndef PID_FINITE_RETURNS_MONOMIAL_HPP
#define PID_FINITE_RETURNS_MONOMIAL_HPP
#include "d0.hpp"
#include "numeric_limit.hpp"
#include <algorithm>
#include <array>
#include <limits>
#include <numeric>
#include <optional>
#include <stdexcept>
#include <unordered_map>
#include <utility>

namespace pid_finite_returns {
namespace mono_detail {
using B=d0::Z;
using V=d0::Vector;
using M=std::vector<V>;
inline B num(long x){B z;mpz_set_si(z.v,x);return z;}
inline B size(std::size_t x){B z;if(x<=std::numeric_limits<unsigned long>::max())mpz_set_ui(z.v,static_cast<unsigned long>(x));else mpz_import(z.v,1,1,sizeof(x),0,0,&x);return z;}
inline B operator+(const B&a,const B&b){B z;mpz_add(z.v,a.v,b.v);return z;}
inline B operator-(const B&a,const B&b){B z;mpz_sub(z.v,a.v,b.v);return z;}
inline B operator-(const B&a){B z;mpz_neg(z.v,a.v);return z;}
inline B operator*(const B&a,const B&b){B z;d0::numeric_limit::multiply(z.v,a.v,b.v);return z;}
inline B operator/(const B&a,const B&b){B z;mpz_fdiv_q(z.v,a.v,b.v);return z;}
inline B operator%(const B&a,const B&b){B z;mpz_fdiv_r(z.v,a.v,b.v);return z;}
inline bool operator==(const B&a,const B&b){return mpz_cmp(a.v,b.v)==0;}
inline bool operator!=(const B&a,const B&b){return !(a==b);}
inline bool operator<(const B&a,const B&b){return mpz_cmp(a.v,b.v)<0;}
inline bool operator>(const B&a,const B&b){return b<a;}
inline bool operator<=(const B&a,const B&b){return !(b<a);}
inline bool operator>=(const B&a,const B&b){return !(a<b);}
inline bool zero(const B&a){return mpz_sgn(a.v)==0;}
inline int sign(const B&a){return mpz_sgn(a.v);}
inline B ceildiv(const B&a,const B&b){B z;mpz_cdiv_q(z.v,a.v,b.v);return z;}
inline B gcd(const B&a,const B&b){B z;mpz_gcd(z.v,a.v,b.v);return z;}
inline B minimum(const B&a,const B&b){return a<b?a:b;}
inline B maximum(const B&a,const B&b){return a>b?a:b;}
inline std::size_t index(const B&x){
    if(sign(x)<0 || mpz_sizeinbase(x.v,2)>sizeof(std::size_t)*8)
        throw std::length_error("monomial structural index exceeds address space");
    std::size_t out=0,count=0;mpz_export(&out,&count,1,sizeof(out),0,0,x.v);return out;
}
inline B power(const B&base,const B&exponent){
    if(sign(exponent)<0)throw std::logic_error("negative integer exponent");
    if(base==num(1))return num(1);
    d0::numeric_limit::check_power(base.v,exponent.v);
    if(mpz_fits_ulong_p(exponent.v)){B out;mpz_pow_ui(out.v,base.v,mpz_get_ui(exponent.v));d0::numeric_limit::check_integer(out.v);return out;}
    B out=num(1),a=base,k=exponent;
    while(!zero(k)){if(mpz_odd_p(k.v))out=out*a;mpz_fdiv_q_2exp(k.v,k.v,1);if(!zero(k))a=a*a;}
    return out;
}
inline B power(const B&a,std::size_t exponent){return power(a,size(exponent));}
inline B ceil_log(const B&base,const B&value){
    if(value<=num(1))return num(0);
    if(base>=value)return num(1);
    const std::size_t base_bits=mpz_sizeinbase(base.v,2),value_bits=mpz_sizeinbase(value.v,2);
    if(mpz_popcount(base.v)==1){B before=value-num(1);return size((mpz_sizeinbase(before.v,2)+base_bits-2)/(base_bits-1));}
    std::size_t lo=0,hi=(value_bits+base_bits-2)/(base_bits-1);
    while(lo<hi){const auto mid=lo+(hi-lo)/2;if(power(base,mid)>=value)hi=mid;else lo=mid+1;}
    return size(lo);
}
struct PowerCache{
    const B& base;
    std::unordered_map<unsigned long,B> values;
    std::size_t remaining=32*1024;
    explicit PowerCache(const B& value):base(value){}
    const B& get(const B&exponent,B&scratch){
        if(mpz_fits_ulong_p(exponent.v)){
            const auto key=mpz_get_ui(exponent.v);
            auto existing=values.find(key);
            if(existing!=values.end())return existing->second;
            scratch=power(base,exponent);
            const auto limbs=mpz_size(scratch.v);
            if(values.size()<128&&remaining>=96&&limbs<=(remaining-96)/sizeof(mp_limb_t)){
                remaining-=96+limbs*sizeof(mp_limb_t);
                return values.emplace(key,std::move(scratch)).first->second;
            }
        }else scratch=power(base,exponent);
        return scratch;
    }
};
inline B affine(const B&a,const B&cost,const B&x,const B&count,PowerCache* shared=nullptr){
    if(a==num(1))return x+count*cost;
    B scratch;
    const B& p=shared?shared->get(count,scratch):(scratch=power(a,count));
    return p*x+cost*((p-num(1))/(a-num(1)));
}
inline void add_product(B&out,const B&a,const B&b){
    if(mpz_cmp_ui(a.v,1)==0)mpz_add(out.v,out.v,b.v);
    else if(mpz_cmp_si(a.v,-1)==0)mpz_sub(out.v,out.v,b.v);
    else mpz_addmul(out.v,a.v,b.v);
}
inline M eye(std::size_t n){M a; a.reserve(n);for(std::size_t i=0;i<n;++i){a.emplace_back(n);mpz_set_ui(a.back()[i].v,1);}return a;}
inline V mv(const M&a,const V&x){V y(a.size());for(std::size_t i=0;i<a.size();++i)for(std::size_t j=0;j<x.size();++j)if(!zero(a[i][j])&&!zero(x[j]))add_product(y[i],a[i][j],x[j]);return y;}
inline M mm(const M&a,const M&b){M c;c.reserve(a.size());for(std::size_t i=0;i<a.size();++i){auto&row=c.emplace_back(a.size());for(std::size_t k=0;k<a.size();++k)if(!zero(a[i][k]))for(std::size_t j=0;j<a.size();++j)if(!zero(b[k][j]))add_product(row[j],a[i][k],b[k][j]);}return c;}
inline bool equal(const M&a,const M&b){if(a.size()!=b.size())return false;for(std::size_t i=0;i<a.size();++i)for(std::size_t j=0;j<a.size();++j)if(a[i][j]!=b[i][j])return false;return true;}
using SparseRow=std::vector<std::pair<std::size_t,B>>;
struct SparseTable {
    std::size_t width=0;
    std::vector<SparseRow> rows;
    SparseTable()=default;
    explicit SparseTable(M dense):width(dense.empty()?0:dense.front().size()),rows(dense.size()){
        for(std::size_t i=0;i<dense.size();++i)for(std::size_t j=0;j<width;++j)
            if(!zero(dense[i][j]))rows[i].emplace_back(j,std::move(dense[i][j]));
    }
};
inline V mv(const SparseTable&a,const V&x){
    V y(a.rows.size());
    for(std::size_t i=0;i<a.rows.size();++i)for(const auto&term:a.rows[i])
        if(!zero(x[term.first]))add_product(y[i],term.second,x[term.first]);
    return y;
}
inline void literal_row(const pid_row&r,V&x,B*flow=nullptr){
    if(flow)mpz_set_ui(flow->v,0);
    for(unsigned j=0;j<r.size[1];++j)if(zero(x[r.variable[1][j]]))return;
    auto source=r.variable[0][0];
    if(r.size[0]==2&&x[r.variable[0][1]]<x[source])source=r.variable[0][1];
    auto& amount=x[source];
    if(zero(amount))return;
    if(r.size[0]==2){auto& other=x[r.variable[0][source==r.variable[0][0]?1:0]];mpz_sub(other.v,other.v,amount.v);}
    for(unsigned j=0;j<r.size[2];++j){auto& target=x[r.variable[2][j]];mpz_add(target.v,target.v,amount.v);}
    if(flow)mpz_swap(flow->v,amount.v);else mpz_set_ui(amount.v,0);
}
inline V literal(const std::vector<pid_row>&rows,V x,B*flow=nullptr){
    if(flow)mpz_set_ui(flow->v,0);
    for(const auto&r:rows)literal_row(r,x,r.size[0]==2?flow:nullptr);
    return x;
}
template<class Iter> inline M matrix(Iter first,Iter last,std::size_t n){
    d0::numeric_limit::check_matrix_cells(n);
    M out=eye(n);for(;first!=last;++first){const auto&r=*first;if(r.size[1]||r.size[0]!=1)throw std::logic_error("monomial matrix is not an ordinary fixed face");
        auto& amount=out[r.variable[0][0]];
        for(std::size_t j=0;j<n;++j)if(mpz_sgn(amount[j].v)){
            for(unsigned k=0;k<r.size[2];++k){auto& target=out[r.variable[2][k]][j];d0::numeric_limit::add(target.v,target.v,amount[j].v);}
            mpz_set_ui(amount[j].v,0);
        }
    }return out;
}

/* Rational arithmetic is confined to preparation. Searches use Curve integers. */
struct Q{
    mpq_t v;
    Q(){mpq_init(v);}
    explicit Q(long x){mpq_init(v);mpq_set_si(v,x,1);}
    explicit Q(const B&x){mpq_init(v);mpq_set_z(v,x.v);}
    Q(const B&n,const B&d){mpq_init(v);mpq_set_num(v,n.v);mpq_set_den(v,d.v);mpq_canonicalize(v);}
    Q(const Q&q){mpq_init(v);mpq_set(v,q.v);}
    Q(Q&&q)noexcept{mpq_init(v);mpq_swap(v,q.v);}
    Q&operator=(const Q&q){if(this!=&q)mpq_set(v,q.v);return *this;}
    Q&operator=(Q&&q)noexcept{if(this!=&q)mpq_swap(v,q.v);return *this;}
    ~Q(){mpq_clear(v);}
};
inline Q operator+(const Q&a,const Q&b){Q q;mpq_add(q.v,a.v,b.v);return q;}
inline Q operator-(const Q&a,const Q&b){Q q;mpq_sub(q.v,a.v,b.v);return q;}
inline Q operator*(const Q&a,const Q&b){Q q;mpq_mul(q.v,a.v,b.v);return q;}
inline Q pf(const B&a,const B&k){return sign(k)>=0?Q(power(a,k)):Q(num(1),power(a,-k));}
struct Curve{std::array<B,4>c;B denominator=num(1);};
inline Curve curve(const std::array<Q,4>&q){
    Curve c;for(const auto&x:q)mpz_lcm(c.denominator.v,c.denominator.v,mpq_denref(x.v));
    B common=c.denominator;
    for(std::size_t i=0;i<4;++i){B factor;mpz_divexact(factor.v,c.denominator.v,mpq_denref(q[i].v));mpz_mul(c.c[i].v,factor.v,mpq_numref(q[i].v));mpz_gcd(common.v,common.v,c.c[i].v);}
    if(common!=num(1)){mpz_divexact(c.denominator.v,c.denominator.v,common.v);for(auto&x:c.c)mpz_divexact(x.v,x.v,common.v);}return c;
}
inline Curve simple(const B&a,const B&b,const B&c,const B&d){Curve out;out.c={a,b,c,d};return out;}
inline bool equal(const Curve&a,const Curve&b){if(a.denominator!=b.denominator)return false;for(std::size_t i=0;i<4;++i)if(a.c[i]!=b.c[i])return false;return true;}
inline B value(const Curve&c,const B&m,const B&r,const B&z){B out=c.c[2]*m+c.c[3];if(!zero(c.c[0]))out=out+c.c[0]*power(r,m);if(!zero(c.c[1]))out=out+c.c[1]*power(z,m);return out;}
inline Curve difference(const Curve&a,const Curve&b){Curve c;c.denominator=a.denominator*b.denominator;for(std::size_t i=0;i<4;++i)c.c[i]=a.c[i]*b.denominator-b.c[i]*a.denominator;return c;}
inline void invariant(const Curve&c,const B&r){if((r>num(1)&&!zero(c.c[2]))||(r==num(1)&&!zero(c.c[0])))throw std::logic_error("invalid monomial curve class");}
using Bound=std::optional<B>;
struct Piece{B lo;Bound hi;Curve c;};
inline void unique(std::vector<B>&v){std::sort(v.begin(),v.end(),[](const B&a,const B&b){return a<b;});v.erase(std::unique(v.begin(),v.end(),[](const B&a,const B&b){return a==b;}),v.end());}
inline std::vector<std::pair<B,B>> intervals(const Curve&c,const B&lo,const B&hi,const B&r,const B&z){
    invariant(c,r);if(lo>=hi)return {{lo,hi}};
    Curve d=simple(c.c[0]*(r-num(1)),c.c[1]*(z-num(1)),num(0),c.c[2]);
    B a=value(d,lo,r,z),b=value(d,hi-num(1),r,z);
    if(a==b||sign(a)*sign(b)>0)return {{lo,hi}};
    B left=lo,right=hi-num(1);
    const bool increasing=a<b;
    while(left<=right){
        B mid=(left+right)/num(2),v=value(d,mid,r,z);
        // A zero forward difference gives two tied endpoints, one per span.
        if(zero(v))return {{lo,mid},{mid+num(1),hi}};
        if(increasing?sign(v)>0:sign(v)<0)right=mid-num(1);
        else left=mid+num(1);
    }
    return {{lo,left},{left,hi}};
}
inline std::vector<B> crossings(const Curve&c,const B&lo,const Bound&hi,const B&r,const B&z){
    invariant(c,r);std::vector<B>out;bool any=false;for(const auto&x:c.c)any=any||!zero(x);if(!any)return out;
    if(!hi){if(!zero(c.c[1]))throw std::logic_error("infinite two-base curve");
        if(r>num(1)&&!zero(c.c[0])){B n=-c.c[3],d=c.c[0];if(sign(d)<0){n=-n;d=-d;}if(sign(n)>0){B k=ceil_log(r,ceildiv(n,d));out={maximum(lo,k),maximum(lo,k+num(1))};}}
        else if(r==num(1)&&!zero(c.c[2])){B n=-c.c[3],d=c.c[2];if(sign(d)<0){n=-n;d=-d;}B k=ceildiv(n,d);out={maximum(lo,k),maximum(lo,k+num(1))};}return out;
    }
    if(*hi<=lo)return out;
    for(const auto&range:intervals(c,lo,*hi-num(1),r,z)){
        B left=range.first,right=range.second,a=value(c,left,r,z),b=value(c,right,r,z);
        if(zero(a)){out.push_back(left);out.push_back(left+num(1));}if(zero(b)){out.push_back(right);out.push_back(right+num(1));}
        if(sign(a)*sign(b)>=0)continue;bool increasing=sign(a)<0;B l=left,u=right;
        while(l<u){B mid=(l+u)/num(2),v=value(c,mid,r,z);if(increasing?sign(v)>=0:sign(v)<=0)u=mid;else l=mid+num(1);}out.push_back(l);out.push_back(l+num(1));
    }
    out.erase(std::remove_if(out.begin(),out.end(),[&](const B&m){return m<lo||m>=*hi;}),out.end());unique(out);return out;
}
inline Bound first_root(const Curve&c,const B&lo,const Bound&hi,const B&r,const B&z){
    invariant(c,r);bool any=false;for(const auto&x:c.c)any=any||!zero(x);if(!any)return lo;
    if(!hi){if(!zero(c.c[1]))throw std::logic_error("infinite two-base reader");
        if(r>num(1)){if(zero(c.c[0]))return zero(c.c[3])?Bound(lo):Bound{};B n=-c.c[3],d=c.c[0];if(!zero(n%d)||sign(n/d)<=0)return {};B v=n/d,k=ceil_log(r,v);return k>=lo&&power(r,k)==v?Bound(k):Bound{};}
        if(zero(c.c[2]))return zero(c.c[3])?Bound(lo):Bound{};B n=-c.c[3],d=c.c[2];return zero(n%d)&&n/d>=lo?Bound(n/d):Bound{};
    }
    auto events=crossings(c,lo,hi,r,z);events.push_back(lo);unique(events);for(const auto&m:events)if(zero(value(c,m,r,z)))return m;return {};
}
inline const Curve*active(const std::vector<Piece>&pieces,const B&m){for(const auto&p:pieces)if(p.lo<=m&&(!p.hi||m<*p.hi))return &p.c;return nullptr;}
inline bool ordered_profile(const std::vector<Piece>& pieces){
    const Piece* previous=nullptr;
    for(const auto& piece:pieces){
        if((previous&&(!previous->hi||*previous->hi>piece.lo))||
           (piece.hi&&*piece.hi<=piece.lo))return false;
        previous=&piece;
    }
    return true;
}

inline const B* earlier_endpoint(const B* a,const B* b){
    return !a?b:!b||*a<=*b?a:b;
}

struct ProfileCursor{
    const std::vector<Piece>& pieces;
    std::size_t index=0;

    const Piece* current()const{return index<pieces.size()?&pieces[index]:nullptr;}
    void advance(const B& lo){
        const auto* piece=current();
        if(piece&&piece->hi&&*piece->hi==lo)++index;
    }
    const Curve* curve(const B& lo)const{
        const auto* piece=current();
        return piece&&piece->lo<=lo?&piece->c:nullptr;
    }
    const B* boundary(const Curve* curve)const{
        const auto* piece=current();
        if(!piece)return nullptr;
        if(!curve)return &piece->lo;
        return piece->hi?&*piece->hi:nullptr;
    }
};

inline void append_profile_piece(std::vector<Piece>& out,const B& lo,const B* hi,const Curve& curve){
    Bound end=hi?Bound(*hi):Bound{};
    if(!out.empty()&&out.back().hi&&*out.back().hi==lo&&equal(out.back().c,curve))
        out.back().hi=std::move(end);
    else out.push_back({lo,std::move(end),curve});
}

inline void merge_profile_span(std::vector<Piece>& out,const B& lo,const B* hi,
                               const Curve* a,const Curve* b,const B& r,const B& z){
    if(!a||!b){
        if(a||b)append_profile_piece(out,lo,hi,*(a?a:b));
        return;
    }
    auto events=crossings(difference(*a,*b),lo,hi?Bound(*hi):Bound{},r,z);
    events.push_back(lo);
    unique(events);
    for(std::size_t i=0;i<events.size();++i){
        const auto& at=events[i];
        const B* end=i+1<events.size()?&events[i+1]:hi;
        const auto& best=value(*a,at,r,z)*b->denominator<=value(*b,at,r,z)*a->denominator?*a:*b;
        append_profile_piece(out,at,end,best);
    }
}

inline std::vector<Piece> merge_profiles(const std::vector<Piece>& left,const std::vector<Piece>& right,
                                         const B& r,const B& z){
    std::vector<Piece> out;
    if(ordered_profile(left)&&ordered_profile(right)){
        ProfileCursor a{left},b{right};
        auto lo=earlier_endpoint(a.boundary(nullptr),b.boundary(nullptr));
        while(lo){
            a.advance(*lo);
            b.advance(*lo);
            const auto* lhs=a.curve(*lo);
            const auto* rhs=b.curve(*lo);
            const auto* hi=earlier_endpoint(a.boundary(lhs),b.boundary(rhs));
            merge_profile_span(out,*lo,hi,lhs,rhs,r,z);
            lo=hi;
        }
        return out;
    }

    std::vector<B> coarse;
    for(const auto* pieces:{&left,&right})for(const auto& piece:*pieces){
        coarse.push_back(piece.lo);
        if(piece.hi)coarse.push_back(*piece.hi);
    }
    unique(coarse);
    for(std::size_t i=0;i<coarse.size();++i){
        const auto& lo=coarse[i];
        const auto* hi=i+1<coarse.size()?&coarse[i+1]:nullptr;
        merge_profile_span(out,lo,hi,active(left,lo),active(right,lo),r,z);
    }
    return out;
}
inline std::vector<Piece> envelope(const std::vector<std::vector<Piece>>&candidates,const B&start,const B&r,const B&z){
    std::vector<std::vector<Piece>>profiles;profiles.reserve(candidates.size());for(const auto&ps:candidates){std::vector<Piece> clipped;for(const auto&p:ps)if(!p.hi||*p.hi>start)clipped.push_back({maximum(start,p.lo),p.hi,p.c});profiles.push_back(std::move(clipped));}
    while(profiles.size()>1){std::vector<std::vector<Piece>>next;next.reserve((profiles.size()+1)/2);for(std::size_t i=0;i<profiles.size();i+=2)next.push_back(i+1<profiles.size()?merge_profiles(profiles[i],profiles[i+1],r,z):std::move(profiles[i]));profiles=std::move(next);}if(profiles.empty())throw std::logic_error("missing monomial seed");return std::move(profiles[0]);
}

struct Model{
    std::size_t p,q,g,pp,qq,inv;B a,b,A,Bcost,R,Z;bool outer;
    Model(std::size_t p_,std::size_t q_,const B&a_,const B&b_,const B&A_,const B&B_):p(p_),q(q_),g(std::gcd(p,q)),a(a_),b(b_),A(A_),Bcost(B_){
        bool prefer;if(a==num(1)&&b==num(1))prefer=A*size(q)<=Bcost*size(p);else if(a==num(1))prefer=true;else if(b==num(1))prefer=false;else{B r=power(a,q/g),z=power(b,p/g);prefer=r<z||(r==z&&A*(b-num(1))<=Bcost*(a-num(1)));}
        if(!prefer){std::swap(p,q);std::swap(a,b);std::swap(A,Bcost);}pp=p/g;qq=q/g;B inverse;
        if(pp>1){B x=size(qq),m=size(pp);if(!mpz_invert(inverse.v,x.v,m.v))throw std::logic_error("coprime delay inverse missing");inv=index(inverse);}else inv=0;
        outer=(a-num(1))*Bcost<=(b-num(1))*A;R=power(a,qq);Z=power(b,pp);
    }
    B threshold(const B&x)const{
        if(!outer||R==Z)return num(0);B cn=(b-num(1))*x+Bcost,num_,den;
        if(a==num(1)){num_=size(qq)*A*(b-num(1));den=cn*(Z-num(1));}
        else{B dn=(b-num(1))*A-(a-num(1))*Bcost;num_=dn*(R-num(1));den=(a-num(1))*cn*(Z-R);}
        return zero(den)?num(-1):ceil_log(b,ceildiv(num_,den));
    }
    Bound cost(const B&n,const B&x,const B*cached=nullptr,PowerCache* pa=nullptr,PowerCache* pb=nullptr)const{
        if(sign(n)<0||!zero(n%size(g)))return {};B j=(n/size(g)*size(inv))%size(pp),maximum_j=n/size(q);if(j>maximum_j)return {};
        if(outer&&R<Z){B h=cached?*cached:threshold(x);
            if(sign(h)<0){j=j+(maximum_j-j)/size(pp)*size(pp);}
            else{B maximum_grid=j+(maximum_j-j)/size(pp)*size(pp);j=minimum(j+maximum(num(0),ceildiv(h-j,size(pp)))*size(pp),maximum_grid);}}
        B i=(n-j*size(q))/size(p);
        return outer?affine(a,A,affine(b,Bcost,x,j,pb),i,pa):affine(b,Bcost,affine(a,A,x,i,pa),j,pb);
    }
};

struct Cumulant{
    Model model;V prefix;std::size_t H,period;std::vector<std::pair<B,B>>seeds;V thresholds;std::vector<std::vector<Piece>>profiles;
    Cumulant(Model m,V pre):model(std::move(m)),prefix(std::move(pre)),H(prefix.size()-1),period(model.p*model.q/model.g){
        for(int branch=0;branch<2;++branch){auto delay=branch?model.q:model.p;const B&gain=branch?model.b:model.a;const B&cost=branch?model.Bcost:model.A;
            for(std::size_t j=0;j<delay;++j){B s=size(H)+num(1)-size(delay)+size(j),old=sign(s)>=0?prefix[index(s)]:num(0);B x=cost+gain*old;thresholds.push_back(model.threshold(x));seeds.emplace_back(s+size(delay),std::move(x));}}
    }
    B at(const B&t,PowerCache* pa=nullptr,PowerCache* pb=nullptr)const{
        if(t<=size(H))return sign(t)<0?num(0):prefix[index(t)];if(zero(model.A)||zero(model.Bcost))return num(0);
        if(!profiles.empty()){
            auto r=index(t%size(period));
            if(!profiles[r].empty()){
                B m=t/size(period);const Curve*c=active(profiles[r],m);
                if(!c)throw std::logic_error("missing cumulative phase");
                B n=value(*c,m,model.R,model.Z);
                if(!zero(n%c->denominator))throw std::logic_error("nonintegral cumulative reader");
                return n/c->denominator;
            }
        }
        Bound best;for(std::size_t i=0;i<seeds.size();++i){const auto&s=seeds[i];auto v=model.cost(t-s.first,s.second,&thresholds[i],pa,pb);if(v&&(!best||*v<*best))best=*v;}if(!best)throw std::logic_error("missing causal seed");return *best;
    }
    const std::vector<Piece>& compile(std::size_t phase){
        if(profiles.empty())profiles.resize(period);
        auto& profile=profiles[phase];
        if(!profile.empty())return profile;
        const auto&m=model;const B&a=m.a,&b=m.b,&A=m.A,&Bcost=m.Bcost,&R=m.R,&Z=m.Z;
        B start=maximum(num(0),ceildiv(size(H)+num(1)-size(phase),size(period)));
        if(zero(A)||zero(Bcost)){
            profile={{start,{},Curve{}}};
            return profile;
        }
        std::vector<std::vector<Piece>> candidates;
        for(std::size_t seed_index=0;seed_index<seeds.size();++seed_index){const auto&seed=seeds[seed_index];B n0=size(phase)-seed.first,x=seed.second;if(!zero(n0%size(m.g)))continue;B jr=n0/size(m.g)*size(m.inv)%size(m.pp),i0=(n0-jr*size(m.q))/size(m.p),c=i0/size(m.qq),ir=i0-c*size(m.qq),available=maximum(num(0),-c);
            if(a==num(1)&&b==num(1)){candidates.push_back({{available,{},simple(num(0),num(0),size(m.qq)*A,x+jr*Bcost+i0*A)}});continue;}
            if(!m.outer||R==Z){Q C,D;
                if(m.outer){C=pf(a,i0)*(Q(affine(b,Bcost,x,jr))+Q(A,a-num(1)));D=Q(-A,a-num(1));}
                else{const B bj=power(b,jr);C=Q(bj)*pf(a,i0)*(Q(x)+Q(A,a-num(1)));D=Q(Bcost*(bj-num(1)),b-num(1))-Q(bj*A,a-num(1));}
                candidates.push_back({{available,{},curve({C,Q(),Q(),D})}});continue;}
            const B&h=thresholds[seed_index];B kcap=maximum(num(0),ceildiv(h-jr,size(m.pp))),jcap=jr+size(m.pp)*kcap,sw=kcap-c;std::vector<Piece>parts;
            if(available<sw){B jbase=jr+size(m.pp)*c;Q C,D;
                if(a==num(1)){C=pf(b,jbase)*(Q(x)+Q(Bcost,b-num(1)));D=Q(ir*A)-Q(Bcost,b-num(1));}
                else{const B ai=power(a,ir);C=Q(ai)*pf(b,jbase)*(Q(x)+Q(Bcost,b-num(1)));D=Q(ai)*(Q(A,a-num(1))-Q(Bcost,b-num(1)))-Q(A,a-num(1));}
                parts.push_back({available,sw,curve({Q(),C,Q(),D})});}
            B lo=maximum(available,sw),ibase=i0-size(m.qq)*kcap,gx=affine(b,Bcost,x,jcap);Curve tail;
            if(a==num(1))tail=simple(num(0),num(0),size(m.qq)*A,gx+ibase*A);else tail=curve({pf(a,ibase)*(Q(gx)+Q(A,a-num(1))),Q(),Q(),Q(-A,a-num(1))});
            parts.push_back({lo,{},tail});candidates.push_back(std::move(parts));
        }
        profile=envelope(candidates,start,R,Z);
        return profile;
    }
};
} // namespace mono_detail

class MonomialDescriptor{
    using B=d0::Z;using V=d0::Vector;using M=mono_detail::M;using Table=mono_detail::SparseTable;
    std::vector<pid_row>rows_;std::size_t pc_,p_,q_,H_,start_,positive_window_;B a_,b_,positive_mask_;Table P_,Bmat_,W_;
    static bool modest(const V& values){return std::none_of(values.begin(),values.end(),[](const B& v){return mpz_sizeinbase(v.v,2)>4096;});}
    mono_detail::Cumulant query(const V&initial,V&constant)const{
        using namespace mono_detail;
        V x=initial,prefix;prefix.reserve(H_+1);prefix.emplace_back();
        for(std::size_t pc=0;pc<pc_;++pc)literal_row(rows_[pc],x);
        auto px=mv(P_,x);
        Model m(p_,q_,a_,b_,px[rows_[pc_].variable[0][0]],px[rows_[pc_].variable[0][1]]);
        for(std::size_t j=0;j<H_;++j){
            B flow;literal_row(rows_[pc_],x,&flow);
            for(std::size_t pc=pc_+1;pc<rows_.size();++pc)literal_row(rows_[pc],x);
            for(std::size_t pc=0;pc<pc_;++pc)literal_row(rows_[pc],x);
            mpz_add(flow.v,flow.v,prefix.back().v);prefix.push_back(std::move(flow));
        }
        constant=pc_?mv(Bmat_,px):std::move(px);
        return Cumulant(std::move(m),std::move(prefix));
    }
public:
    std::size_t horizon()const{return H_;}
    const Table& projector()const{return P_;}
    const Table& reader_weights()const{return W_;}
    const Table& post_matrix()const{return Bmat_;}
    MonomialDescriptor(const std::vector<pid_row>&program,std::size_t width,std::size_t pc,std::size_t p,std::size_t q,const B&a,const B&b):rows_(program),pc_(pc),p_(p),q_(q),H_(0),a_(a),b_(b){
        using namespace mono_detail;if(!p||!q||sign(a)<1||sign(b)<1||p>std::numeric_limits<std::size_t>::max()/q)throw std::invalid_argument("invalid monomial delays/gains");
        const auto post=rows_.cbegin()+static_cast<std::ptrdiff_t>(pc+1);
        std::vector<pid_row>ordinary(post,rows_.cend());ordinary.insert(ordinary.end(),rows_.cbegin(),post-1);
        M S=matrix(ordinary.begin(),ordinary.end(),width),projector=eye(width);bool fixed=false;
        for(std::size_t h=0;h<=width;++h){auto next=mm(S,projector);if(equal(next,projector)){H_=h;fixed=true;break;}projector=std::move(next);}if(!fixed)throw std::invalid_argument("ordinary background is not eventually fixed");
        V impulse(width);const auto&delta=rows_[pc];for(unsigned j=0;j<delta.size[0];++j)impulse[delta.variable[0][j]]=impulse[delta.variable[0][j]]-num(1);for(unsigned j=0;j<delta.size[2];++j)impulse[delta.variable[2][j]]=impulse[delta.variable[2][j]]+num(1);
        V u=mv(S,impulse),Pu=mv(projector,u);M weights(H_+1,V(width));weights[0]=Pu;
        for(std::size_t j=0;j<H_;++j){
            for(std::size_t k=0;k<width;++k){
                mpz_sub(weights[j+1][k].v,Pu[k].v,u[k].v);
                mpz_sub(weights[j][k].v,weights[j][k].v,weights[j+1][k].v);
            }
            if(j+1<H_)u=mv(S,u);
        }
        auto post_matrix=matrix(post,rows_.cend(),width);
        if(pc){auto impulse_after=mv(post_matrix,impulse);for(auto&w:weights)w=mv(post_matrix,w);
            for(std::size_t k=0;k<width;++k)mpz_sub(weights[0][k].v,weights[0][k].v,impulse_after[k].v);
            weights.insert(weights.begin(),std::move(impulse_after));}
        start_=H_+weights.size();P_=Table(std::move(projector));Bmat_=Table(std::move(post_matrix));W_=Table(std::move(weights));
        std::vector<bool>bits(width);std::size_t rounds=0;for(;;){auto following=bits;for(const auto&r:rows_){bool positive;if(r.size[0]==2){for(unsigned j=0;j<2;++j)following[r.variable[0][j]]=false;positive=true;}else{positive=following[r.variable[0][0]];following[r.variable[0][0]]=false;}if(positive)for(unsigned j=0;j<r.size[2];++j)following[r.variable[2][j]]=true;}if(following==bits)break;bits=std::move(following);++rounds;}
        for(std::size_t j=0;j<width;++j)if(bits[j])mpz_setbit(positive_mask_.v,static_cast<mp_bitcnt_t>(j));positive_window_=std::max({p_,q_,rounds});
    }
    V apply(const V&initial,const B&steps)const{
        using namespace mono_detail;
        d0::numeric_limit::check_state(initial);
        const auto period=p_*q_/std::gcd(p_,q_);
        const auto direct=period>=4?std::min(std::min(period,std::size_t(11))*96,65536/rows_.size()):0;
        if(steps<size(start_)||(mpz_cmp_ui(steps.v,static_cast<unsigned long>(direct))<=0&&modest(initial))){
            V x=initial;
            const auto count=index(steps);
            for(std::size_t j=0;j<count;++j){
                x=literal(rows_,std::move(x));
                d0::numeric_limit::check_state(x);
            }
            return x;
        }
        V out;auto cumulative=query(initial,out);
        const auto delay=std::max(p_,q_);
        const bool share=cumulative.seeds.size()>=12&&delay<=std::numeric_limits<std::size_t>::max()/128&&
            steps>=size(128*delay);
        PowerCache powers_a(cumulative.model.a),powers_b(cumulative.model.b);
        for(std::size_t j=0;j<W_.rows.size();++j){const auto& row=W_.rows[j];if(row.empty())continue;
            B q=cumulative.at(steps-size(j),share?&powers_a:nullptr,share?&powers_b:nullptr);
            if(!zero(q))for(const auto&term:row)add_product(out[term.first],term.second,q);}
        for(const auto&x:out)if(sign(x)<0)throw std::logic_error("negative original monomial reader");
        // Signed lag terms can cancel. Check the reconstructed state at its boundary.
        d0::numeric_limit::check_state(out);
        return out;
    }
    std::optional<d0::BoundedZero> bounded_zero(const V& initial,mpz_srcptr horizon,
                                               std::size_t variable)const{
        using namespace mono_detail;
        if(!mpz_tstbit(positive_mask_.v,static_cast<mp_bitcnt_t>(variable)))return std::nullopt;
        const auto budget=std::min<std::size_t>(128,4096/rows_.size());
        const auto warm=std::max(start_,positive_window_);
        if(warm>budget||mpz_cmp_ui(horizon,static_cast<unsigned long>(warm))<0||!modest(initial))
            return std::nullopt;
        // An uninterrupted positive prefix certifies the observer's support
        // through all later passes. Leave interrupted flows to the next solver.
        V state=initial;
        B flow;
        for(unsigned long elapsed=1;elapsed<=warm;++elapsed){
            state=literal(rows_,std::move(state),&flow);
            if(zero(state[variable]))return d0::BoundedZero{d0::BoundedStatus::found,B(elapsed)};
            if(zero(flow))return std::nullopt;
            // Real input limits have already been checked. Cap only the work
            // of this date probe, including growth in unrelated coordinates.
            if(elapsed%16==0&&!modest(state))return std::nullopt;
        }
        B steps;
        mpz_set(steps.v,horizon);
        return d0::BoundedZero{d0::BoundedStatus::never,std::move(steps)};
    }
    bool first_zero(const V&initial,std::size_t variable,B&answer)const{
        d0::numeric_limit::check_state(initial);
        // A date does not publish any of the prefix states or signed curves.
        d0::numeric_limit::Scope comparisons(0);
        using namespace mono_detail;V x=initial;const bool positive_reader=mpz_tstbit(positive_mask_.v,static_cast<mp_bitcnt_t>(variable))!=0;std::size_t streak=0;
        for(std::size_t t=0;t<start_;++t){if(zero(x[variable])){answer=size(t);return true;}if(positive_reader){B flow;x=literal(rows_,std::move(x),&flow);streak=zero(flow)?0:streak+1;}else x=literal(rows_,std::move(x));}
        if(zero(x[variable])){answer=size(start_);return true;}if(positive_reader&&streak>=positive_window_)return false;
        std::vector<std::pair<std::size_t,const B*>> readers;
        for(std::size_t j=0;j<W_.rows.size();++j)for(const auto& term:W_.rows[j])
            if(term.first==variable)readers.emplace_back(j,&term.second);
        if(readers.empty())return false;
        // A small exact prefix avoids building every residue envelope for an
        // early zero. Limit both replay work and observer magnitude.
        const auto period=p_*q_/std::gcd(p_,q_);
        const auto probe=period>=4?std::min(std::min(period,std::size_t(64))*64,262144/rows_.size()):0;
        auto elapsed=start_;
        for(std::size_t j=0;j<probe;++j){
            if(j%32==0&&!modest(x))break;
            B flow;x=literal(rows_,std::move(x),positive_reader?&flow:nullptr);++elapsed;
            if(zero(x[variable])){answer=size(elapsed);return true;}
            if(positive_reader){streak=zero(flow)?0:streak+1;if(streak>=positive_window_)return false;}
        }
        V constant;auto cumulative=query(initial,constant);const auto&m=cumulative.model;Bound best;
        const auto cycle_size=size(period);
        std::array<std::optional<std::array<Q,2>>,2> adjacent_powers;
        struct Shift { std::size_t phase; B offset; const std::array<Q,2>* factors; };
        // Visit residues by their earliest eligible date, a lower bound on every root in that residue.
        B first=size(elapsed)+num(1),start=first/cycle_size;
        auto phase=index(first%cycle_size);
        for(std::size_t examined=0;examined<period;++examined){
            if(best&&first>=*best)break;
            const B phase_value=size(phase);
            std::vector<B>events{start};
            std::vector<Shift> shifts;
            shifts.reserve(readers.size());
            for(const auto& reader:readers){
                const auto lag=reader.first%period;
                const auto residue=phase>=lag?phase-lag:period-(lag-phase);
                const auto offset=reader.first/period+(lag>phase);
                B off=size(offset);
                const std::array<Q,2>* factors=nullptr;
                if(offset<adjacent_powers.size()){
                    auto& cached=adjacent_powers[offset];
                    if(!cached)cached.emplace(std::array<Q,2>{pf(m.R,-off),pf(m.Z,-off)});
                    factors=&*cached;
                }
                for(const auto& piece:cumulative.compile(residue)){
                    if(piece.lo+off>=start)events.push_back(piece.lo+off);
                    if(piece.hi&&*piece.hi+off>=start)events.push_back(*piece.hi+off);
                }
                shifts.push_back({residue,std::move(off),factors});
            }
            unique(events);for(std::size_t z=0;z<events.size();++z){B lo=events[z];if(best&&phase_value+cycle_size*lo>=*best)break;Bound hi=z+1<events.size()?Bound(events[z+1]):Bound{};std::array<Q,4>coeff;coeff[3]=Q(constant[variable]);
                for(std::size_t j=0;j<shifts.size();++j){
                    const B& weight=*readers[j].second;
                    const auto& shift=shifts[j];
                    const B& off=shift.offset;
                    const Curve* c=active(cumulative.profiles[shift.phase],lo-off);
                    if(!c)throw std::logic_error("missing shifted monomial reader");
                    if(!zero(c->c[0])){
                        const Q scaled=shift.factors?Q(c->c[0],c->denominator)*(*shift.factors)[0]:
                            Q(c->c[0],c->denominator)*pf(m.R,-off);
                        coeff[0]=coeff[0]+Q(weight)*scaled;
                    }
                    if(!zero(c->c[1])){
                        const Q scaled=shift.factors?Q(c->c[1],c->denominator)*(*shift.factors)[1]:
                            Q(c->c[1],c->denominator)*pf(m.Z,-off);
                        coeff[1]=coeff[1]+Q(weight)*scaled;
                    }
                    if(!zero(c->c[2]))coeff[2]=coeff[2]+Q(weight)*Q(c->c[2],c->denominator);
                    const B shift_constant=c->c[3]-c->c[2]*off;
                    if(!zero(shift_constant))coeff[3]=coeff[3]+Q(weight)*Q(shift_constant,c->denominator);
                }
                auto root=first_root(curve(coeff),lo,hi,m.R,m.Z);if(root){B t=phase_value+cycle_size*(*root);if(!best||t<*best)best=t;}
            }
            mpz_add_ui(first.v,first.v,1);
            if(++phase==period){phase=0;mpz_add_ui(start.v,start.v,1);}
        }if(best){answer=*best;return true;}return false;
    }
};
} // namespace pid_finite_returns
#endif
