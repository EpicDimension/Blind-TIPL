#include "d0.hpp"

#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#ifdef D0_WINSQLITE
#include <winsqlite/winsqlite3.h>
#else
#include <sqlite3.h>
#endif

namespace {
using Database=std::unique_ptr<sqlite3,decltype(&sqlite3_close)>;

void require(bool condition,const char* message){
    if(!condition)throw std::runtime_error(message);
}

Database open_peer(const std::string& path){
    sqlite3* connection=nullptr;
    const int status=sqlite3_open_v2(path.c_str(),&connection,SQLITE_OPEN_READWRITE,nullptr);
    Database db(connection,sqlite3_close);
    require(status==SQLITE_OK,"cannot open SQLite profile peer");
    return db;
}

void exec(sqlite3* db,const char* command){
    if(sqlite3_exec(db,command,nullptr,nullptr,nullptr)!=SQLITE_OK)
        throw std::runtime_error(sqlite3_errmsg(db));
}

std::string journal_mode(const std::string& path){
    auto db=open_peer(path);
    sqlite3_stmt* statement=nullptr;
    const auto prepared=sqlite3_prepare_v2(db.get(),"PRAGMA journal_mode",-1,&statement,nullptr);
    const std::unique_ptr<sqlite3_stmt,decltype(&sqlite3_finalize)> query(statement,sqlite3_finalize);
    require(prepared==SQLITE_OK&&sqlite3_step(query.get())==SQLITE_ROW,"cannot read SQLite journal mode");
    const auto* value=sqlite3_column_text(query.get(),0);
    require(value!=nullptr,"missing SQLite journal mode");
    return reinterpret_cast<const char*>(value);
}

void profile_check(const std::string& path,bool corrected){
    const d0::ProgramRequest request{d0::Z(7ul), {}};
    const d0::Z horizon(5ul);
    {
        d0::Engine seed;
        seed.analyze(request.pid.v);
        seed.save(path);
    }
    require(journal_mode(path)=="delete","SQLite profile fixture must start in DELETE");

    d0::Engine engine;
    d0::SqliteWindow window(path,d0::SqliteWindow::Mode::wal_full);
    engine.track_console_cache(true);
    auto peer=open_peer(path);
    exec(peer.get(),"BEGIN IMMEDIATE");
    auto source=d0::ResolveSource::cooked;
    const auto root=engine.resolve(request.pid.v,nullptr,path,true,&source,&window);
    require(source==d0::ResolveSource::sqlite,"SQLite profile did not restore the seeded PID");
    require(journal_mode(path)=="delete","resolving through WAL FULL changed journal mode");
    require(!engine.console_checkpoint_pending(),"read-only resolve left a pending checkpoint");

    const auto learn=[&](unsigned long mask){
        const auto following=engine.mask_after_analyzed(root.id,d0::Z(mask).v,horizon.v);
        require(mpz_cmp_ui(following.v,2)==0,"native SQLite profile computed a different mask");
        require(engine.console_checkpoint_pending(),"new successor did not create a pending fact");
    };
    const auto reject_locked=[&](std::string_view mode){
        const auto committed=engine.console_cache_stats().checkpoints;
        bool blocked=false;
        try{
            engine.checkpoint_console(path,request,&window);
        }catch(const std::runtime_error& error){
            const std::string_view message=error.what();
            if(message.find("locked")==std::string_view::npos&&message.find("busy")==std::string_view::npos)
                throw;
            blocked=true;
        }
        require(blocked,"SQLite profile accepted a checkpoint while its peer held the write lock");
        require(engine.console_cache_stats().checkpoints==committed&&engine.console_checkpoint_pending(),
                "SQLite lock lost pending facts or published a checkpoint");
        require(journal_mode(path)==mode,"failed SQLite checkpoint changed journal mode");
    };
    const auto retry=[&]{
        exec(peer.get(),"ROLLBACK");
        window.retry_write();
        require(engine.checkpoint_console(path,request,&window)>0,"unlocked SQLite checkpoint wrote no facts");
        require(!engine.console_checkpoint_pending(),"checkpoint retained already committed facts");
        require(engine.checkpoint_console(path,request,&window)==0,"native no-op checkpoint wrote data");
    };

    learn(1ul);
    reject_locked("delete");
    retry();
    const std::string_view write_mode=corrected?"wal":"delete";
    require(journal_mode(path)==write_mode,"SQLite writer did not select the expected journal");
    exec(peer.get(),"BEGIN IMMEDIATE");
    learn(3ul);
    reject_locked(write_mode);
    retry();
    peer.reset();
    window.close();
    require(journal_mode(path)=="delete","closing SQLite profile did not restore DELETE");

    d0::Engine reopened;
    d0::SqliteWindow read_window(path,d0::SqliteWindow::Mode::wal_full);
    const auto restored=reopened.resolve(request.pid.v,nullptr,path,true,&source,&read_window);
    require(source==d0::ResolveSource::sqlite,"SQLite profile failed to reopen the PID");
    const auto before=reopened.stats().successor_computations;
    for(const unsigned long mask:{1ul,3ul}){
        const auto following=reopened.mask_after_analyzed(restored.id,d0::Z(mask).v,horizon.v);
        require(mpz_cmp_ui(following.v,2)==0,"reopened SQLite profile computed a different mask");
    }
    require(reopened.stats().successor_computations==before,"SQLite profile recomputed a saved successor");
    const auto result=reopened.evaluate_analyzed(restored.id,{d0::Z(3ul),d0::Z(4ul)},horizon.v,0);
    require(result.values.size()==2&&!mpz_cmp_ui(result.values[0].v,0)&&!mpz_cmp_ui(result.values[1].v,7)&&
            result.terminated&&result.has_first_zero&&!mpz_cmp_ui(result.steps.v,1)&&!mpz_cmp_ui(result.first_zero.v,1),
            "reopened SQLite profile computed different state or STOP");
    require(journal_mode(path)=="delete","reopening through WAL FULL changed journal mode");
}
}

int main(int argc,char** argv)try{
    if(argc<2)return 2;
    const std::string_view profile=argv[1];
    const bool corrected=d0::SqliteWindow::wal_full_available();
    std::cout<<sqlite3_sourceid()<<'\n';
    if(profile=="normal"&&argc==2)return 0;
    if((profile!="normal"&&profile!="corrected")||argc!=3)return 2;
    if(profile=="corrected")require(corrected,"Corrected profile requires corrected native SQLite");
    profile_check(argv[2],corrected);
    return 0;
}catch(const std::exception& error){
    std::cerr<<error.what()<<'\n';
    return 1;
}
