#ifndef PID_POSITIVE_FIR_HPP
#define PID_POSITIVE_FIR_HPP
#include "d0.hpp"
#include <algorithm>
#include <optional>
#include <utility>

namespace pid_positive_fir {
using Z=d0::Z;using V=d0::Vector;
using Row=std::vector<std::pair<std::size_t,Z>>;
using Rows=std::vector<Row>;
inline bool zero(const Z&x){return mpz_sgn(x.v)==0;}
inline void clip(Z&x,const Z&cap){if(mpz_cmp(x.v,cap.v)>0)mpz_set(x.v,cap.v);}
inline Z scalar(const V&a,const V&b,const Z&cap){Z out;for(std::size_t i=0;i<a.size();++i)if(!zero(a[i])&&!zero(b[i])){mpz_addmul(out.v,a[i].v,b[i].v);if(mpz_cmp(out.v,cap.v)>=0){out=cap;break;}}return out;}
inline Z scalar(const Row&a,const V&b,const Z&cap){Z out;for(const auto&c:a){mpz_addmul(out.v,c.second.v,b[c.first].v);if(mpz_cmp(out.v,cap.v)>=0){out=cap;break;}}return out;}

struct Polynomials {
    std::size_t h;Z cap;Row reduction;V one,empty,x;
    Polynomials(const V&alpha,const Z&bound):h(alpha.size()),cap(bound),one(h),empty(h),x(h){mpz_set_ui(one[0].v,1);if(h==1){x[0]=alpha[0];clip(x[0],cap);}else mpz_set_ui(x[1].v,1);for(std::size_t i=0;i<h;++i)if(!zero(alpha[h-1-i])){auto c=alpha[h-1-i];clip(c,cap);reduction.emplace_back(i,std::move(c));}}
    V plus(const V&a,const V&b)const{V out(h);for(std::size_t i=0;i<h;++i){mpz_add(out[i].v,a[i].v,b[i].v);clip(out[i],cap);}return out;}
    V mul(const V&a,const V&b)const{V out(2*h-1);for(std::size_t i=0;i<h;++i)if(!zero(a[i]))for(std::size_t j=0;j<h;++j)if(!zero(b[j])){mpz_addmul(out[i+j].v,a[i].v,b[j].v);clip(out[i+j],cap);}
        for(std::size_t i=2*h-1;i-->h;)if(!zero(out[i]))for(const auto&c:reduction){auto&dest=out[i-h+c.first];mpz_addmul(dest.v,out[i].v,c.second.v);clip(dest,cap);}out.resize(h);return out;}
    std::pair<V,V>pair(mpz_srcptr count)const{V p=one,s=empty,q=x,t=one;auto bits=mpz_sgn(count)?mpz_sizeinbase(count,2):0;for(std::size_t bit=0;bit<bits;++bit){if(mpz_tstbit(count,static_cast<mp_bitcnt_t>(bit))){auto ns=plus(s,mul(p,t));p=mul(p,q);s=std::move(ns);}if(bit+1<bits){auto nt=plus(t,mul(q,t));q=mul(q,q);t=std::move(nt);}}return {std::move(p),std::move(s)};}
};

class Clock {
public:
    std::vector<std::size_t>indices;Rows rows;Row observer;V alpha;std::size_t offset=0;
    /* lifted=[A,0;b,I].  Only count=1 is admitted by the caller.  A failed
       nonnegative rank-one/DAG certificate leaves the generic block in use. */
    static std::optional<Clock>recognize(const d0::Matrix&lifted,std::size_t state_size,std::size_t flow,std::size_t min_order=4){
        if(lifted.n!=state_size+1||flow>=state_size)return {};auto n=lifted.n;std::vector<bool>needed(state_size);std::vector<std::size_t>todo;
        for(std::size_t j=0;j<state_size;++j){const auto&c=lifted.a[state_size*n+j];if(mpz_sgn(c.v)<0)return {};if(!zero(c)){needed[j]=true;todo.push_back(j);}}for(std::size_t p=0;p<todo.size();++p)for(std::size_t j=0;j<state_size;++j)if(!zero(lifted.a[todo[p]*n+j])&&!needed[j]){needed[j]=true;todo.push_back(j);}if(!needed[flow])return {};
        Clock out;std::vector<std::size_t>inverse(state_size);for(std::size_t i=0;i<state_size;++i)if(needed[i]){inverse[i]=out.indices.size();out.indices.push_back(i);}auto k=out.indices.size();out.rows.resize(k);
        for(std::size_t i=0;i<k;++i)for(std::size_t j=0;j<k;++j){const auto&c=lifted.a[out.indices[i]*n+out.indices[j]];if(mpz_sgn(c.v)<0)return {};if(!zero(c))out.rows[i].emplace_back(j,c);}const auto&l=out.rows[inverse[flow]];if(l.empty())return {};
        V v(k);Rows q(k);for(std::size_t i=0;i<k;++i){bool first=true;for(const auto&c:l){Z ratio;mpz_fdiv_q(ratio.v,lifted.a[out.indices[i]*n+out.indices[c.first]].v,c.second.v);if(first||mpz_cmp(ratio.v,v[i].v)<0){v[i]=std::move(ratio);first=false;}}
            for(const auto&c:out.rows[i]){auto at=std::lower_bound(l.begin(),l.end(),c.first,[](const auto&a,std::size_t b){return a.first<b;});Z value=c.second;if(at!=l.end()&&at->first==c.first)mpz_submul(value.v,v[i].v,at->second.v);if(mpz_sgn(value.v)<0)return {};if(!zero(value))q[i].emplace_back(c.first,std::move(value));}}
        std::vector<std::size_t>degree(k),queue;std::vector<std::vector<std::size_t>>users(k);for(std::size_t i=0;i<k;++i){degree[i]=q[i].size();for(const auto&c:q[i])users[c.first].push_back(i);if(!degree[i])queue.push_back(i);}for(std::size_t p=0;p<queue.size();++p)for(auto i:users[queue[p]])if(!--degree[i])queue.push_back(i);if(queue.size()!=k)return {};
        V r(k);for(const auto&c:l)r[c.first]=c.second;out.alpha.resize(k);for(std::size_t age=0;age<k;++age){for(std::size_t i=0;i<k;++i)mpz_addmul(out.alpha[age].v,r[i].v,v[i].v);V following(k);for(std::size_t i=0;i<k;++i)if(!zero(r[i]))for(const auto&c:q[i])mpz_addmul(following[c.first].v,r[i].v,c.second.v);r=std::move(following);}
        while(!out.alpha.empty()&&zero(out.alpha.back()))out.alpha.pop_back();if(out.alpha.size()<min_order)return {};out.offset=k-out.alpha.size();for(std::size_t j=0;j<k;++j){const auto&c=lifted.a[state_size*n+out.indices[j]];if(!zero(c))out.observer.emplace_back(j,c);}return out;
    }
    std::pair<V,V>seeds(const V&values,const Z&cap)const{V x;for(auto i:indices){x.push_back(values[i]);clip(x.back(),cap);}V all;all.reserve(indices.size());for(std::size_t t=0;t<indices.size();++t){all.push_back(scalar(observer,x,cap));V following(rows.size());for(std::size_t i=0;i<rows.size();++i)following[i]=scalar(rows[i],x,cap);x=std::move(following);}V tail(all.begin()+static_cast<std::ptrdiff_t>(offset),all.end());all.resize(offset);return {std::move(all),std::move(tail)};}
    Z debit(const V&values,const Z&count,const Z&cap)const{if(zero(count))return Z();auto seed=seeds(values,cap);Z total;for(std::size_t i=0;i<seed.first.size();++i){Z at(std::to_string(i));if(mpz_cmp(at.v,count.v)>=0)break;mpz_add(total.v,total.v,seed.first[i].v);clip(total,cap);}Z prefix(std::to_string(offset));if(mpz_cmp(count.v,prefix.v)<=0||mpz_cmp(total.v,cap.v)>=0)return total;Z remain;mpz_sub(remain.v,count.v,prefix.v);Polynomials poly(alpha,cap);auto pair=poly.pair(remain.v);auto extra=scalar(pair.second,seed.second,cap);mpz_add(total.v,total.v,extra.v);clip(total,cap);return total;}
    std::optional<Z>first_crossing(const V&values,const Z&fuel0,const std::optional<Z>&limit0=std::nullopt)const{if(zero(fuel0)||(limit0&&zero(*limit0)))return {};auto seed=seeds(values,fuel0);Z total,offset_z(std::to_string(offset));
        for(std::size_t i=0;i<seed.first.size();++i){Z at(std::to_string(i+1));if(limit0&&mpz_cmp(at.v,limit0->v)>0)return {};mpz_add(total.v,total.v,seed.first[i].v);if(mpz_cmp(total.v,fuel0.v)>=0)return at;}Z fuel;mpz_sub(fuel.v,fuel0.v,total.v);std::optional<Z>limit;if(limit0){if(mpz_cmp(limit0->v,offset_z.v)<=0)return {};limit.emplace();mpz_sub(limit->v,limit0->v,offset_z.v);}
        Z mass,gain;for(const auto&x:seed.second)mpz_add(mass.v,mass.v,x.v);if(zero(mass))return {};for(const auto&x:alpha)mpz_add(gain.v,gain.v,x.v);
        if(mpz_cmp_ui(gain.v,1)==0){Z turns,remain;mpz_sub_ui(remain.v,fuel.v,1);mpz_fdiv_qr(turns.v,remain.v,remain.v,mass.v);Z elapsed,period(std::to_string(alpha.size()));mpz_mul(elapsed.v,turns.v,period.v);for(const auto&x:seed.second){mpz_add_ui(elapsed.v,elapsed.v,1);mpz_sub(remain.v,remain.v,x.v);if(mpz_sgn(remain.v)<0){if(limit&&mpz_cmp(elapsed.v,limit->v)>0)return {};mpz_add(elapsed.v,elapsed.v,offset_z.v);return elapsed;}}}
        Polynomials poly(alpha,fuel);std::vector<std::pair<V,V>>ladder;ladder.emplace_back(poly.x,poly.one);Z width(1ul);
        while(mpz_cmp(scalar(ladder.back().second,seed.second,fuel).v,fuel.v)<0){Z next;mpz_mul_2exp(next.v,width.v,1);if(limit&&mpz_cmp(next.v,limit->v)>0)break;const auto&last=ladder.back();auto s=poly.plus(last.second,poly.mul(last.first,last.second));auto p=poly.mul(last.first,last.first);ladder.emplace_back(std::move(p),std::move(s));width=std::move(next);}
        Z elapsed;V p=poly.one,s=poly.empty;for(std::size_t bit=ladder.size();bit-->0;){Z step,candidate;mpz_setbit(step.v,static_cast<mp_bitcnt_t>(bit));mpz_add(candidate.v,elapsed.v,step.v);if(limit&&mpz_cmp(candidate.v,limit->v)>0)continue;auto summed=poly.plus(s,poly.mul(p,ladder[bit].second));if(mpz_cmp(scalar(summed,seed.second,fuel).v,fuel.v)<0){elapsed=std::move(candidate);p=poly.mul(p,ladder[bit].first);s=std::move(summed);}}
        if(limit&&mpz_cmp(elapsed.v,limit->v)==0)return {};mpz_add_ui(elapsed.v,elapsed.v,1);mpz_add(elapsed.v,elapsed.v,offset_z.v);return elapsed;
    }
};
}
#endif
