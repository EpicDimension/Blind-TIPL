#include "d0.hpp"

#include <filesystem>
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
    const auto idle_memory=engine.memory_profile().retained;
    engine.track_console_cache(true);
    const auto tracked_memory=engine.memory_profile().retained;
    require(tracked_memory>idle_memory,"memory profile omitted checkpoint tracking");
    require(engine.retained_bytes()==tracked_memory,"retained estimates disagree on checkpoint tracking");
    require(engine.console_cache_stats().memory_walks==0,"memory profile forced an incremental console recount");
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

void legacy_wal_check(const std::string& path,bool corrected){
    const d0::ProgramRequest first{d0::Z(7ul), {}}, second{d0::Z(11ul), {}};
    d0::Engine seed;
    seed.analyze(first.pid.v);
    seed.save(path);
    d0::SqliteWindow window(path);
    {
        d0::Engine reader;
        require(reader.load_selected(path,{first},true,&window)==1,"window failed to load DELETE cache");
        require(window.retained_bytes()>0,"window did not retain its DELETE reader");
    }
    auto peer=open_peer(path);
    exec(peer.get(),"PRAGMA journal_mode=WAL");
    require(journal_mode(path)=="wal","peer failed to switch an idle window to WAL");

    const auto read=[&](const d0::ProgramRequest& program){
        d0::Engine reader;
        require(reader.load_selected(path,{program},true,&window)==1,"window lost selected WAL recipe");
        if(!mpz_cmp_ui(program.pid.v,7)){
            const auto root=reader.analyze(program.pid.v);
            const auto result=reader.evaluate_analyzed(root.id,{d0::Z(3ul),d0::Z(4ul)},d0::Z(5ul).v,0);
            require(result.terminated&&result.has_first_zero&&!mpz_cmp_ui(result.first_zero.v,1)&&
                    !mpz_cmp_ui(result.values[0].v,0)&&!mpz_cmp_ui(result.values[1].v,7),
                    "WAL reader changed the state or STOP");
        }
    };
    read(first);
    require((window.retained_bytes()>0)==corrected,"window retained a reader on legacy WAL");

    d0::Engine producer;
    producer.analyze(second.pid.v);
    exec(peer.get(),"BEGIN IMMEDIATE");
    bool busy=false;
    try{producer.save_selected(path,{second},&window);}
    catch(const std::runtime_error& error){
        if(std::string_view(error.what()).find("locked")==std::string_view::npos)throw;
        busy=true;
    }
    require(busy,"window ignored a WAL writer lock");
    read(first);
    exec(peer.get(),"ROLLBACK");
    window.retry_write();
    require(producer.save_selected(path,{second},&window)>0,"unlocked WAL writer lost the pending program");
    read(second);
    require((window.retained_bytes()>0)==corrected,"window retained a legacy WAL handle");
    peer.reset();

    const auto retired=std::filesystem::u8path(path+".moved");
    const auto replacement=path+".replacement";
    seed.save(replacement);
    if(corrected)window.close();
    std::filesystem::rename(std::filesystem::u8path(path),retired);
    std::filesystem::rename(std::filesystem::u8path(replacement),std::filesystem::u8path(path));
    read(first);
    require(window.retained_bytes()>0,"replacement did not reopen a reusable DELETE reader");
    d0::Engine absent;
    require(!absent.load_selected(path,{second},true,&window),"replacement reused a stale WAL binding");
}

void checkpoint_trigger_check(const std::string& path){
    const d0::ProgramRequest request{d0::Z(7ul), {}};
    const d0::Z mask(3ul), horizon(5ul);
    d0::Engine seed;
    seed.analyze(request.pid.v);
    seed.save(path);

    d0::SqliteWindow window(path);
    d0::Engine engine;
    engine.track_console_cache(true);
    const auto root=engine.resolve(request.pid.v,nullptr,path,true,nullptr,&window);
    auto peer=open_peer(path);
    exec(peer.get(),"CREATE TRIGGER refuse_facts BEFORE INSERT ON d0_entries "
                    "BEGIN SELECT RAISE(ABORT,'fixture trigger rejected checkpoint'); END");
    require(!mpz_cmp_ui(engine.mask_after_analyzed(root.id,mask.v,horizon.v).v,2),
            "trigger checkpoint fixture changed its mask");
    bool blocked=false;
    try{engine.checkpoint_console(path,request,&window);}
    catch(const d0::SqliteCheckpointBlocked& error){
        blocked=std::string_view(error.what())=="fixture trigger rejected checkpoint";
    }
    require(blocked&&engine.console_checkpoint_pending(),"trigger failure discarded pending facts");
    exec(peer.get(),"DROP TRIGGER refuse_facts");
    require(engine.checkpoint_console(path,request,&window)>0,"explicit retry lost facts after trigger repair");

    d0::Engine reopened;
    require(reopened.load_selected(path,{request},true)==1,"trigger fixture could not reopen checkpoint");
    const auto restored=reopened.analyze(request.pid.v);
    const auto before=reopened.stats().successor_computations;
    require(!mpz_cmp_ui(reopened.mask_after_analyzed(restored.id,mask.v,horizon.v).v,2)&&
            reopened.stats().successor_computations==before,"trigger repair did not save the learned mask");
}

#ifdef _WIN32
void readonly_repair_check(const std::string& path){
    const d0::ProgramRequest request{d0::Z(7ul), {}};
    const d0::Z mask(3ul), horizon(5ul);
    d0::Engine seed;
    seed.analyze(request.pid.v);
    seed.save(path);
    const auto file=std::filesystem::u8path(path);
    using Perm=std::filesystem::perms;
    using Mode=std::filesystem::perm_options;
    const auto original=std::filesystem::status(file).permissions();
    std::filesystem::permissions(file,Perm::owner_write|Perm::group_write|Perm::others_write,Mode::remove);
    try{
        d0::SqliteWindow window(path);
        d0::Engine engine;
        engine.track_console_cache(true);
        const auto root=engine.resolve(request.pid.v,nullptr,path,true,nullptr,&window);
        const auto retained=window.retained_bytes();
        require(retained>0,"window did not keep a reader for the readonly test");
        require(!mpz_cmp_ui(engine.mask_after_analyzed(root.id,mask.v,horizon.v).v,2),
                "readonly fixture returned a different mask");
        bool refused=false;
        try{engine.checkpoint_console(path,request,&window);}
        catch(const d0::SqliteWriteDenied&){refused=true;}
        require(refused&&engine.console_checkpoint_pending(),"readonly checkpoint lost pending facts");
        require(window.retained_bytes()==retained,"readonly checkpoint did not discard only the writer");

        std::filesystem::permissions(file,original);
        require(engine.checkpoint_console(path,request,&window)>0,"repaired file did not accept pending facts");
        require(!engine.console_checkpoint_pending(),"repaired checkpoint retained committed facts");
        window.close();

        d0::Engine reopened;
        require(reopened.load_selected(path,{request},true)==1,"did not reopen repaired database");
        const auto restored=reopened.analyze(request.pid.v);
        const auto before=reopened.stats().successor_computations;
        require(!mpz_cmp_ui(reopened.mask_after_analyzed(restored.id,mask.v,horizon.v).v,2)&&
                reopened.stats().successor_computations==before,"repaired database lost learned successors");
        const auto result=reopened.evaluate_analyzed(restored.id,{d0::Z(3ul),d0::Z(4ul)},horizon.v,0);
        require(result.terminated&&result.has_first_zero&&!mpz_cmp_ui(result.first_zero.v,1)&&
                !mpz_cmp_ui(result.values[0].v,0)&&!mpz_cmp_ui(result.values[1].v,7),
                "repaired database changed state or STOP");
    }catch(...){
        std::error_code ignored;
        std::filesystem::permissions(file,original,ignored);
        throw;
    }
}
#endif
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
    legacy_wal_check(std::string(argv[2])+".legacy",corrected);
    checkpoint_trigger_check(std::string(argv[2])+".trigger");
#ifdef _WIN32
    readonly_repair_check(std::string(argv[2])+".readonly");
#endif
    return 0;
}catch(const std::exception& error){
    std::cerr<<error.what()<<'\n';
    return 1;
}
