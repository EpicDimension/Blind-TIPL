/* Included after the SQLite Tree codec, inside its namespace. Numeric operator
   IDs are delegated to the existing ResourceOperator store (object kind 15). */
using ReturnNative=pid_finite_returns::Plan;
using ReturnKernel=pid_finite_returns::Kernel;
using ReturnOperatorSave=std::function<std::size_t(const Matrix&,const RectRows&)>;
using ReturnOperatorLoad=std::function<ReturnKernel(ReturnNative&,std::size_t)>;
struct ReturnRecord {unsigned slot;Tree key,value;};

struct ReturnStoredTopology {
    std::unordered_map<Blob,Blob> nodes,segments;

    bool contains(const Tree& path,const Tree& signs,const std::string& state,const ReturnNative::Node& node){
        if(nodes.empty())return false;
        const auto mask=pid_finite_returns::detail::unkey(state);
        const auto prior=nodes.find(tree_blob(tuple({path,signs,Tree(mask)})));
        if(prior==nodes.end())return false;
        const auto saved=read_tree(prior->second);
        const auto& v=fields(saved,7);
        const auto& cycle=node.cycle->states.front();
        if(mpz_cmp(natural_tree(v[0]).v,node.successor.v)||tree_size(v[1])!=node.distance||
           mpz_cmp(natural_tree(v[2]).v,cycle.v)||tree_size(v[3])!=node.phase)
            throw std::invalid_argument("conflicting return graph node");

        const auto offset=tree_size(v[5]);
        if(!node.distance){
            if(v[4].kind||offset||v[6].kind)throw std::invalid_argument("invalid stored return cycle node");
            return true;
        }
        auto segment_key=tree_blob(tuple({path,signs,v[4]}));
        auto segment=decoded.find(segment_key);
        if(segment==decoded.end()){
            const auto encoded=segments.find(segment_key);
            if(encoded==segments.end())throw std::invalid_argument("missing stored return segment");
            auto descriptor=read_tree(encoded->second);
            const auto& parts=fields(descriptor,2);
            const auto& states=fields(parts[0]);
            if(states.empty()||mpz_cmp(natural_tree(states.front()).v,natural_tree(v[4]).v))
                throw std::invalid_argument("invalid stored return segment head");
            const auto join=nodes.find(tree_blob(tuple({path,signs,parts[1]})));
            if(join==nodes.end())throw std::invalid_argument("missing stored return segment join");
            auto anchor=read_tree(join->second);
            segment=decoded.emplace(std::move(segment_key),
                                    Segment{std::move(descriptor),std::move(anchor)}).first;
        }
        const auto& parts=fields(segment->second.descriptor,2);
        const auto& states=fields(parts[0]);
        const auto& anchor=fields(segment->second.anchor,7);
        if(offset>=states.size()||mpz_cmp(natural_tree(states[offset]).v,mask.v)||
           mpz_cmp(natural_tree(parts[1]).v,natural_tree(v[6]).v)||
           mpz_cmp(natural_tree(offset+1<states.size()?states[offset+1]:parts[1]).v,node.successor.v)||
           states.size()-offset>node.distance||node.distance-(states.size()-offset)!=tree_size(anchor[1])||
           mpz_cmp(natural_tree(anchor[2]).v,cycle.v)||tree_size(anchor[3])!=node.phase)
            throw std::invalid_argument("invalid stored return prefix attachment");
        return true;
    }
private:
    struct Segment {Tree descriptor,anchor;};
    std::unordered_map<Blob,Segment> decoded;
};
using ReturnKnownNode=std::function<bool(const Tree&,const Tree&,const std::string&,const ReturnNative::Node&)>;
static Tree return_vector_tree(const Vector&v){std::vector<Tree>out;out.reserve(v.size());for(const auto&x:v)out.emplace_back(x);return Tree(std::move(out));}
static Tree return_matrix_tree(const Matrix&m){std::vector<Tree>out;out.reserve(m.n);for(std::size_t i=0;i<m.n;++i){std::vector<Tree>row;row.reserve(m.n);for(std::size_t j=0;j<m.n;++j)row.emplace_back(m.a[i*m.n+j]);out.emplace_back(std::move(row));}return Tree(std::move(out));}
static Tree return_nested_matrix_tree(const pid_finite_returns::mono_detail::SparseTable& m){
    std::vector<Tree> out;out.reserve(m.rows.size());
    for(const auto& source:m.rows){
        std::vector<Tree> row;row.reserve(m.width);auto term=source.begin();
        for(std::size_t j=0;j<m.width;++j){
            if(term!=source.end()&&term->first==j){row.emplace_back(term->second);++term;}
            else row.emplace_back(std::size_t(0));
        }
        out.emplace_back(std::move(row));
    }
    return Tree(std::move(out));
}
static Tree return_sizes_tree(const std::vector<std::size_t>&v){std::vector<Tree>out;out.reserve(v.size());for(auto x:v)out.emplace_back(x);return Tree(std::move(out));}
static Tree return_rows_tree(const std::vector<pid_row>&rows){std::vector<Tree>out;for(const auto&r:rows){std::vector<Tree>roles;for(unsigned role=0;role<3;++role){std::vector<Tree>vars;for(unsigned i=0;i<r.size[role];++i)vars.emplace_back(static_cast<std::size_t>(r.variable[role][i]));roles.emplace_back(std::move(vars));}out.emplace_back(std::move(roles));}return Tree(std::move(out));}
static Tree return_banks_tree(const pid_finite_returns::Banks&banks){std::vector<Tree>out;for(const auto&p:banks)out.push_back(tuple({Tree(p[0]),Tree(p[1])}));return Tree(std::move(out));}
static Tree return_signs_tree(const std::vector<int>&signs){std::vector<Tree>out;for(auto s:signs){Z z;mpz_set_si(z.v,s);out.emplace_back(z);}return Tree(std::move(out));}
static Tree return_spec_tree(const ReturnNative&p){const auto&s=p.spec;Tree data;
    if(s.kind==1){std::vector<Tree>gamma;for(const auto&row:s.gamma){std::vector<Tree>channels;for(const auto&v:row)channels.push_back(return_vector_tree(v));gamma.emplace_back(std::move(channels));}data=tuple({return_sizes_tree(s.pcs),return_banks_tree(s.banks),Tree(s.horizon),Tree(std::move(gamma))});}
    else if(s.kind==2)data=tuple({Tree(s.pc),tuple({Tree(s.banks.at(0)[0]),Tree(s.banks.at(0)[1])}),Tree(s.p),Tree(s.q),Tree(s.a),Tree(s.b)});
    else if(s.kind==3){const auto&m=*s.euclid;data=tuple({Tree(s.pc),Tree(s.orientation),Tree(s.warmup),Tree(s.polynomial),return_matrix_tree(m.repeat),return_matrix_tree(m.swap),return_matrix_tree(m.pre),return_matrix_tree(m.background),Tree(s.tail_h)});}
    else if(s.kind==4)data=tuple({Tree(s.pc),tuple({Tree(s.p),Tree(s.q)}),return_sizes_tree(s.guards)});
    else throw std::invalid_argument("invalid finite-return persistence kind");
    return tuple({Tree(std::size_t(1)),Tree(static_cast<std::size_t>(s.kind)),Tree(p.width),return_rows_tree(p.rows),std::move(data)});
}
struct ReturnOperatorParts {Matrix state;RectRows debit;};
static ReturnOperatorParts return_split_operator(const ReturnKernel&kernel,std::size_t n,std::size_t count){
    if(!kernel.matrix||kernel.matrix->n!=n+count)throw std::invalid_argument("return lifted operator dimensions");ReturnOperatorParts out;out.state.n=n;out.state.a.resize(n*n);out.debit.resize(count);auto full=kernel.matrix->n;
    for(std::size_t i=0;i<full;++i)for(std::size_t j=0;j<full;++j){const auto&v=kernel.matrix->a[i*full+j];if(mpz_sgn(v.v)<0)throw std::invalid_argument("negative return operator");
        if(i<n&&j<n)out.state.a[i*n+j]=v;else if(i>=n&&j<n){if(!zero(v))out.debit[i-n].emplace_back(j,v);}else if((i==j)!=one(v)||((i!=j)&&!zero(v)))throw std::invalid_argument("invalid return operator lift");}
    return out;
}
static ReturnKernel return_join_operator(ReturnNative&plan,const Matrix&state,const RectRows&debit){
    auto n=state.n,count=debit.size();auto lifted=pid_finite_returns::detail::eye(n+count);for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j)lifted.a[i*(n+count)+j]=state.a[i*n+j];
    for(std::size_t r=0;r<count;++r)for(const auto&term:debit[r]){if(term.first>=n||mpz_sgn(term.second.v)<=0)throw std::invalid_argument("invalid return debit term");lifted.a[(n+r)*(n+count)+term.first]=term.second;}
    return pid_finite_returns::detail::intern(plan.ops,std::move(lifted));
}
static void return_records(ReturnNative&plan,const ReturnOperatorSave&operator_id,
                           const std::function<void(unsigned,const Tree&,const Tree&)>&emit,
                           const ReturnKnownNode& known={},const Tree&path=Tree(std::vector<Tree>{})){
    using namespace pid_finite_returns;for(const auto&entry:plan.modes){const auto&mode=*entry.second;auto signs=return_signs_tree(entry.first);
        auto operator_tree=[&](const ReturnNative::Edge&e){auto parts=return_split_operator(e.kernel,mode.size,mode.count);return tuple({Tree(e.following),Tree(operator_id(parts.state,parts.debit))});};
        for(const auto&e:mode.edges)emit(120,tuple({path,signs,Tree(detail::unkey(e.first))}),operator_tree(e.second));
        for(const auto&e:mode.blocks)emit(121,tuple({path,signs,Tree(detail::unkey(e.first.first)),Tree(e.first.second)}),operator_tree(e.second));
        if(mode.shared_columns){emit(129,tuple({path,signs}),return_vector_tree(*mode.shared_columns));continue;}
        const auto&nodes=mode.graph->nodes;
        std::set<const ReturnNative::Cycle*>cycles;
        std::unordered_set<std::string> committed;
        std::vector<std::pair<std::string,const ReturnNative::Node*>>ordered;
        for(const auto& item:nodes){
            const auto& node=item.second;
            const auto& cycle=*node.cycle;
            if(cycles.insert(&cycle).second)
                emit(122,tuple({path,signs,Tree(cycle.states.front())}),return_vector_tree(cycle.states));
            if(known&&known(path,signs,item.first,node))committed.insert(item.first);
            else ordered.emplace_back(item.first,&node);
        }
        std::sort(ordered.begin(),ordered.end(),[](const auto&a,const auto&b){return a.second->distance>b.second->distance;});
        struct SegmentInfo {Z first,join;std::size_t offset;};std::map<std::string,SegmentInfo>segments;
        for(const auto&item:ordered)if(item.second->distance&&!segments.count(item.first)){Vector states;auto current=item.first;
            // A persisted node keeps its segment, even when this session learned a longer path.
            while(!committed.count(current)&&nodes.at(current).distance&&!segments.count(current)){states.push_back(detail::unkey(current));current=detail::key(nodes.at(current).successor.v);}
            auto join=detail::unkey(current);for(std::size_t i=0;i<states.size();++i)segments.emplace(detail::key(states[i].v),SegmentInfo{states[0],join,i});
            emit(123,tuple({path,signs,Tree(states[0])}),tuple({return_vector_tree(states),Tree(join)}));}
        for(const auto&item:ordered){const auto&node=*item.second;const auto&cycle=*node.cycle;
            Tree segment,join;std::size_t offset=0;if(node.distance){const auto&s=segments.at(item.first);segment=Tree(s.first);join=Tree(s.join);offset=s.offset;}
            emit(124,tuple({path,signs,Tree(detail::unkey(item.first))}),tuple({Tree(node.successor),Tree(node.distance),Tree(cycle.states.at(0)),Tree(node.phase),segment,Tree(offset),join}));}
        for(const auto&variable:mode.graph->zero_times)for(const auto&item:variable.second)emit(127,tuple({path,signs,Tree(detail::unkey(item.first)),Tree(variable.first)}),item.second==std::numeric_limits<std::size_t>::max()?Tree():Tree(item.second));
    }
    for(const auto&entry:plan.faces){auto positive=pid_finite_returns::detail::unkey(entry.first);emit(125,tuple({path,Tree(positive)}),return_spec_tree(*entry.second));auto childpath=fields(path);childpath.emplace_back(positive);return_records(*entry.second,operator_id,emit,known,Tree(std::move(childpath)));}
    for(const auto&entry:plan.ordinary_faces)emit(125,tuple({path,Tree(pid_finite_returns::detail::unkey(entry.first))}),Tree());
    if(plan.monomial){const auto&d=*plan.monomial;emit(126,tuple({path}),tuple({Tree(d.horizon()),return_nested_matrix_tree(d.projector()),return_nested_matrix_tree(d.reader_weights()),return_nested_matrix_tree(d.post_matrix())}));}
    for(const auto&entry:plan.guard_events)emit(128,tuple({path,Tree(pid_finite_returns::detail::unkey(entry.first))}),entry.second?Tree(*entry.second):Tree());
}
static void return_mask_check(const Z&mask,std::size_t width){if(mpz_sgn(mask.v)<0||(!zero(mask)&&mpz_sizeinbase(mask.v,2)>width))throw std::invalid_argument("return support mask outside original width");}
static std::vector<int>return_read_signs(const Tree&t,std::size_t count){const auto&v=fields(t,count);std::vector<int>out;for(const auto&x:v){if(x.kind!=1||mpz_cmp_si(x.value.v,-1)<0||mpz_cmp_si(x.value.v,1)>0)throw std::invalid_argument("return signs outside -1..1");out.push_back(static_cast<int>(mpz_get_si(x.value.v)));}return out;}
static void restore_return_records(ReturnNative&plan,const std::vector<ReturnRecord>&records,const ReturnOperatorLoad&operator_kernel){
    using namespace pid_finite_returns;
    auto at=[&](const Tree&path)->ReturnNative&{ReturnNative*p=&plan;for(const auto&part:fields(path)){auto child=p->face_for(natural_tree(part));if(!child)throw std::invalid_argument("ordinary face has no return cache");p=child.get();}return *p;};
    auto phase=[&](const Tree&path,const Tree&signs)->ReturnNative::Mode&{auto&p=at(path);if(p.spec.kind!=1)throw std::invalid_argument("phase has no comparable source");auto s=return_read_signs(signs,p.spec.banks.size());auto found=p.modes.find(s);if(found==p.modes.end())found=p.modes.emplace(s,std::make_shared<ReturnNative::Mode>(&p,s)).first;return *found->second;};
    std::vector<const ReturnRecord*>faces;for(const auto&r:records){if(r.slot<120||r.slot>129)throw std::invalid_argument("invalid return cache slot");if(r.slot==125)faces.push_back(&r);}
    std::sort(faces.begin(),faces.end(),[](auto a,auto b){return fields(fields(a->key,2)[0]).size()<fields(fields(b->key,2)[0]).size();});
    for(const auto*r:faces){const auto&k=fields(r->key,2);auto&p=at(k[0]);auto face=p.face_for(natural_tree(k[1]));auto expected=face?return_spec_tree(*face):Tree();if(tree_blob(expected)!=tree_blob(r->value))throw std::invalid_argument("return face differs from source");}
    for(unsigned slot:{120u,121u})for(const auto&r:records)if(r.slot==slot){const auto&k=fields(r.key,slot==120?3:4);const auto&v=fields(r.value,2);auto&m=phase(k[0],k[1]);auto mask=natural_tree(k[2]);return_mask_check(mask,m.width);auto following=natural_tree(v[0]);return_mask_check(following,m.width);
        auto kernel=operator_kernel(*m.plan,tree_size(v[1]));if(!kernel.matrix||kernel.matrix->n!=m.size+m.count)throw std::invalid_argument("return operator cache dimensions");auto expected=slot==120?m.edge(mask):m.block(mask,tree_size(k[3]));
        if(mpz_cmp(expected.following.v,following.v)||!detail::equal(*expected.kernel.matrix,*kernel.matrix))throw std::invalid_argument("return operator differs from original cuts");
        if(slot==120)m.edges[detail::key(mask.v)]={following,std::move(kernel)};else m.blocks[{detail::key(mask.v),tree_size(k[3])}]={following,std::move(kernel)};}
    for(const auto&r:records)if(r.slot==129){const auto&k=fields(r.key,2);auto&m=phase(k[0],k[1]);Vector columns;for(const auto&t:fields(r.value,m.width)){columns.push_back(natural_tree(t));return_mask_check(columns.back(),m.width);}
        if(!m.shared_columns||tree_blob(return_vector_tree(*m.shared_columns))!=tree_blob(r.value))throw std::invalid_argument("return shared support differs from source");}
    std::map<std::string,std::shared_ptr<ReturnNative::Cycle>>cycles;
    for(const auto&r:records)if(r.slot==122){const auto&k=fields(r.key,3);auto&m=phase(k[0],k[1]);auto identity=natural_tree(k[2]);auto c=std::make_shared<ReturnNative::Cycle>();std::set<std::string>seen;
        for(const auto&t:fields(r.value)){c->states.push_back(natural_tree(t));return_mask_check(c->states.back(),m.width);if(!seen.insert(detail::key(c->states.back().v)).second||mpz_cmp(c->states.back().v,identity.v)<0)throw std::invalid_argument("noncanonical return cycle");}
        if(c->states.empty()||mpz_cmp(c->states[0].v,identity.v))throw std::invalid_argument("invalid return cycle identity");for(std::size_t i=0;i<c->states.size();++i)if(mpz_cmp(m.edge(c->states[i]).following.v,c->states[(i+1)%c->states.size()].v))throw std::invalid_argument("disconnected return cycle");
        if(!cycles.emplace(tree_blob(r.key),std::move(c)).second)throw std::invalid_argument("duplicate return cycle");}
    std::map<std::string,std::pair<Vector,Z>>segments;
    for(const auto&r:records)if(r.slot==123){const auto&k=fields(r.key,3);const auto&v=fields(r.value,2);auto&m=phase(k[0],k[1]);Vector states;auto join=natural_tree(v[1]);return_mask_check(join,m.width);for(const auto&t:fields(v[0])){states.push_back(natural_tree(t));return_mask_check(states.back(),m.width);}
        if(states.empty()||mpz_cmp(states[0].v,natural_tree(k[2]).v))throw std::invalid_argument("return segment identity");for(std::size_t i=0;i<states.size();++i)if(mpz_cmp(m.edge(states[i]).following.v,(i+1<states.size()?states[i+1]:join).v))throw std::invalid_argument("disconnected return segment");
        if(!segments.emplace(tree_blob(r.key),std::make_pair(std::move(states),join)).second)throw std::invalid_argument("duplicate return segment");}
    std::vector<const ReturnRecord*>nodes;for(const auto&r:records)if(r.slot==124)nodes.push_back(&r);
    std::sort(nodes.begin(),nodes.end(),[](auto a,auto b){return tree_size(fields(a->value,7)[1])<tree_size(fields(b->value,7)[1]);});
    for(const auto*r:nodes){const auto&k=fields(r->key,3);const auto&v=fields(r->value,7);auto&m=phase(k[0],k[1]);auto mask=natural_tree(k[2]),following=natural_tree(v[0]);return_mask_check(mask,m.width);return_mask_check(following,m.width);auto distance=tree_size(v[1]),which=tree_size(v[3]),offset=tree_size(v[5]);auto cyclekey=tuple({k[0],k[1],v[2]});auto cycle=cycles.find(tree_blob(cyclekey));
        if(cycle==cycles.end()||which>=cycle->second->states.size()||mpz_cmp(m.edge(mask).following.v,following.v))throw std::invalid_argument("return node cycle missing");
        if(!distance){if(v[4].kind||offset||v[6].kind||mpz_cmp(mask.v,cycle->second->states[which].v)||mpz_cmp(following.v,cycle->second->states[(which+1)%cycle->second->states.size()].v))throw std::invalid_argument("invalid return cycle node");}
        else{auto segment=segments.find(tree_blob(tuple({k[0],k[1],v[4]})));auto joinmask=natural_tree(v[6]);auto join=m.graph->nodes.find(detail::key(joinmask.v));
            if(segment==segments.end()||join==m.graph->nodes.end()||mpz_cmp(segment->second.second.v,joinmask.v)||offset>=segment->second.first.size()||mpz_cmp(segment->second.first[offset].v,mask.v)||distance!=segment->second.first.size()-offset+join->second.distance||join->second.phase!=which||join->second.cycle!=cycle->second)throw std::invalid_argument("invalid return prefix node");}
        auto key0=detail::key(mask.v);auto old=m.graph->nodes.find(key0);if(old!=m.graph->nodes.end()){const auto&n=old->second;if(n.distance!=distance||n.phase!=which||mpz_cmp(n.successor.v,following.v)||tree_blob(return_vector_tree(n.cycle->states))!=tree_blob(return_vector_tree(cycle->second->states)))throw std::invalid_argument("conflicting return graph node");cycle->second=old->second.cycle;}
        m.graph->nodes[key0]=ReturnNative::Node{following,distance,which,cycle->second};}
    for(const auto&r:records)if(r.slot==127){const auto&k=fields(r.key,4);auto&m=phase(k[0],k[1]);auto mask=natural_tree(k[2]);return_mask_check(mask,m.width);auto var=tree_size(k[3]);if(var>=m.width)throw std::invalid_argument("return zero coordinate");
        std::optional<std::size_t>answer;auto current=mask;std::set<std::string>seen;for(std::size_t t=0;seen.insert(detail::key(current.v)).second;++t){if(!detail::bit(current,var)){answer=t;break;}auto node=m.graph->nodes.find(detail::key(current.v));if(node==m.graph->nodes.end())throw std::invalid_argument("return zero cache has no populated trajectory");current=node->second.successor;}
        if(tree_blob(answer?Tree(*answer):Tree())!=tree_blob(r.value))throw std::invalid_argument("invalid return first zero");m.graph->zero_times[var][detail::key(mask.v)]=answer?*answer:std::numeric_limits<std::size_t>::max();}
    for(const auto&r:records)if(r.slot==126){const auto&k=fields(r.key,1);auto&p=at(k[0]);if(p.spec.kind!=2)throw std::invalid_argument("monomial reader has different source");auto&d=p.monomial_descriptor();auto expected=tuple({Tree(d.horizon()),return_nested_matrix_tree(d.projector()),return_nested_matrix_tree(d.reader_weights()),return_nested_matrix_tree(d.post_matrix())});if(tree_blob(expected)!=tree_blob(r.value))throw std::invalid_argument("monomial reader differs from source");}
    for(const auto&r:records)if(r.slot==128){const auto&k=fields(r.key,2);auto&p=at(k[0]);auto mask=natural_tree(k[1]);return_mask_check(mask,p.width);auto expected=p.guard_event_for(mask);if(tree_blob(expected?Tree(*expected):Tree())!=tree_blob(r.value))throw std::invalid_argument("terminal guard clock differs from source");p.guard_events[detail::key(mask.v)]=expected;}
}
