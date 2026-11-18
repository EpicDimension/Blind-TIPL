/* One shared power is enough to compare and advance all coordinates at an
   exit from an affine/geometric calendar. Denominators are common and positive. */
struct LateDeclined {};
struct LateTerm { Z constant,growth; };
using LateState=std::vector<LateTerm>;

struct LateScale {
    Z gain,exponent;
    mutable std::optional<Z> power;

    int sign(const LateTerm& term)const{
        const auto a=mpz_sgn(term.constant.v),b=mpz_sgn(term.growth.v);
        if(!b)return a;
        if(!a||a==b)return b;
        const auto bits=mpz_sizeinbase(term.constant.v,2);
        const auto growth=mpz_sizeinbase(term.growth.v,2)-1;
        const auto gain_bits=mpz_sizeinbase(gain.v,2)-1;
        if(growth>=bits)return b;
        Z threshold;
        set_size(threshold,1+(bits-growth-1)/gain_bits);
        if(mpz_cmp(exponent.v,threshold.v)>=0)return b;
        // Only ambiguous comparisons construct the power. Here its size is
        // bounded by twice the width of the existing constant.
        if(!power)power=geometric_power_exact(gain,exponent,0);
        auto value=term.constant;
        mpz_addmul(value.v,term.growth.v,power->v);
        return mpz_sgn(value.v);
    }
};

struct LateBoundary {
    LateScale scale;
    LateState values;
};

LateTerm late_difference(const LateTerm& left,const LateTerm& right){
    LateTerm term;
    mpz_sub(term.constant.v,left.constant.v,right.constant.v);
    mpz_sub(term.growth.v,left.growth.v,right.growth.v);
    return term;
}

template<class Form> LateTerm late_project(const Form& form,const LateState& values){
    LateTerm term;
    for(std::size_t i=0;i<values.size();++i)if(nonzero(form[i])){
        if(nonzero(values[i].constant))mpz_addmul(term.constant.v,form[i].v,values[i].constant.v);
        if(nonzero(values[i].growth))mpz_addmul(term.growth.v,form[i].v,values[i].growth.v);
    }
    return term;
}

std::optional<LateBoundary> late_boundary(const LinearCooked& plan,const LinearCycle& cycle,
                                          const Vector& origin,const std::vector<std::size_t>* names,
                                          const Z& count){
    LateBoundary out;
    auto& exponent=out.scale.exponent;
    mpz_sub_ui(exponent.v,count.v,1);
    const auto residue=mpz_fdiv_q_ui(exponent.v,exponent.v,cycle.period);
    if(mpz_cmp_ui(exponent.v,256)<0)return std::nullopt;
    const auto width=plan.names.size(),last=(cycle.policies.size()-1)*width;
    out.values.reserve(width);
    const Z* gain=cycle.kind==6?&cycle.factors.front():nullptr;
    for(std::size_t v=0;v<width;++v){
        const auto& line=plan.readers[cycle.stops[last+v]+residue];
        LateTerm term;
        term.constant=linear_dot(plan.forms[line.base],origin,names);
        if(cycle.kind==6){
            if(line.drift!=no_form){
                const auto drift=linear_dot(plan.forms[line.drift],origin,names);
                mpz_addmul(term.constant.v,drift.v,exponent.v);
            }
            if(line.extra!=no_form)term.growth=linear_dot(plan.forms[line.extra],origin,names);
        }else if(line.drift!=no_form){
            const auto drift=linear_dot(plan.forms[line.drift],origin,names);
            if(line.extra==no_form)mpz_add(term.constant.v,term.constant.v,drift.v);
            else if(line.extra==affine_form)mpz_addmul(term.constant.v,drift.v,exponent.v);
            else if(nonzero(drift)){
                const auto& factor=cycle.factors[line.extra];
                if(gain&&!equal(*gain,factor))return std::nullopt;
                gain=&factor;
                term.growth=drift;
            }
        }
        out.values.push_back(std::move(term));
    }
    out.scale.gain=gain?*gain:Z(2);
    if(cycle.kind==4&&gain){
        Z divisor;
        mpz_sub_ui(divisor.v,gain->v,1);
        for(auto& term:out.values){
            mpz_mul(term.constant.v,term.constant.v,divisor.v);
            mpz_sub(term.constant.v,term.constant.v,term.growth.v);
        }
    }
    return out;
}

void late_transfer(LateState& values,const pid_row& row,std::size_t source){
    const auto& amount=values[source];
    if(!nonzero(amount.constant)&&!nonzero(amount.growth))return;
    if(row.size[0]==2){
        auto& other=values[row.variable[0][source==row.variable[0][0]?1:0]];
        mpz_sub(other.constant.v,other.constant.v,amount.constant.v);
        mpz_sub(other.growth.v,other.growth.v,amount.growth.v);
    }
    for(unsigned i=0;i<row.size[2];++i){
        auto& target=values[row.variable[2][i]];
        mpz_add(target.constant.v,target.constant.v,amount.constant.v);
        mpz_add(target.growth.v,target.growth.v,amount.growth.v);
    }
    mpz_set_ui(values[source].constant.v,0);
    mpz_set_ui(values[source].growth.v,0);
}

void late_pass(const std::vector<pid_row>& rows,const LateScale& scale,LateState& values,
               Dense* transform=nullptr,std::vector<Predicate>* predicates=nullptr){
    for(const auto& row:rows){
        bool enabled=true;
        for(unsigned i=0;i<row.size[1];++i){
            const auto guard=row.variable[1][i];
            enabled=scale.sign(values[guard])>0;
            if(predicates)predicates->push_back({(*transform)[guard],enabled});
            if(!enabled)break;
        }
        if(!enabled)continue;
        auto source=row.variable[0][0];
        if(row.size[0]==2){
            const auto other=row.variable[0][1];
            const bool larger=scale.sign(late_difference(values[source],values[other]))>0;
            if(predicates)predicates->push_back({subtract((*transform)[source],(*transform)[other]),larger});
            if(larger)source=other;
        }
        late_transfer(values,row,source);
        if(transform)transfer_form(*transform,row,source);
    }
}

// A proved terminal cycle keeps every original-PC policy forever. Its
// boundary coordinates stay nonnegative, so any unbounded drift is >= 0.
Zero late_terminal(const LinearCooked& plan,const LinearCycle& cycle,
                   const LateBoundary& boundary,std::size_t stop,const Z* horizon){
    const auto phases=static_cast<unsigned long>(cycle.policies.size());
    const auto warm=static_cast<unsigned long>(cycle.warm)*phases;
    const auto& scale=boundary.scale;
    const auto& values=boundary.values;
    auto probe=values;
    for(unsigned long at=1;at<=warm;++at){
        if(horizon&&mpz_cmp_ui(horizon->v,at)<0)return Zero{Status::up_to,*horizon};
        late_pass(plan.projected,scale,probe);
        if(!scale.sign(probe[stop]))return Zero{Status::found,Z(at)};
    }
    std::optional<unsigned long> first;
    for(unsigned long phase=0;phase<phases;++phase){
        const auto id=cycle.stops[phase*values.size()+stop];
        for(unsigned long r=0;r<cycle.period;++r){
            auto at=warm+r*phases+phase+1;
            if(first&&at>=*first)break;
            const auto& line=plan.readers[id+r];
            auto base=late_project(plan.forms[line.base],values);
            if(!scale.sign(base)){first=at;continue;}
            if(line.extra!=no_form||line.drift==no_form)continue;
            const auto drift=late_project(plan.forms[line.drift],values);
            mpz_add(base.constant.v,base.constant.v,drift.constant.v);
            mpz_add(base.growth.v,base.growth.v,drift.growth.v);
            at+=cycle.period*phases;
            if((!first||at<*first)&&!scale.sign(base))first=at;
        }
    }
    if(!first)return Zero{Status::never,Z(warm)};
    if(horizon&&mpz_cmp_ui(horizon->v,*first)<0)return Zero{Status::up_to,*horizon};
    return Zero{Status::found,Z(*first)};
}

std::optional<Zero> late_repeating(const std::vector<pid_row>& rows,const LateBoundary& boundary,
                                   std::size_t stop,unsigned phases,std::size_t& work){
    const auto width=boundary.values.size();
    auto values=boundary.values;
    auto matrix=identity(width);
    std::vector<Predicate> predicates;
    Dense observed;
    observed.reserve(phases);
    for(unsigned phase=0;phase<phases;++phase){
        late_pass(rows,boundary.scale,values,&matrix,&predicates);
        if(std::any_of(matrix.begin(),matrix.end(),[](const auto& row){return !bounded_bits(row,256);}))
            return std::nullopt;
        observed.push_back(matrix[stop]);
    }
    const auto magnitude=clock_magnitude(matrix);
    const auto& scale=boundary.scale;
    const auto& entry=boundary.values;
    std::map<Vector,Clock,ControlRowLess> clocks;
    const auto certify=[&](const Vector& form)->const Clock*{
        if(const auto old=clocks.find(form);old!=clocks.end())return &old->second;
        const auto charge=width*width;
        if(charge>work)return nullptr;
        work-=charge;
        auto clock=certify_clock(matrix,form,256,&magnitude);
        return clock?&clocks.emplace(form,std::move(*clock)).first->second:nullptr;
    };
    const auto replay=[&](Vector form,std::size_t warm,const auto& inspect){
        for(std::size_t i=0;i<warm;++i){
            if(!inspect(i,scale.sign(late_project(form,entry))))return false;
            form=rowmul(form,matrix);
        }
        return true;
    };
    for(const auto& predicate:predicates){
        if(is_zero(predicate.form))continue;
        const auto clock=certify(predicate.form);
        if(!clock)return std::nullopt;
        if(!replay(predicate.form,clock->warm,[&](std::size_t,int sign){return (sign>0)==predicate.positive;}))
            return std::nullopt;
        for(std::size_t r=0;r<clock->period;++r){
            auto base=late_project(clock->bases[r],entry);
            if((scale.sign(base)>0)!=predicate.positive)return std::nullopt;
            const auto drift=late_project(clock->drifts[r],entry);
            if(!nonzero(clock->factor)){
                mpz_add(base.constant.v,base.constant.v,drift.constant.v);
                mpz_add(base.growth.v,base.growth.v,drift.growth.v);
                if((scale.sign(base)>0)!=predicate.positive)return std::nullopt;
            }else if(predicate.positive?scale.sign(drift)<0:scale.sign(drift)>0)return std::nullopt;
        }
    }
    std::optional<unsigned long> first;
    for(unsigned phase=0;phase<phases;++phase){
        const auto record=[&](std::size_t round,int sign){
            if(!sign){
                const auto date=static_cast<unsigned long>(phases*round+phase+1);
                if(!first||date<*first)first=date;
            }
            return true;
        };
        const auto& form=observed[phase];
        if(is_zero(form)){record(0,0);continue;}
        const auto clock=certify(form);
        if(!clock)return std::nullopt;
        replay(form,clock->warm,record);
        for(std::size_t r=0;r<clock->period;++r){
            auto base=late_project(clock->bases[r],entry);
            const auto round=clock->warm+r;
            if(!scale.sign(base)){record(round,0);continue;}
            const auto drift=late_project(clock->drifts[r],entry);
            if(!nonzero(clock->factor)){
                mpz_add(base.constant.v,base.constant.v,drift.constant.v);
                mpz_add(base.growth.v,base.growth.v,drift.growth.v);
                record(round+clock->period,scale.sign(base));
            }else if(scale.sign(drift)<0)return std::nullopt;
        }
    }
    return first?Zero{Status::found,Z(*first)}:Zero{Status::never,Z()};
}

std::size_t late_policy(const LinearCooked& plan,const LateBoundary& boundary){
    auto link=plan.root;
    const auto& state=boundary.values;
    const auto& scale=boundary.scale;
    while(link>0){
        const auto& node=plan.nodes[static_cast<std::size_t>(link-1)];
        bool branch=false;
        if(node.kind==1){
            auto mask=node.value;
            for(std::size_t j=0;mask&&!branch;++j,mask>>=1)branch=(mask&1)&&scale.sign(state[j])>0;
        }else if(node.kind==2)
            branch=scale.sign(late_difference(state[static_cast<std::uint32_t>(node.value)],
                                               state[static_cast<std::size_t>(node.value>>32)]))>0;
        else if(node.kind==0)
            branch=scale.sign(late_project(plan.forms[static_cast<std::size_t>(node.value)],state))>0;
        link=node.child[branch];
    }
    if(link>=-1)throw std::logic_error("symbolic exit entered an infeasible policy");
    return static_cast<std::size_t>(-link-2);
}

std::optional<Zero> late_finish(const LinearCooked& plan,LateBoundary boundary,std::size_t stop,
                                const Z* horizon,std::size_t previous,std::size_t older){
    auto& values=boundary.values;
    const auto& scale=boundary.scale;
    std::size_t work=1<<17;
    LateState checkpoint;
    std::size_t power=1,age=0;
    const auto limit=plan.late_universal?plan.late_nodes+plan.depth:256;
    for(unsigned long at=0;at<=limit;++at){
        if(!scale.sign(values[stop]))return Zero{Status::found,Z(at)};
        if(horizon&&mpz_cmp_ui(horizon->v,at)<=0)return Zero{Status::up_to,*horizon};
        if(plan.late_universal){
            const auto current=late_policy(plan,boundary);
            const auto base=static_cast<LinearKey>(plan.policies);
            auto key=plan.depth==1?current:previous==linear_missing?linear_no_key:previous*base+current;
            if(plan.depth==3)key=older==linear_missing?linear_no_key:older*base*base+key;
            const auto anchor=std::lower_bound(plan.anchors.begin(),plan.anchors.end(),std::make_pair(key,std::size_t(0)));
            if(anchor!=plan.anchors.end()&&anchor->first==key){
                const auto& cycle=plan.cycles[anchor->second];
                if(cycle.terminal&&(cycle.kind==1||cycle.kind==3||cycle.kind==4)){
                    Z left;
                    if(horizon)mpz_sub_ui(left.v,horizon->v,at);
                    auto result=late_terminal(plan,cycle,boundary,stop,horizon?&left:nullptr);
                    mpz_add_ui(result.steps.v,result.steps.v,at);
                    return result;
                }
            }
            older=previous;
            previous=current;
        }else{
            if(!checkpoint.empty()&&std::equal(checkpoint.begin(),checkpoint.end(),values.begin(),
                [](const auto& x,const auto& y){return equal(x.constant,y.constant)&&equal(x.growth,y.growth);}))
                return Zero{Status::never,Z(at)};
            if(!at||age==power){
                checkpoint=values;
                if(at)power*=2;
                age=0;
            }
            if(work&&(at<=4||(at&(at-1))==0)){
                for(unsigned phases=1;phases<=4;++phases)if(auto result=late_repeating(plan.projected,boundary,stop,phases,work)){
                    mpz_add_ui(result->steps.v,result->steps.v,at);
                    if(result->status==Status::found&&horizon&&mpz_cmp(result->steps.v,horizon->v)>0)
                        return Zero{Status::up_to,*horizon};
                    return result;
                }
            }
            ++age;
        }
        if(at<limit)late_pass(plan.projected,scale,values);
    }
    return std::nullopt;
}
