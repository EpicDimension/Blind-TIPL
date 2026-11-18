#ifndef PID_D0_ACTIVITY_HPP
#define PID_D0_ACTIVITY_HPP
// Optional Word-owned calendars. Lookup must return a const populated Node&
// with distance, successor (d0::Z), cycle->states (vector<d0::Z>). It must throw
// for a missing mask and must never populate a graph. No Node fields change.
#include "d0.hpp"
#include <algorithm>
#include <array>
#include <limits>
#include <stdexcept>
#include <type_traits>
#include <unordered_map>
#include <unordered_set>
#include <utility>

namespace pid_d0_activity {
struct Supply {
    bool infinite=false;
    std::size_t steps=0,pc=std::numeric_limits<std::size_t>::max();
};
inline bool operator==(const Supply& a,const Supply& b){return a.infinite==b.infinite&&a.steps==b.steps&&a.pc==b.pc;}
struct SupplyEntry {d0::Z mask;std::size_t variable=0;Supply value;};
struct Snapshot {std::vector<std::pair<d0::Z,d0::Z>> cycles;std::vector<SupplyEntry> supplies;};
namespace detail {
inline mp_bitcnt_t bit(std::size_t v){if(v>std::numeric_limits<mp_bitcnt_t>::max())throw std::length_error("activity bit index exceeds GMP");return static_cast<mp_bitcnt_t>(v);}
inline std::string key(mpz_srcptr z){if(!mpz_sgn(z))return {};std::string out((mpz_sizeinbase(z,2)+7)/8,'\0');std::size_t count=0;mpz_export(&out[0],&count,-1,1,0,0,z);return out;}
inline d0::Z mask(const std::string& value){d0::Z out;mpz_import(out.v,value.size(),-1,1,0,0,value.data());return out;}
struct Key {std::string mask;std::size_t variable;};
inline bool operator==(const Key& a,const Key& b){return a.variable==b.variable&&a.mask==b.mask;}
struct Hash {std::size_t operator()(const Key& k)const{auto h=std::hash<std::string>{}(k.mask);return h^(std::hash<std::size_t>{}(k.variable)+std::size_t(0x9e3779b9)+(h<<6)+(h>>2));}};
struct Cycle {d0::Z active,produced;};
}

template<class Lookup> class Queries {
    const std::vector<pid_row>& rows_;
    std::size_t width_;
    Lookup lookup_;
    d0::Z produced_;
    std::unordered_map<std::string,detail::Cycle> cycles_;
    std::unordered_map<std::size_t,d0::Z> producers_;
    std::unordered_map<detail::Key,Supply,detail::Hash> supplies_;
    void valid(mpz_srcptr mask)const{if(mpz_sgn(mask)<0||(mpz_sgn(mask)&&mpz_sizeinbase(mask,2)>width_))throw std::invalid_argument("mask outside activity Word");}
    d0::Z active(mpz_srcptr mask){
        const auto& node=lookup_(mask);d0::Z state,activity;mpz_set(state.v,mask);
        for(std::size_t pc=0;pc<rows_.size();++pc){const auto& r=rows_[pc];auto source=r.variable[0][0];if(!mpz_tstbit(state.v,detail::bit(source)))continue;
            bool enabled=true;for(unsigned i=0;i<r.size[1];++i)if(!mpz_tstbit(state.v,detail::bit(r.variable[1][i])))enabled=false;
            if(!enabled)continue;mpz_setbit(activity.v,detail::bit(pc));mpz_clrbit(state.v,detail::bit(source));
            for(unsigned i=0;i<r.size[2];++i)mpz_setbit(state.v,detail::bit(r.variable[2][i]));
        }
        if(mpz_cmp(state.v,node.successor.v))throw std::invalid_argument("activity Word differs from populated graph");++scanned_passes;return activity;
    }
    detail::Cycle& cycle(mpz_srcptr mask){
        const auto& node=lookup_(mask);const auto& states=node.cycle->states;if(states.empty())throw std::invalid_argument("empty populated cycle");
        auto k=detail::key(states.front().v);auto old=cycles_.find(k);if(old!=cycles_.end())return old->second;
        detail::Cycle data;for(const auto& state:states){auto a=active(state.v);mpz_ior(data.active.v,data.active.v,a.v);}
        for(std::size_t pc=0;pc<rows_.size();++pc)if(mpz_tstbit(data.active.v,detail::bit(pc)))for(unsigned i=0;i<rows_[pc].size[2];++i)mpz_setbit(data.produced.v,detail::bit(rows_[pc].variable[2][i]));
        return cycles_.emplace(std::move(k),std::move(data)).first->second;
    }
public:
    std::size_t scanned_passes=0;
    Queries(const std::vector<pid_row>& rows,std::size_t width,Lookup lookup):rows_(rows),width_(width),lookup_(std::move(lookup)){
        for(const auto& r:rows){if(r.size[0]!=1||r.size[1]>2||r.size[2]>2)throw std::invalid_argument("expected D0 activity Word");
            std::vector<unsigned long> all;for(unsigned g=0;g<3;++g)for(unsigned i=0;i<r.size[g];++i){auto v=r.variable[g][i];if(v>=width)throw std::invalid_argument("activity variable outside Word");all.push_back(v);}
            std::sort(all.begin(),all.end());if(std::adjacent_find(all.begin(),all.end())!=all.end())throw std::invalid_argument("overlapping activity roles");
            for(unsigned i=0;i<r.size[2];++i)mpz_setbit(produced_.v,detail::bit(r.variable[2][i]));}
    }
    const d0::Z& cycle_activity(mpz_srcptr mask){valid(mask);return cycle(mask).active;}
    Supply last_supply(mpz_srcptr mask,std::size_t variable){
        valid(mask);if(variable>=width_)throw std::invalid_argument("activity variable outside Word");const auto& first=lookup_(mask);
        if(!mpz_tstbit(produced_.v,detail::bit(variable)))return {};
        detail::Key k{detail::key(mask),variable};auto cached=supplies_.find(k);if(cached!=supplies_.end())return cached->second;
        if(mpz_tstbit(cycle(mask).produced.v,detail::bit(variable)))return {true,0,std::numeric_limits<std::size_t>::max()};
        if(!first.distance)return {};
        auto producer=producers_.find(variable);if(producer==producers_.end()){d0::Z pcs;for(std::size_t pc=0;pc<rows_.size();++pc)for(unsigned i=0;i<rows_[pc].size[2];++i)if(rows_[pc].variable[2][i]==variable)mpz_setbit(pcs.v,detail::bit(pc));producer=producers_.emplace(variable,std::move(pcs)).first;}
        d0::Z current;mpz_set(current.v,mask);std::size_t elapsed=0;Supply result;
        while(lookup_(current.v).distance){
            if(elapsed){auto known=supplies_.find({detail::key(current.v),variable});if(known!=supplies_.end()){if(known->second.steps){result=known->second;if(result.steps>std::numeric_limits<std::size_t>::max()-elapsed)throw std::length_error("supply step overflow");result.steps+=elapsed;}break;}}
            auto hit=active(current.v);mpz_and(hit.v,hit.v,producer->second.v);if(mpz_sgn(hit.v)){result.steps=elapsed+1;result.pc=mpz_sizeinbase(hit.v,2)-1;}
            ++elapsed;mpz_set(current.v,lookup_(current.v).successor.v);
        }
        supplies_.emplace(std::move(k),result);return result;
    }
    std::size_t cycle_entries()const{return cycles_.size();}
    std::size_t supply_entries()const{return supplies_.size();}
    std::size_t retained_bytes()const noexcept{
        const auto storage=[](const auto& map){
            using Entry=typename std::decay_t<decltype(map)>::value_type;
            return map.empty()?0:map.bucket_count()*sizeof(void*)
                +map.size()*(sizeof(Entry)+sizeof(void*));
        };
        const auto limbs=[](const d0::Z& value){return mpz_size(value.v)*sizeof(mp_limb_t);};
        auto bytes=sizeof(*this)+storage(cycles_)+storage(producers_)+storage(supplies_)
            +limbs(produced_);
        for(const auto& entry:cycles_)
            bytes+=entry.first.size()+limbs(entry.second.active)+limbs(entry.second.produced);
        for(const auto& entry:producers_)bytes+=limbs(entry.second);
        for(const auto& entry:supplies_)bytes+=entry.first.mask.size();
        return bytes;
    }
    Snapshot snapshot()const{
        Snapshot out;for(const auto& item:cycles_)out.cycles.emplace_back(detail::mask(item.first),item.second.active);
        for(const auto& item:supplies_)out.supplies.push_back({detail::mask(item.first.mask),item.first.variable,item.second});return out;
    }
    void restore(const Snapshot& saved){
        std::unordered_set<std::string> seen_cycles;
        for(const auto& item:saved.cycles){valid(item.first.v);const auto& n=lookup_(item.first.v);auto key=detail::key(item.first.v);
            if(n.cycle->states.empty()||mpz_cmp(n.cycle->states.front().v,item.first.v)||!seen_cycles.insert(key).second||mpz_cmp(cycle_activity(item.first.v).v,item.second.v))throw std::invalid_argument("invalid saved cycle activity");}
        std::unordered_map<detail::Key,bool,detail::Hash> seen_supplies;
        for(const auto& item:saved.supplies){detail::Key key{detail::key(item.mask.v),item.variable};
            if(item.value.infinite||(!item.value.steps&&item.value.pc!=std::numeric_limits<std::size_t>::max())||!seen_supplies.emplace(key,true).second||!(last_supply(item.mask.v,item.variable)==item.value)||supplies_.find(key)==supplies_.end())throw std::invalid_argument("invalid saved finite supply");}
    }
};

// Optional structural certificate. Two bounded-degree nodes per PC: firing
// nodes0..m-1 and source gatesm..2m-1. Gate-only waiting SCCs are not productive.
struct EventGraph {std::size_t count=0;std::vector<std::array<std::size_t,2>> edges;};
inline EventGraph event_graph(const std::vector<pid_row>& rows){
    const auto none=std::numeric_limits<std::size_t>::max();if(rows.size()>none/2)throw std::length_error("event graph exceeds size_t");
    EventGraph out;out.count=rows.size();out.edges.resize(2*rows.size(),{none,none});
    std::unordered_map<unsigned long,std::vector<std::size_t>> consumers;
    for(std::size_t pc=0;pc<rows.size();++pc){if(rows[pc].size[0]!=1||rows[pc].size[1]>2||rows[pc].size[2]>2)throw std::invalid_argument("expected D0 event graph");consumers[rows[pc].variable[0][0]].push_back(pc);}
    for(const auto& item:consumers){const auto& cs=item.second;for(std::size_t i=0;i<cs.size();++i){auto pc=cs[i];out.edges[rows.size()+pc][0]=pc;if(rows[pc].size[1])out.edges[rows.size()+pc][1]=rows.size()+cs[(i+1)%cs.size()];}}
    for(std::size_t pc=0;pc<rows.size();++pc){unsigned slot=0;for(unsigned i=0;i<rows[pc].size[2];++i){auto found=consumers.find(rows[pc].variable[2][i]);if(found==consumers.end())continue;const auto& cs=found->second;auto at=std::upper_bound(cs.begin(),cs.end(),pc)-cs.begin();out.edges[pc][slot++]=rows.size()+cs[at%cs.size()];}}
    return out;
}
inline std::vector<std::size_t> finite_pcs(const std::vector<pid_row>& rows){
    auto graph=event_graph(rows);const auto n=graph.edges.size(),none=std::numeric_limits<std::size_t>::max();
    std::vector<std::size_t> indices(n,none),low(n),component(n),stack,dfs;
    std::vector<unsigned char> active(n),edge,productive;std::size_t serial=0;
    for(std::size_t root=0;root<n;++root){if(indices[root]!=none)continue;indices[root]=low[root]=serial++;stack.push_back(root);active[root]=1;dfs.push_back(root);edge.push_back(0);
        while(!dfs.empty()){auto v=dfs.back();if(edge.back()<2){auto target=graph.edges[v][edge.back()++];if(target==none)continue;
                if(indices[target]==none){indices[target]=low[target]=serial++;stack.push_back(target);active[target]=1;dfs.push_back(target);edge.push_back(0);}
                else if(active[target])low[v]=std::min(low[v],indices[target]);
            }else{dfs.pop_back();edge.pop_back();if(low[v]==indices[v]){std::size_t count=0;bool fires=false;
                    for(;;){auto member=stack.back();stack.pop_back();active[member]=0;component[member]=productive.size();++count;fires|=member<rows.size();if(member==v)break;}productive.push_back(fires&&count>1);}
                if(!dfs.empty())low[dfs.back()]=std::min(low[dfs.back()],low[v]);}}
    }
    std::vector<unsigned char> infinite(n);std::vector<std::size_t> queue;
    for(std::size_t v=0;v<n;++v)if(productive[component[v]]){infinite[v]=1;queue.push_back(v);}
    for(std::size_t i=0;i<queue.size();++i)for(auto target:graph.edges[queue[i]])if(target!=none&&!infinite[target]){infinite[target]=1;queue.push_back(target);}
    std::vector<std::size_t> finite;for(std::size_t pc=0;pc<rows.size();++pc)if(!infinite[pc])finite.push_back(pc);return finite;
}
} // pid_d0_activity
#endif
