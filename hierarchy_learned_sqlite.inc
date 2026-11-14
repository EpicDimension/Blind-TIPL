/* Extend the selected structural closure with learned SQLite dependencies. */

static Blob selected_support_blob(const Tree& record){
    const auto& columns=fields(record);
    const auto n=columns.size();
    if(n&&n>std::numeric_limits<std::size_t>::max()/n)
        throw std::length_error("selected support size overflow");
    const auto cells=n*n,bytes=cells/8+(cells%8!=0);
    std::size_t count=0;
    bool identity=true;
    for(std::size_t j=0;j<n;++j){
        const auto& mask=natural_tree(columns[j]);
        if(!zero(mask)&&mpz_sizeinbase(mask.v,2)>n)
            throw std::invalid_argument("selected support column outside width");
        const auto ones=mpz_popcount(mask.v);
        count+=static_cast<std::size_t>(ones);
        identity&=ones==1&&tstbit(mask.v,j);
    }
    Writer out;
    out.u(n);
    if(!count||identity){
        out.u(count?1:0);
        return std::move(out.data);
    }
    const auto positions=[&](const auto& add){
        for(std::size_t j=0;j<n;++j){
            const auto& mask=natural_tree(columns[j]);
            for(auto bit=mpz_scan1(mask.v,0);bit!=std::numeric_limits<mp_bitcnt_t>::max();
                bit=mpz_scan1(mask.v,bit+1))
                add(static_cast<std::size_t>(bit)*n+j);
        }
    };
    if(count<=(bytes-1)/3){
        std::vector<std::size_t> sparse;
        sparse.reserve(count);
        positions([&](std::size_t i){sparse.push_back(i);});
        std::sort(sparse.begin(),sparse.end());
        Writer values;
        values.u(count);
        std::size_t next=0;
        for(auto i:sparse){
            values.u(i-next);
            values.u(1);
            values.u(1);
            next=i+1;
        }
        if(values.data.size()<bytes){
            out.u(8);
            out.data+=values.data;
            return std::move(out.data);
        }
    }
    out.u(2);
    const auto begin=out.data.size();
    out.data.append(bytes,'\0');
    positions([&](std::size_t i){
        auto& cell=out.data[begin+i/8];
        cell=static_cast<char>(static_cast<unsigned char>(cell)|(1u<<(i%8)));
    });
    return std::move(out.data);
}

template<class Enqueue>
static void select_learned_object(sqlite3_int64 kind,const Blob& data,const Enqueue& add){
    const auto tree_add=[&](const Tree& node){if(node.kind)add(cache_object_id(tree_size(node)));};
    switch(kind){
    case 3: case 4: {
        Reader r(data);
        const auto first=r.u();
        if(kind==4){add(cache_object_id(first));break;}
        const auto count=r.size();
        for(std::size_t i=0;i<count;++i)r.size();
        add(cache_object_id(r.u()));
        add(cache_object_id(r.u()));
        break;
    }
    case 7: {
        const auto tree=read_tree(data);
        for(const auto& part:fields(fields(tree,3)[2]))tree_add(fields(part,2)[0]);
        break;
    }
    case 9: case 10: case 11: case 13: case 14: case 15: case 16: case 17: {
        const auto tree=read_tree(data);
        const auto& f=fields(tree);
        tree_add(f.at(1));
        if(kind==9||kind==10||kind==11)tree_add(f.at(2));
        if(kind==16&&tree_size(f.at(2))==1)tree_add(fields(f.at(3)).at(3));
        break;
    }
    default: break;
    }
}

template<class Enqueue>
static void select_learned_entry(sqlite3_int64 slot,const Blob& key,const Blob& value,const Enqueue& add){
    const auto tree_add=[&](const Tree& node){if(node.kind)add(cache_object_id(tree_size(node)));};
    switch(slot){
    case 1: case 2: case 8: case 81: case 96: case 102: case 103: {
        Reader r(value);
        add(cache_object_id(r.u()));
        return;
    }
    case 7: {
        Reader from(key),to(value);
        add(cache_object_id(from.u()));
        add(cache_object_id(to.u()));
        return;
    }
    case 5: {
        Reader r(value);
        r.n();r.u();
        add(cache_object_id(r.u()));
        return;
    }
    case 32: case 65: {
        Reader r(value);
        const auto count=r.size();
        for(std::size_t i=0;i<count;++i)r.u();
        add(cache_object_id(r.u()));
        return;
    }
    case 80: {
        const auto tree=read_tree(value);
        const auto& f=fields(tree);
        for(const auto& state:fields(f.at(4)))tree_add(fields(state).at(5));
        for(const auto& product:fields(f.at(9)))tree_add(fields(product,3)[2]);
        return;
    }
    case 82: {
        const auto tree=read_tree(value);
        for(const auto& child:fields(fields(tree,2)[1]))tree_add(fields(child,3)[1]);
        return;
    }
    case 91: {
        const auto tree=read_tree(value);
        if(tree.kind)for(const auto& block:fields(fields(tree).at(1)))tree_add(fields(block).at(3));
        return;
    }
    case 111: tree_add(read_tree(value));return;
    case 141: {
        const auto tree=read_tree(value);
        for(const auto& basis:fields(fields(tree).at(2)))tree_add(basis);
        return;
    }
    default: break;
    }
    std::size_t field;
    switch(slot){
    case 88: case 110: field=2;break;
    case 90: case 101: field=3;break;
    case 100: case 104: case 105: case 120: case 121: field=1;break;
    default: return;
    }
    const auto tree=read_tree(value);
    tree_add(fields(tree).at(field));
}

static constexpr auto plan_kinds = "(9,10,11,13,14,16,17)";
// Match the version-one tuple header and index only the canonical natural ID.
// NULL lets the original scanner handle corrupt or unknown headers.
static constexpr auto plan_owner_key =
    "CASE WHEN substr(data,1,1)=x'03' AND unicode(substr(data,2,1)) BETWEEN 2 AND 127"
    " AND substr(data,3,4)=x'01010101' AND unicode(substr(data,7,1)) BETWEEN 1 AND 8"
    " AND length(data)>=7+unicode(substr(data,7,1)) AND substr(data,7+unicode(substr(data,7,1)),1)>x'00'"
    " AND (unicode(substr(data,7,1))<8 OR substr(data,15,1)<x'80')"
    " THEN substr(data,7,1+unicode(substr(data,7,1))) END";

static bool has_plan_owner_index(Sql& sql){
    Statement index(sql,"SELECT 1 FROM sqlite_master WHERE type='index'"
                        " AND name='d0_learned_owner_v1' AND tbl_name='d0_objects'");
    return index.step()==SQLITE_ROW;
}

static void prepare_plan_owner_index(Sql& sql){
    if(has_plan_owner_index(sql))return;
    {
        const auto query=std::string("SELECT 1 FROM d0_objects WHERE kind IN ")+plan_kinds+
                         " LIMIT 1 OFFSET 127";
        Statement enough(sql,query.c_str());
        if(enough.step()!=SQLITE_ROW)return;
    }
    const auto ddl=std::string("CREATE INDEX IF NOT EXISTS d0_learned_owner_v1 ON d0_objects((")+
                   plan_owner_key+")) WHERE kind IN "+plan_kinds;
    sql.exec(ddl.c_str());
}

static std::string plan_owner_query(const char* predicate){
    return std::string("SELECT id FROM d0_objects WHERE kind IN ")+plan_kinds+
           " AND ("+plan_owner_key+") "+predicate;
}

static bool usable_plan_owner_index(Sql& sql){
    if(!has_plan_owner_index(sql))return false;
    const auto query=plan_owner_query("IS NULL LIMIT 1");
    Statement unknown(sql,query.c_str());
    return unknown.step()!=SQLITE_ROW;
}

static Blob learned_owner_id(sqlite3_int64 id){
    const auto value=static_cast<std::uint64_t>(id);
    unsigned bytes=0;
    for(auto remaining=value;remaining;remaining>>=8)++bytes;
    Writer key;
    key.u(bytes);
    key.fixed(value,bytes);
    return std::move(key.data);
}

static void select_learned(Sql& sql){
    std::vector<sqlite3_int64> queue;
    std::unordered_set<sqlite3_int64> seen;
    {
        Statement seeds(sql,"SELECT id FROM temp.selected_objects");
        while(seeds.step()==SQLITE_ROW){
            const auto id=seeds.id(0);
            seen.insert(id);
            queue.push_back(id);
        }
    }
    Statement insert(sql,"INSERT INTO temp.selected_objects VALUES(?1)");
    const auto enqueue=[&](sqlite3_int64 id){
        if(id<=0)throw std::invalid_argument("invalid selected learned object reference");
        if(seen.insert(id).second){
            queue.push_back(id);
            insert.id(1,id);insert.step();insert.reset();
        }
    };
    Statement object(sql,"SELECT kind,data FROM d0_objects WHERE id=?1");
    Statement entries(sql,"SELECT slot,key,value FROM d0_entries WHERE owner=?1 AND slot IN "
                          "(1,2,5,7,8,32,65,80,81,82,88,90,91,96,100,101,102,103,104,105,110,111,120,121,129,141)");
    Statement supports(sql,"SELECT id,data FROM d0_objects WHERE kind=2 AND hash=?1");
    std::unordered_map<sqlite3_int64,std::vector<sqlite3_int64>> plans;
    std::optional<Statement> indexed_plans;
    bool plans_read=false;
    for(std::size_t at=0;at<queue.size();++at){
        const auto id=queue[at];
        object.id(1,id);
        if(object.step()!=SQLITE_ROW)throw std::invalid_argument("missing selected learned object");
        const auto kind=object.id(0);
        select_learned_object(kind,object.blob(1),enqueue);
        object.reset();
        if(kind==5||kind==6){
            if(!plans_read){
                if(usable_plan_owner_index(sql)){
                    const auto query=plan_owner_query("=?1");
                    indexed_plans.emplace(sql,query.c_str());
                }else{
                    Statement owners(sql,"SELECT id,substr(data,1,32) FROM d0_objects WHERE kind IN (9,10,11,13,14,16,17)");
                    while(owners.step()==SQLITE_ROW){
                        const auto prefix=owners.blob(1);
                        Reader r(prefix);
                        if(r.u()!=3||r.size()<2)throw std::invalid_argument("invalid selected plan header");
                        read_tree(r);
                        plans[cache_object_id(tree_size(read_tree(r)))].push_back(owners.id(0));
                    }
                }
                plans_read=true;
            }
            if(indexed_plans){
                indexed_plans->blob(1,learned_owner_id(id));
                while(indexed_plans->step()==SQLITE_ROW)enqueue(indexed_plans->id(0));
                indexed_plans->reset();
            }else{
                const auto known=plans.find(id);
                if(known!=plans.end())for(auto plan:known->second)enqueue(plan);
            }
        }
        if(kind>17)continue;
        entries.id(1,id);
        while(entries.step()==SQLITE_ROW){
            const auto slot=entries.id(0);
            const auto value=entries.blob(2);
            if(slot!=129){
                select_learned_entry(slot,entries.blob(1),value,enqueue);
                continue;
            }
            const auto support=selected_support_blob(read_tree(value));
            supports.blob(1,fingerprint(support));
            while(supports.step()==SQLITE_ROW)if(supports.blob(1)==support)enqueue(supports.id(0));
            supports.reset();
        }
        entries.reset();
    }
}
