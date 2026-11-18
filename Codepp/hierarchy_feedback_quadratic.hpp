#ifndef PID_HIERARCHY_FEEDBACK_QUADRATIC_HPP
#define PID_HIERARCHY_FEEDBACK_QUADRATIC_HPP

#include "hierarchy_feedback_polynomial.hpp"
#include "hierarchy_feedback_ray.hpp"

namespace d0::hierarchy_feedback {

using Curve=std::array<Z,3>;

inline Curve difference(const Curve& left,const Curve& right){
    auto result=left;
    for(unsigned i=0;i<3;++i)mpz_sub(result[i].v,result[i].v,right[i].v);
    return result;
}

inline bool curve_fence(mpz_ptr last,const Curve& curve){
    return quadratic_fence(last,curve[0].v,curve[1].v,curve[2].v);
}

inline bool curve_less(const Curve& left,const Curve& right){
    for(unsigned i=0;i<3;++i){
        const auto order=mpz_cmp(left[i].v,right[i].v);
        if(order)return order<0;
    }
    return false;
}

template<class Events,class Step>
struct QuadraticReplay {
    const Events& events;
    const std::vector<std::size_t>& next;
    Step& step;
    std::vector<Curve> state;
    Z last;
    int work=2048;

    template<class Fence>
    static bool row(const pid_row& instruction,std::vector<Curve>& values,Vector* inner,Fence&& check){
        const Z zero;
        for(unsigned i=0;i<instruction.size[1];++i){
            const auto g=instruction.variable[1][i];
            const auto& drift=inner?(*inner)[g]:zero;
            auto condition=values[g];
            if(!mpz_sgn(condition[0].v)){
                if(!check(condition,drift))return false;
                for(auto& coefficient:condition)mpz_neg(coefficient.v,coefficient.v);
                Z opposite;
                mpz_neg(opposite.v,drift.v);
                return check(condition,opposite);
            }
            mpz_sub_ui(condition[0].v,condition[0].v,1);
            if(!check(condition,drift))return false;
        }
        auto source=instruction.variable[0][0];
        if(instruction.size[0]==2){
            auto other=instruction.variable[0][1];
            int order=mpz_cmp(values[other][0].v,values[source][0].v);
            if(!order&&inner)order=mpz_cmp((*inner)[other].v,(*inner)[source].v);
            if(order<0||(!order&&curve_less(values[other],values[source])))std::swap(source,other);
            Z drift;
            if(inner)mpz_sub(drift.v,(*inner)[other].v,(*inner)[source].v);
            if(!check(difference(values[other],values[source]),drift))return false;
        }
        const auto amount=values[source];
        Z drift;
        if(inner)drift=(*inner)[source];
        for(unsigned i=0;i<instruction.size[0];++i){
            const auto v=instruction.variable[0][i];
            for(unsigned j=0;j<3;++j)mpz_sub(values[v][j].v,values[v][j].v,amount[j].v);
            if(inner)mpz_sub((*inner)[v].v,(*inner)[v].v,drift.v);
        }
        for(unsigned i=0;i<instruction.size[2];++i){
            const auto v=instruction.variable[2][i];
            for(unsigned j=0;j<3;++j)mpz_add(values[v][j].v,values[v][j].v,amount[j].v);
            if(inner)mpz_add((*inner)[v].v,(*inner)[v].v,drift.v);
        }
        return true;
    }

    bool positive(const Curve& value){
        if(!mpz_sgn(value[0].v)){
            if(mpz_sgn(value[1].v)||mpz_sgn(value[2].v))mpz_set_ui(last.v,0);
            return false;
        }
        auto condition=value;
        mpz_sub_ui(condition[0].v,condition[0].v,1);
        return curve_fence(last.v,condition);
    }

    std::optional<Curve> translate(std::size_t begin,std::size_t end,const pid_row& header,Curve paid){
        for(auto pc=begin;pc<end;++pc)if(events[pc].kind)return std::nullopt;
        work-=2*static_cast<int>(end-begin);
        if(work<0)return std::nullopt;
        Vector once;
        once.reserve(state.size());
        for(const auto& value:state)once.push_back(value[0]);
        for(auto pc=begin;pc<end;++pc)step(events[pc].row,once);
        auto offsets=state;
        Vector motion=once;
        for(std::size_t v=0;v<state.size();++v)mpz_sub(motion[v].v,motion[v].v,state[v][0].v);
        auto inner=motion;
        auto bound=last;
        if(header.size[1]){
            const auto g=header.variable[1][0];
            if(mpz_sgn(motion[g].v)<0){
                Z drain;
                mpz_neg(drain.v,motion[g].v);
                auto cut=state[g];
                if(std::all_of(cut.begin(),cut.end(),[&](const auto& c){return mpz_divisible_p(c.v,drain.v); })){
                    for(auto& c:cut)mpz_divexact(c.v,c.v,drain.v);
                    if(curve_less(cut,paid))paid.swap(cut);
                    if(!curve_fence(bound.v,difference(cut,paid)))return std::nullopt;
                }
            }
        }
        auto final_tick=paid;
        mpz_sub_ui(final_tick[0].v,final_tick[0].v,1);
        if(!curve_fence(bound.v,final_tick))return std::nullopt;
        const auto check=[&](const Curve& constraint,const Z& drift){
            if(mpz_sgn(drift.v)>=0)return curve_fence(bound.v,constraint);
            auto minimum=constraint;
            for(unsigned i=0;i<3;++i)mpz_addmul(minimum[i].v,final_tick[i].v,drift.v);
            return curve_fence(bound.v,minimum);
        };
        if(header.size[1]){
            const auto g=header.variable[1][0];
            auto condition=state[g];
            mpz_sub_ui(condition[0].v,condition[0].v,1);
            if(!check(condition,motion[g]))return std::nullopt;
        }
        for(auto pc=begin;pc<end;++pc)if(!row(events[pc].row,offsets,&inner,check))return std::nullopt;
        if(!hierarchy_clock::equal(inner,motion))return std::nullopt;
        for(std::size_t v=0;v<state.size();++v)
            if(mpz_cmp(offsets[v][0].v,once[v].v)||mpz_cmp(offsets[v][1].v,state[v][1].v)||
               mpz_cmp(offsets[v][2].v,state[v][2].v))return std::nullopt;
        last=std::move(bound);
        for(std::size_t v=0;v<state.size();++v)if(mpz_sgn(motion[v].v))
            for(unsigned i=0;i<3;++i)mpz_addmul(state[v][i].v,paid[i].v,motion[v].v);
        return paid;
    }

    bool call(std::size_t pc,unsigned depth){
        const auto& header=events[pc].row;
        const auto timer=header.variable[0][0];
        const auto begin=pc+1,end=next[pc]-1;
        auto remaining=state[timer];
        Curve paid;
        if(!positive(remaining)||(header.size[1]&&!positive(state[header.variable[1][0]])))return true;
        if(auto translated=translate(begin,end,header,remaining))paid=std::move(*translated);
        else{
            unsigned long count=0;
            do{
                if(count==16||!run(begin,end,depth+1))return false;
                ++count;
                mpz_sub_ui(remaining[0].v,remaining[0].v,1);
            }while(positive(remaining)&&(!header.size[1]||positive(state[header.variable[1][0]])));
            mpz_set_ui(paid[0].v,count);
        }
        for(unsigned i=0;i<3;++i){
            mpz_sub(state[timer][i].v,state[timer][i].v,paid[i].v);
            if(header.size[2]){
                auto& counter=state[header.variable[2][0]][i];
                mpz_add(counter.v,counter.v,paid[i].v);
            }
        }
        return true;
    }

    bool run(std::size_t begin,std::size_t end,unsigned depth=0){
        if(depth>8)return false;
        for(auto pc=begin;pc<end;){
            if(--work<0)return false;
            if(events[pc].kind){
                if(!call(pc,depth))return false;
                pc=next[pc];
            }else{
                const auto check=[&](const Curve& constraint,const Z&){return curve_fence(last.v,constraint);};
                if(!row(events[pc].row,state,nullptr,check))return false;
                ++pc;
            }
        }
        return true;
    }
};

template<class Events,class Step>
std::optional<RayResult> quadratic(const Events& events,const std::vector<std::size_t>& next,
        const Vector& input,mpz_srcptr horizon,std::size_t stop,bool dates,Step&& step){
    using Exact=Replay<Events,std::remove_reference_t<Step>>;
    const Vector zeroes(input.size());
    Exact first{events,next,step,input,zeroes,Z()};
    if(!first.run(0,events.size()))return std::nullopt;
    if(stop<input.size()&&!mpz_sgn(first.values[stop].v))return std::nullopt;
    Exact second{events,next,step,first.values,zeroes,Z()};
    if(!second.run(0,events.size()))return std::nullopt;
    std::vector<Curve> path(input.size());
    bool curved=false;
    for(std::size_t v=0;v<input.size();++v){
        auto& x=path[v];
        x[0]=input[v];
        mpz_sub(x[1].v,first.values[v].v,x[0].v);
        mpz_sub(x[2].v,second.values[v].v,first.values[v].v);
        mpz_sub(x[2].v,x[2].v,x[1].v);
        curved|=mpz_sgn(x[2].v)!=0;
    }
    if(!curved)return std::nullopt;
    QuadraticReplay<Events,std::remove_reference_t<Step>> proof{events,next,step,path,hierarchy_accel::number(horizon)};
    mpz_sub_ui(proof.last.v,proof.last.v,1);
    if(!proof.run(0,events.size())||mpz_cmp_ui(proof.last.v,7)<0)return std::nullopt;
    Z shifted;
    for(std::size_t v=0;v<input.size();++v){
        const auto& before=path[v];
        const auto& after=proof.state[v];
        mpz_add(shifted.v,before[1].v,before[2].v);
        if(mpz_cmp(after[0].v,first.values[v].v)||mpz_cmp(after[1].v,shifted.v)||
           mpz_cmp(after[2].v,before[2].v))return std::nullopt;
    }
    ExactEvaluation result;
    mpz_add_ui(result.steps.v,proof.last.v,1);
    if(stop<input.size()){
        const auto& x=path[stop];
        if(auto hit=quadratic_zero(x[0].v,x[1].v,x[2].v,result.steps.v)){
            result.steps=result.first_zero=std::move(*hit);
            result.terminated=result.has_first_zero=true;
        }
    }
    const bool complete=result.terminated||!mpz_cmp(result.steps.v,horizon);
    if(!dates||!complete){
        result.values.resize(input.size());
        for(std::size_t v=0;v<input.size();++v){
            const auto& x=path[v];
            quadratic_at(result.values[v].v,x[0].v,x[1].v,x[2].v,result.steps.v);
        }
    }
    return RayResult{std::move(result),complete};
}

} // namespace d0::hierarchy_feedback

#endif
