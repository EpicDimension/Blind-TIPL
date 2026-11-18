#ifndef PID_COEXISTENCE_HPP
#define PID_COEXISTENCE_HPP
// Structural rank-four prefix only. No numeric matrices, masks from a query,
// fixed variable limit or clause-count admission limit enter this certificate.
#include "d0.hpp"
#include <algorithm>
#include <array>
#include <limits>
#include <optional>
#include <stdexcept>
#include <unordered_set>
#include <utility>

namespace pid_coexistence {
constexpr unsigned format=1;
struct Prefix {
    std::size_t steps=0;
    d0::Z keep;
    bool prunes(std::size_t count)const{
        if(count>std::numeric_limits<mp_bitcnt_t>::max())throw std::length_error("program exceeds GMP bit index");
        // cook sets only bits below count: one missing bit proves a reduction.
        return mpz_scan0(keep.v,0)<static_cast<mp_bitcnt_t>(count);
    }
};
struct Scratch {std::size_t clauses=0,scratch=0;bool spilled=false;};
namespace detail {
using U=std::uint64_t;
inline unsigned pop(U v){unsigned n=0;for(;v;v&=v-1)++n;return n;}
struct Row {U source=0,guard=0,target=0;};
inline Row bits(const pid_row& row){Row out;U* roles[]={&out.source,&out.guard,&out.target};for(unsigned g=0;g<3;++g)for(unsigned j=0;j<row.size[g];++j)*roles[g]|=U(1)<<row.variable[g][j];return out;}
inline void keep(Prefix& out,std::size_t pc){if(pc>std::numeric_limits<mp_bitcnt_t>::max())throw std::length_error("PC exceeds GMP bit index");mpz_setbit(out.keep.v,static_cast<mp_bitcnt_t>(pc));}
inline void step(Prefix& out){if(out.steps==std::numeric_limits<std::size_t>::max())throw std::length_error("structural prefix exceeds size_t");++out.steps;}

struct Overflow{};
struct Small {
    std::array<U,64> values;unsigned size=0;
    Small()=default;
    Small(const Small& other):size(other.size){std::copy_n(other.values.begin(),size,values.begin());}
    Small& operator=(const Small& other){size=other.size;std::copy_n(other.values.begin(),size,values.begin());return *this;}
};
inline void push(Small& a,U v){if(a.size==a.values.size())throw Overflow();a.values[a.size++]=v;}
inline void minimal(Small& a){
    std::sort(a.values.begin(),a.values.begin()+a.size,[](U x,U y){auto p=pop(x),q=pop(y);return p<q||(p==q&&x<y);});
    unsigned out=0,start=0,rank=0;U previous=0;bool first=true;
    for(unsigned i=0;i<a.size;++i){auto v=a.values[i];if(!first&&v==previous)continue;first=false;previous=v;auto r=pop(v);if(r>4)continue;
        if(r!=rank){rank=r;start=out;}bool implied=false;for(unsigned j=0;j<start;++j)if((v&a.values[j])==a.values[j]){implied=true;break;}
        if(!implied)a.values[out++]=v;
    }a.size=out;
}
inline bool permits(const Small& a,U required){for(unsigned i=0;i<a.size;++i)if((required&a.values[i])==a.values[i])return false;return true;}
inline bool equal(const Small& a,const Small& b){return a.size==b.size&&std::equal(a.values.begin(),a.values.begin()+a.size,b.values.begin());}
inline void transfer(Small& f,const Row& row,Scratch& work){
    auto required=row.source|row.guard;if(!permits(f,required))return;
    Small a=f,b,out;push(a,required);minimal(a);push(b,row.source);
    for(unsigned i=0;i<f.size;++i)if(!(f.values[i]&row.target))push(b,f.values[i]&~required);minimal(b);
    for(unsigned i=0;i<a.size;++i)for(unsigned j=0;j<b.size;++j)if(pop(a.values[i]|b.values[j])<=4)push(out,a.values[i]|b.values[j]);
    work.scratch=std::max(work.scratch,std::size_t(out.size));minimal(out);work.clauses=std::max(work.clauses,std::size_t(out.size));f=out;
}
inline Prefix inline_cook(const Row* rows,std::size_t count,Scratch& work){
    Prefix out;Small state;
    for(;;){Small next=state;for(std::size_t pc=0;pc<count;++pc)transfer(next,rows[pc],work);if(equal(next,state))break;state=next;step(out);}
    for(std::size_t pc=0;pc<count;++pc){const auto& row=rows[pc];if(permits(state,row.source|row.guard))keep(out,pc);transfer(state,row,work);}return out;
}
using Masks=std::vector<U>;
inline Masks minimal(Masks a){
    a.erase(std::remove_if(a.begin(),a.end(),[](U v){return pop(v)>4;}),a.end());
    std::sort(a.begin(),a.end(),[](U x,U y){auto p=pop(x),q=pop(y);return p<q||(p==q&&x<y);});a.erase(std::unique(a.begin(),a.end()),a.end());
    Masks out;out.reserve(a.size());std::size_t start=0;unsigned rank=0;
    for(auto v:a){auto r=pop(v);if(r!=rank){rank=r;start=out.size();}bool implied=false;for(std::size_t i=0;i<start;++i)if((v&out[i])==out[i]){implied=true;break;}if(!implied)out.push_back(v);}return out;
}
struct Wide64 {U zeros=0;Masks facts;};
inline bool permits(const Wide64& f,U r){if(f.zeros&r)return false;for(auto v:f.facts)if((r&v)==v)return false;return true;}
inline Wide64 transfer(const Wide64& f,const Row& row,Scratch& work){
    auto r=row.source|row.guard;if(!permits(f,r))return f;Wide64 out;out.zeros=f.zeros&~row.target;
    if(!row.guard&&pop(row.source)==1)out.zeros|=row.source;
    Masks same,a,b;for(auto v:f.facts){bool stable=!(v&(row.source|row.target));if(stable)same.push_back(v);else if(!(v&out.zeros))a.push_back(v);
        if(!(v&row.target)){auto reduced=v&~r;if(!(reduced&out.zeros)&&!(stable&&reduced==v))b.push_back(reduced);}}
    for(U zeros=f.zeros&row.target;zeros;zeros&=zeros-1)a.push_back(zeros&(~zeros+1));
    if(!(r&out.zeros))a.push_back(r);if(!(row.source&out.zeros))b.push_back(row.source);a=minimal(std::move(a));b=minimal(std::move(b));
    bool lookup=b.size()>16&&std::any_of(a.begin(),a.end(),[](U v){return pop(v)==4;});std::unordered_set<U> indexed;if(lookup)indexed.insert(b.begin(),b.end());
    for(auto left:a){if(lookup&&pop(left)==4){bool found=indexed.count(0)!=0;for(U sub=left;sub&&!found;sub=(sub-1)&left)found=indexed.count(sub)!=0;if(found)same.push_back(left);}
        else for(auto right:b)if(pop(left|right)<=4)same.push_back(left|right);}
    work.scratch=std::max(work.scratch,same.size());out.facts=minimal(std::move(same));work.clauses=std::max(work.clauses,out.facts.size());return out;
}
inline Prefix wide64_cook(const Row* rows,std::size_t count,Scratch& work){
    Prefix out;Wide64 state;
    for(;;){auto next=state;for(std::size_t pc=0;pc<count;++pc)next=transfer(next,rows[pc],work);if(next.zeros==state.zeros&&next.facts==state.facts)break;state=std::move(next);step(out);}
    for(std::size_t pc=0;pc<count;++pc){const auto& row=rows[pc];if(permits(state,row.source|row.guard))keep(out,pc);state=transfer(state,row,work);}return out;
}

// Large alphabets: at most four compact variable IDs per relational clause.
// The zero set is one dense bitvector after locally compressing mentioned IDs.
using V=unsigned long;
struct Clause {std::array<V,4> v{};unsigned char size=0;};
inline bool operator==(const Clause& a,const Clause& b){return a.size==b.size&&std::equal(a.v.begin(),a.v.begin()+a.size,b.v.begin());}
inline bool less(const Clause& a,const Clause& b){return a.size!=b.size?a.size<b.size:std::lexicographical_compare(a.v.begin(),a.v.begin()+a.size,b.v.begin(),b.v.begin()+b.size);}
inline bool subset(const Clause& a,const Clause& b){return std::includes(b.v.begin(),b.v.begin()+b.size,a.v.begin(),a.v.begin()+a.size);}
inline bool intersects(const Clause& a,const Clause& b){for(unsigned i=0;i<a.size;++i)for(unsigned j=0;j<b.size;++j)if(a.v[i]==b.v[j])return true;return false;}
inline Clause role(const pid_row& r,unsigned g){Clause c;c.size=static_cast<unsigned char>(r.size[g]);std::copy(r.variable[g],r.variable[g]+r.size[g],c.v.begin());std::sort(c.v.begin(),c.v.begin()+c.size);return c;}
inline bool unite(const Clause& a,const Clause& b,Clause& out){unsigned i=0,j=0;out.size=0;while(i<a.size||j<b.size){V v;if(j==b.size||(i<a.size&&a.v[i]<b.v[j]))v=a.v[i++];else if(i==a.size||b.v[j]<a.v[i])v=b.v[j++];else{v=a.v[i++];++j;}if(out.size==4)return false;out.v[out.size++]=v;}return true;}
inline Clause difference(const Clause& a,const Clause& b){Clause c;for(unsigned i=0;i<a.size;++i)if(!std::binary_search(b.v.begin(),b.v.begin()+b.size,a.v[i]))c.v[c.size++]=a.v[i];return c;}
struct Hash {std::size_t operator()(const Clause& c)const{std::size_t h=c.size;for(unsigned i=0;i<c.size;++i)h^=std::hash<V>{}(c.v[i])+std::size_t(0x9e3779b9)+(h<<6)+(h>>2);return h;}};
using Clauses=std::vector<Clause>;
inline Clauses minimal(Clauses a){
    std::sort(a.begin(),a.end(),less);a.erase(std::unique(a.begin(),a.end()),a.end());Clauses out;out.reserve(a.size());std::size_t start=0;unsigned rank=0;
    for(const auto& v:a){if(v.size!=rank){rank=v.size;start=out.size();}bool implied=false;for(std::size_t i=0;i<start;++i)if(subset(out[i],v)){implied=true;break;}if(!implied)out.push_back(v);}return out;
}
struct Large {std::vector<U> zeros;Clauses facts;};
inline bool zero(const Large& state,V v){return (state.zeros[v/64]>>(v%64))&1;}
inline void zero(Large& state,V v,bool value){if(value)state.zeros[v/64]|=U(1)<<(v%64);else state.zeros[v/64]&=~(U(1)<<(v%64));}
inline bool hits_zero(const Large& state,const Clause& c){for(unsigned i=0;i<c.size;++i)if(zero(state,c.v[i]))return true;return false;}
inline bool permits(const Large& state,const Clause& c){if(hits_zero(state,c))return false;for(const auto& bad:state.facts)if(subset(bad,c))return false;return true;}
inline Large transfer(const Large& f,const pid_row& row,Scratch& work){
    auto s=role(row,0),g=role(row,1),t=role(row,2);Clause r;unite(s,g,r);if(!permits(f,r))return f;
    Large out;out.zeros=f.zeros;for(unsigned i=0;i<t.size;++i)zero(out,t.v[i],false);if(!g.size&&s.size==1)zero(out,s.v[0],true);
    Clause written;unite(s,t,written);Clauses same,a,b;
    for(const auto& bad:f.facts){bool stable=!intersects(bad,written);if(stable)same.push_back(bad);else if(!hits_zero(out,bad))a.push_back(bad);
        if(!intersects(bad,t)){auto reduced=difference(bad,r);if(!hits_zero(out,reduced)&&!(stable&&reduced==bad))b.push_back(reduced);}}
    for(unsigned i=0;i<t.size;++i)if(zero(f,t.v[i])){Clause c;c.size=1;c.v[0]=t.v[i];a.push_back(c);}
    if(!hits_zero(out,r))a.push_back(r);if(!hits_zero(out,s))b.push_back(s);a=minimal(std::move(a));b=minimal(std::move(b));
    bool lookup=b.size()>16&&std::any_of(a.begin(),a.end(),[](const Clause& c){return c.size==4;});std::unordered_set<Clause,Hash> indexed;if(lookup)indexed.insert(b.begin(),b.end());
    for(const auto& left:a){if(lookup&&left.size==4){bool found=false;for(unsigned bits=0;bits<16&&!found;++bits){Clause sub;for(unsigned i=0;i<4;++i)if(bits&(1u<<i))sub.v[sub.size++]=left.v[i];found=indexed.count(sub)!=0;}if(found)same.push_back(left);}
        else for(const auto& right:b){Clause result;if(unite(left,right,result))same.push_back(result);}}
    work.scratch=std::max(work.scratch,same.size());out.facts=minimal(std::move(same));work.clauses=std::max(work.clauses,out.facts.size());return out;
}
inline Prefix large_cook(const std::vector<pid_row>& rows,std::size_t variables,Scratch& work){
    Prefix out;Large state;state.zeros.resize((variables+63)/64);
    for(;;){auto next=state;for(const auto& row:rows)next=transfer(next,row,work);if(next.zeros==state.zeros&&next.facts==state.facts)break;state=std::move(next);step(out);}
    for(std::size_t pc=0;pc<rows.size();++pc){Clause r;unite(role(rows[pc],0),role(rows[pc],1),r);if(permits(state,r))keep(out,pc);state=transfer(state,rows[pc],work);}return out;
}
} // detail

inline Prefix cook(const std::vector<pid_row>& input,Scratch* stats=nullptr){
    Scratch work;bool small=true;
    for(const auto& row:input){if(row.size[0]<1||row.size[0]>2||row.size[1]>2||row.size[2]>2)throw std::invalid_argument("expected L0 row");
        std::array<unsigned long,6> all{};unsigned count=0;for(unsigned g=0;g<3;++g)for(unsigned j=0;j<row.size[g];++j){auto v=row.variable[g][j];all[count++]=v;small&=v<64;}
        std::sort(all.begin(),all.begin()+count);if(std::adjacent_find(all.begin(),all.begin()+count)!=all.begin()+count)throw std::invalid_argument("overlapping instruction roles");}
    const auto fast=[&](const std::vector<pid_row>& rows){
        std::array<detail::Row,16> local;std::vector<detail::Row> overflow;
        if(rows.size()>local.size())overflow.resize(rows.size());auto packed=overflow.empty()?local.data():overflow.data();
        for(std::size_t pc=0;pc<rows.size();++pc)packed[pc]=detail::bits(rows[pc]);
        try{return detail::inline_cook(packed,rows.size(),work);}catch(const detail::Overflow&){work.spilled=true;return detail::wide64_cook(packed,rows.size(),work);}};
    Prefix result;
    if(small)result=fast(input);
    else{
        std::vector<unsigned long> variables;for(const auto& row:input)for(unsigned g=0;g<3;++g)variables.insert(variables.end(),row.variable[g],row.variable[g]+row.size[g]);
        std::sort(variables.begin(),variables.end());variables.erase(std::unique(variables.begin(),variables.end()),variables.end());auto rows=input;
        for(auto& row:rows)for(unsigned g=0;g<3;++g)for(unsigned j=0;j<row.size[g];++j)row.variable[g][j]=static_cast<unsigned long>(std::lower_bound(variables.begin(),variables.end(),row.variable[g][j])-variables.begin());
        result=variables.size()<=64?fast(rows):detail::large_cook(rows,variables.size(),work);
    }
    if(stats)*stats=work;return result;
}
inline std::optional<Prefix> recognize(const std::vector<pid_row>& program){auto out=cook(program);if(!out.prunes(program.size()))return std::nullopt;return out;}
inline void validate(const std::vector<pid_row>& program,const Prefix& prefix){if(mpz_sgn(prefix.keep.v)<0)throw std::invalid_argument("negative retained-PC mask");auto expected=cook(program);if(expected.steps!=prefix.steps||mpz_cmp(expected.keep.v,prefix.keep.v))throw std::invalid_argument("invalid coexistence certificate");}
} // pid_coexistence
#endif
