// Private worker recovery records. The rows use the public SQLite codecs unchanged.
struct RecoveryTable {
    const char* name;
    const char* columns;
    const char* types;  // i = positive integer, b = BLOB, t = UTF-8 text
    const char* replay;
};
static constexpr RecoveryTable recovery_tables[]={
    {"d0_meta","NEW.key,NEW.value","tt",
     "INSERT INTO d0_meta VALUES(?1,?2) ON CONFLICT(key) DO UPDATE SET value=excluded.value"},
    {"d0_objects","NEW.id,NEW.kind,NEW.hash,NEW.data","iibb",
     "INSERT INTO d0_objects VALUES(?1,?2,?3,?4)"},
    {"d0_entries","NEW.owner,NEW.slot,NEW.key,NEW.value","iibb",
     "INSERT INTO d0_entries VALUES(?1,?2,?3,?4) "
     "ON CONFLICT(owner,slot,key) DO UPDATE SET value=excluded.value"},
    {"d0_programs","NEW.key,NEW.value","bi","INSERT INTO d0_programs VALUES(?1,?2)"},
    {"d0_guard_programs","NEW.key,NEW.value","bi","INSERT INTO d0_guard_programs VALUES(?1,?2)"},
    {"l0_programs","NEW.key,NEW.value","bi","INSERT INTO l0_programs VALUES(?1,?2)"},
    {"l0_runtime","NEW.key,NEW.value","tb",
     "INSERT INTO l0_runtime VALUES(?1,?2) ON CONFLICT(key) DO UPDATE SET value=excluded.value"},
};

struct RecoveryCapture {
    Writer writer;
    std::size_t maximum=0;
    bool active=false, journal_full=false;

    void require(std::size_t bytes) {
        if(bytes>maximum-writer.data.size()){
            journal_full=true;
            throw std::length_error("recovery journal limit exceeded");
        }
    }
    void integer(std::uint64_t value) {
        std::size_t bytes=1;
        for(auto high=value>>7;high;high>>=7)++bytes;
        require(bytes);
        writer.u(value);
    }
    static void capture(sqlite3_context* context,int argc,sqlite3_value** fields) noexcept {
        auto& capture=*static_cast<RecoveryCapture*>(sqlite3_user_data(context));
        if(!capture.active)return;
        try{
            if(!argc)throw std::invalid_argument("missing recovery table");
            const auto tag=sqlite3_value_int(fields[0]);
            if(tag<0||static_cast<std::size_t>(tag)>=std::size(recovery_tables))
                throw std::invalid_argument("unknown recovery table");
            const auto* types=recovery_tables[tag].types;
            if(static_cast<std::size_t>(argc-1)!=std::strlen(types))
                throw std::invalid_argument("invalid recovery row width");
            capture.integer(static_cast<unsigned>(tag));
            for(int i=1;i<argc;++i){
                if(types[i-1]=='i'){
                    capture.integer(static_cast<std::uint64_t>(sqlite3_value_int64(fields[i])));
                    continue;
                }
                const auto* data=types[i-1]=='b'?sqlite3_value_blob(fields[i]):
                    static_cast<const void*>(sqlite3_value_text(fields[i]));
                const auto count=static_cast<std::size_t>(sqlite3_value_bytes(fields[i]));
                if(count&&!data)throw std::bad_alloc();
                capture.integer(count);
                capture.require(count);
                if(count)capture.writer.data.append(static_cast<const char*>(data),count);
            }
        }catch(const std::bad_alloc&){
            sqlite3_result_error_nomem(context);
        }catch(...){
            sqlite3_result_error(context,capture.journal_full?
                "recovery journal limit exceeded":"invalid recovery row",-1);
        }
    }

    void install(Sql& sql) {
        sql.check(sqlite3_create_function_v2(sql.db,"pid_recovery_capture",-1,SQLITE_UTF8,
                                            this,capture,nullptr,nullptr,nullptr));
        for(std::size_t tag=0;tag<std::size(recovery_tables);++tag){
            const auto& table=recovery_tables[tag];
            for(const auto* verb:{"INSERT","UPDATE"}){
                // Objects and bindings are immutable. Other tables have upserts.
                if(std::string_view(verb)=="UPDATE"&&tag!=0&&tag!=2&&tag!=6)continue;
                const auto trigger=std::string("CREATE TEMP TRIGGER recovery_")+table.name+"_"+verb+
                    " AFTER "+verb+" ON main."+table.name+" BEGIN SELECT pid_recovery_capture("+
                    std::to_string(tag)+","+table.columns+"); END";
                sql.exec(trigger.c_str());
            }
        }
    }
};

static void backup_recovery_base(Sql& source,Sql& destination){
    auto* backup=sqlite3_backup_init(destination.db,"main",source.db,"main");
    if(!backup){
        destination.check(sqlite3_errcode(destination.db));
        throw std::runtime_error("cannot open SQLite recovery backup");
    }
    const auto status=sqlite3_backup_step(backup,-1);
    const auto finished=sqlite3_backup_finish(backup);
    destination.check(finished);
    if(status!=SQLITE_DONE)throw std::runtime_error("incomplete SQLite recovery backup");
}

static void replay_recovery_rows(Sql& sql,std::string_view data) {
    if(data.empty())return;
    Transaction transaction(sql,"BEGIN IMMEDIATE");
    Reader reader(data);
    std::array<std::unique_ptr<Statement>,std::size(recovery_tables)> statements;
    while(reader.at!=data.size()){
        const auto tag=reader.size();
        if(tag>=statements.size())throw std::invalid_argument("invalid recovery table");
        const auto& table=recovery_tables[tag];
        auto& command=statements[tag];
        if(!command)command=std::make_unique<Statement>(sql,table.replay);
        for(int column=0;table.types[column];++column){
            if(table.types[column]=='i'){
                command->id(column+1,cache_object_id(reader.u()));
                continue;
            }
            const auto count=reader.size();
            if(count>data.size()-reader.at)throw std::invalid_argument("truncated recovery row");
            const auto* value=data.data()+reader.at;
            reader.at+=count;
            const auto bind=table.types[column]=='b'?
                sqlite3_bind_blob64(command->p,column+1,value,count,SQLITE_STATIC):
                sqlite3_bind_text64(command->p,column+1,value,count,SQLITE_STATIC,SQLITE_UTF8);
            sql.check(bind);
        }
        command->step();
        command->reset();
    }
    sql.exec("COMMIT");
}
