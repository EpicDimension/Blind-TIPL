#ifndef PID_HIERARCHY_CLOCK_HPP
#define PID_HIERARCHY_CLOCK_HPP

#include "hierarchy_accel.hpp"
#include <array>
#include <map>

namespace d0::hierarchy_clock {

constexpr std::size_t max_rows=256, max_coordinates=64;

struct Slice {
    std::vector<pid_row> rows;
    std::vector<std::size_t> coordinates;
    std::size_t observed=0;
    bool d0=true;
};

inline Slice slice(const std::vector<pid_row>& rows,std::size_t width,std::size_t observed,
                   const std::vector<std::size_t>* also=nullptr){
    std::vector<bool> live(width);
    live[observed]=true;
    if(also)for(auto v:*also)live[v]=true;
    const auto writes=[&](const pid_row& row){
        for(auto role:{0u,2u})for(unsigned i=0;i<row.size[role];++i)
            if(live[row.variable[role][i]])return true;
        return false;
    };
    bool changed=true;
    while(changed){
        changed=false;
        for(auto at=rows.rbegin();at!=rows.rend();++at)if(writes(*at))
            for(unsigned role=0;role<2;++role)for(unsigned i=0;i<at->size[role];++i){
                const auto v=at->variable[role][i];
                if(!live[v]){live[v]=true;changed=true;}
            }
    }
    Slice result;
    std::vector<std::size_t> local(width);
    for(std::size_t v=0;v<width;++v)if(live[v]){
        local[v]=result.coordinates.size();
        result.coordinates.push_back(v);
    }
    result.observed=local[observed];
    for(auto row:rows)if(writes(row)){
        unsigned targets=0;
        for(unsigned i=0;i<row.size[2];++i)if(live[row.variable[2][i]])
            row.variable[2][targets++]=row.variable[2][i];
        row.size[2]=targets;
        for(unsigned role=0;role<3;++role)for(unsigned i=0;i<row.size[role];++i)
            row.variable[role][i]=static_cast<unsigned long>(local[row.variable[role][i]]);
        result.d0&=row.size[0]==1;
        result.rows.push_back(row);
    }
    return result;
}

inline Vector gather(const Slice& slice,const Vector& input){
    Vector state;
    state.reserve(slice.coordinates.size());
    for(auto v:slice.coordinates)if(v<input.size())state.push_back(input[v]);else state.emplace_back();
    return state;
}

inline std::uint64_t support(const Vector& input){
    std::uint64_t out=0;
    for(std::size_t i=0;i<input.size();++i)if(mpz_sgn(input[i].v))out|=std::uint64_t{1}<<i;
    return out;
}

struct Unary {
    std::uint64_t required=0,source=0,targets=0;
    unsigned from=0,count=0;
    std::array<unsigned,2> to{};
};

inline std::vector<Unary> unary_rows(const Slice& slice){
    std::vector<Unary> code;
    code.reserve(slice.rows.size());
    for(const auto& row:slice.rows){
        Unary entry;
        entry.from=static_cast<unsigned>(row.variable[0][0]);
        entry.required=entry.source=std::uint64_t{1}<<entry.from;
        for(unsigned i=0;i<row.size[1];++i)entry.required|=std::uint64_t{1}<<row.variable[1][i];
        for(unsigned i=0;i<row.size[2];++i){
            entry.to[entry.count++]=static_cast<unsigned>(row.variable[2][i]);
            entry.targets|=std::uint64_t{1}<<row.variable[2][i];
        }
        code.push_back(entry);
    }
    return code;
}

inline bool equal(const Vector& left,const Vector& right){
    for(std::size_t i=0;i<left.size();++i)if(mpz_cmp(left[i].v,right[i].v))return false;
    return true;
}

inline bool small(const Vector& state){
    return std::all_of(state.begin(),state.end(),[](const Z& value){return mpz_sizeinbase(value.v,2)<=256;});
}

template<class Step>
std::optional<hierarchy_accel::Support> orbit(const Slice& slice,const Vector& input,Step&& step){
    if(slice.coordinates.size()>max_coordinates||slice.rows.size()>max_rows)return std::nullopt;
    auto state=gather(slice,input);
    hierarchy_accel::Support result;
    const auto budget=std::min<std::size_t>(1024,32768/std::max<std::size_t>(1,slice.rows.size()));
    if(slice.d0){
        const auto code=unary_rows(slice);
        auto mask=support(state);
        std::map<std::uint64_t,std::size_t> seen;
        const auto observed=std::uint64_t{1}<<slice.observed;
        for(std::size_t i=0;i<=budget;++i){
            const auto position=seen.emplace(mask,i);
            if(!position.second){result.prefix=position.first->second;return result;}
            result.zero.push_back(!(mask&observed));
            for(const auto& row:code)if((mask&row.required)==row.required)mask=(mask^row.source)|row.targets;
        }
        return std::nullopt;
    }
    if(state.size()>24||!small(state))return std::nullopt;
    // Brent keeps one exact checkpoint, not a copy of every numeric state.
    // Replay just enough to locate the first boundary of the certified cycle.
    const auto entry=state;
    auto checkpoint=state;
    const auto pass=[&](Vector& values){for(const auto& row:slice.rows)step(row,values);};
    std::size_t power=1,period=0;
    for(std::size_t i=1;i<=std::min<std::size_t>(budget,128);++i){
        pass(state);
        if(!small(state))return std::nullopt;
        ++period;
        if(equal(checkpoint,state)){
            state=entry;
            checkpoint=entry;
            for(std::size_t j=0;j<period;++j)pass(checkpoint);
            while(!equal(state,checkpoint)){pass(state);pass(checkpoint);++result.prefix;}
            state=entry;
            for(std::size_t j=0;j<result.prefix+period;++j){
                result.zero.push_back(!mpz_sgn(state[slice.observed].v));
                pass(state);
            }
            return result;
        }
        if(period==power){checkpoint=state;power*=2;period=0;}
    }
    return std::nullopt;
}

inline bool zero_at(const hierarchy_accel::Support& orbit,mpz_srcptr ticks){
    const auto prefix=static_cast<unsigned long>(orbit.prefix);
    if(mpz_cmp_ui(ticks,prefix)<0)return orbit.zero[mpz_get_ui(ticks)];
    const auto period=static_cast<unsigned long>(orbit.zero.size()-orbit.prefix);
    return orbit.zero[prefix+(mpz_fdiv_ui(ticks,period)+period-prefix%period)%period];
}

// A D0 controller preserves support, residue and saturation in parallel.
// Saturation is used only for the finite transient of the child orbit.
inline std::optional<BoundedZero> sample_d0(const Slice& slice,const Vector& input,
                        const hierarchy_accel::Support& orbit,mpz_srcptr horizon){
    if(slice.coordinates.size()>max_coordinates||slice.rows.size()>max_rows)return std::nullopt;
    struct Quotient {
        std::uint64_t mask=0;
        std::array<unsigned,64> residue{},cap{};
        bool operator==(const Quotient& other)const{
            return mask==other.mask&&residue==other.residue&&cap==other.cap;
        }
    };
    const auto modulus=static_cast<unsigned>(orbit.zero.size()-orbit.prefix);
    const auto prefix=static_cast<unsigned>(orbit.prefix);
    const auto entry=gather(slice,input);
    auto mask=support(entry);
    Quotient current;
    current.mask=mask;
    for(std::size_t v=0;v<entry.size();++v){
        current.residue[v]=static_cast<unsigned>(mpz_fdiv_ui(entry[v].v,modulus));
        current.cap[v]=mpz_cmp_ui(entry[v].v,prefix)>=0?prefix:static_cast<unsigned>(mpz_get_ui(entry[v].v));
    }
    auto checkpoint=current;
    const auto code=unary_rows(slice);
    unsigned long power=1,distance=0;
    const auto budget=std::min<unsigned long>(4096,65536/static_cast<unsigned long>(std::max<std::size_t>(1,code.size())));
    for(unsigned long at=1;at<=budget&&mpz_cmp_ui(horizon,at)>=0;++at){
        for(const auto& row:code)if((mask&row.required)==row.required){
            mask=(mask^row.source)|row.targets;
            const auto remainder=current.residue[row.from],cap=current.cap[row.from];
            current.residue[row.from]=current.cap[row.from]=0;
            for(unsigned i=0;i<row.count;++i){
                const auto v=row.to[i];
                current.residue[v]=(current.residue[v]+remainder)%modulus;
                current.cap[v]=std::min(prefix,current.cap[v]+cap);
            }
        }
        current.mask=mask;
        const auto cap=current.cap[slice.observed];
        const auto residue=current.residue[slice.observed];
        const auto index=cap<prefix?cap:prefix+(residue+modulus-prefix%modulus)%modulus;
        if(orbit.zero[index])return BoundedZero{BoundedStatus::found,Z(at)};
        ++distance;
        if(current==checkpoint)return BoundedZero{BoundedStatus::never,hierarchy_accel::number(horizon)};
        if(distance==power){checkpoint=current;power*=2;distance=0;}
        if(mpz_cmp_ui(horizon,at)==0)return BoundedZero{BoundedStatus::up_to,Z(at)};
    }
    return std::nullopt;
}

template<class Step>
std::optional<BoundedZero> sample_numeric(const Slice& slice,const Vector& input,
                const hierarchy_accel::Support& orbit,mpz_srcptr horizon,Step&& step){
    if(slice.coordinates.size()>24||slice.rows.size()>64)return std::nullopt;
    auto state=gather(slice,input);
    if(!small(state))return std::nullopt;
    std::vector<unsigned char> reads(state.size());
    for(const auto& row:slice.rows){
        for(unsigned i=0;i<row.size[1];++i)reads[row.variable[1][i]]|=1;
        for(unsigned i=0;i<row.size[0];++i)reads[row.variable[0][i]]|=2;
    }
    auto checkpoint=state;
    Vector paid{state[slice.observed]};
    unsigned long power=1,period=0;
    for(unsigned long at=1;at<=128&&mpz_cmp_ui(horizon,at)>=0;++at){
        for(const auto& row:slice.rows)step(row,state);
        if(!small(state))return std::nullopt;
        paid.push_back(state[slice.observed]);
        if(zero_at(orbit,paid.back().v))return BoundedZero{BoundedStatus::found,Z(at)};
        ++period;
        bool same=true;
        for(std::size_t i=0;i<state.size()&&same;++i){
            if(reads[i]&2)same=mpz_cmp(checkpoint[i].v,state[i].v)==0;
            else if(reads[i]&1)same=mpz_sgn(checkpoint[i].v)==mpz_sgn(state[i].v);
        }
        if(same){
            Z gain;
            mpz_sub(gain.v,paid.back().v,paid[at-period].v);
            std::optional<Z> best;
            if(mpz_sgn(gain.v))for(unsigned long phase=1;phase<=period;++phase){
                const auto first=at+phase;
                if(mpz_cmp_ui(horizon,first)<0)break;
                Z count;
                mpz_sub_ui(count.v,horizon,first);
                mpz_fdiv_q_ui(count.v,count.v,period);
                hierarchy_accel::Clock clock;
                clock.start=paid[at-period+phase];
                mpz_add(clock.start.v,clock.start.v,gain.v);
                clock.stride=gain;
                clock.cap=clock.start;
                mpz_addmul(clock.cap.v,gain.v,count.v);
                mpz_add_ui(count.v,count.v,1);
                auto hit=hierarchy_accel::sampled_zero(clock,orbit,count.v);
                if(hit){
                    mpz_sub_ui(hit->v,hit->v,1);
                    mpz_mul_ui(hit->v,hit->v,period);
                    mpz_add_ui(hit->v,hit->v,first);
                    if(!best||mpz_cmp(hit->v,best->v)<0)best=std::move(hit);
                }
            }
            if(best)return BoundedZero{BoundedStatus::found,std::move(*best)};
            return BoundedZero{BoundedStatus::up_to,hierarchy_accel::number(horizon)};
        }
        if(period==power){checkpoint=state;power*=2;period=0;}
        if(mpz_cmp_ui(horizon,at)==0)return BoundedZero{BoundedStatus::up_to,Z(at)};
    }
    return std::nullopt;
}

} // namespace d0::hierarchy_clock

#endif
