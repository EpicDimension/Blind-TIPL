/* Internal all-input flat-control executor. Included after the calendar
   helpers inside l0_generic.cpp's anonymous namespace. */
struct FlatCycle {
    std::vector<std::size_t> nodes;
    std::vector<std::vector<unsigned char>> policies;
    CalWord word;
    std::vector<std::vector<std::optional<std::size_t>>> stops;
};
struct FlatCooked {
    std::size_t width=0;
    std::vector<pid_row> original,projected;
    d0::l0::ControlReport control;
    std::vector<std::vector<unsigned char>> policies;
    std::vector<std::size_t> local;
    std::vector<unsigned char> consumed,written;
    std::vector<FlatCycle> cycles;
    std::vector<std::size_t> node_cycles;
    std::vector<BinaryNode> nodes;
    std::ptrdiff_t root=0;
    std::map<std::pair<unsigned,std::size_t>,Dense> full;
    Z scalar_negative,cycle_negative;
    d0::l0::Limits limits;
    std::size_t retained_bytes=0;
};
CalWord compile_policies(std::size_t width,const std::vector<pid_row>&rows,
                        const std::vector<std::vector<unsigned char>>&policies){
    CalWord out;auto&matrix=out.matrix.stage();out.width=width;out.phases=policies.size();matrix=identity(width+1);
    auto relative=identity(width+1);
    std::map<std::string,std::size_t> readers;
    auto reader=[&](const Vector&form){auto key=wire_form(form);auto old=readers.find(key);if(old!=readers.end())return old->second;
        auto index=out.forms.size();out.forms.push_back(form);readers.emplace(std::move(key),index);return index;};
    for(std::size_t phase=0;phase<policies.size();++phase){
        if(phase)for(std::size_t i=0;i<=width;++i)for(std::size_t j=0;j<=width;++j)mpz_set_ui(relative[i][j].v,i==j?1:0);
        std::size_t cursor=0;
        auto choose=[&](const Vector&form){if(is_zero(form))return false;
            if(cursor==policies[phase].size()||policies[phase][cursor]>1)throw std::invalid_argument("invalid original flat policy");
            return policies[phase][cursor++]!=0;};
        for(std::size_t pc=0;pc<rows.size();++pc){const auto&r=rows[pc];CalAction action;action.phase=phase;action.pc=pc;
            bool dead=false;for(unsigned j=0;j<r.size[0];++j)dead|=is_zero(relative[r.variable[0][j]]);
            if(dead){out.actions.push_back(std::move(action));continue;}
            action.enabled=true;
            for(unsigned j=0;j<r.size[1];++j){auto variable=r.variable[1][j];auto positive=choose(relative[variable]);
                action.guards.push_back({variable,reader(matrix[variable]),positive});if(!positive){action.enabled=false;break;}}
            if(action.enabled){auto source=r.variable[0][0];
                if(r.size[0]==2){auto other=r.variable[0][1];const auto right=choose(subtract(relative[source],relative[other]));
                    action.comparison=reader(subtract(matrix[source],matrix[other]));action.left=!right;if(right)source=other;}
                transfer_form(matrix,r,source);transfer_form(relative,r,source);
                for(unsigned j=0;j<r.size[2];++j){auto variable=r.variable[2][j];
                    auto above=matrix[variable];mpz_sub_ui(above.back().v,above.back().v,1);
                    action.promotions.emplace_back(variable,reader(above));}
            }out.actions.push_back(std::move(action));
        }
        if(cursor!=policies[phase].size())throw std::invalid_argument("extra original flat decisions");out.stops.push_back(std::nullopt);
    }return out;
}
std::shared_ptr<FlatCooked> cook_flat(std::size_t width,const std::vector<pid_row>&original,
                                    d0::l0::ControlReport report,const d0::l0::Limits&limits){
    if(!report.flat()||!report.all_clocks())return {};
    // Full-state replay also uses the original coordinate space. Its dense
    // recipe must fit before any identity or product is allocated.
    if(width==std::numeric_limits<std::size_t>::max())return {};
    const auto full_width=width+1;
    if(full_width>report.profile.cells/full_width)return {};
    std::size_t phases=1;for(const auto&recipe:report.recipes)phases=std::max(phases,recipe.nodes.size()*recipe.period);
    if(phases>report.profile.work/full_width/full_width/full_width||
       original.size()>report.profile.work/full_width/phases)return {};
    const auto coefficient=1+2*original.size()*phases;
    const auto temporary=3*full_width*(80+8*full_width+full_width*(32+(coefficient+7)/8));
    if(temporary>report.profile.bytes||report.regions.size()+report.recipes.size()>
       report.profile.cells/full_width/full_width)return {};
    auto out=std::make_shared<FlatCooked>();out->width=width;out->original=original;out->limits=limits;
    out->control=std::move(report);auto&control=out->control;const auto n=control.names.size();
    const auto missing=std::numeric_limits<std::size_t>::max();out->local.assign(width,missing);out->written.resize(width);
    for(std::size_t j=0;j<n;++j)out->local[control.names[j]]=j;out->consumed.resize(n);
    for(const auto&r:original){pid_row local{};
        for(unsigned role=0;role<3;++role)for(unsigned j=0;j<r.size[role];++j){auto variable=r.variable[role][j];
            if(role!=1)out->written[variable]=1;
            if(out->local[variable]!=missing)local.variable[role][local.size[role]++]=static_cast<unsigned long>(out->local[variable]);}
        for(unsigned j=0;j<local.size[0];++j)out->consumed[local.variable[0][j]]=1;out->projected.push_back(local);
    }
    out->node_cycles.assign(control.regions.size(),missing);
    for(std::size_t index=0;index<control.regions.size();++index){
        const auto&region=control.regions[index];auto leaf=compile_region(n,out->projected,nullptr,&region.decisions);
        if(leaf.matrix.size()!=region.matrix.size())throw std::logic_error("flat core width differs");
        for(std::size_t j=0;j<n;++j)if(!same_vector(leaf.matrix[j],region.matrix[j]))throw std::logic_error("flat core operator differs");
        auto link=out->root;std::ptrdiff_t parent=-1;bool branch=false;std::size_t prefix=0;
        while(link>0){if(prefix==leaf.predicates.size())throw std::logic_error("flat duplicate decision leaf");
            auto&node=out->nodes[static_cast<std::size_t>(link-1)];const auto&p=leaf.predicates[prefix++];
            if(!same_vector(node.form,p.form))throw std::logic_error("flat decision partition differs");
            parent=link-1;branch=p.positive;link=node.child[branch?1:0];}
        if(link<0)throw std::logic_error("flat decision leaf overlaps");
        auto end=-static_cast<std::ptrdiff_t>(index)-2;
        for(std::size_t j=leaf.predicates.size();j>prefix;--j){const auto&p=leaf.predicates[j-1];BinaryNode node;node.form=p.form;node.child[p.positive?1:0]=end;out->nodes.push_back(std::move(node));end=static_cast<std::ptrdiff_t>(out->nodes.size());}
        if(parent<0)out->root=end;else out->nodes[static_cast<std::size_t>(parent)].child[branch?1:0]=end;
    }
    for(const auto&recipe:control.recipes){
        std::vector<std::vector<unsigned char>> policies;
        for(std::size_t q=0;q<recipe.period;++q)for(auto node:recipe.nodes)policies.push_back(control.regions[node].decisions);
        auto word=compile_policies(n,out->projected,policies);
        FlatCycle cycle{recipe.nodes,std::move(policies),std::move(word),{}};
        cycle.stops.resize(n);
        std::map<std::string,std::size_t> forms;for(std::size_t j=0;j<cycle.word.forms.size();++j)forms.emplace(wire_form(cycle.word.forms[j]),j);
        auto prefix=identity(n);
        for(std::size_t q=0;q<recipe.period;++q)for(auto node:recipe.nodes){Dense next;for(const auto&row:control.regions[node].matrix)next.push_back(rowmul(row,prefix));prefix=std::move(next);
            for(std::size_t variable=0;variable<n;++variable){auto form=prefix[variable];form.emplace_back();auto key=wire_form(form);auto old=forms.find(key);std::size_t id;
                if(old!=forms.end())id=old->second;else{id=cycle.word.forms.size();cycle.word.forms.push_back(std::move(form));forms.emplace(std::move(key),id);}
                cycle.stops[variable].push_back(id);}
        }
        prepare_cal(cycle.word,limits.coefficient_bits);
        if(!cycle.word.proved||std::any_of(cycle.word.outputs.begin(),cycle.word.outputs.end(),[](const auto&clock){return !clock;}))return {};
        auto id=out->cycles.size();for(auto node:cycle.nodes)out->node_cycles[node]=id;out->cycles.push_back(std::move(cycle));
    }
    // The all-input graph proves admission once. Its dense matrices, cones and
    // diagnostic copies are no longer needed after the executable trie and
    // calendars exist. Persist original policies, rather than retaining proof
    // construction workspace for every hot word.
    out->policies.reserve(control.regions.size());
    for(auto&region:control.regions)out->policies.push_back(std::move(region.decisions));
    std::vector<d0::l0::ControlRegion>().swap(control.regions);
    d0::Vector().swap(control.adjacency);
    std::vector<std::vector<std::size_t>>().swap(control.components);
    std::vector<std::vector<std::size_t>>().swap(control.cycles);
    std::vector<std::vector<std::size_t>>().swap(control.complex_cycles);
    std::vector<d0::l0::ControlRecipe>().swap(control.recipes);
    control.counters.clear();
    out->retained_bytes=1024+sizeof(pid_row)*(out->original.size()+out->projected.size())+128*out->nodes.size()+
        8*(control.names.size()+out->local.size()+out->node_cycles.size())+out->consumed.size()+out->written.size();
    for(const auto&policy:out->policies)out->retained_bytes+=64+policy.size();
    for(const auto&node:out->nodes)out->retained_bytes+=form_cost(node.form);
    for(const auto&cycle:out->cycles){out->retained_bytes+=calendar_record_cost(cycle.word)+64+8*cycle.nodes.size();
        for(const auto&policy:cycle.policies)out->retained_bytes+=64+policy.size();
        for(const auto&readers:cycle.stops)out->retained_bytes+=64+sizeof(std::optional<std::size_t>)*readers.size();}
    return out;
}
std::size_t flat_find(const FlatCooked&plan,const Vector&values,const Z&mask,const Z&cap){
    Vector witness;const auto*input=&values;if(nonzero(mask)){witness=values;input=&witness;for(std::size_t i=0;i<witness.size();++i)if(bit(mask,i)){witness[i]=cap;mpz_add_ui(witness[i].v,witness[i].v,1);}}
    auto link=plan.root;while(link>0){const auto&node=plan.nodes[static_cast<std::size_t>(link-1)];link=node.child[dot_sign(node.form,*input)>0?1:0];}
    if(link>=-1)throw std::logic_error("flat input entered an infeasible original policy");return static_cast<std::size_t>(-link-2);
}
#include "l0_direct_detail.hpp"
struct FlatRun {Vector values;Z mask,steps;bool terminated=false,never=false;std::vector<NumericRecipe> recipes;};
FlatRun flat_run(FlatCooked&plan,const Vector&input,mpz_srcptr horizon,std::optional<std::size_t>stop,
                 const Z&cap,bool core,bool global,bool details,d0::l0::Statistics&stats,
                 const OrbitReserve&reserve,std::size_t& revision){
    FlatRun out;const auto n=plan.control.names.size(),missing=std::numeric_limits<std::size_t>::max();const bool direct=flat_direct_selected(plan,input,horizon);
    out.values.reserve(n);for(std::size_t j=0;j<n;++j){out.values.push_back(input[plan.control.names[j]]);
        if(!direct&&((core&&!plan.consumed[j]&&nonzero(out.values.back()))||(!core&&mpz_cmp(out.values.back().v,cap.v)>0))){bit_set(out.mask,j);mpz_set_ui(out.values.back().v,0);}}
    const auto local_stop=stop&&plan.local[*stop]!=missing?std::optional<std::size_t>(plan.local[*stop]):std::nullopt;
    out.never=stop&&!local_stop;Z remaining;mpz_set(remaining.v,horizon);
    auto canonical=[&](){if(core)for(std::size_t j=0;j<n;++j)if(!plan.consumed[j]&&nonzero(out.values[j])){bit_set(out.mask,j);mpz_set_ui(out.values[j].v,0);}};
    struct DeferredRecipe {unsigned kind;std::size_t index;Z count;};
    std::vector<DeferredRecipe> deferred;
    auto push=[&](const Z&count,unsigned kind,std::size_t index){
        if(!details||!nonzero(count))return;
        if(!deferred.empty()&&deferred.back().kind==kind&&deferred.back().index==index)
            mpz_add(deferred.back().count.v,deferred.back().count.v,count.v);
        else deferred.push_back({kind,index,count});
    };
    auto scalar=[&](){auto node=flat_find(plan,out.values,out.mask,cap);push(Z(1),0,node);
        if(direct){flat_numeric_pass(plan.projected,out.values,stats);mpz_add_ui(out.steps.v,out.steps.v,1);mpz_sub_ui(remaining.v,remaining.v,1);return local_stop&&!nonzero(out.values[*local_stop]);}
        for(const auto&r:plan.projected){++stats.row_visits;bool enabled=true;for(unsigned j=0;j<r.size[1];++j){auto v=r.variable[1][j];if(!bit(out.mask,v)&&!nonzero(out.values[v])){enabled=false;break;}}if(!enabled)continue;
            auto a=r.variable[0][0];Z q;bool qbig=false;
            if(r.size[0]==1){qbig=bit(out.mask,a);if(!qbig)q=out.values[a];bit_clear(out.mask,a);mpz_set_ui(out.values[a].v,0);}
            else{auto b=r.variable[0][1];if(bit(out.mask,a)&&bit(out.mask,b))throw std::logic_error("flat finite flow has two BIG delta banks");auto selected=bit(out.mask,a)?b:bit(out.mask,b)?a:mpz_cmp(out.values[a].v,out.values[b].v)<=0?a:b;q=out.values[selected];if(!bit(out.mask,a))mpz_sub(out.values[a].v,out.values[a].v,q.v);if(!bit(out.mask,b))mpz_sub(out.values[b].v,out.values[b].v,q.v);}
            for(unsigned j=0;j<r.size[2];++j){auto v=r.variable[2][j];if(bit(out.mask,v))continue;if(qbig||(core&&!plan.consumed[v]&&nonzero(q))){bit_set(out.mask,v);mpz_set_ui(out.values[v].v,0);continue;}
                mpz_add(out.values[v].v,out.values[v].v,q.v);if(mpz_cmp(out.values[v].v,cap.v)>0){bit_set(out.mask,v);mpz_set_ui(out.values[v].v,0);}}
        }canonical();mpz_add_ui(out.steps.v,out.steps.v,1);mpz_sub_ui(remaining.v,remaining.v,1);++stats.bounded_passes;
        return local_stop&&!bit(out.mask,*local_stop)&&!nonzero(out.values[*local_stop]);};
    while(nonzero(remaining)){const auto node=flat_find(plan,out.values,out.mask,cap),cycle_id=plan.node_cycles[node];
        if(cycle_id==missing||node!=plan.cycles[cycle_id].nodes.front()||mpz_cmp_ui(remaining.v,static_cast<unsigned long>(plan.cycles[cycle_id].word.phases))<0){if(scalar()){out.terminated=true;break;}continue;}
        if(direct){auto advance=flat_direct_jump(plan.cycles[cycle_id],out.values,mpz_get_ui(remaining.v),local_stop,details);if(advance.finished){out.never=true;mpz_set(out.steps.v,horizon);mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,remaining.v);return out;}
            if(nonzero(advance.words)){const auto phases=static_cast<unsigned long>(plan.cycles[cycle_id].word.phases);Z passes;mpz_mul_ui(passes.v,advance.words.v,phases);mpz_add(out.steps.v,out.steps.v,passes.v);mpz_sub(remaining.v,remaining.v,passes.v);mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,passes.v);push(advance.words,1,cycle_id);if(advance.permanent&&local_stop)out.never=true;}
            if(advance.stop_phase&&nonzero(advance.words)&&flat_find(plan,out.values,out.mask,cap)==node)
                advance.critical=advance.stop_phase;
            if(advance.critical){for(std::size_t phase=0;phase<=*advance.critical;++phase)if(scalar()){out.terminated=true;break;}}
            else if(!nonzero(advance.words)&&scalar())out.terminated=true;
            if(out.terminated)break;continue;
        }
        auto&cycle=plan.cycles[cycle_id];auto&word=cycle.word;word.stop=local_stop;
        if(local_stop)word.stops=cycle.stops[*local_stop];else word.stops.assign(word.phases,std::nullopt);
        auto before=out.values;auto before_mask=out.mask;Vector synthetic=out.values;synthetic.push_back(cap);Z count;mpz_fdiv_q_ui(count.v,remaining.v,static_cast<unsigned long>(word.phases));
        // Fixed policies are shared between STOP variables, but event payloads
        // include STOP; use query-local Brent rather than cross-STOP graphs.
        const OrbitReserve no_cache=[](std::size_t,std::size_t){return false;};
        auto answer=calendar(word,plan.projected,synthetic,out.mask,count,local_stop,no_cache,0);
        if(!answer.valid)throw std::logic_error("flat complete calendar lost its proof");stats.calendar_steps+=answer.operations;
        if(nonzero(answer.words)){out.values=recover_cal(word,synthetic,answer.words,answer.mask,cap);out.mask=std::move(answer.mask);canonical();
            Z passes;mpz_mul_ui(passes.v,answer.words.v,static_cast<unsigned long>(word.phases));mpz_add(out.steps.v,out.steps.v,passes.v);mpz_sub(remaining.v,remaining.v,passes.v);mpz_add(stats.jumped_passes.v,stats.jumped_passes.v,passes.v);
            push(answer.words,1,cycle_id);
            bool exact_core=true;for(std::size_t j=0;j<n;++j)if(plan.consumed[j]&&bit(out.mask,j)){exact_core=false;break;}
            if(!answer.terminal&&local_stop&&(global||exact_core)&&equal(before_mask,out.mask)&&same_vector(before,out.values))out.never=true;
        }
        if(answer.terminal){for(std::size_t phase=0;phase<=answer.terminal->phase;++phase)if(scalar()){out.terminated=true;break;}if(out.terminated)break;}
        else while(nonzero(remaining)){if(scalar()){out.terminated=true;break;}}if(out.terminated)break;
    }
    // Scatter the abstract control core. Untouched observer coordinates remain
    // exact; written observers are recovered by the full original recipes.
    Vector full=input;Z full_mask;for(std::size_t j=0;j<plan.width;++j)if(plan.written[j]&&plan.local[j]==missing){bit_set(full_mask,j);mpz_set_ui(full[j].v,0);}
    for(std::size_t j=0;j<n;++j){const auto variable=plan.control.names[j];full[variable]=std::move(out.values[j]);if(bit(out.mask,j))bit_set(full_mask,variable);}
    // Exact finite final digits already contain the complete answer. Full
    // signed matrices are needed only for BIG survivors or written observers.
    if(nonzero(full_mask))for(const auto&step:deferred){
        const auto key=std::make_pair(step.kind,step.index);auto hit=plan.full.find(key);Dense matrix;
        if(hit==plan.full.end()){
            const auto policies=step.kind?plan.cycles[step.index].policies:
                std::vector<std::vector<unsigned char>>{plan.policies[step.index]};
            auto compiled=compile_policies(plan.width,plan.original,policies);matrix=compiled.matrix.release();
            std::size_t bytes=128;for(const auto&r:matrix)bytes+=form_cost(r);
            auto&declined=step.kind?plan.cycle_negative:plan.scalar_negative;
            if(!bit(declined,step.index)){
                ++revision;
                if(reserve&&reserve(0,bytes)){plan.retained_bytes+=bytes;hit=plan.full.emplace(key,matrix).first;}
                else bit_set(declined,step.index);
            }
        }
        out.recipes.push_back({hit==plan.full.end()?matrix:hit->second,step.count});
    }
    out.values=std::move(full);out.mask=std::move(full_mask);return out;
}
