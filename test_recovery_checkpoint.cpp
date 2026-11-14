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
}

int main(int argc,char** argv){
    try{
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
