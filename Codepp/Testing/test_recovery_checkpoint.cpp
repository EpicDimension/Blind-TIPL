#include "d0.hpp"
#include "worker_process.hpp"
#include <chrono>
#include <filesystem>
#include <iostream>
#include <stdexcept>

namespace {
using d0::Engine;
using d0::RecoveryCache;
using d0::RecoveryId;
using d0::RecoveryKind;
using d0::Vector;
using d0::Z;

void require(bool condition,const char* why){
    if(!condition)throw std::runtime_error(why);
}
void environment(const char* key,const char* value){
#ifdef _WIN32
    require(_putenv_s(key,value?value:"")==0,"cannot set worker memory test environment");
#else
    require((value?setenv(key,value,1):unsetenv(key))==0,"cannot set worker memory test environment");
#endif
}
void memory_policy(){
    using d0::worker::memory_limit;
    constexpr auto mib=std::size_t{1}<<20;
    constexpr auto normal=d0::worker::address_sanitized?0:1024*mib;
    environment("PID_WORKER_MEMORY_MB",nullptr);
    environment("PID_TEST_SANITIZED",nullptr);
    environment("ASAN_OPTIONS","detect_leaks=0");
    require(memory_limit()==normal,"ASAN_OPTIONS changed the default worker memory limit");
    environment("PID_TEST_SANITIZED","0");
    require(memory_limit()==normal,"false suite profile changed the worker memory limit");
    environment("PID_TEST_SANITIZED","1");
    require(memory_limit()==0,"sanitized suite could not select its memory policy");
    environment("PID_WORKER_MEMORY_MB","24");
    require(memory_limit()==24*mib,"explicit worker memory limit lost precedence");
}

void cancelled_frame_retires_process(const char* executable){
    d0::console::SweepSignal signal;
    d0::worker::Process process;
    process.watch(signal);
    process.start(executable,"--cancellation-peer");
    require(process.receive()=="ready","worker fixture did not start");
    d0::console::sweep_interrupted.store(true,std::memory_order_relaxed);
    try{
        process.receive();
    }catch(const d0::worker::Lost& error){
        require(std::string_view(error.what())=="GMP worker interrupted","wrong interruption diagnostic");
        require(!process.running()&&process.failed(),"cancelled worker channel was left open");
        return;
    }
    throw std::runtime_error("worker receive ignored cancellation");
}
void expected(const d0::ExactEvaluation& result,std::size_t width,
              unsigned long count,unsigned long first,unsigned long last){
    require(result.values.size()==width,"recovered state width");
    require(mpz_cmp_ui(result.values.front().v,first)==0,"recovered initial variable");
    require(mpz_cmp_ui(result.values.back().v,last)==0,"recovered final variable");
    const bool stopped=first==0;
    require(result.terminated==stopped,"recovered STOP signal");
    if(stopped)require(result.has_first_zero&&mpz_cmp_ui(result.first_zero.v,count)==0,"recovered STOP date");
    require(mpz_cmp_ui(result.steps.v,count)==0,"recovered time");
}

struct ScratchDatabase {
    std::filesystem::path path;

    ScratchDatabase(const std::filesystem::path& directory,const char* name){
        const auto stamp=std::chrono::steady_clock::now().time_since_epoch().count();
        path=directory/(std::string(name)+"-"+std::to_string(stamp)+".sqlite");
    }
    ~ScratchDatabase(){
        std::error_code ignored;
        std::filesystem::remove(path,ignored);
    }
    std::string name()const{return path.u8string();}
};

void load_tracked_engine(const std::filesystem::path& directory){
    const Z move(7ul),one(1ul),three(3ul),guarded(9ul),eight(8ul);
    const ScratchDatabase file(directory,"tracked-restore");
    const auto path=file.name();
    Engine seed;
    seed.cook(move.v);
    seed.save(path);
    Engine measured;
    measured.track_console_cache(false);
    measured.load(path);
    Engine untracked;
    untracked.load(path);
    require(measured.retained_bytes()>untracked.retained_bytes(),
            "load discarded the memory-only tracker");

    RecoveryCache journal;
    Engine restored;
    restored.track_recovery_cache();
    restored.require_console_checkpoint();
    require(!restored.checkpoint_recovery(journal,{},1u<<20).journal_full,
            "empty tracked snapshot failed");
    require(restored.empty(),"tracking made an empty engine nonempty");
    const auto before=restored.console_cache_stats();
    require(before.checkpoints==1&&before.full_checkpoints==1,"missing tracked snapshot counters");
    restored.load(path);
    const auto after=restored.console_cache_stats();
    require(after.checkpoints==before.checkpoints&&after.full_checkpoints==before.full_checkpoints,
            "load discarded the recovery tracker");
    const auto cooked=restored.cook(move.v);
    expected(restored.evaluate_exact(cooked.id,{Z(3ul),Z(7ul)},eight.v,0),2,1,0,10);
    require(restored.console_checkpoint_pending(),"loaded objects were not marked for publication");
    const auto loaded=restored.checkpoint_recovery(journal,{{RecoveryKind::prepared,cooked.id}},1u<<20);
    require(!loaded.changes.empty()&&!loaded.journal_full,"loaded objects were not published");
    require(restored.console_cache_stats().full_checkpoints==2,"loaded objects did not establish a base");
    restored.trajectory(cooked.id,three.v);
    const auto extra=restored.cook(guarded.v);
    const auto learned=restored.checkpoint_recovery(journal,{{RecoveryKind::prepared,extra.id}},1u<<20);
    require(!learned.changes.empty()&&!learned.journal_full,"tracking did not record subsequent learning");
    require(restored.console_cache_stats().full_checkpoints==2,"learning forced a new full checkpoint");

    Engine reopened;
    const auto ids=reopened.restore_recovery(journal,{loaded.ids.at(0),learned.ids.at(0)});
    require(reopened.cook(move.v).id==ids.at(0).id,"loaded prepared PID missing in journal");
    require(reopened.cook(guarded.v).id==ids.at(1).id,"incremental prepared PID missing in journal");
    expected(reopened.evaluate_exact(ids[0].id,{Z(3ul),Z(7ul)},one.v,0),2,1,0,10);
}

void prepared_console_checkpoints(const std::filesystem::path& directory){
    const Z eight(8ul),three(3ul);
    for(unsigned long pid:{7ul,9ul}){
        const bool guarded=pid==9ul;
        const Z mask(guarded?7ul:1ul);
        const Vector values=guarded?Vector{Z(3ul),Z(1ul),Z(7ul)}:Vector{Z(3ul),Z(7ul)};
        const ScratchDatabase file(directory,"prepared-checkpoint");
        const auto path=file.name();
        const d0::ProgramRequest request{Z(pid),{}};
        Engine engine;
        engine.track_console_cache(true);
        // Exercise adding either kind of PID binding after the other was saved.
        if(guarded){
            engine.analyze(request.pid.v);
            require(engine.checkpoint_console(path,request)>0,"analyzed root was not checkpointed");
        }
        const auto cooked=engine.cook(request.pid.v);
        engine.trajectory(cooked.id,mask.v);
        require(engine.checkpoint_console(path,request)>0,"prepared root was not checkpointed");
        engine.trajectory(cooked.id,three.v);
        require(engine.checkpoint_console(path,request)>0,"new prepared facts were not checkpointed");
        if(!guarded){
            engine.analyze(request.pid.v);
            require(engine.checkpoint_console(path,request)>0,"second PID binding was not checkpointed");
        }
        const auto stats=engine.console_cache_stats();
        require(stats.full_checkpoints==0,"tracked prepared roots forced a full checkpoint");
        require(engine.checkpoint_console(path,request)==0,"prepared no-op checkpoint wrote data");
        const auto hot=engine.console_cache_stats();
        require(hot.empty_checkpoints==stats.empty_checkpoints+1&&
                hot.objects_visited==stats.objects_visited&&hot.facts_visited==stats.facts_visited,
                "an already saved prepared root did not use its empty checkpoint");

        Engine reopened;
        require(reopened.load_selected(path,{request},true)==1,"prepared PID was not selected");
        const auto restored=reopened.cook(request.pid.v);
        const auto analyzed=reopened.analyze(request.pid.v);
        const auto hits=reopened.stats();
        require(hits.cook_hits==1&&hits.analysis_hits==1,"one of the two PID bindings was lost");
        reopened.trajectory(restored.id,mask.v);
        reopened.trajectory(restored.id,three.v);
        require(reopened.stats().successor_computations==hits.successor_computations,
                "incremental prepared checkpoint lost learned successors");
        expected(reopened.evaluate_exact(restored.id,values,eight.v,0),values.size(),1,0,10);
        expected(reopened.evaluate_analyzed(analyzed.id,values,eight.v,0),values.size(),1,0,10);

        const ScratchDatabase other(directory,"prepared-rebase");
        require(engine.checkpoint_console(other.name(),request)>0,"rebase did not save the root");
        require(engine.console_cache_stats().full_checkpoints==1,"new database did not trigger rebase");
    }

    const ScratchDatabase file(directory,"prepared-late-tracker");
    const auto path=file.name();
    const d0::ProgramRequest request{Z(7ul),{}};
    Engine late;
    const auto cooked=late.cook(request.pid.v);
    late.trajectory(cooked.id,Z(1ul).v);
    late.track_console_cache(true);
    require(late.checkpoint_console(path,request)>0,"late tracker did not save its base");
    require(late.console_cache_stats().full_checkpoints==1,"incomplete manifest skipped the full save");
    late.trajectory(cooked.id,three.v);
    require(late.checkpoint_console(path,request)>0,"late tracker did not save new facts");
    require(late.console_cache_stats().full_checkpoints==1,"late tracker repeated its full save");
}

void independent_service_checkpoints(const std::filesystem::path& directory){
    const ScratchDatabase service(directory,"service-checkpoint");
    const ScratchDatabase console(directory,"service-console");
    const d0::ProgramRequest first{Z(7ul),{}}, second{Z(11ul),{}}, third{Z(9ul),{}};
    Engine engine;
    engine.track_recovery_cache();
    engine.analyze(first.pid.v);
    require(engine.checkpoint_service(service.name()).full,"service base was not saved");
    require(!engine.checkpoint_service(service.name()).written,"service repeated a direct checkpoint");
    engine.analyze(second.pid.v);
    require(engine.checkpoint_console(console.name(),second)>0,"console did not save its root");
    const auto from_console=engine.checkpoint_service(service.name());
    require(from_console.written&&!from_console.full&&from_console.bytes>0,
            "service lost facts when the console cleared its pending changes");
    engine.analyze(third.pid.v);
    const auto direct=engine.checkpoint_service(service.name());
    require(direct.written&&!direct.full&&direct.bytes>0,"service did not save live changes directly");
    require(engine.checkpoint_console(console.name(),third)>0,"service cleared the console's pending changes");
    require(!engine.checkpoint_service(service.name()).written,"console restaged confirmed service changes");
    Engine restored;
    require(restored.load_selected(service.name(),{first,second,third},true)==3,
            "service restore lost confirmed program bindings");
}

void first_service_miss_after_load(const std::filesystem::path& directory){
    const ScratchDatabase file(directory,"service-before-recovery");
    const auto path=file.name();
    const d0::ProgramRequest move{Z(7ul),{}}, call{Z(283ul),{}}, delta{Z(9490ul),{}};
    const Z one(1ul), eight(8ul), thousand(1000ul);
    const Vector values{Z(7ul),Z(3ul),Z(0ul),Z(0ul)};
    const Vector recurrent{Z(7ul),Z(3ul),Z(0ul)};
    Engine seed;
    seed.analyze(move.pid.v);
    seed.save(path);

    Engine engine;
    engine.track_recovery_cache(true);
    engine.load(path);
    require(!engine.checkpoint_service(path).written,"clean service reload repeated a checkpoint");
    const auto root=engine.analyze(call.pid.v);
    const auto flat=engine.analyze(delta.pid.v);
    expected(engine.evaluate_analyzed(root.id,values,eight.v,0),4,1,0,3);
    const auto date=engine.first_zero_known_until(flat.id,recurrent,thousand.v,0);
    require(date.status==d0::BoundedStatus::never,"incorrect recurrent STOP result");
    const auto saved=engine.checkpoint_service(path);
    require(saved.written&&!saved.full&&saved.bytes>0,"cold service miss forced a full checkpoint");
    require(!engine.checkpoint_service(path).written,"service duplicated its confirmed delta");

    RecoveryCache recovery;
    const std::vector<RecoveryId> roots{{RecoveryKind::analysis,root.id},{RecoveryKind::analysis,flat.id}};
    require(engine.checkpoint_recovery(recovery,roots,0).journal_full,"recovery bypassed its journal limit");
    const auto initial=engine.checkpoint_recovery(recovery,roots,1u<<20);
    require(!initial.journal_full&&initial.ids.size()==2&&engine.console_cache_stats().full_checkpoints==1,
            "service saving lost the recovery store's independent baseline");
    require(!engine.checkpoint_service(path).written,"recovery repeated confirmed service facts");

    Engine restarted;
    const auto loaded=restarted.restore_recovery(recovery,initial.ids);
    require(restarted.analyze(call.pid.v).id==loaded.at(0).id,"recovery lost the new hierarchy");
    require(restarted.analyze(delta.pid.v).id==loaded.at(1).id,"recovery lost the new flat program");
    expected(restarted.evaluate_analyzed(loaded.at(0).id,values,eight.v,0),4,1,0,3);

    Engine reopened;
    require(reopened.load_selected(path,{move,call,delta},true)==3,"service lost a persisted binding");
    expected(reopened.evaluate_analyzed(reopened.analyze(call.pid.v).id,values,eight.v,0),4,1,0,3);
    const auto confirmed=reopened.first_zero_known_until(reopened.analyze(delta.pid.v).id,recurrent,thousand.v,0);
    require(confirmed.status==date.status&&mpz_cmp(confirmed.steps.v,date.steps.v)==0,
            "service reopening changed the recurrent STOP result");
}
}

int main(int argc,char** argv){
    try{
        if(argc==2&&std::string_view(argv[1])=="--cancellation-peer"){
            d0::worker::prepare_process();
            d0::worker::write_frame(std::cout,"ready");
            std::string request;
            d0::worker::read_frame(std::cin,request);
            return 0;
        }
        cancelled_frame_retires_process(argv[0]);
        memory_policy();
        if(!RecoveryCache::available())return 0;
        constexpr std::size_t plenty=1u<<20;
        RecoveryCache working;
        Engine engine;
        engine.track_recovery_cache();
        const Z move(7ul),call(151ul),one(1ul),eight(8ul);
        const auto root=engine.analyze(call.v);
        const auto child=engine.child(root.id,0,0);
        require(!child.analysis.components.empty(),"missing child component");
        const auto prepared=engine.cook(move.v);
        d0::Matrix matrix;
        matrix.n=2;
        matrix.a={Z(2ul),Z(1ul),Z(1ul),Z(1ul)};
        const auto anonymous=engine.from_matrix(matrix);
        const auto initial=engine.checkpoint_recovery(working,{
            {RecoveryKind::analysis,root.id},{RecoveryKind::analysis,child.analysis.id},
            {RecoveryKind::word,child.analysis.components.front().word_id},
            {RecoveryKind::prepared,prepared.id},{RecoveryKind::prepared,anonymous.id},
            {RecoveryKind::matrix,anonymous.matrix_id},{RecoveryKind::support,anonymous.support_id}
        },plenty);
        require(!initial.changes.empty()&&initial.ids.size()==7&&!initial.journal_full,"initial recovery");
        const Vector values{Z(3ul),Z(5ul),Z(7ul)};
        const auto result=engine.evaluate_analyzed(root.id,values,eight.v,0);
        expected(result,3,1,0,12);
        auto route=engine.trajectory(anonymous.id,Z(3ul).v);
        require(!route.cycle.empty(),"anonymous trajectory");
        const auto declined=engine.checkpoint_recovery(working,{},0);
        require(declined.journal_full&&declined.changes.empty()&&declined.ids.empty(),"bounded journal rollback");
        const auto learned=engine.checkpoint_recovery(working,{},plenty);
        require(!learned.changes.empty()&&!learned.journal_full,"retry lost learning");
        const auto clean=engine.checkpoint_recovery(working,{},0);
        require(!clean.journal_full&&clean.changes.empty(),"hot checkpoint wrote data");
        require(engine.console_cache_stats().full_checkpoints==0,"work used complete snapshots");

        d0::worker::Journal journal;
        journal.append(initial.changes);
        const auto first_block=journal.bytes();
        try{
            // The oversized append must not affect the confirmed prefix.
            const std::string rejected(1u<<16,'x');
            journal.append(rejected,0);
            throw std::logic_error("accepted a delta outside the journal budget");
        }catch(const std::length_error&){
            require(journal.bytes()==first_block,"rejected append changed journal");
        }
        journal.append(learned.changes);
        RecoveryCache restarted;
        unsigned blocks=0;
        journal.replay([&](std::string_view rows){
            restarted.replay(rows);
            ++blocks;
        });
        require(blocks==1,"small recovery deltas were not coalesced");
        Engine reopened;
        const auto ids=reopened.restore_recovery(restarted,initial.ids);
        require(reopened.analyze(call.v).id==ids[0].id,"root PID lost binding");
        require(reopened.child(ids[0].id,0,0).analysis.id==ids[1].id,"child lost binding");
        require(reopened.describe_analysis(ids[1].id).components.front().word_id==ids[2].id,
                "child word lost binding");
        require(reopened.cook(move.v).id==ids[3].id,"prepared PID lost binding");
        require(reopened.describe(ids[4].id).matrix_id==ids[5].id,"matrix lost binding");
        require(reopened.describe(ids[4].id).support_id==ids[6].id,"support lost binding");
        expected(reopened.evaluate_analyzed(ids[0].id,values,eight.v,0),3,1,0,12);
        const auto evaluated=reopened.apply(ids[4].id,{Z(3ul),Z(4ul)},one.v);
        require(mpz_cmp_ui(evaluated[0].v,10)==0&&mpz_cmp_ui(evaluated[1].v,7)==0,"wrong anonymous state");
        const auto before=reopened.stats().successor_computations;
        reopened.trajectory(ids[4].id,Z(3ul).v);
        require(before==reopened.stats().successor_computations,"recomputed saved successor");
        const auto scratch=argc==2?std::filesystem::u8path(argv[1]):
            std::filesystem::current_path()/"build";
        std::filesystem::create_directories(scratch);
        load_tracked_engine(scratch);
        prepared_console_checkpoints(scratch);
        independent_service_checkpoints(scratch);
        first_service_miss_after_load(scratch);
        if(argc==2){
            const auto path=std::filesystem::u8path(argv[1]);
            const auto number=std::chrono::steady_clock::now().time_since_epoch().count();
            const auto local=(path/("checkpoint-mounted-"+std::to_string(number)+".sqlite")).u8string();
            try{
                reopened.save(local);
                Engine mounted;
                mounted.track_console_cache(true);
                const auto selected=mounted.resolve(call.v,nullptr,local);
                expected(mounted.evaluate_analyzed(selected.id,values,eight.v,0),3,1,0,12);
                RecoveryCache fallback;
                const auto snapshot=mounted.checkpoint_recovery_for(fallback,call.v,nullptr,plenty);
                require(!snapshot.changes.empty()&&!snapshot.journal_full,"missing mounted fallback");
                RecoveryCache rebuilt;
                rebuilt.replay(snapshot.changes);
                Engine recovered;
                recovered.restore_recovery(rebuilt,{});
                const auto kept=recovered.analyze(call.v);
                expected(recovered.evaluate_analyzed(kept.id,values,eight.v,0),3,1,0,12);
                std::filesystem::remove(std::filesystem::u8path(local));
            }catch(...){
                std::error_code error;
                std::filesystem::remove(std::filesystem::u8path(local),error);
                throw;
            }
        }
        std::cout<<"recovery checkpoints passed\n";
    }catch(const std::exception& error){
        std::cerr<<error.what()<<'\n';
        return 1;
    }
}
