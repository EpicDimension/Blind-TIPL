/* Exact linear-reader cycles. Included inside the generic runtime namespace. */
#include "l0_algebraic_detail.hpp"
struct LinearRead {
    std::uint32_t base,drift,extra;
};
constexpr auto no_form=std::numeric_limits<std::uint32_t>::max();
constexpr auto affine_form=no_form-1;
constexpr auto geometric_form=no_form-2;
struct LinearCycle {
    std::size_t warm=0;
    unsigned long period=1;
    std::vector<std::size_t> policies;
    std::vector<std::pair<std::size_t,unsigned>> predicates;
    std::vector<std::size_t> stops;
    std::vector<Z> factors;
    Algebraic algebra;
    std::shared_ptr<const l0_dominant::OrderFive> dominant;
    bool terminal=false;
    bool late_exit=false;
    unsigned kind=1;
};
struct LinearNode {
    std::ptrdiff_t child[2];
    std::uint64_t value;
    unsigned kind; // dense, positive mask, comparison, constant false
};
using LinearKey=std::uint64_t;
constexpr auto linear_no_key=std::numeric_limits<LinearKey>::max();
struct LinearCooked {
    unsigned depth=1,stage=0,kind=1;
    std::size_t policies=0,retained_bytes=0,prefix=0;
    std::size_t late_nodes=0;
    bool late_universal=false;
    std::vector<std::size_t> names,local;
    std::vector<pid_row> projected;
    std::vector<LinearNode> nodes;
    std::ptrdiff_t root=0;
    std::vector<SharedForm> forms;
    std::vector<LinearRead> readers;
    std::vector<LinearCycle> cycles;
    std::vector<std::vector<unsigned char>> decisions;
    std::vector<std::pair<LinearKey,std::size_t>> anchors;
};
constexpr auto linear_missing=std::numeric_limits<std::size_t>::max();

std::shared_ptr<LinearCooked> cook_linear(std::size_t width,const std::vector<pid_row>&original,
                                         ControlReport report,
                                         const std::vector<std::pair<std::size_t,std::size_t>>&histories,
                                         unsigned kind=1){
    if(!report.all_clocks())return {};
    bool quadratic=false,geometric=false;
    for(const auto&cycle:report.recipes){
        quadratic|=cycle.quadratic;
        for(const auto&clock:cycle.clocks)if(mpz_cmp_ui(clock.factor.v,1)>0){
            if(!report.stage&&(kind!=3||!cycle.terminal))return {};
            geometric=true;
        }
    }
    if(!report.stage&&((kind==1&&quadratic)||(kind==2&&!quadratic)||(kind==3&&!geometric)))return {};
    auto plan=std::make_shared<LinearCooked>();
    plan->depth=histories.empty()?report.depth:2;
    plan->stage=report.stage;plan->kind=report.stage?report.kind:kind;plan->prefix=report.prefix;
    plan->names=std::move(report.names);plan->policies=report.regions.size();
    // Four base-n digits and the missing-key sentinel must fit on 32-bit hosts too.
    if(plan->depth==4&&plan->policies>std::numeric_limits<std::uint16_t>::max())return {};
    plan->local.assign(width,linear_missing);
    const auto n=plan->names.size();
    for(std::size_t i=0;i<n;++i)plan->local[plan->names[i]]=i;
    plan->projected.reserve(original.size());
    for(const auto&row:original){
        pid_row projected{};
        for(unsigned role=0;role<3;++role)for(unsigned j=0;j<row.size[role];++j){
            const auto local=plan->local[row.variable[role][j]];
            if(local!=linear_missing)projected.variable[role][projected.size[role]++]=static_cast<unsigned long>(local);
        }
        plan->projected.push_back(projected);
    }
    std::unordered_map<std::string,std::uint32_t> form_ids;
    const auto intern=[&](const Vector&row){
        const auto id=static_cast<std::uint32_t>(plan->forms.size());
        const auto entry=form_ids.emplace(wire_form(row),id);
        if(entry.second)plan->forms.emplace_back(row);
        return entry.first->second;
    };
    if(plan->stage==1||plan->stage==3)plan->decisions.reserve(report.regions.size());
    plan->cycles.reserve(report.recipes.size());
    plan->anchors.reserve(report.recipes.size());
    std::vector<BinaryNode> trie;
    for(std::size_t index=0;index<report.regions.size();++index){
        auto&region=report.regions[index];
        std::vector<Predicate> predicates;
        if(report.face){
            for(auto&test:region.face_tests)predicates.push_back({std::move(test.form),test.positive});
        }else{
            auto leaf=compile_region(n,plan->projected,nullptr,&region.decisions);
            if(leaf.matrix.size()!=region.matrix.size())throw std::logic_error("linear control width differs");
            for(std::size_t j=0;j<n;++j)if(!same_vector(leaf.matrix[j],region.matrix[j]))
                throw std::logic_error("linear control operator differs");
            predicates=std::move(leaf.predicates);
        }
        if(plan->stage==1||plan->stage==3||(plan->stage>=4&&plan->kind==3))
            plan->decisions.push_back(std::move(region.decisions));
        auto link=plan->root;
        std::ptrdiff_t parent=-1;
        bool branch=false;
        std::size_t prefix=0;
        while(link>0){
            if(prefix==predicates.size())throw std::logic_error("overlapping linear control leaves");
            const auto&node=trie[static_cast<std::size_t>(link-1)];
            const auto&predicate=predicates[prefix++];
            if(!same_vector(node.form,predicate.form))throw std::logic_error("linear decision partition differs");
            parent=link-1;branch=predicate.positive;link=node.child[branch];
        }
        if(link<0)throw std::logic_error("overlapping linear control leaves");
        auto end=-static_cast<std::ptrdiff_t>(index)-2;
        while(predicates.size()>prefix){
            auto&predicate=predicates.back();
            BinaryNode node;
            node.form=std::move(predicate.form);
            node.child[predicate.positive]=end;
            trie.push_back(std::move(node));
            end=static_cast<std::ptrdiff_t>(trie.size());
            predicates.pop_back();
        }
        if(parent<0)plan->root=end;else trie[static_cast<std::size_t>(parent)].child[branch]=end;
    }
    plan->nodes.reserve(trie.size());
    for(const auto&node:trie){
        LinearNode selector{{node.child[0],node.child[1]},0,0};
        auto pos=linear_missing,neg=linear_missing;
        std::size_t terms=0;
        std::uint64_t mask=0;
        bool negative=false;
        for(std::size_t j=0;j<n;++j){
            const auto sign=mpz_sgn(node.form[j].v);
            if(!sign)continue;
            ++terms;
            if(sign<0){negative=true;if(mpz_cmp_si(node.form[j].v,-1)==0)neg=j;}
            else{if(j<64)mask|=UINT64_C(1)<<j;if(mpz_cmp_ui(node.form[j].v,1)==0)pos=j;}
        }
        if(!negative&&n<=64){selector.kind=1;selector.value=mask;}
        else if(terms==2&&pos!=linear_missing&&neg!=linear_missing){
            selector.kind=2;selector.value=(static_cast<std::uint64_t>(neg)<<32)|pos;
        }else if(std::all_of(node.form.begin(),node.form.end(),[](const Z&z){return mpz_sgn(z.v)<=0;}))selector.kind=3;
        else selector.value=intern(node.form);
        plan->nodes.push_back(selector);
    }
    // Reader offsets belong to the cooked plan. Each cycle retains its own factors.
    std::unordered_multimap<std::size_t,std::pair<std::size_t,std::size_t>> reader_ids;
    std::vector<LinearRead> block;
    for(std::size_t cycle_id=0;cycle_id<report.recipes.size();++cycle_id){
        const auto&recipe=report.recipes[cycle_id];
        LinearCycle cycle;
        cycle.warm=recipe.warm;cycle.period=static_cast<unsigned long>(recipe.period);
        cycle.policies=recipe.nodes;
        cycle.terminal=recipe.terminal;
        cycle.late_exit=recipe.late_exit;
        if(recipe.dominant){
            cycle.kind=7;cycle.dominant=recipe.dominant;
        }else if(recipe.affine_geometric){
            cycle.kind=6;
            cycle.factors.push_back(recipe.clocks.front().factor);
        }else if(recipe.algebra_a){
            cycle.kind=5;cycle.algebra=algebraic_parameters(recipe.algebra_a,recipe.algebra_b);
        }else if(recipe.quadratic)cycle.kind=2;
        else if(std::any_of(recipe.clocks.begin(),recipe.clocks.end(),[](const auto&c){return mpz_cmp_ui(c.factor.v,1)>0;}))
            cycle.kind=!recipe.terminal||plan->stage==1||plan->stage>=3?4:3;
        const auto form_less=[](const Vector*a,const Vector*b){return ControlRowLess()(*a,*b);};
        std::map<const Vector*,std::size_t,decltype(form_less)> raw(form_less);
        for(std::size_t i=0;i<recipe.forms.size();++i)raw.emplace(&recipe.forms[i],i);
        std::vector<std::size_t> refs(recipe.forms.size(),linear_missing);
        const auto reader=[&](const Vector&form){
            const auto id=raw.at(&form);
            if(refs[id]==linear_missing){
                block.clear();
                if(cycle.kind==7){
                    block.push_back({intern(form),no_form,no_form});
                }else{
                    const auto&clock=recipe.clocks[id];
                    auto extra=mpz_sgn(clock.factor.v)?affine_form:no_form;
                    if(cycle.kind!=6&&mpz_cmp_ui(clock.factor.v,1)>0){
                        if(cycle.kind==4){
                            const auto factor=std::find_if(cycle.factors.begin(),cycle.factors.end(),
                                [&](const auto&x){return equal(x,clock.factor);});
                            extra=static_cast<std::uint32_t>(factor-cycle.factors.begin());
                            if(factor==cycle.factors.end())cycle.factors.push_back(clock.factor);
                        }else extra=geometric_form;
                    }
                    for(std::size_t r=0;r<recipe.period;++r){
                        if(cycle.kind==5)extra=intern(clock.seconds[r]);
                        else if(cycle.kind==6)extra=is_zero(clock.seconds[r])?no_form:intern(clock.seconds[r]);
                        else if(cycle.kind==2)extra=is_zero(clock.seconds[r])?affine_form:intern(clock.seconds[r]);
                        block.push_back({intern(clock.bases[r]),extra==geometric_form||(cycle.kind!=5&&is_zero(clock.drifts[r]))?
                            no_form:intern(clock.drifts[r]),extra});
                    }
                }
                std::size_t hash=block.size();
                const auto mix=[&](std::uint32_t v){hash^=v+0x9e3779b9u+(hash<<6)+(hash>>2);};
                for(const auto&read:block){mix(read.base);mix(read.drift);mix(read.extra);}
                const auto range=reader_ids.equal_range(hash);
                for(auto candidate=range.first;candidate!=range.second;++candidate){
                    const auto [offset,size]=candidate->second;
                    if(size==block.size()&&std::equal(block.begin(),block.end(),plan->readers.begin()+offset,
                        [](const auto&a,const auto&b){return a.base==b.base&&a.drift==b.drift&&a.extra==b.extra;})){
                        refs[id]=offset;break;
                    }
                }
                if(refs[id]==linear_missing){
                    refs[id]=plan->readers.size();
                    reader_ids.emplace(hash,std::make_pair(refs[id],block.size()));
                    plan->readers.insert(plan->readers.end(),block.begin(),block.end());
                }
            }
            return refs[id];
        };
        if(cycle.kind!=3&&!(cycle.kind>=4&&cycle.terminal)){
            cycle.predicates.reserve(recipe.predicates.size());
            for(const auto&predicate:recipe.predicates)
                cycle.predicates.emplace_back(reader(predicate.form),predicate.relation);
        }
        auto prefix=identity(n);
        cycle.stops.reserve(recipe.nodes.size()*n);
        for(auto id:recipe.nodes){
            Dense next;
            next.reserve(n);
            for(const auto&row:report.regions[id].matrix)next.push_back(rowmul(row,prefix));
            for(const auto&row:next)cycle.stops.push_back(reader(row));
            prefix=std::move(next);
        }
        LinearKey anchor=recipe.nodes.front();
        if(plan->depth>=2&&!report.histories.empty()){
            const auto&history=report.histories[report.cycles[cycle_id].front()];
            anchor=0;
            for(unsigned i=0;i<plan->depth;++i)anchor=anchor*plan->policies+history[i];
        }else if(plan->depth==2){
            const auto history=histories[report.cycles[cycle_id].front()];
            anchor=static_cast<LinearKey>(history.first)*plan->policies+history.second;
        }
        plan->anchors.emplace_back(anchor,plan->cycles.size());
        plan->cycles.push_back(std::move(cycle));
    }
    std::sort(plan->anchors.begin(),plan->anchors.end());
    reader_ids.clear();
    form_ids.clear();
    plan->forms.shrink_to_fit();
    plan->readers.shrink_to_fit();
    plan->retained_bytes=512+sizeof(pid_row)*plan->projected.capacity()+
        sizeof(std::size_t)*(plan->names.capacity()+plan->local.capacity())+
        sizeof(LinearNode)*plan->nodes.capacity()+sizeof(LinearCycle)*plan->cycles.capacity()+
        sizeof(plan->anchors.front())*plan->anchors.capacity()+sizeof(SharedForm)*plan->forms.capacity();
    for(const auto&form:plan->forms)plan->retained_bytes+=form_cost(form);
    for(const auto&policy:plan->decisions)plan->retained_bytes+=64+policy.capacity();
    for(const auto&cycle:plan->cycles)
        plan->retained_bytes+=sizeof(std::size_t)*(cycle.policies.capacity()+cycle.stops.capacity())+
            sizeof(cycle.predicates.front())*cycle.predicates.capacity()+
            64*cycle.factors.capacity()+(cycle.dominant?sizeof(l0_dominant::OrderFive):0);
    plan->retained_bytes+=sizeof(LinearRead)*plan->readers.capacity();
    return plan;
}

std::shared_ptr<LinearCooked> cook_next(std::size_t width,const std::vector<pid_row>&original,
                                       unsigned stage,unsigned depth,ControlScratch* scratch){
    auto report=classify_next_control(width,original,stage,depth,scratch);
    if(!report.stage)return {};
    return cook_linear(width,original,std::move(report),{});
}

std::shared_ptr<LinearCooked> cook_late(std::size_t width,const std::vector<pid_row>&original,
                                       ControlScratch* scratch){
    auto report=classify_late_control(width,original,scratch);
    if(!report.stage)return {};
    const auto nodes=report.histories.empty()?report.regions.size():report.histories.size();
    const auto universal=report.late_universal;
    auto plan=cook_linear(width,original,std::move(report),{});
    if(plan){plan->late_nodes=nodes;plan->late_universal=universal;}
    return plan;
}

std::shared_ptr<LinearCooked> cook_history_four(std::size_t width,const std::vector<pid_row>& original,
                                               ControlScratch* scratch){
    auto report=classify_history_four(width,original,scratch);
    if(!report.stage)return {};
    return cook_linear(width,original,std::move(report),{});
}

std::shared_ptr<LinearCooked> cook_composed_face(std::size_t width,const std::vector<pid_row>&original,
                                                ControlScratch* scratch){
    auto report=classify_composed_face(width,original,ControlLimits(),scratch);
    if(!report.stage)return {};
    return cook_linear(width,original,std::move(report),{});
}

Z linear_dot(const Vector&form,const Vector&values,const std::vector<std::size_t>*names){
    if(!names)return dot(form,values);
    Z sum;
    for(std::size_t i=0;i<form.size();++i)
        if(nonzero(form[i])&&nonzero(values[(*names)[i]]))mpz_addmul(sum.v,form[i].v,values[(*names)[i]].v);
    return sum;
}

bool linear_event(int sign,unsigned relation){
    return relation==0?sign<0:relation==1?sign<=0:relation==2?sign!=0:sign==0;
}

#include "l0_affine_geometric_detail.hpp"

std::optional<Z> geometric_event(const Z&start,const Z&drift,const Z&factor,unsigned relation){
    if(!nonzero(drift))return std::nullopt;
    if(relation==2)return Z(1);
    Z horizon;set_size(horizon,mpz_sizeinbase(start.v,2)+2);
    if(relation==3)return scalar_zero(start,drift,factor,horizon);
    if(mpz_sgn(drift.v)>=0)return std::nullopt;
    Z target,denominator;
    mpz_neg(denominator.v,drift.v);
    if(relation==1)mpz_cdiv_q(target.v,start.v,denominator.v);
    else{mpz_fdiv_q(target.v,start.v,denominator.v);mpz_add_ui(target.v,target.v,1);}
    return sum_index(factor,target,horizon);
}

/* The discrete event is at a real root or the first integer beyond it.
   sqrt-floor moves either root by less than one integer; check neighbours
   against the exact polynomial so double roots and strict tests stay exact. */
std::optional<Z> quadratic_event(const Z&a,const Z&b,const Z&c,unsigned relation){
    if(relation==2)return Z(nonzero(b)?1ul:2ul);
    Z B,D,root,denom,numer,q,k,value;
    mpz_mul_2exp(B.v,b.v,1);mpz_sub(B.v,B.v,c.v);
    mpz_mul(D.v,B.v,B.v);mpz_mul(value.v,c.v,a.v);
    mpz_mul_ui(value.v,value.v,8);mpz_sub(D.v,D.v,value.v);
    if(mpz_sgn(D.v)<0)return std::nullopt;
    mpz_sqrt(root.v,D.v);mpz_mul_2exp(denom.v,c.v,1);
    std::optional<Z> best;
    for(unsigned sign=0;sign<2;++sign){
        mpz_neg(numer.v,B.v);
        if(sign)mpz_add(numer.v,numer.v,root.v);else mpz_sub(numer.v,numer.v,root.v);
        mpz_fdiv_q(q.v,numer.v,denom.v);mpz_sub_ui(k.v,q.v,1);
        for(unsigned i=0;i<4;++i,mpz_add_ui(k.v,k.v,1)){
            if(mpz_sgn(k.v)<=0||(best&&mpz_cmp(k.v,best->v)>=0))continue;
            mpz_mul(value.v,c.v,k.v);mpz_add(value.v,value.v,B.v);mpz_mul(value.v,value.v,k.v);
            mpz_addmul_ui(value.v,a.v,2);
            if(linear_event(mpz_sgn(value.v),relation))best=k;
        }
    }
    return best;
}

/* Find a first invalid repetition, or a first zero for a STOP reader. */
std::optional<Z> linear_date(const LinearCooked&plan,const LinearCycle&cycle,std::size_t id,
                              unsigned relation,const Vector&values,
                              const std::vector<std::size_t>*names,const Z*limit,bool*absent=nullptr){
    std::optional<Z> earliest;
    bool all_absent=absent!=nullptr;
    for(unsigned long r=0;r<cycle.period;++r){
        const auto&line=plan.readers[id+r];
        Z date(r);
        if(limit&&mpz_cmp(date.v,limit->v)>=0){all_absent=false;break;}
        auto start=linear_dot(plan.forms[line.base],values,names);
        if(cycle.kind==6){
            Z bound;
            if(limit){
                mpz_sub(bound.v,limit->v,date.v);
                mpz_cdiv_q_ui(bound.v,bound.v,cycle.period);
            }
            const auto event=affine_geometric_event(start,
                line.drift==no_form?Z():linear_dot(plan.forms[line.drift],values,names),
                line.extra==no_form?Z():linear_dot(plan.forms[line.extra],values,names),
                cycle.factors.front(),relation,limit?&bound:nullptr);
            if(event){
                mpz_addmul_ui(date.v,event->v,cycle.period);
                if(!earliest||mpz_cmp(date.v,earliest->v)<0)earliest=std::move(date);
                if(!nonzero(*earliest))break;
            }
            continue;
        }
        if(!linear_event(mpz_sgn(start.v),relation)){
            // In a simple sink all future actual STOP values are nonnegative.
            // A geometric drift there cannot decrease, and a nonzero base stays positive.
            if((cycle.kind==3&&line.extra==geometric_form)||
               (cycle.kind==4&&cycle.terminal&&plan.stage>=4&&line.extra<affine_form))continue;
            if(cycle.kind==5){
                std::optional<std::size_t> max;
                if(limit){
                    Z capped;mpz_sub(capped.v,limit->v,date.v);
                    mpz_sub_ui(capped.v,capped.v,1);
                    mpz_fdiv_q_ui(capped.v,capped.v,cycle.period);
                    std::uint64_t bound;
                    if(to_u64(capped,bound)&&bound<=std::numeric_limits<std::size_t>::max())
                        max=static_cast<std::size_t>(bound);
                }
                bool residue_absent=false;
                const auto event=algebraic_event(cycle.algebra,start,
                    linear_dot(plan.forms[line.drift],values,names),
                    linear_dot(plan.forms[line.extra],values,names),relation,max,all_absent?&residue_absent:nullptr);
                all_absent=residue_absent;
                if(!event)continue;
                Z offset;set_size(offset,*event);mpz_addmul_ui(date.v,offset.v,cycle.period);
                if((!limit||mpz_cmp(date.v,limit->v)<0)&&(!earliest||mpz_cmp(date.v,earliest->v)<0))earliest=std::move(date);
                continue;
            }
            const bool has_second=cycle.kind==2&&line.extra<affine_form;
            if(line.drift==no_form&&!has_second)continue;
            auto drift=line.drift==no_form?Z():linear_dot(plan.forms[line.drift],values,names);
            Z offset;
            if(cycle.kind==4&&line.extra<affine_form){
                const auto event=geometric_event(start,drift,cycle.factors[line.extra],relation);
                if(!event)continue;
                mpz_addmul_ui(date.v,event->v,cycle.period);
                if((!limit||mpz_cmp(date.v,limit->v)<0)&&(!earliest||mpz_cmp(date.v,earliest->v)<0))earliest=std::move(date);
                continue;
            }
            if(has_second){
                auto second=linear_dot(plan.forms[line.extra],values,names);
                if(nonzero(second)){
                    auto event=quadratic_event(start,drift,second,relation);
                    if(!event)continue;
                    mpz_addmul_ui(date.v,event->v,cycle.period);
                    if((!limit||mpz_cmp(date.v,limit->v)<0)&&(!earliest||mpz_cmp(date.v,earliest->v)<0))earliest=std::move(date);
                    continue;
                }
            }
            if(!nonzero(drift))continue;
            if(line.extra==no_form){
                mpz_add(start.v,start.v,drift.v);
                if(!linear_event(mpz_sgn(start.v),relation))continue;
                mpz_set_ui(offset.v,1);
            }else if(relation==2)mpz_set_ui(offset.v,1);
            else if(relation==3){
                if(mpz_sgn(start.v)==mpz_sgn(drift.v)||!mpz_divisible_p(start.v,drift.v))continue;
                mpz_divexact(offset.v,start.v,drift.v);
                mpz_neg(offset.v,offset.v);
            }else{
                if(mpz_sgn(drift.v)>=0)continue;
                mpz_neg(drift.v,drift.v);
                if(relation==1)mpz_cdiv_q(offset.v,start.v,drift.v);
                else{mpz_fdiv_q(offset.v,start.v,drift.v);mpz_add_ui(offset.v,offset.v,1);}
            }
            mpz_addmul_ui(date.v,offset.v,cycle.period);
        }else all_absent=false;
        if((!limit||mpz_cmp(date.v,limit->v)<0)&&(!earliest||mpz_cmp(date.v,earliest->v)<0))
            earliest=std::move(date);
        if(earliest&&!nonzero(*earliest))break;
    }
    if(absent)*absent=all_absent;
    return earliest;
}

/* The first stride drains the factor-0 transient. The control then advances
   affinely, and write-only exterior coordinates sum affine increments. */
void linear_advance(Vector&values,const std::vector<pid_row>&rows,const LinearCycle&cycle,
                    const Z&count,bool quadratic,Statistics&stats,unsigned long period=0){
    const auto phases=static_cast<unsigned long>(cycle.policies.size());
    if(!period)period=cycle.period;
    const auto stride=period*phases;
    const auto sample=[&](Vector&v,unsigned long passes){
        for(unsigned long i=0;i<passes;++i)flat_numeric_pass(rows,v,stats);
    };
    if(mpz_cmp_ui(count.v,(quadratic?3:2)*period)<=0){
        sample(values,mpz_get_ui(count.v)*phases);
        return;
    }
    sample(values,stride);
    Z repeats=count;
    mpz_sub_ui(repeats.v,repeats.v,period);
    const auto tail=mpz_fdiv_q_ui(repeats.v,repeats.v,period);
    auto next=values;
    sample(next,stride);
    Vector following;
    Z triangular;
    bool need_triangular=true;
    if(quadratic){
        following=next;sample(following,stride);
    }
    Z diff,second;
    for(std::size_t i=0;i<values.size();++i){
        mpz_sub(diff.v,next[i].v,values[i].v);
        if(quadratic){
            mpz_sub(second.v,following[i].v,next[i].v);
            mpz_sub(second.v,second.v,diff.v);
            if(nonzero(second)){
                if(need_triangular){
                    mpz_sub_ui(triangular.v,repeats.v,1);
                    mpz_mul(triangular.v,triangular.v,repeats.v);
                    mpz_fdiv_q_2exp(triangular.v,triangular.v,1);
                    need_triangular=false;
                }
                mpz_addmul(values[i].v,second.v,triangular.v);
            }
        }
        mpz_addmul(values[i].v,diff.v,repeats.v);
    }
    sample(values,tail*phases);
    Z skipped;
    mpz_mul_ui(skipped.v,repeats.v,stride);
    mpz_sub_ui(skipped.v,skipped.v,(quadratic?2:1)*stride);
    mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,skipped.v);
}

void quadratic_advance(Vector&values,const std::vector<pid_row>&rows,const LinearCycle&cycle,
                       const Z&count,bool exterior,Statistics&stats){
    const auto phases=static_cast<unsigned long>(cycle.policies.size());
    const auto stride=cycle.period*phases;
    const unsigned degree=exterior?3:2;
    const auto sample=[&](Vector&v,unsigned long passes){
        for(unsigned long i=0;i<passes;++i)flat_numeric_pass(rows,v,stats);
    };
    Z blocks;const auto tail=mpz_fdiv_q_ui(blocks.v,count.v,cycle.period);
    if(mpz_cmp_ui(blocks.v,degree)<=0){sample(values,mpz_get_ui(count.v)*phases);return;}
    auto one=values;sample(one,stride);
    auto two=one;sample(two,stride);
    Vector three;
    if(exterior){three=two;sample(three,stride);}
    Z pairs,triples;
    mpz_bin_ui(pairs.v,blocks.v,2);
    if(exterior)mpz_bin_ui(triples.v,blocks.v,3);
    Z a,b,c;
    for(std::size_t i=0;i<values.size();++i){
        mpz_sub(a.v,one[i].v,values[i].v);
        mpz_sub(b.v,two[i].v,one[i].v);mpz_sub(b.v,b.v,a.v);
        if(exterior){
            mpz_sub(c.v,three[i].v,two[i].v);mpz_sub(c.v,c.v,a.v);
            mpz_submul_ui(c.v,b.v,2);mpz_addmul(values[i].v,triples.v,c.v);
        }
        mpz_addmul(values[i].v,pairs.v,b.v);mpz_addmul(values[i].v,blocks.v,a.v);
    }
    sample(values,tail*phases);
    mpz_sub_ui(blocks.v,blocks.v,degree);mpz_addmul_ui(stats.jumped_passes.v,blocks.v,stride);
}

struct LinearMaterialization {};

void require_power_budget(const Z&exponent,std::size_t growth,std::size_t budget){
    if(!budget)return;
    Z maximum;set_size(maximum,budget/growth);
    if(mpz_cmp(exponent.v,maximum.v)>0)throw LinearMaterialization();
}

using DominantSamples=std::array<Vector,5>;

DominantSamples dominant_samples(const LinearCooked& plan,const LinearCycle& cycle,
                                 const Vector& values,const std::vector<std::size_t>* names){
    DominantSamples out;
    const auto width=plan.names.size();
    const auto begin=cycle.stops.size()-width;
    for(std::size_t j=0;j<out.size();++j){
        out[j].reserve(width);
        for(std::size_t v=0;v<width;++v){
            if(!j)out[j].push_back(values[names?(*names)[v]:v]);
            else{
                const auto& form=plan.forms[plan.readers[cycle.stops[begin+v]].base];
                out[j].push_back(linear_dot(form,out[j-1],nullptr));
            }
        }
    }
    return out;
}

std::optional<Z> dominant_date(const LinearCooked& plan,const LinearCycle& cycle,std::size_t id,
                               unsigned relation,const DominantSamples& samples,const Z* limit,bool* absent=nullptr){
    l0_dominant::Seeds seeds;
    const auto& form=plan.forms[plan.readers[id].base];
    for(std::size_t j=0;j<seeds.size();++j)seeds[j]=linear_dot(form,samples[j],nullptr);
    if(absent){
        *absent=l0_dominant::stop_absent(*cycle.dominant,seeds);
        if(*absent)return std::nullopt;
    }
    return l0_dominant::first(*cycle.dominant,seeds,relation,limit?limit->v:nullptr);
}

Vector dominant_advance(const LinearCycle& cycle,const DominantSamples& samples,
                         const Z& count,std::size_t budget){
    const auto period=cycle.dominant->period();
    if(same_vector(samples[0],samples[period]))return samples[period==2&&mpz_tstbit(count.v,0)];
    if(mpz_cmp_ui(count.v,5)<0)return samples[mpz_get_ui(count.v)];
    const auto& proof=*cycle.dominant;
    const Z radius(proof.radius);
    require_power_budget(count,mpz_sizeinbase(radius.v,2),budget);
    using Coefficients=std::array<Z,5>;
    const auto multiply=[&](const Coefficients& left,const Coefficients& right){
        std::array<Z,9> product;
        for(std::size_t i=0;i<left.size();++i)if(nonzero(left[i]))
            for(std::size_t j=0;j<right.size();++j)if(nonzero(right[j]))
                mpz_addmul(product[i+j].v,left[i].v,right[j].v);
        for(std::size_t k=product.size();k-->left.size();)if(nonzero(product[k]))
            for(std::size_t j=0;j<left.size();++j)
                l0_dominant::add_multiple(product[k-left.size()+j].v,product[k].v,proof.recurrence[j]);
        Coefficients result;
        std::move(product.begin(),product.begin()+result.size(),result.begin());
        return result;
    };
    Coefficients answer,power;
    mpz_set_ui(answer[0].v,1);mpz_set_ui(power[1].v,1);
    const auto bits=mpz_sizeinbase(count.v,2);
    for(std::size_t i=0;i<bits;++i){
        if(mpz_tstbit(count.v,static_cast<mp_bitcnt_t>(i)))answer=multiply(answer,power);
        if(i+1<bits)power=multiply(power,power);
    }
    Vector result(samples.front().size());
    for(std::size_t v=0;v<result.size();++v){
        auto& value=result[v];
        for(std::size_t i=0;i<answer.size();++i)mpz_addmul(value.v,answer[i].v,samples[i][v].v);
        if(mpz_sgn(value.v)<0)throw std::logic_error("certified dominant cycle produced a negative coordinate");
        if(budget&&mpz_sizeinbase(value.v,2)>budget)throw LinearMaterialization();
    }
    return result;
}

[[noreturn]] void linear_output_exceeded(bool strict){
    if(strict)numeric_limit::exceeded();
    throw LinearMaterialization();
}

std::size_t affine_quotient_bound(const Z& affine,const Z& divisor,std::size_t bits){
    // Bound a term using the allowed quotient and the other numerator term.
    const auto denominator_bits=mpz_sizeinbase(divisor.v,2);
    constexpr auto maximum=std::numeric_limits<std::size_t>::max();
    if(bits>=maximum-denominator_bits)return maximum;
    const auto bound=std::max(mpz_sizeinbase(affine.v,2),bits+denominator_bits);
    return bound==maximum?bound:bound+1;
}

Z affine_quotient(Z value,const Z& drift,const Z& growth,const Z& factor,const Z& count,
                  const Z& divisor,std::size_t budget,bool strict,std::optional<Z>& power){
    if(budget&&!nonzero(growth)){
        Z affine;
        if(!affine_bit_product(affine,drift,count,affine_quotient_bound(value,divisor,budget)))
            linear_output_exceeded(strict);
        mpz_add(value.v,value.v,affine.v);
    }else mpz_addmul(value.v,drift.v,count.v);
    if(nonzero(growth)){
        const auto limit=budget?affine_quotient_bound(value,divisor,budget):0;
        const auto growth_bits=mpz_sizeinbase(growth.v,2);
        if(limit&&growth_bits>limit)linear_output_exceeded(strict);
        if(!power){
            power=affine_power_in_bits(factor,count,limit?limit-growth_bits+1:0);
            if(!power)linear_output_exceeded(strict);
        }
        Z scaled;
        if(!affine_bit_product(scaled,growth,*power,limit))linear_output_exceeded(strict);
        mpz_add(value.v,value.v,scaled.v);
    }
    mpz_divexact(value.v,value.v,divisor.v);
    if(budget&&mpz_sizeinbase(value.v,2)>budget)linear_output_exceeded(strict);
    return value;
}

Vector next_control_values(const LinearCooked&plan,const LinearCycle&cycle,const Vector&origin,
                           const std::vector<std::size_t>*names,const Z&count,std::size_t budget,bool strict){
    Z exponent=count;
    mpz_sub_ui(exponent.v,exponent.v,1);
    const auto r=mpz_fdiv_q_ui(exponent.v,exponent.v,cycle.period);
    const auto width=plan.names.size();
    const auto begin=(cycle.policies.size()-1)*width;
    Z divisor;
    std::optional<Z> affine_power;
    if(cycle.kind==6){
        mpz_sub_ui(divisor.v,cycle.factors.front().v,1);
        mpz_mul(divisor.v,divisor.v,divisor.v);
    }
    Vector out;
    out.reserve(width);
    for(std::size_t i=0;i<width;++i){
        const auto&read=plan.readers[cycle.stops[begin+i]+r];
        auto value=linear_dot(plan.forms[read.base],origin,names);
        if(cycle.kind==6){
            const auto drift=read.drift==no_form?Z():linear_dot(plan.forms[read.drift],origin,names);
            const auto growth=read.extra==no_form?Z():linear_dot(plan.forms[read.extra],origin,names);
            value=affine_quotient(std::move(value),drift,growth,cycle.factors.front(),exponent,divisor,
                                  budget,strict,affine_power);
        }else if(nonzero(exponent)){
            if(cycle.kind==5){
                const auto samples=algebra_samples(cycle.algebra,value,linear_dot(plan.forms[read.drift],origin,names),
                    linear_dot(plan.forms[read.extra],origin,names));
                if(nonzero(samples.w0)||nonzero(samples.w1)){
                    Z trace(cycle.algebra.trace);
                    require_power_budget(exponent,mpz_sizeinbase(trace.v,2),budget);
                }
                value=algebra_value(cycle.algebra,samples,exponent.v);
            }else if(read.drift!=no_form){
                const auto drift=linear_dot(plan.forms[read.drift],origin,names);
                if(nonzero(drift)){
                    if(read.extra==no_form)mpz_add(value.v,value.v,drift.v);
                    else if(read.extra==affine_form)mpz_addmul(value.v,drift.v,exponent.v);
                    else{
                        const auto& factor=cycle.factors[read.extra];
                        Z denominator=factor;
                        mpz_sub_ui(denominator.v,denominator.v,1);
                        mpz_mul(value.v,value.v,denominator.v);
                        mpz_sub(value.v,value.v,drift.v);
                        std::optional<Z> power;
                        value=affine_quotient(std::move(value),Z(),drift,factor,exponent,denominator,budget,strict,power);
                    }
                }
            }
        }
        if(mpz_sgn(value.v)<0)throw std::logic_error("certified cycle produced a negative coordinate");
        if(budget&&nonzero(value)&&mpz_sizeinbase(value.v,2)>budget)linear_output_exceeded(strict);
        out.push_back(std::move(value));
    }
    return out;
}

Vector next_full_values(const LinearCooked&plan,const LinearCycle&cycle,const std::vector<pid_row>&rows,
                        Vector values,const Z&count,std::size_t budget){
    std::vector<std::vector<unsigned char>> policies;
    policies.reserve(cycle.policies.size());
    for(auto id:cycle.policies)policies.push_back(plan.decisions[id]);
    auto word=compile_policies(values.size(),rows,policies);
    values.emplace_back();
    auto recovered=exact_apply_budget(word.matrix.release(),std::move(values),count,budget);
    if(!recovered)throw LinearMaterialization();
    recovered->pop_back();
    return std::move(*recovered);
}

#include "l0_late_symbolic_detail.hpp"

Result linear_run(const LinearCooked&plan,const std::vector<pid_row>&original,
                  const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop,
                  bool full,Statistics&stats,std::size_t power_budget=0,bool prove_never=false,
                  bool*future_stop=nullptr,bool late=false){
    Result out;
    const auto quota=static_cast<std::size_t>(std::min<std::uint64_t>(
        numeric_limit::bits,std::numeric_limits<std::size_t>::max()));
    const auto materialization_budget=power_budget&&quota?std::min(quota,power_budget):
        full&&quota?quota:power_budget;
    std::size_t scalar_limit=late?2*plan.late_nodes+plan.depth:0;
    if(late)for(const auto& cycle:plan.cycles)scalar_limit+=(cycle.warm+2)*cycle.policies.size();
    const auto&rows=full?original:plan.projected;
    const auto*names=full?&plan.names:nullptr;
    if(full)out.values=input;
    else{
        out.values.reserve(plan.names.size());
        for(auto v:plan.names)out.values.push_back(input[v]);
    }
    auto&values=out.values;
    const auto local_stop=stop?plan.local[*stop]:linear_missing;
    const auto active_stop=full&&stop?*stop:local_stop;
    Z remaining;
    if(horizon)mpz_set(remaining.v,horizon);
    const auto found=[&](){
        if(active_stop==linear_missing||nonzero(values[active_stop]))return false;
        out.first_zero=out.steps;out.terminated=true;out.status=Status::found;
        return true;
    };
    if(found())return out;
    if(!full&&stop&&local_stop==linear_missing){out.status=Status::never;return out;}
    const auto policy=[&](){
        const auto at=[&](std::size_t j)->const Z&{return values[full?plan.names[j]:j];};
        auto link=plan.root;
        while(link>0){
            const auto&node=plan.nodes[static_cast<std::size_t>(link-1)];
            bool branch=false;
            if(node.kind==1){
                auto mask=node.value;
                for(std::size_t j=0;mask&&!branch;++j,mask>>=1)branch=(mask&1)&&nonzero(at(j));
            }else if(node.kind==2)
                branch=mpz_cmp(at(static_cast<std::uint32_t>(node.value)).v,at(static_cast<std::size_t>(node.value>>32)).v)>0;
            else if(node.kind==0)
                branch=positive(linear_dot(plan.forms[static_cast<std::size_t>(node.value)],values,names));
            link=node.child[branch];
        }
        if(link>=-1)throw std::logic_error("linear input entered an infeasible policy");
        return static_cast<std::size_t>(-link-2);
    };
    auto oldest=linear_missing,older=linear_missing,previous=linear_missing;
    const auto scalar=[&](std::size_t executed){
        if(late&&scalar_limit--==0)throw LateDeclined();
        flat_numeric_pass(rows,values,stats);
        if(plan.depth==4)oldest=older;
        older=previous;previous=executed;
        mpz_add_ui(out.steps.v,out.steps.v,1);
        if(horizon)mpz_sub_ui(remaining.v,remaining.v,1);
        if(found())return true;
        if(!full&&plan.stage>=5&&mpz_cmp_ui(out.steps.v,1)==0){
            const bool fixed=std::equal(values.begin(),values.end(),plan.names.begin(),
                [&](const Z& value,std::size_t v){return equal(value,input[v]);});
            if(fixed){out.status=Status::never;return true;}
        }
        return false;
    };
    for(std::size_t i=0;i<plan.prefix&&(!horizon||nonzero(remaining));++i)
        if(scalar(linear_missing))return out;
    while(!horizon||nonzero(remaining)){
        const auto current=policy();
        const auto base=static_cast<LinearKey>(plan.policies);
        auto key=plan.depth==1?current:previous==linear_missing?linear_no_key:previous*base+current;
        if(plan.depth>=3)key=older==linear_missing?linear_no_key:older*base*base+key;
        if(plan.depth==4)key=oldest==linear_missing?linear_no_key:oldest*base*base*base+key;
        const auto anchor=std::lower_bound(plan.anchors.begin(),plan.anchors.end(),std::make_pair(key,std::size_t(0)));
        if(anchor==plan.anchors.end()||anchor->first!=key){
            if(scalar(current))return out;
            continue;
        }
        const auto&cycle=plan.cycles[anchor->second];
        const auto phases=static_cast<unsigned long>(cycle.policies.size());
        if(cycle.kind==3||(cycle.terminal&&!full&&(late||cycle.kind>=6||(cycle.kind==4&&plan.stage>=4)))){
            if(full||local_stop==linear_missing)throw std::logic_error("terminal reader requires a STOP query");
            std::optional<Z> first;
            const auto warm_passes=static_cast<unsigned long>(cycle.warm)*phases;
            unsigned long observed=0;
            auto scan=warm_passes;
            if(horizon&&mpz_cmp_ui(remaining.v,scan)<0)scan=mpz_get_ui(remaining.v);
            Vector probe;
            if(scan){
                probe=values;
                for(unsigned long j=1;j<=scan;++j){
                    flat_numeric_pass(rows,probe,stats);
                    observed=j;
                    if(!nonzero(probe[local_stop])){first.emplace(j);break;}
                    if(j==1&&cycle.kind==7&&same_vector(probe,values)){
                        out.status=Status::never;++stats.cycle_hits;
                        return out;
                    }
                }
            }
            bool possible_later=false;
            if(!first&&scan<warm_passes){
                mpz_set(out.steps.v,horizon);
                return out;
            }
            if(!first){
                std::optional<DominantSamples> dominant;
                if(cycle.kind==7)dominant=dominant_samples(plan,cycle,warm_passes?probe:values,nullptr);
                std::optional<Z> limit;
                if(dominant&&horizon){
                    limit.emplace();
                    mpz_sub_ui(limit->v,remaining.v,warm_passes);
                    mpz_cdiv_q_ui(limit->v,limit->v,phases);
                }
                for(unsigned long phase=1;phase<=phases;++phase){
                    const auto id=cycle.stops[(phase-1)*plan.names.size()+local_stop];
                    bool absent=false;
                    auto k=dominant?dominant_date(plan,cycle,id,3,*dominant,limit?&*limit:nullptr,
                                               limit&&!first?&absent:nullptr):
                        linear_date(plan,cycle,id,3,values,names,nullptr);
                    if(!k){possible_later|=limit&&!first&&!absent;continue;}
                    if(dominant)limit=*k;
                    mpz_mul_ui(k->v,k->v,phases);mpz_add_ui(k->v,k->v,warm_passes+phase);
                    if(!first||mpz_cmp(k->v,first->v)<0)first=std::move(k);
                    if(dominant&&limit&&!nonzero(*limit))break;
                }
            }
            if(!first){
                if(possible_later)mpz_set(out.steps.v,horizon);
                else{out.status=Status::never;++stats.cycle_hits;}
            }
            else if(!horizon||mpz_cmp(first->v,remaining.v)<=0){
                mpz_add(out.steps.v,out.steps.v,first->v);
                out.first_zero=out.steps;out.terminated=true;out.status=Status::found;
            }else{
                if(future_stop)*future_stop=true;
                mpz_set(out.steps.v,horizon);
            }
            const auto*through=out.terminated?first->v:horizon?remaining.v:nullptr;
            if(through&&mpz_cmp_ui(through,observed)>0){
                Z skipped;mpz_sub_ui(skipped.v,through,observed);mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,skipped.v);
            }
            return out;
        }
        const bool affine_date=!full&&plan.stage>=5&&cycle.kind==1;
        if(horizon&&full&&mpz_cmp_ui(remaining.v,phases)<0){if(scalar(current))return out;continue;}
        Vector saved;
        const Vector*origin=&values;
        if(cycle.warm&&cycle.kind!=7){
            saved.reserve(plan.names.size());
            for(std::size_t j=0;j<plan.names.size();++j)saved.push_back(values[full?plan.names[j]:j]);
            origin=&saved;
        }
        bool left=false;
        for(std::size_t i=0;i<cycle.warm&&!left;++i)for(std::size_t phase=0;phase<cycle.policies.size();++phase){
            const auto expected=cycle.policies[phase];
            if(policy()!=expected){left=true;break;}
            if(scalar(expected))return out;
            if(horizon&&!nonzero(remaining)&&
               !(affine_date&&i+1==cycle.warm&&phase+1==cycle.policies.size()))return out;
        }
        if(left)continue;
        const auto*origin_names=cycle.warm?nullptr:names;
        std::optional<DominantSamples> sample_cache;
        const auto samples=[&]()->const DominantSamples&{
            if(!sample_cache)sample_cache=dominant_samples(plan,cycle,values,names);
            return *sample_cache;
        };
        const auto date=[&](std::size_t id,unsigned relation,const Z* limit,bool* absent){
            return cycle.kind==7?dominant_date(plan,cycle,id,relation,samples(),limit):
                linear_date(plan,cycle,id,relation,*origin,origin_names,limit,absent);
        };
        std::optional<Z> bound;
        if(horizon){
            bound.emplace();
            if(full)mpz_fdiv_q_ui(bound->v,remaining.v,phases);
            else mpz_cdiv_q_ui(bound->v,remaining.v,phases);
        }
        // A full residue window already computes the exact event dates.
        // Algebraic readers keep their finite search bound.
        const bool witness=prove_never&&bound&&mpz_cmp_ui(bound->v,cycle.period)>=0;
        const bool uncut=witness&&cycle.kind<=4;
        const auto* cutoff=bound&&!uncut&&!affine_date?&*bound:nullptr;
        bool algebraic_absence=witness&&cycle.kind==5;
        std::optional<Z> exit;
        for(const auto&predicate:cycle.predicates){
            auto event=date(predicate.first,predicate.second,exit?&*exit:cutoff,
                            algebraic_absence?&algebraic_absence:nullptr);
            if(event)exit=std::move(event);
            if(exit&&!nonzero(*exit))break;
        }
        std::optional<Z> stop_repeat;
        unsigned long stop_phase=0;
        if(local_stop!=linear_missing)for(unsigned long phase=0;phase<phases;++phase){
            auto event=date(cycle.stops[phase*plan.names.size()+local_stop],3,
                            stop_repeat?&*stop_repeat:exit?&*exit:cutoff,
                            algebraic_absence?&algebraic_absence:nullptr);
            if(event){stop_repeat=std::move(event);stop_phase=phase+1;}
            if(stop_repeat&&!nonzero(*stop_repeat))break;
        }
        if(stop_repeat&&!full){
            Z advance;
            mpz_mul_ui(advance.v,stop_repeat->v,phases);
            mpz_add_ui(advance.v,advance.v,stop_phase);
            if(horizon&&mpz_cmp(advance.v,remaining.v)>0){
                if(future_stop)*future_stop=true;
                mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,remaining.v);
                mpz_set(out.steps.v,horizon);
                return out;
            }
            mpz_add(out.steps.v,out.steps.v,advance.v);
            mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,advance.v);
            out.first_zero=out.steps;out.terminated=true;out.status=Status::found;
            return out;
        }
        if(!full&&horizon&&(!exit||mpz_cmp(exit->v,bound->v)>=0)){
            // The certified observations cover T, even in a partial repetition.
            if(!exit){
                if(uncut||algebraic_absence){out.status=Status::never;++stats.cycle_hits;}
                else if(affine_date||(cycle.kind==7&&mpz_cmp_ui(remaining.v,cycle.dominant->period()*phases)>=0&&
                        same_vector(samples()[0],samples()[cycle.dominant->period()]))){
                    out.status=Status::never;++stats.cycle_hits;
                    return out;
                }
            }
            mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,remaining.v);
            mpz_set(out.steps.v,horizon);
            return out;
        }
        const auto*count=stop_repeat?&*stop_repeat:exit?&*exit:bound?&*bound:nullptr;
        if(!count){
            out.status=Status::never;
            ++stats.cycle_hits;
            return out;
        }
        if(nonzero(*count)){
            if(late&&!full&&cycle.late_exit&&exit){
                auto boundary=late_boundary(plan,cycle,*origin,origin_names,*count);
                if(boundary){
                    Z elapsed;
                    mpz_mul_ui(elapsed.v,count->v,phases);
                    Z suffix_horizon;
                    if(horizon)mpz_sub(suffix_horizon.v,remaining.v,elapsed.v);
                    const auto suffix=[&](unsigned distance,std::size_t prior){
                        const auto phase=(phases-distance%phases)%phases;
                        return mpz_cmp_ui(count->v,(distance+phases-1)/phases)>=0?cycle.policies[phase]:prior;
                    };
                    const auto prior=suffix(1,previous);
                    const auto before=suffix(2,phases==1?previous:older);
                    auto answer=late_finish(plan,std::move(*boundary),local_stop,horizon?&suffix_horizon:nullptr,prior,before);
                    if(!answer)throw LateDeclined();
                    mpz_add(out.steps.v,out.steps.v,elapsed.v);
                    mpz_add(out.steps.v,out.steps.v,answer->steps.v);
                    mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,elapsed.v);
                    out.status=answer->status;
                    if(out.status==Status::found){out.terminated=true;out.first_zero=out.steps;}
                    else if(out.status==Status::never)++stats.cycle_hits;
                    return out;
                }
                // The symbolic domain carries only one gain. In the remaining
                // cases leave expensive exact reconstruction to the old route.
                Z exponent=*count;
                mpz_sub_ui(exponent.v,exponent.v,1);
                mpz_fdiv_q_ui(exponent.v,exponent.v,cycle.period);
                if(mpz_cmp_ui(exponent.v,256)>=0&&!plan.late_universal)throw LateDeclined();
            }
            const bool exterior=full&&values.size()>plan.names.size();
            if(cycle.kind>=4){
                if(mpz_cmp_ui(count->v,2)<=0){
                    for(unsigned long i=0;i<mpz_get_ui(count->v)*phases;++i)flat_numeric_pass(rows,values,stats);
                }else if(cycle.kind==7&&exterior&&same_vector(samples()[0],samples()[cycle.dominant->period()])){
                    linear_advance(values,rows,cycle,*count,false,stats,cycle.dominant->period());
                }else{
                    if(!full&&!materialization_budget)throw LinearMaterialization();
                    values=exterior?next_full_values(plan,cycle,original,std::move(values),*count,materialization_budget):
                        cycle.kind==7?dominant_advance(cycle,samples(),*count,materialization_budget):
                        next_control_values(plan,cycle,*origin,origin_names,*count,materialization_budget,
                                             full&&quota&&!power_budget);
                    mpz_addmul_ui(stats.jumped_passes.v,count->v,phases);
                }
            }else if(cycle.kind==2)quadratic_advance(values,rows,cycle,*count,exterior,stats);
            else linear_advance(values,rows,cycle,*count,exterior,stats);
            if(plan.depth==4){
                // Keep the last three executed policies even when only one turn was skipped.
                auto suffix=mpz_cmp_ui(count->v,3)>=0?3ul:std::min(3ul,mpz_get_ui(count->v)*phases);
                for(;suffix;--suffix){
                    oldest=older;older=previous;
                    previous=cycle.policies[(phases-suffix%phases)%phases];
                }
            }else{
                if(phases>=2)older=cycle.policies[phases-2];
                else older=mpz_cmp_ui(count->v,1)>0?cycle.policies.back():previous;
                previous=cycle.policies.back();
            }
            Z advance;
            mpz_mul_ui(advance.v,count->v,phases);
            mpz_add(out.steps.v,out.steps.v,advance.v);
            if(horizon)mpz_sub(remaining.v,remaining.v,advance.v);
        }
        if(stop_repeat){
            for(unsigned long phase=0;phase<stop_phase;++phase)if(scalar(cycle.policies[phase]))return out;
            throw std::logic_error("linear STOP reader disagrees with original pass");
        }
        if(horizon&&!nonzero(remaining))break;
        if(scalar(policy()))return out;
    }
    return out;
}

std::optional<Result> run_calendar(const LinearCooked&plan,const std::vector<pid_row>&original,
                                  const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop,
                                  bool full,Statistics&stats,std::size_t power_budget,
                                  bool prove_never=false,bool* future_stop=nullptr){
    if(full&&!numeric_limit::bits)return linear_run(plan,original,input,horizon,stop,true,stats);
    auto measured=stats;
    try{
        auto result=linear_run(plan,original,input,horizon,stop,full,measured,power_budget,prove_never,future_stop);
        stats=std::move(measured);
        return result;
    }catch(const LinearMaterialization&){
        return std::nullopt;
    }
}

std::optional<Result> try_late(const LinearCooked&plan,const std::vector<pid_row>&original,
                              const Vector&input,mpz_srcptr horizon,std::size_t stop,Statistics&stats,
                              std::size_t power_budget){
    auto measured=stats;
    try{
        auto result=linear_run(plan,original,input,horizon,stop,false,measured,power_budget,false,nullptr,true);
        stats=std::move(measured);
        return result;
    }catch(const LateDeclined&){
        return std::nullopt;
    }catch(const LinearMaterialization&){
        return std::nullopt;
    }
}

std::optional<Result> try_next_full(const LinearCooked&plan,const std::vector<pid_row>&original,
                                    const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop,
                                    Statistics&stats,std::size_t power_budget=1048576){
    if(plan.kind==3&&(plan.stage==0||plan.stage==2))return std::nullopt;
    auto measured=stats;
    try{
        auto result=linear_run(plan,original,input,horizon,stop,true,measured,power_budget);
        numeric_limit::check_state(result.values);
        stats=std::move(measured);
        return result;
    }catch(const LinearMaterialization&){
        return std::nullopt;
    }catch(const numeric_limit::Exceeded&){
        return std::nullopt;
    }
}
