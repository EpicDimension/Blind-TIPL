#ifndef PID_HIERARCHY_QUOTA_HPP
#define PID_HIERARCHY_QUOTA_HPP

#include "hierarchy_clock_ray.hpp"

namespace d0::hierarchy_clock {

struct QuotaOrbit {
    std::size_t prefix=0;
    std::vector<Vector> ticks;
};

template<class Step>
std::optional<QuotaOrbit> quota_orbit(const std::vector<pid_row>& rows,const Vector& input,
                       const std::vector<std::size_t>& paid,mpz_srcptr horizon,Step&& step){
    if(input.size()>64||rows.size()>256||paid.empty())return std::nullopt;
    std::array<unsigned char,64> role{};
    for(const auto& row:rows){
        for(unsigned i=0;i<row.size[0];++i)role[row.variable[0][i]]|=2;
        for(unsigned i=0;i<row.size[1];++i)role[row.variable[1][i]]|=1;
    }
    auto state=input;
    const auto compact=[&](){
        for(std::size_t v=0;v<state.size();++v)if(!(role[v]&2))
            mpz_set_ui(state[v].v,role[v]&&mpz_sgn(state[v].v)?1ul:0ul);
    };
    compact();
    auto checkpoint=state;
    QuotaOrbit result;
    std::size_t power=1;
    const auto budget=std::min<unsigned long>(256,16384/static_cast<unsigned long>(
                              std::max<std::size_t>(1,rows.size()+input.size())));
    for(unsigned long at=0;at<budget&&mpz_cmp_ui(horizon,at)>0;++at){
        for(std::size_t v=0;v<state.size();++v)
            if((role[v]&2)&&mpz_sizeinbase(state[v].v,2)>1024)return std::nullopt;
        if((at==4||at==16)&&mpz_cmp_ui(horizon,at+64)>=0){
            Z rest;
            mpz_sub_ui(rest.v,horizon,at);
            // A signed affine proof is finite even if its quota repeats.
            if(auto ray=affine_run(rows,state,rest.v,step);ray&&!mpz_cmp(ray->length.v,rest.v)){
                Vector quotas;
                quotas.reserve(paid.size());
                for(auto v:paid)quotas.push_back(std::move(ray->slope[v]));
                result.prefix=result.ticks.size();
                result.ticks.push_back(std::move(quotas));
                return result;
            }
        }
        for(const auto& row:rows)step(row,state);
        Vector quotas;
        quotas.reserve(paid.size());
        for(auto v:paid){quotas.emplace_back();mpz_swap(quotas.back().v,state[v].v);}
        result.ticks.push_back(std::move(quotas));
        compact();
        if(equal(state,checkpoint))return result;
        if(at+1-result.prefix==power){
            checkpoint=state;
            result.prefix=at+1;
            power*=2;
        }
    }
    if(mpz_cmp_ui(horizon,static_cast<unsigned long>(result.ticks.size())))return std::nullopt;
    result.prefix=result.ticks.size();
    return result;
}

} // namespace d0::hierarchy_clock

#endif
