// Tooling adapter: include the production generic TU unchanged to reuse cook_flat.
// Link without l0_generic.o. No production API or source is modified.
#include "d0.hpp"
#include "l0_control.hpp"
#include "l0_topology.hpp"
#include "l0_generic.cpp"
#ifdef _WIN32
#include <winsqlite/winsqlite3.h>
#else
#include <sqlite3.h>
#endif
#include <chrono>
#include <iostream>
#include <sstream>
#include <string>
using U=std::uint64_t;
namespace census64 {
struct Db {
    sqlite3* p=nullptr;
    explicit Db(const std::string& path){if(sqlite3_open(path.c_str(),&p)!=SQLITE_OK)throw std::runtime_error("cannot open census database");sqlite3_busy_timeout(p,60000);exec("PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL;PRAGMA temp_store=MEMORY;");}
    ~Db(){if(p)sqlite3_close(p);}
    void exec(const char* sql){char* msg=nullptr;if(sqlite3_exec(p,sql,nullptr,nullptr,&msg)!=SQLITE_OK){std::string text=msg?msg:"SQLite failure";sqlite3_free(msg);throw std::runtime_error(text);}}
};
struct Statement {
    sqlite3_stmt* p=nullptr;
    Statement(Db& db,const char* sql){if(sqlite3_prepare_v2(db.p,sql,-1,&p,nullptr)!=SQLITE_OK)throw std::runtime_error(sqlite3_errmsg(db.p));}
    ~Statement(){sqlite3_finalize(p);}
    void reset(){sqlite3_reset(p);sqlite3_clear_bindings(p);}
    void text(int at,const std::string& s){sqlite3_bind_text(p,at,s.data(),static_cast<int>(s.size()),SQLITE_TRANSIENT);}
    void blob(int at,const std::string& s){sqlite3_bind_blob(p,at,s.data(),static_cast<int>(s.size()),SQLITE_TRANSIENT);}
    void number(int at,U x){if(x>U(INT64_MAX))throw std::runtime_error("census SQLite integer overflow");sqlite3_bind_int64(p,at,static_cast<sqlite3_int64>(x));}
    int step(){int rc=sqlite3_step(p);if(rc!=SQLITE_ROW&&rc!=SQLITE_DONE)throw std::runtime_error(sqlite3_errmsg(sqlite3_db_handle(p)));return rc;}
};
std::vector<pid_row> decode_key(const void* raw,int bytes,std::size_t& width){const auto* p=static_cast<const unsigned char*>(raw);if(bytes<3||p[0]!=1)throw std::runtime_error("invalid census word key");width=p[1];const auto count=p[2];int at=3;std::vector<pid_row> rows(count);for(auto& row:rows)for(unsigned r=0;r<3;++r){if(at>=bytes)throw std::runtime_error("short census word key");row.size[r]=p[at++];if(row.size[r]>2||at+static_cast<int>(row.size[r])>bytes)throw std::runtime_error("invalid census word role");for(unsigned j=0;j<row.size[r];++j){auto v=p[at++];if(v>=width)throw std::runtime_error("invalid census word index");row.variable[r][j]=v;}}if(at!=bytes)throw std::runtime_error("trailing census word bytes");return rows;}
void schema(Db& db){db.exec("CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);CREATE TABLE IF NOT EXISTS pending_words(id INTEGER PRIMARY KEY,key BLOB UNIQUE NOT NULL,width INTEGER NOT NULL,ndeltas INTEGER NOT NULL,program_json TEXT NOT NULL,min_pid TEXT NOT NULL,weight_occurrences INTEGER NOT NULL DEFAULT 0,pid_weight INTEGER NOT NULL DEFAULT 0);CREATE TABLE IF NOT EXISTS signatures(id INTEGER PRIMARY KEY,key BLOB UNIQUE NOT NULL,weight INTEGER NOT NULL,min_offset INTEGER NOT NULL);CREATE TABLE IF NOT EXISTS chunks(offset INTEGER PRIMARY KEY,count INTEGER NOT NULL,map2bit BLOB NOT NULL,memberships BLOB NOT NULL,report_json TEXT NOT NULL);CREATE TABLE IF NOT EXISTS word_classes(word_id INTEGER PRIMARY KEY,proof_kind INTEGER NOT NULL,flat INTEGER NOT NULL,global_proof INTEGER NOT NULL,control_label TEXT NOT NULL,control_reason TEXT NOT NULL,all_clocks INTEGER NOT NULL,regions INTEGER NOT NULL,cycles INTEGER NOT NULL,complex_cycles INTEGER NOT NULL,topology_json TEXT NOT NULL,cold_ns INTEGER NOT NULL); ");}
std::string topology_json(const d0::l0::Topology& t){std::ostringstream out;out<<"{\"broad\":\""<<t.broad<<"\",\"d1_banks\":";if(t.d1_banks)out<<"[\""<<(*t.d1_banks)[0]<<"\",\""<<(*t.d1_banks)[1]<<"\"]";else out<<"null";out<<",\"ordinary_scc_sizes\":[";for(std::size_t i=0;i<t.ordinary_cycles.size();++i){if(i)out<<',';out<<t.ordinary_cycles[i].size();}out<<"],\"delta_scc_sizes\":[";for(std::size_t i=0;i<t.delta_return_groups.size();++i){if(i)out<<',';out<<t.delta_return_groups[i].size();}out<<"],\"mutable_guards\":"<<t.mutable_guards.size()<<",\"monotone_guards\":"<<t.monotone_guards.size()<<",\"immutable_guards\":"<<t.immutable_guards.size()<<'}';return out.str();}
}
namespace census64 {
struct CatalogRow {U id=0;std::string key;int kind=-1;};
struct Classification {U id=0,kind=0,cold=0;bool flat=false;std::string weights,weights2,topology,label,reason;U clocks=0,regions=0,cycles=0,complex=0;};
std::string weights_json(const d0::Vector& values){std::ostringstream out;out<<'[';for(std::size_t j=0;j<values.size();++j){if(j)out<<',';out<<values[j].str();}out<<']';return out.str();}
void classify_schema(Db& db){schema(db);db.exec("CREATE TABLE IF NOT EXISTS word_domains(word_id INTEGER PRIMARY KEY,proof_kind INTEGER NOT NULL,global_proof INTEGER NOT NULL,weights_json TEXT NOT NULL,weights2_json TEXT NOT NULL,topology_json TEXT NOT NULL,cold_ns INTEGER NOT NULL);");}
std::vector<CatalogRow> read_batch(Db& db,bool domains,bool scoped,U after,U batch,U worker,U workers){
    const std::string table=domains?"word_domains":"word_classes";
    const std::string sql="SELECT w.id,w.key,d.proof_kind FROM pending_words w LEFT JOIN word_domains d ON d.word_id=w.id WHERE w.id>? AND (w.id % ?)=? AND NOT EXISTS(SELECT 1 FROM "+table+" c WHERE c.word_id=w.id)"+(scoped?" AND COALESCE(d.proof_kind,0) NOT IN(1,2)":"")+" ORDER BY w.id LIMIT ?";
    Statement query(db,sql.c_str());query.number(1,after);query.number(2,workers);query.number(3,worker);query.number(4,batch);std::vector<CatalogRow> rows;
    while(query.step()==SQLITE_ROW){CatalogRow row;row.id=static_cast<U>(sqlite3_column_int64(query.p,0));const auto* raw=static_cast<const char*>(sqlite3_column_blob(query.p,1));row.key.assign(raw,static_cast<std::size_t>(sqlite3_column_bytes(query.p,1)));if(sqlite3_column_type(query.p,2)!=SQLITE_NULL)row.kind=sqlite3_column_int(query.p,2);rows.push_back(std::move(row));}
    return rows;
}
Classification calculate(const CatalogRow& row,bool domains){
    Classification result;result.id=row.id;std::size_t width=0;auto rows=decode_key(row.key.data(),static_cast<int>(row.key.size()),width);
    const auto begin=std::chrono::steady_clock::now();
    int kind=row.kind;
    if(domains||kind<0){d0::l0::Program plan(width,rows);const auto proof=plan.certificate();kind=static_cast<int>(proof.kind);result.weights=weights_json(proof.weights);result.weights2=weights_json(proof.weights2);}
    result.kind=static_cast<U>(kind);
    if(domains){result.topology=topology_json(d0::l0::describe_topology(width,rows));}
    else{
        auto report=d0::l0::classify_control(width,rows);
        result.label=report.label;result.reason=report.reason;result.clocks=report.all_clocks();result.regions=report.regions.size();result.cycles=report.cycles.size();result.complex=report.complex_cycles.size();
        result.topology=topology_json(d0::l0::describe_topology(width,rows));
        // This is the same candidate constructor called by Program::prepare_flat.
        // With no shared Ledger, admission is independent of enumeration order.
        if(kind!=0)result.flat=static_cast<bool>(d0::l0::cook_flat(width,rows,std::move(report),d0::l0::Limits()));
    }
    result.cold=static_cast<U>(std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-begin).count());return result;
}
void save_batch(Db& db,const std::vector<Classification>& rows,bool domains){
    db.exec("BEGIN IMMEDIATE");try{
        if(domains){Statement save(db,"INSERT OR IGNORE INTO word_domains VALUES(?,?,?,?,?,?,?)");for(const auto& row:rows){save.reset();save.number(1,row.id);save.number(2,row.kind);save.number(3,row.kind==1||row.kind==2);save.text(4,row.weights);save.text(5,row.weights2);save.text(6,row.topology);save.number(7,row.cold);save.step();}}
        else{Statement save(db,"INSERT OR IGNORE INTO word_classes VALUES(?,?,?,?,?,?,?,?,?,?,?,?)");for(const auto& row:rows){save.reset();save.number(1,row.id);save.number(2,row.kind);save.number(3,row.flat);save.number(4,row.kind==1||row.kind==2);save.text(5,row.label);save.text(6,row.reason);save.number(7,row.clocks);save.number(8,row.regions);save.number(9,row.cycles);save.number(10,row.complex);save.text(11,row.topology);save.number(12,row.cold);save.step();}}
        db.exec("COMMIT");
    }catch(...){db.exec("ROLLBACK");throw;}
}
void classify_catalog(Db& db,bool domains,bool scoped,U limit,U worker,U workers,U batch){
    if(!workers||worker>=workers||!batch)throw std::runtime_error("require 0<=worker<workers and batch>0");classify_schema(db);
    U done=0,last=0;const auto begin=std::chrono::steady_clock::now();
    while(!limit||done<limit){auto input=read_batch(db,domains,scoped,last,limit?std::min(batch,limit-done):batch,worker,workers);if(input.empty())break;
        std::vector<Classification> output;output.reserve(input.size());for(const auto& row:input){output.push_back(calculate(row,domains));last=row.id;}
        // No SQL transaction or SELECT cursor is held during expensive work.
        save_batch(db,output,domains);done+=output.size();std::cout<<"{\"status\":\"BATCH_PASS\",\"mode\":\""<<(domains?"domains":scoped?"control_scoped":"control")<<"\",\"worker\":"<<worker<<",\"workers\":"<<workers<<",\"done\":"<<done<<",\"last_word\":"<<last<<",\"seconds\":"<<std::chrono::duration<double>(std::chrono::steady_clock::now()-begin).count()<<"}"<<std::endl;
    }
    std::cout<<"{\"status\":\"PASS\",\"worker\":"<<worker<<",\"done\":"<<done<<",\"seconds\":"<<std::chrono::duration<double>(std::chrono::steady_clock::now()-begin).count()<<"}"<<std::endl;
}
}
int main(int argc,char** argv)try{
    if(argc<3||argc>7)throw std::runtime_error("usage: census_l0_u64_classify domains|control|control_scoped DB [LIMIT=0] [WORKER=0] [WORKERS=1] [BATCH=128]");
    const std::string mode=argv[1];if(mode!="domains"&&mode!="control"&&mode!="control_scoped")throw std::runtime_error("invalid classification mode");
    census64::Db db(argv[2]);census64::classify_catalog(db,mode=="domains",mode=="control_scoped",argc>3?std::stoull(argv[3]):0,argc>4?std::stoull(argv[4]):0,argc>5?std::stoull(argv[5]):1,argc>6?std::stoull(argv[6]):128);return 0;
}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
