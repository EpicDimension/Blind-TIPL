#include "l0_generic.hpp"
#include "l0_core_bound.hpp"
#include "l0_control.hpp"
#include "l0_dominant.hpp"
#include "l0_dynamic.hpp"
#include "numeric_limit.hpp"
#include <algorithm>
#include <array>
#include <climits>
#include <cstring>
#include <deque>
#include <functional>
#include <initializer_list>
#include <list>
#include <map>
#include <sstream>
#include <set>
#include <stdexcept>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <variant>

namespace d0 { namespace l0 {
namespace {
bool nonzero(const Z& z){return mpz_sgn(z.v)!=0;}
bool positive(const Z& z){return mpz_sgn(z.v)>0;}
bool equal(const Z&a,const Z&b){return mpz_cmp(a.v,b.v)==0;}
bool same_vector(const Vector&a,const Vector&b){if(a.size()!=b.size())return false;for(std::size_t j=0;j<a.size();++j)if(!equal(a[j],b[j]))return false;return true;}
Status dynamic_status(l0_dynamic::Status status){
    if(status==l0_dynamic::Status::found)return Status::found;
    if(status==l0_dynamic::Status::never)return Status::never;
    return Status::up_to;
}
// Only work on the selected trajectory contributes to accepted pass totals.
struct PassWork {
    std::size_t literal,bounded,rows,promotions;
    Z jumped;
    explicit PassWork(const Statistics& stats):
        literal(stats.literal_passes),bounded(stats.bounded_passes),
        rows(stats.row_visits),promotions(stats.promotions),jumped(stats.jumped_passes){}
    void discard_since(const PassWork& start,Statistics& stats)const{
        const auto discard=[](auto& accepted,auto& probes,auto delta){accepted-=delta;probes+=delta;};
        discard(stats.literal_passes,stats.probe_literal_passes,literal-start.literal);
        discard(stats.bounded_passes,stats.probe_bounded_passes,bounded-start.bounded);
        discard(stats.row_visits,stats.probe_row_visits,rows-start.rows);
        discard(stats.promotions,stats.probe_promotions,promotions-start.promotions);
        if(mpz_cmp(jumped.v,start.jumped.v)!=0){
            Z delta;mpz_sub(delta.v,jumped.v,start.jumped.v);
            mpz_sub(stats.jumped_passes.v,stats.jumped_passes.v,delta.v);
            mpz_add(stats.probe_jumped_passes.v,stats.probe_jumped_passes.v,delta.v);
        }
    }
};

void set_size(Z& z,std::size_t n){
    if(n<=std::numeric_limits<unsigned long>::max())mpz_set_ui(z.v,static_cast<unsigned long>(n));
    else mpz_import(z.v,1,1,sizeof n,0,0,&n);
}
bool to_u64(const Z& z,std::uint64_t& out){
    if(mpz_sgn(z.v)<0)return false;
#if GMP_NUMB_BITS == 64
    if(mpz_size(z.v)>1)return false;
    out=static_cast<std::uint64_t>(mpz_getlimbn(z.v,0));return true;
#elif GMP_NUMB_BITS == 32
    if(mpz_size(z.v)>2)return false;
    out=static_cast<std::uint64_t>(mpz_getlimbn(z.v,0))|
        (static_cast<std::uint64_t>(mpz_getlimbn(z.v,1))<<32);return true;
#else
    if(mpz_sizeinbase(z.v,2)>64)return false;
    out=0;mpz_export(&out,nullptr,1,sizeof out,0,0,z.v);return true;
#endif
}
void set_u64(Z& z,std::uint64_t n){
    if(n<=std::numeric_limits<unsigned long>::max())mpz_set_ui(z.v,static_cast<unsigned long>(n));
    else mpz_import(z.v,1,1,sizeof n,0,0,&n);
}
template<class I> struct Packed {I a,b,g,h,u,v;unsigned char flags;};
template<class I> std::vector<Packed<I>> pack(const std::vector<pid_row>& rows){
    std::vector<Packed<I>> out;out.reserve(rows.size());
    for(const auto&r:rows)out.push_back(Packed<I>{
        static_cast<I>(r.variable[0][0]),static_cast<I>(r.size[0]==2?r.variable[0][1]:0),
        static_cast<I>(r.size[1]?r.variable[1][0]:0),static_cast<I>(r.size[1]==2?r.variable[1][1]:0),
        static_cast<I>(r.size[2]?r.variable[2][0]:0),static_cast<I>(r.size[2]==2?r.variable[2][1]:0),
        static_cast<unsigned char>((r.size[0]-1)|(r.size[1]<<1)|(r.size[2]<<3))});
    return out;
}
template<class I> void pass(const std::vector<Packed<I>>& rows,Vector& x,
                            std::size_t first,Statistics& stats,
                            std::size_t last=std::numeric_limits<std::size_t>::max()){
    last=std::min(last,rows.size());
    stats.row_visits+=last-first;
    for(std::size_t pc=first;pc<last;++pc){
        const auto&r=rows[pc];const unsigned ng=(r.flags>>1)&3;
        if(ng&&!nonzero(x[r.g]))continue;
        if(ng==2&&!nonzero(x[r.h]))continue;
        if(!nonzero(x[r.a]))continue;
        I q=r.a;
        if(r.flags&1){
            if(!nonzero(x[r.b]))continue;
            if(mpz_cmp(x[r.a].v,x[r.b].v)<=0)mpz_sub(x[r.b].v,x[r.b].v,x[r.a].v);
            else{q=r.b;mpz_sub(x[r.a].v,x[r.a].v,x[r.b].v);}
        }
        const unsigned nt=r.flags>>3;
        if(nt&&!nonzero(x[r.u])){if(nt==2)mpz_add(x[r.v].v,x[r.v].v,x[q].v);mpz_swap(x[r.u].v,x[q].v);}
        else if(nt==2&&!nonzero(x[r.v])){mpz_add(x[r.u].v,x[r.u].v,x[q].v);mpz_swap(x[r.v].v,x[q].v);}
        else{if(nt)mpz_add(x[r.u].v,x[r.u].v,x[q].v);if(nt==2)mpz_add(x[r.v].v,x[r.v].v,x[q].v);mpz_set_ui(x[q].v,0);}
    }
}
template<bool Checked,class I> bool pass64(const std::vector<Packed<I>>& rows,
        std::vector<std::uint64_t>& x,Vector& promoted,Statistics& stats){
    stats.row_visits+=rows.size();
    for(std::size_t pc=0;pc<rows.size();++pc){
        const auto&r=rows[pc];const unsigned ng=(r.flags>>1)&3;
        if(ng&&!x[r.g])continue;if(ng==2&&!x[r.h])continue;
        auto q=x[r.a];if(r.flags&1)q=std::min(q,x[r.b]);if(!q)continue;
        const unsigned nt=r.flags>>3;
        if constexpr(Checked){
            const auto room=std::numeric_limits<std::uint64_t>::max()-q;
            if((nt&&x[r.u]>room)||(nt==2&&x[r.v]>room)){
                promoted.resize(x.size());for(std::size_t j=0;j<x.size();++j)set_u64(promoted[j],x[j]);
                ++stats.promotions;stats.row_visits-=rows.size()-pc;pass(rows,promoted,pc,stats);return true;
            }
        }
        x[r.a]-=q;if(r.flags&1)x[r.b]-=q;
        if(nt)x[r.u]+=q;if(nt==2)x[r.v]+=q;
    }return false;
}
void validate(std::size_t width,const std::vector<pid_row>& rows){
    for(const auto&r:rows){
        if(r.size[0]<1||r.size[0]>2||r.size[1]>2||r.size[2]>2)
            throw std::invalid_argument("invalid L0 row arity");
        std::array<unsigned long,6> roles;std::size_t k=0;
        for(unsigned role=0;role<3;++role)for(unsigned j=0;j<r.size[role];++j){
            auto v=r.variable[role][j];if(v>=width)throw std::invalid_argument("L0 variable exceeds width");
            for(std::size_t i=0;i<k;++i)if(roles[i]==v)throw std::invalid_argument("L0 instruction roles overlap");
            roles[k++]=v;
        }
    }
}
void validate_input(std::size_t width,const Vector& x,mpz_srcptr t,
                    std::optional<std::size_t> stop){
    if(x.size()!=width)throw std::invalid_argument("L0 input width differs");
    if(mpz_sgn(t)<0)throw std::invalid_argument("negative L0 horizon");
    for(const auto&z:x)if(mpz_sgn(z.v)<0)throw std::invalid_argument("negative L0 input");
    if(stop&&*stop>=width)throw std::invalid_argument("L0 stop variable exceeds width");
}
Certificate or_certificate(std::size_t n,const std::vector<pid_row>& rows,std::size_t bit_limit){
    const std::size_t unknown=std::numeric_limits<std::size_t>::max();
    std::vector<std::vector<std::size_t>> consumers(n);std::vector<std::size_t> remaining(n,0),fuel(rows.size(),unknown),pending;
    for(std::size_t pc=0;pc<rows.size();++pc){for(unsigned j=0;j<rows[pc].size[0];++j)consumers[rows[pc].variable[0][j]].push_back(pc);for(unsigned j=0;j<rows[pc].size[2];++j)++remaining[rows[pc].variable[2][j]];}
    for(std::size_t v=0;v<n;++v)if(!remaining[v])pending.push_back(v);
    for(std::size_t at=0;at<pending.size();++at){auto v=pending[at];for(auto pc:consumers[v])if(fuel[pc]==unknown){fuel[pc]=v;for(unsigned j=0;j<rows[pc].size[2];++j){auto target=rows[pc].variable[2][j];if(!--remaining[target])pending.push_back(target);}}}
    for(std::size_t pc=0;pc<rows.size();++pc)if(rows[pc].size[0]==2&&fuel[pc]==unknown)return {};
    Certificate out;out.kind=ProofKind::total_flow;out.weights.resize(n);
    for(std::size_t at=pending.size();at>0;--at){auto v=pending[at-1];for(auto pc:consumers[v])if(fuel[pc]==v){Z amount;for(unsigned j=0;j<rows[pc].size[2];++j)mpz_add(amount.v,amount.v,out.weights[rows[pc].variable[2][j]].v);if(rows[pc].size[0]==2)mpz_add_ui(amount.v,amount.v,1);if(mpz_cmp(amount.v,out.weights[v].v)>0)out.weights[v]=std::move(amount);}if(nonzero(out.weights[v])&&mpz_sizeinbase(out.weights[v].v,2)>bit_limit)return {};}
    return out;
}
bool verify_certificate(std::size_t n,const std::vector<pid_row>& rows,const Certificate& c){
    if(static_cast<unsigned>(c.kind)>4)return false;
    if(c.kind==ProofKind::none)return c.weights.empty()&&c.weights2.empty();
    if(c.weights.size()!=n)return false;
    for(const auto&w:c.weights)if(mpz_sgn(w.v)<0)return false;
    if(c.kind==ProofKind::ladder_flow){if(c.weights2.size()!=n)return false;for(const auto&w:c.weights2)if(mpz_sgn(w.v)<0)return false;}
    else if(!c.weights2.empty())return false;
    Z debit;
    for(const auto&r:rows){
        mpz_set_ui(debit.v,0);
        for(unsigned j=0;j<r.size[0];++j){
            const auto&w=c.weights[r.variable[0][j]];
            if(c.kind==ProofKind::core_bounded&&!positive(w))return false;
            mpz_add(debit.v,debit.v,w.v);
        }
        for(unsigned j=0;j<r.size[2];++j)mpz_sub(debit.v,debit.v,c.weights[r.variable[2][j]].v);
        if(mpz_sgn(debit.v)<0||(c.kind==ProofKind::total_flow&&r.size[0]==2&&!positive(debit)))return false;
        if(c.kind==ProofKind::rate_flow){Z source;for(unsigned j=0;j<r.size[0];++j)mpz_add(source.v,source.v,c.weights[r.variable[0][j]].v);if(r.size[0]==2&&!positive(source))return false;}
        if(c.kind==ProofKind::ladder_flow){Z bound,source;for(unsigned j=0;j<r.size[0];++j){mpz_add(bound.v,bound.v,c.weights[r.variable[0][j]].v);mpz_add(bound.v,bound.v,c.weights2[r.variable[0][j]].v);mpz_add(source.v,source.v,c.weights2[r.variable[0][j]].v);}for(unsigned j=0;j<r.size[2];++j)mpz_sub(bound.v,bound.v,c.weights2[r.variable[2][j]].v);if(mpz_sgn(bound.v)<0||(r.size[0]==2&&!positive(source)))return false;}
    }return true;
}
Z potential(const Certificate& c,const Vector& x){
    Z out;for(std::size_t i=0;i<x.size();++i)if(nonzero(c.weights[i]))mpz_addmul(out.v,c.weights[i].v,x[i].v);return out;
}
using Dense=std::vector<Vector>;
/* The decoder and Program validation make all roles in a row disjoint. The
   consumed symbolic form therefore stays readable while updating targets. */
void transfer_form(Dense& matrix,const pid_row& row,std::size_t source){
    auto& amount=matrix[source];
    auto* other=row.size[0]==2?&matrix[row.variable[0][source==row.variable[0][0]?1:0]]:nullptr;
    auto* first=row.size[2]?&matrix[row.variable[2][0]]:nullptr;
    auto* second=row.size[2]==2?&matrix[row.variable[2][1]]:nullptr;
    for(std::size_t k=0;k<amount.size();++k)if(nonzero(amount[k])){
        const auto* value=amount[k].v;
        if(other)mpz_sub((*other)[k].v,(*other)[k].v,value);
        if(first)mpz_add((*first)[k].v,(*first)[k].v,value);
        if(second)mpz_add((*second)[k].v,(*second)[k].v,value);
        mpz_set_ui(amount[k].v,0);
    }
}
std::optional<std::vector<int>> integer_search(const std::vector<std::vector<int>>&rows,
        const std::vector<int>&rhs,const std::vector<int>&lower,std::initializer_list<int> bounds,std::size_t work_limit=100000){
    const auto m=rows.size(),width=lower.size();std::vector<const std::vector<int>*> unique;
    std::map<std::vector<int>,std::size_t> ids;std::vector<std::size_t> group(width),counts;
    for(std::size_t j=0;j<width;++j){
        std::vector<int> column(m);for(std::size_t pc=0;pc<m;++pc)column[pc]=rows[pc][j];
        const auto hit=ids.try_emplace(std::move(column),unique.size());
        if(hit.second){unique.push_back(&hit.first->first);counts.push_back(0);}
        group[j]=hit.first->second;++counts[group[j]];
    }
    const auto n=unique.size();std::vector<std::vector<std::size_t>> pos(m),neg(m),incident(n);std::vector<int> lows(n,0);
    for(std::size_t j=0;j<width;++j)lows[group[j]]+=lower[j];
    for(std::size_t j=0;j<n;++j)for(std::size_t pc=0;pc<m;++pc)if((*unique[j])[pc]){
        ((*unique[j])[pc]>0?pos[pc]:neg[pc]).push_back(j);incident[j].push_back(pc);
    }
    std::vector<std::size_t> queue(m);std::vector<unsigned char> queued(m);
    const auto search=[&](int bound)->std::optional<std::vector<int>>{
        std::vector<int> highs(n,0);for(std::size_t j=0;j<n;++j)if(!incident[j].empty())highs[j]=static_cast<int>(counts[j])*bound;
        using Box=std::pair<std::vector<int>,std::vector<int>>;std::vector<Box> stack;stack.emplace_back(lows,std::move(highs));std::size_t visited=0,work=0;
        while(!stack.empty()){
            if(++visited>256)return std::nullopt;auto state=std::move(stack.back());stack.pop_back();auto&lo=state.first;auto&hi=state.second;
            std::size_t head=0,length=m;std::fill(queued.begin(),queued.end(),1);for(std::size_t pc=0;pc<m;++pc)queue[pc]=pc;bool bad=false;
            const auto notify=[&](std::size_t j){for(auto other:incident[j])if(!queued[other]){
                queued[other]=1;const auto at=head+length++;queue[at<m?at:at-m]=other;
            }};
            while(length){auto pc=queue[head];if(++head==m)head=0;--length;queued[pc]=0;work+=1+pos[pc].size()+neg[pc].size();if(work>work_limit)return std::nullopt;
                int maximum=0;for(auto j:pos[pc])maximum+=hi[j];for(auto j:neg[pc])maximum-=lo[j];if(maximum<rhs[pc]){bad=true;break;}
                for(auto j:pos[pc]){auto value=std::max(lo[j],rhs[pc]-maximum+hi[j]);if(value>hi[j]){bad=true;break;}if(value!=lo[j]){lo[j]=value;notify(j);}}
                if(bad)break;for(auto j:neg[pc]){auto value=std::min(hi[j],maximum+lo[j]-rhs[pc]);if(value<lo[j]){bad=true;break;}if(value!=hi[j]){hi[j]=value;notify(j);}}
                if(bad)break;
            }
            if(bad)continue;std::optional<std::size_t> pivot;
            for(std::size_t pc=0;pc<m;++pc){work+=1+pos[pc].size()+neg[pc].size();if(work>work_limit)return std::nullopt;int minimum=0;for(auto j:pos[pc])minimum+=lo[j];for(auto j:neg[pc])minimum-=lo[j];if(minimum>=rhs[pc])continue;
                for(auto j:pos[pc])if(lo[j]<hi[j]&&(!pivot||incident[j].size()>incident[*pivot].size()||(incident[j].size()==incident[*pivot].size()&&hi[j]-lo[j]<hi[*pivot]-lo[*pivot])))pivot=j;
            }
            if(!pivot){std::vector<int> answer(width),sums=lo,remaining=lows;for(std::size_t j=0;j<width;++j){const auto id=group[j];remaining[id]-=lower[j];auto v=std::min(bound,sums[id]-remaining[id]);if(v<lower[j])return std::nullopt;answer[j]=v;sums[id]-=v;}return answer;}
            const auto at=*pivot;if(stack.size()+static_cast<std::size_t>(hi[at]-lo[at]+1)>256)return std::nullopt;
            for(int value=hi[at];value>=lo[at];--value){auto l=lo,u=hi;l[at]=u[at]=value;stack.emplace_back(std::move(l),std::move(u));}
        }return std::nullopt;
    };
    for(auto bound:bounds)if(auto found=search(bound))return found;
    return std::nullopt;
}
#include "l0_phase_detail.hpp"
Certificate small_certificate(std::size_t n,const std::vector<pid_row>&rows,std::size_t work_limit){
    if(n&&std::max<std::size_t>(1,rows.size())>work_limit/n)return {};
    std::vector<std::vector<int>> losses(rows.size(),std::vector<int>(n,0));std::vector<unsigned char> consumed(n,0);
    for(std::size_t pc=0;pc<rows.size();++pc){const auto&r=rows[pc];for(unsigned j=0;j<r.size[0];++j){++losses[pc][r.variable[0][j]];consumed[r.variable[0][j]]=1;}for(unsigned j=0;j<r.size[2];++j)--losses[pc][r.variable[2][j]];}
    for(auto kind:{ProofKind::total_flow,ProofKind::core_bounded,ProofKind::rate_flow,ProofKind::ladder_flow}){
        const auto width=n*(kind==ProofKind::ladder_flow?2:1);std::vector<std::vector<int>> constraints;std::vector<int> rhs,lower(width,0);
        if(kind==ProofKind::core_bounded)for(std::size_t j=0;j<n;++j)lower[j]=consumed[j];
        if(kind!=ProofKind::ladder_flow){constraints=losses;rhs.resize(rows.size(),0);if(kind==ProofKind::total_flow)for(std::size_t pc=0;pc<rows.size();++pc)rhs[pc]=rows[pc].size[0]==2?1:0;}
        else{
            for(const auto&loss:losses){std::vector<int> row=loss;row.resize(width,0);constraints.push_back(std::move(row));rhs.push_back(0);}
            for(std::size_t pc=0;pc<rows.size();++pc){std::vector<int> row(width,0);for(unsigned j=0;j<rows[pc].size[0];++j)row[rows[pc].variable[0][j]]=1;std::copy(losses[pc].begin(),losses[pc].end(),row.begin()+n);constraints.push_back(std::move(row));rhs.push_back(0);}
        }
        if(kind==ProofKind::rate_flow||kind==ProofKind::ladder_flow)for(const auto&r:rows)if(r.size[0]==2){std::vector<int> row(width,0);for(unsigned j=0;j<2;++j)row[(kind==ProofKind::ladder_flow?n:0)+r.variable[0][j]]=1;constraints.push_back(std::move(row));rhs.push_back(1);}
        if(auto found=integer_search(constraints,rhs,lower,{1,2,4,8})){Certificate c;c.kind=kind;c.weights.resize(n);if(kind==ProofKind::ladder_flow)c.weights2.resize(n);
            for(std::size_t j=0;j<n;++j){mpz_set_ui(c.weights[j].v,static_cast<unsigned long>((*found)[j]));if(kind==ProofKind::ladder_flow)mpz_set_ui(c.weights2[j].v,static_cast<unsigned long>((*found)[n+j]));}
            if(!verify_certificate(n,rows,c))throw std::logic_error("integer-search certificate failed original rows");return c;
        }
    }return {};
}
bool is_zero(const Vector& row){for(const auto&z:row)if(nonzero(z))return false;return true;}
bool unit_magnitude(const Z& value){return mpz_size(value.v)==1&&mpz_getlimbn(value.v,0)==1;}
Z dot(const Vector& a,const Vector& b){
    Z out;
    for(std::size_t j=0;j<a.size();++j)if(nonzero(a[j])&&nonzero(b[j])){
        if(!unit_magnitude(a[j]))mpz_addmul(out.v,a[j].v,b[j].v);
        else if(positive(a[j]))mpz_add(out.v,out.v,b[j].v);
        else mpz_sub(out.v,out.v,b[j].v);
    }
    return out;
}
/* Reader inputs are nonnegative. In the common unit and difference cases
   its sign needs neither a product nor a temporary GMP integer. */
int dot_sign(const Vector& form,const Vector& x){
    std::size_t first=0,second=0,count=0;unsigned signs=0;
    for(std::size_t j=0;j<form.size();++j)if(nonzero(x[j])){
        const int sign=mpz_sgn(form[j].v);
        if(!sign)continue;
        signs|=sign>0?1u:2u;
        if(!count)first=j;else if(count==1)second=j;
        ++count;
        if(signs==3&&count>2){const auto balance=dot(form,x);return mpz_sgn(balance.v);}
    }
    if(signs!=3)return signs==1?1:signs==2?-1:0;
    if(mpz_cmpabs(form[first].v,form[second].v)==0)
        return positive(form[first])?mpz_cmp(x[first].v,x[second].v):mpz_cmp(x[second].v,x[first].v);
    Z balance;mpz_mul(balance.v,form[first].v,x[first].v);
    mpz_addmul(balance.v,form[second].v,x[second].v);return mpz_sgn(balance.v);
}
Vector subtract(const Vector&a,const Vector&b){Vector out(a.size());for(std::size_t j=0;j<a.size();++j)mpz_sub(out[j].v,a[j].v,b[j].v);return out;}
template<class Rows> Vector rowmul(const Vector& row,const Rows& matrix){
    Vector out(row.size());
    for(std::size_t i=0;i<row.size();++i){
        if(!nonzero(row[i]))continue;
        if(!unit_magnitude(row[i])){
            for(std::size_t j=0;j<row.size();++j)if(nonzero(matrix[i][j]))mpz_addmul(out[j].v,row[i].v,matrix[i][j].v);
        }else if(positive(row[i])){
            for(std::size_t j=0;j<row.size();++j)if(nonzero(matrix[i][j]))mpz_add(out[j].v,out[j].v,matrix[i][j].v);
        }else{
            for(std::size_t j=0;j<row.size();++j)if(nonzero(matrix[i][j]))mpz_sub(out[j].v,out[j].v,matrix[i][j].v);
        }
    }
    return out;
}
template<class Rows> Vector matvec(const Rows& matrix,const Vector& x){Vector out;out.reserve(x.size());for(const auto&r:matrix)out.push_back(dot(r,x));return out;}
Dense identity(std::size_t n){Dense out;out.reserve(n);for(std::size_t j=0;j<n;++j){out.emplace_back(n);mpz_set_ui(out.back()[j].v,1);}return out;}
bool bounded_bits(const Vector& row,std::size_t cap){for(const auto&z:row)if(nonzero(z)&&mpz_sizeinbase(z.v,2)>cap)return false;return true;}
void normalize(Vector& row){Z divisor;for(const auto&z:row)if(nonzero(z)){mpz_gcd(divisor.v,divisor.v,z.v);if(mpz_cmp_ui(divisor.v,1)==0)return;}if(nonzero(divisor))for(auto&z:row)if(nonzero(z))mpz_divexact(z.v,z.v,divisor.v);}
struct Predicate {Vector form;bool positive=false;};
std::string wire_form(const Vector&);
/* Mutable matrix arithmetic keeps plain Vector rows. Only admitted readers
   use immutable ownership, so hot dot products do not detach or copy. */
class SharedFormPool;
void hash_part(std::size_t& value,std::size_t part)noexcept{
    value^=part+static_cast<std::size_t>(0x9e3779b9u)+(value<<6)+(value>>2);
}
void hash_number(std::size_t& value,const Z& z)noexcept{
    const auto count=mpz_size(z.v);
    hash_part(value,count*2+(mpz_sgn(z.v)<0?1u:0u));
    for(std::size_t j=0;j<count;++j)
        hash_part(value,std::hash<mp_limb_t>()(mpz_getlimbn(z.v,static_cast<mp_size_t>(j))));
}
std::size_t hash_form(const Vector&row)noexcept{std::size_t value=row.size();for(const auto&z:row)hash_number(value,z);return value;}
struct FormPointerHash {
    std::size_t operator()(const Vector* row)const noexcept{return hash_form(*row);}
};
struct FormPointerEqual {
    bool operator()(const Vector* a,const Vector* b)const{return a==b||same_vector(*a,*b);}
};
class SharedForm {
    std::shared_ptr<const Vector> value;
    friend class SharedFormPool;
public:
    SharedForm()=default;
    SharedForm(const Vector&row):value(std::make_shared<const Vector>(row)){}
    SharedForm(Vector&&row):value(std::make_shared<const Vector>(std::move(row))){}
    const Vector& get()const{static const Vector empty;return value?*value:empty;}
    operator const Vector&()const{return get();}
    bool present()const{return static_cast<bool>(value);}
    std::size_t size()const{return get().size();}
    const Z&operator[](std::size_t j)const{return get()[j];}
    Vector::const_iterator begin()const{return get().begin();}
    Vector::const_iterator end()const{return get().end();}
};
class SharedFormPool {
    struct Hash {
        std::size_t operator()(const std::shared_ptr<const Vector>&row)const noexcept{
            return hash_form(*row);
        }
    };
    struct Equal {bool operator()(const std::shared_ptr<const Vector>&a,const std::shared_ptr<const Vector>&b)const noexcept{if(a==b)return true;if(a->size()!=b->size())return false;for(std::size_t j=0;j<a->size();++j)if(mpz_cmp((*a)[j].v,(*b)[j].v))return false;return true;}};
    std::unordered_set<std::shared_ptr<const Vector>,Hash,Equal> values;
    const SharedFormPool* parent=nullptr;
    const std::shared_ptr<const Vector>* find(const std::shared_ptr<const Vector>& value)const{
        const auto old=values.find(value);
        return old!=values.end()?&*old:parent?parent->find(value):nullptr;
    }
public:
    void attach(const SharedFormPool& base){parent=&base;}
    SharedForm lookup_or_move(Vector& row)const{
        std::shared_ptr<const Vector> view(std::shared_ptr<const Vector>(),&row);
        if(const auto* known=find(view)){SharedForm out;out.value=*known;return out;}
        return SharedForm(std::move(row));
    }
    SharedForm intern_copy(const Vector& row){
        std::shared_ptr<const Vector> view(std::shared_ptr<const Vector>(),&row);
        SharedForm out;
        if(const auto* known=find(view))out.value=*known;
        else{out=SharedForm(row);values.insert(out.value);}
        return out;
    }
    // This non-owning probe is never inserted; only canonical owning values
    // survive admission. Common rows need no temporary control block.
    SharedForm adopt(Vector&row){std::shared_ptr<const Vector> view(std::shared_ptr<const Vector>(),&row);auto old=find(view);SharedForm out;if(old)out.value=*old;else{out=SharedForm(std::move(row));values.insert(out.value);}return out;}
    void intern(SharedForm&form){if(!form.value)return;auto old=find(form.value);if(old)form.value=*old;else values.insert(form.value);}
    void prepare_merge(const SharedFormPool&other){values.reserve(values.size()+other.values.size());}
    void merge(SharedFormPool&other){values.merge(other.values);}
};
class ClockRows {
    SharedForm first;
    std::unique_ptr<std::vector<SharedForm>> rest;
public:
    ClockRows()=default;
    ClockRows(const ClockRows&other):first(other.first),rest(other.rest?std::make_unique<std::vector<SharedForm>>(*other.rest):nullptr){}
    ClockRows(ClockRows&&)=default;
    ClockRows&operator=(ClockRows other)noexcept{std::swap(first,other.first);rest.swap(other.rest);return *this;}
    std::size_t size()const{return first.present()?1+(rest?rest->size():0):0;}
    bool empty()const{return !first.present();}
    std::size_t allocated_bytes()const{return rest?sizeof(*rest)+rest->capacity()*sizeof(SharedForm):0;}
    SharedForm&operator[](std::size_t index){return index?(*rest)[index-1]:first;}
    const SharedForm&operator[](std::size_t index)const{return index?(*rest)[index-1]:first;}
    void reserve(std::size_t count){if(count>1){if(!rest)rest=std::make_unique<std::vector<SharedForm>>();rest->reserve(count-1);}}
    void push_back(SharedForm row){if(!first.present()){first=std::move(row);return;}if(!rest)rest=std::make_unique<std::vector<SharedForm>>();rest->push_back(std::move(row));}
    template<bool Const> struct basic_iterator {using Rows=std::conditional_t<Const,const ClockRows,ClockRows>;Rows*rows;std::size_t index;auto&operator*()const{return (*rows)[index];}basic_iterator&operator++(){++index;return *this;}bool operator!=(const basic_iterator&other)const{return index!=other.index;}};
    basic_iterator<false>begin(){return {this,0};}basic_iterator<false>end(){return {this,size()};}
    basic_iterator<true>begin()const{return {this,0};}basic_iterator<true>end()const{return {this,size()};}
};
struct Clock {std::size_t warm=0,period=1;Z factor;ClockRows bases,drifts;};
void share_clock(Clock&clock,SharedFormPool&pool){for(auto*rows:{&clock.bases,&clock.drifts})for(auto&row:*rows)pool.intern(row);}
class SharedClockPool {
    struct Hash {std::size_t operator()(const std::shared_ptr<Clock>&clock)const noexcept{auto value=clock->warm;auto add=[&](std::size_t part){value^=part+static_cast<std::size_t>(0x9e3779b9u)+(value<<6)+(value>>2);};add(clock->period);hash_number(value,clock->factor);for(const auto*rows:{&clock->bases,&clock->drifts}){add(rows->size());for(const auto&row:*rows)add(hash_form(row));}return value;}};
    struct Equal {bool operator()(const std::shared_ptr<Clock>&a,const std::shared_ptr<Clock>&b)const noexcept{if(a==b)return true;if(a->warm!=b->warm||a->period!=b->period||!equal(a->factor,b->factor))return false;for(const auto&rows:{std::make_pair(&a->bases,&b->bases),std::make_pair(&a->drifts,&b->drifts)}){if(rows.first->size()!=rows.second->size())return false;for(std::size_t j=0;j<rows.first->size();++j){const auto&left=(*rows.first)[j].get();const auto&right=(*rows.second)[j].get();if(&left==&right)continue;if(left.size()!=right.size())return false;for(std::size_t k=0;k<left.size();++k)if(!equal(left[k],right[k]))return false;}}return true;}};
    std::unordered_set<std::shared_ptr<Clock>,Hash,Equal> values;
    const SharedClockPool* parent=nullptr;
    const std::shared_ptr<Clock>* find(const std::shared_ptr<Clock>& clock)const{
        const auto old=values.find(clock);
        return old!=values.end()?&*old:parent?parent->find(clock):nullptr;
    }
public:
    void attach(const SharedClockPool& base){parent=&base;}
    static bool same(const std::shared_ptr<Clock>& a,const std::shared_ptr<Clock>& b){return bool(a)==bool(b)&&(!a||Equal{}(a,b));}
    void intern_validated(std::shared_ptr<Clock>& clock,SharedFormPool& forms){
        if(!clock)return;
        if(const auto* old=find(clock)){clock=*old;return;}
        for(const auto* rows:{&clock->bases,&clock->drifts})for(auto row:*rows)forms.intern(row);
        values.insert(clock);
    }
    void intern(std::shared_ptr<Clock>&clock,SharedFormPool&forms){
        if(!clock)return;
        // A clock owned by a parent ledger must be reused before interning its forms.
        if(const auto* old=find(clock))clock=*old;
        else{share_clock(*clock,forms);values.insert(clock);}
    }
    void prepare_merge(const SharedClockPool&other){values.reserve(values.size()+other.values.size());}
    void merge(SharedClockPool&other,SharedFormPool&forms){for(const auto&clock:other.values)share_clock(*clock,forms);values.merge(other.values);}
};
#include "l0_rows_detail.hpp"
std::size_t form_cost(const Vector&row){std::size_t cost=64+8*row.size();for(const auto&z:row)if(nonzero(z))cost+=32+(mpz_sizeinbase(z.v,2)+7)/8;return cost;}
std::size_t proof_cost(const Clock*clock,const Vector&reader){std::size_t cost=128+8*reader.size();for(const auto&z:reader)if(nonzero(z))cost+=32+(mpz_sizeinbase(z.v,2)+7)/8;
    if(clock){cost+=128;for(const auto&row:clock->bases)cost+=form_cost(row);for(const auto&row:clock->drifts)cost+=form_cost(row);}return cost;
}
struct ClockMagnitude {std::size_t bits=0,terms=0;};
template<class Rows> ClockMagnitude clock_magnitude(const Rows&matrix){ClockMagnitude out;for(const auto&row:matrix)for(const auto&z:row)if(nonzero(z))out.bits=std::max(out.bits,static_cast<std::size_t>(mpz_sizeinbase(z.v,2)));for(auto n=matrix.size()-1;n;n>>=1)++out.terms;return out;}
template<class Rows> bool clock_workspace_fits(const Rows&matrix,const Vector&reader,std::size_t bits,std::size_t steps,const ClockMagnitude*known){
    std::size_t row_bits=0;for(const auto&z:reader)if(nonzero(z))row_bits=std::max(row_bits,static_cast<std::size_t>(mpz_sizeinbase(z.v,2)));
    if(!row_bits)return true;const auto magnitude=known?*known:clock_magnitude(matrix);
    if(!magnitude.bits)return true;if(row_bits>bits||magnitude.bits>bits)return false;
    if(magnitude.terms>bits-magnitude.bits)return false;const auto growth=magnitude.bits+magnitude.terms;
    // |rM|_infinity < 2^(row_bits + matrix_bits + ceil(log2 n)).
    // When the whole old workspace is below its bit limit, proving an early
    // clock needs only its actual witnesses, with exactly the old admission.
    return !growth||steps<=(bits-row_bits)/growth;
}
template<class Rows> std::optional<Clock> certify_clock(const Rows& matrix,const Vector& reader,std::size_t bits,const ClockMagnitude*known=nullptr){
    const auto n=matrix.size();std::vector<Vector> rows{reader};auto ensure=[&](std::size_t last){while(rows.size()<=last){auto next=rowmul(rows.back(),matrix);if(!bounded_bits(next,bits))return false;rows.push_back(std::move(next));}return true;};
    if(!clock_workspace_fits(matrix,reader,bits,n+24,known)&&!ensure(n+24))return std::nullopt;
    for(std::size_t h:{std::size_t(0),n}){for(std::size_t q:{std::size_t(1),std::size_t(2),std::size_t(3),std::size_t(4),std::size_t(6),std::size_t(8),std::size_t(12)}){
        if(!ensure(h+2*q))return std::nullopt;
        auto b=subtract(rows[h+q],rows[h]),c=subtract(rows[h+2*q],rows[h+q]);Z factor;bool valid=true;
        if(is_zero(b)){if(!is_zero(c))continue;}
        else{
            std::size_t k=0;while(!nonzero(b[k]))++k;
            if(!mpz_divisible_p(c[k].v,b[k].v))continue;mpz_divexact(factor.v,c[k].v,b[k].v);
            if(mpz_sgn(factor.v)<0)continue;
            Z product;for(std::size_t j=0;j<n;++j){mpz_mul(product.v,factor.v,b[j].v);if(!equal(product,c[j])){valid=false;break;}}
        }
        if(!valid)continue;Clock out;out.warm=h;out.period=q;out.factor=factor;out.bases.reserve(q);out.drifts.reserve(q);
        for(std::size_t j=0;j<q;++j){out.bases.push_back(rows[h+j]);out.drifts.push_back(subtract(rows[h+j+q],rows[h+j]));}return out;
    }}return std::nullopt;
}
/* Saturated geometric sum: the intermediate bit width never exceeds twice
   the target width.  Huge exponents do not create huge temporary powers. */
Z scalar_sum_cap(const Z& factor,mpz_srcptr count,const Z& cap){
    Z sum;if(mpz_sgn(count)==0||mpz_sgn(cap.v)<=0)return sum;
    if(!nonzero(factor)||mpz_cmp_ui(count,1)==0){mpz_set_ui(sum.v,1);return sum;}
    if(mpz_cmp_ui(factor.v,1)==0){mpz_set(sum.v,count);if(mpz_cmp(sum.v,cap.v)>0)sum=cap;return sum;}
    const auto growth=mpz_sizeinbase(factor.v,2)-1;
    const auto enough=1+(mpz_sizeinbase(cap.v,2)-1)/growth;
    // The last term alone bounds the sum, without constructing a power.
    if(enough<std::numeric_limits<unsigned long>::max()&&
       mpz_cmp_ui(count,static_cast<unsigned long>(enough)+1)>=0)return cap;
    Z e,power=factor,part(1),acc_power(1),tmp;mpz_set(e.v,count);
    auto clamp=[&](Z&v){if(mpz_cmp(v.v,cap.v)>0)v=cap;};clamp(power);
    while(nonzero(e)){
        if(mpz_odd_p(e.v)){
            mpz_mul(tmp.v,acc_power.v,part.v);mpz_add(sum.v,sum.v,tmp.v);clamp(sum);
            if(mpz_cmp(sum.v,cap.v)>=0)return sum;
            mpz_mul(acc_power.v,acc_power.v,power.v);clamp(acc_power);
        }
        mpz_fdiv_q_2exp(e.v,e.v,1);if(!nonzero(e))break;
        if(mpz_cmp(part.v,cap.v)>=0){sum=cap;return sum;}
        mpz_mul(tmp.v,power.v,part.v);mpz_add(part.v,part.v,tmp.v);clamp(part);
        mpz_mul(power.v,power.v,power.v);clamp(power);
    }return sum;
}
std::optional<Z> sum_index(const Z& factor,const Z& target,const Z& horizon){
    if(mpz_sgn(target.v)<=0)return Z();if(!nonzero(horizon))return std::nullopt;
    if(mpz_cmp_ui(target.v,1)==0)return Z(1);
    if(!nonzero(factor))return std::nullopt;
    if(mpz_cmp_ui(factor.v,1)==0){if(mpz_cmp(target.v,horizon.v)<=0)return target;return std::nullopt;}
    Z threshold=factor;mpz_sub_ui(threshold.v,threshold.v,1);mpz_mul(threshold.v,threshold.v,target.v);
    if(mpz_popcount(factor.v)==1){const auto shift=mpz_scan1(factor.v,0);const auto bits=mpz_sizeinbase(threshold.v,2);Z index;set_size(index,1+(bits-1)/shift);if(mpz_cmp(index.v,horizon.v)<=0)return index;return std::nullopt;}
    if(mpz_cmp_ui(factor.v,62)<=0){
        const auto base=mpz_get_ui(factor.v);
        const auto digits=mpz_sizeinbase(threshold.v,static_cast<int>(base));
        if(digits<=std::numeric_limits<unsigned long>::max()){
            const auto lower=static_cast<unsigned long>(digits-1);
            if(mpz_cmp_ui(horizon.v,lower)<0)return std::nullopt;
            // GMP's digit count is exact or one too large. Check its lower
            // candidate with a power at the scale of the given threshold.
            Z power;mpz_ui_pow_ui(power.v,base,lower);
            const auto index=lower+static_cast<unsigned long>(mpz_cmp(power.v,threshold.v)<=0);
            if(mpz_cmp_ui(horizon.v,index)>=0)return Z(index);
            return std::nullopt;
        }
    }
    const auto size=mpz_sizeinbase(threshold.v,2),factor_bits=mpz_sizeinbase(factor.v,2);
    Z impossible;set_size(impossible,(size-1)/factor_bits);
    if(mpz_cmp(horizon.v,impossible.v)<=0)return std::nullopt;
    // Find the integer logarithm with one ladder of bounded powers. Their
    // bit lengths grow geometrically, keeping scratch linear in input width.
    std::vector<Z> powers;Z power=factor;
    while(mpz_cmp(power.v,threshold.v)<=0){
        const auto power_bits=mpz_sizeinbase(power.v,2);powers.push_back(std::move(power));
        if(power_bits-1>size-power_bits)break;
        mpz_mul(power.v,powers.back().v,powers.back().v);
    }
    Z product(1),index,test;
    for(std::size_t i=powers.size();i>0;--i){
        if(mpz_sizeinbase(powers[i-1].v,2)-1>size-mpz_sizeinbase(product.v,2))continue;
        mpz_mul(test.v,product.v,powers[i-1].v);
        if(mpz_cmp(test.v,threshold.v)<=0){mpz_swap(product.v,test.v);mpz_setbit(index.v,static_cast<mp_bitcnt_t>(i-1));}
    }
    mpz_add_ui(index.v,index.v,1);
    return mpz_cmp(index.v,horizon.v)<=0?std::optional<Z>(std::move(index)):std::nullopt;
}
std::optional<Z> scalar_exit(const Z& value,const Z& drift,const Z& factor,bool pos,const Z& horizon){
    if(positive(value)!=pos)return Z();Z target,denom;
    if(pos){if(mpz_sgn(drift.v)>=0)return std::nullopt;mpz_neg(denom.v,drift.v);mpz_cdiv_q(target.v,value.v,denom.v);}
    else{if(mpz_sgn(drift.v)<=0)return std::nullopt;mpz_neg(target.v,value.v);mpz_fdiv_q(target.v,target.v,drift.v);mpz_add_ui(target.v,target.v,1);}
    return sum_index(factor,target,horizon);
}
std::optional<Z> scalar_zero(const Z& value,const Z& drift,const Z& factor,const Z& horizon){
    if(!nonzero(value))return Z();if(!nonzero(drift)||mpz_sgn(value.v)==mpz_sgn(drift.v))return std::nullopt;
    Z target;mpz_neg(target.v,value.v);if(!mpz_divisible_p(target.v,drift.v))return std::nullopt;mpz_divexact(target.v,target.v,drift.v);
    if(mpz_sgn(target.v)<0)return std::nullopt;auto k=sum_index(factor,target,horizon);if(!k)return std::nullopt;
    if(mpz_cmp_ui(factor.v,1)<=0)return k;
    Z cap=target;mpz_add_ui(cap.v,cap.v,1);auto actual=scalar_sum_cap(factor,k->v,cap);if(!equal(actual,target))return std::nullopt;return k;
}
std::optional<Z> clock_barrier(const Clock&clock,const Vector&x,bool pos,const Z& horizon,bool zero,bool initial_known=false){
    if(!clock.warm&&clock.period==1){
        const auto d=dot(clock.drifts[0],x);
        if(initial_known&&!zero&&(pos?mpz_sgn(d.v)>=0:mpz_sgn(d.v)<=0))return std::nullopt;
        const auto a=dot(clock.bases[0],x);
        return zero?scalar_zero(a,d,clock.factor,horizon):scalar_exit(a,d,clock.factor,pos,horizon);
    }
    std::optional<Z> best;
    for(std::size_t r=0;r<clock.period;++r){
        const auto origin=static_cast<unsigned long>(clock.warm+r);if(mpz_cmp_ui(horizon.v,origin)<0)break;
        Z count;mpz_sub_ui(count.v,horizon.v,origin);if(clock.period!=1)mpz_fdiv_q_ui(count.v,count.v,static_cast<unsigned long>(clock.period));
        auto a=dot(clock.bases[r],x),d=dot(clock.drifts[r],x);
        auto k=zero?scalar_zero(a,d,clock.factor,count):scalar_exit(a,d,clock.factor,pos,count);
        if(k){if(clock.period!=1)mpz_mul_ui(k->v,k->v,static_cast<unsigned long>(clock.period));mpz_add_ui(k->v,k->v,origin);if(!best||mpz_cmp(k->v,best->v)<0)best=std::move(*k);}
    }return best;
}
bool clock_value(const Clock&clock,const Vector&x,const Z& at,Z& out){
    if(mpz_cmp_ui(at.v,static_cast<unsigned long>(clock.warm))<0)return false;
    Z k;mpz_sub_ui(k.v,at.v,static_cast<unsigned long>(clock.warm));const auto r=clock.period==1?0:mpz_fdiv_q_ui(k.v,k.v,static_cast<unsigned long>(clock.period));
    auto a=dot(clock.bases[r],x),d=dot(clock.drifts[r],x);if(!nonzero(d)||!nonzero(k)){out=std::move(a);return true;}
    Z s;if(!nonzero(clock.factor))mpz_set_ui(s.v,1);else if(mpz_cmp_ui(clock.factor.v,1)==0)s=k;
    else{
        if(!mpz_fits_ulong_p(k.v))return false;
        numeric_limit::check_power(clock.factor.v,k.v);
        mpz_pow_ui(s.v,clock.factor.v,mpz_get_ui(k.v));mpz_sub_ui(s.v,s.v,1);Z divisor=clock.factor;mpz_sub_ui(divisor.v,divisor.v,1);mpz_divexact(s.v,s.v,divisor.v);
    }
    mpz_addmul(a.v,d.v,s.v);out=std::move(a);return mpz_sgn(out.v)>=0;
}
struct Region {
    Dense matrix;std::vector<Predicate> predicates;std::vector<unsigned char> decisions;
    std::vector<std::shared_ptr<Clock>> clocks,outputs;bool tested=false,failed=false;std::size_t warm=0;
};
void compact_region(Region&region){
    if(region.failed){Dense().swap(region.matrix);std::vector<Predicate>().swap(region.predicates);std::vector<std::shared_ptr<Clock>>().swap(region.clocks);std::vector<std::shared_ptr<Clock>>().swap(region.outputs);}
    else if(region.tested&&!region.warm){Dense().swap(region.matrix);for(auto&predicate:region.predicates)Vector().swap(predicate.form);}
}
bool grouped_clock_outputs(const Region&region,const Vector&origin,const Vector&warm,const Z&at,Vector&out){
    Z count;mpz_sub_ui(count.v,at.v,static_cast<unsigned long>(region.warm));
    if(!nonzero(count)){out=warm;return true;}
    Vector following;if(region.warm)following=matvec(region.matrix,warm);
    const Z*first_factor=nullptr;Z first_sum;std::vector<std::pair<const Z*,Z>> other_sums;
    for(std::size_t j=0;j<out.size();++j){
        Z drift;if(region.warm)mpz_sub(drift.v,following[j].v,warm[j].v);else drift=dot(region.outputs[j]->drifts[0],origin);
        out[j]=warm[j];if(!nonzero(drift))continue;const auto&factor=region.outputs[j]->factor;
        if(!nonzero(factor)){mpz_add(out[j].v,out[j].v,drift.v);}
        else if(mpz_cmp_ui(factor.v,1)==0)mpz_addmul(out[j].v,drift.v,count.v);
        else{
            const Z*sum=first_factor&&equal(factor,*first_factor)?&first_sum:nullptr;
            if(!sum)for(const auto&entry:other_sums)if(equal(factor,*entry.first)){sum=&entry.second;break;}
            if(!sum){if(!mpz_fits_ulong_p(count.v))return false;Z value;numeric_limit::check_power(factor.v,count.v);mpz_pow_ui(value.v,factor.v,mpz_get_ui(count.v));mpz_sub_ui(value.v,value.v,1);Z denominator=factor;mpz_sub_ui(denominator.v,denominator.v,1);mpz_divexact(value.v,value.v,denominator.v);
                if(!first_factor){first_factor=&factor;first_sum=std::move(value);sum=&first_sum;}
                else{other_sums.emplace_back(&factor,std::move(value));sum=&other_sums.back().second;}}
            mpz_addmul(out[j].v,drift.v,sum->v);
        }if(mpz_sgn(out[j].v)<0)return false;
    }return true;
}
Region compile_region(std::size_t n,const std::vector<pid_row>& rows,const Vector* input,
                      const std::vector<unsigned char>* choices,std::size_t phases=1,bool keep_readers=true){
    Region out;out.matrix=identity(n);std::size_t cursor=0;
    auto test=[&](Vector form){if(keep_readers)normalize(form);if(is_zero(form))return false;
        bool pos;if(choices){if(cursor>=choices->size())throw std::invalid_argument("truncated L0 decisions");if((*choices)[cursor]>1)throw std::invalid_argument("nonbinary L0 decision");pos=(*choices)[cursor++]!=0;}
        else pos=dot_sign(form,*input)>0;if(keep_readers){out.predicates.push_back(Predicate{std::move(form),pos});out.decisions.push_back(static_cast<unsigned char>(pos));}return pos;};
    for(std::size_t phase=0;phase<phases;++phase)for(const auto&r:rows){
        bool symbolic_zero=false;for(unsigned j=0;j<r.size[0];++j)if(is_zero(out.matrix[r.variable[0][j]])){symbolic_zero=true;break;}if(symbolic_zero)continue;
        bool enabled=true;for(unsigned j=0;j<r.size[1];++j)if(!test(out.matrix[r.variable[1][j]])){enabled=false;break;}if(!enabled)continue;
        auto source=r.variable[0][0];if(r.size[0]==2&&test(subtract(out.matrix[source],out.matrix[r.variable[0][1]])))source=r.variable[0][1];
        transfer_form(out.matrix,r,source);
    }
    if(choices&&cursor!=choices->size())throw std::invalid_argument("extra L0 decisions");return out;
}
std::size_t region_cost(const Region&r){
    std::size_t cost=256+152*r.predicates.size();
    const auto charge=[&](const Vector& row){
        cost+=64+8*row.size();
        for(const auto& z:row)if(nonzero(z))cost+=32+(mpz_sizeinbase(z.v,2)+7)/8;
    };
    constexpr std::size_t small_rows=8;
    if(r.matrix.size()<4&&r.predicates.size()<=small_rows-r.matrix.size()){
        std::array<const Vector*,small_rows> unique;
        auto end=unique.begin();
        const auto admit=[&](const Vector& row){
            if(std::any_of(unique.begin(),end,[&](const Vector* old){return same_vector(row,*old);}))return;
            *end++=&row;
            charge(row);
        };
        for(const auto& row:r.matrix)admit(row);
        for(const auto& p:r.predicates)admit(p.form);
        return cost;
    }
    std::unordered_set<const Vector*,FormPointerHash,FormPointerEqual> unique;
    unique.reserve(std::min<std::size_t>(32,r.matrix.size()+r.predicates.size()));
    for(const auto& row:r.matrix)unique.insert(&row);
    for(const auto& p:r.predicates)unique.insert(&p.form);
    for(const auto* row:unique)charge(*row);
    return cost;
}
struct BinaryNode {SharedForm form;std::ptrdiff_t child[2]={0,0};};
void wire_u(std::string&out,std::size_t n){while(n>=128){out.push_back(static_cast<char>((n&127)|128));n>>=7;}out.push_back(static_cast<char>(n));}
void wire_small(std::string&out,unsigned tag,std::size_t n){
    out.push_back(static_cast<char>(tag));std::size_t bytes=0;
    for(auto remaining=n;remaining;remaining>>=8)++bytes;
    wire_u(out,bytes);for(std::size_t j=0;j<bytes;++j){out.push_back(static_cast<char>(n&255));n>>=8;}
}
void wire_int(std::string&out,std::size_t n){wire_small(out,1,n);}
void wire_tuple(std::string&out,std::size_t n){out.push_back(3);wire_u(out,n);}
void wire_z(std::string&out,const Z&z){
    const auto sign=mpz_sgn(z.v);
    if(!sign){out.push_back(1);out.push_back(0);return;}
    const unsigned tag=sign<0?2:1;
    if(unit_magnitude(z)){wire_small(out,tag,sign<0?0:1);return;}
    constexpr auto small=std::min<std::uintmax_t>(std::numeric_limits<unsigned long>::max(),
                                                   std::numeric_limits<std::size_t>::max());
    if(mpz_cmpabs_ui(z.v,static_cast<unsigned long>(small))<=0){
        const auto magnitude=static_cast<std::size_t>(mpz_get_ui(z.v));
        wire_small(out,tag,sign<0?magnitude-1:magnitude);return;
    }
    Z negative;mpz_srcptr magnitude=z.v;
    if(sign<0){mpz_neg(negative.v,z.v);mpz_sub_ui(negative.v,negative.v,1);magnitude=negative.v;}
    out.push_back(static_cast<char>(tag));
    auto count=(mpz_sizeinbase(magnitude,2)+7)/8;wire_u(out,count);
    const auto at=out.size();out.resize(at+count);mpz_export(&out[at],nullptr,-1,1,0,0,magnitude);
}
void wire_link(std::string&out,std::ptrdiff_t link){
    if(link>=0)wire_small(out,1,static_cast<std::size_t>(link));
    else wire_small(out,2,static_cast<std::size_t>(-(link+1)));
}
struct WireReader {
    const std::string&data;std::size_t at=0;
    unsigned byte(){if(at==data.size())throw std::invalid_argument("truncated L0 cache");return static_cast<unsigned char>(data[at++]);}
    std::size_t u(){std::size_t value=0,shift=0;for(;;){unsigned b=byte();if(shift>=sizeof(std::size_t)*CHAR_BIT||(static_cast<std::size_t>(b&127)>(std::numeric_limits<std::size_t>::max()>>shift)))throw std::invalid_argument("L0 cache integer overflow");value|=static_cast<std::size_t>(b&127)<<shift;if(b<128){if(shift&&!b)throw std::invalid_argument("noncanonical L0 cache integer");return value;}shift+=7;}}
    std::size_t small_magnitude(std::size_t count){
        if(count>sizeof(std::size_t))throw std::invalid_argument("L0 cache magnitude overflow");
        std::size_t value=0;
        for(std::size_t j=0;j<count;++j){unsigned b=byte();if(j+1==count&&!b)throw std::invalid_argument("noncanonical L0 cache magnitude");value|=static_cast<std::size_t>(b)<<(8*j);}
        return value;
    }
    std::size_t integer(){if(byte()!=1)throw std::invalid_argument("L0 cache expected natural");return small_magnitude(u());}
    std::size_t tuple(){if(byte()!=3)throw std::invalid_argument("L0 cache expected tuple");return u();}
    Z z(){
        const auto tag=byte();if(tag!=1&&tag!=2)throw std::invalid_argument("L0 cache expected integer");
        const auto count=u();if(count>data.size()-at||(count&&static_cast<unsigned char>(data[at+count-1])==0))throw std::invalid_argument("noncanonical or truncated L0 magnitude");
        Z out;
        if(count&&count<=sizeof(unsigned long)){
            unsigned long value=0;
            for(std::size_t j=0;j<count;++j)value|=static_cast<unsigned long>(byte())<<(8*j);
            mpz_set_ui(out.v,value);
        }else if(count){mpz_import(out.v,count,-1,1,0,0,data.data()+at);at+=count;}
        if(tag==2){mpz_add_ui(out.v,out.v,1);mpz_neg(out.v,out.v);}return out;
    }
    std::ptrdiff_t link(){
        const auto tag=byte();if(tag!=1&&tag!=2)throw std::invalid_argument("L0 cache expected integer");
        const auto magnitude=small_magnitude(u());
        constexpr auto max=static_cast<std::size_t>(std::numeric_limits<std::ptrdiff_t>::max());
        if(magnitude>max||(tag==2&&magnitude==max))throw std::invalid_argument("L0 link overflow");
        const auto value=static_cast<std::ptrdiff_t>(magnitude);
        return tag==2?-value-1:value;
    }
    void skip(unsigned depth=0){if(depth>16)throw std::invalid_argument("L0 cache nesting exceeds schema");auto tag=byte();if(!tag)return;if(tag==1||tag==2){auto count=u();if(count>data.size()-at||(count&&static_cast<unsigned char>(data[at+count-1])==0))throw std::invalid_argument("invalid L0 cache magnitude");at+=count;return;}if(tag!=3)throw std::invalid_argument("invalid L0 cache tag");auto count=u();if(count>data.size()-at)throw std::invalid_argument("L0 cache tuple too long");for(std::size_t j=0;j<count;++j)skip(depth+1);}
    std::string subtree(){auto begin=at;skip();return data.substr(begin,at-begin);}
};
#include "l0_calendar_detail.hpp"
void wire_row(std::string&out,const Vector&row){wire_tuple(out,row.size());for(const auto&z:row)wire_z(out,z);}
std::string wire_form(const Vector&row){std::string out;wire_row(out,row);return out;}
template<class Rows> std::string wire_matrix(const Rows&matrix){std::string out;wire_tuple(out,matrix.size());for(const auto&row:matrix)wire_row(out,row);return out;}
std::string wire_clock(const Clock*clock){std::string out;if(!clock){wire_tuple(out,0);return out;}wire_tuple(out,5);wire_int(out,clock->warm);wire_int(out,clock->period);wire_z(out,clock->factor);out+=wire_matrix(clock->bases);out+=wire_matrix(clock->drifts);return out;}
Vector read_form(WireReader&in,std::size_t size,std::size_t bits){if(in.tuple()!=size)throw std::invalid_argument("L0 proof reader width differs");Vector out(size);for(auto&z:out)z=in.z();if(!bounded_bits(out,bits))throw std::invalid_argument("L0 proof reader exceeds bit profile");return out;}
Dense read_matrix(WireReader&in,std::size_t max_width,std::size_t bits){auto n=in.tuple();if(n>max_width)throw std::invalid_argument("L0 proof matrix exceeds width profile");Dense out;out.reserve(n);for(std::size_t j=0;j<n;++j)out.push_back(read_form(in,n,bits));return out;}
template<class Rows> bool clock_identity(const Rows& matrix,const Vector& reader,const Clock& clock){
    const auto n=matrix.size(),q=clock.period;
    if(clock.warm){
        auto warmed=rowmul(reader,matrix);
        for(std::size_t j=1;j<clock.warm;++j)warmed=rowmul(warmed,matrix);
        if(!same_vector(warmed,clock.bases[0]))return false;
    }else if(!same_vector(reader,clock.bases[0]))return false;

    // Propagate the recorded phase bases and differences independently. This
    // verifies the exact identity without replaying the widened second cycle.
    for(std::size_t j=1;j<q;++j){
        if(!same_vector(rowmul(clock.bases[j-1],matrix),clock.bases[j])||
           !same_vector(rowmul(clock.drifts[j-1],matrix),clock.drifts[j]))return false;
    }
    if(!same_vector(subtract(rowmul(clock.bases[q-1],matrix),clock.bases[0]),
                    clock.drifts[0]))return false;
    const auto last=rowmul(clock.drifts[q-1],matrix);
    const auto factor_bits=mpz_sizeinbase(clock.factor.v,2);
    Z product;
    for(std::size_t j=0;j<n;++j){
        const auto& drift=clock.drifts[0][j];
        if(nonzero(drift)&&factor_bits>mpz_sizeinbase(last[j].v,2))return false;
        mpz_mul(product.v,clock.factor.v,drift.v);
        if(!equal(product,last[j]))return false;
    }
    return true;
}
#include "l0_flat_detail.hpp"
#include "l0_linear_detail.hpp"
struct FlatSnapshot {unsigned state=0;ControlLimits profile;std::string profile_wire;std::size_t buffer=0;std::set<std::size_t> scalar,cycles;Z scalar_negative,cycle_negative;};
FlatSnapshot read_flat_snapshot(const std::string&data){
    WireReader in{data};FlatSnapshot out;const auto fields=in.tuple(),state=in.integer();if(state>2||fields!=(state==2?2u:1u))throw std::invalid_argument("invalid flat L0 state");out.state=static_cast<unsigned>(state);
    if(state==2){const auto count=in.tuple(),version=in.integer();if((version!=1&&version!=2&&version!=3)||count!=(version==1?3u:version==2?5u:7u))throw std::invalid_argument("invalid flat L0 snapshot version");auto begin=in.at;if(in.tuple()!=10)throw std::invalid_argument("invalid flat L0 profile");std::array<std::size_t,10> values;for(auto&v:values)v=in.integer();out.profile_wire=data.substr(begin,in.at-begin);
        auto&p=out.profile;p.leaves=values[0];p.queries=values[1];p.pairs=values[2];p.rows=values[3];p.coefficient_bits=values[4];p.cells=values[5];p.work=values[6];p.cached_cones=values[7];p.clock_bits=values[8];p.bytes=values[9];out.buffer=in.integer();
        if(version>=2)for(auto*ids:{&out.scalar,&out.cycles}){auto size=in.tuple();if(size>out.profile.leaves)throw std::invalid_argument("too many flat L0 numeric recipes");for(std::size_t j=0;j<size;++j)if(!ids->insert(in.integer()).second)throw std::invalid_argument("duplicate flat L0 numeric recipe");}
        if(version==3){out.scalar_negative=in.z();out.cycle_negative=in.z();if(mpz_sgn(out.scalar_negative.v)<0||mpz_sgn(out.cycle_negative.v)<0)throw std::invalid_argument("negative flat L0 declined mask");for(auto id:out.scalar)if(bit(out.scalar_negative,id))throw std::invalid_argument("conflicting flat L0 scalar cache states");for(auto id:out.cycles)if(bit(out.cycle_negative,id))throw std::invalid_argument("conflicting flat L0 cycle cache states");}
    }if(in.at!=data.size())throw std::invalid_argument("trailing flat L0 data");return out;
}
std::string write_flat_snapshot(const FlatSnapshot&state){std::string out;wire_tuple(out,state.state==2?2:1);wire_int(out,state.state);if(state.state==2){wire_tuple(out,7);wire_int(out,3);out+=state.profile_wire;wire_int(out,state.buffer);for(const auto*ids:{&state.scalar,&state.cycles}){wire_tuple(out,ids->size());for(auto id:*ids)wire_int(out,id);}wire_z(out,state.scalar_negative);wire_z(out,state.cycle_negative);}return out;}
std::string empty_flat_snapshot(unsigned state){std::string out;wire_tuple(out,1);wire_int(out,state);return out;}
} // namespace

struct ProofTail {
    static constexpr std::size_t stride=32, max_add=32, max_wire=512u<<10, min_wire=4u<<10;
    struct Table {
        std::size_t count=0,start=0,end=0;
        std::vector<std::uint32_t> offsets;
        void note(std::size_t i,std::size_t at){
            if(i%stride==0)offsets.push_back(static_cast<std::uint32_t>(at-start));
        }
        std::optional<std::size_t> id(const std::string& data,const std::string& code)const{
            const std::string_view view(data.data()+start,end-start);
            auto found=view.find(code);
            for(unsigned tries=0;tries<8;++tries){
                if(found==std::string_view::npos)return count;
                // A match inside an integer payload or a nested tuple has no ID.
                const auto bucket=static_cast<std::size_t>(
                    std::upper_bound(offsets.begin(),offsets.end(),found)-offsets.begin()-1);
                WireReader read{data,start+offsets[bucket]};
                const auto at=start+found;
                auto ident=bucket*stride;
                while(read.at<at){read.skip();++ident;}
                if(read.at==at){read.skip();if(read.at==at+code.size())return ident;}
                found=view.find(code,found+1);
            }
            return std::nullopt;
        }
    };
    std::array<Table,4> tables;
    std::string matrix,reader;
    std::size_t bits=0;
};
namespace {
template<class A,class B> int compare_proof_forms(const A& a,const B& b){
    for(std::size_t j=0;j<std::min(a.size(),b.size());++j){auto cmp=mpz_cmp(a[j].v,b[j].v);if(cmp)return cmp;}
    return a.size()<b.size()?-1:a.size()>b.size()?1:0;
}
template<class A,class B> int compare_proof_matrices(const A& a,const B& b){
    for(std::size_t j=0;j<std::min(a.size(),b.size());++j){auto cmp=compare_proof_forms(a[j],b[j]);if(cmp)return cmp;}
    return a.size()<b.size()?-1:a.size()>b.size()?1:0;
}
struct OrderedProof {
    Dense matrix;
    Vector reader;
    std::size_t bits;
    const Clock* clock;
};
bool proof_less(const OrderedProof& a,const OrderedProof& b){
    const auto m=compare_proof_matrices(a.matrix,b.matrix);
    if(m)return m<0;
    const auto r=compare_proof_forms(a.reader,b.reader);
    return r?r<0:a.bits<b.bits;
}
void proof_push(std::vector<OrderedProof>& records,const std::string& matrix_blob,
                const std::string& reader_blob,std::size_t bits,const Clock* clock){
    WireReader mr{matrix_blob};auto matrix=read_matrix(mr,16,1048576);
    WireReader rr{reader_blob};auto reader=read_form(rr,matrix.size(),1048576);
    records.push_back({std::move(matrix),std::move(reader),bits,clock});
}
std::optional<std::string> splice_proof_tail(const std::string& data,const ProofTail& layout,
                                             std::size_t nodes,std::size_t bytes,
                                             std::vector<OrderedProof>& records){
    if(records.empty())return std::nullopt;
    std::sort(records.begin(),records.end(),proof_less);
    WireReader mr{layout.matrix},rr{layout.reader};
    auto last_matrix=read_matrix(mr,16,1048576);
    auto reader=read_form(rr,last_matrix.size(),1048576);
    const auto& first=records.front();
    const auto mcmp=compare_proof_matrices(last_matrix,first.matrix);
    if(mcmp>0)return std::nullopt;
    if(!mcmp){
        const auto rcmp=compare_proof_forms(reader,first.reader);
        if(rcmp>0||(!rcmp&&layout.bits>=first.bits))return std::nullopt;
    }
    std::array<std::vector<std::string>,4> tail;
    constexpr auto missing=std::numeric_limits<std::size_t>::max();
    auto intern=[&](unsigned i,std::string code){
        const auto& table=layout.tables[i];
        auto found=table.id(data,code);
        if(!found)return missing;
        if(*found<table.count)return *found;
        auto existing=std::find(tail[i].begin(),tail[i].end(),code);
        if(existing!=tail[i].end())return table.count+static_cast<std::size_t>(existing-tail[i].begin());
        const auto id=table.count+tail[i].size();
        tail[i].push_back(std::move(code));return id;
    };
    auto form=[&](const Vector& row){return intern(0,wire_form(row));};
    for(const auto& proof:records){
        std::string matrix;wire_tuple(matrix,proof.matrix.size());
        for(const auto& row:proof.matrix){const auto id=form(row);if(id==missing)return std::nullopt;wire_int(matrix,id);}
        const auto mid=intern(1,std::move(matrix)),rid=form(proof.reader);
        if(mid==missing||rid==missing)return std::nullopt;
        std::size_t cid=0;
        if(proof.clock){
            std::string clock;wire_tuple(clock,5);wire_int(clock,proof.clock->warm);
            wire_int(clock,proof.clock->period);wire_z(clock,proof.clock->factor);
            for(const auto* rows:{&proof.clock->bases,&proof.clock->drifts}){
                wire_tuple(clock,rows->size());
                for(const auto& row:*rows){const auto id=form(row);if(id==missing)return std::nullopt;wire_int(clock,id);}
            }
            cid=intern(2,std::move(clock));if(cid==missing)return std::nullopt;++cid;
        }
        std::string row;wire_tuple(row,4);wire_int(row,mid);wire_int(row,rid);wire_int(row,proof.bits);wire_int(row,cid);
        tail[3].push_back(std::move(row));
    }
    std::string result;
    std::size_t capacity=data.size()+16;for(const auto& table:tail)for(const auto& row:table)capacity+=row.size();
    result.reserve(capacity);
    wire_tuple(result,7);wire_int(result,2);wire_int(result,nodes);wire_int(result,bytes);
    for(unsigned i=0;i<4;++i){
        const auto& table=layout.tables[i];
        wire_tuple(result,table.count+tail[i].size());
        result.append(data,table.start,table.end-table.start);
        for(const auto& row:tail[i])result+=row;
    }
    return result;
}
} // namespace

namespace {
class RejectedClocks {
    struct Entry {
        std::string matrix,reader;
        std::size_t bits,cost,hash;
        Entry* next=nullptr;
    };
    struct Index {
        std::list<Entry> order;
        std::array<Entry*,8> buckets{};
        std::size_t used=0;
    };
    std::unique_ptr<Index> index;
    static constexpr auto header=sizeof(Index)+2*sizeof(void*);
    static constexpr auto entry_overhead=sizeof(Entry)+4*sizeof(void*);
public:
    bool needs_hash()const noexcept{return index&&index->order.size()>1;}
    std::size_t bytes()const noexcept{return index?header+index->used:0;}
    template<class MatrixKey,class ReaderKey>
    bool contains(std::size_t hash,const MatrixKey& matrix,const ReaderKey& reader,std::size_t bits)const{
        if(!index)return false;
        const auto matches=[&](const Entry& entry){
            return entry.bits==bits&&entry.reader==reader()&&entry.matrix==matrix();
        };
        if(index->order.size()==1)return matches(index->order.front());
        for(auto* entry=index->buckets[hash%index->buckets.size()];entry;entry=entry->next){
            if(entry->hash==hash&&matches(*entry))return true;
        }
        return false;
    }
    void remember(std::size_t hash,const std::string& matrix,const std::string& reader,std::size_t bits,
                  std::size_t positive_limit){
        const auto limit=std::min<std::size_t>(32u<<10,positive_limit/16);
        constexpr auto overhead=header+entry_overhead;
        if(overhead>limit||matrix.size()>limit-overhead||reader.size()>limit-overhead-matrix.size())return;
        Entry entry{matrix,reader,bits,0,hash};
        entry.cost=entry_overhead+entry.matrix.capacity()+entry.reader.capacity()+2;
        if(entry.cost>limit-header)return;
        if(!index)index=std::make_unique<Index>();
        auto& bucket=index->buckets[hash%index->buckets.size()];
        entry.next=bucket;
        index->order.push_back(std::move(entry));
        bucket=&index->order.back();
        index->used+=bucket->cost;
        while(index->used>limit-header||index->order.size()>32){
            auto& old=index->order.front();
            auto** link=&index->buckets[old.hash%index->buckets.size()];
            while(*link!=&old)link=&(*link)->next;
            *link=old.next;
            index->used-=old.cost;
            index->order.pop_front();
        }
    }
};
}

struct Ledger::Impl {
    std::size_t max_nodes,max_bytes,nodes=0,bytes=0,date_cache_bytes=0;
    std::map<std::string,std::size_t,std::less<>> matrices;std::vector<const std::string*> matrix_blobs;
    using Key=std::tuple<std::size_t,std::string,std::size_t>;
    using Proofs=std::map<Key,std::shared_ptr<Clock>,std::less<>>;
    Proofs proofs;
    std::vector<const Proofs::value_type*> proof_order;
    SharedFormPool forms;
    SharedClockPool clocks;
    RejectedClocks rejected_clocks;
    std::shared_ptr<const Impl> parent;
    bool frozen=false;
    Impl(std::size_t n,std::size_t b):max_nodes(n),max_bytes(b){}
    void attach(std::shared_ptr<const Impl> base){
        nodes=base->nodes;
        bytes=base->bytes;
        forms.attach(base->forms);
        clocks.attach(base->clocks);
        parent=std::move(base);
    }
    bool reserve(std::size_t n,std::size_t b){if(frozen||nodes>max_nodes||n>max_nodes-nodes||bytes>max_bytes||b>max_bytes-bytes)return false;nodes+=n;bytes+=b;return true;}
    bool reserve_date(std::size_t size){
        const auto limit=std::min<std::size_t>(max_bytes,128u<<10);
        if(frozen||date_cache_bytes>limit||size>limit-date_cache_bytes)return false;
        date_cache_bytes+=size;
        return true;
    }
    void prepare_proofs(std::size_t count){
        const auto size=proof_order.size();
        if(count<=proof_order.capacity()-size)return;
        const auto room=proof_order.max_size()-size;
        if(count>room)throw std::length_error("too many global L0 proofs");
        proof_order.reserve(size+std::min(room,std::max(count,proof_order.capacity())));
    }
    const std::shared_ptr<Clock>*find(std::string_view matrix,std::string_view reader,std::size_t bits)const{
        const auto m=matrices.find(matrix);
        if(m!=matrices.end()){
            const auto hit=proofs.find(std::make_tuple(m->second,reader,bits));
            if(hit!=proofs.end())return &hit->second;
        }
        return parent?parent->find(matrix,reader,bits):nullptr;
    }
    bool admit(std::string_view matrix,std::string_view reader,std::size_t bits,std::shared_ptr<Clock> clock,std::size_t cost,bool reused=false){
        if(find(matrix,reader,bits))return true;
        prepare_proofs(1);
        if(!reserve(0,cost))return false;
        if(reused)clocks.intern_validated(clock,forms);
        else clocks.intern(clock,forms);
        auto m=matrices.find(matrix);
        if(m==matrices.end()){auto id=matrices.size();m=matrices.emplace(matrix,id).first;matrix_blobs.push_back(&m->first);}
        auto admitted=proofs.emplace(Key(m->second,reader,bits),std::move(clock));
        proof_order.push_back(&*admitted.first);
        return true;
    }
};
Ledger::Ledger(std::size_t n,std::size_t b):impl(std::make_shared<Impl>(n,b)){}
bool Ledger::reserve(std::size_t n,std::size_t b){return impl->reserve(n,b);}
std::size_t Ledger::nodes()const{return impl->nodes;}std::size_t Ledger::bytes()const{return impl->bytes;}
std::size_t Ledger::rejected_clock_bytes()const{return impl->rejected_clocks.bytes();}
std::size_t Ledger::max_nodes()const{return impl->max_nodes;}std::size_t Ledger::max_bytes()const{return impl->max_bytes;}
std::size_t Ledger::base_bytes()const{return impl->parent?impl->parent->bytes:0;}
bool Ledger::has_shared_base()const{return bool(impl->parent);}
std::size_t Ledger::local_proof_count()const{return impl->proof_order.size();}
std::shared_ptr<const Ledger> Ledger::validated_base(const std::string& data,std::size_t nodes,std::size_t bytes,const Ledger* prior){
    auto base=std::make_shared<Ledger>(nodes,bytes);
    if(!data.empty()){
        base->restore_state(data,true,prior&&prior->impl->frozen&&prior->max_nodes()==nodes&&
                             prior->max_bytes()==bytes?prior->impl.get():nullptr);
        if(base->max_nodes()!=nodes||base->max_bytes()!=bytes)
            throw std::invalid_argument("conflicting L0 global ledger profile");
    }
    base->impl->frozen=true;
    return base;
}
std::shared_ptr<Ledger> Ledger::mount()const{
    if(!impl->frozen)throw std::logic_error("L0 ledger base is not frozen");
    auto mounted=std::make_shared<Ledger>(max_nodes(),max_bytes());
    mounted->impl->attach(impl);
    return mounted;
}
std::string Ledger::export_state()const{return export_proofs(true,0);}
std::string Ledger::export_local_state(std::size_t since)const{return export_proofs(false,since);}
std::string Ledger::export_proofs(bool include_base,std::size_t since)const{
    struct Record {Dense matrix;Vector reader;std::size_t bits;const Clock*clock;std::string_view matrix_blob;};
    if(since>impl->proof_order.size())throw std::logic_error("invalid L0 proof checkpoint");
    std::vector<Record> records;
    records.reserve(impl->proof_order.size()-since);
    for(auto* owner=static_cast<const Impl*>(impl.get());owner;owner=include_base?owner->parent.get():nullptr){
        for(auto i=since;i<owner->proof_order.size();++i){
            const auto& entry=*owner->proof_order[i];
            const auto& matrix_blob=*owner->matrix_blobs[std::get<0>(entry.first)];
            const auto& reader_blob=std::get<1>(entry.first);
            WireReader mr{matrix_blob};auto matrix=read_matrix(mr,16,1048576);
            WireReader rr{reader_blob};auto reader=read_form(rr,matrix.size(),1048576);
            records.push_back(Record{std::move(matrix),std::move(reader),std::get<2>(entry.first),entry.second.get(),matrix_blob});
        }
        since=0;
    }
    auto form_compare=[](const Vector&a,const Vector&b){for(std::size_t j=0;j<std::min(a.size(),b.size());++j){auto value=mpz_cmp(a[j].v,b[j].v);if(value)return value;}return a.size()<b.size()?-1:a.size()>b.size()?1:0;};
    std::sort(records.begin(),records.end(),[&](const Record&a,const Record&b){for(std::size_t j=0;j<std::min(a.matrix.size(),b.matrix.size());++j){auto value=form_compare(a.matrix[j],b.matrix[j]);if(value)return value<0;}if(a.matrix.size()!=b.matrix.size())return a.matrix.size()<b.matrix.size();auto value=form_compare(a.reader,b.reader);return value?value<0:a.bits<b.bits;});
    std::unordered_map<const Vector*,std::size_t,FormPointerHash,FormPointerEqual> form_ids;
    std::map<std::string,std::size_t> clock_ids;
    std::map<std::string_view,std::size_t> matrix_ids;
    std::vector<std::string> forms,matrices,clocks,packed;
    auto form_id=[&](const Vector&row){
        const auto hit=form_ids.try_emplace(&row,forms.size());
        if(hit.second)forms.push_back(wire_form(row));
        return hit.first->second;
    };
    for(const auto&record:records){std::size_t mid,cid=0;auto mhit=matrix_ids.find(record.matrix_blob);
        if(mhit!=matrix_ids.end())mid=mhit->second;else{mid=matrices.size();std::string blob;wire_tuple(blob,record.matrix.size());for(const auto&row:record.matrix)wire_int(blob,form_id(row));matrix_ids.emplace(record.matrix_blob,mid);matrices.push_back(std::move(blob));}
        const auto rid=form_id(record.reader);
        if(record.clock){auto key=wire_clock(record.clock);auto hit=clock_ids.find(key);if(hit!=clock_ids.end())cid=hit->second;else{cid=clocks.size()+1;std::string blob;wire_tuple(blob,5);wire_int(blob,record.clock->warm);wire_int(blob,record.clock->period);wire_z(blob,record.clock->factor);for(const auto*rows:{&record.clock->bases,&record.clock->drifts}){wire_tuple(blob,rows->size());for(const auto&row:*rows)wire_int(blob,form_id(row));}clock_ids.emplace(std::move(key),cid);clocks.push_back(std::move(blob));}}
        std::string blob;wire_tuple(blob,4);wire_int(blob,mid);wire_int(blob,rid);wire_int(blob,record.bits);wire_int(blob,cid);packed.push_back(std::move(blob));
    }
    std::string out;wire_tuple(out,7);wire_int(out,2);wire_int(out,impl->max_nodes);wire_int(out,impl->max_bytes);
    for(const auto*table:{&forms,&matrices,&clocks,&packed}){wire_tuple(out,table->size());for(const auto&blob:*table)out+=blob;}return out;
}
void Ledger::import_state(const std::string&data){restore_state(data,true);}
void Ledger::restore_state(const std::string&data,bool verify,const Impl* prior,ProofTail* layout){
    if(impl->parent||impl->frozen||impl->nodes||impl->bytes||!impl->proofs.empty())throw std::invalid_argument("L0 global proof restore requires empty ledger");WireReader in{data};const auto fields=in.tuple(),version=in.integer();if((version!=1&&version!=2)||fields!=(version==1?4u:7u))throw std::invalid_argument("invalid L0 global proof header");auto max_nodes=in.integer(),max_bytes=in.integer();auto loaded=std::make_shared<Impl>(max_nodes,max_bytes);
    if(prior&&(max_nodes!=prior->max_nodes||max_bytes!=prior->max_bytes))prior=nullptr;
    if(version!=2||data.size()<ProofTail::min_wire||data.size()>ProofTail::max_wire)layout=nullptr;
    auto section=[&](unsigned i,std::size_t count){
        if(layout){auto& table=layout->tables[i];table.count=count;table.start=in.at;}
    };
    auto mark=[&](unsigned i,std::size_t index){if(layout)layout->tables[i].note(index,in.at);};
    auto end_section=[&](unsigned i){if(layout)layout->tables[i].end=in.at;};
    auto install=[&](const auto&matrix,const Vector&reader,std::string_view matrix_blob,
                     std::string_view reader_blob,std::size_t bits,const std::shared_ptr<Clock>&clock){
        if(bits>1048576||reader.size()!=matrix.size())throw std::invalid_argument("invalid global L0 proof profile");
        if(clock){const auto q=clock->period;if((clock->warm&&clock->warm!=matrix.size())||!(q==1||q==2||q==3||q==4||q==6||q==8||q==12)||mpz_sgn(clock->factor.v)<0||clock->bases.size()!=q||clock->drifts.size()!=q)throw std::invalid_argument("invalid global L0 clock dimensions");for(const auto*rows:{&clock->bases,&clock->drifts})for(const auto&row:*rows)if(row.size()!=matrix.size()||!bounded_bits(row,1048576))throw std::invalid_argument("invalid global L0 clock form");}
        const auto* known=prior?prior->find(matrix_blob,reader_blob,bits):nullptr;
        const bool reused=known&&SharedClockPool::same(*known,clock);
        if(verify&&!reused){if(clock){if(!clock_identity(matrix,reader,*clock))throw std::invalid_argument("global clock identity fails");}
            else if(certify_clock(matrix,reader,bits))throw std::invalid_argument("global negative clock record is false");}
        if(loaded->find(matrix_blob,reader_blob,bits)||!loaded->admit(matrix_blob,reader_blob,bits,reused?*known:clock,proof_cost(clock.get(),reader),reused))throw std::invalid_argument("duplicate or oversized global L0 proof");
    };
    if(version==1){const auto count=in.tuple();if(count>data.size()/8)throw std::invalid_argument("too many L0 global proofs");
        for(std::size_t j=0;j<count;++j){if(in.tuple()!=4)throw std::invalid_argument("invalid global L0 proof record");auto matrix_blob=in.subtree(),reader_blob=in.subtree();auto bits=in.integer();if(bits>1048576)throw std::invalid_argument("invalid global L0 proof bit profile");WireReader mr{matrix_blob};auto matrix=read_matrix(mr,16,1048576);WireReader rr{reader_blob};auto reader=read_form(rr,matrix.size(),1048576);
            std::shared_ptr<Clock> clock;auto count_fields=in.tuple();if(count_fields){if(count_fields!=5)throw std::invalid_argument("invalid global clock record");clock=std::make_shared<Clock>();clock->warm=in.integer();clock->period=in.integer();clock->factor=in.z();auto q=in.tuple();if(q!=clock->period||!q||q>12)throw std::invalid_argument("invalid global clock bases");clock->bases.reserve(q);clock->drifts.reserve(q);for(std::size_t k=0;k<q;++k)clock->bases.push_back(read_form(in,matrix.size(),1048576));if(in.tuple()!=q)throw std::invalid_argument("invalid global clock drifts");for(std::size_t k=0;k<q;++k)clock->drifts.push_back(read_form(in,matrix.size(),1048576));}
            install(matrix,reader,wire_matrix(matrix),wire_form(reader),bits,clock);
        }
    }else{
        std::vector<SharedForm> forms;std::vector<unsigned char> used_forms;std::set<std::string> unique_matrices,unique_clocks;
        std::set<std::string_view> unique_forms;
        std::vector<std::string_view> form_blobs;
        std::vector<const std::string*> matrix_blobs;
        auto count=in.tuple();if(count>data.size()/2)throw std::invalid_argument("too many global L0 forms");forms.reserve(count);used_forms.resize(count,0);
        form_blobs.reserve(count);section(0,count);
        for(std::size_t j=0;j<count;++j){mark(0,j);const auto begin=in.at;auto width=in.tuple();if(width>16)throw std::invalid_argument("global L0 form exceeds width profile");Vector row(width);for(auto&z:row)z=in.z();if(!bounded_bits(row,1048576))throw std::invalid_argument("global L0 form exceeds bit profile");
            const std::string_view blob(data.data()+begin,in.at-begin);
            if(!unique_forms.insert(blob).second)throw std::invalid_argument("duplicate global L0 form");
            form_blobs.push_back(blob);
            forms.push_back(prior?prior->forms.lookup_or_move(row):SharedForm(std::move(row)));
        }
        end_section(0);
        auto form_ref=[&]()->std::size_t{auto id=in.integer();if(id>=forms.size())throw std::invalid_argument("invalid global L0 form reference");used_forms[id]=1;return id;};
        using MatrixView=std::vector<SharedForm>;
        std::vector<MatrixView> matrices;std::vector<unsigned char> used_matrices;
        count=in.tuple();if(count>data.size()/2)throw std::invalid_argument("too many global L0 matrices");matrices.reserve(count);used_matrices.resize(count,0);
        matrix_blobs.reserve(count);section(1,count);
        for(std::size_t j=0;j<count;++j){mark(1,j);auto width=in.tuple();if(width>16)throw std::invalid_argument("global L0 matrix exceeds width profile");MatrixView matrix;matrix.reserve(width);std::string blob;wire_tuple(blob,width);
            for(std::size_t k=0;k<width;++k){auto id=form_ref();if(forms[id].size()!=width)throw std::invalid_argument("global L0 matrix dimensions differ");matrix.push_back(forms[id]);blob+=form_blobs[id];}
            const auto entry=unique_matrices.emplace(std::move(blob));
            if(!entry.second)throw std::invalid_argument("duplicate global L0 matrix");
            matrix_blobs.push_back(&*entry.first);
            matrices.push_back(std::move(matrix));
        }
        end_section(1);
        std::vector<std::shared_ptr<Clock>> clocks;std::vector<unsigned char> used_clocks;
        count=in.tuple();if(count>data.size()/2)throw std::invalid_argument("too many global L0 clocks");clocks.reserve(count);used_clocks.resize(count,0);section(2,count);
        for(std::size_t j=0;j<count;++j){mark(2,j);if(in.tuple()!=5)throw std::invalid_argument("invalid global L0 clock table");auto clock=std::make_shared<Clock>();clock->warm=in.integer();clock->period=in.integer();clock->factor=in.z();
            for(auto*rows:{&clock->bases,&clock->drifts}){auto q=in.tuple();if(q!=clock->period||!(q==1||q==2||q==3||q==4||q==6||q==8||q==12))throw std::invalid_argument("invalid global L0 clock period");rows->reserve(q);for(std::size_t k=0;k<q;++k)rows->push_back(forms[form_ref()]);}
            auto width=clock->bases[0].size();if((clock->warm&&clock->warm!=width)||mpz_sgn(clock->factor.v)<0)throw std::invalid_argument("invalid global L0 clock parameters");for(const auto*rows:{&clock->bases,&clock->drifts})for(const auto&row:*rows)if(row.size()!=width)throw std::invalid_argument("global L0 clock dimensions differ");
            if(!unique_clocks.insert(wire_clock(clock.get())).second)throw std::invalid_argument("duplicate global L0 clock");clocks.push_back(std::move(clock));
        }
        end_section(2);
        count=in.tuple();if(count>data.size()/8)throw std::invalid_argument("too many global L0 proof records");
        section(3,count);
        std::size_t next_form=0,next_matrix=0,next_clock=1,last_mid=0,last_rid=0,last_bits=0;
        WireReader matrix_ids{data,layout?layout->tables[1].start:0},
                   clock_ids{data,layout?layout->tables[2].start:0};
        auto note_form=[&](std::size_t id){
            if(id>next_form){layout=nullptr;return;}
            if(id==next_form)++next_form;
        };
        // The v2 writer assigns table IDs on first use in sorted key order.
        auto visit_record=[&](std::size_t j,std::size_t mid,std::size_t rid,std::size_t bits,std::size_t cid){
            if(mid>next_matrix||cid>next_clock){layout=nullptr;return;}
            if(j){
                const auto cmp=mid==last_mid?0:compare_proof_matrices(matrices[last_mid],matrices[mid]);
                if(cmp>0){layout=nullptr;return;}
                if(!cmp){
                    const auto rcmp=compare_proof_forms(forms[last_rid],forms[rid]);
                    if(rcmp>0||(!rcmp&&bits<=last_bits)){layout=nullptr;return;}
                }
            }
            if(mid==next_matrix){
                ++next_matrix;
                auto n=matrix_ids.tuple();
                for(std::size_t i=0;i<n;++i)note_form(matrix_ids.integer());
            }
            note_form(rid);
            if(cid==next_clock){
                ++next_clock;
                clock_ids.tuple();clock_ids.integer();clock_ids.integer();clock_ids.skip();
                for(unsigned k=0;k<2;++k){
                    auto n=clock_ids.tuple();
                    for(std::size_t i=0;i<n;++i)note_form(clock_ids.integer());
                }
            }
            last_mid=mid;last_rid=rid;last_bits=bits;
        };
        for(std::size_t j=0;j<count;++j){if(in.tuple()!=4)throw std::invalid_argument("invalid global L0 proof record");auto mid=in.integer(),rid=form_ref(),bits=in.integer(),cid=in.integer();if(mid>=matrices.size()||cid>clocks.size())throw std::invalid_argument("invalid global L0 proof reference");used_matrices[mid]=1;std::shared_ptr<Clock> clock;if(cid){clock=clocks[cid-1];used_clocks[cid-1]=1;}install(matrices[mid],forms[rid],*matrix_blobs[mid],form_blobs[rid],bits,clock);if(layout)visit_record(j,mid,rid,bits,cid);}
        for(const auto*used:{&used_forms,&used_matrices,&used_clocks})if(std::find(used->begin(),used->end(),0)!=used->end())throw std::invalid_argument("unused global L0 proof table entry");
        if(layout&&count){
            end_section(3);layout->matrix=*matrix_blobs[last_mid];layout->reader=form_blobs[last_rid];layout->bits=last_bits;
        }
    }
    if(in.at!=data.size())throw std::invalid_argument("trailing global L0 proof data");impl=std::move(loaded);
}
std::string Ledger::merge_states(const std::string&left,const std::string&right){
    Ledger a,b;ProofTail layout;
    b.restore_state(right,false);
    const auto additions=b.local_proof_count();
    a.restore_state(left,false,nullptr,additions&&additions<=ProofTail::max_add?&layout:nullptr);
    const auto nodes=std::max(a.max_nodes(),b.max_nodes()),bytes=std::max(a.max_bytes(),b.max_bytes());
    if(!layout.matrix.empty()&&b.bytes()<=bytes-a.bytes()){
        std::vector<OrderedProof> records;
        records.reserve(additions);
        for(const auto* entry:b.impl->proof_order)
            proof_push(records,*b.impl->matrix_blobs[std::get<0>(entry->first)],
                       std::get<1>(entry->first),std::get<2>(entry->first),entry->second.get());
        if(auto spliced=splice_proof_tail(left,layout,nodes,bytes,records))return std::move(*spliced);
    }
    Ledger result(nodes,bytes);
    for(const auto*source:{a.impl.get(),b.impl.get()})for(const auto&entry:source->proofs){
        const auto&matrix=*source->matrix_blobs[std::get<0>(entry.first)];const auto&reader=std::get<1>(entry.first);const auto bits=std::get<2>(entry.first);auto previous=result.impl->find(matrix,reader,bits);
        if(previous){if(wire_clock(previous->get())!=wire_clock(entry.second.get()))throw std::invalid_argument("conflicting global L0 clock proofs");continue;}
        WireReader mr{matrix};auto dense=read_matrix(mr,16,1048576);WireReader rr{reader};auto row=read_form(rr,dense.size(),1048576);
        if(!result.impl->admit(matrix,reader,bits,entry.second,proof_cost(entry.second.get(),row)))throw std::invalid_argument("merged global L0 proofs exceed memory profile");
    }
    return result.export_state();
}

namespace {
/* Clipped nonnegative lower readers, one bit per requested output.  Reverse
   D0 transfer is exact before clipping; a delta can retain two coefficients
   only when its outputs supply both.  With a single unit, prefer bank b for
   its own reader and bank a otherwise.  Thus a diagonal bit proves x'[j]>=x[j]
   for every input and every enabled/disabled guard. */
std::uint64_t lower_monotone_bits(std::size_t n,const std::vector<pid_row>&rows){
    if(n>64)throw std::invalid_argument("clipped lower-reader width exceeds64");
    std::array<std::uint64_t,64> columns{};for(std::size_t j=0;j<n;++j)columns[j]=UINT64_C(1)<<j;
    for(auto pc=rows.size();pc>0;--pc){const auto&r=rows[pc-1];std::uint64_t x=0,y=0;
        if(r.size[2])x=columns[r.variable[2][0]];if(r.size[2]==2)y=columns[r.variable[2][1]];
        const auto a=r.variable[0][0];
        if(r.size[0]==1){if(r.size[1])columns[a]&=x|y;else columns[a]=x|y;}
        else{const auto b=r.variable[0][1];const auto old_a=columns[a],old_b=columns[b],two=x&y,one=x^y,priority=UINT64_C(1)<<b;
            columns[a]=old_a&(two|(one&(~old_b|~priority)));
            columns[b]=old_b&(two|(one&(~old_a|priority)));
        }
    }
    std::uint64_t proved=0;for(std::size_t j=0;j<n;++j)proved|=columns[j]&(UINT64_C(1)<<j);return proved;

}
bool same_read_core(const std::vector<pid_row>&rows,const std::vector<unsigned char>&consumed,const Vector&a,const Vector&b){
    for(const auto&r:rows){for(unsigned j=0;j<r.size[0];++j){const auto v=r.variable[0][j];if(!equal(a[v],b[v]))return false;}for(unsigned j=0;j<r.size[1];++j){const auto v=r.variable[1][j];if(!consumed[v]&&nonzero(a[v])!=nonzero(b[v]))return false;}}return true;
}
bool same_read_core64(const std::vector<pid_row>&rows,const std::vector<unsigned char>&consumed,const std::vector<std::uint64_t>&a,const std::vector<std::uint64_t>&b){
    for(const auto&r:rows){for(unsigned j=0;j<r.size[0];++j){const auto v=r.variable[0][j];if(a[v]!=b[v])return false;}for(unsigned j=0;j<r.size[1];++j){const auto v=r.variable[1][j];if(!consumed[v]&&(a[v]!=0)!=(b[v]!=0))return false;}}return true;
}
// A positive integral scale on every consumed value repeats the observed
// original-PC trace; exterior guards need only retain their positivity.
bool expanding_core_ray(const std::vector<pid_row>&rows,const std::vector<unsigned char>&consumed,const Vector&previous,const std::vector<std::uint64_t>&small_previous,bool was_small,const Vector&current){
    if(!was_small){bool any=false;for(const auto&r:rows){for(unsigned j=0;j<r.size[0];++j){const auto v=r.variable[0][j];if(!nonzero(previous[v])){if(nonzero(current[v]))return false;}else{if(mpz_cmp(current[v].v,previous[v].v)<=0)return false;any=true;}}
            for(unsigned j=0;j<r.size[1];++j){const auto v=r.variable[1][j];if(!consumed[v]&&nonzero(previous[v])!=nonzero(current[v]))return false;}}if(!any)return false;}
    Z factor,remainder;std::optional<Z> temporary;if(was_small)temporary.emplace();bool pivot=false;
    for(const auto&r:rows){for(unsigned j=0;j<r.size[0];++j){const auto v=r.variable[0][j];if(was_small)set_u64(*temporary,small_previous[v]);const auto&value=was_small?*temporary:previous[v];
            if(!nonzero(value)){if(was_small&&nonzero(current[v]))return false;continue;}if(was_small&&mpz_cmp(current[v].v,value.v)<=0)return false;
            if(!pivot){mpz_tdiv_qr(factor.v,remainder.v,current[v].v,value.v);if(nonzero(remainder)||mpz_cmp_ui(factor.v,2)<0)return false;pivot=true;}
            else{mpz_mul(remainder.v,factor.v,value.v);if(!equal(remainder,current[v]))return false;}}
        if(was_small)for(unsigned j=0;j<r.size[1];++j){const auto v=r.variable[1][j];if(!consumed[v]&&(small_previous[v]!=0)!=nonzero(current[v]))return false;}
    }return pivot;
}
// A repeated consumed core and external guard flags repeat the PC policy.
// Other variables only accumulate, so their increment D repeats per cycle.
void emit_cycles(Vector&x,const Vector&previous,std::vector<std::uint64_t>&small_x,const std::vector<std::uint64_t>&small_previous,bool&small,const std::vector<unsigned char>&consumed,mpz_srcptr skipped,mpz_srcptr period){
    Z loops;mpz_divexact(loops.v,skipped,period);
    if(small){for(std::size_t j=0;j<x.size();++j)set_u64(x[j],small_x[j]);
        for(std::size_t j=0;j<x.size();++j)if(!consumed[j]){if(small_x[j]<small_previous[j])throw std::logic_error("unconsumed cycle output decreased");Z amount;set_u64(amount,small_x[j]-small_previous[j]);mpz_addmul(x[j].v,amount.v,loops.v);}small=false;small_x.clear();
    }else for(std::size_t j=0;j<x.size();++j)if(!consumed[j]){Z amount;mpz_sub(amount.v,x[j].v,previous[j].v);if(mpz_sgn(amount.v)<0)throw std::logic_error("unconsumed cycle output decreased");mpz_addmul(x[j].v,amount.v,loops.v);}
}
}
struct Program::Impl {
    std::size_t n;std::vector<pid_row> original;Limits limits;Statistics stats;
    std::variant<std::vector<Packed<std::uint8_t>>,std::vector<Packed<std::uint16_t>>,
                 std::vector<Packed<std::uint32_t>>,std::vector<Packed<std::size_t>>> packed;
    Certificate proof;
    std::shared_ptr<Ledger> ledger;
    std::unique_ptr<SharedFormPool> local_forms;
    std::unique_ptr<SharedClockPool> local_clocks;
    bool has_delta=false,may_grow=false;
    // Zero: not yet needed. All ones: no strict numeric reduction.
    std::uint64_t delta_slice=0;
    static constexpr unsigned char cleared_at_boundary=8;
    std::vector<unsigned char> consumed;
    unsigned proof_method=1, dynamic_seen=0;
    unsigned char dynamic_ray_prefix=0,dynamic_ray_period=0;
    unsigned char long_state_dynamic=0;
    std::uint64_t dates_sampled=0,dates_prefer_dynamic=0;
    static constexpr unsigned char no_dynamic_hint=65;
    std::array<unsigned char,2> dynamic_hint{{no_dynamic_hint,no_dynamic_hint}};
    bool proof_classified=false;
    std::vector<BinaryNode> nodes;std::vector<Region> leaves;
    std::vector<std::ptrdiff_t> blocked;
    struct LocalProofs {
        struct Matrix {std::size_t id;std::vector<SharedForm> rows;};
        struct Reader {std::size_t matrix;SharedForm form;std::shared_ptr<Clock> clock;};
        std::unordered_multimap<std::size_t,Matrix> matrices;
        std::unordered_multimap<std::size_t,Reader> clocks;

        std::optional<std::size_t> find_matrix(std::size_t hash,const Dense& matrix)const{
            const auto range=matrices.equal_range(hash);
            for(auto it=range.first;it!=range.second;++it){
                const auto& saved=it->second;
                if(std::equal(matrix.begin(),matrix.end(),saved.rows.begin(),saved.rows.end(),
                              [](const Vector& row,const SharedForm& old){return same_vector(row,old);}))
                    return saved.id;
            }
            return std::nullopt;
        }
        std::size_t add_matrix(std::size_t hash,const Dense& matrix,SharedFormPool& forms){
            Matrix saved{matrices.size(),{}};
            saved.rows.reserve(matrix.size());
            for(const auto& row:matrix)saved.rows.push_back(forms.intern_copy(row));
            const auto id=saved.id;
            matrices.emplace(hash,std::move(saved));
            return id;
        }
        std::shared_ptr<Clock> find_clock(std::size_t matrix,const Vector& form,std::size_t hash)const{
            hash_part(hash,matrix);
            const auto range=clocks.equal_range(hash);
            for(auto it=range.first;it!=range.second;++it){
                const auto& saved=it->second;
                if(saved.matrix==matrix&&same_vector(saved.form,form))return saved.clock;
            }
            return {};
        }
        void add_clock(std::size_t matrix,const Vector& form,std::size_t hash,
                       std::shared_ptr<Clock> clock,SharedFormPool& forms){
            hash_part(hash,matrix);
            clocks.emplace(hash,Reader{matrix,forms.intern_copy(form),std::move(clock)});
        }
    };
    std::unique_ptr<LocalProofs> local_proofs;
    RejectedClocks rejected_clocks;
    std::unique_ptr<std::unordered_set<const std::shared_ptr<Clock>*>> charged_proofs;
    std::size_t shared_proof_bytes=0;
    using CalKey=std::tuple<std::string,std::size_t,std::size_t>;
    using CalRoot=std::tuple<Z,std::size_t,std::size_t>;
    struct CalRootLess {
        using is_transparent=void;
        static mpz_srcptr number(const Z& mask){return mask.v;}
        static mpz_srcptr number(mpz_srcptr mask){return mask;}
        template<class A,class B> bool operator()(const A& a,const B& b)const{
            const auto cmp=mpz_cmp(number(std::get<0>(a)),number(std::get<0>(b)));
            return cmp?cmp<0:std::tie(std::get<1>(a),std::get<2>(a))<std::tie(std::get<1>(b),std::get<2>(b));
        }
    };
    using CalRoots=std::map<CalRoot,std::ptrdiff_t,CalRootLess>;
    static CalKey wire_cal_key(const CalRoot& root){
        return {std::get<0>(root).str(),std::get<1>(root),std::get<2>(root)};
    }
    static std::vector<std::pair<CalKey,const CalRoots::value_type*>> ordered_cal_roots(const CalRoots& roots){
        std::vector<std::pair<CalKey,const CalRoots::value_type*>> order;
        order.reserve(roots.size());
        for(const auto& entry:roots)order.emplace_back(wire_cal_key(entry.first),&entry);
        // Keep the previous decimal ordering for snapshots and restore replay.
        std::sort(order.begin(),order.end(),[](const auto& a,const auto& b){return a.first<b.first;});
        return order;
    }
    std::vector<BinaryNode> cal_nodes;
    std::vector<CalWord> cal_records;std::size_t cal_bytes=0;
    std::size_t cal_extra_nodes=0;
    struct SharedWord {std::size_t id;std::shared_ptr<CalData> data;};
    struct SharedWordHash {std::size_t operator()(const SharedWord&word)const noexcept{return hash_cal_data(*word.data);}};
    struct SharedWordEqual {bool operator()(const SharedWord&a,const SharedWord&b)const{return a.data==b.data||same_cal_data(*a.data,*b.data);}};
    struct SharedEpoch {std::size_t representative;std::shared_ptr<EpochMap> data;};
    struct CalendarIndex {
        CalRoots roots;
        std::unordered_set<SharedWord,SharedWordHash,SharedWordEqual> words;
        std::map<std::pair<std::size_t,std::size_t>,SharedEpoch> groups;
    };
    std::unique_ptr<CalendarIndex> cal_index;
    std::size_t cal_root_count()const{return cal_index?cal_index->roots.size():0;}
    std::string flat_state;
    std::shared_ptr<FlatCooked> flat;
    bool flat_attempted=false;
    std::shared_ptr<LinearCooked> linear;
    unsigned linear_declined=0;
    bool linear_budget=false;
    std::unique_ptr<PhasePlan> phase_plan;
    unsigned phase_declined=0;
    std::array<std::shared_ptr<LinearCooked>,2> extended;
    std::array<unsigned,2> extended_declined{{0,0}};
    std::shared_ptr<LinearCooked> next_plan;
    unsigned next_declined=0;
    std::shared_ptr<LinearCooked> face_plan,history_plan;
    bool next_selector_checked=false,face_checked=false,history_checked=false;
    std::shared_ptr<LinearCooked> late_plan;
    bool late_checked=false;
    struct GuardBranch {unsigned kind=0;std::unique_ptr<Program> program;};
    struct GuardBranches {
        std::uint64_t fixed=0;
        std::vector<std::pair<std::size_t,std::uint64_t>> cuts;
        std::unordered_map<std::uint64_t,GuardBranch> plans;
        std::shared_ptr<Ledger> budget;
        std::size_t bytes=0,plan_bytes=0;
    };
    std::unique_ptr<GuardBranches> guards;
    bool guards_checked=false;
    struct EmissionDate {
        struct Row {std::uint64_t required,source,targets;bool delta;};
        std::vector<Row> rows;
        std::uint64_t consumed=0,inputs=0,last_mask=0,last_stop=0;
        std::uint64_t declined_stops=0;
        int last_date=-1; // -1 inconclusive, 0 never, positive date
        std::size_t bytes()const{return sizeof(*this)+rows.capacity()*sizeof(Row);}

        int suffix(std::uint64_t mask,std::uint64_t stop)const{
            std::array<const Row*,32> active;
            std::size_t count=rows.size();
            for(std::size_t i=0;i<count;++i)active[i]=&rows[i];
            for(;;){
                auto possible=mask;
                for(std::size_t i=0;i<count;++i)possible|=active[i]->targets;
                std::size_t next=0;
                for(std::size_t i=0;i<count;++i)
                    if((active[i]->required&possible)==active[i]->required)active[next++]=active[i];
                if(next==count)break;
                count=next;
            }
            auto live=stop;
            for(;;){
                auto expanded=live;
                for(std::size_t i=0;i<count;++i)
                    if(live&(active[i]->source|active[i]->targets))expanded|=active[i]->required;
                if(expanded==live)break;
                live=expanded;
            }
            bool can_clear=false;
            std::size_t next=0;
            for(std::size_t i=0;i<count;++i){
                const auto& row=*active[i];
                if(!(live&(row.source|row.targets)))continue;
                if(row.delta)return -1;
                can_clear=can_clear||bool(row.source&stop);
                active[next++]=&row;
            }
            if(!can_clear)return 0;
            mask&=live;
            std::array<std::uint64_t,16> seen;
            seen[0]=mask;
            for(int at=1;at<=16;++at){
                for(std::size_t i=0;i<next;++i){
                    const auto& row=*active[i];
                    if((mask&row.required)==row.required)mask=(mask^row.source)|(row.targets&live);
                }
                if(!(mask&stop))return at;
                for(int i=0;i<at;++i)if(seen[i]==mask)return 0;
                if(at<16)seen[at]=mask;
            }
            return -1;
        }

        int date(const Vector& values,std::uint64_t stop){
            if(!(consumed&stop))return 0;
            std::uint64_t mask=0;
            for(std::size_t v=0;v<values.size();++v)
                if((inputs&(UINT64_C(1)<<v))&&nonzero(values[v]))mask|=UINT64_C(1)<<v;
            if(last_mask!=mask||last_stop!=stop){
                last_mask=mask;last_stop=stop;last_date=suffix(mask,stop);
            }
            return last_date;
        }

        bool defer(std::uint64_t stop)const{return declined_stops&stop;}
        void decline(std::uint64_t stop){declined_stops|=stop;}
    };
    std::unique_ptr<EmissionDate> emission_date;
    bool emission_date_checked=false;
    std::ptrdiff_t root=0;std::size_t bytes=0,revision=0;
    std::shared_ptr<Ledger> validation_ledger()const{
        if(!ledger)return nullptr;
        return std::make_shared<Ledger>(ledger->max_nodes(),ledger->max_bytes());
    }
    SharedFormPool& form_pool(){if(ledger)return ledger->impl->forms;if(!local_forms)local_forms=std::make_unique<SharedFormPool>();return *local_forms;}
    SharedClockPool& clock_pool(){if(ledger)return ledger->impl->clocks;if(!local_clocks)local_clocks=std::make_unique<SharedClockPool>();return *local_clocks;}
    void share_word(CalWord&word){auto&forms=form_pool();word.matrix.share(forms);word.forms.share(forms);auto&clocks=clock_pool();for(auto&clock:word.clocks)clocks.intern(clock,forms);for(auto&clock:word.outputs)clocks.intern(clock,forms);}
    void share_flat(FlatCooked&plan){auto&pool=form_pool();for(auto&node:plan.nodes)pool.intern(node.form);for(auto&cycle:plan.cycles)share_word(cycle.word);}
    void share_linear(LinearCooked&plan){
        auto&pool=form_pool();
        for(auto&form:plan.forms)pool.intern(form);
    }
    void share_all(){auto&forms=form_pool();auto&clocks=clock_pool();for(auto&node:nodes)forms.intern(node.form);for(auto&node:cal_nodes)forms.intern(node.form);for(auto&leaf:leaves){for(auto&clock:leaf.clocks)clocks.intern(clock,forms);for(auto&clock:leaf.outputs)clocks.intern(clock,forms);}if(local_proofs)for(auto&entry:local_proofs->clocks)clocks.intern(entry.second.clock,forms);for(auto&word:cal_records)share_word(word);if(flat)share_flat(*flat);if(linear)share_linear(*linear);for(auto&plan:extended)if(plan)share_linear(*plan);if(next_plan)share_linear(*next_plan);}
    Impl(std::size_t width,const std::vector<pid_row>& rows,const Limits& lim,std::shared_ptr<Ledger> shared):n(width),original(rows),limits(lim),ledger(std::move(shared)){
        if(ledger&&ledger->impl->frozen)throw std::invalid_argument("mount the validated L0 ledger before use");
        validate(n,original);
        consumed.assign(n,0);
        for(std::size_t pc=0;pc<rows.size();++pc){
            const auto& r=rows[pc];
            has_delta=has_delta||r.size[0]==2;
            may_grow=may_grow||r.size[2]>r.size[0];
            // Upper nibble: up to 15 rows after this source can be skipped
            // if its value is zero and no later row can refill it.
            const auto tail=std::min<std::size_t>(15,rows.size()-pc-1)<<4;
            for(unsigned j=0;j<r.size[0];++j){
                auto& metadata=consumed[r.variable[0][j]];
                metadata=static_cast<unsigned char>((metadata&cleared_at_boundary)|1|tail);
            }
            if(r.size[0]==1&&!r.size[1])consumed[r.variable[0][0]]|=cleared_at_boundary;
            for(unsigned j=0;j<r.size[2];++j)consumed[r.variable[2][j]]&=1;
        }
        if(n<=256)packed.emplace<0>(pack<std::uint8_t>(rows));
        else if(n<=65536)packed.emplace<1>(pack<std::uint16_t>(rows));
        else if(n-1<=std::numeric_limits<std::uint32_t>::max())packed.emplace<2>(pack<std::uint32_t>(rows));
        else packed.emplace<3>(pack<std::size_t>(rows));
    }
    void ensure_certificate(){
        if(proof_classified)return;++revision;proof_classified=true;proof=or_certificate(n,original,limits.coefficient_bits);proof_method=1;
        if(proof.kind==ProofKind::none){proof=small_certificate(n,original,limits.work);proof_method=proof.kind==ProofKind::rate_flow?3:proof.kind==ProofKind::ladder_flow?4:2;}
        if(!verify_certificate(n,original,proof))throw std::logic_error("invalid internal flow certificate");
    }
    void import_flat(const std::string&data){
        auto state=read_flat_snapshot(data);if(state.state==2){auto report=classify_control(n,original,state.profile);if(!report.flat()||!report.all_clocks())throw std::invalid_argument("loaded flat L0 proof does not cover original control");
            for(auto id:state.scalar)if(id>=report.regions.size())throw std::invalid_argument("invalid flat L0 scalar recipe");for(auto id:state.cycles)if(id>=report.recipes.size())throw std::invalid_argument("invalid flat L0 cycle recipe");ensure_certificate();if(proof.kind==ProofKind::none)throw std::invalid_argument("flat L0 domain is not certified");
            if((nonzero(state.scalar_negative)&&mpz_sizeinbase(state.scalar_negative.v,2)>report.regions.size())||(nonzero(state.cycle_negative)&&mpz_sizeinbase(state.cycle_negative.v,2)>report.recipes.size()))throw std::invalid_argument("flat L0 declined mask exceeds recipes");
            auto candidate=cook_flat(n,original,std::move(report),limits);if(!candidate)throw std::invalid_argument("loaded flat L0 arithmetic certificate failed");
            for(auto id:state.scalar){auto compiled=compile_policies(n,original,{candidate->policies[id]});auto matrix=compiled.matrix.release();std::size_t cost=128;for(const auto&r:matrix)cost+=form_cost(r);candidate->retained_bytes+=cost;candidate->full.emplace(std::make_pair(0u,id),std::move(matrix));}
            for(auto id:state.cycles){auto compiled=compile_policies(n,original,candidate->cycles[id].policies);auto matrix=compiled.matrix.release();std::size_t cost=128;for(const auto&r:matrix)cost+=form_cost(r);candidate->retained_bytes+=cost;candidate->full.emplace(std::make_pair(1u,id),std::move(matrix));}
            const auto count=candidate->nodes.size()+candidate->policies.size()+candidate->cycles.size();if(!reserve_prepared(count,candidate->retained_bytes))throw std::invalid_argument("flat L0 snapshot exceeds global budget");share_flat(*candidate);flat=std::move(candidate);
            flat->scalar_negative=state.scalar_negative;flat->cycle_negative=state.cycle_negative;
        }
        if(state.state)flat_state=write_flat_snapshot(state);else flat_state.clear();
        flat_attempted=state.state!=0;
    }
    std::string flat_snapshot()const{
        if(!flat)return flat_state.empty()?empty_flat_snapshot(0):flat_state;
        auto state=read_flat_snapshot(flat_state);state.state=2;state.scalar_negative=flat->scalar_negative;state.cycle_negative=flat->cycle_negative;for(const auto&entry:flat->full){(entry.first.first==0?state.scalar:state.cycles).insert(entry.first.second);bit_clear(entry.first.first==0?state.scalar_negative:state.cycle_negative,entry.first.second);}return write_flat_snapshot(state);
    }
    bool reserve_prepared(std::size_t count,std::size_t cost){
        return ledger?ledger->reserve(count,cost):count<=limits.regions&&cost<=limits.cache_bytes;
    }
    bool prepare_flat(){
        if(flat)return true;if(flat_attempted)return false;++revision;flat_attempted=true;
        const auto decline=[&](){flat_state=empty_flat_snapshot(1);return false;};
        // A Flat plan needs at least one retained node and its header. A full
        // ledger can never admit it; keep the existing declined wire state.
        if(ledger&&(ledger->nodes()>=ledger->max_nodes()||ledger->max_bytes()-ledger->bytes()<128))return decline();
        ensure_certificate();if(proof.kind==ProofKind::none)return decline();
        auto report=classify_flat_candidate(n,original);auto candidate=cook_flat(n,original,std::move(report),limits);
        if(!candidate)return decline();
        const auto count=candidate->nodes.size()+candidate->policies.size()+candidate->cycles.size();
        if(!reserve_prepared(count,candidate->retained_bytes))return decline();
        share_flat(*candidate);
        const auto&p=candidate->control.profile;std::string profile;wire_tuple(profile,10);for(auto value:{p.leaves,p.queries,p.pairs,p.rows,p.coefficient_bits,p.cells,p.work,p.cached_cones,p.clock_bits,p.bytes})wire_int(profile,value);
        FlatSnapshot state;
        state.state=2;state.profile=p;state.profile_wire=std::move(profile);state.buffer=0;flat_state=write_flat_snapshot(state);flat=std::move(candidate);return true;
    }
    bool prepare_linear(unsigned depth=0,ControlScratch* scratch=nullptr){
        if(depth>2)throw std::invalid_argument("invalid L0 linear control depth");
        if(linear)return !depth||linear->depth==depth;
        const auto attempts=depth?1u<<(depth-1):3u;
        if((linear_declined&attempts)==attempts||linear_budget||!has_delta||!limits.accelerate||
           !limits.regions||!limits.cache_bytes||!limits.matrix_cells||!limits.work||n>limits.matrix_width)return false;
        if(ledger&&(ledger->nodes()>=ledger->max_nodes()||ledger->max_bytes()-ledger->bytes()<128)){
            linear_budget=true;
            return false;
        }
        auto report=classify_control(n,original);
        if(!report.closed()){linear_declined=3;return false;}
        const auto flat_control=report.flat();
        if((depth==1&&!flat_control)||(depth==2&&flat_control)){
            linear_declined|=depth==1?1u:2u;
            return false;
        }
        std::vector<std::pair<std::size_t,std::size_t>> histories;
        if(!flat_control){
            histories=refine_control_pairs(report);
            if(histories.empty()){
                keep_unrefined_control(n,original,scratch,std::move(report));
                linear_declined=3;return false;
            }
        }
        auto candidate=cook_linear(n,original,std::move(report),histories);
        if(!candidate){linear_declined=3;return false;}
        const auto count=candidate->nodes.size()+candidate->policies+candidate->cycles.size();
        if(!reserve_prepared(count,candidate->retained_bytes)){
            linear_budget=true;
            return false;
        }
        share_linear(*candidate);linear=std::move(candidate);++revision;
        return true;
    }
    std::optional<Result> run_linear(const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop,bool full){
        return run_calendar(*linear,original,input,horizon,stop,full,stats,limits.power_bits);
    }
    bool try_linear(const Z&elapsed,const Z&remaining){
        constexpr unsigned long min_remaining=1ul<<15;
        return !linear&&!flat&&!global_bound()&&linear_declined!=3&&!linear_budget&&has_delta&&limits.accelerate&&
            mpz_cmp_ui(remaining.v,min_remaining)>=0&&mpz_cmp_ui(elapsed.v,32)>=0&&prepare_linear();
    }
    bool prepare_graph(unsigned depth,unsigned kinds,ControlScratch* scratch=nullptr){
        const unsigned depth_mask=depth?1u<<(depth-1):3u;
        unsigned requested=0;
        for(unsigned i=0;i<2;++i)if(kinds&(1u<<i)){
            if(extended[i]&&(!depth||extended[i]->depth==depth))return true;
            if(!extended[i]&&(extended_declined[i]&depth_mask)!=depth_mask)requested|=1u<<i;
        }
        if(!requested||linear||!has_delta||!limits.accelerate||!limits.regions||!limits.cache_bytes||
           !limits.matrix_cells||!limits.work||n>limits.matrix_width||(ledger&&
           (ledger->nodes()>=ledger->max_nodes()||ledger->max_bytes()-ledger->bytes()<128)))return false;
        auto report=take_extended_control(n,original,scratch);
        const unsigned actual=report.flat()?1u:2u;
        std::vector<std::pair<std::size_t,std::size_t>> histories;
        // Use the immutable pair lift on a failed admission. A flat lift can
        // change the report, so only return the unrefined report to the scratch.
        if(report.closed()&&(!depth||depth==actual)&&actual==2)histories=refine_control_pairs(report,true,scratch);
        for(unsigned i=0;i<2;++i)if(requested&(1u<<i))extended_declined[i]|=depth_mask;
        if(!report.closed()||(depth&&depth!=actual)||(actual==2&&histories.empty())||!report.all_clocks()){
            if(histories.empty())keep_extended_control(scratch,std::move(report));
            return false;
        }
        bool geometric=false;
        for(const auto&recipe:report.recipes)for(const auto&clock:recipe.clocks)geometric|=mpz_cmp_ui(clock.factor.v,1)>0;
        const unsigned selected=geometric?1u:0u;
        if(!(requested&(1u<<selected))){
            if(histories.empty())keep_extended_control(scratch,std::move(report));
            return false;
        }
        auto plan=cook_linear(n,original,std::move(report),histories,selected+2);
        if(!plan)return false;
        const auto count=plan->nodes.size()+plan->policies+plan->cycles.size();
        if(!reserve_prepared(count,plan->retained_bytes))return false;
        share_linear(*plan);extended[selected]=std::move(plan);++revision;return true;
    }
    bool prepare_extended(unsigned depth,unsigned kind,ControlScratch* scratch=nullptr){
        if(depth>2||(kind&&kind!=2&&kind!=3))throw std::invalid_argument("invalid L0 extended calendar kind or depth");
        return prepare_graph(depth,kind?1u<<(kind-2):3u,scratch);
    }
    const LinearCooked* extended_plan(bool dates)const{
        return extended[0]?extended[0].get():dates?extended[1].get():nullptr;
    }
    bool try_extension(const Z&elapsed,const Z&remaining,bool dates,ControlScratch* scratch){
        return mpz_cmp_ui(remaining.v,32768)>=0&&mpz_cmp_ui(elapsed.v,32)>=0&&!global_bound()&&
            !flat&&!extended_plan(dates)&&prepare_graph(0,dates?3u:1u,scratch);
    }
    unsigned prepare_next(unsigned stage=0,unsigned depth=0,ControlScratch* scratch=nullptr){
        if(stage>next_stages||depth>3)throw std::invalid_argument("invalid L0 next stage or depth");
        if(next_plan)return (!stage||stage==next_plan->stage)&&(!depth||depth==next_plan->depth)?next_plan->kind:0;
        constexpr auto all=(1u<<next_stages)-1;
        const unsigned mask=stage?1u<<(stage-1):all;
        if((next_declined&mask)==mask||!has_delta||!limits.accelerate||!limits.regions||!limits.cache_bytes||
           !limits.matrix_cells||!limits.work||n>limits.matrix_width||(ledger&&
           (ledger->nodes()>=ledger->max_nodes()||ledger->max_bytes()-ledger->bytes()<128)))return 0;
        const auto try_stage=[&](unsigned choice){
            if(!depth)next_declined|=choice?1u<<(choice-1):all;
            auto plan=cook_next(n,original,choice,depth,scratch);
            if(!plan)return false;
            const auto count=plan->nodes.size()+plan->policies+plan->cycles.size();
            if(!reserve_prepared(count,plan->retained_bytes))return false;
            share_linear(*plan);next_plan=std::move(plan);
            next_selector_checked=!scratch&&stage==next_plan->stage&&depth==next_plan->depth;
            ++revision;return true;
        };
        if(stage||!next_declined){
            if(try_stage(stage))return next_plan->kind;
        }else for(unsigned choice=1;choice<=next_stages;++choice){
            if(!(next_declined&(1u<<(choice-1)))&&try_stage(choice))return next_plan->kind;
        }
        return 0;
    }
    std::optional<Result> run_next(const Vector&input,mpz_srcptr horizon,
                                   std::optional<std::size_t>stop,bool full){
        if(full&&next_plan->kind==3)
            return try_next_full(*next_plan,original,input,horizon,stop,stats,limits.power_bits);
        return run_calendar(*next_plan,original,input,horizon,stop,full,stats,limits.power_bits);
    }
    bool try_next(const Z&elapsed,const Z&remaining,ControlScratch* scratch){
        return !next_plan&&next_declined!=(1u<<next_stages)-1&&!global_bound()&&!flat&&
            mpz_cmp_ui(remaining.v,32768)>=0&&mpz_cmp_ui(elapsed.v,32)>=0&&prepare_next(0,0,scratch);
    }
    unsigned prepare_local_calendar(bool fourth,ControlScratch* scratch){
        auto& checked=fourth?history_checked:face_checked;
        auto& selected=fourth?history_plan:face_plan;
        if(checked)return selected?selected->kind:0;
        checked=true;
        if(!has_delta||!limits.accelerate||!limits.regions||!limits.cache_bytes||
           !limits.matrix_cells||!limits.work||n>limits.matrix_width||(ledger&&
           (ledger->nodes()>=ledger->max_nodes()||ledger->max_bytes()-ledger->bytes()<128)))return 0;
        auto plan=fourth?cook_history_four(n,original,scratch):cook_composed_face(n,original,scratch);
        if(!plan)return 0;
        const auto count=plan->nodes.size()+plan->policies+plan->cycles.size();
        if(!reserve_prepared(count,plan->retained_bytes))return 0;
        share_linear(*plan);
        selected=std::move(plan);
        return selected->kind;
    }
    unsigned prepare_composed_face(ControlScratch* scratch=nullptr){return prepare_local_calendar(false,scratch);}
    unsigned prepare_history_four(ControlScratch* scratch=nullptr){return prepare_local_calendar(true,scratch);}
    unsigned prepare_late(ControlScratch* scratch=nullptr){
        if(late_checked)return late_plan?(late_plan->late_universal?3u:1u):0u;
        late_checked=true;
        if(!has_delta||!limits.accelerate||!limits.regions||!limits.cache_bytes||
           !limits.matrix_cells||!limits.work||n>limits.matrix_width||n>16||original.size()>32||
           (ledger&&(ledger->nodes()>=ledger->max_nodes()||ledger->max_bytes()-ledger->bytes()<128)))return 0;
        auto plan=cook_late(n,original,scratch);
        if(!plan)return 0;
        const auto count=plan->nodes.size()+plan->policies+plan->cycles.size();
        if(!reserve_prepared(count,plan->retained_bytes))return 0;
        share_linear(*plan);
        late_plan=std::move(plan);
        return late_plan->late_universal?3u:1u;
    }
    std::optional<Result> run_late(const Vector& input,mpz_srcptr horizon,std::size_t stop){
        if(!late_plan)return std::nullopt;
        Result early;
        if(!nonzero(input[stop])){
            early.status=Status::found;
            early.terminated=true;
            return early;
        }
        if(!consumed[stop]){early.status=Status::never;return early;}
        if(horizon&&!mpz_sgn(horizon))return early;
        auto result=try_late(*late_plan,original,input,horizon,stop,stats,limits.power_bits);
        if(result&&horizon&&result->status==Status::never)mpz_set(result->steps.v,horizon);
        return result;
    }
    bool try_prepare_late(mpz_srcptr horizon,ControlScratch* scratch=nullptr){
        return !late_checked&&!next_plan&&!local_calendar()&&mpz_sizeinbase(horizon,2)>32&&prepare_late(scratch);
    }
    const LinearCooked* local_calendar()const{return face_plan?face_plan.get():history_plan.get();}
    std::optional<Result> run_local(const Vector& input,mpz_srcptr horizon,
                                   std::optional<std::size_t> stop,bool full){
        const auto* plan=local_calendar();
        if(!plan||(full&&plan->kind==3))return std::nullopt;
        return run_calendar(*plan,original,input,horizon,stop,full,stats,limits.power_bits,!full&&horizon);
    }
    bool try_local(bool worked,const Z& remaining,ControlScratch* scratch){
        return !next_plan&&!local_calendar()&&!(face_checked&&history_checked)&&!global_bound()&&!flat&&
            worked&&mpz_cmp_ui(remaining.v,32768)>=0&&
            (prepare_composed_face(scratch)||prepare_history_four(scratch));
    }
    std::uint64_t immutable_guards()const{
        if(!has_delta||!limits.accelerate||!limits.regions||!limits.cache_bytes||
           !limits.matrix_cells||!limits.work||n>64||n>limits.matrix_width||
           original.size()>64||original.size()>limits.work/n)return 0;
        std::uint64_t read=0,written=0;
        for(const auto& row:original)for(unsigned role=0;role<3;++role)
            for(unsigned j=0;j<row.size[role];++j)
                (role==1?read:written)|=UINT64_C(1)<<row.variable[role][j];
        return read&~written;
    }
    void find_guards(){
        guards_checked=true;
        const auto fixed=immutable_guards();
        if(!fixed)return;
        auto layout=std::make_unique<GuardBranches>();
        layout->fixed=fixed;
        std::array<std::uint64_t,64> disabled{};
        for(std::size_t pc=0;pc<original.size();++pc){
            const auto& row=original[pc];
            for(unsigned j=0;j<row.size[1];++j)
                disabled[row.variable[1][j]]|=UINT64_C(1)<<pc;
        }
        for(std::size_t v=0;v<n;++v)if(fixed&(UINT64_C(1)<<v))
            layout->cuts.emplace_back(v,disabled[v]);
        layout->bytes=sizeof(GuardBranches)+layout->cuts.capacity()*sizeof(layout->cuts.front());
        if(layout->bytes>limits.cache_bytes)return;
        layout->budget=ledger?ledger:std::make_shared<Ledger>(limits.regions,limits.cache_bytes);
        if(layout->budget->reserve(1,layout->bytes))guards=std::move(layout);
    }
    GuardBranch* guard_branch(const Vector& values,bool cook){
        if(cook&&!guards_checked)find_guards();
        if(!guards)return nullptr;
        auto& layout=*guards;
        std::uint64_t disabled=0;
        for(const auto& cut:layout.cuts)if(!nonzero(values[cut.first]))disabled|=cut.second;
        const auto known=layout.plans.find(disabled);
        if(known!=layout.plans.end())return known->second.kind?&known->second:nullptr;
        constexpr auto entry_cost=sizeof(GuardBranch)+sizeof(std::uint64_t)+32;
        if(!cook||layout.plans.size()>=limits.regions||entry_cost>limits.cache_bytes-layout.bytes||
           !layout.budget->reserve(1,entry_cost))return nullptr;
        auto& branch=layout.plans.try_emplace(disabled).first->second;
        layout.bytes+=entry_cost;
        std::vector<pid_row> rows;
        rows.reserve(original.size());
        for(std::size_t pc=0;pc<original.size();++pc)if(!(disabled&(UINT64_C(1)<<pc))){
            auto reduced=original[pc];
            reduced.size[1]=0;
            for(unsigned j=0;j<original[pc].size[1];++j){
                const auto variable=original[pc].variable[1][j];
                if(!(layout.fixed&(UINT64_C(1)<<variable)))
                    reduced.variable[1][reduced.size[1]++]=variable;
            }
            rows.push_back(reduced);
        }
        const auto child_cost=sizeof(Impl)+sizeof(Program)+n+rows.size()*(sizeof(pid_row)+sizeof(Packed<std::uint8_t>));
        if(child_cost>limits.cache_bytes-layout.bytes||!layout.budget->reserve(1,child_cost))return nullptr;
        struct Charge {
            Ledger::Impl& budget;
            std::size_t bytes;
            bool keep=false;
            ~Charge(){if(!keep){--budget.nodes;budget.bytes-=bytes;}}
        } charge{*layout.budget->impl,child_cost};
        auto child=std::make_unique<Program>(n,rows,limits,layout.budget);
        auto& plan=*child->impl;
        plan.guards_checked=true;
        unsigned kind=0;
        ControlScratch scratch;
        if(!plan.has_delta||plan.prepare_linear(0,&scratch)||plan.prepare_extended(0,2,&scratch))kind=1;
        else if(const auto next=plan.prepare_next(0,0,&scratch))kind=next==3?3u:1u;
        else if(plan.prepare_extended(0,3,&scratch))kind=3;
        else if(const auto face=plan.prepare_composed_face(&scratch))kind=face==3?3u:1u;
        if(!kind)return nullptr;
        layout.bytes+=child_cost;
        layout.plan_bytes+=child->retained_bytes();
        branch.kind=kind;
        branch.program=std::move(child);
        charge.keep=true;
        return &branch;
    }
    std::optional<Result> run_guard_recipe(GuardBranch& branch,const Vector& input,mpz_srcptr horizon,
                                          std::optional<std::size_t> stop,bool full,bool&future_stop){
        auto& child=*branch.program->impl;
        const auto run=[&](const LinearCooked& plan){
            const bool bounded_date=!full&&horizon;
            const auto budget=std::min(limits.power_bits,child.limits.power_bits);
            return run_calendar(plan,child.original,input,horizon,stop,full,stats,budget,bounded_date,
                                bounded_date?&future_stop:nullptr);
        };
        if(child.linear)return run(*child.linear);
        if(child.next_plan){
            if(full&&branch.kind==3){
                if(mpz_cmp_ui(horizon,16384)<0)return std::nullopt;
                return try_next_full(*child.next_plan,child.original,input,horizon,stop,stats,limits.power_bits);
            }
            return run(*child.next_plan);
        }
        if(const auto* plan=child.extended_plan(!full))
            return run(*plan);
        if(child.face_plan){
            if(full&&child.face_plan->kind==3)return std::nullopt;
            return run(*child.face_plan);
        }
        if(branch.kind!=1)return std::nullopt;
        struct Observe {
            Program& program;
            std::size_t& total;
            const std::size_t before=program.retained_bytes();
            ~Observe(){total=total-before+program.retained_bytes();}
        } observe{*branch.program,guards->plan_bytes};
        Result answer;
        if(full)answer=child.evaluate(input,horizon,stop);
        else{
            const auto zero=horizon?std::optional<Zero>(child.first_zero(input,horizon,*stop)):
                branch.program->first_zero_global(input,*stop);
            if(!zero)return std::nullopt;
            answer.status=zero->status;
            answer.steps=zero->steps;
            answer.terminated=answer.status==Status::found;
            if(answer.terminated)answer.first_zero=answer.steps;
        }
        return answer;
    }
    std::optional<Result> run_guards(GuardBranch& branch,const Vector& input,mpz_srcptr horizon,
                                    std::optional<std::size_t> stop,bool full){
        bool future_stop=false;
        auto result=run_guard_recipe(branch,input,horizon,stop,full,future_stop);
        if(!result||full||!horizon||!stop||result->status!=Status::up_to||future_stop)return result;
        // Recover the short exact-core cycle proof which predates the recipe.
        auto& child=*branch.program->impl;
        struct Core {Vector values;std::uint64_t flags=0;};
        std::array<Core,3> seen;
        std::array<std::size_t,64> numeric;
        std::size_t count=0;
        Vector probe,first;
        probe.reserve(n);
        for(std::size_t v=0;v<n;++v){
            if(child.consumed[v]){numeric[count++]=v;probe.push_back(input[v]);}
            else probe.emplace_back(nonzero(input[v])?1ul:0ul);
        }
        const bool try_dynamic=mpz_cmp_ui(horizon,257)<=0&&child.dynamic_admitted(horizon);
        const auto limit=mpz_cmp_ui(horizon,4)<0?mpz_get_ui(horizon):4ul;
        for(unsigned long at=1;at<=limit;++at){
            flat_numeric_pass(child.original,probe,stats);
            if(child.same_core(probe,input)){result->status=Status::never;return result;}
            std::uint64_t flags=0;
            for(std::size_t v=0;v<n;++v)if(!child.consumed[v]&&nonzero(probe[v])){
                // An exterior coordinate is only read through positivity.
                flags|=UINT64_C(1)<<v;
                mpz_set_ui(probe[v].v,1);
            }
            for(unsigned long prior=0;prior+1<at;++prior){
                const auto& key=seen[prior];
                if(key.flags!=flags)continue;
                std::size_t j=0;
                while(j<count&&equal(probe[numeric[j]],key.values[j]))++j;
                if(j==count){result->status=Status::never;return result;}
            }
            if(at<limit){
                auto& key=seen[at-1];
                key.flags=flags;
                key.values.reserve(count);
                for(std::size_t j=0;j<count;++j)key.values.push_back(probe[numeric[j]]);
            }
            if(at==1&&try_dynamic)first=probe;
        }
        if(try_dynamic){
            l0_dynamic::Limits budget;
            budget.work=std::min<std::size_t>(child.limits.work,2048);
            budget.power_bits=std::min(budget.power_bits,child.limits.power_bits);
            budget.idle=10;budget.max_period=4;budget.max_degree=3;
            const Z remaining(mpz_get_ui(horizon)-1);
            const auto witness=l0_dynamic::advance(child.original,first,remaining.v,stop,true,budget);
            stats.literal_passes+=witness.literal_passes;
            stats.row_visits+=witness.literal_passes*child.original.size();
            if(witness.complete&&witness.status==l0_dynamic::Status::never)result->status=Status::never;
        }
        return result;
    }
    bool phase_profile()const{
        return limits.accelerate&&has_delta&&n<=64&&n<=limits.matrix_width&&limits.regions&&limits.cache_bytes&&
            !original.empty()&&n<=limits.work/original.size()&&n<=limits.matrix_cells/original.size();
    }
    bool admit_phase(PhasePlan candidate,const PhaseLayout&layout){
        if(!phase_verify(n,original,layout,candidate))return false;
        candidate.core=layout.core;
        if(candidate.kind==2){
            std::vector<pid_row> active;
            for(std::size_t pc=0;pc<original.size();++pc)if(!layout.dead[pc])active.push_back(original[pc]);
            candidate.active=pack<std::uint8_t>(active);
        }
        const auto cost=candidate.retained_bytes();
        if(cost>limits.cache_bytes||(ledger&&!ledger->reserve(1,cost)))return false;
        phase_plan=std::make_unique<PhasePlan>(std::move(candidate));++revision;return true;
    }
    bool prepare_phase(unsigned kind){
        if(kind>2)throw std::invalid_argument("invalid L0 phase proof kind");
        if(phase_plan)return !kind||phase_plan->kind==kind;
        const auto choices=kind?1u<<(kind-1):3u;
        if((phase_declined&choices)==choices||!phase_profile()||(ledger&&
           (ledger->nodes()==ledger->max_nodes()||ledger->max_bytes()-ledger->bytes()<sizeof(PhasePlan)+n*original.size())))return false;
        const auto layout=phase_layout(n,original);
        for(unsigned k:{1u,2u}){
            const auto flag=1u<<(k-1);
            if(!(choices&flag)||(phase_declined&flag))continue;
            phase_declined|=flag;
            if(auto candidate=phase_search(n,original,layout,k))if(admit_phase(std::move(*candidate),layout))return true;
        }
        return false;
    }
    FlatRun run_flat(const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop,bool details){
        return flat_run(*flat,input,horizon,stop,bound(input,horizon),proof.kind==ProofKind::core_bounded,global_bound(),details,stats,
            [&](std::size_t count,std::size_t cost){
                if(ledger)return ledger->reserve(count,cost);
                const auto retained=flat->retained_bytes;
                return retained<=limits.cache_bytes&&cost<=limits.cache_bytes-retained;
            },revision);
    }
    std::optional<Result> evaluate_flat(const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop){
        if(!flat)return std::nullopt;auto out=run_flat(input,horizon,stop,true);Result answer;
        if(nonzero(out.mask)){auto replay=replay_live(out.recipes,input,bound(input,horizon),limits.power_bits);if(!replay)return std::nullopt;answer.values=std::move(*replay);}else answer.values=std::move(out.values);
        answer.steps=std::move(out.steps);answer.terminated=out.terminated;answer.status=out.terminated?Status::found:out.never?Status::never:Status::up_to;if(answer.terminated)answer.first_zero=answer.steps;return answer;
    }
    bool global_bound()const{return proof.kind==ProofKind::total_flow||proof.kind==ProofKind::core_bounded;}
    void prepare_lower(){
        if(n>64||original.size()>limits.work)return;
        const auto proved=lower_monotone_bits(n,original);
        // Only consumed bytes carry metadata.  A zero byte must continue to
        // mean an unconsumed variable in all numerical and abstract kernels.
        for(std::size_t j=0;j<n;++j)if(consumed[j])consumed[j]|=static_cast<unsigned char>(2|(((proved>>j)&1)?4:0));
    }
    bool lower_proved(std::size_t variable){
        if(!(consumed[variable]&2))prepare_lower();
        return (consumed[variable]&4)!=0;
    }
    Z bound(const Vector&input,mpz_srcptr horizon)const{
        Z p0=potential(proof,input);if(global_bound())return p0;
        std::size_t deltas=0,growth=0,before=0;Z p1,debit;
        if(proof.kind==ProofKind::ladder_flow)for(std::size_t j=0;j<n;++j)mpz_addmul(p1.v,proof.weights2[j].v,input[j].v);
        for(const auto&r:original){if(r.size[0]==2){++deltas;before+=growth;}
            if(proof.kind==ProofKind::ladder_flow){mpz_set_ui(debit.v,0);for(unsigned j=0;j<r.size[0];++j)mpz_add(debit.v,debit.v,proof.weights2[r.variable[0][j]].v);for(unsigned j=0;j<r.size[2];++j)mpz_sub(debit.v,debit.v,proof.weights2[r.variable[2][j]].v);if(mpz_sgn(debit.v)<0)++growth;}}
        Z d;set_size(d,deltas);Z out;mpz_mul(out.v,horizon,d.v);
        if(proof.kind==ProofKind::rate_flow){mpz_mul(out.v,out.v,p0.v);return out;}
        mpz_mul(out.v,out.v,p1.v);Z coefficient,tm1,tmp,g,b;mpz_sub_ui(tm1.v,horizon,1);mpz_mul(coefficient.v,horizon,tm1.v);mpz_mul(coefficient.v,coefficient.v,d.v);set_size(g,growth);mpz_mul(coefficient.v,coefficient.v,g.v);mpz_fdiv_q_2exp(coefficient.v,coefficient.v,1);set_size(b,before);mpz_mul(tmp.v,horizon,b.v);mpz_add(coefficient.v,coefficient.v,tmp.v);mpz_addmul(out.v,coefficient.v,p0.v);return out;
    }
    void fullpass(Vector& x){
        std::visit([&](const auto& rows){pass(rows,x,0,stats);},packed);
        ++stats.literal_passes;
    }
    void find_emission_date(){
        emission_date_checked=true;
        const auto mask=[](const pid_row& row,unsigned role){
            std::uint64_t result=0;
            for(unsigned i=0;i<row.size[role];++i)result|=UINT64_C(1)<<row.variable[role][i];
            return result;
        };
        std::uint64_t targets=0,written=0;
        for(const auto& row:original){
            targets|=mask(row,2);
            written|=mask(row,0);
        }
        written|=targets;
        std::array<EmissionDate::Row,32> tail;
        std::size_t count=0;
        std::uint64_t consumed_mask=0,inputs=0;
        for(const auto& row:original){
            const auto source=mask(row,0),guards_mask=mask(row,1);
            const bool delta=row.size[0]==2;
            // Unary sources never replenished and tested only by immutable
            // guards are either empty or permanently disabled after pass 1.
            if(!delta&&!(source&targets)&&!(guards_mask&written))continue;
            tail[count++]={source|guards_mask,source,mask(row,2),delta};
            consumed_mask|=source;
            inputs|=source|guards_mask;
        }
        if(count==original.size())return;
        auto plan=std::make_unique<EmissionDate>();
        plan->rows.assign(tail.begin(),tail.begin()+count);
        const auto size=plan->bytes();
        if(size>limits.cache_bytes)return;
        if(ledger&&!ledger->impl->reserve_date(size))return;
        plan->consumed=consumed_mask;
        plan->inputs=inputs;
        emission_date=std::move(plan);
    }
    bool fullpass64(std::vector<std::uint64_t>& x,Vector& large,bool checked){
        const bool promoted=std::visit([&](const auto& rows){
            return checked?pass64<true>(rows,x,large,stats):pass64<false>(rows,x,large,stats);
        },packed);
        ++stats.literal_passes;return promoted;
    }
    bool cal_reserve(std::size_t count,std::size_t cost){
        const auto existing=cal_root_count()+cal_nodes.size()+cal_extra_nodes;
        if(existing>limits.regions||count>limits.regions-existing||cal_bytes>limits.cache_bytes||cost>limits.cache_bytes-cal_bytes||(ledger&&!ledger->reserve(count,cost)))return false;
        cal_extra_nodes+=count;cal_bytes+=cost;++revision;return true;
    }
    CalWord* cal_lookup(const Vector&x,const Z&mask,const Z&cap,std::optional<std::size_t>stop,
            std::size_t phases,bool prepare_missing,std::optional<Vector>& synthetic){
        if(!cal_index){
            if(!prepare_missing||cal_nodes.size()+cal_extra_nodes>=limits.regions||128>limits.cache_bytes-cal_bytes||
               (ledger&&(ledger->nodes()>=ledger->max_nodes()||ledger->max_bytes()-ledger->bytes()<128)))return nullptr;
            cal_index=std::make_unique<CalendarIndex>();
        }
        auto& cal_roots=cal_index->roots;auto& cal_words=cal_index->words;auto& cal_epoch_groups=cal_index->groups;
        auto context=cal_roots.find(std::make_tuple(mask.v,stop?*stop:n,phases));
        if(context==cal_roots.end()){
            if(!prepare_missing||cal_roots.size()+cal_nodes.size()+cal_extra_nodes>=limits.regions||128>limits.cache_bytes-cal_bytes||(ledger&&!ledger->reserve(1,128)))return nullptr;
            cal_bytes+=128;context=cal_roots.emplace(CalRoot(mask,stop?*stop:n,phases),0).first;
        }
        auto link=context->second;std::ptrdiff_t parent=-1;bool branch=false;std::size_t prefix=0;
        while(link>0){auto&node=cal_nodes[static_cast<std::size_t>(link-1)];branch=dot_sign(node.form,calendar_input(synthetic,x,cap))>0;parent=link-1;link=node.child[branch?1:0];++prefix;}
        if(link==-1)return nullptr;if(link<-1){++stats.calendar_hits;return &cal_records[static_cast<std::size_t>(-link-2)];}
        if(!prepare_missing)return nullptr;
        std::optional<CalWord> word;bool shared_word=false;std::size_t word_id=0;
        if(n<=16&&(n+1)<=limits.matrix_cells/(n+1)&&original.size()<=limits.work/(n+1)/(n+1)/phases){
            word.emplace(compile_cal(n,original,x,mask,cap,stop,phases,nullptr,&calendar_input(synthetic,x,cap)));
            for(const auto&row:word->matrix)if(!bounded_bits(row,limits.coefficient_bits)){word.reset();break;}
            if(word){auto known=cal_words.find(SharedWord{0,word->data});shared_word=known!=cal_words.end();word_id=shared_word?known->id:cal_words.size();if(shared_word)word.emplace(std::move(*word).with_data(known->data));else{++stats.calendar_proofs;prepare_cal(*word,limits.coefficient_bits);}}
        }
        std::ptrdiff_t end=-1;
        if(word){const auto group_key=std::make_pair(word_id,stop?*stop:n);auto group=cal_epoch_groups.find(group_key);const bool new_group=group==cal_epoch_groups.end();std::size_t cost=calendar_record_cost(*word,!shared_word)+(new_group?128:0);
            if(prefix>word->tests.size())throw std::logic_error("calendar trie prefix exceeds original PCs");const auto needed=word->tests.size()-prefix;
            cost+=128*needed;if(needed>limits.regions-cal_roots.size()-cal_nodes.size()-cal_extra_nodes||cost>limits.cache_bytes-cal_bytes||(ledger&&!ledger->reserve(needed,cost)))word.reset();
            else{cal_bytes+=cost;if(!shared_word){share_word(*word);cal_words.emplace(SharedWord{word_id,word->data});}if(new_group)group=cal_epoch_groups.emplace(group_key,SharedEpoch{cal_records.size(),std::make_shared<EpochMap>()}).first;
                word->orbit_ident=group->second.representative;word->epoch_data=group->second.data;cal_records.push_back(std::move(*word));end=-static_cast<std::ptrdiff_t>(cal_records.size())-1;
                for(std::size_t j=cal_records.back().tests.size();j>prefix;--j){const auto&p=cal_records.back().tests[j-1];BinaryNode node;node.form=p.form;form_pool().intern(node.form);node.child[p.positive?1:0]=end;cal_nodes.push_back(std::move(node));end=static_cast<std::ptrdiff_t>(cal_nodes.size());}
            }
        }
        if(parent<0)context->second=end;else cal_nodes[static_cast<std::size_t>(parent)].child[branch?1:0]=end;
        ++revision;
        if(end==-1)return nullptr;return &cal_records.back();
    }
    std::string export_calendar()const{
        std::string out;wire_tuple(out,5);wire_int(out,2);wire_tuple(out,cal_root_count());
        if(cal_index){
            const auto emit_root=[&](const CalRoots::value_type& entry){
                wire_tuple(out,2);wire_tuple(out,3);wire_z(out,std::get<0>(entry.first));
                if(std::get<1>(entry.first)==n)wire_link(out,-1);else wire_int(out,std::get<1>(entry.first));
                wire_int(out,std::get<2>(entry.first));wire_link(out,entry.second);
            };
            const auto& roots=cal_index->roots;
            if(roots.size()==1)emit_root(*roots.begin());
            else for(const auto& ordered:ordered_cal_roots(roots))emit_root(*ordered.second);
        }
        wire_tuple(out,cal_nodes.size());for(const auto&node:cal_nodes){wire_tuple(out,3);wire_tuple(out,node.form.size());for(const auto&z:node.form)wire_z(out,z);wire_link(out,node.child[0]);wire_link(out,node.child[1]);}
        wire_tuple(out,cal_records.size());std::size_t orbit_count=0;for(std::size_t j=0;j<cal_records.size();++j){const auto&word=cal_records[j];wire_tuple(out,2);wire_tuple(out,word.choices.size());for(auto b:word.choices)wire_int(out,b);wire_int(out,word.proved?1:0);if(word.orbit_ident==j)orbit_count+=word.epochs().size();}
        wire_tuple(out,orbit_count);for(std::size_t j=0;j<cal_records.size();++j)if(cal_records[j].orbit_ident==j)for(const auto&entry:cal_records[j].epochs()){wire_tuple(out,3);wire_int(out,j);wire_tuple(out,entry.second->signs.size());for(auto s:entry.second->signs)wire_link(out,s);out+=export_orbit(*entry.second);}return out;
    }
    void import_calendar(const std::string&data){
        if(!cal_nodes.empty()||cal_root_count()||!cal_records.empty())throw std::invalid_argument("calendar restore requires empty store");
        WireReader in{data};const auto fields=in.tuple(),version=in.integer();if((version!=1&&version!=2)||fields!=(version==1?4u:5u))throw std::invalid_argument("invalid calendar snapshot header");
        auto contexts=in.tuple();if(contexts>limits.regions)throw std::invalid_argument("too many calendar contexts");CalRoots roots;
        for(std::size_t j=0;j<contexts;++j){if(in.tuple()!=2||in.tuple()!=3)throw std::invalid_argument("invalid calendar context");auto mask=in.z();auto stop=in.link();auto phases=in.integer();auto link=in.link();
            if(mpz_sgn(mask.v)<0||(nonzero(mask)&&mpz_sizeinbase(mask.v,2)>n)||stop< -1||(stop>=0&&static_cast<std::size_t>(stop)>=n)||!(phases==1||phases==2||phases==3||phases==4||phases==6||phases==8||phases==12))throw std::invalid_argument("invalid calendar context bounds");
            if(!roots.emplace(CalRoot(std::move(mask),stop<0?n:static_cast<std::size_t>(stop),phases),link).second)throw std::invalid_argument("duplicate calendar context");
        }
        auto count=in.tuple();if(count>limits.regions-contexts)throw std::invalid_argument("too many calendar nodes");std::vector<BinaryNode> raw;raw.reserve(count);
        for(std::size_t j=0;j<count;++j){if(in.tuple()!=3||in.tuple()!=n+1)throw std::invalid_argument("invalid calendar form");Vector form(n+1);for(auto&z:form)z=in.z();if(!bounded_bits(form,limits.coefficient_bits))throw std::invalid_argument("oversized calendar form");BinaryNode node;node.form=std::move(form);node.child[0]=in.link();node.child[1]=in.link();raw.push_back(std::move(node));}
        auto records=in.tuple();if(records>limits.regions+1)throw std::invalid_argument("too many calendar records");std::vector<std::pair<std::vector<unsigned char>,bool>> entries;
        for(std::size_t j=0;j<records;++j){if(in.tuple()!=2)throw std::invalid_argument("invalid calendar leaf");auto decisions=in.tuple();if(decisions>60*original.size())throw std::invalid_argument("oversized calendar decisions");std::vector<unsigned char> choices;choices.reserve(decisions);
            for(std::size_t k=0;k<decisions;++k){auto b=in.integer();if(b>1)throw std::invalid_argument("nonbinary calendar choice");choices.push_back(static_cast<unsigned char>(b));}auto proof_state=in.integer();if(proof_state>1)throw std::invalid_argument("invalid calendar clock status");entries.emplace_back(std::move(choices),proof_state!=0);}
        struct OrbitRaw {std::size_t record;std::vector<int> signs;std::string data;};std::vector<OrbitRaw> orbits;
        if(version==2){const auto orbit_count=in.tuple();if(orbit_count>limits.regions)throw std::invalid_argument("too many calendar epochs");
            for(std::size_t j=0;j<orbit_count;++j){if(in.tuple()!=3)throw std::invalid_argument("invalid calendar epoch");const auto at=in.integer(),length=in.tuple();if(at>=records||length>limits.work)throw std::invalid_argument("invalid calendar epoch record");std::vector<int> signs;signs.reserve(length);for(std::size_t k=0;k<length;++k){auto s=in.link();if(s< -1||s>1)throw std::invalid_argument("invalid calendar epoch sign");signs.push_back(static_cast<int>(s));}orbits.push_back(OrbitRaw{at,std::move(signs),in.subtree()});}
        }
        if(in.at!=data.size())throw std::invalid_argument("trailing calendar data");
        if(!contexts&&!count&&!records)return;
        cal_index=std::make_unique<CalendarIndex>();
        auto& cal_words=cal_index->words;auto& cal_epoch_groups=cal_index->groups;
        std::vector<std::optional<CalWord>> restored(records);std::set<std::size_t> seen_nodes,verified_nodes,seen_records;std::size_t cost=128*(contexts+count);
        struct Visit {std::ptrdiff_t link;std::vector<std::pair<std::size_t,bool>> path;};
        for(const auto& ordered:ordered_cal_roots(roots)){const auto& context=*ordered.second;std::vector<Visit> todo{{context.second,{}}};
            while(!todo.empty()){auto visit=std::move(todo.back());todo.pop_back();auto link=visit.link;if(link==0||link==-1)continue;
                if(link>0){auto at=static_cast<std::size_t>(link-1);if(at>=raw.size()||!seen_nodes.insert(at).second)throw std::invalid_argument("cyclic or aliased calendar node");auto right=visit.path;right.emplace_back(at,true);visit.path.emplace_back(at,false);todo.push_back(Visit{raw[at].child[1],std::move(right)});todo.push_back(Visit{raw[at].child[0],std::move(visit.path)});continue;}
                auto at=static_cast<std::size_t>(-link-2);if(at>=records||!seen_records.insert(at).second)throw std::invalid_argument("aliased or invalid calendar record");
                const auto phases=std::get<2>(context.first);if(n>16||(n+1)>limits.matrix_cells/(n+1)||original.size()>limits.work/(n+1)/(n+1)/phases)throw std::invalid_argument("calendar exceeds work profile");
                Vector zeros(n);const auto& initial_mask=std::get<0>(context.first);Z cap;auto stop=std::get<1>(context.first)==n?std::nullopt:std::optional<std::size_t>(std::get<1>(context.first));
                auto candidate=compile_cal(n,original,zeros,initial_mask,cap,stop,phases,&entries[at].first);
                if(candidate.tests.size()!=visit.path.size())throw std::invalid_argument("calendar PCs differ from serialized path");
                for(std::size_t k=0;k<visit.path.size();++k){auto node=visit.path[k].first;if(candidate.tests[k].positive!=visit.path[k].second||!same_vector(candidate.tests[k].form,raw[node].form))throw std::invalid_argument("calendar form is not an original PC reader");verified_nodes.insert(node);}
                for(const auto&row:candidate.matrix)if(!bounded_bits(row,limits.coefficient_bits))throw std::invalid_argument("calendar matrix exceeds coefficient profile");
                auto known=cal_words.find(SharedWord{0,candidate.data});const bool shared=known!=cal_words.end();auto word_id=shared?known->id:cal_words.size();
                if(shared&&entries[at].second&&!known->data->proved)throw std::invalid_argument("inconsistent loaded calendar clock states");
                auto word=shared?std::move(candidate).with_data(known->data):std::move(candidate);
                if(!shared&&entries[at].second){prepare_cal(word,limits.coefficient_bits);if(!word.proved)throw std::invalid_argument("loaded calendar clock proof failed");}
                const auto group_key=std::make_pair(word_id,stop?*stop:n);auto group=cal_epoch_groups.find(group_key);const bool new_group=group==cal_epoch_groups.end();
                cost+=calendar_record_cost(word,!shared)+(new_group?128:0);
                if(!shared)cal_words.emplace(SharedWord{word_id,word.data});if(new_group)group=cal_epoch_groups.emplace(group_key,SharedEpoch{at,std::make_shared<EpochMap>()}).first;else group->second.representative=std::min(group->second.representative,at);
                word.orbit_ident=group->second.representative;word.epoch_data=group->second.data;
                if(cost>limits.cache_bytes)throw std::invalid_argument("calendar exceeds byte profile");restored[at].emplace(std::move(word));
            }
        }
        if(seen_nodes.size()!=raw.size()||verified_nodes.size()!=raw.size()||seen_records.size()!=records)throw std::invalid_argument("unreachable or unproved OPEN calendar node");
        if(ledger&&!ledger->reserve(raw.size()+roots.size(),cost))throw std::invalid_argument("calendar exceeds global budget");for(auto&node:raw)form_pool().intern(node.form);cal_nodes=std::move(raw);cal_index->roots=std::move(roots);cal_bytes=cost;for(auto&word:restored){share_word(*word);auto known=cal_words.find(SharedWord{0,word->data});const auto group=cal_epoch_groups.find(std::make_pair(known->id,word->stop?*word->stop:n));word->orbit_ident=group->second.representative;cal_records.push_back(std::move(*word));}
        std::set<std::pair<std::size_t,std::string>> original_orbits;
        for(auto&item:orbits){auto&word=cal_records[item.record];if(!word.proved||item.signs.size()!=word.forms.size())throw std::invalid_argument("calendar epoch differs from original readers");std::string key;for(auto s:item.signs)key.push_back(static_cast<char>(s+1));if(!original_orbits.emplace(item.record,key).second)throw std::invalid_argument("duplicate calendar epoch record");auto& epochs=*word.epoch_data;auto known=epochs.find(key);
            std::shared_ptr<EpochGraph> graph;if(known!=epochs.end())graph=known->second;else{if(!cal_reserve(1,1024+8*item.signs.size()))throw std::invalid_argument("oversized calendar epoch");graph=std::make_shared<EpochGraph>();graph->signs=item.signs;}
            WireReader wire{item.data};if(wire.tuple()!=3||wire.integer()!=1)throw std::invalid_argument("invalid calendar orbit header");auto edges=wire.tuple();if(edges>limits.regions)throw std::invalid_argument("too many calendar orbit edges");Z previous;bool first=true;
            for(std::size_t j=0;j<edges;++j){if(wire.tuple()!=3)throw std::invalid_argument("invalid calendar orbit edge");auto mask=wire.z(),following=wire.z();auto terminal=wire.integer();
                if(mpz_sgn(mask.v)<0||mpz_sgn(following.v)<0||(nonzero(mask)&&mpz_sizeinbase(mask.v,2)>n)||(nonzero(following)&&mpz_sizeinbase(following.v,2)>n)||terminal>1||(!first&&mpz_cmp(previous.v,mask.v)>=0))throw std::invalid_argument("invalid calendar orbit mask");first=false;previous=mask;
                Z actual=mask;auto event=tag_step(word,original,actual,graph->signs,word.stop);if(!equal(actual,following)||(event?1u:0u)!=terminal)throw std::invalid_argument("calendar orbit edge differs from original PCs");
                const auto key_mask=orbit_mask(mask);auto existing=graph->nodes.find(key_mask);if(existing==graph->nodes.end()){const auto size=orbit_edge_cost(mask,following);if(!cal_reserve(1,size))throw std::invalid_argument("calendar orbit exceeds cache profile");graph->nodes.emplace(key_mask,OrbitNode{orbit_mask(following),event,{}});}
            }
            auto closed=wire.tuple();if(closed>edges)throw std::invalid_argument("invalid calendar closed-set size");std::set<OrbitMask> allowed;for(const auto&node:graph->nodes)if(node.second.route)allowed.insert(node.first);first=true;
            for(std::size_t j=0;j<closed;++j){auto mask=wire.z();const auto key_mask=orbit_mask(mask);if(!graph->nodes.count(key_mask)||(!first&&mpz_cmp(previous.v,mask.v)>=0))throw std::invalid_argument("invalid calendar closed mask");first=false;previous=mask;allowed.insert(key_mask);}
            if(wire.at!=item.data.size())throw std::invalid_argument("trailing calendar orbit data");
            for(const auto mask:allowed){auto&node=graph->nodes.at(mask);if(!node.event&&!allowed.count(node.following))throw std::invalid_argument("OPEN calendar orbit marked complete");}
            auto reserve=[&](std::size_t c,std::size_t b){return cal_reserve(c,b);};graph->restore_closed(allowed,reserve);
            epochs.emplace(std::move(key),std::move(graph));
        }
    }
    std::string merged_calendar(const Impl&other)const{
        using Path=std::vector<unsigned char>;
        struct Record {Path choices;bool proved=false;std::map<std::string,std::shared_ptr<EpochGraph>> epochs;};
        struct Context {std::map<Path,Vector> forms;std::map<Path,Record> leaves;std::set<Path> blocked;};
        std::map<CalKey,Context> contexts;
        for(const auto*state:{this,&other})if(state->cal_index)for(const auto&entry:state->cal_index->roots){auto&context=contexts[wire_cal_key(entry.first)];std::vector<std::pair<std::ptrdiff_t,Path>> todo{{entry.second,{}}};
            while(!todo.empty()){auto item=std::move(todo.back());todo.pop_back();const auto link=item.first;
                if(!link)continue;if(link==-1){context.blocked.insert(std::move(item.second));continue;}
                if(link<-1){const auto&word=state->cal_records[static_cast<std::size_t>(-link-2)];auto hit=context.leaves.find(item.second);
                    if(hit!=context.leaves.end()){if(hit->second.choices!=word.choices)throw std::invalid_argument("conflicting calendar original PCs");hit->second.proved=hit->second.proved||word.proved;
                        for(const auto&epoch:word.epochs()){auto existing=hit->second.epochs.find(epoch.first);if(existing==hit->second.epochs.end()){hit->second.epochs.emplace(epoch.first,epoch.second);continue;}
                            auto merged=std::make_shared<EpochGraph>(*existing->second);for(const auto&node:epoch.second->nodes){auto prior=merged->nodes.find(node.first);if(prior==merged->nodes.end())merged->nodes.emplace(node.first,node.second);
                                else{if(prior->second.following!=node.second.following||prior->second.event.has_value()!=node.second.event.has_value())throw std::invalid_argument("conflicting calendar orbit edge");if(!prior->second.route)prior->second.route=node.second.route;}}
                            existing->second=std::move(merged);
                        }
                    }
                    else context.leaves.emplace(std::move(item.second),Record{word.choices,word.proved,word.epochs()});continue;}
                const auto&node=state->cal_nodes[static_cast<std::size_t>(link-1)];auto hit=context.forms.find(item.second);
                if(hit!=context.forms.end()&&!same_vector(hit->second,node.form))throw std::invalid_argument("conflicting calendar original forms");context.forms[item.second]=node.form;
                auto right=item.second;right.push_back(1);item.second.push_back(0);todo.emplace_back(node.child[1],std::move(right));todo.emplace_back(node.child[0],std::move(item.second));
            }
        }
        std::map<CalKey,std::ptrdiff_t> roots;std::vector<BinaryNode> merged_nodes;std::vector<Record> merged_records;
        for(auto&entry:contexts){auto&context=entry.second;std::set<Path> prefixes;for(const auto&leaf:context.leaves){if(context.forms.count(leaf.first))throw std::invalid_argument("calendar leaf conflicts with branch");for(std::size_t j=0;j<=leaf.first.size();++j)prefixes.insert(Path(leaf.first.begin(),leaf.first.begin()+j));}
            std::set<Path> holes;for(const auto&block:context.blocked){bool covered=false;for(std::size_t j=0;j<=block.size();++j)if(context.leaves.count(Path(block.begin(),block.begin()+j))){covered=true;break;}if(covered)continue;
                std::vector<Path> todo{block};while(!todo.empty()){auto path=std::move(todo.back());todo.pop_back();if(context.leaves.count(path))continue;if(!prefixes.count(path)){holes.insert(std::move(path));continue;}auto right=path;right.push_back(1);path.push_back(0);todo.push_back(std::move(right));todo.push_back(std::move(path));}}
            std::map<Path,std::ptrdiff_t> links;for(const auto&hole:holes)links[hole]=-1;
            for(const auto&leaf:context.leaves){merged_records.push_back(leaf.second);links[leaf.first]=-static_cast<std::ptrdiff_t>(merged_records.size())-1;}
            std::vector<Path> order;for(const auto&form:context.forms)order.push_back(form.first);
            std::sort(order.begin(),order.end(),[](const Path&a,const Path&b){return a.size()!=b.size()?a.size()>b.size():a<b;});
            for(const auto&path:order){auto left=path,right=path;left.push_back(0);right.push_back(1);BinaryNode node;node.form=context.forms[path];node.child[0]=links[left];node.child[1]=links[right];merged_nodes.push_back(std::move(node));links[path]=static_cast<std::ptrdiff_t>(merged_nodes.size());}
            roots[entry.first]=links[Path()];
        }
        std::string out;wire_tuple(out,5);wire_int(out,2);wire_tuple(out,roots.size());for(const auto&entry:roots){wire_tuple(out,2);wire_tuple(out,3);wire_z(out,Z(std::get<0>(entry.first)));if(std::get<1>(entry.first)==n)wire_link(out,-1);else wire_int(out,std::get<1>(entry.first));wire_int(out,std::get<2>(entry.first));wire_link(out,entry.second);}
        wire_tuple(out,merged_nodes.size());for(const auto&node:merged_nodes){wire_tuple(out,3);wire_tuple(out,node.form.size());for(const auto&z:node.form)wire_z(out,z);wire_link(out,node.child[0]);wire_link(out,node.child[1]);}
        wire_tuple(out,merged_records.size());std::size_t epochs=0;for(const auto&record:merged_records){wire_tuple(out,2);wire_tuple(out,record.choices.size());for(auto b:record.choices)wire_int(out,b);wire_int(out,record.proved?1:0);epochs+=record.epochs.size();}
        wire_tuple(out,epochs);for(std::size_t j=0;j<merged_records.size();++j)for(const auto&entry:merged_records[j].epochs){wire_tuple(out,3);wire_int(out,j);wire_tuple(out,entry.second->signs.size());for(auto s:entry.second->signs)wire_link(out,s);out+=export_orbit(*entry.second);}return out;
    }
    // A finite coordinate is always <= cap. A target outside the cap sets
    // its BIG flag before adding in the unsigned lane, so overflow cannot occur.
    template<bool Trace,class Number> std::uint64_t packed_abstract(std::vector<Number>&x,std::uint64_t&bits,
            const Number&cap,const std::vector<unsigned char>*core_consumed){
        constexpr bool gmp=std::is_same_v<Number,Z>;
        const auto active=[](const Number& value){if constexpr(std::is_same_v<Number,Z>)return nonzero(value);else return value!=0;};
        const auto clear=[](Number& value){if constexpr(std::is_same_v<Number,Z>)mpz_set_ui(value.v,0);else value=0;};
        const auto less_equal=[](const Number& a,const Number& b){if constexpr(std::is_same_v<Number,Z>)return mpz_cmp(a.v,b.v)<=0;else return a<=b;};
        const auto subtract_amount=[](Number& a,const Number& b){if constexpr(std::is_same_v<Number,Z>)mpz_sub(a.v,a.v,b.v);else a-=b;};
        const auto add_amount=[&](Number& a,const Number& b){
            if constexpr(std::is_same_v<Number,Z>){mpz_add(a.v,a.v,b.v);return mpz_cmp(a.v,cap.v)<=0;}
            else{if(b>cap-a)return false;a+=b;return true;}
        };
        std::uint64_t policy=0;const auto& rows=std::get<0>(packed);
        if constexpr(!Trace)stats.row_visits+=rows.size();
        for(const auto&r:rows){const unsigned ng=(r.flags>>1)&3;
            if(ng&&!(bits&(std::uint64_t(1)<<r.g))&&!active(x[r.g])){if constexpr(Trace)policy=policy*UINT64_C(1099511628211)+1;continue;}
            if(ng==2&&!(bits&(std::uint64_t(1)<<r.h))&&!active(x[r.h])){if constexpr(Trace)policy=policy*UINT64_C(1099511628211)+2;continue;}
            auto source=r.a;const auto a_bit=std::uint64_t(1)<<r.a;const bool qbig=!(r.flags&1)&&(bits&a_bit)!=0;
            if(r.flags&1){const auto b_bit=std::uint64_t(1)<<r.b;const bool a_big=(bits&a_bit)!=0,b_big=(bits&b_bit)!=0;
                if(a_big&&b_big)throw std::logic_error("two BIG delta sources violate total-flow certificate");
                source=a_big?r.b:b_big?r.a:less_equal(x[r.a],x[r.b])?r.a:r.b;
                if constexpr(Trace)policy=policy*UINT64_C(1099511628211)+(source==r.a?3u:4u);
                if(!active(x[source]))continue;const auto other=source==r.a?r.b:r.a;
                if(!(bits&(std::uint64_t(1)<<other)))subtract_amount(x[other],x[source]);
            }else if constexpr(Trace)policy=policy*UINT64_C(1099511628211)+3;
            if(!qbig&&!active(x[source]))continue;
            const unsigned nt=r.flags>>3;std::size_t move_to=std::numeric_limits<std::size_t>::max();
            for(unsigned j=0;j<nt;++j){const auto v=j?r.v:r.u;const auto flag=std::uint64_t(1)<<v;
                if(bits&flag)continue;if(qbig||(core_consumed&&!(*core_consumed)[v])){bits|=flag;clear(x[v]);continue;}
                if constexpr(gmp)if(move_to==std::numeric_limits<std::size_t>::max()&&!active(x[v])){move_to=v;continue;}
                if(!add_amount(x[v],x[source])){bits|=flag;clear(x[v]);}
            }
            if constexpr(gmp){if(move_to!=std::numeric_limits<std::size_t>::max())mpz_swap(x[move_to].v,x[source].v);else clear(x[source]);}
            else clear(x[source]);
            bits&=~(std::uint64_t(1)<<source);
        }
        if constexpr(!Trace)++stats.bounded_passes;
        return policy;
    }
    template<bool Trace=false> std::uint64_t abstract_pass(Vector&x,Z&mask,const Z&cap,const std::vector<unsigned char>*core_consumed=nullptr){
        if(n<=64){
            std::uint64_t bits=0;if(!to_u64(mask,bits))throw std::logic_error("abstract mask exceeds variable width");const auto original_mask=bits;
            const auto policy=packed_abstract<Trace>(x,bits,cap,core_consumed);
            if(bits!=original_mask)set_u64(mask,bits);
            return policy;
        }
        for(const auto&r:original){++stats.row_visits;bool enabled=true;for(unsigned j=0;j<r.size[1];++j){auto v=r.variable[1][j];if(!bit(mask,v)&&!nonzero(x[v])){enabled=false;break;}}if(!enabled)continue;
            const auto a=r.variable[0][0];auto source=a;bool qbig=r.size[0]==1&&bit(mask,a);
            if(r.size[0]==2){const auto b=r.variable[0][1];if(bit(mask,a)&&bit(mask,b))throw std::logic_error("two BIG delta sources violate total-flow certificate");source=bit(mask,a)?b:bit(mask,b)?a:mpz_cmp(x[a].v,x[b].v)<=0?a:b;const auto other=source==a?b:a;if(!bit(mask,other))mpz_sub(x[other].v,x[other].v,x[source].v);}
            if(!qbig&&!nonzero(x[source]))continue;
            for(unsigned j=0;j<r.size[2];++j){auto v=r.variable[2][j];if(bit(mask,v))continue;if(qbig||(core_consumed&&!(*core_consumed)[v])){bit_set(mask,v);mpz_set_ui(x[v].v,0);continue;}
                mpz_add(x[v].v,x[v].v,x[source].v);if(mpz_cmp(x[v].v,cap.v)>0){bit_set(mask,v);mpz_set_ui(x[v].v,0);}}
            mpz_set_ui(x[source].v,0);bit_clear(mask,source);
        }++stats.bounded_passes;return 0;
    }
    bool calendar_admission()const{
        return n<=16&&cal_root_count()+cal_nodes.size()+cal_extra_nodes<limits.regions&&
            limits.cache_bytes-cal_bytes>=128&&(!ledger||(ledger->nodes()<ledger->max_nodes()&&ledger->max_bytes()-ledger->bytes()>=128));
    }
    std::size_t observed_calendar_phase(Vector state,Z mask,const Z&cap,const Z&remaining,std::size_t preferred){
        // A bounded trace only orders candidates. A hash collision cannot
        // justify a skip; the calendar checks the original guards and minima.
        std::array<std::uint64_t,24> history{};
        for(std::size_t j=0;j<history.size()&&mpz_cmp_ui(remaining.v,static_cast<unsigned long>(j))>0;++j){
            history[j]=abstract_pass<true>(state,mask,cap);
            const auto length=j+1,period=length/2;
            if(length%2||period==preferred||!(period==2||period==3||period==4||period==6||period==8||period==12))continue;
            if(std::equal(history.begin(),history.begin()+period,history.begin()+period))return period;
        }return 0;
    }
    struct CalendarChoice {CalWord* word;Vector synthetic;CalAnswer answer;};
    std::optional<CalendarChoice> select_calendar(const Vector&values,const Z&mask,const Z&cap,
            const Z&remaining,std::optional<std::size_t>stop,std::size_t&preferred,bool allow_weak=true){
        constexpr std::size_t alternatives[]={2,3,4,6,8,12};
        std::optional<Vector> synthetic;
        std::optional<CalAnswer> weak;std::size_t weak_index=0;
        auto attempt=[&](std::size_t phases,bool cook)->std::optional<CalendarChoice>{
            if(mpz_cmp_ui(remaining.v,static_cast<unsigned long>(phases*2))<0)return std::nullopt;
            auto*word=cal_lookup(values,mask,cap,stop,phases,cook,synthetic);if(!word||!word->proved)return std::nullopt;
            Z count;mpz_fdiv_q_ui(count.v,remaining.v,static_cast<unsigned long>(phases));
            auto answer=calendar(*word,original,calendar_input(synthetic,values,cap),mask,count,stop,
                [&](std::size_t c,std::size_t b){return cal_reserve(c,b);},limits.regions);
            stats.calendar_steps+=answer.operations;
            if(!answer.valid)return std::nullopt;
            // A certified policy is not necessarily useful on this input.
            // In particular an alternating phase can invalidate p=1 after
            // every pass, indefinitely starving a useful two-pass word.
            // The failed window is input-specific; only lookup's structural
            // compilation and orbit data are retained.
            const auto minimum=static_cast<unsigned long>(((allow_weak?8u:16u)+phases-1)/phases);
            if(answer.terminal&&answer.terminal->kind!=1&&
                mpz_cmp_ui(answer.words.v,std::max(2ul,minimum))<0){
                if(allow_weak&&!weak){weak_index=static_cast<std::size_t>(word-cal_records.data());weak=std::move(answer);}
                return std::nullopt;
            }
            if(mpz_cmp_ui(answer.words.v,2)>=0)preferred=phases;
            return CalendarChoice{word,std::move(*synthetic),std::move(answer)};
        };
        if(auto result=attempt(preferred,true))return result;
        if(preferred!=1)if(auto result=attempt(1,true))return result;
        const auto observed=calendar_admission()&&original.size()<=64?
            observed_calendar_phase(values,mask,cap,remaining,preferred):0;
        if(observed)if(auto result=attempt(observed,true))return result;
        for(auto phases:alternatives)if(phases!=preferred&&phases!=observed)if(auto result=attempt(phases,false))return result;
        if(weak)return CalendarChoice{&cal_records[weak_index],std::move(*synthetic),std::move(*weak)};
        return std::nullopt;
    }
    bool numeric_calendar(Vector&values,Z&remaining,Z&elapsed,std::optional<std::size_t>stop,
            bool&terminated,bool termination_only){
        const Z cap=bound(values,remaining.v);Vector finite=values;Z mask;
        for(std::size_t j=0;j<n;++j)if(mpz_cmp(finite[j].v,cap.v)>0){
            bit_set(mask,j);mpz_set_ui(finite[j].v,0);
        }
        std::size_t preferred=1;auto selection=select_calendar(finite,mask,cap,remaining,stop,preferred,false);
        if(!selection)return false;
        auto&choice=*selection;auto&answer=choice.answer;
        Z skipped;mpz_mul_ui(skipped.v,answer.words.v,static_cast<unsigned long>(choice.word->phases));
        const bool proved_stop=answer.terminal&&answer.terminal->kind==1;
        const bool no_output=termination_only&&(proved_stop||equal(skipped,remaining));
        if(!no_output&&nonzero(skipped)){
            if(nonzero(answer.mask)){
                auto recovered=replay_live({NumericRecipe{choice.word->matrix.materialize(),answer.words}},values,cap,limits.power_bits);
                if(!recovered)return false;values=std::move(*recovered);
            }else values=recover_cal(*choice.word,choice.synthetic,answer.words,answer.mask,cap);
        }
        mpz_add(elapsed.v,elapsed.v,skipped.v);mpz_sub(remaining.v,remaining.v,skipped.v);
        mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,skipped.v);
        if(no_output&&proved_stop){
            const auto tail=static_cast<unsigned long>(answer.terminal->phase+1);
            mpz_add_ui(elapsed.v,elapsed.v,tail);mpz_sub_ui(remaining.v,remaining.v,tail);
            mpz_add_ui(stats.jumped_passes.v,stats.jumped_passes.v,tail);terminated=true;
        }else if(answer.terminal){
            for(std::size_t phase=0;phase<=answer.terminal->phase;++phase){
                fullpass(values);mpz_add_ui(elapsed.v,elapsed.v,1);mpz_sub_ui(remaining.v,remaining.v,1);
                if(stop&&!nonzero(values[*stop])){terminated=true;break;}
            }
        }
        return true;
    }
    struct Bounded {
        Vector values;
        Z mask,steps,cap;
        bool terminated=false,never=false,recipes_complete=false;
        std::vector<NumericRecipe> recipes;
        std::optional<Vector> replay_origin;
    };
    Bounded flow(const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop,bool keep_recipes=false,const Z*phase_cap=nullptr){
        Bounded out;out.values=input;const Z cap=phase_cap?*phase_cap:bound(input,horizon);out.cap=cap;out.recipes_complete=keep_recipes&&n<std::numeric_limits<std::size_t>::max()&&(n+1)<=limits.matrix_cells/(n+1)&&original.size()<=limits.work/(n+1);std::size_t recipe_bytes=0;
        auto record=[&](const FrozenRows&matrix,const Z&count){if(!out.recipes_complete||!nonzero(count))return;std::size_t cost=64;for(const auto&row:matrix)for(const auto&z:row)cost+=sizeof(Z)+mpz_size(z.v)*sizeof(mp_limb_t);
            if(cost>limits.cache_bytes-recipe_bytes){out.recipes_complete=false;out.recipes.clear();return;}recipe_bytes+=cost;out.recipes.push_back(NumericRecipe{matrix.materialize(),count});};
        auto record_one=[&](){if(out.recipes_complete){auto word=compile_cal(n,original,out.values,out.mask,cap,stop,1);record(word.matrix,Z(1));}};
        for(std::size_t j=0;j<n;++j)if(mpz_cmp(out.values[j].v,cap.v)>0){bit_set(out.mask,j);mpz_set_ui(out.values[j].v,0);}
        if(stop&&!bit(out.mask,*stop)&&!nonzero(out.values[*stop])){out.terminated=true;return out;}
        Z remaining;mpz_set(remaining.v,horizon);Vector checkpoint=out.values;Z checkpoint_mask=out.mask,checkpoint_date;
        std::size_t cycle_power=1,cycle_length=0,preferred=1;unsigned long cooldown=0;
        bool phase_tried=phase_cap!=nullptr;
        bool guards_pending=!phase_cap&&(keep_recipes||stop)&&!next_plan&&!local_calendar()&&(!guards_checked||guards);
        const PassWork before(stats);
        const auto finish_tail=[&](Result complete,bool exact,const PassWork& prefix){
            if(exact)mpz_add(complete.steps.v,complete.steps.v,out.steps.v);
            else prefix.discard_since(before,stats);
            out.values=std::move(complete.values);out.mask=Z();out.steps=std::move(complete.steps);
            out.terminated=complete.terminated;out.never=complete.status==Status::never;
            out.recipes.clear();out.recipes_complete=false;
        };
        const auto prior_passes=stats.bounded_passes;
        while(nonzero(remaining)){
            if(!phase_cap&&limits.accelerate&&!flat_attempted&&mpz_cmp_ui(out.steps.v,32)>=0&&mpz_cmp_ui(remaining.v,256)>=0&&prepare_flat()){
                const bool exact=!nonzero(out.mask);
                if(!exact)PassWork(stats).discard_since(before,stats);
                auto complete=run_flat(exact?out.values:input,exact?remaining.v:horizon,stop,keep_recipes);
                if(exact){
                    mpz_add(complete.steps.v,complete.steps.v,out.steps.v);
                    if(keep_recipes&&nonzero(complete.mask)){
                        out.cap=bound(out.values,remaining.v);
                        out.replay_origin=std::move(out.values);
                    }
                }
                out.values=std::move(complete.values);out.mask=std::move(complete.mask);
                out.steps=std::move(complete.steps);out.terminated=complete.terminated;
                out.never=complete.never;out.recipes=std::move(complete.recipes);
                out.recipes_complete=keep_recipes;
                return out;
            }
            if(!equal(out.steps,checkpoint_date)){
                bool repeated=equal(out.mask,checkpoint_mask);for(std::size_t j=0;repeated&&j<n;++j)repeated=equal(out.values[j],checkpoint[j]);
                if(stop&&!keep_recipes&&!repeated&&mpz_cmp_ui(out.steps.v,32)>=0&&mpz_cmp_ui(remaining.v,256)>=0){
                    const auto slice=sliced_coordinates();
                    if(slice&&same_slice_abstract(slice,out.values,out.mask,checkpoint,checkpoint_mask)){
                        ++stats.cycle_hits;out.never=true;return out;
                    }
                }
                if(repeated){
                    // With an exact consumed core, BIG coordinates are only
                    // monotone observers. Their repeated positivity flags
                    // prove a global cycle even under a horizon-scoped bound.
                    bool exact_core=true;for(std::size_t j=0;exact_core&&j<n;++j)if(consumed[j]&&bit(out.mask,j))exact_core=false;
                    if(stop&&!keep_recipes&&!global_bound()&&!exact_core){const auto slice=sliced_coordinates();
                        exact_core=slice&&same_slice_abstract(slice,out.values,out.mask,checkpoint,checkpoint_mask);}
                    if(stop&&(phase_cap||global_bound()||exact_core)){out.never=true;if(!keep_recipes){++stats.cycle_hits;return out;}}
                    Z period,tail,skip;mpz_sub(period.v,out.steps.v,checkpoint_date.v);mpz_mod(tail.v,remaining.v,period.v);mpz_sub(skip.v,remaining.v,tail.v);if(nonzero(skip)){out.recipes_complete=false;out.recipes.clear();}mpz_add(out.steps.v,out.steps.v,skip.v);mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,skip.v);remaining=std::move(tail);++stats.cycle_hits;if(!nonzero(remaining))break;checkpoint=out.values;checkpoint_mask=out.mask;checkpoint_date=out.steps;cycle_power=1;cycle_length=0;
                }
                else if(++cycle_length==cycle_power){checkpoint=out.values;checkpoint_mask=out.mask;checkpoint_date=out.steps;cycle_length=0;if(cycle_power<=std::numeric_limits<std::size_t>::max()/2)cycle_power*=2;}
            }
            bool advanced=false;
            if(limits.accelerate&&!cooldown&&mpz_cmp_ui(remaining.v,16)>0){if(auto selected=select_calendar(out.values,out.mask,cap,remaining,stop,preferred)){
                auto*word=selected->word;auto&answer=selected->answer;
                record(word->matrix,answer.words);
                out.values=recover_cal(*word,selected->synthetic,answer.words,answer.mask,cap);out.mask=std::move(answer.mask);
                Z passes;mpz_mul_ui(passes.v,answer.words.v,static_cast<unsigned long>(word->phases));mpz_add(out.steps.v,out.steps.v,passes.v);mpz_sub(remaining.v,remaining.v,passes.v);mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,passes.v);
                if(answer.terminal){for(std::size_t phase=0;phase<=answer.terminal->phase;++phase){record_one();abstract_pass(out.values,out.mask,cap);mpz_add_ui(out.steps.v,out.steps.v,1);mpz_sub_ui(remaining.v,remaining.v,1);if(stop&&!bit(out.mask,*stop)&&!nonzero(out.values[*stop])){out.terminated=true;return out;}}
                    if(mpz_cmp_ui(answer.words.v,1)<=0)cooldown=16;
                }
                advanced=true;
            }if(!advanced)cooldown=std::max<unsigned long>(16,limits.probe_after);}
            if(advanced)continue;
            if(guards_pending&&stats.bounded_passes-prior_passes>=32&&mpz_cmp_ui(remaining.v,32768)>=0){
                guards_pending=false;
                const bool exact=!nonzero(out.mask);
                const auto& origin=exact?out.values:input;
                if(auto* branch=guard_branch(origin,true)){
                    const PassWork prefix(stats);
                    if(auto complete=run_guards(*branch,origin,exact?remaining.v:horizon,stop,keep_recipes)){
                        finish_tail(std::move(*complete),exact,prefix);
                        return out;
                    }
                    PassWork(stats).discard_since(prefix,stats);
                }
            }
            if(!phase_cap&&try_linear(out.steps,remaining)){
                const bool exact=!nonzero(out.mask);
                const PassWork prefix(stats);
                if(auto complete=run_linear(exact?out.values:input,exact?remaining.v:horizon,stop,keep_recipes)){
                    finish_tail(std::move(*complete),exact,prefix);
                    return out;
                }
            }
            if(!phase_cap&&!global_bound()&&mpz_cmp_ui(remaining.v,32768)>=0&&mpz_cmp_ui(out.steps.v,32)>=0){
                const bool exact=!nonzero(out.mask);
                const auto& origin=exact?out.values:input;
                const auto tail=exact?remaining.v:horizon;
                const PassWork prefix(stats);
                const auto attempt=[&](auto evaluate){
                    const PassWork start(stats);
                    auto result=evaluate();
                    if(!result)PassWork(stats).discard_since(start,stats);
                    return result;
                };
                std::optional<Result> complete;
                ControlScratch scratch;
                if(!phase_tried){
                    phase_tried=true;
                    if(prepare_phase(1))complete=attempt([&]{return run_phase(origin,tail,stop,keep_recipes);});
                }
                if(!complete&&try_extension(out.steps,remaining,!keep_recipes,&scratch))
                    complete=run_calendar(*extended_plan(!keep_recipes),original,origin,tail,stop,keep_recipes,stats,limits.power_bits);
                if(!complete&&try_next(out.steps,remaining,&scratch))
                    complete=attempt([&]{return run_next(origin,tail,stop,keep_recipes);});
                if(!complete&&try_local(stats.bounded_passes-prior_passes>=32,remaining,&scratch))
                    complete=attempt([&]{return run_local(origin,tail,stop,keep_recipes);});
                if(!complete&&!keep_recipes&&stop&&stats.bounded_passes-prior_passes>=32&&try_prepare_late(horizon,&scratch))
                    complete=attempt([&]{return run_late(origin,tail,*stop);});
                if(complete){
                    finish_tail(std::move(*complete),exact,prefix);
                    return out;
                }
            }
            if(cooldown)--cooldown;record_one();abstract_pass(out.values,out.mask,cap);mpz_add_ui(out.steps.v,out.steps.v,1);mpz_sub_ui(remaining.v,remaining.v,1);
            if(stop&&!bit(out.mask,*stop)&&!nonzero(out.values[*stop])){out.terminated=true;return out;}
        }return out;
    }
    bool same_core(const Vector&a,const Vector&b)const{for(std::size_t j=0;j<n;++j)if(consumed[j]?!equal(a[j],b[j]):nonzero(a[j])!=nonzero(b[j]))return false;return true;}
    std::optional<Result> probe_cycle(const Vector& input,mpz_srcptr horizon){
        const auto rows=original.size(),bits=mpz_sizeinbase(horizon,2);
        if(n>16||!rows||rows>64||bits>4096)return std::nullopt;
        const auto budget=std::min<std::size_t>(2112,std::min<std::size_t>(32768,limits.work)/rows);
        // Bound accumulated exterior values and the literal tail before
        // allowing a speculative run under the console's numeric limit.
        if(!budget||!bounded_bits(input,512)||
           (numeric_limit::bits&&513+bits+budget*rows>numeric_limit::bits))return std::nullopt;
        Vector state=input,anchor=input;
        const auto& instructions=std::get<0>(packed);
        Statistics probe_stats;
        // Keep declined work out of the exact evaluator's admission hints.
        const auto replay=[&](){pass(instructions,state,0,probe_stats);++probe_stats.literal_passes;};
        unsigned long period=0,power=1;
        for(unsigned long at=1;at<=budget;++at){
            replay();
            if(!bounded_bits(state,512))break;
            ++period;
            if(same_core(state,anchor)){
                Z remaining,repeats;
                mpz_sub_ui(remaining.v,horizon,at);
                const auto tail=mpz_tdiv_q_ui(repeats.v,remaining.v,period);
                if(at+tail>budget)break;
                // The same consumed values and positivity flags repeat all
                // row decisions. Exterior writes add the same amount.
                Z delta;
                for(std::size_t i=0;i<n;++i)if(!consumed[i]){
                    mpz_sub(delta.v,state[i].v,anchor[i].v);
                    if(nonzero(delta))mpz_addmul(state[i].v,delta.v,repeats.v);
                }
                for(unsigned long phase=0;phase<tail;++phase)replay();
                stats.literal_passes+=at+tail;
                stats.row_visits+=probe_stats.row_visits;
                mpz_sub_ui(remaining.v,remaining.v,tail);
                mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,remaining.v);
                ++stats.cycle_hits;
                Result out;
                out.values=std::move(state);
                mpz_set(out.steps.v,horizon);
                return out;
            }
            if(period==power){
                if(at<=127){
                    bool growing=false;
                    for(std::size_t i=0;i<n&&!growing;++i)
                        growing=consumed[i]&&mpz_sizeinbase(state[i].v,2)>
                            std::max<std::size_t>(64,mpz_sizeinbase(anchor[i].v,2)+12);
                    if(growing)break;
                }
                anchor=state;
                power*=2;
                period=0;
            }
        }
        stats.probe_literal_passes+=probe_stats.literal_passes;
        stats.probe_row_visits+=probe_stats.row_visits;
        return std::nullopt;
    }
    std::uint64_t sliced_coordinates(){
        if(delta_slice)return delta_slice==UINT64_MAX?0:delta_slice;
        delta_slice=UINT64_MAX;
        if(n>64||!has_delta||original.size()>limits.work/std::max<std::size_t>(1,n))return 0;
        std::uint64_t mask=0,previous=0;
        for(const auto&r:original)if(r.size[0]==2)
            mask|=(UINT64_C(1)<<r.variable[0][0])|(UINT64_C(1)<<r.variable[0][1]);
        // All sources of delta are numeric. Include every ordinary numeric
        // predecessor, irrespective of its guard or original-PC position.
        do{previous=mask;for(auto pc=original.size();pc;--pc){const auto&r=original[pc-1];
            if(r.size[0]!=1)continue;
            for(unsigned j=0;j<r.size[2];++j)if(mask&(UINT64_C(1)<<r.variable[2][j])){
                mask|=UINT64_C(1)<<r.variable[0][0];break;
            }
        }}while(previous!=mask);
        for(std::size_t j=0;j<n;++j)if(consumed[j]&&!(mask&(UINT64_C(1)<<j))){delta_slice=mask;return mask;}
        return 0;
    }
    bool same_slice(std::uint64_t slice,const Vector&a,const Vector&b)const{
        for(std::size_t j=0;j<n;++j)if(slice&(UINT64_C(1)<<j)?!equal(a[j],b[j]):nonzero(a[j])!=nonzero(b[j]))return false;
        return true;
    }
    bool same_slice64(std::uint64_t slice,const std::vector<std::uint64_t>&a,const std::vector<std::uint64_t>&b)const{
        for(std::size_t j=0;j<n;++j)if(slice&(UINT64_C(1)<<j)?a[j]!=b[j]:(a[j]!=0)!=(b[j]!=0))return false;
        return true;
    }
    bool same_slice_abstract(std::uint64_t slice,const Vector&a,const Z&am,const Vector&b,const Z&bm)const{
        for(std::size_t j=0;j<n;++j){const bool big_a=bit(am,j),big_b=bit(bm,j);
            if(slice&(UINT64_C(1)<<j)){if(big_a||big_b||!equal(a[j],b[j]))return false;}
            else if((big_a||nonzero(a[j]))!=(big_b||nonzero(b[j])))return false;
        }return true;
    }
    bool sliced_ray(std::uint64_t slice,const Vector&current,const Vector&previous,
            const std::vector<std::uint64_t>&small_previous,bool was_small)const{
        Z factor,product,old_small;
        for(std::size_t j=0;j<n;++j){
            const bool old_nonzero=was_small?small_previous[j]!=0:nonzero(previous[j]);
            if(old_nonzero!=nonzero(current[j]))return false;
            if(!old_nonzero||!(slice&(UINT64_C(1)<<j)))continue;
            if(was_small)set_u64(old_small,small_previous[j]);const auto&old=was_small?old_small:previous[j];
            if(!nonzero(factor)){
                mpz_tdiv_qr(factor.v,product.v,current[j].v,old.v);
                if(nonzero(product)||mpz_cmp_ui(factor.v,2)<0)return false;
            }else{mpz_mul(product.v,factor.v,old.v);if(!equal(product,current[j]))return false;}
        }return nonzero(factor);
    }
    struct SliceLayout {
        static constexpr unsigned char exterior=255;
        std::array<unsigned char,64> local{};
        explicit SliceLayout(std::uint64_t slice){unsigned char at=0;
            for(std::size_t j=0;j<local.size();++j)local[j]=slice&(UINT64_C(1)<<j)?at++:exterior;}
    };
    struct SliceState {Vector numbers;std::uint64_t mask=0;};
    static bool slice_equal(const SliceState&a,const SliceState&b){return a.mask==b.mask&&same_vector(a.numbers,b.numbers);}
    static bool slice_positive(const SliceLayout&layout,const SliceState&state,std::size_t j){
        const auto k=layout.local[j];return k==SliceLayout::exterior?(state.mask&(UINT64_C(1)<<j))!=0:nonzero(state.numbers[k]);
    }
    SliceState slice_state(const SliceLayout&layout,const Vector&values)const{
        SliceState state;for(std::size_t j=0;j<n;++j)if(layout.local[j]!=SliceLayout::exterior)state.numbers.push_back(values[j]);
            else if(nonzero(values[j]))state.mask|=UINT64_C(1)<<j;
        return state;
    }
    void slice_pass(const SliceLayout&layout,SliceState&state,const std::vector<Packed<std::uint8_t>>& rows)const{
        for(const auto&r:rows){const unsigned ng=(r.flags>>1)&3;
            if((ng&&!slice_positive(layout,state,r.g))||(ng==2&&!slice_positive(layout,state,r.h)))continue;
            auto a=layout.local[r.a];const Z* amount=nullptr;
            if(a==SliceLayout::exterior){
                const auto flag=UINT64_C(1)<<r.a;if(!(state.mask&flag))continue;
                state.mask&=~flag;
            }else{
                if(r.flags&1){auto b=layout.local[r.b];if(mpz_cmp(state.numbers[a].v,state.numbers[b].v)>0)std::swap(a,b);
                    if(!nonzero(state.numbers[a]))continue;mpz_sub(state.numbers[b].v,state.numbers[b].v,state.numbers[a].v);}
                amount=&state.numbers[a];if(!nonzero(*amount))continue;
            }
            const unsigned nt=r.flags>>3;
            for(unsigned j=0;j<nt;++j){const auto v=j?r.v:r.u;const auto k=layout.local[v];
                if(k==SliceLayout::exterior)state.mask|=UINT64_C(1)<<v;
                else{if(!amount)throw std::logic_error("exterior feeds a sliced numeric coordinate");
                    mpz_add(state.numbers[k].v,state.numbers[k].v,amount->v);}
            }
            if(amount)mpz_set_ui(state.numbers[a].v,0);
        }
    }
    void slice_pass(const SliceLayout&layout,SliceState&state)const{slice_pass(layout,state,std::get<0>(packed));}
    Zero slice_decide(const Vector&input,std::size_t variable,std::uint64_t slice,
                      const std::vector<Packed<std::uint8_t>>&rows){
        const SliceLayout layout(slice);auto state=slice_state(layout,input),checkpoint=state;
        Zero result;result.certificate=ProofKind::core_bounded;Z power(1),period;
        for(;;){slice_pass(layout,state,rows);++stats.bounded_passes;stats.row_visits+=rows.size();
            mpz_add_ui(result.steps.v,result.steps.v,1);mpz_add_ui(period.v,period.v,1);
            if(!slice_positive(layout,state,variable)){result.status=Status::found;return result;}
            if(slice_equal(state,checkpoint)){++stats.cycle_hits;result.status=Status::never;return result;}
            if(equal(period,power)){checkpoint=state;mpz_set_ui(period.v,0);mpz_mul_2exp(power.v,power.v,1);}
        }
    }
    // Verified RATE/LADDER primary weights are weakly decreasing by row.
    // If positive on every retained number, that gives a finite quotient
    // (bounded numbers x all exterior masks), irrespective of exterior
    // magnitudes. Brent decides the first zero without computing a bound.
    std::optional<Zero> sliced_global(const Vector&input,std::size_t variable){
        if(!limits.accelerate||(proof.kind!=ProofKind::rate_flow&&proof.kind!=ProofKind::ladder_flow))return std::nullopt;
        const auto slice=sliced_coordinates();if(!slice)return std::nullopt;
        for(std::size_t j=0;j<n;++j)if((slice&(UINT64_C(1)<<j))&&!positive(proof.weights[j]))return std::nullopt;
        return slice_decide(input,variable,slice,std::get<0>(packed));
    }
    std::optional<Result> run_phase(const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop,bool full){
        Result result;result.values=input;
        if(stop&&!nonzero(input[*stop])){result.status=Status::found;result.terminated=true;return result;}
        Z remaining;
        if(horizon)mpz_set(remaining.v,horizon);
        for(std::size_t j=0;j<phase_plan->prefix&&(!horizon||nonzero(remaining));++j){
            fullpass(result.values);mpz_add_ui(result.steps.v,result.steps.v,1);
            if(horizon)mpz_sub_ui(remaining.v,remaining.v,1);
            if(stop&&!nonzero(result.values[*stop])){
                result.first_zero=result.steps;result.terminated=true;result.status=Status::found;return result;
            }
        }
        if(horizon&&!nonzero(remaining))return result;
        if(phase_plan->kind==2){
            if(horizon||!stop||full)return std::nullopt;
            auto zero=slice_decide(result.values,*stop,phase_plan->core,phase_plan->active);
            mpz_add(result.steps.v,result.steps.v,zero.steps.v);result.status=zero.status;
            result.terminated=zero.status==Status::found;
            if(result.terminated)result.first_zero=result.steps;
            return result;
        }
        Z cap;
        for(std::size_t v=0;v<n;++v)if(phase_plan->weights[v])mpz_addmul_ui(cap.v,result.values[v].v,phase_plan->weights[v]);
        if(!horizon){
            mpz_add_ui(remaining.v,cap.v,1);
            mpz_mul_2exp(remaining.v,remaining.v,static_cast<mp_bitcnt_t>(n));
        }
        auto out=flow(result.values,remaining.v,stop,full,&cap);
        if(full){
            if(!nonzero(out.mask))result.values=std::move(out.values);
            else if(out.recipes_complete){
                auto recovered=replay_live(out.recipes,result.values,cap,limits.power_bits);
                if(!recovered)return std::nullopt;
                result.values=std::move(*recovered);
            }else return std::nullopt;
        }
        mpz_add(result.steps.v,result.steps.v,out.steps.v);result.terminated=out.terminated;
        result.status=out.terminated?Status::found:out.never||!horizon?Status::never:Status::up_to;
        if(out.terminated)result.first_zero=result.steps;
        return result;
    }
    bool replay_slice(std::uint64_t slice,Vector&values,std::vector<std::uint64_t>&small_values,bool&small,
            Z&remaining,Z&elapsed){
        if(n>16||n>limits.matrix_cells/n||original.size()>limits.work/n/n)return false;
        const SliceLayout layout(slice);Vector expanded;
        if(small){expanded.resize(n);for(std::size_t j=0;j<n;++j)set_u64(expanded[j],small_values[j]);}
        const auto&start=small?expanded:values;
        if(!bounded_bits(start,limits.power_bits))return false;
        const auto initial=slice_state(layout,start);auto trace=initial;
        const auto max_period=std::min<std::size_t>(64,limits.work/n/n/original.size());
        std::size_t period=1;
        for(;period<=max_period;++period){slice_pass(layout,trace);if(slice_equal(trace,initial))break;}
        if(period>max_period||mpz_cmp_ui(remaining.v,static_cast<unsigned long>(2*period))<0)return false;
        // One period on the actual input gives the exact original-PC matrix.
        // Repeated slice state proves that the policy repeats, including all
        // exterior guards. Only the final numeric reconstruction can decline.
        auto block=compile_region(n,original,&start,nullptr,period,false);
        for(const auto&row:block.matrix)if(!bounded_bits(row,limits.coefficient_bits))return false;
        Z repeats;const auto tail=mpz_fdiv_q_ui(repeats.v,remaining.v,static_cast<unsigned long>(period));
        // At each block boundary N is fixed. Drop its unexcited signed
        // matrix modes, and the exterior coordinates proved always zero at
        // this cut. The live exterior evolves by a nonnegative affine map.
        std::vector<std::size_t> live;
        for(std::size_t j=0;j<n;++j)if((initial.mask&(UINT64_C(1)<<j))!=0)live.push_back(j);
        const auto width=live.size();Dense affine(width+1,Vector(width+1));Vector exterior(width+1);
        for(std::size_t i=0;i<width;++i){const auto v=live[i];exterior[i]=start[v];
            for(std::size_t j=0;j<width;++j){const auto&coefficient=block.matrix[v][live[j]];
                if(mpz_sgn(coefficient.v)<0)return false;affine[i][j]=coefficient;}
            for(std::size_t j=0;j<n;++j)if(slice&(UINT64_C(1)<<j))
                mpz_addmul(affine[i][width].v,block.matrix[v][j].v,start[j].v);
            if(mpz_sgn(affine[i][width].v)<0)return false;
        }
        mpz_set_ui(affine[width][width].v,1);mpz_set_ui(exterior[width].v,1);
        auto recovered=exact_apply_budget(std::move(affine),std::move(exterior),repeats,limits.power_bits);
        if(!recovered)return false;
        if(small)values=std::move(expanded);
        for(std::size_t i=0;i<width;++i)values[live[i]]=std::move((*recovered)[i]);
        small=false;small_values.clear();
        Z skip;mpz_sub_ui(skip.v,remaining.v,tail);mpz_add(elapsed.v,elapsed.v,skip.v);
        mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,skip.v);mpz_set_ui(remaining.v,tail);
        ++stats.cycle_hits;return true;
    }
    Result core_evaluate(const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop){
        Result out;out.values=input;Z remaining;mpz_set(remaining.v,horizon);
        Vector checkpoint=input;Z period,power(1);bool slice_attempted=false;
        while(nonzero(remaining)){
            if(limits.accelerate&&!flat_attempted&&mpz_cmp_ui(out.steps.v,32)>=0&&
               mpz_cmp_ui(remaining.v,256)>=0&&prepare_flat()){
                // This is the exact original pass boundary, including emitted
                // values and every STOP already checked by the CORE prefix.
                const PassWork before(stats);
                if(auto result=evaluate_flat(out.values,remaining.v,stop)){
                    mpz_add(result->steps.v,result->steps.v,out.steps.v);
                    if(result->terminated)result->first_zero=result->steps;
                    else if(out.status==Status::never)result->status=Status::never;
                    return std::move(*result);
                }
                PassWork(stats).discard_since(before,stats);
            }
            fullpass(out.values);mpz_add_ui(out.steps.v,out.steps.v,1);mpz_sub_ui(remaining.v,remaining.v,1);mpz_add_ui(period.v,period.v,1);
            if(stop&&!nonzero(out.values[*stop])){out.terminated=true;out.status=Status::found;out.first_zero=out.steps;return out;}
            if(same_core(out.values,checkpoint)){Z loops,tail,skip;mpz_fdiv_qr(loops.v,tail.v,remaining.v,period.v);mpz_mul(skip.v,loops.v,period.v);
                if(nonzero(loops))for(std::size_t j=0;j<n;++j)if(!consumed[j]){Z amount;mpz_sub(amount.v,out.values[j].v,checkpoint[j].v);if(mpz_sgn(amount.v)<0)throw std::logic_error("unconsumed CORE output decreased");mpz_addmul(out.values[j].v,amount.v,loops.v);}
                mpz_add(out.steps.v,out.steps.v,skip.v);mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,skip.v);remaining=std::move(tail);++stats.cycle_hits;if(stop)out.status=Status::never;
                checkpoint=out.values;mpz_set_ui(period.v,0);mpz_set_ui(power.v,1);
            }else{
                if(!slice_attempted&&n<=16&&mpz_cmp_ui(out.steps.v,32)>=0&&mpz_cmp_ui(remaining.v,256)>=0){
                    const auto slice=sliced_coordinates();if(slice&&same_slice(slice,out.values,checkpoint)){
                        slice_attempted=true;std::vector<std::uint64_t> unused;bool small=false;
                        if(replay_slice(slice,out.values,unused,small,remaining,out.steps)){
                            if(stop)out.status=Status::never;checkpoint=out.values;mpz_set_ui(period.v,0);mpz_set_ui(power.v,1);continue;
                        }
                    }
                }
                if(equal(period,power)){checkpoint=out.values;mpz_mul_2exp(power.v,power.v,1);mpz_set_ui(period.v,0);}
            }
        }return out;
    }
    void deny(std::ptrdiff_t parent,bool branch){
        if(parent<0)root=-1;else nodes[static_cast<std::size_t>(parent)].child[branch?1:0]=-1;
        blocked.push_back(parent<0?0:branch?parent+1:-parent-1);
        ++revision;
    }
    std::vector<std::vector<unsigned char>> blocked_prefixes()const{
        if(blocked.empty())return {};
        // The trie owns every denied edge. Keep its ID in RAM and recover
        // the existing ordered path representation only for persistence.
        std::vector<std::ptrdiff_t> parents(nodes.size(),0);
        for(std::size_t i=0;i<nodes.size();++i)for(unsigned side=0;side<2;++side){
            const auto child=nodes[i].child[side];
            if(child>0)parents[static_cast<std::size_t>(child-1)]=side?static_cast<std::ptrdiff_t>(i+1):-static_cast<std::ptrdiff_t>(i+1);
        }
        std::vector<std::vector<unsigned char>> prefixes;prefixes.reserve(blocked.size());
        for(auto edge:blocked){
            auto& prefix=prefixes.emplace_back();
            while(edge){
                prefix.push_back(static_cast<unsigned char>(edge>0));
                const auto node=static_cast<std::size_t>(edge>0?edge-1:-(edge+1));edge=parents[node];
            }
            std::reverse(prefix.begin(),prefix.end());
        }
        return prefixes;
    }
    Region* admit(Region leaf,std::ptrdiff_t parent,bool branch,std::size_t prefix){
        const auto needed=leaf.predicates.size()-prefix;const auto cost=region_cost(leaf)+128*needed;
        if(needed>limits.regions-nodes.size()||cost>limits.cache_bytes-bytes)return nullptr;
        for(const auto&row:leaf.matrix)if(!bounded_bits(row,limits.coefficient_bits))return nullptr;
        if(ledger&&!ledger->reserve(needed,cost))return nullptr;bytes+=cost;leaves.push_back(std::move(leaf));auto end=-static_cast<std::ptrdiff_t>(leaves.size())-1;
        for(std::size_t j=leaves.back().predicates.size();j>prefix;--j){
            const auto&p=leaves.back().predicates[j-1];BinaryNode node;node.form=p.form;form_pool().intern(node.form);node.child[p.positive?1:0]=end;
            nodes.push_back(std::move(node));end=static_cast<std::ptrdiff_t>(nodes.size());
        }
        if(parent<0)root=end;else nodes[static_cast<std::size_t>(parent)].child[branch?1:0]=end;
        ++stats.region_compiles;++revision;return &leaves.back();
    }
    Region* lookup(const Vector&x){
        auto link=root;std::ptrdiff_t parent=-1;bool branch=false;std::size_t depth=0;
        while(link>0){auto&node=nodes[static_cast<std::size_t>(link-1)];parent=link-1;branch=dot_sign(node.form,x)>0;link=node.child[branch?1:0];++depth;}
        if(link==-1)return nullptr;if(link<-1){++stats.region_hits;return &leaves[static_cast<std::size_t>(-link-2)];}
        if(n>limits.matrix_width||(n&&n>limits.matrix_cells/n)||(n&&original.size()>limits.work/n)){
            deny(parent,branch);return nullptr;
        }
        auto leaf=compile_region(n,original,&x,nullptr);auto result=admit(std::move(leaf),parent,branch,depth);
        if(!result)deny(parent,branch);return result;
    }
    bool clocks(Region&leaf){
        if(leaf.tested)return !leaf.failed;++revision;leaf.tested=true;
        auto fail=[&](){leaf.failed=true;compact_region(leaf);++stats.clock_failures;return false;};
        if(n>16||(n&&n>limits.work/n/n))return fail();
        Vector unit(n);
        std::optional<ClockMagnitude> magnitude;
        auto& rejected=ledger?ledger->impl->rejected_clocks:rejected_clocks;
        std::optional<std::string> matrix_blob;
        const auto matrix_key=[&]() -> const std::string& {
            if(!matrix_blob)matrix_blob=wire_matrix(leaf.matrix);
            return *matrix_blob;
        };
        std::optional<std::size_t> matrix_hash;
        const auto structural_matrix_hash=[&](){
            if(!matrix_hash){
                matrix_hash=leaf.matrix.size();
                for(const auto& row:leaf.matrix)hash_part(*matrix_hash,hash_form(row));
            }
            return *matrix_hash;
        };
        const auto bits=limits.coefficient_bits;
        const auto certify=[&](const Vector& reader,const auto& reader_key,const auto& reader_hash){
            const auto hash=[&](){
                auto value=structural_matrix_hash();
                hash_part(value,reader_hash());
                hash_part(value,bits);
                return value;
            };
            const auto probe=rejected.needs_hash()?std::optional<std::size_t>(hash()):std::nullopt;
            if(rejected.contains(probe.value_or(0),matrix_key,reader_key,bits)){
                ++stats.clock_rejection_hits;
                return std::shared_ptr<Clock>();
            }
            ++stats.clock_checks;
            if(!magnitude)magnitude=clock_magnitude(leaf.matrix);
            auto proof=certify_clock(leaf.matrix,reader,bits,&*magnitude);
            if(proof)return std::make_shared<Clock>(std::move(*proof));
            rejected.remember(probe?*probe:hash(),matrix_key(),reader_key(),bits,
                              ledger?ledger->max_bytes():limits.cache_bytes);
            return std::shared_ptr<Clock>();
        };
        std::optional<std::size_t> matrix_id;
        if(local_proofs)matrix_id=local_proofs->find_matrix(structural_matrix_hash(),leaf.matrix);
        for(std::size_t j=0;j<leaf.predicates.size()+n;++j){
            if(j>=leaf.predicates.size()){
                const auto variable=j-leaf.predicates.size();
                if(variable)mpz_set_ui(unit[variable-1].v,0);mpz_set_ui(unit[variable].v,1);
            }
            const auto&reader=j<leaf.predicates.size()?leaf.predicates[j].form:unit;
            std::optional<std::string> reader_blob;
            const auto reader_key=[&]() -> const std::string& {
                if(!reader_blob)reader_blob=wire_form(reader);
                return *reader_blob;
            };
            std::optional<std::size_t> reader_fingerprint;
            const auto reader_hash=[&](){
                if(!reader_fingerprint)reader_fingerprint=hash_form(reader);
                return *reader_fingerprint;
            };
            std::shared_ptr<Clock> clock;
            if(ledger){
                auto* shared=ledger->impl->find(matrix_key(),reader_key(),bits);
                if(shared&&!*shared){++stats.clock_rejection_hits;return fail();}
                if(shared&&charged_proofs&&charged_proofs->count(shared))clock=*shared;
                else{
                    if(proof_cost(nullptr,reader)>limits.cache_bytes-bytes)return fail();
                    clock=shared?*shared:certify(reader,reader_key,reader_hash);
                    if(!clock)return fail();
                    const auto cost=proof_cost(clock.get(),reader);
                    if(cost>limits.cache_bytes-bytes||
                       (!shared&&!ledger->impl->admit(matrix_key(),reader_key(),bits,clock,cost)))return fail();
                    if(!shared)shared=ledger->impl->find(matrix_key(),reader_key(),bits);
                    clock=*shared;
                    if(!charged_proofs)charged_proofs=std::make_unique<std::unordered_set<const std::shared_ptr<Clock>*>>();
                    charged_proofs->insert(shared);bytes+=cost;shared_proof_bytes+=cost;
                }
            }else{
                if(matrix_id)clock=local_proofs->find_clock(*matrix_id,reader,reader_hash());
                if(!clock){
                    if(proof_cost(nullptr,reader)>limits.cache_bytes-bytes)return fail();
                    clock=certify(reader,reader_key,reader_hash);
                    if(!clock)return fail();
                    const auto cost=proof_cost(clock.get(),reader);
                    if(cost>limits.cache_bytes-bytes)return fail();
                    if(!matrix_id){
                        if(!local_proofs)local_proofs=std::make_unique<LocalProofs>();
                        matrix_id=local_proofs->add_matrix(structural_matrix_hash(),leaf.matrix,form_pool());
                    }
                    bytes+=cost;clock_pool().intern(clock,form_pool());
                    local_proofs->add_clock(*matrix_id,reader,reader_hash(),clock,form_pool());
                }
            }
            leaf.warm=std::max(leaf.warm,clock->warm);
            if(j<leaf.predicates.size())leaf.clocks.push_back(std::move(clock));else leaf.outputs.push_back(std::move(clock));
        }compact_region(leaf);return true;
    }
    bool jump(Vector&x,Z&remaining,Z&elapsed,std::optional<std::size_t>stop,bool&terminated,bool termination_only){
        auto*leaf=lookup(x);if(!leaf||!clocks(*leaf))return false;
        Z safe=remaining,limit=remaining;if(nonzero(limit))mpz_sub_ui(limit.v,limit.v,1);
        // Before a nilpotent warm-up has elapsed, every original policy must
        // remain valid.  Merely proving the later recurrence is insufficient.
        Vector warm=x;Z warm_count;
        for(std::size_t j=0;j<leaf->warm&&mpz_cmp_ui(remaining.v,static_cast<unsigned long>(j))>0;++j){
            for(const auto&p:leaf->predicates)if((dot_sign(p.form,warm)>0)!=p.positive)return false;
            warm=matvec(leaf->matrix,warm);mpz_add_ui(warm_count.v,warm_count.v,1);
            if(stop&&!nonzero(warm[*stop])){
                x=std::move(warm);mpz_add(elapsed.v,elapsed.v,warm_count.v);mpz_sub(remaining.v,remaining.v,warm_count.v);
                mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,warm_count.v);terminated=true;return true;
            }
        }
        for(std::size_t j=0;j<leaf->predicates.size();++j){auto at=clock_barrier(*leaf->clocks[j],x,leaf->predicates[j].positive,limit,false,true);
            if(at&&mpz_cmp(at->v,safe.v)<0)safe=std::move(*at);}
        if(mpz_cmp_ui(safe.v,std::max<unsigned long>(2,static_cast<unsigned long>(leaf->warm)))<0)return false;
        std::optional<Z> zero;if(stop){zero=clock_barrier(*leaf->outputs[*stop],x,false,safe,true);
            if(zero&&mpz_cmp_ui(zero->v,1)<0)zero.reset();if(zero&&mpz_cmp(zero->v,safe.v)<=0)safe=*zero;else zero.reset();}
        if(termination_only&&stop&&(zero||equal(safe,remaining))){
            mpz_add(elapsed.v,elapsed.v,safe.v);mpz_sub(remaining.v,remaining.v,safe.v);
            mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,safe.v);terminated=zero.has_value();return true;
        }
        Vector out(n);const bool scalar=std::all_of(leaf->outputs.begin(),leaf->outputs.end(),[](const auto&clock){return clock->period==1;});
        if(scalar){if(!grouped_clock_outputs(*leaf,x,warm,safe,out))return false;}
        else for(std::size_t j=0;j<n;++j)if(!clock_value(*leaf->outputs[j],x,safe,out[j]))return false;
        x=std::move(out);mpz_add(elapsed.v,elapsed.v,safe.v);mpz_sub(remaining.v,remaining.v,safe.v);
        mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,safe.v);terminated=zero.has_value();return true;
    }
    struct FlatProbe {Vector values;Z steps,remaining;bool terminated=false,fixed=false;};
    FlatProbe probe_flat(const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop,bool full){
        FlatProbe out;out.values=input;mpz_set(out.remaining.v,horizon);Vector previous;const Vector*before=&input;
        const unsigned probes=original.size()<=8?4u:original.size()<=10?3u:original.size()<=16?2u:1u;
        for(unsigned step=0;step<probes;++step){
            fullpass(out.values);mpz_add_ui(out.steps.v,out.steps.v,1);mpz_sub_ui(out.remaining.v,out.remaining.v,1);
            if(stop&&!nonzero(out.values[*stop])){out.terminated=true;return out;}
            if(same_core(*before,out.values)){
                if(full)for(std::size_t j=0;j<n;++j)if(!consumed[j]){Z amount;mpz_sub(amount.v,out.values[j].v,(*before)[j].v);if(mpz_sgn(amount.v)<0)throw std::logic_error("unconsumed flat output decreased");mpz_addmul(out.values[j].v,amount.v,out.remaining.v);}
                out.fixed=true;mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,out.remaining.v);mpz_set(out.steps.v,horizon);mpz_set_ui(out.remaining.v,0);++stats.cycle_hits;return out;
            }
            if(step+1<probes){previous=out.values;before=&previous;}
        }return out;
    }
    bool dynamic_admitted(mpz_srcptr horizon)const{
        return limits.accelerate&&limits.dynamic&&limits.work&&n<=64&&original.size()<=256&&
               (!horizon||mpz_cmp_ui(horizon,64)>=0);
    }

    bool dynamic_cold()const{
        return !linear&&!flat&&!extended_plan(true)&&!next_plan&&!phase_plan&&leaves.empty()&&!cal_root_count();
    }

    static bool hint_horizon(mpz_srcptr horizon){
        return horizon&&mpz_cmp_ui(horizon,4096)>=0&&mpz_cmp_ui(horizon,16384)<0;
    }

    static unsigned char hint_stop(std::optional<std::size_t> stop){
        return static_cast<unsigned char>(stop.value_or(64));
    }

    bool retry_dynamic(mpz_srcptr horizon,std::optional<std::size_t> stop,bool dates)const{
        return dynamic_hint[dates]!=no_dynamic_hint&&hint_horizon(horizon)&&dynamic_hint[dates]==hint_stop(stop);
    }

    bool take_dynamic(mpz_srcptr horizon,bool dates,bool retry){
        if(!dynamic_admitted(horizon))return false;
        if(!horizon||mpz_cmp_ui(horizon,16384)>=0)return true;
        const unsigned flag=dates?2:1;
        if(dynamic_seen&flag)return retry;
        dynamic_seen|=flag;
        return true;
    }

    l0_dynamic::Outcome probe_dynamic(const Vector& values,mpz_srcptr horizon,
                                     std::optional<std::size_t> stop,bool dates,bool ray_only=false,bool retry=false){
        l0_dynamic::Limits budget;
        budget.work=std::min(budget.work,limits.work);
        budget.power_bits=std::min(budget.power_bits,limits.power_bits);
        budget.ray_prefix=dynamic_ray_prefix;budget.ray_period=dynamic_ray_period;
        budget.ray_only=ray_only;
        if(retry)budget.max_jumps=8;
        auto out=l0_dynamic::advance(original,values,horizon,stop,dates,budget);
        if(out.complete&&out.ray_period){
            // An observed period only orders later proofs. Each new input
            // still has to verify the original-PC trajectory.
            dynamic_ray_prefix=static_cast<unsigned char>(out.ray_prefix);
            dynamic_ray_period=static_cast<unsigned char>(out.ray_period);
        }else if(budget.ray_period&&(!horizon||mpz_cmp_ui(horizon,16384)>=0))dynamic_ray_period=0;
        if(hint_horizon(horizon)&&!ray_only){
            auto& hint=dynamic_hint[dates];
            const auto key=hint_stop(stop);
            // Short traces can usually use a cheaper reusable numeric clock.
            // Longer, amortized jumps can justify another bounded proof.
            const auto cost=static_cast<unsigned long>(out.literal_passes+1)*(dates?32ul:64ul);
            const bool jumped=out.literal_passes>=8&&(out.jumps||out.cycles)&&mpz_cmp_ui(out.jumped_passes.v,cost)>=0;
            if(out.complete&&jumped)hint=key;
            else if(hint==key)hint=no_dynamic_hint;
        }
        ++stats.dynamic_queries;
        return out;
    }

    void account_dynamic(const l0_dynamic::Outcome& out,bool accepted){
        if(accepted){
            stats.dynamic_jumps+=out.jumps;
            if(out.complete&&(out.jumps||out.polynomial||out.permanent||out.cycles))++stats.dynamic_proofs;
            stats.literal_passes+=out.literal_passes;
            stats.row_visits+=out.literal_passes*original.size();
            mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,out.jumped_passes.v);
        }else{
            stats.probe_literal_passes+=out.literal_passes;
            stats.probe_row_visits+=out.literal_passes*original.size();
            mpz_add(stats.probe_jumped_passes.v,stats.probe_jumped_passes.v,out.jumped_passes.v);
        }
    }

    Result evaluate(const Vector& input,mpz_srcptr horizon,std::optional<std::size_t> stop,
                    bool termination_only=false,bool allow_dynamic=true,std::size_t warm=0,
                    bool cycle_probe=true){
        validate_input(n,input,horizon,stop);Result answer;
        if(stop&&!nonzero(input[*stop])){answer.values=input;answer.terminated=true;answer.status=Status::found;return answer;}
        if(!mpz_sgn(horizon)){answer.values=input;return answer;}
        // After an unproductive proof, try the calendar first. A failed
        // materialization can still fall back to the dynamic proof.
        constexpr unsigned failed_date_probe=4;
        const bool date_recipe_state=next_plan&&next_plan->kind==3&&!termination_only&&mpz_cmp_ui(horizon,16384)>=0;
        const bool prefer_dynamic=date_recipe_state&&!(dynamic_seen&failed_date_probe);
        const bool known_ray=dynamic_ray_period&&mpz_cmp_ui(horizon,16384)>=0;
        const bool retry=allow_dynamic&&retry_dynamic(horizon,stop,termination_only);
        const bool long_state=allow_dynamic&&!termination_only&&!stop&&dynamic_admitted(horizon)&&
            mpz_cmp_ui(horizon,16384)>=0;
        const bool state_trial=long_state&&(long_state_dynamic==1||
            (!long_state_dynamic&&mpz_sizeinbase(horizon,2)>32));
        bool try_dynamic=allow_dynamic&&(retry||dynamic_cold()||prefer_dynamic||known_ray||state_trial)&&
            take_dynamic(horizon,termination_only,retry);
        if(!try_dynamic&&!warm&&limits.accelerate&&stop&&!proof_classified&&!flat_attempted&&!next_plan&&mpz_cmp_ui(horizon,64)>0){
            Vector probe=input;fullpass(probe);
            Z left;mpz_sub_ui(left.v,horizon,1);
            answer=evaluate(probe,left.v,stop,termination_only,false,1,cycle_probe);
            mpz_add_ui(answer.steps.v,answer.steps.v,1);
            if(answer.terminated)answer.first_zero=answer.steps;
            return answer;
        }
        if(flat&&mpz_cmp_ui(horizon,64)>=0){
            auto probe=probe_flat(input,horizon,stop,true);
            if(probe.terminated||probe.fixed){answer.values=std::move(probe.values);answer.steps=std::move(probe.steps);answer.terminated=probe.terminated;answer.status=probe.terminated?Status::found:stop?Status::never:Status::up_to;if(probe.terminated)answer.first_zero=answer.steps;return answer;}
            auto result=evaluate_flat(probe.values,probe.remaining.v,stop);if(result){mpz_add(result->steps.v,result->steps.v,probe.steps.v);if(result->terminated)result->first_zero=result->steps;return std::move(*result);}
        }
        if(linear&&!flat&&mpz_cmp_ui(horizon,64)>=0)
            if(auto result=run_linear(input,horizon,stop,!termination_only))return std::move(*result);
        if(mpz_cmp_ui(horizon,64)>=0)if(const auto*plan=extended_plan(termination_only))
            if(auto result=run_calendar(*plan,original,input,horizon,stop,!termination_only,stats,limits.power_bits))
                return std::move(*result);
        // One short scalar chunk can reuse the packed loop without cooking more facts.
        bool short_state=false;
        if(next_plan&&mpz_cmp_ui(horizon,64)>=0&&!(try_dynamic&&date_recipe_state)){
            const bool mixed=next_plan->stage==3;
            const bool small=next_plan->stage>=4;
            short_state=!termination_only&&!stop&&next_plan->kind==3&&(mixed||small)&&
                n<=16&&original.size()<=32&&mpz_cmp_ui(horizon,128)<=0&&
                std::all_of(input.begin(),input.end(),[bits=mixed?128u:8u](const Z& value){
                    return mpz_sizeinbase(value.v,2)<=bits;
                });
            if(!short_state){
                if(auto result=run_next(input,horizon,stop,!termination_only))return std::move(*result);
                if(!try_dynamic&&allow_dynamic&&date_recipe_state)try_dynamic=take_dynamic(horizon,false,retry);
            }
        }
        if(!warm&&mpz_cmp_ui(horizon,64)>=0){
            if(auto* branch=guard_branch(input,false))
                if(auto result=run_guards(*branch,input,horizon,stop,!termination_only))return std::move(*result);
            if(auto result=run_local(input,horizon,stop,!termination_only))return std::move(*result);
        }
        if(stop&&!termination_only&&mpz_cmp_ui(horizon,64)>=0){
            const PassWork before(stats);
            if(auto date=run_late(input,horizon,*stop)){
                PassWork(stats).discard_since(before,stats);
                const bool found=date->status==Status::found;
                answer=evaluate(input,found?date->steps.v:horizon,std::nullopt,false,allow_dynamic,warm,false);
                answer.status=date->status;
                answer.terminated=found;
                if(found)answer.first_zero=date->steps;
                return answer;
            }
        }
        struct RememberSlowState {
            unsigned char* hint;
            const Statistics& stats;
            std::size_t literal,bounded;
            ~RememberSlowState(){
                if(hint&&(stats.literal_passes-literal>=2048||stats.bounded_passes-bounded>=256))*hint=1;
            }
        } remember{long_state&&!long_state_dynamic&&!state_trial?&long_state_dynamic:nullptr,
                   stats,stats.literal_passes,stats.bounded_passes};
        if(try_dynamic){
            auto out=probe_dynamic(input,horizon,stop,termination_only,false,retry);
            if(state_trial){
                const auto minimum=static_cast<unsigned long>(out.literal_passes+1)*32;
                long_state_dynamic=out.complete&&(out.jumps||out.cycles)&&
                    mpz_cmp_ui(out.jumped_passes.v,minimum)>=0?1:2;
            }
            if(date_recipe_state){
                const auto useful=std::max(64ul,32ul*static_cast<unsigned long>(out.literal_passes));
                if(out.complete||mpz_cmp_ui(out.jumped_passes.v,useful)>=0)dynamic_seen&=~failed_date_probe;
                else dynamic_seen|=failed_date_probe;
            }
            account_dynamic(out,true);
            if(out.complete){
                answer.status=dynamic_status(out.status);
                answer.terminated=answer.status==Status::found;
                answer.steps=std::move(out.steps);
                if(termination_only&&answer.status==Status::never)mpz_set(answer.steps.v,horizon);
                if(answer.terminated)answer.first_zero=answer.steps;
                answer.values=out.has_values?std::move(out.values):input;
                return answer;
            }
            Z left;
            mpz_sub(left.v,horizon,out.steps.v);
            answer=evaluate(out.values,left.v,stop,termination_only,false,out.literal_passes,cycle_probe);
            mpz_add(answer.steps.v,answer.steps.v,out.steps.v);
            if(answer.terminated)answer.first_zero=answer.steps;
            if(out.status==l0_dynamic::Status::never&&answer.status==Status::up_to)answer.status=Status::never;
            return answer;
        }
        bool phase_tried=false;
        if(!short_state&&limits.accelerate&&mpz_cmp_ui(horizon,64)>0)ensure_certificate();
        if(!short_state&&limits.accelerate&&proof.kind==ProofKind::core_bounded&&mpz_cmp_ui(horizon,64)>0)return core_evaluate(input,horizon,stop);
        Z target;mpz_set(target.v,horizon);
        if(limits.accelerate&&proof.kind!=ProofKind::none&&proof.kind!=ProofKind::core_bounded&&mpz_sizeinbase(horizon,2)>14){
            if(cycle_probe&&!stop&&!termination_only&&mpz_sizeinbase(horizon,2)>64&&
               (proof.kind==ProofKind::rate_flow||proof.kind==ProofKind::ladder_flow))
                if(auto cycle=probe_cycle(input,horizon))return std::move(*cycle);
            const PassWork before(stats);
            auto compact=flow(input,horizon,stop,true);
            if(!nonzero(compact.mask)){answer.values=std::move(compact.values);answer.steps=std::move(compact.steps);answer.terminated=compact.terminated;
                answer.status=compact.terminated?Status::found:compact.never?Status::never:Status::up_to;if(answer.terminated)answer.first_zero=answer.steps;return answer;}
            if(compact.recipes_complete){auto live=replay_live(compact.recipes,compact.replay_origin?*compact.replay_origin:input,
                                                               compact.cap,limits.power_bits);if(live){answer.values=std::move(*live);answer.steps=std::move(compact.steps);answer.terminated=compact.terminated;answer.status=compact.terminated?Status::found:compact.never?Status::never:Status::up_to;if(answer.terminated)answer.first_zero=answer.steps;return answer;}}
            PassWork(stats).discard_since(before,stats);
            if(compact.terminated)target=std::move(compact.steps);
        }
        answer.values=input;Vector& x=answer.values;Z remaining=target;
        bool small=limits.uint64_tier&&mpz_cmp_ui(horizon,4)>0;
        std::vector<std::uint64_t> xs;if(small){xs.resize(n);for(std::size_t i=0;i<n;++i)if(!to_u64(x[i],xs[i])){small=false;xs.clear();break;}}
        bool checked=true;
        if(small&&!may_grow){
            auto room=std::numeric_limits<std::uint64_t>::max();checked=false;
            for(auto value:xs){if(value>room){checked=true;break;}room-=value;}
        }
        unsigned long credit=short_state?mpz_get_ui(horizon):limits.probe_after?limits.probe_after:1;
        Vector cycle_state;std::vector<std::uint64_t> cycle_small;
        bool cycle_active=false,cycle_is_small=false,slice_attempted=false;Z cycle_date;
        bool first_stop_probe=true;
        // The large-T flow route already used this calendar. Reuse one
        // useful macro on moderate T only after the scalar route struggles.
        bool calendar_available=!short_state&&limits.accelerate&&n<=16&&has_delta&&proof.kind!=ProofKind::none&&
            proof.kind!=ProofKind::core_bounded&&mpz_cmp_ui(horizon,96)>=0&&mpz_sizeinbase(horizon,2)<=14&&
            (cal_root_count()||calendar_admission());
        std::size_t cycle_power=1,cycle_length=0;
        const auto wait=32-static_cast<unsigned long>(std::min<std::size_t>(warm,32));
        const auto prior_passes=stats.literal_passes;
        bool guards_pending=(!termination_only||stop)&&!next_plan&&!local_calendar()&&(!guards_checked||guards);
        constexpr unsigned long ray_window=64;
        const auto ray_work=limits.work/(2*ray_window);
        const bool early_ray=limits.accelerate&&termination_only&&stop&&has_delta&&!flat&&
            proof.kind==ProofKind::none&&n<=64&&n<=ray_work&&original.size()<=ray_work-n&&
            limits.cycle_states>=ray_window&&mpz_cmp_ui(horizon,32768)>=0;
        const auto finish_ray=[&](){
            ++stats.cycle_hits;
            answer.status=Status::never;
            mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,remaining.v);
            mpz_set(answer.steps.v,horizon);
        };
        while(nonzero(remaining)){
            if(limits.accelerate&&!flat_attempted&&mpz_cmp_ui(answer.steps.v,wait)>=0&&
               mpz_cmp_ui(remaining.v,256)>=0&&prepare_flat()){
                if(small)for(std::size_t i=0;i<n;++i)set_u64(x[i],xs[i]);
                const PassWork before(stats);
                if(auto result=evaluate_flat(x,remaining.v,stop)){
                    mpz_add(result->steps.v,result->steps.v,answer.steps.v);
                    if(result->terminated)result->first_zero=result->steps;
                    return std::move(*result);
                }
                PassWork(stats).discard_since(before,stats);
            }
            if(limits.accelerate&&!credit&&mpz_cmp_ui(remaining.v,1)>0){
                if(small){
                    for(std::size_t i=0;i<n;++i)set_u64(x[i],xs[i]);
                    if(stop&&first_stop_probe){
                        first_stop_probe=false;
                        if(checked||termination_only){small=false;xs.clear();}
                        // The total cannot grow and fits in uint64_t. Keep the narrow
                        // state but renew the cycle sample at the usual probe.
                        else cycle_active=false;
                    }
                }
                if(jump(x,remaining,answer.steps,stop,answer.terminated,termination_only)){
                    small=false;xs.clear();
                    if(answer.terminated){answer.status=Status::found;answer.first_zero=answer.steps;break;}
                    credit=limits.probe_after?limits.probe_after:1;continue;
                }
                if(termination_only&&stop&&cycle_active&&mpz_cmp_ui(answer.steps.v,wait)>=0&&mpz_cmp_ui(remaining.v,256)>=0){
                    const auto slice=sliced_coordinates();
                    if(expanding_core_ray(original,consumed,cycle_state,cycle_small,cycle_is_small,x)||
                        (slice&&sliced_ray(slice,x,cycle_state,cycle_small,cycle_is_small))){
                        finish_ray();return answer;
                    }
                }
                if(calendar_available&&mpz_cmp_ui(answer.steps.v,wait)>=0&&mpz_cmp_ui(remaining.v,64)>=0){
                    calendar_available=false;
                    if(numeric_calendar(x,remaining,answer.steps,stop,answer.terminated,termination_only)){
                        small=false;xs.clear();
                        if(answer.terminated){answer.status=Status::found;answer.first_zero=answer.steps;break;}
                        cycle_active=false;cycle_power=1;cycle_length=0;
                        credit=limits.probe_after?limits.probe_after:1;continue;
                    }
                }
                // Keep original-PC admissions and use the exact current
                // state whenever a newly prepared reader can take over.
                const auto tail=[&](Result result){
                    mpz_add(result.steps.v,result.steps.v,answer.steps.v);
                    if(result.terminated)result.first_zero=result.steps;
                    return result;
                };
                if(guards_pending&&stats.literal_passes-prior_passes>=wait&&mpz_cmp_ui(remaining.v,32768)>=0){
                    guards_pending=false;
                    if(auto* branch=guard_branch(x,true))
                        if(auto result=run_guards(*branch,x,remaining.v,stop,!termination_only))return tail(std::move(*result));
                }
                if(try_linear(answer.steps,remaining))
                    if(auto result=run_linear(x,remaining.v,stop,!termination_only))return tail(std::move(*result));
                if(!phase_tried&&!global_bound()&&mpz_cmp_ui(answer.steps.v,wait)>=0&&mpz_cmp_ui(remaining.v,32768)>=0){
                    phase_tried=true;
                    if(prepare_phase(1))if(auto result=run_phase(x,remaining.v,stop,!termination_only))return tail(std::move(*result));
                }
                ControlScratch scratch;
                if(try_extension(answer.steps,remaining,termination_only,&scratch))
                    if(auto result=run_calendar(*extended_plan(termination_only),original,x,remaining.v,stop,
                                                !termination_only,stats,limits.power_bits))
                        return tail(std::move(*result));
                if(try_next(answer.steps,remaining,&scratch))
                    if(auto result=run_next(x,remaining.v,stop,!termination_only))return tail(std::move(*result));
                if(try_local(stats.literal_passes-prior_passes>=wait,remaining,&scratch))
                    if(auto result=run_local(x,remaining.v,stop,!termination_only))return tail(std::move(*result));
                if(termination_only&&stop&&stats.literal_passes-prior_passes>=wait&&try_prepare_late(horizon,&scratch))
                    if(auto result=run_late(x,remaining.v,*stop))return tail(std::move(*result));
                credit=std::max<unsigned long>(limits.probe_after,64);
                if(calendar_available&&mpz_cmp_ui(answer.steps.v,wait)<0&&mpz_cmp_ui(remaining.v,80)>=0)
                    credit=std::max<unsigned long>(limits.probe_after,16);
            }
            if(limits.accelerate&&!credit)credit=1;
            unsigned long chunk=mpz_fits_ulong_p(remaining.v)?mpz_get_ui(remaining.v):ULONG_MAX;
            if(limits.accelerate)chunk=std::min(chunk,credit);
            // A ray period need not divide the literal chunk length. While
            // crossing the first admission threshold, test complete passes
            // against the input already held by the caller.
            const auto ray_at=early_ray&&!small&&mpz_cmp_ui(answer.steps.v,wait)<0?
                mpz_get_ui(answer.steps.v):ray_window;
            const auto ray_from=ray_at<wait?wait-ray_at:0ul;
            const auto ray_end=ray_from&&ray_from<=chunk?std::min(chunk,ray_window-ray_at):0ul;
            const auto ray_slice=ray_end?sliced_coordinates():0;
            bool ray_found=false;
            unsigned long advanced=0;
            for(;advanced<chunk;++advanced){
                if(small)small=!fullpass64(xs,x,checked);else fullpass(x);
                if(stop&&(small?!xs[*stop]:!nonzero(x[*stop]))){++advanced;answer.terminated=true;answer.status=Status::found;break;}
                if(advanced<ray_end&&advanced+1>=ray_from&&
                    (expanding_core_ray(original,consumed,input,cycle_small,false,x)||
                     (ray_slice&&sliced_ray(ray_slice,x,input,cycle_small,false)))){
                    ++advanced;ray_found=true;break;
                }
            }
            mpz_add_ui(answer.steps.v,answer.steps.v,advanced);
            mpz_sub_ui(remaining.v,remaining.v,advanced);
            if(limits.accelerate)credit-=advanced;
            if(ray_found){finish_ray();return answer;}
            if(answer.terminated){answer.first_zero=answer.steps;break;}
            if(limits.accelerate&&mpz_cmp_ui(horizon,64)>0&&nonzero(remaining)){
                bool repeated=false;
                if(cycle_active&&cycle_is_small==small){
                    if(small)repeated=cycle_small==xs;
                    else{repeated=cycle_state.size()==x.size();for(std::size_t j=0;repeated&&j<n;++j)repeated=equal(cycle_state[j],x[j]);}
                }
                bool emitted=false;
                if(!repeated&&cycle_active&&cycle_is_small==small&&mpz_cmp_ui(remaining.v,256)>=0&&mpz_cmp_ui(answer.steps.v,wait)>=0){
                    if(n/64>original.size())emitted=small?same_read_core64(original,consumed,cycle_small,xs):same_read_core(original,consumed,cycle_state,x);
                    else if(small){emitted=true;for(std::size_t j=0;emitted&&j<n;++j)emitted=consumed[j]?cycle_small[j]==xs[j]:(cycle_small[j]!=0)==(xs[j]!=0);}
                    else emitted=same_core(cycle_state,x);
                    repeated=emitted;
                    if(!repeated&&!slice_attempted&&(termination_only||n<=16)){
                        const auto slice=sliced_coordinates();
                        if(slice&&(small?same_slice64(slice,cycle_small,xs):same_slice(slice,cycle_state,x))){
                            if(stop&&termination_only){++stats.cycle_hits;answer.status=Status::never;
                                mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,remaining.v);mpz_set(answer.steps.v,horizon);return answer;}
                            slice_attempted=true;
                            if(replay_slice(slice,x,xs,small,remaining,answer.steps)){
                                if(stop)answer.status=Status::never;cycle_active=false;cycle_power=1;cycle_length=0;continue;
                            }
                        }
                    }
                }
                if(repeated){
                    if(emitted&&stop&&termination_only){++stats.cycle_hits;answer.status=Status::never;mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,remaining.v);mpz_set(answer.steps.v,horizon);return answer;}
                    Z period,tail,skipped;mpz_sub(period.v,answer.steps.v,cycle_date.v);
                    mpz_mod(tail.v,remaining.v,period.v);mpz_sub(skipped.v,remaining.v,tail.v);
                    if(emitted&&nonzero(skipped))emit_cycles(x,cycle_state,xs,cycle_small,small,consumed,skipped.v,period.v);
                    mpz_add(answer.steps.v,answer.steps.v,skipped.v);mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,skipped.v);remaining=std::move(tail);
                    ++stats.cycle_hits;if(stop)answer.status=Status::never;cycle_active=false;
                }else{
                    if(!cycle_active||cycle_is_small!=small||cycle_length==cycle_power){
                        cycle_is_small=small;cycle_active=true;cycle_date=answer.steps;
                        if(small){cycle_small=xs;cycle_state.clear();}else{cycle_state=x;cycle_small.clear();}
                        if(cycle_power<=std::numeric_limits<std::size_t>::max()/2)cycle_power*=2;cycle_length=0;
                    }
                    ++cycle_length;
                }
            }
        }
        if(small)for(std::size_t i=0;i<n;++i)set_u64(x[i],xs[i]);return answer;
    }
    Zero first_zero(const Vector& input,mpz_srcptr horizon,std::size_t variable,
                    bool allow_dynamic=true,std::size_t warm=0){
        validate_input(n,input,horizon,variable);Zero answer;
        if(!nonzero(input[variable])){answer.status=Status::found;return answer;}
        if(!mpz_sgn(horizon))return answer;
        if(!consumed[variable]){answer.status=Status::never;return answer;}
        if((consumed[variable]&4)&&global_bound()){
            answer.status=Status::never;answer.certificate=proof.kind;mpz_set(answer.steps.v,horizon);return answer;
        }
        if(flat&&mpz_cmp_ui(horizon,64)>=0){
            auto probe=probe_flat(input,horizon,variable,false);answer.certificate=proof.kind;
            if(probe.terminated||probe.fixed){answer.steps=std::move(probe.steps);answer.status=probe.terminated?Status::found:Status::never;return answer;}
            auto result=run_flat(probe.values,probe.remaining.v,variable,false);mpz_add(result.steps.v,result.steps.v,probe.steps.v);answer.steps=std::move(result.steps);answer.status=result.terminated?Status::found:result.never?Status::never:Status::up_to;return answer;
        }
        if(linear&&!flat&&mpz_cmp_ui(horizon,64)>=0)
            if(auto result=run_linear(input,horizon,variable,false)){
                answer.status=result->status;answer.steps=std::move(result->steps);return answer;
            }
        if(mpz_cmp_ui(horizon,64)>=0)if(const auto*plan=extended_plan(true))
            if(auto result=run_calendar(*plan,original,input,horizon,variable,false,stats,limits.power_bits)){
                answer.status=result->status;answer.steps=std::move(result->steps);return answer;
            }
        if(next_plan&&mpz_cmp_ui(horizon,64)>=0)
            if(auto result=run_next(input,horizon,variable,false)){
                answer.status=result->status;answer.steps=std::move(result->steps);return answer;
            }
        if(!warm&&mpz_cmp_ui(horizon,64)>=0){
            if(auto* branch=guard_branch(input,false))
                if(auto result=run_guards(*branch,input,horizon,variable,false)){
                    answer.status=result->status;answer.steps=std::move(result->steps);return answer;
                }
            if(auto result=run_local(input,horizon,variable,false)){
                answer.status=result->status;answer.steps=std::move(result->steps);return answer;
            }
            if(auto result=run_late(input,horizon,variable)){
                answer.status=result->status;answer.steps=std::move(result->steps);return answer;
            }
        }
        const bool known_ray=dynamic_ray_period&&mpz_cmp_ui(horizon,16384)>=0;
        const bool retry=allow_dynamic&&retry_dynamic(horizon,variable,true);
        const auto date_bit=allow_dynamic&&n<=64&&mpz_cmp_ui(horizon,16384)>=0?
            UINT64_C(1)<<variable:UINT64_C(0);
        const bool date_trial=date_bit&&(!(dates_sampled&date_bit)||(dates_prefer_dynamic&date_bit));
        const bool usual_probe=retry||dynamic_cold()||known_ray;
        const bool try_dynamic=allow_dynamic&&(usual_probe||date_trial)&&take_dynamic(horizon,true,retry);
        if(!try_dynamic&&!warm&&limits.accelerate&&!proof_classified&&!flat_attempted&&!next_plan&&mpz_cmp_ui(horizon,16)>0){
            if(consumed[variable]&cleared_at_boundary){
                answer.status=Status::found;mpz_set_ui(answer.steps.v,1);return answer;
            }
            Vector probe=input;
            const auto tail=consumed[variable]>>4;
            if(tail){
                const auto cut=original.size()-tail;
                std::visit([&](const auto& rows){
                    pass(rows,probe,0,stats,cut);
                    // Only skip the original suffix on a conclusive STOP.
                    if(nonzero(probe[variable]))pass(rows,probe,cut,stats);
                },packed);
                ++stats.literal_passes;
            }else fullpass(probe);
            if(!nonzero(probe[variable])){answer.status=Status::found;mpz_set_ui(answer.steps.v,1);return answer;}
            Z left;mpz_sub_ui(left.v,horizon,1);
            answer=first_zero(probe,left.v,variable,false,1);
            mpz_add_ui(answer.steps.v,answer.steps.v,1);
            return answer;
        }
        if(try_dynamic){
            auto out=probe_dynamic(input,horizon,variable,true,false,retry);
            if(date_bit){
                dates_sampled|=date_bit;
                if(out.complete&&out.status!=l0_dynamic::Status::up_to&&
                   (out.jumps||out.polynomial||out.permanent||out.cycles)&&out.literal_passes<=256)
                    dates_prefer_dynamic|=date_bit;
                else dates_prefer_dynamic&=~date_bit;
            }
            const bool complete=out.complete&&(usual_probe||out.status!=l0_dynamic::Status::up_to);
            account_dynamic(out,complete||usual_probe);
            if(complete){
                answer.status=dynamic_status(out.status);answer.steps=std::move(out.steps);
                if(answer.status==Status::never)mpz_set(answer.steps.v,horizon);
                return answer;
            }
            if(usual_probe){
                Z left;
                mpz_sub(left.v,horizon,out.steps.v);
                answer=first_zero(out.values,left.v,variable,false,out.literal_passes);
                mpz_add(answer.steps.v,answer.steps.v,out.steps.v);
                return answer;
            }
        }
        if(allow_dynamic&&!try_dynamic&&!warm&&(emission_date||!emission_date_checked)&&
           proof_classified&&has_delta&&limits.accelerate&&limits.work&&
           n<=64&&original.size()>=3&&original.size()<=32&&cal_root_count()&&
           mpz_cmp_ui(horizon,64)>=0&&mpz_cmp_ui(horizon,2048)<=0){
            if(!emission_date_checked)find_emission_date();
            const auto stop_bit=UINT64_C(1)<<variable;
            if(emission_date&&!emission_date->defer(stop_bit)){
                const PassWork before(stats);
                Vector prefix=input;
                fullpass(prefix);
                if(!nonzero(prefix[variable])){
                    answer.status=Status::found;
                    mpz_set_ui(answer.steps.v,1);
                    return answer;
                }
                const int date=emission_date->date(prefix,stop_bit);
                if(date>0){
                    answer.status=Status::found;
                    mpz_set_ui(answer.steps.v,static_cast<unsigned long>(date+1));
                    return answer;
                }
                if(date==0){
                    answer.status=Status::never;
                    mpz_set(answer.steps.v,horizon);
                    return answer;
                }
                // A declined numeric suffix can make the prefix pure overhead.
                // Keep this reader on the original route for the session.
                emission_date->decline(stop_bit);
                PassWork(stats).discard_since(before,stats);
            }
        }
        if(mpz_cmp_ui(horizon,16)<=0){auto r=evaluate(input,horizon,variable,true,false,warm);answer.status=r.status;answer.steps=r.steps;return answer;}
        ensure_certificate();answer.certificate=proof.kind;
        if(proof.kind!=ProofKind::none&&proof.kind!=ProofKind::core_bounded&&has_delta){
            if(mpz_sizeinbase(horizon,2)<=14){
                Z total;for(const auto&v:input)mpz_add(total.v,total.v,v.v);const auto bits=static_cast<std::size_t>(mpz_sizeinbase(total.v,2));std::size_t expanding=0;for(const auto&r:original)expanding+=r.size[0]==1&&r.size[2]==2;
                if(bits<=limits.power_bits&&expanding<=(limits.power_bits-bits)/mpz_get_ui(horizon)){auto result=evaluate(input,horizon,variable,true,false,warm);answer.status=result.status;answer.steps=std::move(result.steps);return answer;}
            }
            auto out=flow(input,horizon,variable);answer.status=out.terminated?Status::found:out.never?Status::never:Status::up_to;answer.steps=std::move(out.steps);return answer;
        }
        if(proof.kind==ProofKind::none){auto r=evaluate(input,horizon,variable,true,false,warm);answer.status=r.status;answer.steps=r.steps;return answer;}
        const Z cap=potential(proof,input);
        const auto* core=proof.kind==ProofKind::core_bounded?&consumed:nullptr;
        Vector x,checkpoint;Z mask,checkpoint_mask;
        std::vector<std::uint64_t> small,checkpoint_small;
        std::uint64_t finite_cap=0,bits=0,checkpoint_bits=0;
        const bool narrow=limits.uint64_tier&&n<=64&&to_u64(cap,finite_cap);
        if(narrow){
            small.resize(n);
            for(std::size_t i=0;i<n;++i){
                if(core&&!consumed[i]){if(positive(input[i]))bits|=UINT64_C(1)<<i;}
                else if(!to_u64(input[i],small[i])||small[i]>finite_cap){bits|=UINT64_C(1)<<i;small[i]=0;}
            }
            checkpoint_small=small;checkpoint_bits=bits;
        }else{
            x=input;
            for(std::size_t i=0;i<n;++i){
                // A coordinate beyond the row index type is never read.
                if(i>std::numeric_limits<unsigned long>::max())mpz_set_ui(x[i].v,0);
                else if(core&&!consumed[i]){if(positive(x[i]))bit_set(mask,i);mpz_set_ui(x[i].v,0);}
                else if(mpz_cmp(x[i].v,cap.v)>0){bit_set(mask,i);mpz_set_ui(x[i].v,0);}
            }
            checkpoint=x;checkpoint_mask=mask;
        }
        std::size_t cycle_power=1,cycle_length=0;
        Z remaining;mpz_set(remaining.v,horizon);
        const auto wait=32-static_cast<unsigned long>(std::min<std::size_t>(warm,32));
        const PassWork before(stats);
        while(nonzero(remaining)){
            if(limits.accelerate&&!flat_attempted&&mpz_cmp_ui(answer.steps.v,wait)>=0&&
               mpz_cmp_ui(remaining.v,256)>=0&&prepare_flat()){
                const bool exact=narrow?!bits:!nonzero(mask);
                if(exact&&narrow){
                    x.resize(n);
                    for(std::size_t i=0;i<n;++i)set_u64(x[i],small[i]);
                }
                if(!exact)PassWork(stats).discard_since(before,stats);
                auto result=run_flat(exact?x:input,exact?remaining.v:horizon,variable,false);
                if(exact)mpz_add(result.steps.v,result.steps.v,answer.steps.v);
                answer.steps=std::move(result.steps);
                answer.status=result.terminated?Status::found:result.never?Status::never:Status::up_to;
                return answer;
            }
            if(mpz_cmp_ui(answer.steps.v,wait)>=0&&try_prepare_late(horizon)){
                const bool exact=narrow?!bits:!nonzero(mask);
                if(exact&&narrow){
                    x.resize(n);
                    for(std::size_t i=0;i<n;++i)set_u64(x[i],small[i]);
                }
                const PassWork prefix(stats);
                if(auto result=run_late(exact?x:input,exact?remaining.v:horizon,variable)){
                    if(exact)mpz_add(result->steps.v,result->steps.v,answer.steps.v);
                    else prefix.discard_since(before,stats);
                    answer.steps=std::move(result->steps);answer.status=result->status;return answer;
                }
                PassWork(stats).discard_since(prefix,stats);
            }
            if(narrow)packed_abstract<false>(small,bits,finite_cap,core);
            else abstract_pass(x,mask,cap,core);
            mpz_add_ui(answer.steps.v,answer.steps.v,1);mpz_sub_ui(remaining.v,remaining.v,1);
            const bool zero=narrow?!(bits&(UINT64_C(1)<<variable))&&!small[variable]:!bit(mask,variable)&&!nonzero(x[variable]);
            if(zero){answer.status=Status::found;return answer;}
            const bool repeated=narrow?bits==checkpoint_bits&&small==checkpoint_small:equal(mask,checkpoint_mask)&&same_vector(x,checkpoint);
            if(repeated){++stats.cycle_hits;answer.status=Status::never;return answer;}
            if(++cycle_length==cycle_power){
                if(narrow){checkpoint_small=small;checkpoint_bits=bits;}else{checkpoint=x;checkpoint_mask=mask;}
                cycle_length=0;if(cycle_power<=std::numeric_limits<std::size_t>::max()/2)cycle_power*=2;
            }
        }return answer;
    }
};

Program::Program(std::size_t n,const std::vector<pid_row>& rows,const Limits& lim,std::shared_ptr<Ledger> ledger):impl(std::make_shared<Impl>(n,rows,lim,std::move(ledger))){}
std::size_t Program::width()const{return impl->n;}
const std::vector<pid_row>& Program::rows()const{return impl->original;}
Result Program::evaluate(const Vector& x,mpz_srcptr t,std::optional<std::size_t> stop){
    auto result=impl->evaluate(x,t,stop);
    numeric_limit::check_state(result.values);
    return result;
}
Zero Program::first_zero(const Vector& x,mpz_srcptr t,std::size_t stop){return impl->first_zero(x,t,stop);}
std::optional<Zero> Program::first_zero_global(const Vector& input,std::size_t variable){
    return first_zero_global_impl(input,variable,true);
}
std::optional<Zero> Program::first_zero_global_impl(const Vector& input,std::size_t variable,bool allow_dynamic){
    Z horizon;validate_input(impl->n,input,horizon.v,variable);Zero answer;
    if(!nonzero(input[variable])){answer.status=Status::found;return answer;}
    if(!impl->consumed[variable]){answer.status=Status::never;return answer;}
    if(!impl->linear&&!impl->extended_plan(true)&&!impl->next_plan){
        if(auto* branch=impl->guard_branch(input,false))
            if(auto result=impl->run_guards(*branch,input,nullptr,variable,false)){
                answer.status=result->status;answer.steps=std::move(result->steps);return answer;
            }
        if(auto result=impl->run_local(input,nullptr,variable,false)){
            answer.status=result->status;answer.steps=std::move(result->steps);return answer;
        }
    }
    impl->ensure_certificate();if(!impl->global_bound()){
        const auto date=[](Result result){return Zero{result.status,std::move(result.steps)};};
        if(impl->linear)
            if(auto result=impl->run_linear(input,nullptr,variable,false))return date(std::move(*result));
        if(const auto*plan=impl->extended_plan(true))
            if(auto result=run_calendar(*plan,impl->original,input,nullptr,variable,false,
                                        impl->stats,impl->limits.power_bits))return date(std::move(*result));
        if(impl->next_plan)
            if(auto result=impl->run_next(input,nullptr,variable,false))return date(std::move(*result));
        if(auto sliced=impl->sliced_global(input,variable))return sliced;
        if(allow_dynamic&&impl->dynamic_admitted(nullptr)&&impl->dynamic_cold()){
            auto out=impl->probe_dynamic(input,nullptr,variable,true);
            if(out.complete&&out.status!=l0_dynamic::Status::up_to){
                impl->account_dynamic(out,true);
                answer.status=dynamic_status(out.status);answer.steps=std::move(out.steps);return answer;
            }
            if(out.has_values){
                auto result=first_zero_global_impl(out.values,variable,false);
                impl->account_dynamic(out,bool(result));
                if(result)mpz_add(result->steps.v,result->steps.v,out.steps.v);
                return result;
            }
            impl->account_dynamic(out,false);
        }
        ControlScratch scratch;
        if(!impl->linear&&!(impl->phase_plan&&impl->phase_plan->kind==1)&&impl->prepare_linear(0,&scratch))
            if(auto result=impl->run_linear(input,nullptr,variable,false))return date(std::move(*result));
        if(!impl->prepare_phase(1)&&!impl->extended_plan(true)&&impl->prepare_graph(0,3,&scratch))
            if(auto result=run_calendar(*impl->extended_plan(true),impl->original,input,nullptr,variable,false,
                                        impl->stats,impl->limits.power_bits))return date(std::move(*result));
        if(!impl->phase_plan&&!impl->prepare_phase(2)){
            if(!impl->next_plan&&impl->prepare_next(0,0,&scratch))
                if(auto result=impl->run_next(input,nullptr,variable,false))return date(std::move(*result));
            if(auto* branch=impl->guard_branch(input,true))
                if(auto result=impl->run_guards(*branch,input,nullptr,variable,false))return date(std::move(*result));
            if(impl->prepare_composed_face(&scratch)||impl->prepare_history_four(&scratch))
                if(auto result=impl->run_local(input,nullptr,variable,false))return date(std::move(*result));
            if(impl->prepare_late(&scratch))
                if(auto result=impl->run_late(input,nullptr,variable))return date(std::move(*result));
            if(allow_dynamic&&impl->original.size()<=64&&impl->dynamic_admitted(nullptr)){
                auto out=impl->probe_dynamic(input,nullptr,variable,true,true);
                const bool complete=out.complete&&out.status!=l0_dynamic::Status::up_to;
                impl->account_dynamic(out,complete);
                if(complete){
                    answer.status=dynamic_status(out.status);answer.steps=std::move(out.steps);return answer;
                }
            }
            return std::nullopt;
        }
        auto result=impl->run_phase(input,nullptr,variable,false);
        answer.certificate=impl->phase_plan->kind==1?ProofKind::total_flow:ProofKind::core_bounded;
        answer.status=result->status;answer.steps=std::move(result->steps);
        return answer;
    }
    if(impl->consumed[variable]&4){
        answer.status=Status::never;answer.certificate=impl->proof.kind;
        if(impl->proof.kind==ProofKind::core_bounded)mpz_set_ui(answer.steps.v,1);return answer;
    }
    Vector advanced;
    if(impl->proof.kind==ProofKind::core_bounded){
        advanced=input;impl->fullpass(advanced);answer.certificate=impl->proof.kind;
        if(!nonzero(advanced[variable])){answer.status=Status::found;mpz_set_ui(answer.steps.v,1);return answer;}
        if(impl->same_core(input,advanced)){answer.status=Status::never;mpz_set_ui(answer.steps.v,1);return answer;}
    }
    Z fuel;std::size_t count=0,outside_zeros=0;
    for(std::size_t j=0;j<impl->n;++j){if(impl->consumed[j]){++count;mpz_addmul(fuel.v,impl->proof.weights[j].v,input[j].v);}else outside_zeros+=!nonzero(input[j]);}
    const auto fuel_bits=impl->n<=64?mpz_sizeinbase(fuel.v,2):0;
    if(fuel_bits>128&&impl->original.size()<=impl->limits.work&&impl->lower_proved(variable)){
        answer.status=Status::never;answer.certificate=impl->proof.kind;
        if(!advanced.empty())mpz_set_ui(answer.steps.v,1);return answer;
    }
    Z phases;set_size(phases,outside_zeros);mpz_add_ui(phases.v,phases.v,1);
    if(impl->proof.kind==ProofKind::total_flow){
        // At most fuel positive-delta passes and outside_zeros new flags;
        // every event-free interval has at most 2^count control masks.
        mpz_add(horizon.v,fuel.v,phases.v);
        if constexpr(sizeof(std::size_t)>sizeof(mp_bitcnt_t)){
            constexpr auto chunk=static_cast<std::size_t>(std::numeric_limits<mp_bitcnt_t>::max());
            while(count>chunk){mpz_mul_2exp(horizon.v,horizon.v,static_cast<mp_bitcnt_t>(chunk));count-=chunk;}
        }
        mpz_mul_2exp(horizon.v,horizon.v,static_cast<mp_bitcnt_t>(count));
    }else{
        // Weighted consumed values plus monotone outside flags form an exact
        // finite quotient. Either lattice count bounds its cardinality.
        const auto selected=fuel_bits>=4096?d0::core_bound::choice(impl->proof.weights,impl->consumed,count,fuel.v):d0::core_bound::fallback;
        if(selected!=d0::core_bound::boxonly){
        Z top;set_size(top,count);mpz_add(top.v,top.v,fuel.v);
        if(count<=std::numeric_limits<unsigned long>::max()){
            auto k=static_cast<unsigned long>(count);if(mpz_cmp_ui(fuel.v,k)<0)k=mpz_get_ui(fuel.v);mpz_bin_ui(horizon.v,top.v,k);
        }else{
            mpz_set_ui(horizon.v,1);Z denominator,numerator;
            for(std::size_t j=0;j<count;++j){set_size(denominator,j);mpz_add_ui(denominator.v,denominator.v,1);mpz_add(numerator.v,fuel.v,denominator.v);mpz_mul(horizon.v,horizon.v,numerator.v);mpz_divexact(horizon.v,horizon.v,denominator.v);}
        }
        }
        if(selected!=d0::core_bound::binonly){
            Z box(1ul),axis;
            for(std::size_t j=0;j<impl->n&&(selected==d0::core_bound::boxonly||mpz_cmp(box.v,horizon.v)<0);++j)if(impl->consumed[j]){mpz_fdiv_q(axis.v,fuel.v,impl->proof.weights[j].v);mpz_add_ui(axis.v,axis.v,1);mpz_mul(box.v,box.v,axis.v);}
            if(selected==d0::core_bound::boxonly||mpz_cmp(box.v,horizon.v)<0)mpz_swap(box.v,horizon.v);
        }
        mpz_mul(horizon.v,horizon.v,phases.v);
    }
    if(advanced.empty())answer=impl->first_zero(input,horizon.v,variable);
    else{mpz_sub_ui(horizon.v,horizon.v,1);answer=impl->first_zero(advanced,horizon.v,variable);mpz_add_ui(answer.steps.v,answer.steps.v,1);}
    if(answer.status==Status::up_to){answer.status=Status::never;answer.certificate=impl->proof.kind;}
    return answer;
}
bool Program::set_certificate(const Certificate& c){if(c.kind==ProofKind::none||!verify_certificate(impl->n,impl->original,c))return false;impl->proof=c;impl->proof_classified=true;impl->proof_method=c.kind==ProofKind::rate_flow?3:c.kind==ProofKind::ladder_flow?4:2;++impl->revision;return true;}
Certificate Program::certificate()const{impl->ensure_certificate();return impl->proof;}
bool Program::prepare_flat(){return impl->prepare_flat();}
bool Program::flat_available()const{return static_cast<bool>(impl->flat);}
bool Program::prepare_linear(unsigned depth){return impl->prepare_linear(depth);}
unsigned Program::linear_depth()const{return impl->linear?impl->linear->depth:0;}
bool Program::prepare_phase(unsigned kind){return impl->prepare_phase(kind);}
unsigned Program::phase_kind()const{return impl->phase_plan?impl->phase_plan->kind:0;}
bool Program::prepare_extended(unsigned depth,unsigned kind){return impl->prepare_extended(depth,kind);}
unsigned Program::extended_depth(unsigned kind)const{
    if(kind<2||kind>3)throw std::invalid_argument("invalid L0 extended calendar kind");
    const auto&plan=impl->extended[kind-2];return plan?plan->depth:0;
}
unsigned Program::prepare_next(unsigned stage,unsigned depth){return impl->prepare_next(stage,depth);}
unsigned Program::next_stage()const{return impl->next_plan?impl->next_plan->stage:0;}
unsigned Program::next_depth()const{return impl->next_plan?impl->next_plan->depth:0;}
unsigned Program::prepare_guards(const Vector& input){
    const Z horizon;
    validate_input(impl->n,input,horizon.v,std::nullopt);
    const auto* branch=impl->guard_branch(input,true);
    return branch?branch->kind:0;
}
unsigned Program::prepare_composed_face(){return impl->prepare_composed_face();}
unsigned Program::prepare_history_four(){return impl->prepare_history_four();}
unsigned Program::prepare_late(){return impl->prepare_late();}
std::optional<Zero> Program::try_late_date(const Vector& input,mpz_srcptr horizon,std::size_t variable){
    const Z global;
    validate_input(impl->n,input,horizon?horizon:global.v,variable);
    auto result=impl->run_late(input,horizon,variable);
    if(!result)return std::nullopt;
    return Zero{result->status,std::move(result->steps)};
}
std::size_t Program::cache_bytes()const noexcept{
    auto bytes=impl->bytes+impl->cal_bytes+(impl->flat?impl->flat->retained_bytes:0)
        +(impl->linear?impl->linear->retained_bytes:0)+(impl->phase_plan?impl->phase_plan->retained_bytes():0)
        +(impl->next_plan?impl->next_plan->retained_bytes:0);
    for(const auto&plan:impl->extended)if(plan)bytes+=plan->retained_bytes;
    if(impl->guards)bytes+=impl->guards->bytes+impl->guards->plan_bytes;
    if(impl->face_plan)bytes+=impl->face_plan->retained_bytes;
    if(impl->history_plan)bytes+=impl->history_plan->retained_bytes;
    if(impl->late_plan)bytes+=impl->late_plan->retained_bytes;
    if(impl->emission_date)bytes+=impl->emission_date->bytes();
    return bytes+impl->rejected_clocks.bytes();
}
std::size_t Program::persistence_revision()const noexcept{return impl->revision;}
std::size_t Program::literal_work()const noexcept {
    return impl->stats.literal_passes+impl->stats.probe_literal_passes;
}
Statistics Program::statistics()const{auto s=impl->stats;s.negative_clock_bytes=impl->ledger?impl->ledger->rejected_clock_bytes():impl->rejected_clocks.bytes();s.cache_regions=impl->leaves.size();s.cache_bytes=cache_bytes();s.calendar_records=impl->cal_records.size();s.calendar_words=impl->cal_index?impl->cal_index->words.size():0;for(std::size_t j=0;j<impl->cal_records.size();++j)if(impl->cal_records[j].orbit_ident==j)s.calendar_orbits+=impl->cal_records[j].epochs().size();return s;}
std::size_t Program::retained_bytes()const{return cache_bytes()-impl->shared_proof_bytes;}
std::string Program::export_state()const{return export_state(nullptr);}
std::string Program::export_state(ReaderSelector* selector)const{
    if(selector)*selector=impl->next_plan?
        ReaderSelector{next_stage(),next_depth(),impl->next_plan->kind}:ReaderSelector{};
    std::string out;wire_tuple(out,6);wire_int(out,2);wire_int(out,impl->n);wire_tuple(out,6);
    for(auto n:{impl->limits.regions,impl->limits.cache_bytes,impl->limits.matrix_cells,impl->limits.coefficient_bits,impl->limits.work,impl->limits.cycle_states})wire_int(out,n);
    wire_tuple(out,impl->leaves.size());for(const auto&leaf:impl->leaves){wire_tuple(out,leaf.decisions.size());for(auto b:leaf.decisions)wire_int(out,b);}
    wire_tuple(out,impl->blocked.size());for(const auto&prefix:impl->blocked_prefixes()){wire_tuple(out,prefix.size());for(auto b:prefix)wire_int(out,b);}
    wire_tuple(out,impl->leaves.size());for(const auto&leaf:impl->leaves)wire_int(out,!leaf.tested?0:leaf.failed?2:1);
    const unsigned version=!selector&&impl->next_plan?7:
        impl->phase_plan||impl->extended[0]||impl->extended[1]?6:impl->linear?5:4;
    std::string wrapped;wire_tuple(wrapped,version+1);wire_int(wrapped,version);wrapped+=out;
    if(!impl->has_delta){wire_tuple(wrapped,4);wire_int(wrapped,2);wire_int(wrapped,0);wire_tuple(wrapped,impl->n);for(std::size_t j=0;j<impl->n;++j)wire_int(wrapped,0);wire_int(wrapped,0);}
    else if(impl->proof.kind==ProofKind::none){wire_tuple(wrapped,1);wire_int(wrapped,impl->proof_classified?1:0);}
    else{wire_tuple(wrapped,4);wire_int(wrapped,2);wire_int(wrapped,static_cast<std::size_t>(impl->proof.kind));if(impl->proof.kind==ProofKind::ladder_flow)wire_tuple(wrapped,2);
        wire_tuple(wrapped,impl->proof.weights.size());for(const auto&w:impl->proof.weights)wire_z(wrapped,w);if(impl->proof.kind==ProofKind::ladder_flow){wire_tuple(wrapped,impl->proof.weights2.size());for(const auto&w:impl->proof.weights2)wire_z(wrapped,w);}wire_int(wrapped,impl->proof_method);}
    wrapped+=impl->export_calendar();wrapped+=impl->flat_snapshot();
    if(version>=5){wire_tuple(wrapped,1);wire_int(wrapped,linear_depth());}
    if(version>=6){
        wire_tuple(wrapped,5);wire_int(wrapped,phase_kind());
        if(const auto*plan=impl->phase_plan.get()){
            wire_int(wrapped,plan->prefix);wire_tuple(wrapped,impl->original.size());
            for(std::size_t pc=0;pc<impl->original.size();++pc){wire_tuple(wrapped,impl->n);
                for(std::size_t v=0;v<impl->n;++v)wire_int(wrapped,plan->weights[pc*impl->n+v]);}
        }else{wire_int(wrapped,0);wire_tuple(wrapped,0);}
        wire_int(wrapped,extended_depth(2));wire_int(wrapped,extended_depth(3));
    }
    if(version==7){
        wire_tuple(wrapped,3);wire_int(wrapped,next_stage());wire_int(wrapped,next_depth());
        wire_int(wrapped,impl->next_plan->kind);
    }
    return wrapped;
}
bool Program::valid_reader(const ReaderSelector& selector)const{
    const auto [stage,depth,kind]=selector;
    if(!stage||stage>next_stages||!depth||depth>3||!kind||kind>3)return false;
    Program checked(impl->n,impl->original,impl->limits,impl->validation_ledger());
    return checked.prepare_next(static_cast<unsigned>(stage),static_cast<unsigned>(depth))==kind;
}
void Program::import_state(const std::string& data){
    if(!impl->nodes.empty()||!impl->leaves.empty()||!impl->blocked.empty()||impl->cal_root_count()||!impl->cal_nodes.empty()||!impl->cal_records.empty()||impl->flat||impl->flat_attempted||impl->linear||impl->phase_plan||impl->extended[0]||impl->extended[1]||impl->next_plan||impl->next_declined||impl->guards||impl->face_plan||impl->history_plan||impl->late_plan)throw std::invalid_argument("L0 restore requires an empty store");
    const auto global=impl->ledger;std::shared_ptr<Ledger> overlay;
    std::shared_ptr<Ledger::Impl> base;std::size_t base_nodes=0,base_bytes=0;
    if(global){base=global->impl;base_nodes=base->nodes;base_bytes=base->bytes;overlay=std::make_shared<Ledger>(base->max_nodes,base->max_bytes);overlay->impl->attach(base);}
    Program staged(impl->n,impl->original,impl->limits,overlay);staged.impl->proof=impl->proof;staged.impl->proof_method=impl->proof_method;staged.impl->proof_classified=impl->proof_classified;staged.impl->stats=impl->stats;
    staged.import_state_unchecked(data);
    if(global){
        if(global->impl!=base||base->nodes!=base_nodes||base->bytes!=base_bytes)throw std::logic_error("global L0 ledger changed during restore");
        auto&pending=*overlay->impl;std::vector<std::size_t> matrix_ids(pending.matrices.size());std::size_t added=0;
        for(const auto&entry:pending.matrices){auto old=base->matrices.find(entry.first);matrix_ids[entry.second]=old==base->matrices.end()?base->matrices.size()+added++:old->second;}
        // All allocation-capable preparation occurs before changing knowledge.
        // Moving map nodes preserves the proof addresses in charged_proofs.
        base->matrix_blobs.reserve(base->matrix_blobs.size()+added);base->prepare_proofs(pending.proofs.size());base->forms.prepare_merge(pending.forms);base->clocks.prepare_merge(pending.clocks);
        base->forms.merge(pending.forms);
        base->clocks.merge(pending.clocks,base->forms);
        for(auto entry=pending.matrices.begin();entry!=pending.matrices.end();){auto current=entry++;if(base->matrices.count(current->first))continue;auto node=pending.matrices.extract(current);node.mapped()=matrix_ids[node.mapped()];auto installed=base->matrices.insert(std::move(node));base->matrix_blobs.push_back(&installed.position->first);}
        for(auto entry=pending.proofs.begin();entry!=pending.proofs.end();){auto current=entry++;base->clocks.intern(current->second,base->forms);auto node=pending.proofs.extract(current);std::get<0>(node.key())=matrix_ids[std::get<0>(node.key())];auto installed=base->proofs.insert(std::move(node));base->proof_order.push_back(&*installed.position);}
        base->nodes=pending.nodes;base->bytes=pending.bytes;staged.impl->ledger=global;staged.impl->share_all();
    }
    staged.impl->emission_date=std::move(impl->emission_date);
    staged.impl->emission_date_checked=impl->emission_date_checked;
    impl.swap(staged.impl);
}
void Program::import_state_unchecked(const std::string& data){
    if(!impl->nodes.empty()||!impl->leaves.empty()||!impl->blocked.empty())throw std::invalid_argument("L0 restore requires an empty store");
    WireReader in{data};const auto fields=in.tuple(),version=in.integer();
    if(version>=3&&version<=7){
        if(fields!=version+1)throw std::invalid_argument("invalid L0 generic snapshot");
        auto numeric=in.subtree();auto bounds=in.subtree();auto calendar_state=in.subtree();
        const auto flat_state=version>=4?in.subtree():empty_flat_snapshot(0);
        unsigned linear_depth=0;
        if(version>=5){
            if(in.tuple()!=1)throw std::invalid_argument("invalid L0 linear snapshot");
            const auto depth=in.integer();
            if((version==5&&depth<1)||depth>2)throw std::invalid_argument("invalid L0 linear snapshot depth");
            linear_depth=static_cast<unsigned>(depth);
        }
        PhasePlan phase;
        std::array<unsigned,2> depths{{0,0}};
        if(version>=6){
            if(in.tuple()!=5)throw std::invalid_argument("invalid L0 extension snapshot");
            const auto kind=in.integer();phase.prefix=in.integer();const auto pcs=in.tuple();
            if(kind>2||(!kind&&(pcs||phase.prefix))||(kind&&(pcs!=impl->original.size()||!impl->phase_profile())))
                throw std::invalid_argument("invalid L0 phase snapshot");
            phase.kind=static_cast<unsigned>(kind);
            for(std::size_t pc=0;pc<pcs;++pc){
                if(in.tuple()!=impl->n)throw std::invalid_argument("invalid L0 phase width");
                for(std::size_t v=0;v<impl->n;++v){const auto w=in.integer();
                    if(w>16)throw std::invalid_argument("invalid L0 phase weight");
                    phase.weights.push_back(static_cast<unsigned char>(w));}
            }
            for(auto&d:depths){const auto stored=in.integer();
                if(stored>2)throw std::invalid_argument("invalid L0 extension depth");
                d=static_cast<unsigned>(stored);}
            if(version==6&&!kind&&!depths[0]&&!depths[1])throw std::invalid_argument("empty L0 extension snapshot");
        }
        unsigned next_stage=0,next_depth=0,next_kind=0;
        if(version==7){
            if(in.tuple()!=3)throw std::invalid_argument("invalid L0 next snapshot");
            const auto stage=in.integer(),depth=in.integer(),kind=in.integer();
            if(!stage||stage>next_stages||!kind||kind>3||
               (stage==4?depth!=3:depth<1||depth>(stage>=5?3u:2u))||
               ((stage==1||stage==3||stage>=5)&&kind!=3))throw std::invalid_argument("invalid L0 next snapshot recipe");
            next_stage=static_cast<unsigned>(stage);next_depth=static_cast<unsigned>(depth);
            next_kind=static_cast<unsigned>(kind);
        }
        if(in.at!=data.size())throw std::invalid_argument("trailing L0 generic cache data");
        WireReader bound{bounds};auto size=bound.tuple();auto state=bound.integer();Certificate loaded;unsigned method=0;
        if(state==2){if(size!=4)throw std::invalid_argument("invalid L0 domain record");auto kind=bound.integer();if(kind>4)throw std::invalid_argument("invalid L0 domain kind");if(kind==4&&bound.tuple()!=2)throw std::invalid_argument("invalid L0 ladder weights");auto count=bound.tuple();if(count>impl->n)throw std::invalid_argument("invalid L0 domain width");loaded.kind=static_cast<ProofKind>(kind);loaded.weights.resize(count);for(auto&w:loaded.weights)w=bound.z();if(kind==4){if(bound.tuple()!=impl->n)throw std::invalid_argument("invalid L0 ladder width");loaded.weights2.resize(impl->n);for(auto&w:loaded.weights2)w=bound.z();}auto raw_method=bound.integer();if(raw_method>4)throw std::invalid_argument("invalid L0 domain method");method=static_cast<unsigned>(raw_method);
            if(kind==0){if(impl->has_delta||loaded.weights.size()!=impl->n||!is_zero(loaded.weights)||method!=0)throw std::invalid_argument("invalid D0 domain certificate");}
            else if(!verify_certificate(impl->n,impl->original,loaded))throw std::invalid_argument("loaded L0 domain fails original rows");
        }else if((state!=0&&state!=1)||size!=1)throw std::invalid_argument("invalid L0 classification state");
        if(bound.at!=bounds.size())throw std::invalid_argument("trailing L0 domain data");import_state_unchecked(numeric);
        impl->proof_classified=state!=0;
        if(state==2){if(loaded.kind==ProofKind::none){loaded.kind=ProofKind::total_flow;loaded.weights.resize(impl->n);}impl->proof=std::move(loaded);impl->proof_method=method;}
        impl->import_calendar(calendar_state);impl->import_flat(flat_state);
        if(linear_depth&&!impl->prepare_linear(linear_depth))throw std::invalid_argument("loaded L0 linear proof failed");
        if(phase.kind&&!impl->admit_phase(std::move(phase),phase_layout(impl->n,impl->original)))
            throw std::invalid_argument("loaded L0 phase proof failed");
        for(unsigned i=0;i<2;++i)if(depths[i]&&!impl->prepare_extended(depths[i],i+2))
            throw std::invalid_argument("loaded L0 extended calendar failed");
        if(next_stage&&impl->prepare_next(next_stage,next_depth)!=next_kind)
            throw std::invalid_argument("loaded L0 next calendar failed");
        if(impl->global_bound())impl->prepare_lower();return;
    }
    if((version!=1&&version!=2)||fields!=(version==1?5u:6u)||in.integer()!=impl->n||in.tuple()!=6)throw std::invalid_argument("L0 cache header differs");
    for(auto expected:{impl->limits.regions,impl->limits.cache_bytes,impl->limits.matrix_cells,impl->limits.coefficient_bits,impl->limits.work,impl->limits.cycle_states})if(in.integer()!=expected)throw std::invalid_argument("L0 cache profile differs");
    const auto count=in.tuple();if(count>impl->limits.regions+1)throw std::invalid_argument("too many L0 leaves");
    for(std::size_t j=0;j<count;++j){
        auto length=in.tuple();if(length>3*impl->original.size())throw std::invalid_argument("too many L0 decisions");
        std::vector<unsigned char> choices;choices.reserve(length);for(std::size_t k=0;k<length;++k){auto b=in.integer();if(b>1)throw std::invalid_argument("nonbinary L0 decision");choices.push_back(static_cast<unsigned char>(b));}
        if(impl->n>impl->limits.matrix_width||(impl->n&&impl->n>impl->limits.matrix_cells/impl->n)||(impl->n&&impl->original.size()>impl->limits.work/impl->n))throw std::invalid_argument("L0 cache exceeds work profile");
        auto leaf=compile_region(impl->n,impl->original,nullptr,&choices);auto link=impl->root;std::ptrdiff_t parent=-1;bool branch=false;std::size_t prefix=0;
        while(link>0&&prefix<leaf.predicates.size()){
            auto&node=impl->nodes[static_cast<std::size_t>(link-1)];const auto&p=leaf.predicates[prefix++];
            if(!same_vector(node.form,p.form))throw std::invalid_argument("inconsistent L0 decision tree");parent=link-1;branch=p.positive;link=node.child[branch?1:0];
        }
        if(link!=0||!impl->admit(std::move(leaf),parent,branch,prefix))throw std::invalid_argument("duplicate, conflicting or oversized L0 leaf");
    }
    auto declines=in.tuple();if(declines>2*impl->nodes.size()+1)throw std::invalid_argument("too many L0 declined prefixes");
    for(std::size_t j=0;j<declines;++j){auto length=in.tuple();if(length>impl->nodes.size())throw std::invalid_argument("invalid L0 declined prefix");
        auto link=impl->root;std::ptrdiff_t parent=-1;bool branch=false;std::vector<unsigned char> prefix;
        for(std::size_t k=0;k<length;++k){auto b=in.integer();if(b>1||link<=0)throw std::invalid_argument("invalid L0 declined branch");parent=link-1;branch=b!=0;prefix.push_back(static_cast<unsigned char>(b));link=impl->nodes[static_cast<std::size_t>(parent)].child[branch?1:0];}
        if(link!=0)throw std::invalid_argument("conflicting L0 declined prefix");impl->deny(parent,branch);
    }
    if(version==2){if(in.tuple()!=count)throw std::invalid_argument("L0 clock status count differs");
        for(std::size_t j=0;j<count;++j){auto state=in.integer();if(state>2)throw std::invalid_argument("invalid L0 clock state");
            if(state==1&&!impl->clocks(impl->leaves[j]))throw std::invalid_argument("loaded L0 clock proof failed");
            if(state==2){impl->leaves[j].tested=true;impl->leaves[j].failed=true;compact_region(impl->leaves[j]);}
        }
    }
    if(in.at!=data.size())throw std::invalid_argument("trailing L0 cache data");
}
std::string Program::merge_state(const std::string& previous)const{return merge_state(previous,nullptr);}
std::string Program::merge_state(const std::string& previous,ReaderSelector* selector)const{
    Program old(impl->n,impl->original,impl->limits,impl->validation_ledger());old.import_state(previous);
    std::map<std::vector<unsigned char>,unsigned> choices;
    std::set<std::vector<unsigned char>> declines,prefixes;
    for(const auto*state:{old.impl.get(),impl.get()}){
        for(const auto&leaf:state->leaves){unsigned status=!leaf.tested?0:leaf.failed?2:1;auto&stored=choices[leaf.decisions];stored=status==1||stored==1?1:std::max(stored,status);}
        for(auto&prefix:state->blocked_prefixes())declines.insert(std::move(prefix));
    }
    for(const auto&entry:choices)for(std::size_t j=0;j<=entry.first.size();++j)prefixes.insert(std::vector<unsigned char>(entry.first.begin(),entry.first.begin()+j));
    std::set<std::vector<unsigned char>> holes;
    for(const auto&block:declines){
        bool covered=false;for(std::size_t j=0;j<=block.size();++j)if(choices.count(std::vector<unsigned char>(block.begin(),block.begin()+j))){covered=true;break;}if(covered)continue;
        std::vector<std::vector<unsigned char>> todo{block};while(!todo.empty()){
            auto prefix=std::move(todo.back());todo.pop_back();if(choices.count(prefix))continue;
            if(!prefixes.count(prefix)){holes.insert(std::move(prefix));continue;}
            auto other=prefix;prefix.push_back(0);other.push_back(1);todo.push_back(std::move(other));todo.push_back(std::move(prefix));
        }
    }
    std::vector<std::vector<unsigned char>> minimal;for(const auto&hole:holes){bool redundant=false;for(const auto&kept:minimal)if(kept.size()<=hole.size()&&std::equal(kept.begin(),kept.end(),hole.begin())){redundant=true;break;}if(!redundant)minimal.push_back(hole);}
    std::string out;wire_tuple(out,6);wire_int(out,2);wire_int(out,impl->n);wire_tuple(out,6);
    for(auto n:{impl->limits.regions,impl->limits.cache_bytes,impl->limits.matrix_cells,impl->limits.coefficient_bits,impl->limits.work,impl->limits.cycle_states})wire_int(out,n);
    wire_tuple(out,choices.size());for(const auto&entry:choices){wire_tuple(out,entry.first.size());for(auto b:entry.first)wire_int(out,b);}
    wire_tuple(out,minimal.size());for(const auto&prefix:minimal){wire_tuple(out,prefix.size());for(auto b:prefix)wire_int(out,b);}
    wire_tuple(out,choices.size());for(const auto&entry:choices)wire_int(out,entry.second);
    Program checked(impl->n,impl->original,impl->limits,impl->validation_ledger());checked.import_state(out);
    checked.impl->proof=impl->proof.kind==ProofKind::none?old.impl->proof:impl->proof;
    checked.impl->proof_method=impl->proof.kind==ProofKind::none?old.impl->proof_method:impl->proof_method;
    checked.impl->proof_classified=impl->proof_classified||old.impl->proof_classified;
    // Until the context union below is needed, preserving an identical or
    // empty calendar is lossless. Different populated contexts are merged by
    // the original-PC trie routine, never by discarding either snapshot.
    checked.impl->import_calendar(impl->merged_calendar(*old.impl));
    auto a=read_flat_snapshot(impl->flat_snapshot()),b=read_flat_snapshot(old.impl->flat_snapshot());
    if(a.state<2&&b.state>a.state)a=b;
        else if(a.state==2&&b.state==2){if(a.profile_wire!=b.profile_wire||a.buffer!=b.buffer)throw std::invalid_argument("conflicting flat L0 profiles");a.scalar.insert(b.scalar.begin(),b.scalar.end());a.cycles.insert(b.cycles.begin(),b.cycles.end());mpz_ior(a.scalar_negative.v,a.scalar_negative.v,b.scalar_negative.v);mpz_ior(a.cycle_negative.v,a.cycle_negative.v,b.cycle_negative.v);for(auto id:a.scalar)bit_clear(a.scalar_negative,id);for(auto id:a.cycles)bit_clear(a.cycle_negative,id);}
    checked.impl->import_flat(write_flat_snapshot(a));
    const auto depth=linear_depth(),old_depth=old.linear_depth();
    if(depth&&old_depth&&depth!=old_depth)throw std::invalid_argument("conflicting L0 linear depths");
    const auto chosen=depth?depth:old_depth;
    if(chosen&&!checked.prepare_linear(chosen))throw std::invalid_argument("merged L0 linear proof failed");
    const auto*a_phase=impl->phase_plan.get(),*b_phase=old.impl->phase_plan.get();
    if(!a_phase||(b_phase&&std::tie(b_phase->kind,b_phase->weights)<std::tie(a_phase->kind,a_phase->weights)))a_phase=b_phase;
    if(a_phase&&!checked.impl->admit_phase(*a_phase,phase_layout(impl->n,impl->original)))
        throw std::invalid_argument("merged L0 phase proof failed");
    for(unsigned kind:{2u,3u}){
        const auto a_depth=extended_depth(kind),b_depth=old.extended_depth(kind);
        if(a_depth&&b_depth&&a_depth!=b_depth)throw std::invalid_argument("conflicting L0 extended calendar depths");
        if((a_depth||b_depth)&&!checked.prepare_extended(a_depth?a_depth:b_depth,kind))
            throw std::invalid_argument("merged L0 extended calendar failed");
    }
    const auto*recipe=impl->next_plan.get();const auto*prior=old.impl->next_plan.get();
    bool validated=impl->next_selector_checked;
    if(!recipe||(prior&&std::tie(prior->stage,prior->depth,prior->kind)<
                        std::tie(recipe->stage,recipe->depth,recipe->kind))){
        recipe=prior;
        validated=old.impl->next_selector_checked;
    }
    // The split snapshot only needs the selector. A cold proof for the same
    // word and limits is still valid after merging the learned data.
    if(recipe&&(!selector||!validated)&&checked.prepare_next(recipe->stage,recipe->depth)!=recipe->kind)
        throw std::invalid_argument("merged L0 next calendar failed");
    auto merged=checked.export_state(selector);
    if(selector&&recipe)*selector={recipe->stage,recipe->depth,recipe->kind};
    return merged;
}
namespace {
#include "l0_modular_detail.hpp"
}
} }
