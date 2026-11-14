/* Included in the SQLite codec namespace; the on-disk enumeration is unchanged. */
static Tree indices_tree(const std::vector<std::size_t>& values){
    std::vector<Tree> out;for(auto v:values)out.emplace_back(v);return Tree(std::move(out));
}
static Tree prefix_tree(const ExtensionPlan& p,const Tree& tail){
    return tuple({Tree(std::size_t(1)),Tree(p.steps),Tree(p.keep),tail,indices_tree(p.map)});
}
static Tree prefix_tree(const ExtensionPlan& p,const std::vector<sqlite3_int64>& recipes){
    return prefix_tree(p,p.tail?Tree(static_cast<std::size_t>(recipes.at(p.tail->id))):Tree());
}
static Tree vector_tree(const Vector& values){std::vector<Tree> out;for(const auto& v:values)out.emplace_back(v);return Tree(std::move(out));}
static Tree pair_tree(const PairPhasePlan& p){
    std::vector<Tree> pairs;for(auto v:p.pairs)pairs.push_back(tuple({Tree(v.first),Tree(v.second)}));
    return tuple({Tree(std::size_t(1)),Tree(std::move(pairs)),indices_tree(p.resources),vector_tree(p.weights),vector_tree(p.lower_weights),Tree(static_cast<std::size_t>(p.unary))});
}
static Tree signs_tree(const std::string& mode){std::vector<Tree> out;for(char s:mode){Z v;mpz_set_si(v.v,static_cast<long>(s-'1'));out.emplace_back(v);}return Tree(std::move(out));}
static std::string read_signs(const Tree& value,std::size_t size){std::string out;for(const auto& s:fields(value,size)){if(s.kind!=1||mpz_cmp_si(s.value.v,-1)<0||mpz_cmp_si(s.value.v,1)>0)throw std::invalid_argument("invalid phase sign");out.push_back(static_cast<char>('1'+mpz_get_si(s.value.v)));}return out;}
static Tree activity_tree(const pid_d0_activity::Snapshot& snapshot){
    std::vector<Tree> cycles,supplies;
    for(const auto& c:snapshot.cycles)cycles.push_back(tuple({Tree(c.first),Tree(c.second)}));
    for(const auto& s:snapshot.supplies)supplies.push_back(tuple({Tree(s.mask),Tree(s.variable),Tree(s.value.steps),optional_index(s.value.pc)}));
    auto less=[](const Tree& a,const Tree& b){const auto& x=fields(a);const auto& y=fields(b);auto cmp=mpz_cmp(natural_tree(x[0]).v,natural_tree(y[0]).v);return cmp?cmp<0:x.size()>2&&tree_size(x[1])<tree_size(y[1]);};
    std::sort(cycles.begin(),cycles.end(),less);std::sort(supplies.begin(),supplies.end(),less);
    return tuple({Tree(std::size_t(1)),Tree(std::move(cycles)),Tree(std::move(supplies))});
}
static pid_d0_activity::Snapshot read_activity(const Tree& tree){
    const auto& top=fields(tree,3);if(tree_size(top[0])!=1)throw std::invalid_argument("unsupported activity version");
    pid_d0_activity::Snapshot out;
    for(const auto& item:fields(top[1])){const auto& f=fields(item,2);out.cycles.emplace_back(natural_tree(f[0]),natural_tree(f[1]));}
    for(const auto& item:fields(top[2])){const auto& f=fields(item,4);pid_d0_activity::SupplyEntry s;s.mask=natural_tree(f[0]);s.variable=tree_size(f[1]);s.value.steps=tree_size(f[2]);s.value.pc=f[3].kind?tree_size(f[3]):pending;
        if((s.value.steps==0)!=(s.value.pc==pending))throw std::invalid_argument("invalid finite activity time");out.supplies.push_back(std::move(s));}
    return out;
}
static Tree merge_activity(const Tree& left,const Tree& right){
    auto merged=read_activity(left),next=read_activity(right);
    std::unordered_map<std::string,Z> cycles;
    std::map<std::pair<std::string,std::size_t>,pid_d0_activity::SupplyEntry> supplies;
    for(const auto* set:{&merged,&next}){
        for(const auto& c:set->cycles){auto key=c.first.str();auto old=cycles.find(key);if(old!=cycles.end()&&mpz_cmp(old->second.v,c.second.v))throw std::invalid_argument("conflicting cycle activity");cycles[key]=c.second;}
        for(const auto& s:set->supplies){auto key=std::make_pair(s.mask.str(),s.variable);auto old=supplies.find(key);if(old!=supplies.end()&&!(old->second.value==s.value))throw std::invalid_argument("conflicting finite activity");supplies[key]=s;}
    }
    pid_d0_activity::Snapshot out;for(const auto& c:cycles)out.cycles.emplace_back(Z(c.first),c.second);for(const auto& s:supplies)out.supplies.push_back(s.second);return activity_tree(out);
}
