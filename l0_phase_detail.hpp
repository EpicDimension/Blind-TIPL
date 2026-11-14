/* Included in the generic evaluator after the exact bounded integer search. */
struct PhaseLayout {
    std::size_t prefix=0;
    std::uint64_t core=0;
    std::vector<std::uint64_t> zero, links;
    std::vector<unsigned char> dead;
};
struct PhasePlan {
    unsigned kind=0;
    std::size_t prefix=0;
    std::uint64_t core=0;
    std::vector<unsigned char> weights;
    std::vector<Packed<std::uint8_t>> active;
    std::size_t retained_bytes() const {
        return sizeof(*this)+weights.capacity()+active.capacity()*sizeof(active.front());
    }
};

std::uint64_t phase_roles(const pid_row&r,unsigned role){
    std::uint64_t mask=0;
    for(unsigned j=0;j<r.size[role];++j)mask|=UINT64_C(1)<<r.variable[role][j];
    return mask;
}

PhaseLayout phase_layout(std::size_t width,const std::vector<pid_row>&rows){
    PhaseLayout out;
    const auto m=rows.size();
    std::vector<std::array<std::uint64_t,3>> masks;
    masks.reserve(m);
    for(const auto&r:rows)masks.push_back({phase_roles(r,0),phase_roles(r,1),phase_roles(r,2)});
    out.zero.resize(m);out.links.resize(m);out.dead.resize(m);
    for(std::uint64_t start=0;;++out.prefix){
        auto zero=start;
        for(std::size_t pc=0;pc<m;++pc){
            const auto&mask=masks[pc];const auto&r=rows[pc];
            const bool dead=(zero&(mask[0]|mask[1]))!=0;
            const bool clear=!dead&&r.size[0]==1&&!r.size[1];
            out.zero[pc]=zero;out.dead[pc]=static_cast<unsigned char>(dead);
            out.links[pc]=~zero;
            if(clear)out.links[pc]&=~mask[0];
            if(!dead){zero&=~mask[2];if(clear)zero|=mask[0];}
        }
        if(zero==start)break;
        start=zero;
    }
    for(std::size_t pc=0;pc<m;++pc)if(!out.dead[pc]&&rows[pc].size[0]==2)out.core|=masks[pc][0];
    std::uint64_t previous;
    do{
        previous=out.core;
        for(std::size_t pc=m;pc;--pc)if(!out.dead[pc-1]&&rows[pc-1].size[0]==1&&(masks[pc-1][2]&out.core))
            out.core|=masks[pc-1][0];
    }while(previous!=out.core);
    // The input dimensions above are verified by Program before any shifts.
    (void)width;
    return out;
}

bool phase_verify(std::size_t n,const std::vector<pid_row>&rows,const PhaseLayout&layout,const PhasePlan&plan){
    const auto m=rows.size();
    if((plan.kind!=1&&plan.kind!=2)||plan.prefix!=layout.prefix||plan.weights.size()!=m*n)return false;
    for(auto w:plan.weights)if(w>16)return false;
    for(std::size_t pc=0;pc<m;++pc){
        const auto*before=plan.weights.data()+pc*n;
        const auto*after=plan.weights.data()+((pc+1)%m)*n;
        for(std::size_t v=0;v<n;++v)if((layout.links[pc]&(UINT64_C(1)<<v))&&before[v]<after[v])return false;
        if(layout.dead[pc])continue;
        const auto&r=rows[pc];int debit=0;
        for(unsigned j=0;j<r.size[0];++j)debit+=before[r.variable[0][j]];
        for(unsigned j=0;j<r.size[2];++j)debit-=after[r.variable[2][j]];
        if(debit<static_cast<int>(plan.kind==1&&r.size[0]==2))return false;
    }
    if(plan.kind==2)for(std::size_t v=0;v<n;++v)
        if(((layout.core&~layout.zero[0])&(UINT64_C(1)<<v))&&!plan.weights[v])return false;
    return true;
}

std::optional<PhasePlan> phase_search(std::size_t n,const std::vector<pid_row>&rows,
                                      const PhaseLayout&layout,unsigned kind){
    const auto m=rows.size(),missing=std::numeric_limits<std::size_t>::max();
    const auto idx=[&](std::size_t v,std::size_t pc){return v*m+pc;};
    std::vector<std::size_t> slots(n*m,missing);
    std::vector<unsigned char> used(n*m,0);
    const auto lower_mask=kind==2?layout.core&~layout.zero[0]:0;
    for(std::size_t v=0;v<n;++v)if(lower_mask&(UINT64_C(1)<<v))used[idx(v,0)]=1;
    for(std::size_t pc=0;pc<m;++pc)if(!layout.dead[pc]){
        const auto&r=rows[pc];
        for(unsigned j=0;j<r.size[0];++j)used[idx(r.variable[0][j],pc)]=1;
        for(unsigned j=0;j<r.size[2];++j)used[idx(r.variable[2][j],(pc+1)%m)]=1;
    }
    std::size_t columns=0;
    std::vector<unsigned char> circle(n,1);
    for(std::size_t v=0;v<n;++v){
        for(auto link:layout.links)if(!(link&(UINT64_C(1)<<v))){circle[v]=0;break;}
        const auto first=columns;
        for(std::size_t pc=0;pc<m;++pc)if(used[idx(v,pc)]){
            slots[idx(v,pc)]=circle[v]?first:columns++;
            if(circle[v]&&columns==first)++columns;
        }
    }
    if(columns>128)return std::nullopt;
    std::vector<int> lower(columns,0);
    for(std::size_t v=0;v<n;++v)if(lower_mask&(UINT64_C(1)<<v))lower[slots[idx(v,0)]]=1;
    std::set<std::pair<std::vector<int>,int>> constraints;
    const auto add=[&](std::vector<int> row,int rhs){
        if(rhs||std::any_of(row.begin(),row.end(),[](int c){return c!=0;}))
            constraints.emplace(std::move(row),rhs);
    };
    for(std::size_t v=0;v<n;++v)if(!circle[v])for(std::size_t start=0;start<m;++start){
        const auto src=slots[idx(v,start)];if(src==missing)continue;
        for(auto pc=start;layout.links[pc]&(UINT64_C(1)<<v);){
            pc=(pc+1)%m;const auto dst=slots[idx(v,pc)];
            if(dst!=missing){
                std::vector<int> row(columns,0);++row[src];--row[dst];add(std::move(row),0);
                break;
            }
        }
    }
    for(std::size_t pc=0;pc<m;++pc)if(!layout.dead[pc]){
        const auto&r=rows[pc];std::vector<int> row(columns,0);
        for(unsigned j=0;j<r.size[0];++j)++row[slots[idx(r.variable[0][j],pc)]];
        for(unsigned j=0;j<r.size[2];++j)--row[slots[idx(r.variable[2][j],(pc+1)%m)]];
        add(std::move(row),static_cast<int>(kind==1&&r.size[0]==2));
    }
    std::vector<std::vector<int>> coefficients;std::vector<int> rhs;
    for(const auto&constraint:constraints){coefficients.push_back(constraint.first);rhs.push_back(constraint.second);}
    std::optional<std::vector<int>> found;
    found=integer_search(coefficients,rhs,lower,{1,2,4,8,16},65536);
    if(!found)return std::nullopt;
    PhasePlan plan;plan.kind=kind;plan.prefix=layout.prefix;plan.core=layout.core;plan.weights.resize(n*m,0);
    for(std::size_t v=0;v<n;++v)for(std::size_t start=0;start<m;++start){
        auto pc=start;
        do{
            const auto slot=slots[idx(v,pc)];
            if(slot!=missing){plan.weights[start*n+v]=static_cast<unsigned char>((*found)[slot]);break;}
            if(!(layout.links[pc]&(UINT64_C(1)<<v)))break;
            pc=(pc+1)%m;
        }while(pc!=start);
    }
    if(!phase_verify(n,rows,layout,plan))throw std::logic_error("phase potential failed original rows");
    return plan;
}
