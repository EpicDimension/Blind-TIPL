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
    return work.feasible(cone)!=0;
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

bool geometric_recipe(const ControlRecipe&recipe){
    return !recipe.quadratic&&std::any_of(recipe.clocks.begin(),recipe.clocks.end(),
        [](const auto&clock){return mpz_cmp_ui(clock.factor.v,1)>0;});
}

unsigned next_kind(ControlReport&report,unsigned stage){
    bool quadratic=false,geometric=false,crossing=false,algebra=false;
    Work work(report.profile);
    for(auto&recipe:report.recipes){
        if(!recipe.admitted){
            if(stage!=3||!algebraic_recipe(recipe,work))return 0;
            algebra=true;
        }else if(geometric_recipe(recipe)){
            geometric=true;
            if(!recipe.terminal){
                crossing=true;
                if(stage==1){if(!early_geometric(report,recipe,work))return 0;}
                else if(stage!=3||!stationary_affine_guards(recipe))return 0;
            }
        }
        quadratic|=recipe.quadratic;
    }
    if((stage==1&&!crossing)||(stage==3&&!algebra))return 0;
    return geometric||algebra?3:quadratic?2:1;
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

std::optional<Face> symbolic_face(std::size_t width,const std::vector<pid_row>&program){
    const auto size=plus(width,program.size());
    if(times(times(size,program.size()),width+1)>ControlLimits().work)return std::nullopt;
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

bool triples(ControlReport&base,const PairControl&pairs){
    constexpr std::size_t max_triples=1536,max_arcs=131072;
    const auto count=pairs.histories.size();
    std::vector<std::vector<std::size_t>> outgoing(count);
    std::vector<std::size_t> offset(count+1);
    for(std::size_t i=0;i<count;++i){
        const auto&row=pairs.graph.adjacency[i];
        for(auto j=mpz_scan1(row.v,0);j<count;j=mpz_scan1(row.v,j+1))outgoing[i].push_back(j);
        offset[i+1]=offset[i]+outgoing[i].size();
        if(offset[i+1]>max_triples)return false;
    }
    ControlReport lifted;
    lifted.adjacency.resize(offset.back());
    std::vector<std::array<std::size_t,3>> history;
    history.reserve(offset.back());
    Work work(base.profile);
    work.retained_bytes=times(offset.back(),64);
    std::size_t arcs=0;
    for(std::size_t i=0;i<count;++i){
        if(outgoing[i].empty())continue;
        const auto a=pairs.histories[i].first,b=pairs.histories[i].second;
        auto prefix=base.regions[a].cone;
        if(!append_region(prefix,base.regions[b],base.regions[a].matrix))return false;
        const auto second=matmul(base.regions[b].matrix,base.regions[a].matrix);
        for(std::size_t index=0;index<outgoing[i].size();++index){
            const auto j=outgoing[i][index],c=pairs.histories[j].second;
            history.push_back({a,b,c});
            auto cone=prefix;
            if(!append_region(cone,base.regions[c],second))return false;
            const auto third=matmul(base.regions[c].matrix,second);
            for(std::size_t k=0;k<outgoing[j].size();++k){
                auto step=cone;
                const auto d=pairs.histories[outgoing[j][k]].second;
                if(append_region(step,base.regions[d],third)&&work.feasible(step)!=0){
                    if(++arcs>max_arcs)return false;
                    work.retained_bytes=plus(work.retained_bytes,sizeof(std::size_t));
                    mpz_setbit(lifted.adjacency[offset[i]+index].v,static_cast<mp_bitcnt_t>(offset[j]+k));
                }
            }
        }
    }
    graph_class(lifted);
    if(!lifted.flat())return false;
    Work clocks(base.profile);
    for(const auto&cycle:lifted.cycles){
        std::vector<std::size_t> policies;
        for(auto id:cycle)policies.push_back(history[id][2]);
        auto proved=recipe(base.regions,policies,clocks,true);
        if(!proved.admitted)return false;
        proved.terminal=terminal_cycle(lifted.adjacency,cycle);
        lifted.recipes.push_back(std::move(proved));
    }
    base.label=std::move(lifted.label);
    base.cycles=std::move(lifted.cycles);
    base.recipes=std::move(lifted.recipes);
    base.histories=std::move(history);
    base.depth=3;
    return true;
}

bool finish_pairs(ControlReport&report,PairControl&pairs,bool partial){
    if(!pair_recipes(report,pairs,true,partial))return false;
    for(const auto&pair:pairs.histories)report.histories.push_back({pair.first,pair.second,0});
    report.depth=2;
    return true;
}

ControlReport invariant_control(std::size_t width,const std::vector<pid_row>&program,unsigned depth){
    std::vector<std::size_t> names;
    project(width,program,names); // validate the original roles before symbolic indexing
    std::vector<Face> candidates{mask_face(width,program)};
    if(auto face=symbolic_face(width,program)){
        auto zeros=*face;
        for(std::size_t j=0;j<width;++j)if(zeros.second[j]>=0)zeros.second[j]=static_cast<long>(j);
        if(zeros.second!=candidates.back().second)candidates.push_back(std::move(zeros));
        if(face->second!=candidates.back().second)candidates.push_back(std::move(*face));
    }
    for(const auto&candidate:candidates){
        std::set<long> seen;
        bool restricted=false;
        for(auto v:names){const auto rep=candidate.second[v];if(rep<0||!seen.insert(rep).second){restricted=true;break;}}
        if(!restricted)continue;
        try{
            auto report=classify_control_impl(width,program,ControlLimits(),false,true,&candidate.second);
            if(!report.closed())continue;
            const unsigned actual=report.flat()?1u:2u;
            if(depth&&depth!=actual)continue;
            if(!report.flat()){
                auto pairs=pair_control(report);
                if(!finish_pairs(report,pairs,false))continue;
            }
            if(const auto kind=next_kind(report,2)){
                report.stage=2;report.kind=kind;report.prefix=candidate.first;
                return report;
            }
        }catch(const Deferred&){}
    }
    return {};
}
}

ControlReport classify_next_control(std::size_t width,const std::vector<pid_row>&program,
                                    unsigned stage,unsigned depth){
    if(width>64||stage>4||depth>3)return {};
    if(stage==2)return depth==3?ControlReport():invariant_control(width,program,depth);
    auto report=classify_extended_control(width,program);
    std::optional<PairControl> pairs;
    if(report.closed()&&!report.flat()){
        try{pairs=pair_control(report);}catch(const Deferred&){}
        if(pairs&&pairs->graph.flat()&&stage!=4){
            try{finish_pairs(report,*pairs,true);}catch(const Deferred&){}
        }
    }
    if((!stage||stage==1)&&(!depth||depth==report.depth)&&report.flat()){
        try{if(const auto kind=next_kind(report,1)){report.stage=1;report.kind=kind;return report;}}catch(const Deferred&){}
    }
    if(!stage&&depth!=3){
        auto face=invariant_control(width,program,depth);
        if(face.stage)return face;
    }
    if((!stage||stage==3)&&(!depth||depth==report.depth)&&report.flat()){
        try{if(const auto kind=next_kind(report,3)){report.stage=3;report.kind=kind;return report;}}catch(const Deferred&){}
    }
    if((!stage||stage==4)&&(!depth||depth==3)&&pairs&&!pairs->graph.flat()){
        try{if(triples(report,*pairs))if(const auto kind=next_kind(report,4)){
            report.stage=4;report.kind=kind;return report;
        }}catch(const Deferred&){}
    }
    return {};
}
