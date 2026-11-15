/* Private control extensions for the L0 calendar. */
namespace {
bool row_nonnegative(const Vector&row){
    return std::all_of(row.begin(),row.end(),[](const Z&z){return mpz_sgn(z.v)>=0;});
}

bool impose(Cone&cone,const ControlPredicate&predicate,Vector form){
    return predicate.relation==2?equality(cone,std::move(form)):
        inequality(cone,std::move(form),predicate.relation==1);
}

bool descending(const Cone&root,const Vector&a,const Vector&d,bool strict,unsigned early,Work&work){
    auto cone=root;
    if(!inequality(cone,a,strict)||!inequality(cone,neg(d),true))return false;
    if(early){
        auto threshold=a;
        for(std::size_t j=0;j<d.size();++j)mpz_addmul_ui(threshold[j].v,d[j].v,early);
        if(!inequality(cone,std::move(threshold),strict))return false;
    }
    return work.feasible(std::move(cone))!=0;
}

/* Any affine decline that could delay an exponential exit either fails
   early itself or has an earlier saturated geometric/equality event. */
bool early_geometric(const ControlReport&report,const ControlRecipe&recipe,Work&work){
    std::map<Vector,std::size_t,ControlRowLess> forms;
    for(std::size_t i=0;i<recipe.forms.size();++i)forms.emplace(recipe.forms[i],i);
    std::set<std::pair<std::size_t,bool>> readers;
    auto matrix=identity(recipe.matrix.size());
    for(auto node:recipe.nodes){
        const auto&region=report.regions[node];
        for(const auto&p:region.cone.inequalities){
            if(!p.second&&row_nonnegative(p.first))continue; // physical states cannot first fail here
            readers.emplace(forms.at(rowmul(p.first,matrix)),p.second);
        }
        matrix=matmul(region.matrix,matrix);
    }
    const auto&initial=report.regions[recipe.nodes.front()].cone;
    std::optional<Cone> survivors,no_fast;
    for(const auto&reader:readers){
        const auto&clock=recipe.clocks[reader.first];
        if(mpz_cmp_ui(clock.factor.v,1)!=0)continue;
        for(std::size_t r=0;r<clock.period;++r){
            const auto&a=clock.bases[r];
            const auto&d=clock.drifts[r];
            if(row_nonnegative(d)||!descending(initial,a,d,reader.second,0,work))continue;
            if(!survivors){
                survivors=initial;
                matrix=identity(recipe.matrix.size());
                for(std::size_t k=0;k<recipe.warm+recipe.period;++k){
                    for(const auto&p:recipe.predicates)
                        if(!impose(*survivors,p,rowmul(p.form,matrix)))return true;
                    matrix=matmul(recipe.matrix,matrix);
                }
            }
            if(!descending(*survivors,a,d,reader.second,16,work))continue;
            if(!no_fast){
                no_fast=survivors;
                for(const auto&p:recipe.predicates){
                    const auto&other=recipe.clocks[forms.at(p.form)];
                    for(std::size_t k=0;k<other.period;++k){
                        const auto&drift=other.drifts[k];
                        if(p.relation==2){if(!equality(*no_fast,drift))return true;}
                        else if(mpz_cmp_ui(other.factor.v,1)>0){
                            if(!inequality(*no_fast,drift,false))return true;
                        }else if(!mpz_sgn(other.factor.v)&&
                            !inequality(*no_fast,add(other.bases[k],drift),p.relation==1))return true;
                    }
                }
            }
            if(descending(*no_fast,a,d,reader.second,16,work))return false;
        }
    }
    return true;
}

bool stationary_affine_guards(const ControlRecipe&recipe){
    std::map<Vector,std::size_t,ControlRowLess> forms;
    for(std::size_t i=0;i<recipe.forms.size();++i)forms.emplace(recipe.forms[i],i);
    for(const auto&p:recipe.predicates){
        const auto&clock=recipe.clocks[forms.at(p.form)];
        if(mpz_cmp_ui(clock.factor.v,1)==0&&std::any_of(clock.drifts.begin(),clock.drifts.end(),nz))return false;
    }
    return true;
}

/* Certify M^n (M^2-I) (M^2-aM-bI)=0 before retaining three
   exact reader samples for each parity of its tail. */
bool algebraic_recipe(ControlRecipe&recipe,Work&work){
    const auto n=recipe.matrix.size();
    std::vector<Mat> powers{identity(n)};
    for(std::size_t k=1;k<=n+5;++k){
        work.charge(times(n,times(n,n)));
        work.space(times(k+1,times(n,n)),0,plus(64,plus(bits(powers.back()),bits(recipe.matrix))));
        auto p=matmul(powers.back(),recipe.matrix);
        if(bits(p)>work.limits.clock_bits)return false;
        powers.push_back(std::move(p));
    }
    const auto difference=[&](std::size_t k){
        Mat result;
        for(std::size_t i=0;i<n;++i)result.push_back(add(powers[k+2][i],powers[k][i],true));
        return result;
    };
    const auto x=difference(n),y=difference(n+1),z=difference(n+2);
    auto anchor=n*n;
    for(std::size_t j=0;j<n*n;++j)if(mpz_sgn(x[j/n][j%n].v)){anchor=j;break;}
    if(anchor==n*n)return false;
    const auto i0=anchor/n,j0=anchor%n;
    const auto&x0=x[i0][j0];const auto&y0=y[i0][j0];const auto&z0=z[i0][j0];
    int a=0,b=0;
    Z denominator,numerator,tmp;
    for(std::size_t j=0;j<n*n;++j){
        const auto i=j/n,k=j%n;
        mpz_mul(denominator.v,y[i][k].v,x0.v);
        mpz_submul(denominator.v,y0.v,x[i][k].v);
        if(!mpz_sgn(denominator.v))continue;
        mpz_mul(numerator.v,z[i][k].v,x0.v);
        mpz_submul(numerator.v,z0.v,x[i][k].v);
        if(!mpz_divisible_p(numerator.v,denominator.v))return false;
        mpz_divexact(numerator.v,numerator.v,denominator.v);
        if(mpz_cmpabs_ui(numerator.v,8)>0)return false;
        a=static_cast<int>(mpz_get_si(numerator.v));
        if(!a)return false;
        mpz_mul_si(tmp.v,y0.v,a);
        mpz_sub(tmp.v,z0.v,tmp.v);
        if(!mpz_divisible_p(tmp.v,x0.v))return false;
        mpz_divexact(tmp.v,tmp.v,x0.v);
        if(mpz_cmpabs_ui(tmp.v,8)>0)return false;
        b=static_cast<int>(mpz_get_si(tmp.v));
        break;
    }
    const auto discriminant=a*a+4*b;
    if(!a||!b||discriminant<=0)return false;
    mpz_set_ui(tmp.v,static_cast<unsigned long>(discriminant));
    if(mpz_perfect_square_p(tmp.v))return false;
    for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){
        mpz_mul_si(numerator.v,y[i][j].v,a);
        mpz_mul_si(tmp.v,x[i][j].v,b);
        mpz_add(numerator.v,numerator.v,tmp.v);
        if(mpz_cmp(numerator.v,z[i][j].v))return false;
    }
    recipe.warm=n;recipe.period=2;recipe.algebra_a=a;recipe.algebra_b=b;
    recipe.clocks.clear();
    for(const auto&form:recipe.forms){
        ControlClock clock;clock.warm=n;clock.period=2;
        for(std::size_t r=0;r<2;++r){
            work.charge(times(3,times(n,n)));
            clock.bases.push_back(rowmul(form,powers[n+r]));
            clock.drifts.push_back(rowmul(form,powers[n+r+2]));
            clock.seconds.push_back(rowmul(form,powers[n+r+4]));
        }
        work.retained_bytes=plus(work.retained_bytes,plus(128,plus(matbytes(clock.bases),
            plus(matbytes(clock.drifts),matbytes(clock.seconds)))));
        work.space();
        recipe.clocks.push_back(std::move(clock));
    }
    recipe.admitted=true;
    return true;
}

#include "l0_affine_control_detail.hpp"

bool dominant_recipe(ControlRecipe& recipe,Work& work){
    const auto n=recipe.matrix.size(),cells=times(n,n);
    struct CoefficientsTooLarge {};
    const auto multiply=[&](const Mat& left,const Mat& right){
        work.charge(times(n,cells));
        work.space(times(8,cells),0,work.limits.clock_bits);
        auto matrix=matmul(left,right);
        if(bits(matrix)>work.limits.clock_bits)throw CoefficientsTooLarge();
        return matrix;
    };
    try{
        auto proof=l0_dominant::infer(recipe.matrix,multiply);
        if(!proof)return false;
        work.charge(times(4,cells));
        work.retained_bytes=plus(work.retained_bytes,sizeof(l0_dominant::OrderFive));
        work.space();
        recipe.warm=n;
        recipe.period=1;
        recipe.dominant=std::make_shared<l0_dominant::OrderFive>(std::move(*proof));
        recipe.admitted=true;
        return true;
    }catch(const CoefficientsTooLarge&){return false;}
}

bool geometric_recipe(const ControlRecipe&recipe){
    return !recipe.quadratic&&std::any_of(recipe.clocks.begin(),recipe.clocks.end(),
        [](const auto&clock){return mpz_cmp_ui(clock.factor.v,1)>0;});
}

unsigned next_kind(ControlReport&report,unsigned stage,bool composed_readers=false,
                   bool stationary_exit=false,bool late=false){
    bool quadratic=false,geometric=false,crossing=false,algebra=false,affine=false,dominant=false;
    Work work(report.profile);
    Work geometry(report.profile);
    std::vector<std::pair<std::size_t,ControlRecipe>> learned;
    std::vector<std::size_t> late_cycles;
    for(std::size_t i=0;i<report.recipes.size();++i){
        const auto& recipe=report.recipes[i];
        if(!recipe.admitted){
            if(stage<3&&!composed_readers)return 0;
            auto& candidate=learned.emplace_back(i,recipe).second;
            if(algebraic_recipe(candidate,work))algebra=true;
            else if(stage>=5&&affine_geometric_recipe(candidate,work)){
                if(!candidate.terminal&&!early_affine_geometric(candidate,geometry)){
                    if(!late)return 0;
                    late_cycles.push_back(i);
                }
                affine=true;
            }else if(stage==6&&dominant_recipe(candidate,work))dominant=true;
            else return 0;
        }else if(geometric_recipe(recipe)){
            geometric=true;
            if(!recipe.terminal){
                crossing=true;
                if((stage==3||stage>=5||stationary_exit)&&stationary_affine_guards(recipe))continue;
                if((stage==2&&!composed_readers)||!early_geometric(report,recipe,stage>=5?geometry:work)){
                    if(!late)return 0;
                    late_cycles.push_back(i);
                }
            }
        }
        quadratic|=recipe.quadratic;
    }
    if(late?late_cycles.empty():
       ((stage==1&&!crossing)||(stage==3&&!algebra)||(stage==5&&!affine)||(stage==6&&!dominant)))return 0;
    for(auto& entry:learned)report.recipes[entry.first]=std::move(entry.second);
    for(auto i:late_cycles)report.recipes[i].late_exit=true;
    return geometric||algebra||affine||dominant?3:quadratic?2:1;
}

using Face=std::pair<std::size_t,std::vector<long>>;

Face mask_face(std::size_t width,const std::vector<pid_row>&program){
    std::uint64_t zero=0;
    std::size_t prefix=0;
    for(;;++prefix){
        const auto before=zero;
        for(const auto&row:program){
            bool dead=false;
            for(unsigned role=0;role<2;++role)for(unsigned j=0;j<row.size[role];++j)
                dead|=(zero>>row.variable[role][j])&1;
            if(dead)continue;
            for(unsigned j=0;j<row.size[2];++j)zero&=~(UINT64_C(1)<<row.variable[2][j]);
            if(row.size[0]==1&&!row.size[1])zero|=UINT64_C(1)<<row.variable[0][0];
        }
        if(before==zero)break;
    }
    std::vector<long> reps;
    for(std::size_t j=0;j<width;++j)reps.push_back((zero>>j)&1?-1:static_cast<long>(j));
    return {prefix,std::move(reps)};
}

std::optional<Face> symbolic_face(std::size_t width,const std::vector<pid_row>&program,
                                  std::size_t work_limit){
    const auto size=plus(width,program.size());
    if(times(times(size,program.size()),width+1)>work_limit)return std::nullopt;
    std::vector<long> reps;
    for(std::size_t j=0;j<width;++j)reps.push_back(static_cast<long>(j));
    std::set<std::vector<long>> seen{reps};
    for(std::size_t prefix=0;prefix<=width;++prefix){
        Mat state(width,Vector(size));
        for(std::size_t j=0;j<width;++j)if(reps[j]>=0)
            mpz_set_ui(state[j][static_cast<std::size_t>(reps[j])].v,1);
        const auto dominates=[](const Vector&a,const Vector&b){
            for(std::size_t j=0;j<a.size();++j)if(mpz_cmp(a[j].v,b[j].v)<0)return false;
            return true;
        };
        for(std::size_t pc=0;pc<program.size();++pc){
            const auto&row=program[pc];
            bool dead=false,enabled=true;
            for(unsigned role=0;role<2;++role)for(unsigned j=0;j<row.size[role];++j)
                dead|=!nz(state[row.variable[role][j]]);
            if(dead)continue;
            for(unsigned j=0;j<row.size[1];++j){
                const auto&g=state[row.variable[1][j]];
                bool automatic=false;
                for(unsigned k=0;k<row.size[0];++k)automatic|=dominates(g,state[row.variable[0][k]]);
                enabled&=automatic;
            }
            const auto&a=state[row.variable[0][0]];
            const Vector*known=nullptr;
            if(enabled){
                if(row.size[0]==1||dominates(state[row.variable[0][1]],a))known=&a;
                else if(dominates(a,state[row.variable[0][1]]))known=&state[row.variable[0][1]];
            }
            Vector quantity=known?*known:Vector(size);
            if(!known)mpz_set_ui(quantity[width+pc].v,1);
            for(unsigned j=0;j<row.size[0];++j)state[row.variable[0][j]]=add(state[row.variable[0][j]],quantity,true);
            for(unsigned j=0;j<row.size[2];++j)state[row.variable[2][j]]=add(state[row.variable[2][j]],quantity);
        }
        std::map<Vector,long,ControlRowLess> lookup{{Vector(size),-1}};
        std::vector<long> next;
        for(std::size_t j=0;j<width;++j)next.push_back(lookup.emplace(std::move(state[j]),static_cast<long>(j)).first->second);
        if(next==reps)return Face{prefix,std::move(reps)};
        if(!seen.insert(next).second)return std::nullopt;
        reps=std::move(next);
    }
    return std::nullopt;
}

struct TripleControl {
    ControlReport graph;
    std::vector<ControlHistory> histories;
};

std::optional<TripleControl> triple_control(const ControlReport&base,const PairControl&pairs){
    constexpr std::size_t max_triples=1536,max_arcs=131072;
    const auto count=pairs.histories.size();
    std::vector<std::vector<std::size_t>> outgoing(count);
    std::vector<std::size_t> offset(count+1);
    for(std::size_t i=0;i<count;++i){
        const auto&row=pairs.graph.adjacency[i];
        for(auto j=mpz_scan1(row.v,0);j<count;j=mpz_scan1(row.v,j+1))outgoing[i].push_back(j);
        offset[i+1]=offset[i]+outgoing[i].size();
        if(offset[i+1]>max_triples)return std::nullopt;
    }
    TripleControl result;
    auto& lifted=result.graph;
    auto& history=result.histories;
    lifted.adjacency.resize(offset.back());
    history.reserve(offset.back());
    Work work(base.profile);
    work.retained_bytes=times(offset.back(),64);
    std::size_t arcs=0;
    for(std::size_t i=0;i<count;++i){
        if(outgoing[i].empty())continue;
        const auto a=pairs.histories[i].first,b=pairs.histories[i].second;
        auto prefix=base.regions[a].cone;
        if(!append_region(prefix,base.regions[b],base.regions[a].matrix))return std::nullopt;
        const auto second=matmul(base.regions[b].matrix,base.regions[a].matrix);
        for(std::size_t index=0;index<outgoing[i].size();++index){
            const auto j=outgoing[i][index],c=pairs.histories[j].second;
            history.push_back({a,b,c});
            auto cone=prefix;
            if(!append_region(cone,base.regions[c],second))return std::nullopt;
            const auto third=matmul(base.regions[c].matrix,second);
            for(std::size_t k=0;k<outgoing[j].size();++k){
                auto step=cone;
                const auto d=pairs.histories[outgoing[j][k]].second;
                if(append_region(step,base.regions[d],third)&&work.feasible(std::move(step))!=0){
                    if(++arcs>max_arcs)return std::nullopt;
                    work.retained_bytes=plus(work.retained_bytes,sizeof(std::size_t));
                    mpz_setbit(lifted.adjacency[offset[i]+index].v,static_cast<mp_bitcnt_t>(offset[j]+k));
                }
            }
        }
    }
    graph_class(lifted);
    return result;
}

bool triple_recipes(ControlReport&base,const TripleControl& result){
    const auto& lifted=result.graph;
    const auto& history=result.histories;
    if(!lifted.flat())return false;
    Work clocks(base.profile);
    std::vector<ControlRecipe> recipes;
    recipes.reserve(lifted.cycles.size());
    for(const auto&cycle:lifted.cycles){
        std::vector<std::size_t> policies;
        for(auto id:cycle)policies.push_back(history[id][2]);
        auto proved=recipe(base.regions,policies,clocks,true);
        proved.terminal=terminal_cycle(lifted.adjacency,cycle);
        recipes.push_back(std::move(proved));
    }
    base.label=lifted.label;
    base.cycles=lifted.cycles;
    base.recipes=std::move(recipes);
    base.histories=history;
    base.depth=3;
    return true;
}

bool triples(ControlReport& base,const PairControl& pairs){
    const auto result=triple_control(base,pairs);
    return result&&triple_recipes(base,*result);
}

struct HistoryPath {
    Cone cone;
    Mat transfer;
    bool live=true;
};

void append_history(HistoryPath& path,const Region& region){
    if(!path.live)return;
    path.live=append_region(path.cone,region,path.transfer);
    if(path.live)path.transfer=matmul(region.matrix,path.transfer);
}

HistoryPath history_path(const ControlReport& base,const ControlHistory& history,std::size_t length=4){
    const auto& initial=base.regions[history[0]];
    HistoryPath path{initial.cone,initial.matrix};
    for(std::size_t i=1;i<length&&path.live;++i)append_history(path,base.regions[history[i]]);
    return path;
}

bool history_allows(const ControlReport& base,const HistoryPath& path,std::size_t target,Work& work){
    if(!path.live)return false;
    auto cone=path.cone;
    return append_region(cone,base.regions[target],path.transfer)&&work.feasible(std::move(cone))!=0;
}

struct FourControl {
    ControlReport graph;
    std::vector<ControlHistory> histories;
    std::vector<std::pair<std::size_t,std::size_t>> projection;
    std::vector<std::size_t> branch;

    bool relevant(std::size_t i,std::size_t j,std::size_t k)const{
        return branch[i]!=std::numeric_limits<std::size_t>::max()&&
               branch[i]==branch[j]&&branch[j]==branch[k];
    }
};

std::optional<FourControl> four_control(const ControlReport& base,const TripleControl& triple){
    constexpr std::size_t first_tier=512,max_states=1024,max_arcs=131072;
    const auto count=triple.histories.size();
    std::vector<std::vector<std::size_t>> outgoing(count);
    std::vector<std::size_t> offset(count+1);
    auto state_limit=first_tier;
    for(std::size_t i=0;i<count;++i){
        const auto& row=triple.graph.adjacency[i];
        for(auto j=mpz_scan1(row.v,0);j<count;j=mpz_scan1(row.v,j+1))outgoing[i].push_back(j);
        offset[i+1]=offset[i]+outgoing[i].size();
        if(offset[i+1]>state_limit){
            if(offset[i+1]>max_states)return std::nullopt;
            state_limit=max_states;
        }
    }
    const auto states=offset.back();
    Work work(base.profile);
    work.retained_bytes=times(states,128);
    work.space();
    FourControl result;
    result.graph.adjacency.resize(states);
    result.histories.reserve(states);
    result.projection.reserve(states);
    result.branch.assign(count,std::numeric_limits<std::size_t>::max());
    for(std::size_t group=0;group<triple.graph.complex_cycles.size();++group)
        for(const auto node:triple.graph.complex_cycles[group])result.branch[node]=group;

    std::size_t arcs=0;
    for(std::size_t i=0;i<count;++i){
        std::optional<HistoryPath> prefix;
        for(std::size_t index=0;index<outgoing[i].size();++index){
            const auto j=outgoing[i][index],node=offset[i]+index;
            auto trace=triple.histories[i];
            trace.back()=triple.histories[j][2];
            result.histories.push_back(trace);
            result.projection.emplace_back(i,j);
            std::optional<HistoryPath> path;
            for(std::size_t k=0;k<outgoing[j].size();++k){
                const auto target=outgoing[j][k];
                if(result.relevant(i,j,target)){
                    if(!path){
                        if(!prefix)prefix=history_path(base,trace,3);
                        path=prefix;
                        append_history(*path,base.regions[trace.back()]);
                    }
                    if(!history_allows(base,*path,triple.histories[target][2],work))continue;
                }
                // Outside a branched SCC the old transitions are conservative.
                if(++arcs>max_arcs)return std::nullopt;
                work.retained_bytes=plus(work.retained_bytes,sizeof(std::size_t));
                mpz_setbit(result.graph.adjacency[node].v,static_cast<mp_bitcnt_t>(offset[j]+k));
            }
            work.space();
        }
    }
    graph_class(result.graph);
    return result;
}

bool four_terminal(const ControlReport& base,const FourControl& four,
                   const std::vector<std::size_t>& cycle,Work& work){
    const auto count=four.histories.size();
    for(std::size_t i=0;i<cycle.size();++i){
        const auto node=cycle[i],following=cycle[(i+1)%cycle.size()];
        const auto& edge=four.graph.adjacency[node];
        const auto projection=four.projection[node];
        std::optional<HistoryPath> path;
        for(auto alt=mpz_scan1(edge.v,0);alt<count;alt=mpz_scan1(edge.v,alt+1)){
            if(alt==following)continue;
            if(four.relevant(projection.first,projection.second,four.projection[alt].second))
                return false;
            if(!path)path=history_path(base,four.histories[node]);
            if(history_allows(base,*path,four.histories[alt].back(),work))return false;
        }
    }
    return true;
}

bool finish_pairs(ControlReport&report,const PairControl&pairs,bool partial){
    if(!pair_recipes(report,pairs,true,partial))return false;
    for(const auto&pair:pairs.histories)report.histories.push_back({pair.first,pair.second,0});
    report.depth=2;
    return true;
}

bool late_terminal_suffixes(ControlReport& report,const Vector& graph){
    const auto missing=report.recipes.size();
    std::vector<std::size_t> cycle_of(graph.size(),missing);
    for(std::size_t i=0;i<report.cycles.size();++i)
        for(auto node:report.cycles[i])cycle_of[node]=i;
    std::vector<bool> visited(graph.size());
    std::vector<std::size_t> pending;
    const auto edges=[&](std::size_t node,std::size_t except){
        for(auto j=mpz_scan1(graph[node].v,0);j<graph.size();j=mpz_scan1(graph[node].v,j+1))
            if(!visited[j]&&(except==missing||cycle_of[j]!=except)){
                visited[j]=true;
                pending.push_back(j);
            }
    };
    std::vector<std::size_t> symbolic;
    for(std::size_t i=0;i<report.recipes.size();++i){
        const auto& source=report.recipes[i];
        if(source.algebra_a||source.dominant)return false;
        if(source.terminal)continue;
        if(!source.affine_geometric&&!geometric_recipe(source))continue;
        symbolic.push_back(i);
        const Z* gain=nullptr;
        for(const auto& output:source.matrix){
            const auto form=std::find_if(source.forms.begin(),source.forms.end(),
                [&](const auto& v){return !ControlRowLess()(v,output)&&!ControlRowLess()(output,v);});
            if(form==source.forms.end())return false;
            const auto& clock=source.clocks[static_cast<std::size_t>(form-source.forms.begin())];
            const auto& growth=source.affine_geometric?clock.seconds:clock.drifts;
            if(mpz_cmp_ui(clock.factor.v,1)<=0||!std::any_of(growth.begin(),growth.end(),nz))continue;
            if(gain&&mpz_cmp(gain->v,clock.factor.v))return false;
            gain=&clock.factor;
        }
        for(auto node:report.cycles[i])edges(node,i);
    }
    bool sink=false;
    for(std::size_t at=0;at<pending.size();++at){
        const auto node=pending[at],id=cycle_of[node];
        if(id==missing){edges(node,missing);continue;}
        const auto& target=report.recipes[id];
        if(!target.terminal||target.quadratic||target.algebra_a||target.affine_geometric||target.dominant)return false;
        sink=true;
    }
    if(!sink)return false;
    for(auto i:symbolic)report.recipes[i].late_exit=true;
    return true;
}

std::vector<Face> invariant_faces(std::size_t width,const std::vector<pid_row>& program,
                                  std::size_t symbolic_work){
    std::vector<Face> candidates{mask_face(width,program)};
    if(auto face=symbolic_face(width,program,symbolic_work)){
        auto zeros=*face;
        for(std::size_t j=0;j<width;++j)if(zeros.second[j]>=0)zeros.second[j]=static_cast<long>(j);
        if(zeros.second!=candidates.back().second)candidates.push_back(std::move(zeros));
        if(face->second!=candidates.back().second)candidates.push_back(std::move(*face));
    }
    return candidates;
}
}

struct ControlScratch::Data {
    const std::vector<pid_row>* tape=nullptr;
    std::size_t width=0,bytes=0;
    std::optional<ControlReport> base;
    std::optional<PairControl> pairs;
    std::optional<TripleControl> triples;
    bool pair_declined=false,triple_declined=false;
    std::vector<Face> faces;
    std::size_t face_work=0;
    std::size_t face_bytes=0;
    std::array<std::optional<ControlReport>,3> face_reports;

    // Only immutable adjacency and histories are kept between candidates.
    // Refined recipes, GMP matrices and Fourier-Motzkin tables aren't copied.
    static constexpr std::size_t max_graph_bytes=96u<<10;
    static constexpr std::size_t max_report_bytes=256u<<10;

    static std::size_t report_cost(const ControlReport& report){
        if(!report.closed())return 1024;
        if(!report.flat()&&report.histories.empty()&&report.recipes.empty()){
            // The unrefined graph owns just the region forms and adjacency.
            // The classifier's peak also counts the eliminated cone tables.
            auto cost=plus(sizeof(report),times(report.regions.capacity(),sizeof(ControlRegion)));
            const auto add=[&](std::size_t bytes){cost=plus(cost,bytes);};
            const auto row=[&](const Vector& values){
                add(plus(rowbytes(values),times(values.capacity()-values.size(),sizeof(Z))));
            };
            add(times(report.names.capacity(),sizeof(std::size_t)));
            add(report.label.capacity());
            add(report.reason.capacity());
            row(report.adjacency);
            for(const auto& region:report.regions){
                add(times(region.matrix.capacity(),sizeof(Vector)));
                for(const auto& values:region.matrix)row(values);
                for(const auto& entry:region.cone.inequalities)row(entry.first);
                for(const auto& values:region.cone.equalities)row(values);
                for(const auto& values:region.postwrite)row(values);
                add(region.decisions.capacity());
                add(times(region.face_tests.capacity(),sizeof(ControlDecision)));
                for(const auto& decision:region.face_tests)row(decision.form);
            }
            for(const auto* groups:{&report.components,&report.cycles,&report.complex_cycles}){
                add(times(groups->capacity(),sizeof(groups->front())));
                for(const auto& group:*groups)add(times(group.capacity(),sizeof(std::size_t)));
            }
            for(const auto& counter:report.counters)add(plus(96,counter.first.capacity()));
            return cost;
        }
        const auto found=report.counters.find("peak_temp_bytes_bound");
        // The classifier's byte bound includes the retained rows and its
        // scratch. Large reports are allowed to die before another candidate.
        return found==report.counters.end()?max_report_bytes:found->second;
    }
    template<class Lift> bool remember(const Lift& lift){
        const auto& graph=lift.graph;
        auto cost=times(lift.histories.capacity(),sizeof(lift.histories.front()));
        cost=plus(cost,times(graph.adjacency.capacity(),sizeof(Z)));
        for(const auto& mask:graph.adjacency)
            cost=plus(cost,times(mpz_size(mask.v)+1,2*sizeof(mp_limb_t)));
        for(const auto* groups:{&graph.components,&graph.cycles,&graph.complex_cycles}){
            cost=plus(cost,times(groups->capacity(),sizeof(groups->front())));
            for(const auto& group:*groups)cost=plus(cost,times(group.capacity(),sizeof(group.front())));
        }
        if(cost>max_graph_bytes-bytes)return false;
        bytes+=cost;
        return true;
    }
};

ControlScratch::ControlScratch()=default;
ControlScratch::~ControlScratch()=default;

namespace {
ControlScratch::Data* scratch_for(ControlScratch* scratch,std::size_t width,
                                  const std::vector<pid_row>& tape){
    if(!scratch)return nullptr;
    if(!scratch->data||scratch->data->tape!=&tape||scratch->data->width!=width){
        scratch->data=std::make_unique<ControlScratch::Data>();
        scratch->data->tape=&tape;
        scratch->data->width=width;
    }
    return scratch->data.get();
}

const PairControl& pairs_for(const ControlReport& base,ControlScratch::Data* cache,
                             std::optional<PairControl>& local){
    if(cache){
        if(cache->pairs)return *cache->pairs;
        if(cache->pair_declined)throw Deferred("HISTORY_PAIR_BUDGET");
    }
    try{local.emplace(pair_control(base));}
    catch(const Deferred&){if(cache)cache->pair_declined=true;throw;}
    if(cache&&cache->remember(*local)){
        cache->pairs.emplace(std::move(*local));
        return *cache->pairs;
    }
    return *local;
}

const TripleControl* triples_for(const ControlReport& base,const PairControl& pairs,
                                 ControlScratch::Data* cache,std::optional<TripleControl>& local){
    if(cache){
        if(cache->triples)return &*cache->triples;
        if(cache->triple_declined)return nullptr;
    }
    try{local=triple_control(base,pairs);}
    catch(const Deferred&){if(cache)cache->triple_declined=true;throw;}
    if(!local){if(cache)cache->triple_declined=true;return nullptr;}
    if(cache&&cache->remember(*local)){
        cache->triples.emplace(std::move(*local));
        return &*cache->triples;
    }
    return &*local;
}

// When a lift loses admission, restore the original report in place so the
// following classifier can take it without copying its regions or GMP forms.
struct UnrefinedShape {
    std::string label;
    std::vector<std::vector<std::size_t>> cycles;
    void save(ControlReport& report){
        if(!label.empty())return;
        label=report.label;
        cycles=std::move(report.cycles);
    }
    void restore(ControlReport& report){
        if(label.empty())return;
        report.label=std::move(label);
        report.cycles=std::move(cycles);
        std::vector<ControlRecipe>().swap(report.recipes);
        std::vector<ControlHistory>().swap(report.histories);
        report.depth=1;
    }
};

auto control_profile(const ControlLimits& limits){
    return std::tie(limits.leaves,limits.queries,limits.pairs,limits.rows,limits.coefficient_bits,
                    limits.cells,limits.work,limits.cached_cones,limits.clock_bits,limits.bytes);
}

ControlReport invariant_control(std::size_t width,const std::vector<pid_row>& program,unsigned depth,
                                const ControlLimits& limits=ControlLimits(),bool composed=false,
                                ControlScratch::Data* cache=nullptr){
    std::vector<std::size_t> names;
    project(width,program,names); // validate the original roles before symbolic indexing
    const auto symbolic_cells=times(width,plus(width,program.size()));
    const auto symbolic_work=!composed||symbolic_cells<=limits.cells?limits.work:0;
    std::vector<Face> local;
    if(cache){
        if(cache->faces.empty()||cache->face_work!=symbolic_work){
            cache->faces=invariant_faces(width,program,symbolic_work);
            cache->face_work=symbolic_work;
            cache->face_bytes=0;
            for(auto& report:cache->face_reports)report.reset();
        }
    }else local=invariant_faces(width,program,symbolic_work);
    const auto& candidates=cache?cache->faces:local;
    for(std::size_t i=0;i<candidates.size();++i){
        const auto& candidate=candidates[i];
        std::set<long> seen;
        bool restricted=false;
        for(auto v:names){const auto rep=candidate.second[v];if(rep<0||!seen.insert(rep).second){restricted=true;break;}}
        if(!restricted)continue;
        try{
            auto* saved=cache?&cache->face_reports[i]:nullptr;
            if(saved&&*saved){
                cache->face_bytes-=ControlScratch::Data::report_cost(**saved);
                if(control_profile((*saved)->profile)!=control_profile(limits))saved->reset();
            }
            auto report=saved&&*saved?std::move(**saved):
                classify_control_impl(width,program,limits,false,true,&candidate.second);
            if(saved)saved->reset();
            const auto keep=[&]{
                if(!saved||composed)return;
                const auto cost=ControlScratch::Data::report_cost(report);
                if(cost<=ControlScratch::Data::max_report_bytes-cache->face_bytes){
                    cache->face_bytes+=cost;
                    saved->emplace(std::move(report));
                }
            };
            if(!report.closed()){
                keep();
                continue;
            }
            const bool original_flat=report.flat();
            if(!report.flat()){
                if(depth==1)continue;
                auto pairs=pair_control(report);
                if(pairs.graph.flat()){
                    if(depth==3||!finish_pairs(report,pairs,composed))continue;
                }else if(!composed||depth==2||!triples(report,pairs)){
                    keep();
                    continue;
                }
            }
            if(depth&&depth!=report.depth)continue;
            if(const auto kind=next_kind(report,2,composed)){
                report.stage=2;report.kind=kind;report.prefix=candidate.first;
                return report;
            }
            // A composed face can use readers not admitted by Next. Share
            // only the unchanged candidate, with its original limits.
            if(original_flat)keep();
        }catch(const Deferred&){}
    }
    return {};
}
}

void keep_unrefined_control(std::size_t width,const std::vector<pid_row>& program,
                            ControlScratch* scratch,ControlReport&& report){
    if(!report.closed()||report.flat()||!report.histories.empty()||!report.recipes.empty())return;
    // Ordinary and extended classification build the same geometry before recipes.
    if(scratch_for(scratch,width,program))keep_extended_control(scratch,std::move(report));
}

ControlReport take_extended_control(std::size_t width,const std::vector<pid_row>& program,ControlScratch* scratch){
    auto* cache=scratch_for(scratch,width,program);
    if(!cache||!cache->base)return classify_extended_control(width,program);
    auto report=std::move(*cache->base);
    cache->base.reset();
    return report;
}

void keep_extended_control(ControlScratch* scratch,ControlReport&& report){
    if(scratch&&scratch->data&&ControlScratch::Data::report_cost(report)<=ControlScratch::Data::max_report_bytes)
        scratch->data->base.emplace(std::move(report));
}

std::vector<std::pair<std::size_t,std::size_t>> refine_control_pairs(ControlReport& base,bool extended,
                                                                    ControlScratch* scratch){
    if(!base.closed()||base.flat())return {};
    try{
        std::optional<PairControl> local;
        const auto& pairs=pairs_for(base,scratch?scratch->data.get():nullptr,local);
        if(pair_recipes(base,pairs,extended,false))return pairs.histories;
    }catch(const Deferred&){}
    return {};
}

ControlReport classify_composed_face(std::size_t width,const std::vector<pid_row>&program,
                                     const ControlLimits&limits,ControlScratch* scratch){
    if(width>64||program.empty()||!limits.leaves||!limits.cells||!limits.bytes||
       times(width+1,program.size())>limits.work)return {};
    return invariant_control(width,program,0,limits,true,scratch_for(scratch,width,program));
}

namespace {
bool history_four(ControlReport& report,ControlScratch::Data* cache){
    if(!report.closed()||report.flat()||report.face||report.depth!=1||
       report.stage||report.prefix||!report.histories.empty())return false;
    const auto limits=report.profile;
    try{
        std::optional<PairControl> local_pairs;
        const auto& pairs=pairs_for(report,cache,local_pairs);
        if(pairs.graph.flat())return false;
        std::optional<TripleControl> local_triples;
        const auto* triple=triples_for(report,pairs,cache,local_triples);
        if(!triple||triple->graph.flat())return false;
        auto four=four_control(report,*triple);
        if(!four||!four->graph.flat())return false;
        Work readers(limits),exits(limits);
        for(const auto& cycle:four->graph.cycles){
            std::vector<std::size_t> policies;
            policies.reserve(cycle.size());
            for(const auto node:cycle)policies.push_back(four->histories[node].back());
            auto proved=recipe(report.regions,policies,readers,true);
            proved.terminal=proved.admitted&&geometric_recipe(proved)&&four_terminal(report,*four,cycle,exits);
            report.recipes.push_back(std::move(proved));
        }
        if(const auto kind=next_kind(report,4,true,true)){
            report.label=std::move(four->graph.label);
            report.cycles=std::move(four->graph.cycles);
            report.histories=std::move(four->histories);
            report.depth=report.stage=4;
            report.kind=kind;
            return true;
        }
    }catch(const Deferred&){}
    report.recipes.clear(); // The original nonflat report has no recipes.
    return false;
}
}

ControlReport classify_history_four(std::size_t width,const std::vector<pid_row>& program,
                                    const ControlLimits& limits){
    if(width>64||program.empty())return {};
    auto report=classify_control_impl(width,program,limits,false,true);
    return history_four(report,nullptr)?std::move(report):ControlReport{};
}

ControlReport classify_history_four(std::size_t width,const std::vector<pid_row>& program,
                                    ControlScratch* scratch){
    if(width>64||program.empty())return {};
    auto report=take_extended_control(width,program,scratch);
    if(history_four(report,scratch?scratch->data.get():nullptr))return report;
    keep_extended_control(scratch,std::move(report));
    return {};
}

ControlReport classify_next_control(std::size_t width,const std::vector<pid_row>&program,
                                    unsigned stage,unsigned depth,ControlScratch* scratch){
    if(width>64||stage>next_stages||depth>3)return {};
    if(stage==2)return depth==3?ControlReport():invariant_control(width,program,depth,ControlLimits(),false,
                                                                 scratch_for(scratch,width,program));
    auto report=take_extended_control(width,program,scratch);
    auto* cache=scratch?scratch->data.get():nullptr;
    UnrefinedShape original;
    std::optional<PairControl> local_pairs;
    const PairControl* pairs=nullptr;
    if(report.closed()&&!report.flat()){
        try{pairs=&pairs_for(report,cache,local_pairs);}catch(const Deferred&){}
        if(pairs&&pairs->graph.flat()&&stage!=4){
            if(cache)original.save(report);
            try{finish_pairs(report,*pairs,true);}catch(const Deferred&){}
        }
    }
    if((!stage||stage==1)&&(!depth||depth==report.depth)&&report.flat()){
        try{if(const auto kind=next_kind(report,1)){report.stage=1;report.kind=kind;return report;}}catch(const Deferred&){}
    }
    if(!stage&&depth!=3){
        auto face=invariant_control(width,program,depth,ControlLimits(),false,cache);
        if(face.stage)return face;
    }
    if((!stage||stage==3)&&(!depth||depth==report.depth)&&report.flat()){
        try{if(const auto kind=next_kind(report,3)){report.stage=3;report.kind=kind;return report;}}catch(const Deferred&){}
    }
    if((!stage||stage>=4)&&(!depth||depth==3)&&pairs&&!pairs->graph.flat()){
        try{
            std::optional<TripleControl> local_triples;
            const auto* triple=triples_for(report,*pairs,cache,local_triples);
            if(cache&&triple&&triple->graph.flat())original.save(report);
            if(triple&&triple_recipes(report,*triple)&&(!stage||stage==4))if(const auto kind=next_kind(report,4)){
                report.stage=4;report.kind=kind;return report;
            }
        }catch(const Deferred&){}
    }
    if((!depth||depth==report.depth)&&report.flat())for(unsigned choice=5;choice<=next_stages;++choice){
        if(stage&&stage!=choice)continue;
        try{if(const auto kind=next_kind(report,choice)){report.stage=choice;report.kind=kind;return report;}}catch(const Deferred&){}
    }
    original.restore(report);
    keep_extended_control(scratch,std::move(report));
    return {};
}

ControlReport classify_next_control(std::size_t width,const std::vector<pid_row>&program,
                                    unsigned stage,unsigned depth){
    return classify_next_control(width,program,stage,depth,nullptr);
}

ControlReport classify_late_control(std::size_t width,const std::vector<pid_row>& program,ControlScratch* scratch){
    if(width>16||program.empty()||program.size()>32)return {};
    auto report=take_extended_control(width,program,scratch);
    if(!report.closed())return {};
    try{
        const auto* graph=&report.adjacency;
        auto* cache=scratch?scratch->data.get():nullptr;
        std::optional<PairControl> local_pairs;
        std::optional<TripleControl> local_triples;
        if(!report.flat()){
            const auto& pairs=pairs_for(report,cache,local_pairs);
            if(pairs.graph.flat()){
                if(!finish_pairs(report,pairs,true))return {};
                graph=&pairs.graph.adjacency;
            }else{
                const auto* triple=triples_for(report,pairs,cache,local_triples);
                if(!triple||!triple_recipes(report,*triple))return {};
                graph=&triple->graph.adjacency;
            }
        }
        if(next_kind(report,5,true,false,true)){
            report.stage=5;
            report.kind=3;
            report.late_universal=late_terminal_suffixes(report,graph->empty()?report.adjacency:*graph);
            return report;
        }
    }catch(const Deferred&){}
    return {};
}
