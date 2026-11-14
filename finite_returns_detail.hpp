#ifndef PID_FINITE_RETURNS_DETAIL_HPP
#define PID_FINITE_RETURNS_DETAIL_HPP
namespace pid_finite_returns { namespace detail {
using mono_detail::B;using mono_detail::V;using mono_detail::num;
using mono_detail::size;using mono_detail::index;using mono_detail::zero;
using mono_detail::sign;using mono_detail::minimum;using mono_detail::maximum;
using mono_detail::operator+;using mono_detail::operator-;using mono_detail::operator*;
using mono_detail::operator/;using mono_detail::operator%;using mono_detail::operator==;
using mono_detail::operator!=;using mono_detail::operator<;using mono_detail::operator>;
using mono_detail::operator<=;using mono_detail::operator>=;
using Mat=d0::Matrix;
inline Mat eye(std::size_t n){if(n&&n>std::numeric_limits<std::size_t>::max()/n)throw std::length_error("return matrix extent exceeds address space");Mat a;a.n=n;a.a.resize(n*n);for(std::size_t i=0;i<n;++i)mpz_set_ui(a.a[i*n+i].v,1);return a;}
inline bool equal(const Mat&a,const Mat&b){if(a.n!=b.n)return false;for(std::size_t i=0;i<a.a.size();++i)if(a.a[i]!=b.a[i])return false;return true;}
inline bool empty(const Mat&a){for(const auto&v:a.a)if(!zero(v))return false;return true;}
inline Mat mm(const Mat&a,const Mat&b,const B* cap=nullptr){
    if(a.n!=b.n)throw std::invalid_argument("return matrix dimensions");
    Mat out;out.n=a.n;out.a.resize(a.a.size());auto n=a.n;
    for(std::size_t i=0;i<n;++i)for(std::size_t k=0;k<n;++k)if(!zero(a.a[i*n+k]))
        for(std::size_t j=0;j<n;++j)if(!zero(b.a[k*n+j])){auto&v=out.a[i*n+j];
            if(cap&&v>=*cap)continue;mpz_addmul(v.v,a.a[i*n+k].v,b.a[k*n+j].v);if(cap&&v>*cap)v=*cap;}
    return out;
}
inline V mv(const Mat&a,const V&x,const B*cap=nullptr){
    if(a.n!=x.size())throw std::invalid_argument("return vector dimensions");V y(a.n);
    for(std::size_t i=0;i<a.n;++i)for(std::size_t j=0;j<a.n;++j)
        if(!zero(a.a[i*a.n+j])&&!zero(x[j])){auto&v=y[i];if(cap&&v>=*cap)break;mpz_addmul(v.v,a.a[i*a.n+j].v,x[j].v);if(cap&&v>*cap)v=*cap;}
    return y;
}
inline Mat subtract(const Mat&a,const Mat&b){Mat c;c.n=a.n;c.a.resize(a.a.size());for(std::size_t i=0;i<c.a.size();++i)c.a[i]=a.a[i]-b.a[i];return c;}
inline std::string key(mpz_srcptr v){std::string out((mpz_sizeinbase(v,2)+7)/8,'\0');std::size_t n=0;if(mpz_sgn(v))mpz_export(&out[0],&n,-1,1,0,0,v);out.resize(n);return out;}
inline B unkey(const std::string&key0){B out;if(!key0.empty())mpz_import(out.v,key0.size(),-1,1,0,0,key0.data());return out;}
inline B mask(const V&x,std::size_t width){B out;for(std::size_t i=0;i<width;++i)if(!zero(x[i]))mpz_setbit(out.v,static_cast<mp_bitcnt_t>(i));return out;}
inline bool bit(const B&x,std::size_t i){return mpz_tstbit(x.v,static_cast<mp_bitcnt_t>(i))!=0;}
inline void set(B&x,std::size_t i){mpz_setbit(x.v,static_cast<mp_bitcnt_t>(i));}
inline void clear(B&x,std::size_t i){mpz_clrbit(x.v,static_cast<mp_bitcnt_t>(i));}
inline bool any(const V&x){for(const auto&v:x)if(!zero(v))return true;return false;}
inline V add(const V&a,const V&b,const B*cap=nullptr){V out=a;for(std::size_t i=0;i<a.size();++i){out[i]=out[i]+b[i];if(cap&&out[i]>*cap)out[i]=*cap;}return out;}
inline bool crosses(const V&fuel,const V&debit){for(std::size_t i=0;i<fuel.size();++i)if(!zero(fuel[i])&&debit[i]>=fuel[i])return true;return false;}
inline void clip(V&x,const B&cap){for(auto&v:x)if(v>cap)v=cap;}
struct Literal {V values,flows,gaps;};
inline Literal literal(const Rows&rows,V input,bool collect=false){
    Literal out;out.values=std::move(input);for(const auto&r:rows){
        B* flow=nullptr;
        if(collect&&r.size[0]==2){
            out.gaps.push_back(out.values[r.variable[0][0]]-out.values[r.variable[0][1]]);
            flow=&out.flows.emplace_back();
        }
        mono_detail::literal_row(r,out.values,flow);
    }return out;
}
inline Mat matrix(const Rows&rows,std::size_t n,int chosen=-1){
    Mat out=eye(n);for(const auto&r:rows){if(r.size[1])throw std::invalid_argument("return matrix guarded row");
        if(r.size[0]==2&&chosen<0)continue;auto s=r.variable[0][r.size[0]==1?0:chosen];
        V amount(out.a.begin()+s*n,out.a.begin()+(s+1)*n);
        for(unsigned k=0;k<r.size[0];++k)for(std::size_t j=0;j<n;++j){auto&v=out.a[r.variable[0][k]*n+j];v=v-amount[j];}
        for(unsigned k=0;k<r.size[2];++k)for(std::size_t j=0;j<n;++j){auto&v=out.a[r.variable[2][k]*n+j];v=v+amount[j];}
    }return out;
}
inline std::optional<std::pair<std::size_t,Mat>> fixed(const Mat&a){Mat p=eye(a.n);for(std::size_t h=0;h<=a.n;++h){auto q=mm(a,p);if(equal(q,p))return std::make_pair(h,std::move(p));p=std::move(q);}return {};}
inline std::optional<std::vector<std::size_t>> dag(const Rows&rows){
    std::map<std::size_t,std::set<std::size_t>>edges;for(const auto&r:rows)if(r.size[0]==1){auto&e=edges[r.variable[0][0]];for(unsigned k=0;k<r.size[2];++k)e.insert(r.variable[2][k]);}
    std::map<std::size_t,std::size_t> degree;for(const auto&e:edges)degree.emplace(e.first,0);
    for(const auto&e:edges)for(auto v:e.second)if(degree.count(v))++degree[v];
    std::vector<std::size_t>queue;for(const auto&d:degree)if(!d.second)queue.push_back(d.first);
    for(std::size_t i=0;i<queue.size();++i)for(auto v:edges[queue[i]])if(degree.count(v)&&!--degree[v])queue.push_back(v);
    if(queue.size()!=degree.size())return {};return queue;
}
inline std::optional<B> quadratic(const B&value,const B&first,const B&second,const B&upper){
    B a=second,b=num(2)*first-second,c=num(2)*value;
    if(zero(a)){if(zero(b))return zero(c)?std::optional<B>(num(1)):std::nullopt;B neg=-c;
        if(mpz_divisible_p(neg.v,b.v)){B q=neg/b;if(q>=num(1)&&q<=upper)return q;}return {};}
    B disc=b*b-num(4)*a*c;if(sign(disc)<0||!mpz_perfect_square_p(disc.v))return {};B root;mpz_sqrt(root.v,disc.v);
    std::optional<B> answer;B denominator=num(2)*a;for(const B&v:V{-b-root,-b+root})if(mpz_divisible_p(v.v,denominator.v)){B q=v/denominator;if(q>=num(1)&&q<=upper&&(!answer||q<*answer))answer=q;}return answer;
}
inline V power_apply(Mat a,V x,B count,const B*cap=nullptr){if(cap)clip(x,*cap);while(!zero(count)){if(mpz_odd_p(count.v))x=mv(a,x,cap);mpz_fdiv_q_2exp(count.v,count.v,1);if(!zero(count))a=mm(a,a,cap);}return x;}
inline Kernel intern(const std::shared_ptr<const Ops>&ops,Mat a){if(ops&&ops->intern)return ops->intern(std::move(a));Kernel k;k.matrix=std::make_shared<const Mat>(std::move(a));return k;}
inline V apply(const std::shared_ptr<const Ops>&ops,const Kernel&k,const V&x,const B&count){if(ops&&ops->apply)return ops->apply(k,x,count.v);return power_apply(*k.matrix,x,count);}
} }
#endif
