#include "l0_control.hpp"
#include "l0_dominant.hpp"
#include <algorithm>
#include <functional>
#include <limits>
#include <stdexcept>
#include <tuple>
#include <unordered_map>
#include <utility>

namespace d0 { namespace l0 {
namespace {
int compare_negated(const Vector& a,const Vector& b){
    const auto count=std::min(a.size(),b.size());
    for(std::size_t i=0;i<count;++i){
        const auto left=mpz_sgn(a[i].v),right=-mpz_sgn(b[i].v);
        if(left!=right)return left-right;
        if(left){
            const auto magnitude=mpz_cmpabs(a[i].v,b[i].v);
            if(magnitude)return (left>0)==(magnitude>0)?1:-1;
        }
    }
    return 0;
}
}
bool ControlRowLess::operator()(const Vector&a,const Vector&b)const{
    const auto count=std::min(a.size(),b.size());
    for(std::size_t i=0;i<count;++i){const auto c=mpz_cmp(a[i].v,b[i].v);if(c)return c<0;}
    return a.size()<b.size();
}
bool ControlRowLess::operator()(const Vector& a,Negated b)const{
    const auto comparison=compare_negated(a,b.row);
    return comparison?comparison<0:a.size()<b.row.size();
}
bool ControlRowLess::operator()(Negated a,const Vector& b)const{
    const auto comparison=compare_negated(b,a.row);
    return comparison?comparison>0:a.row.size()<b.size();
}
bool ControlReport::all_clocks()const{
    if(!flat())return false;for(const auto&r:recipes)if(!r.admitted)return false;return true;
}
namespace {
using Mat=ControlMatrix;using Cone=ControlCone;using Region=ControlRegion;
std::size_t plus(std::size_t a,std::size_t b){return b>std::numeric_limits<std::size_t>::max()-a?std::numeric_limits<std::size_t>::max():a+b;}
std::size_t times(std::size_t a,std::size_t b){return a&&b>std::numeric_limits<std::size_t>::max()/a?std::numeric_limits<std::size_t>::max():a*b;}
bool nz(const Vector&r){for(const auto&v:r)if(mpz_sgn(v.v))return true;return false;}
std::size_t bits(const Vector&r){std::size_t out=0;for(const auto&v:r)if(mpz_sgn(v.v))out=std::max(out,mpz_sizeinbase(v.v,2));return out;}
std::size_t bits(const Mat&m){std::size_t out=0;for(const auto&r:m)out=std::max(out,bits(r));return out;}
std::size_t rowbytes(const Vector&r){std::size_t cost=plus(64,times(16,r.size()));for(const auto&v:r)if(mpz_sgn(v.v))cost=plus(cost,plus(24,(mpz_sizeinbase(v.v,2)+7)/8));return cost;}
std::size_t matbytes(const Mat&m){std::size_t cost=48;for(const auto&r:m)cost=plus(cost,rowbytes(r));return cost;}
Vector neg(Vector r){for(auto&v:r)mpz_neg(v.v,v.v);return r;}
bool negative_leading_coefficient(const Vector& row){
    for(const auto& value:row){
        const auto sign=mpz_sgn(value.v);
        if(sign)return sign<0;
    }
    return false;
}
Vector normal(Vector r,bool equality=false){
    Z divisor;
    for(const auto&v:r){
        mpz_gcd(divisor.v,divisor.v,v.v);
        if(mpz_cmp_ui(divisor.v,1)==0)break;
    }
    if(!mpz_sgn(divisor.v))return {};
    if(equality&&negative_leading_coefficient(r))mpz_neg(divisor.v,divisor.v);
    if(mpz_cmp_ui(divisor.v,1))for(auto&v:r)mpz_divexact(v.v,v.v,divisor.v);
    return r;
}
Vector add(const Vector&a,const Vector&b,bool subtract=false){
    Vector out(a.size());for(std::size_t i=0;i<a.size();++i){if(subtract)mpz_sub(out[i].v,a[i].v,b[i].v);else mpz_add(out[i].v,a[i].v,b[i].v);}return out;
}
Mat identity(std::size_t n){Mat out(n,Vector(n));for(std::size_t i=0;i<n;++i)mpz_set_ui(out[i][i].v,1);return out;}
Vector rowmul(const Vector&r,const Mat&m){
    Vector out(r.size());for(std::size_t i=0;i<r.size();++i)if(mpz_sgn(r[i].v))
        for(std::size_t j=0;j<r.size();++j)if(mpz_sgn(m[i][j].v))mpz_addmul(out[j].v,r[i].v,m[i][j].v);
    return out;
}
Mat matmul(const Mat&a,const Mat&b){Mat out;out.reserve(a.size());for(const auto&r:a)out.push_back(rowmul(r,b));return out;}
Z dot(const Vector&r,const Vector&v){Z out;for(std::size_t i=0;i<r.size();++i)if(mpz_sgn(r[i].v)&&mpz_sgn(v[i].v))mpz_addmul(out.v,r[i].v,v[i].v);return out;}
void u(std::string&out,std::size_t n){while(n>=128){out.push_back(static_cast<char>((n&127)|128));n>>=7;}out.push_back(static_cast<char>(n));}
void keyrow(std::string&out,const Vector&r){
    u(out,r.size());
    for(const auto&v:r){
        const auto sign=mpz_sgn(v.v);
        out.push_back(static_cast<char>(sign+1));
        auto bytes=sign?(mpz_sizeinbase(v.v,2)+7)/8:0;
        u(out,bytes);
        if(!bytes)continue;
        const auto at=out.size();
        out.resize(at+bytes);
        mpz_export(&out[at],&bytes,-1,1,0,0,v.v);
    }
}
void append_cone_key(std::string& out,const Cone& cone){
    u(out,cone.inequalities.size());
    for(const auto& item:cone.inequalities){
        keyrow(out,item.first);
        out.push_back(item.second?1:0);
    }
    u(out,cone.equalities.size());
    for(const auto& row:cone.equalities)keyrow(out,row);
}
std::string regionkey(const Region&r){std::string out;for(const auto&v:r.matrix)keyrow(out,v);append_cone_key(out,r.cone);u(out,r.decisions.size());for(auto v:r.decisions)out.push_back(static_cast<char>(v));return out;}
template<class Row>
bool primitive_inequality(Cone&cone,Row&& row,bool strict){
    if(row.empty())return !strict;
    const ControlRowLess::Negated opposite{row};
    const bool flip=negative_leading_coefficient(row);
    if(flip?cone.equalities.count(opposite):cone.equalities.count(row))return !strict;
    auto other=cone.inequalities.find(opposite);
    if(other!=cone.inequalities.end()){
        if(strict||other->second)return false;
        cone.inequalities.erase(other);
        Vector canonical(std::forward<Row>(row));
        if(flip)for(auto& value:canonical)mpz_neg(value.v,value.v);
        cone.equalities.insert(std::move(canonical));
        return true;
    }
    auto inserted=cone.inequalities.try_emplace(std::forward<Row>(row),strict);
    if(!inserted.second)inserted.first->second|=strict;
    return true;
}
bool inequality(Cone&cone,Vector row,bool strict){
    return primitive_inequality(cone,normal(std::move(row)),strict);
}
bool canonical_equality(Cone&cone,Vector row){
    if(row.empty()||cone.equalities.count(row))return true;
    const auto same=cone.inequalities.find(row);
    if(same!=cone.inequalities.end()){
        if(same->second)return false;
        cone.inequalities.erase(same);
    }
    const auto opposite=cone.inequalities.find(ControlRowLess::Negated{row});
    if(opposite!=cone.inequalities.end()){
        if(opposite->second)return false;
        cone.inequalities.erase(opposite);
    }
    cone.equalities.insert(std::move(row));
    return true;
}
bool equality(Cone&cone,Vector row){
    return canonical_equality(cone,normal(std::move(row),true));
}
struct Deferred:std::runtime_error{using std::runtime_error::runtime_error;};
struct Work {
    const ControlLimits& limits;std::map<std::string,std::size_t> counts;
    std::unordered_map<std::string,int> memo;std::size_t retained_bytes=0,memo_bytes=0;
    explicit Work(const ControlLimits&p):limits(p){}
    void charge(std::size_t amount=1){auto&used=counts["work"];if(amount>limits.work-std::min(used,limits.work))throw Deferred("CONTROL_WORK_BUDGET");used+=amount;}
    void space(std::size_t cells=0,std::size_t objects=0,std::size_t coefficient=0){
        if(!coefficient)coefficient=limits.coefficient_bits;
        auto size=plus(plus(plus(retained_bytes,times(cells,plus(40,(coefficient+7)/8))),times(128,objects)),memo_bytes);
        counts["peak_temp_bytes_bound"]=std::max(counts["peak_temp_bytes_bound"],size);
        if(size>limits.bytes)throw Deferred("CONTROL_TEMP_BYTE_BUDGET");
    }
    int feasible(const Cone&,Cone* disposable=nullptr);
    int feasible(Cone&& cone){return feasible(cone,&cone);}
};
Vector eliminate(const Vector&row,const Vector&equality_row,std::size_t pivot){
    if(!mpz_sgn(row[pivot].v))return row;
    Z factor;mpz_abs(factor.v,equality_row[pivot].v);Vector out(row.size());
    for(std::size_t i=0;i<row.size();++i){mpz_mul(out[i].v,factor.v,row[i].v);if(mpz_sgn(equality_row[pivot].v)>0)mpz_submul(out[i].v,row[pivot].v,equality_row[i].v);else mpz_addmul(out[i].v,row[pivot].v,equality_row[i].v);}
    return out;
}
bool fm_insert(std::map<Vector,bool,ControlRowLess>&rows,Vector row,bool strict){
    if(row.empty())return !strict;
    auto other=rows.find(ControlRowLess::Negated{row});if(other!=rows.end()&&(strict||other->second))return false;
    auto found=rows.try_emplace(std::move(row),strict);
    if(!found.second)found.first->second|=strict;
    return true;
}
int feasible_raw(const Cone&cone,Work&w,Cone* disposable){
    const auto width=!cone.inequalities.empty()?cone.inequalities.begin()->first.size():!cone.equalities.empty()?cone.equalities.begin()->size():0;
    w.space(times(plus(cone.inequalities.size(),cone.equalities.size()),width),plus(cone.inequalities.size(),cone.equalities.size()));
    using Rows=decltype(cone.inequalities);
    Rows rows=disposable?Rows(std::move(disposable->inequalities)):Rows(cone.inequalities);
    std::vector<Vector> eq;
    if(disposable){
        eq.reserve(disposable->equalities.size());
        while(!disposable->equalities.empty()){
            auto first=disposable->equalities.extract(disposable->equalities.begin());
            eq.push_back(std::move(first.value()));
        }
    }else eq.assign(cone.equalities.begin(),cone.equalities.end());
    const auto n=!rows.empty()?rows.begin()->first.size():!eq.empty()?eq[0].size():0;
    while(!eq.empty()){
        w.charge();std::stable_sort(eq.begin(),eq.end(),[](const Vector&a,const Vector&b){
            auto count=[](const Vector&r){std::size_t k=0;for(const auto&v:r)k+=mpz_sgn(v.v)!=0;return k;};return count(a)<count(b);});
        auto erow=std::move(eq.front());eq.erase(eq.begin());if(erow.empty())continue;
        std::size_t pivot=0;while(!mpz_sgn(erow[pivot].v))++pivot;
        std::map<Vector,bool,ControlRowLess> fresh;
        for(auto next=rows.begin();next!=rows.end();){
            const auto item=next++;
            const auto& p=*item;
            w.charge(n);
            if(!mpz_sgn(p.first[pivot].v)){
                // Rows with no pivot coefficient are already primitive.
                if(bits(p.first)>w.limits.coefficient_bits)return -1;
                const auto opposite=fresh.find(ControlRowLess::Negated{p.first});
                if(opposite!=fresh.end()&&(p.second||opposite->second))return 0;
                const auto strict=p.second;
                auto result=fresh.insert(rows.extract(item));
                if(!result.inserted)result.position->second|=strict;
                continue;
            }
            auto row=eliminate(p.first,erow,pivot);
            if(bits(row)>w.limits.coefficient_bits)return -1;
            if(!fm_insert(fresh,normal(std::move(row)),p.second))return 0;
        }
        rows=std::move(fresh);std::vector<Vector> next;
        for(auto&r:eq){
            w.charge(n);
            auto row=mpz_sgn(r[pivot].v)?normal(eliminate(r,erow,pivot)):std::move(r);
            if(bits(row)>w.limits.coefficient_bits)return -1;
            if(!row.empty())next.push_back(std::move(row));
        }
        eq=std::move(next);++w.counts["equality_pivots"];
    }
    std::size_t pairs_used=0;
    for(;;){
        bool strict=false;for(const auto&p:rows)strict|=p.second;if(!strict){w.counts["pairs"]+=pairs_used;return 1;}
        w.charge(times(rows.size(),std::max<std::size_t>(1,n)));
        if(rows.size()>w.limits.rows)return -1;
        for(const auto&p:rows)if(bits(p.first)>w.limits.coefficient_bits)return -1;
        std::tuple<std::size_t,std::size_t,std::size_t> choice{std::numeric_limits<std::size_t>::max(),0,0};
        bool any=false;
        for(std::size_t j=0;j<n;++j){std::size_t positive=0,negative=0;for(const auto&p:rows){positive+=mpz_sgn(p.first[j].v)>0;negative+=mpz_sgn(p.first[j].v)<0;}
            if(positive||negative){auto candidate=std::make_tuple(times(positive,negative),positive+negative,j);if(!any||candidate<choice){choice=candidate;any=true;}}}
        if(!any)return 0;const auto pairs=std::get<0>(choice),pivot=std::get<2>(choice);
        if(pairs>w.limits.pairs-std::min(pairs_used,w.limits.pairs))return -1;
        w.space(times(plus(times(2,rows.size()),pairs),n),plus(times(2,rows.size()),pairs),times(2,w.limits.coefficient_bits));
        using Item=decltype(rows)::value_type;
        std::vector<const Item*> pos,negative;
        std::map<Vector,bool,ControlRowLess> fresh;
        for(auto next=rows.begin();next!=rows.end();){
            const auto item=next++;
            const auto sign=mpz_sgn(item->first[pivot].v);
            if(sign>0)pos.push_back(&*item);
            else if(sign<0)negative.push_back(&*item);
            else fresh.insert(rows.extract(item));
        }
        for(const auto*a:pos)for(const auto*b:negative){
            w.charge(n);++pairs_used;Vector row(n);
            for(std::size_t i=0;i<n;++i){
                if(i==pivot)continue;
                if(mpz_sgn(a->first[i].v)){
                    mpz_mul(row[i].v,b->first[pivot].v,a->first[i].v);
                    mpz_neg(row[i].v,row[i].v);
                }
                if(mpz_sgn(b->first[i].v))mpz_addmul(row[i].v,a->first[pivot].v,b->first[i].v);
            }
            if(!fm_insert(fresh,normal(std::move(row)),a->second||b->second))return 0;
        }
        rows=std::move(fresh);++w.counts["projection_pivots"];
    }
}
int Work::feasible(const Cone&cone,Cone* disposable){
    std::string key;append_cone_key(key,cone);auto found=memo.find(key);if(found!=memo.end()){++counts["cone_hits"];return found->second;}
    if(++counts["queries"]>limits.queries)throw Deferred("CONTROL_QUERY_BUDGET");
    const auto result=feasible_raw(cone,*this,disposable);++counts[result<0?"unknown_conservative":result?"feasible":"infeasible"];
    const auto cost=plus(times(key.size(),2),128);
    if(memo.size()<limits.cached_cones&&cost<=limits.bytes/2-std::min(memo_bytes,limits.bytes/2)){memo_bytes+=cost;memo.emplace(std::move(key),result);}
    return result;
}
std::vector<pid_row> project(std::size_t width,const std::vector<pid_row>&program,std::vector<std::size_t>&names){
    std::set<std::size_t> used;
    for(const auto&r:program){if(!r.size[0]||r.size[0]>2||r.size[1]>2||r.size[2]>2)throw std::invalid_argument("invalid L0 control instruction");std::set<std::size_t> all;
        for(unsigned role=0;role<3;++role)for(unsigned j=0;j<r.size[role];++j){auto v=static_cast<std::size_t>(r.variable[role][j]);if(v>=width||!all.insert(v).second)throw std::invalid_argument("invalid L0 control roles");if(role<2)used.insert(v);}}
    names.assign(used.begin(),used.end());std::map<std::size_t,std::size_t> map;for(std::size_t i=0;i<names.size();++i)map[names[i]]=i;
    std::vector<pid_row> out;out.reserve(program.size());for(const auto&r:program){pid_row row={};for(unsigned role=0;role<3;++role)for(unsigned j=0;j<r.size[role];++j){auto found=map.find(r.variable[role][j]);if(found!=map.end()){if(found->second>std::numeric_limits<unsigned long>::max())throw std::length_error("projected control index overflow");row.variable[role][row.size[role]++]=static_cast<unsigned long>(found->second);}}out.push_back(row);}return out;
}
std::vector<Region> regions(const std::vector<pid_row>&program,std::size_t n,Work&w,
                            const std::vector<long>*face=nullptr){
    auto basis=identity(n);Region initial;initial.matrix=basis;for(const auto&r:basis)initial.cone.inequalities.emplace(r,false);
    if(face)for(std::size_t i=0;i<n;++i){
        const auto representative=(*face)[i];
        if(representative==static_cast<long>(i))continue;
        initial.matrix[i]=representative<0?Vector(n):basis[static_cast<std::size_t>(representative)];
    }
    std::vector<Region> current;current.push_back(std::move(initial));
    auto capacity=[&](std::size_t front){w.space(times(front,plus(times(n,n),times(n,plus(n,times(7,program.size()))))),front);};
    for(const auto&r:program){
        std::vector<Region> following;
        for(const auto&region:current){
            w.charge(n);capacity(plus(plus(current.size(),following.size()),4));bool dead=false;
            for(unsigned j=0;j<r.size[0];++j)dead|=!nz(region.matrix[r.variable[0][j]]);
            if(dead){following.push_back(region);continue;}
            std::vector<Region> enabled{region};
            for(unsigned guard=0;guard<r.size[1];++guard){
                std::vector<Region> active;
                for(const auto&prefix:enabled){const auto&form=prefix.matrix[r.variable[1][guard]];auto off=prefix;
                    if(equality(off.cone,form)){if(nz(form)){
                            off.decisions.push_back(0);
                            if(face)off.face_tests.push_back({normal(form),false});
                        }following.push_back(std::move(off));}
                    auto on=prefix;if(inequality(on.cone,form,true)){
                        on.decisions.push_back(1);
                        if(face)on.face_tests.push_back({normal(form),true});
                        active.push_back(std::move(on));}}
                enabled=std::move(active);
            }
            for(const auto&prefix:enabled){
                std::vector<std::pair<std::size_t,Region>> variants;
                if(r.size[0]==1)variants.emplace_back(r.variable[0][0],prefix);
                else{auto a=r.variable[0][0],b=r.variable[0][1];auto difference=add(prefix.matrix[b],prefix.matrix[a],true);
                    auto left=prefix;if(inequality(left.cone,difference,false)){if(nz(difference)){
                            left.decisions.push_back(0);
                            if(face)left.face_tests.push_back({normal(neg(difference)),false});
                        }variants.emplace_back(a,std::move(left));}
                    auto right=prefix;if(inequality(right.cone,neg(difference),true)){if(nz(difference)){
                            right.decisions.push_back(1);
                            if(face)right.face_tests.push_back({normal(neg(difference)),true});
                        }variants.emplace_back(b,std::move(right));}}
                for(auto&variant:variants){capacity(plus(plus(current.size(),following.size()),1));w.charge(times(n,n));auto&next=variant.second;
                    const auto amount=next.matrix[variant.first];
                    for(unsigned j=0;j<r.size[0];++j){auto v=r.variable[0][j];next.matrix[v]=add(next.matrix[v],amount,true);}
                    for(unsigned j=0;j<r.size[2];++j){auto v=r.variable[2][j];next.matrix[v]=add(next.matrix[v],amount);}
                    if(bits(next.matrix)>w.limits.coefficient_bits)throw Deferred("CONTROL_COEFFICIENT_BUDGET");
                    for(unsigned role:{0u,2u})for(unsigned j=0;j<r.size[role];++j)next.postwrite.insert(next.matrix[r.variable[role][j]]);
                    following.push_back(std::move(next));
                }
            }
        }
        current.clear();std::map<std::string,std::size_t> unique;
        for(auto&region:following){auto key=regionkey(region);auto found=unique.find(key);
            if(found!=unique.end()){current[found->second].postwrite.insert(region.postwrite.begin(),region.postwrite.end());continue;}
            if(w.feasible(region.cone)!=0){unique.emplace(std::move(key),current.size());current.push_back(std::move(region));}}
        w.counts["peak_leaves"]=std::max(w.counts["peak_leaves"],current.size());
        if(current.size()>w.limits.leaves)throw Deferred("CONTROL_LEAF_BUDGET");
        if(times(current.size(),times(n,n))>w.limits.cells)throw Deferred("CONTROL_CELL_BUDGET");
    }
    return current;
}
bool nonflat_prefix(const Vector& definite){
    Vector reach=definite;const auto n=reach.size();
    for(std::size_t k=0;k<n;++k)for(std::size_t i=0;i<n;++i)
        if(mpz_tstbit(reach[i].v,static_cast<mp_bitcnt_t>(k)))mpz_ior(reach[i].v,reach[i].v,reach[k].v);
    for(std::size_t i=0;i<n;++i){
        if(mpz_popcount(definite[i].v)<2)continue;
        unsigned inside=0;
        for(std::size_t j=0;j<n;++j)if(mpz_tstbit(definite[i].v,static_cast<mp_bitcnt_t>(j))&&
                mpz_tstbit(reach[j].v,static_cast<mp_bitcnt_t>(i))&&++inside==2)return true;
    }return false;
}
template<bool Canonical>
bool witness_policy(const std::vector<pid_row>& rows,std::size_t n,
                    std::array<std::uint64_t,16>& state,std::string& key){
    // Each original PC can at most double a coefficient. The caller admits
    // at most 32 PCs, so signed 64-bit forms are exact throughout one pass.
    using Form=std::array<std::int64_t,16>;
    std::array<Form,16> forms;
    const auto nonzero=[&](std::size_t v){
        return std::any_of(forms[v].begin(),forms[v].end(),[](std::int64_t x){return x!=0;});
    };
    if constexpr(Canonical){
        forms={};
        for(std::size_t i=0;i<n;++i)forms[i][i]=1;
    }
    key.clear();
    for(const auto& row:rows){
        const auto a=row.variable[0][0];
        const auto b=row.size[0]==2?row.variable[0][1]:a;
        if constexpr(Canonical){
            if(!nonzero(a)||!nonzero(b))continue;
        }
        unsigned failed=0;
        for(unsigned j=0;j<row.size[1];++j){
            const auto g=row.variable[1][j];
            if constexpr(Canonical){
                if(nonzero(g))key.push_back(state[g]?1:0);
            }
            if(!state[g]){failed=j+1;break;}
        }
        if(failed){
            if constexpr(!Canonical)key.push_back(static_cast<char>(failed));
            continue;
        }
        const bool right=state[a]>state[b];
        const auto selected=right?b:a;
        const auto amount=state[selected];
        Form moved;
        if constexpr(Canonical){
            if(a!=b&&forms[a]!=forms[b])key.push_back(right?1:0);
            moved=forms[selected];
        }else key.push_back(static_cast<char>(3+2*right+(amount!=0)));
        for(unsigned j=0;j<row.size[0];++j){
            const auto v=row.variable[0][j];
            state[v]-=amount;
            if constexpr(Canonical)for(std::size_t k=0;k<n;++k)forms[v][k]-=moved[k];
        }
        for(unsigned j=0;j<row.size[2];++j){
            const auto v=row.variable[2][j];
            if(amount>std::numeric_limits<std::uint64_t>::max()-state[v])return false;
            state[v]+=amount;
            if constexpr(Canonical)for(std::size_t k=0;k<n;++k)forms[v][k]+=moved[k];
        }
    }
    return true;
}

template<bool Canonical>
bool sampled_nonflat(const std::vector<pid_row>& rows,const std::vector<std::size_t>& names,
                     std::size_t width){
    constexpr unsigned seeds=3,passes=7;
    std::array<std::uint32_t,seeds*passes> edges{};
    std::array<std::string,seeds*passes> policies;
    std::string key;
    unsigned count=0;
    for(unsigned seed=0;seed<seeds;++seed){
        std::array<std::uint64_t,16> state{};
        for(std::size_t i=0;i<names.size();++i){
            const auto v=names[i];
            state[i]=seed==0?1:seed==1?v+1:width-v;
        }
        unsigned previous=0;
        for(unsigned t=0;t<passes;++t){
            if(!witness_policy<Canonical>(rows,names.size(),state,key))return false;
            const auto end=policies.begin()+count;
            const auto found=std::find(policies.begin(),end,key);
            const auto here=static_cast<unsigned>(found-policies.begin());
            if(found==end)policies[count++]=key;
            if(t)edges[previous]|=std::uint32_t{1}<<here;
            previous=here;
        }
    }
    auto reach=edges;
    for(unsigned k=0;k<count;++k)for(unsigned i=0;i<count;++i)
        if(reach[i]&(std::uint32_t{1}<<k))reach[i]|=reach[k];
    for(unsigned i=0;i<count;++i){
        auto successors=edges[i];
        if(!(successors&(successors-1)))continue;
        for(unsigned j=0;j<count;++j){
            const auto bit=std::uint32_t{1}<<j;
            if(!(reach[j]&(std::uint32_t{1}<<i)))successors&=~bit;
        }
        if(successors&(successors-1))return true;
    }
    return false;
}

bool sampled_flat_rejection(const std::vector<pid_row>& rows,const std::vector<std::size_t>& names,
                            std::size_t width,Work& work){
    if(width>16||rows.size()<4||rows.size()>32)return false;
    unsigned branches=0;
    for(const auto& row:rows)branches+=row.size[1]+(row.size[0]==2);
    // The cheap nomination cannot reject a word by itself. The second pass
    // uses the same symbolic decisions as regions(), including trivial tests.
    constexpr std::size_t scratch_objects=64;
    constexpr std::size_t sample_work=128u<<10;
    if(branches<3||work.limits.bytes<128*scratch_objects||work.limits.work<sample_work)return false;
    const bool rejected=sampled_nonflat<false>(rows,names,width)&&sampled_nonflat<true>(rows,names,width);
    if(rejected)work.space(0,scratch_objects);
    return rejected;
}

Vector edges(const std::vector<Region>&rr,Work&w,bool early_nonflat){
    Vector out;out.reserve(rr.size());
    const bool witness=early_nonflat&&rr.size()>=16&&rr.size()<=128;
    Vector definite;if(witness)definite.reserve(rr.size());
    for(const auto&left:rr){
        // The forms are keys owned by the immutable regions for this search.
        std::map<std::reference_wrapper<const Vector>,Vector,ControlRowLess> cache;
        auto transform=[&](const Vector&form)->const Vector&{
            const auto key=std::cref(form);
            const auto found=cache.find(key);
            if(found!=cache.end())return found->second;
            w.charge(times(form.size(),form.size()));
            w.space(times(cache.size()+1,form.size()),rr.size());
            return cache.emplace(key,normal(rowmul(form,left.matrix))).first->second;
        };
        // A contradiction with the source cone also holds after adding more
        // constraints. Stop at the first cache miss to preserve the order
        // and budget of the transformations in the full check below.
        auto cached_conflict=[&](const Cone& right){
            for(const auto& item:right.inequalities){
                const auto found=cache.find(std::cref(item.first));
                if(found==cache.end())return false;
                const auto& row=found->second;
                const bool strict=item.second;
                if(row.empty()){
                    if(strict)return true;
                    continue;
                }
                const ControlRowLess::Negated opposite{row};
                const auto other=left.cone.inequalities.find(opposite);
                if(other!=left.cone.inequalities.end()&&(strict||other->second))return true;
                if(strict&&(negative_leading_coefficient(row)?left.cone.equalities.count(opposite):
                                                               left.cone.equalities.count(row)))return true;
            }
            for(const auto& form:right.equalities){
                const auto found=cache.find(std::cref(form));
                if(found==cache.end())return false;
                const auto& row=found->second;
                if(row.empty())continue;
                const auto same=left.cone.inequalities.find(row);
                if(same!=left.cone.inequalities.end()&&same->second)return true;
                const auto opposite=left.cone.inequalities.find(ControlRowLess::Negated{row});
                if(opposite!=left.cone.inequalities.end()&&opposite->second)return true;
            }
            return false;
        };
        Z mask;if(witness)definite.emplace_back();
        for(std::size_t j=0;j<rr.size();++j){
            ++w.counts["edge_tests"];
            const auto& right=rr[j].cone;
            if(cached_conflict(right)){++w.counts["direct_edge_contradictions"];continue;}
            auto cone=left.cone;bool possible=true;
            for(const auto&p:right.inequalities)if(!primitive_inequality(cone,transform(p.first),p.second)){possible=false;break;}
            if(possible)for(const auto&r:right.equalities){
                auto row=transform(r);
                if(negative_leading_coefficient(row))for(auto& value:row)mpz_neg(value.v,value.v);
                if(!canonical_equality(cone,std::move(row))){possible=false;break;}
            }
            if(!possible){++w.counts["direct_edge_contradictions"];continue;}
            const auto feasible=w.feasible(std::move(cone));
            if(feasible!=0)mpz_setbit(mask.v,static_cast<mp_bitcnt_t>(j));
            if(witness&&feasible>0)mpz_setbit(definite.back().v,static_cast<mp_bitcnt_t>(j));
        }
        out.push_back(std::move(mask));
        const auto n=out.size();
        // All vertices on the witness already have complete outgoing rows;
        // later edges can enlarge this SCC but cannot make it a simple cycle.
        if(witness&&n>=8&&n<rr.size()&&!(n&(n-1))&&nonflat_prefix(definite))
            throw Deferred("CONTROL_NONFLAT_WITNESS");
    }
    return out;
}
void graph_class(ControlReport&out){
    auto reach=out.adjacency;const auto n=reach.size();
    for(std::size_t i=0;i<n;++i)mpz_setbit(reach[i].v,static_cast<mp_bitcnt_t>(i));
    for(std::size_t k=0;k<n;++k)for(std::size_t i=0;i<n;++i)if(mpz_tstbit(reach[i].v,static_cast<mp_bitcnt_t>(k)))mpz_ior(reach[i].v,reach[i].v,reach[k].v);
    std::vector<bool> pending(n,true);
    for(std::size_t first=0;first<n;++first)if(pending[first]){
        std::vector<std::size_t> members;for(std::size_t j=0;j<n;++j)if(mpz_tstbit(reach[first].v,static_cast<mp_bitcnt_t>(j))&&mpz_tstbit(reach[j].v,static_cast<mp_bitcnt_t>(first))){members.push_back(j);pending[j]=false;}
        out.components.push_back(members);if(members.size()==1&&!mpz_tstbit(out.adjacency[first].v,static_cast<mp_bitcnt_t>(first)))continue;
        bool simple=true;for(auto j:members){std::size_t in=0,ex=0;for(auto k:members){in+=mpz_tstbit(out.adjacency[k].v,static_cast<mp_bitcnt_t>(j))!=0;ex+=mpz_tstbit(out.adjacency[j].v,static_cast<mp_bitcnt_t>(k))!=0;}if(in!=1||ex!=1){simple=false;break;}}
        if(!simple){out.complex_cycles.push_back(std::move(members));continue;}
        std::vector<std::size_t> ordered;auto node=first;do{ordered.push_back(node);for(auto k:members)if(mpz_tstbit(out.adjacency[node].v,static_cast<mp_bitcnt_t>(k))){node=k;break;}}while(node!=first&&ordered.size()<=members.size());
        if(node!=first||ordered.size()!=members.size())throw std::logic_error("invalid simple L0 control cycle");out.cycles.push_back(std::move(ordered));
    }
    out.label=!out.complex_cycles.empty()?"CLOSED_NONFLAT":!out.cycles.empty()?"CLOSED_FLAT":"CLOSED_ACYCLIC";
}
bool terminal_cycle(const Vector& adjacency,const std::vector<std::size_t>&cycle){
    // Exactly one internal edge is already guaranteed at each simple cycle node.
    return std::all_of(cycle.begin(),cycle.end(),[&](auto node){return mpz_popcount(adjacency[node].v)==1;});
}
ControlRecipe recipe(const std::vector<Region>&rr,const std::vector<std::size_t>&cycle,Work&w,bool extended=false){
    ControlRecipe out;out.nodes=cycle;const auto n=rr[cycle[0]].matrix.size();auto prefix=identity(n);
    std::set<std::pair<Vector,unsigned>,bool(*)(const std::pair<Vector,unsigned>&,const std::pair<Vector,unsigned>&)> seen_pred(
        [](const auto&a,const auto&b){ControlRowLess less;if(less(a.first,b.first))return true;if(less(b.first,a.first))return false;return a.second<b.second;});
    std::set<Vector,ControlRowLess> seen_read;
    for(auto index:cycle){const auto&r=rr[index];w.charge(times(n,times(n,n)));
        w.space(plus(times(n,n),times(n,plus(plus(out.predicates.size(),out.readers.size()),plus(r.cone.inequalities.size()+r.cone.equalities.size(),r.postwrite.size()+n)))),0,w.limits.clock_bits);
        for(const auto&p:r.cone.inequalities){auto row=rowmul(p.first,prefix);unsigned relation=p.second?1u:0u;if(seen_pred.emplace(row,relation).second)out.predicates.push_back({std::move(row),relation});}
        for(const auto&f:r.cone.equalities){auto row=rowmul(f,prefix);if(seen_pred.emplace(row,2u).second)out.predicates.push_back({std::move(row),2});}
        for(const auto&f:r.postwrite){auto row=rowmul(f,prefix);if(seen_read.insert(row).second)out.readers.push_back(std::move(row));}
        prefix=matmul(r.matrix,prefix);for(const auto&row:prefix)if(seen_read.insert(row).second)out.readers.push_back(row);
    }
    out.matrix=prefix;std::set<Vector,ControlRowLess> forms;
    for(const auto&p:out.predicates)if(forms.insert(p.form).second)out.forms.push_back(p.form);
    for(const auto&r:out.readers)if(forms.insert(r).second)out.forms.push_back(r);
    std::vector<Mat> powers{identity(n),prefix};
    auto getpower=[&](std::size_t k){while(k>=powers.size()){
        w.charge(times(n,times(n,n)));const auto coefficient=plus(plus(bits(prefix),bits(powers.back())),64);
        w.space(plus(times(powers.size()+1,times(n,n)),times(2*n,out.forms.size())),0,coefficient);
        auto following=matmul(prefix,powers.back());if(bits(following)>w.limits.clock_bits)return false;powers.push_back(std::move(following));}return true;};
    const std::pair<std::size_t,std::size_t> profiles[]={{0,1},{n,1},{n,2},{n,3},{n,4},{n,6},{n,8},{n,12}};
    for(const auto&profile:profiles){const auto h=profile.first,q=profile.second;if(!getpower(h+2*q))break;std::vector<ControlClock> clocks;bool accepted=true;
        for(const auto&form:out.forms){w.charge(times(n,n));auto a=rowmul(form,powers[h]),b=rowmul(form,powers[h+q]),c=rowmul(form,powers[h+2*q]);auto drift=add(b,a,true),following=add(c,b,true);Z factor;
            if(nz(drift)){std::size_t j=0;while(!mpz_sgn(drift[j].v))++j;Z remainder;mpz_tdiv_qr(factor.v,remainder.v,following[j].v,drift[j].v);if(mpz_sgn(remainder.v)||mpz_sgn(factor.v)<0){accepted=false;break;}for(std::size_t i=0;i<n;++i){Z value;mpz_mul(value.v,factor.v,drift[i].v);if(mpz_cmp(value.v,following[i].v)){accepted=false;break;}}if(!accepted)break;}
            else if(nz(following)){accepted=false;break;}
            ControlClock clock;clock.warm=h;clock.period=q;clock.factor=std::move(factor);
            for(std::size_t r=0;r<q;++r){auto base=rowmul(form,powers[h+r]);auto delta=add(rowmul(form,powers[h+r+q]),base,true);clock.bases.push_back(std::move(base));clock.drifts.push_back(std::move(delta));}
            clocks.push_back(std::move(clock));
        }
        if(accepted){out.warm=h;out.period=q;out.clocks=std::move(clocks);out.admitted=true;
            auto cost=plus(256,plus(matbytes(out.matrix),matbytes(out.forms)));
            for(const auto&clock:out.clocks)cost=plus(cost,plus(128,plus(matbytes(clock.bases),matbytes(clock.drifts))));
            w.retained_bytes=plus(w.retained_bytes,cost);w.space();return out;}
    }
    if(!extended)return out;
    // A quadratic clock has only zero or root-of-unity eigenvalues.
    // Every positive matrix power then has an absolute trace at most n.
    Z trace;
    for(std::size_t i=0;i<n;++i)
        mpz_add(trace.v,trace.v,powers.back()[i][i].v);
    if(mpz_cmpabs_ui(trace.v,static_cast<unsigned long>(n))>0)return out;
    for(const std::size_t q:{1,2,3,4,6,8,12}){
        if(!getpower(n+3*q))break;
        const auto&a=powers[n];const auto&b=powers[n+q];const auto&c=powers[n+2*q];const auto&d=powers[n+3*q];
        bool zero=true;Z check;
        w.charge(times(4,times(n,n)));
        for(std::size_t i=0;i<n&&zero;++i)for(std::size_t j=0;j<n;++j){
            mpz_sub(check.v,d[i][j].v,a[i][j].v);
            mpz_submul_ui(check.v,c[i][j].v,3);mpz_addmul_ui(check.v,b[i][j].v,3);
            if(mpz_sgn(check.v)){zero=false;break;}
        }
        if(!zero)continue;
        out.warm=n;out.period=q;out.admitted=true;out.quadratic=true;
        std::size_t cost=plus(256,plus(matbytes(out.matrix),matbytes(out.forms)));
        for(const auto&form:out.forms){
            ControlClock clock;clock.warm=n;clock.period=q;
            for(std::size_t r=0;r<q;++r){
                w.charge(times(3,times(n,n)));
                auto base=rowmul(form,powers[n+r]);auto next=rowmul(form,powers[n+r+q]);
                auto d1=add(next,base,true),d2=add(add(rowmul(form,powers[n+r+2*q]),next,true),d1,true);
                clock.bases.push_back(std::move(base));clock.drifts.push_back(std::move(d1));clock.seconds.push_back(std::move(d2));
            }
            cost=plus(cost,plus(128,plus(matbytes(clock.bases),plus(matbytes(clock.drifts),matbytes(clock.seconds)))));
            out.clocks.push_back(std::move(clock));
        }
        w.retained_bytes=plus(w.retained_bytes,cost);w.space();return out;
    }
    return out;
}
} // namespace

bool control_accepts(const ControlCone&cone,const Vector&values){
    for(const auto&p:cone.inequalities){if(p.first.size()!=values.size())throw std::invalid_argument("control input width mismatch");auto value=dot(p.first,values);if(mpz_cmp_ui(value.v,p.second?1:0)<0)return false;}
    for(const auto&r:cone.equalities){if(r.size()!=values.size())throw std::invalid_argument("control input width mismatch");if(mpz_sgn(dot(r,values).v))return false;}return true;
}
static ControlReport classify_control_impl(std::size_t width,const std::vector<pid_row>&program,const ControlLimits&limits,bool early_nonflat,bool extended=false,
                                          const std::vector<long>*original_face=nullptr){
    ControlReport out;out.profile=limits;auto rows=project(width,program,out.names);Work w(limits);
    try{
        const auto n=out.names.size();if(!limits.leaves||times(n,n)>limits.cells)throw Deferred("CONTROL_INITIAL_BUDGET");
        if(limits.leaves>std::numeric_limits<mp_bitcnt_t>::max())throw Deferred("CONTROL_INDEX_BUDGET");
        std::vector<long> face;
        if(original_face){
            std::map<long,long> representatives;
            for(std::size_t i=0;i<n;++i){
                const auto group=(*original_face)[out.names[i]];
                face.push_back(group<0?-1:representatives.emplace(group,static_cast<long>(i)).first->second);
            }
            out.face=true;
        }
        w.space(times(n,n));
        if(early_nonflat&&sampled_flat_rejection(rows,out.names,width,w))
            throw Deferred("CONTROL_NONFLAT_WITNESS");
        out.regions=regions(rows,n,w,original_face?&face:nullptr);
        for(const auto&r:out.regions){auto cost=plus(256,matbytes(r.matrix));
            for(const auto&p:r.cone.inequalities)cost=plus(cost,rowbytes(p.first));
            for(const auto&f:r.cone.equalities)cost=plus(cost,rowbytes(f));
            for(const auto&f:r.postwrite)cost=plus(cost,rowbytes(f));
            w.retained_bytes=plus(w.retained_bytes,cost);}
        w.space();out.adjacency=edges(out.regions,w,early_nonflat);graph_class(out);
        if(out.flat())for(const auto&cycle:out.cycles){
            auto cooked=recipe(out.regions,cycle,w,extended);
            if(extended)cooked.terminal=terminal_cycle(out.adjacency,cycle);
            out.recipes.push_back(std::move(cooked));
        }
    }catch(const Deferred&e){out.label="DEFERRED";out.reason=e.what();out.regions.clear();out.adjacency.clear();out.components.clear();out.cycles.clear();out.complex_cycles.clear();out.recipes.clear();}
    out.counters=std::move(w.counts);return out;
}
ControlReport classify_control(std::size_t width,const std::vector<pid_row>&program,const ControlLimits&limits){
    return classify_control_impl(width,program,limits,false);
}
ControlReport classify_extended_control(std::size_t width,const std::vector<pid_row>&program){
    return classify_control_impl(width,program,ControlLimits(),false,true);
}
ControlReport classify_flat_candidate(std::size_t width,const std::vector<pid_row>&program,const ControlLimits&limits){
    return classify_control_impl(width,program,limits,true);
}
namespace {
using PolicyPair=std::pair<std::size_t,std::size_t>;
struct PairControl {std::vector<PolicyPair> histories;ControlReport graph;};

bool append_region(Cone&cone,const Region&region,const Mat&prefix){
    for(const auto&entry:region.cone.inequalities)
        if(!inequality(cone,rowmul(entry.first,prefix),entry.second))return false;
    for(const auto&form:region.cone.equalities)
        if(!equality(cone,rowmul(form,prefix)))return false;
    return true;
}

PairControl pair_control(const ControlReport&base){
    const auto count=base.regions.size();
    constexpr std::size_t max_pairs=1536;
    constexpr auto missing=std::numeric_limits<std::size_t>::max();
    PairControl out;
    auto&histories=out.histories;
    std::vector<std::size_t> ids(count*count,missing);
    for(std::size_t i=0;i<count;++i){
        for(auto j=mpz_scan1(base.adjacency[i].v,0);j<count;j=mpz_scan1(base.adjacency[i].v,j+1)){
            if(histories.size()==max_pairs)throw Deferred("HISTORY_PAIR_BUDGET");
            ids[i*count+j]=histories.size();
            histories.emplace_back(i,j);
        }
    }
    auto&lifted=out.graph;
    lifted.adjacency.resize(histories.size());
    Work work(base.profile);
    for(std::size_t id=0;id<histories.size();++id){
        const auto i=histories[id].first,j=histories[id].second;
        const auto&left=base.regions[i];
        const auto&middle=base.regions[j];
        auto common=left.cone;
        if(!append_region(common,middle,left.matrix))continue;
        const auto prefix=matmul(middle.matrix,left.matrix);
        for(auto k=mpz_scan1(base.adjacency[j].v,0);k<count;k=mpz_scan1(base.adjacency[j].v,k+1)){
            auto cone=common;
            if(append_region(cone,base.regions[k],prefix)&&work.feasible(std::move(cone))!=0)
                mpz_setbit(lifted.adjacency[id].v,static_cast<mp_bitcnt_t>(ids[j*count+k]));
        }
    }
    graph_class(lifted);
    return out;
}

bool pair_recipes(ControlReport&base,const PairControl&pairs,bool extended,bool partial){
    const auto&lifted=pairs.graph;
    if(!lifted.flat())return false;
    Work clocks(base.profile);
    std::vector<ControlRecipe> recipes;
    recipes.reserve(lifted.cycles.size());
    for(const auto&cycle:lifted.cycles){
        std::vector<std::size_t> policies;
        policies.reserve(cycle.size());
        for(auto id:cycle)policies.push_back(pairs.histories[id].second);
        auto proved=recipe(base.regions,policies,clocks,extended);
        if(!partial&&!proved.admitted)return false;
        if(extended)proved.terminal=terminal_cycle(lifted.adjacency,cycle);
        recipes.push_back(std::move(proved));
    }
    base.label=lifted.label;
    base.cycles=lifted.cycles;
    base.recipes=std::move(recipes);
    return true;
}
}

#include "l0_control_next_detail.hpp"
} }
