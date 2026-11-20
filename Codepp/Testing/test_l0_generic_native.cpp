#include "l0_generic.hpp"
#include "l0_control.hpp"
#include "l0_dominant.hpp"
#include "l0_dynamic.hpp"
#include "numeric_limit.hpp"
#include <iostream>
#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <random>
#include <stdexcept>
#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#include <psapi.h>
#endif

namespace {
constexpr d0::l0_dominant::OrderFive large_date_bound{{},{},2,64,3,false};
constexpr auto index_max=std::numeric_limits<std::uint32_t>::max();
static_assert(d0::l0_dominant::cutoff_from_bits(large_date_bound,index_max,index_max)==index_max);
static_assert(d0::l0_dominant::search_end(index_max,true,std::optional<std::uint32_t>(64))==64);
}

static std::size_t gmp_live=0,gmp_peak=0;
static void* tracked_alloc(std::size_t n){void*p=std::malloc(n?n:1);if(!p)std::abort();gmp_live+=n;gmp_peak=std::max(gmp_peak,gmp_live);return p;}
static void* tracked_realloc(void*p,std::size_t old,std::size_t n){void*q=std::realloc(p,n?n:1);if(!q)std::abort();gmp_live=gmp_live-old+n;gmp_peak=std::max(gmp_peak,gmp_live);return q;}
static void tracked_free(void*p,std::size_t n){std::free(p);gmp_live-=n;}
static std::size_t rss(){
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS counters{};if(GetProcessMemoryInfo(GetCurrentProcess(),&counters,static_cast<DWORD>(sizeof counters)))return static_cast<std::size_t>(counters.WorkingSetSize);
#endif
    return 0;
}

/* Standalone oracle executable; production links the same value type from
   d0.cpp.  Defining it here keeps this test independent of Engine internals. */
namespace d0 {
Z::Z(){mpz_init(v);}Z::Z(unsigned long n){mpz_init_set_ui(v,n);}
Z::Z(const std::string&s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::invalid_argument("bad integer");}
Z::Z(const Z&x){mpz_init_set(v,x.v);}Z::Z(Z&&x)noexcept{mpz_init(v);mpz_swap(v,x.v);}Z::~Z(){mpz_clear(v);}
Z& Z::operator=(const Z&x){mpz_set(v,x.v);return *this;}Z& Z::operator=(Z&&x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string out(mpz_sizeinbase(v,10)+3,'\0');mpz_get_str(&out[0],10,v);out.resize(std::char_traits<char>::length(out.c_str()));return out;}
}
using d0::Z;using d0::Vector;
static void require(bool b,const char*s){if(!b)throw std::runtime_error(s);}
static bool same(const Vector&a,const Vector&b){if(a.size()!=b.size())return false;for(std::size_t i=0;i<a.size();++i)if(mpz_cmp(a[i].v,b[i].v))return false;return true;}
static Vector oracle(const std::vector<pid_row>& rows,Vector x,unsigned long t,std::size_t stop,unsigned long& steps){
    steps=0;if(stop<x.size()&&!mpz_sgn(x[stop].v))return x;
    for(;steps<t;){for(const auto&r:rows){bool enabled=true;for(unsigned j=0;j<r.size[1];++j)enabled&=mpz_sgn(x[r.variable[1][j]].v)!=0;
        if(!enabled)continue;Z q=x[r.variable[0][0]];
        if(r.size[0]==2&&mpz_cmp(q.v,x[r.variable[0][1]].v)>0)q=x[r.variable[0][1]];
        for(unsigned j=0;j<r.size[0];++j)mpz_sub(x[r.variable[0][j]].v,x[r.variable[0][j]].v,q.v);
        for(unsigned j=0;j<r.size[2];++j)mpz_add(x[r.variable[2][j]].v,x[r.variable[2][j]].v,q.v);
    }++steps;if(stop<x.size()&&!mpz_sgn(x[stop].v))break;}return x;
}
static void dominant_wide_date_selftest(){
    using namespace d0::l0_dominant;
    const auto proof=certify(Factor{1,-1,-1,-1});
    require(static_cast<bool>(proof),"wide-date test needs the tribonacci proof");
    for(unsigned long date:{40ul,300ul}){
        Z a,b(1),c(1),next;
        for(unsigned long k=2;k<date;++k){
            mpz_add(next.v,a.v,b.v);
            mpz_add(next.v,next.v,c.v);
            mpz_swap(a.v,b.v);
            mpz_swap(b.v,c.v);
            mpz_swap(c.v,next.v);
        }
        Seeds seeds;
        const unsigned long offsets[]={0,1,1,2,4};
        for(std::size_t j=0;j<seeds.size();++j)mpz_sub_ui(seeds[j].v,c.v,offsets[j]);
        const Z exclusive(date),inclusive(date+1),narrow(8);
        require(!first<std::uint8_t>(*proof,seeds,3,narrow.v),"narrow date crossed a finite horizon");
        require(!first<std::uint8_t>(*proof,seeds,3,exclusive.v),"wide date crossed a finite horizon");
        for(mpz_srcptr limit:{static_cast<mpz_srcptr>(nullptr),static_cast<mpz_srcptr>(inclusive.v)}){
            const auto answer=first<std::uint8_t>(*proof,seeds,3,limit);
            require(answer&&mpz_cmp_ui(answer->v,date)==0,"wide date lost an exact STOP");
        }
    }
    const auto quartic=certify(QuarticFactor{1,0,-30,-3,1});
    require(static_cast<bool>(quartic),"wide-date test needs the quartic proof");
    Seeds seeds{Z(4),Z(5),Z(4),Z(4),Z(4)};
    for(auto& seed:seeds)mpz_mul_2exp(seed.v,seed.v,17000000);
    const auto bound=tail_bits(*quartic,seeds);
    require(cutoff_from_bits(*quartic,clipped_index<std::uint32_t>(bound.delta),
                            clipped_index<std::uint32_t>(bound.initial))==index_max,
            "portable quartic witness did not exceed the 32-bit cutoff");
    Z limit;
    mpz_setbit(limit.v,40);
    const auto scaled=first<std::uint32_t>(*quartic,seeds,3,limit.v);
    require(scaled&&mpz_cmp_ui(scaled->v,5)==0,"scaling lost the first post-seed STOP");
    // This adjustment preserves the zero at 5 and leaves the seeds coprime.
    mpz_add_ui(seeds[0].v,seeds[0].v,4);
    mpz_add_ui(seeds[1].v,seeds[1].v,1);
    const auto answer=first<std::uint32_t>(*quartic,seeds,3,limit.v);
    require(answer&&mpz_cmp_ui(answer->v,5)==0,"32-bit cutoff lost the first post-seed STOP");

    const auto cubic=certify(Factor{1,-5,6,-1});
    require(cubic&&cubic->growth==3,"mixed STOP needs the ratio-two proof");
    const Seeds mixed{Z("-28"),Z(1),Z("-27"),Z(3),Z("-23")};
    const auto zero=first(*cubic,mixed,3,limit.v);
    require(!stop_absent(*cubic,mixed)&&zero&&mpz_cmp_ui(zero->v,6)==0,
            "ratio-two proof skipped a mixed-sign STOP");
}
static std::vector<pid_row> cubic_debit() {
    return {{{1,0,2},{{0},{},{1,2}}}, {{1,0,1},{{1},{},{0}}},
            {{1,0,2},{{2},{},{1,3}}}, {{1,0,1},{{1},{},{2}}},
            {{1,0,2},{{3},{},{1,4}}}, {{1,0,1},{{1},{},{3}}},
            {{1,0,2},{{4},{},{1,5}}}, {{1,0,1},{{1},{},{4}}},
            {{2,0,0},{{5,6},{},{}}}};
}
static std::vector<pid_row> rotating_debit(unsigned long period,unsigned copies=0) {
    const auto move=[](unsigned long from,unsigned long to,bool guarded=false) {
        return pid_row{{1,guarded?1u:0u,1},{{from},{6},{to}}};
    };
    std::vector<pid_row> rows;
    for(unsigned i=0;i<copies;++i) {
        rows.push_back(move(7,8,true));
        rows.push_back(move(8,7));
    }
    rows.push_back(move(9,9+period,true));
    for(unsigned long v=10;v<10+period;++v) rows.push_back(move(v,v-1));
    const auto debit=cubic_debit();
    rows.insert(rows.end(),debit.begin(),debit.end());
    return rows;
}
static void dynamic_state_horizon_selftest() {
    const auto rows=cubic_debit();
    Vector input(7);
    Z initial(16),horizon(1025);
    mpz_setbit(initial.v,8192);
    mpz_set_ui(input[0].v,1);
    mpz_bin_ui(input[6].v,initial.v,4);
    d0::l0_dynamic::Limits limits;
    limits.work=2048;
    unsigned long elapsed;
    const auto expected=oracle(rows,input,1025,input.size(),elapsed);
    const auto result=d0::l0_dynamic::advance(rows,input,horizon.v,{},false,limits);
    require(result.complete&&result.polynomial&&mpz_cmp_ui(result.steps.v,elapsed)==0&&same(result.values,expected),
            "bounded state phase searched past its horizon");
}
static void dynamic_companion_budget_selftest(){
    using namespace d0::l0_dynamic;
    using namespace d0::l0_dynamic::detail;
    Vector relation(16);
    mpz_set_ui(relation.back().v,2);
    for(const auto bits:{std::size_t{16777212},std::size_t{16777213},std::size_t{16777214},
                         std::numeric_limits<std::size_t>::max()}){
        Limits limits;limits.power_bits=bits;
        Z threshold;
        mpz_import(threshold.v,1,1,sizeof bits,0,0,&bits);
        mpz_add_ui(threshold.v,threshold.v,2);
        mpz_mul_2exp(threshold.v,threshold.v,8);
        for(unsigned long offset:{0ul,1ul}){
            Z count;
            mpz_add_ui(count.v,threshold.v,offset);
            Budget budget{limits,1};
            try{coordinates(relation,1,std::move(count),budget);}catch(const Decline&){}
            require(budget.left==(offset?1u:0u),"wide companion budget cutoff changed");
        }
    }
}
static void dynamic_trace_selftest() {
    using namespace d0::l0_dynamic;
    Z date(13),before,after,choose;
    mpz_setbit(date.v,128);
    mpz_sub_ui(before.v,date.v,1);
    mpz_add_ui(after.v,date.v,1);
    mpz_add_ui(choose.v,date.v,3);
    for(unsigned long period:{6ul,10ul}) {
        const auto rows=rotating_debit(period,period==10?116:0);
        Vector input(10+period);
        for(auto v:{0u,7u,9u}) mpz_set_ui(input[v].v,1);
        mpz_bin_ui(input[6].v,choose.v,4);
        const auto early=advance(rows,input,before.v,6,true);
        const auto zero=advance(rows,input,after.v,6,true);
        require(early.complete&&early.polynomial&&early.status==Status::up_to&&mpz_cmp(early.steps.v,before.v)==0,
                "extended policy trace changed bounded first zero");
        require(zero.complete&&zero.polynomial&&zero.status==Status::found&&mpz_cmp(zero.steps.v,date.v)==0,
                "extended policy trace missed exact first zero");
        Z medium(10000);
        unsigned long medium_steps;
        const auto medium_state=advance(rows,input,medium.v,std::nullopt,false);
        const auto medium_expected=oracle(rows,input,10000,input.size(),medium_steps);
        require(medium_state.complete&&medium_state.polynomial&&medium_state.literal_passes>32&&
                mpz_cmp_ui(medium_state.steps.v,medium_steps)==0&&same(medium_state.values,medium_expected),
                "extended policy trace failed a finite medium horizon");
        Limits limited;
        limited.idle=31;
        unsigned long elapsed;
        const auto partial=advance(rows,input,after.v,6,true,limited);
        const auto expected=oracle(rows,input,31,6,elapsed);
        require(!partial.complete&&mpz_cmp_ui(partial.steps.v,elapsed)==0&&same(partial.values,expected),
                "disabled trace extension changed the exact frontier");
    }
}
static void dynamic_retry_selftest() {
    using namespace d0::l0;
    constexpr unsigned long horizon=10000;
    const Z t(horizon);
    const auto rows=rotating_debit(6);
    Vector input(16);
    for(auto v:{0u,7u,9u}) mpz_set_ui(input[v].v,1);
    Limits bounded;
    bounded.power_bits=256;
    auto ledger=std::make_shared<Ledger>();
    Program dates(input.size(),rows,bounded,ledger);
    const auto fresh=dates.export_state();
    for(unsigned long at:{9995ul,9997ul}) {
        Z choose(at+3);
        mpz_bin_ui(input[6].v,choose.v,4);
        const auto probes=dates.statistics().dynamic_proofs;
        const auto zero=dates.first_zero(input,t.v,6);
        require(zero.status==Status::found&&mpz_cmp_ui(zero.steps.v,at)==0&&
                dates.statistics().dynamic_proofs==probes+1,"warm bounded phase date was not proved again");
    }
    require(dates.export_state()==fresh&&!ledger->bytes(),"phase hint changed the persistent state");
    const auto before=dates.statistics().dynamic_queries;
    require(dates.first_zero(input,t.v,0).status!=Status::found&&dates.statistics().dynamic_queries==before,
            "phase date hint leaked to another stop coordinate");
    mpz_set_ui(input[6].v,0);
    mpz_setbit(input[6].v,255);
    const auto declined=dates.first_zero(input,t.v,6);
    require(declined.status==Status::up_to&&mpz_cmp_ui(declined.steps.v,horizon)==0&&
            dates.statistics().dynamic_queries==before+1,"failed phase reprobe lost the exact bounded date");
    require(dates.first_zero(input,t.v,6).status==Status::up_to&&dates.statistics().dynamic_queries==before+1,
            "failed phase hint was reused");

    Program state(input.size(),rows);
    for(unsigned long cap:{20000ul,20001ul}) {
        Z choose(cap+3);
        mpz_bin_ui(input[6].v,choose.v,4);
        unsigned long at;
        const auto expected=oracle(rows,input,horizon,input.size(),at);
        const auto probes=state.statistics().dynamic_proofs;
        const auto output=state.evaluate(input,t.v);
        require(same(output.values,expected)&&mpz_cmp_ui(output.steps.v,at)==0&&
                state.statistics().dynamic_proofs==probes+1,"warm bounded phase changed the full state");
    }

    const std::vector<pid_row> affine{{{2,0,1},{{0,1},{},{2}}},{{1,0,1},{{2},{},{0}}}};
    Program cheap(3,affine);
    const auto first=cheap.first_zero(Vector{Z(1),Z(9995),Z()},t.v,1);
    const auto second=cheap.first_zero(Vector{Z(1),Z(9997),Z()},t.v,1);
    require(first.status==Status::found&&mpz_cmp_ui(first.steps.v,9995)==0&&
            second.status==Status::found&&mpz_cmp_ui(second.steps.v,9997)==0&&
            cheap.statistics().dynamic_queries==1,"short phase displaced a reusable clock");
}
static void stop_prefix_selftest(){
    using namespace d0::l0;
    const Z horizon(64);
    const pid_row delta{{2,1,0},{{0,1},{2},{}}};
    const pid_row suffix{{1,1,1},{{3},{0},{4}}};
    std::vector<pid_row> rows(21,suffix);
    rows.front()=delta;
    Limits limits;
    limits.work=0;  // Keep the existing literal probe ahead of classification.
    Vector input{Z(1),Z(1),Z(1),Z(17),Z(),Z(1)};
    mpz_mul_2exp(input[0].v,input[0].v,96);
    input[1]=input[0];
    Program program(input.size(),rows,limits);
    const auto before=program.export_state();
    const auto zero=program.first_zero(input,horizon.v,0);
    require(zero.status==Status::found&&mpz_cmp_ui(zero.steps.v,1)==0&&
            program.statistics().literal_passes==1&&program.statistics().row_visits==6&&
            program.export_state()==before,"STOP prefix changed the answer, work or proof state");

    rows.back()=pid_row{{1,1,1},{{5},{2},{0}}};
    Program refill(input.size(),rows,limits);
    unsigned long at;
    const auto expected=oracle(rows,input,64,0,at);
    const auto date=refill.first_zero(input,horizon.v,0);
    require(date.status!=Status::found&&refill.statistics().row_visits>=rows.size(),
            "STOP prefix skipped a refill later in its pass");
    const auto full=refill.evaluate(input,horizon.v,0);
    require(same(full.values,expected)&&mpz_cmp_ui(full.steps.v,at)==0,
            "STOP prefix changed the full pass state");
}
static void stop_state_tier_selftest(){
    using namespace d0::l0;
    Limits limits;
    limits.dynamic=false;
    limits.regions=0;
    const std::vector<pid_row> countdown{
        {{2,0,1},{{0,1},{},{2}}},{{1,0,1},{{2},{},{1}}}
    };
    const Vector input{Z(180),Z(1),Z()};
    for(unsigned long horizon:{91ul,179ul,180ul,217ul}){
        const Z t(horizon);
        unsigned long at;
        const auto expected=oracle(countdown,input,horizon,0,at);
        const bool found=mpz_sgn(expected.front().v)==0;
        Program program(input.size(),countdown,limits);
        const auto state=program.evaluate(input,t.v,0);
        require(same(state.values,expected)&&mpz_cmp_ui(state.steps.v,at)==0&&
                state.terminated==found&&state.status==(found?Status::found:Status::up_to)&&
                mpz_cmp_ui(state.first_zero.v,found?at:0)==0,"bounded STOP state changed at a probe");
    }

    // Doubling coordinate 3 exceeds uint64_t after the first STOP probe.
    // Its public promotion counter must match the switch to GMP at that probe.
    auto growing=countdown;
    growing.push_back(pid_row{{1,0,2},{{3},{},{4,5}}});
    growing.push_back(pid_row{{1,0,1},{{4},{},{3}}});
    growing.push_back(pid_row{{1,0,1},{{5},{},{3}}});
    const Vector seed{Z(180),Z(1),Z(),Z(1),Z(),Z()};
    const Z cap(91);
    unsigned long at;
    const auto wide=oracle(growing,seed,91,0,at);
    Program growth(seed.size(),growing,limits);
    const auto state=growth.evaluate(seed,cap.v,0);
    require(same(state.values,wide)&&mpz_cmp_ui(state.steps.v,at)==0&&
            !state.terminated&&growth.statistics().promotions==0,"STOP probe changed the growth fallback");

    // A STOP probe falls between two samples of the same periodic state.
    const std::vector<pid_row> identity{{{1,0,1},{{0},{},{1}}},{{1,0,1},{{1},{},{0}}}};
    const Vector fixed{Z(1),Z()};
    const Z horizon(333);
    limits.cache_bytes=0;
    Program cycle(fixed.size(),identity,limits);
    const auto repeated=cycle.evaluate(fixed,horizon.v,0);
    const auto& stats=cycle.statistics();
    require(same(repeated.values,fixed)&&mpz_cmp(repeated.steps.v,horizon.v)==0&&
            repeated.status==Status::never&&!repeated.terminated&&stats.literal_passes==205&&
            stats.row_visits==410&&stats.cycle_hits==1&&mpz_cmp_ui(stats.jumped_passes.v,128)==0,
            "STOP probe changed the cycle checkpoint schedule");
}
static void failed_date_state_probe_selftest(){
    using namespace d0::l0;
    const Z horizon(16384);
    const std::vector<pid_row> crossing{
        {{2,0,2},{{0,1},{},{2,3}}},
        {{1,0,1},{{2},{},{0}}},
        {{1,0,1},{{3},{},{0}}}
    };
    Vector inputs{Z(1),Z(),Z(),Z()};
    mpz_setbit(inputs[1].v,8000);
    mpz_sub_ui(inputs[1].v,inputs[1].v,2);
    Limits limits;
    limits.work=14;
    Program resolved(inputs.size(),crossing,limits);
    require(resolved.prepare_next(1,1)==3,"backoff test needs a crossing calendar");
    unsigned long steps;
    const auto expected=oracle(crossing,inputs,16384,inputs.size(),steps);
    for(unsigned run=0;run<2;++run){
        const auto result=resolved.evaluate(inputs,horizon.v);
        require(same(result.values,expected)&&mpz_cmp_ui(result.steps.v,steps)==0&&
                resolved.statistics().dynamic_queries==1,"repeated date-state probe was not avoided");
    }

    const std::vector<pid_row> face{
        {{1,1,2},{{0},{1},{2,3}}},
        {{1,0,2},{{3},{},{2,4}}},
        {{2,0,2},{{1,2},{},{0,3}}},
        {{2,2,0},{{4,5},{1,2},{}}},
        {{1,0,0},{{2},{},{}}},
        {{1,1,2},{{0},{3},{4,5}}},
        {{1,0,2},{{4},{},{1,6}}}
    };
    inputs.assign(7,Z(1));
    limits.work=28;
    Program fallback(inputs.size(),face,limits);
    require(fallback.prepare_next(2,1)==3,"backoff test needs a date-only face");
    const auto full=oracle(face,inputs,16384,inputs.size(),steps);
    const auto first=fallback.evaluate(inputs,horizon.v);
    require(same(first.values,full)&&mpz_cmp_ui(first.steps.v,steps)==0&&
            fallback.statistics().dynamic_queries==1,"initial declined probe changed the state");
    const auto stopped=oracle(face,inputs,16384,0,steps);
    const auto result=fallback.evaluate(inputs,horizon.v,0);
    require(same(result.values,stopped)&&result.status==Status::found&&mpz_cmp_ui(result.steps.v,steps)==0&&
            fallback.statistics().dynamic_queries==2,"declined calendar blocked the fallback probe");
}
static void late_materialization_budget_selftest(){
    using namespace d0::l0;
    const std::vector<pid_row> rows{
        {{1,2,2},{{0},{1,2},{3,4}}},
        {{2,0,1},{{1,3},{},{4}}},
        {{1,0,2},{{4},{},{0,1}}},
        {{2,2,1},{{1,4},{5,6},{7}}},
        {{2,0,1},{{7,8},{},{4}}},
        {{2,0,2},{{1,3},{},{6,8}}}
    };
    const Vector input{Z(15),Z(15),Z(16),Z(11),Z(17),Z(),Z(512),Z(512),Z(16)};
    const Z horizon(257);
    Limits limits;
    limits.power_bits=8;
    Program ordinary(input.size(),rows), bounded(input.size(),rows,limits);
    require(ordinary.prepare_late()==3&&bounded.prepare_late()==3,
            "materialization budget test needs a late calendar");
    const auto fast=ordinary.try_late_date(input,horizon.v,0);
    require(fast&&mpz_cmp(fast->steps.v,horizon.v)==0&&
            !bounded.try_late_date(input,horizon.v,0),
            "late calendar did not honor the optional materialization budget");
    unsigned long at;
    const auto expected=oracle(rows,input,257,0,at);
    const auto date=bounded.first_zero(input,horizon.v,0);
    const auto actual=bounded.evaluate(input,horizon.v,0);
    require(date.status!=Status::found&&mpz_cmp_ui(date.steps.v,at)==0&&
            same(actual.values,expected)&&mpz_cmp_ui(actual.steps.v,at)==0,
            "late materialization refusal changed the state or STOP");
}
static void next_materialization_budget_selftest(){
    using namespace d0::l0;
    const std::vector<pid_row> rows{
        {{1,0,2},{{0},{},{1,2}}},
        {{2,1,1},{{2,3},{4},{0}}},
        {{2,0,1},{{4,5},{},{3}}},
        {{1,0,2},{{2},{},{3,4}}},
        {{1,0,2},{{1},{},{0,2}}},
        {{2,1,2},{{0,5},{1},{3,6}}},
        {{1,2,1},{{7},{8,9},{10}}}
    };
    const Vector input{Z(5),Z(5),Z(8),Z(1),Z(8),Z("18446744073709551618"),
                       Z(2),Z(2),Z(1),Z(7),Z(3)};
    const Z horizon(257);
    Limits limits;
    limits.power_bits=64;
    Program ordinary(input.size(),rows), bounded(input.size(),rows,limits);
    require(ordinary.prepare_next(6)==3&&bounded.prepare_next(6)==3,
            "materialization budget test needs a growing Next calendar");
    const auto snapshot=bounded.export_state();
    Program restored(input.size(),rows,limits);
    restored.import_state(snapshot);
    const auto fast=ordinary.first_zero(input,horizon.v,0);
    require(fast.status==Status::up_to&&mpz_cmp(fast.steps.v,horizon.v)==0&&
            mpz_sgn(ordinary.statistics().jumped_passes.v)>0,
            "ordinary Next calendar did not skip the growing segment");
    for(auto* program:{&bounded,&restored}){
        const auto date=program->first_zero(input,horizon.v,0);
        require(date.status==fast.status&&mpz_cmp(date.steps.v,fast.steps.v)==0&&
                program->literal_work()>ordinary.literal_work(),
                "tight Next calendar reused an oversized advance or changed UP_TO");
        unsigned long at=0;
        const auto expected=oracle(rows,input,257,5,at);
        const auto found=program->first_zero(input,horizon.v,5);
        require(!mpz_sgn(expected[5].v)&&found.status==Status::found&&mpz_cmp_ui(found.steps.v,at)==0,
                "declined Next calendar changed the bounded STOP date");
        const auto global=program->first_zero_global(input,5);
        require(!global||(global->status==Status::found&&mpz_cmp_ui(global->steps.v,at)==0),
                "declined Next calendar gave an incorrect global answer");
    }
}

static void flat_retention_budget_selftest(){
    using namespace d0::l0;
    const std::vector<pid_row> rows{
        {{2,1,1},{{0,1},{2},{3}}},
        {{1,0,2},{{4},{},{5,6}}},
        {{1,0,1},{{5},{},{4}}},
        {{1,0,1},{{6},{},{4}}}
    };
    const Vector input{Z(1),Z(1),Z(),Z(),Z(1),Z(),Z()};
    const Z horizon(4096);
    Program ordinary(input.size(),rows);
    require(ordinary.prepare_flat(),"flat retention test needs a Flat plan");
    Limits tight;
    tight.cache_bytes=ordinary.cache_bytes();
    const auto expected=ordinary.evaluate(input,horizon.v,0);
    require(ordinary.cache_bytes()>tight.cache_bytes,"unrestricted Flat test did not retain a recipe");
    auto ledger=std::make_shared<Ledger>(tight.regions,tight.cache_bytes);
    Program standalone(input.size(),rows,tight), shared(input.size(),rows,tight,ledger);
    for(auto* program:{&standalone,&shared}){
        require(program->prepare_flat(),"tight Flat budget cannot retain its base plan");
        for(unsigned i=0;i<2;++i){
            const auto actual=program->evaluate(input,horizon.v,0);
            require(same(actual.values,expected.values)&&actual.status==expected.status&&
                    mpz_cmp(actual.steps.v,expected.steps.v)==0,"Flat retention refusal changed the evaluation");
            require(program->cache_bytes()<=tight.cache_bytes,"Flat recipe exceeded its cache budget");
        }
    }
}

static void stable_core_selftest(){
    auto row=[](std::initializer_list<unsigned long>s,std::initializer_list<unsigned long>g,std::initializer_list<unsigned long>t){pid_row r{};unsigned j=0;for(auto v:s)r.variable[0][j++]=v;r.size[0]=j;j=0;for(auto v:g)r.variable[1][j++]=v;r.size[1]=j;j=0;for(auto v:t)r.variable[2][j++]=v;r.size[2]=j;return r;};
    {
        const std::vector<pid_row> drain{row({0,4},{},{2}),row({2},{},{0}),
                                        row({0,1},{},{2,3}),row({2},{},{0,1})};
        const Z warm(45);
        const std::array<std::array<unsigned long,3>,3> cases{{{881,300,0},{3001,300,0},{12500,5000,60000}}};
        for(auto [fuel,count,observer]:cases)for(auto stop:{4u,5u}){
            d0::l0::Program plan(5,drain);
            const Z horizon(count);
            const Vector input{Z(3),Z(7),Z(),Z(observer),Z(fuel)};
            plan.evaluate(input,warm.v);
            const auto before=plan.statistics();
            const auto result=plan.evaluate(input,horizon.v,stop<input.size()?std::optional<std::size_t>(stop):std::nullopt);
            unsigned long steps=0;
            const auto expected=oracle(drain,input,count,stop,steps);
            require(same(result.values,expected)&&mpz_cmp_ui(result.steps.v,steps)==0,
                    "CORE-to-Flat handoff state/date");
            require(result.terminated==(stop==4&&fuel<=3*count),"CORE-to-Flat handoff STOP");
            if(result.terminated)require(mpz_cmp_ui(result.first_zero.v,steps)==0,
                                         "CORE-to-Flat first zero excludes the prefix");
            require(plan.certificate().kind==d0::l0::ProofKind::core_bounded,"natural CORE-to-Flat fixture");
            const auto stats=plan.statistics();
            Z jumped;mpz_sub(jumped.v,stats.jumped_passes.v,before.jumped_passes.v);
            require(stats.literal_passes-before.literal_passes>=32&&mpz_sgn(jumped.v)>0&&
                    stats.literal_passes-before.literal_passes+
                    stats.bounded_passes-before.bounded_passes+mpz_get_ui(jumped.v)==steps,
                    "CORE-to-Flat restarted the completed prefix");
        }
    }

    // With no optional cache, repeated consumed coordinates and exterior
    // positivity are enough: exterior counters cannot feed arithmetic back.
    const std::vector<std::vector<pid_row>> emitting_words{
        {row({0},{},{1,2}),row({2},{1},{0,3}),row({1},{0,4},{5,6}),row({0,1},{},{7})},
        {row({0},{},{1,2}),row({1,2},{},{0,3}),row({1,4},{0,5},{6}),row({3},{},{7,8})},
        {row({0},{},{1,2}),row({1},{},{0}),row({1},{},{0,2}),row({0,2},{},{1,3})}
    };
    const std::size_t emit_widths[]{8,9,4};const unsigned long emit_ids[]{147106,153236,193077};
    for(std::size_t k=0;k<emitting_words.size();++k){
        const auto width=emit_widths[k];Vector input(width);for(std::size_t j=0;j<width;++j)mpz_set_ui(input[j].v,1+(j*7+emit_ids[k])%13);
        auto emitter_ledger=std::make_shared<d0::l0::Ledger>(0,0);d0::l0::Program emitting(width,emitting_words[k],d0::l0::Limits(),emitter_ledger);Z t(4097);unsigned long steps=0;
        const auto expected=oracle(emitting_words[k],input,4097,width,steps);const auto actual=emitting.evaluate(input,t.v);require(same(actual.values,expected),"stable consumed core output mismatch");require(emitting.statistics().literal_passes<1024,"stable consumed core did not skip without a cache");
        for(std::size_t stop=0;stop<width;++stop){unsigned long date=0;const auto state=oracle(emitting_words[k],input,4097,stop,date);const auto zero=emitting.first_zero(input,t.v,stop);require((zero.status==d0::l0::Status::found)==!mpz_sgn(state[stop].v),"stable consumed core STOP mismatch");if(zero.status==d0::l0::Status::found)require(mpz_cmp_ui(zero.steps.v,date)==0,"stable consumed core STOP date mismatch");}
        require(!emitter_ledger->nodes()&&!emitter_ledger->bytes(),"stable consumed core retained optional knowledge");
    }
    // A zero-input expanding delta component prevents a global potential;
    // the active component still has a three-pass rotation and linear output.
    std::vector<pid_row> periodic_emitter{row({0},{},{3,4}),row({1},{},{0}),row({2},{},{1}),row({3},{},{2}),row({6,7},{},{8,9}),row({8},{},{6,7}),row({9},{},{10,11}),row({10},{},{6,7})};
    Vector period_input(12);mpz_set_ui(period_input[0].v,1);mpz_set_ui(period_input[1].v,2);mpz_set_ui(period_input[2].v,3);mpz_set_ui(period_input[4].v,7);
    auto no_period_ledger=std::make_shared<d0::l0::Ledger>(0,0);d0::l0::Program period_program(12,periodic_emitter,d0::l0::Limits(),no_period_ledger);require(period_program.certificate().kind==d0::l0::ProofKind::none,"period emitter unexpectedly has a finite domain");
    Z period_t;mpz_setbit(period_t.v,4096);mpz_add_ui(period_t.v,period_t.v,1);Z turns;const auto remainder=mpz_fdiv_q_ui(turns.v,period_t.v,3);Vector period_expected=period_input;
    for(unsigned long j=0;j<3;++j)mpz_set_ui(period_expected[j].v,1+(j+remainder)%3);mpz_mul_ui(period_expected[4].v,turns.v,6);mpz_add_ui(period_expected[4].v,period_expected[4].v,7+(remainder==2?3:remainder));
    const auto periodic_result=period_program.evaluate(period_input,period_t.v);require(same(periodic_result.values,period_expected),"huge periodic core emission or remainder mismatch");
    const auto periodic_zero=period_program.first_zero(period_input,period_t.v,0);require(periodic_zero.status==d0::l0::Status::never&&mpz_cmp(periodic_zero.steps.v,period_t.v)==0,"huge periodic stable core STOP mismatch");
    auto guarded_emitter=periodic_emitter;guarded_emitter.insert(guarded_emitter.begin(),row({0,5},{4},{}));Vector guard_input(12);mpz_set_ui(guard_input[0].v,1);mpz_set_ui(guard_input[1].v,1);mpz_set_ui(guard_input[2].v,1);mpz_set_ui(guard_input[5].v,1);
    d0::l0::Program changed_guard(12,guarded_emitter,d0::l0::Limits(),std::make_shared<d0::l0::Ledger>(0,0));Z guard_t(4097);unsigned long guard_steps=0;const auto guard_expected=oracle(guarded_emitter,guard_input,4097,0,guard_steps);const auto guard_zero=changed_guard.first_zero(guard_input,guard_t.v,0);require(guard_zero.status==d0::l0::Status::found&&mpz_cmp_ui(guard_zero.steps.v,guard_steps)==0,"changed exterior guard was treated as recurrent");require(!mpz_sgn(guard_expected[0].v),"changed guard oracle did not terminate");

}
static void bounded_ray_selftest(){
    auto row=[](std::initializer_list<unsigned long>s,std::initializer_list<unsigned long>g,std::initializer_list<unsigned long>t){pid_row r{};unsigned j=0;for(auto v:s)r.variable[0][j++]=v;r.size[0]=j;j=0;for(auto v:g)r.variable[1][j++]=v;r.size[1]=j;j=0;for(auto v:t)r.variable[2][j++]=v;r.size[2]=j;return r;};
    // Isolate the bounded projective proof, including its global eligibility.
    d0::l0::Limits projective_limits;projective_limits.dynamic=false;
    Z huge;mpz_setbit(huge.v,20000);
    for(unsigned long period:{1ul,2ul,3ul,5ul,17ul,33ul}){
        const auto a=period,b=period+1,da=period+2,db=period+3,guard=period+4,output=period+5,bank=period>1?1ul:a;
        std::vector<pid_row> rows{row({0,bank},{guard},{da,db}),row({da},{},{0}),row({db},{},{bank}),row({0},{},{a,b})};
        for(unsigned long i=1;i<period;++i)rows.push_back(row({i},{},{i-1}));
        rows.push_back(row({a},{},{period-1}));rows.push_back(row({b},{},{period-1,output}));
        Vector input(period+6);for(unsigned long i=0;i<period;++i)mpz_set_ui(input[i].v,i+1);mpz_set_ui(input[guard].v,1);mpz_set_ui(input[output].v,7);
        for(unsigned profile=0;profile<(period>=17?2u:1u);++profile){
            auto ledger=std::make_shared<d0::l0::Ledger>(profile?131072:0,profile?8u<<20:0);
            d0::l0::Program program(input.size(),rows,projective_limits,ledger);
            require(program.certificate().kind==d0::l0::ProofKind::none,"projective fixture unexpectedly has a finite certificate");
            for(unsigned scale:{0u,65u}){
                auto values=input;for(auto&z:values)mpz_mul_2exp(z.v,z.v,scale);
                auto zero=program.first_zero(values,huge.v,0);
                require(zero.status==d0::l0::Status::never&&mpz_cmp(zero.steps.v,huge.v)==0,"bounded projective core failed to prove NEVER");
                require(program.statistics().literal_passes<16384,"bounded projective core iterated its enormous horizon");
                require(!program.first_zero_global(values,0),"bounded projective proof changed global eligibility");
            }
            const auto snapshot=program.export_state();d0::l0::Program restored(input.size(),rows,projective_limits,ledger);restored.import_state(snapshot);
            require(restored.first_zero(input,huge.v,0).status==d0::l0::Status::never,"loaded projective program lost its exact date proof");
        }
        // Every STOP is observed only at the end of a complete original-PC pass.
        for(unsigned long horizon:{0ul,1ul,17ul,129ul})for(std::size_t stop=0;stop<input.size();++stop){
            d0::l0::Program literal_program(input.size(),rows,d0::l0::Limits(),std::make_shared<d0::l0::Ledger>(0,0));
            unsigned long date=0;auto expected=oracle(rows,input,horizon,stop,date);Z t(horizon);
            auto actual=literal_program.evaluate(input,t.v,stop);require(same(actual.values,expected)&&mpz_cmp_ui(actual.steps.v,date)==0,"projective full state or STOP phase changed");
            auto zero=literal_program.first_zero(input,t.v,stop);require((zero.status==d0::l0::Status::found)==!mpz_sgn(expected[stop].v),"projective bounded STOP mismatch");if(zero.status==d0::l0::Status::found)require(mpz_cmp_ui(zero.steps.v,date)==0,"projective bounded STOP date changed");
        }
    }
    // Numeric matrices are structurally inadmissible here; the date proof
    // still uses exact sparse operands and never allocates width squared.
    const std::size_t width=65537;std::vector<pid_row> wide_rows{row({65536,65535},{},{65534,0}),row({65534},{},{65536,65535}),row({0},{},{65536,65535})};Vector wide_input(width);mpz_set_ui(wide_input[65536].v,1);mpz_set_ui(wide_input[65535].v,1);
    for(unsigned profile:{0u,1u}){auto ledger=std::make_shared<d0::l0::Ledger>(profile?131072:0,profile?8u<<20:0);d0::l0::Program program(width,wide_rows,projective_limits,ledger);require(program.certificate().kind==d0::l0::ProofKind::none,"wide projective fixture changed domains");auto zero=program.first_zero(wide_input,huge.v,65536);require(zero.status==d0::l0::Status::never&&mpz_cmp(zero.steps.v,huge.v)==0,"wide bounded projective proof truncated an index");require(program.statistics().literal_passes<1024,"wide bounded projective proof did not skip");}
}
static void numeric_budget_selftest(){
    using namespace d0::l0;
    using d0::numeric_limit::Exceeded;
    using d0::numeric_limit::Scope;

    // The clock alternates the debit. The exact STOP date needs more
    // bits than the input state, so it cannot share the state quota.
    const std::vector<pid_row> clock{
        {{2,1,1},{{0,1},{3},{2}}},{{1,0,1},{{2},{},{1}}},
        {{1,0,1},{{3},{},{5}}},{{1,0,1},{{4},{},{3}}},
        {{1,0,1},{{5},{},{4}}}
    };
    const Vector clock_input{Z(255),Z(1),Z(),Z(1),Z(),Z()};
    const Z clock_horizon(512);
    {
        Scope quota(8);
        Program program(6,clock);
        unsigned long steps=0;
        const auto expected=oracle(clock,clock_input,512,0,steps);
        require(steps==509,"state-quota test needs an independently wider STOP date");
        const auto stopped=program.evaluate(clock_input,clock_horizon.v,0);
        const auto date=program.first_zero_global(clock_input,0);
        require(stopped.status==Status::found&&mpz_cmp_ui(stopped.steps.v,steps)==0&&
                same(stopped.values,expected)&&date&&date->status==Status::found&&
                mpz_cmp_ui(date->steps.v,steps)==0,"state quota changed the exact clock date");
    }

    const std::vector<pid_row> live{
        {{2,0,1},{{0,1},{},{2}}},{{1,0,1},{{2},{},{0}}},
        {{1,1,2},{{3},{1},{4,5}}},{{1,0,1},{{4},{},{3}}},
        {{1,0,1},{{5},{},{3}}}
    };
    const Vector input{Z(2),Z(100),Z(),Z(1),Z(),Z()};
    const Z horizon(5000);
    unsigned long steps=0;
    const auto expected=oracle(live,input,5000,0,steps);
    require(steps==5000&&mpz_sizeinbase(expected[3].v,2)==50,"live replay quota fixture changed");
    for(bool prepare:{false,true}){
        Program program(6,live);
        if(prepare)require(program.prepare_flat(),"live replay needs a Flat plan");
        {
            Scope quota(32);
            bool exceeded=false;
            try{program.evaluate(input,horizon.v,0);}
            catch(const Exceeded&){exceeded=true;}
            require(exceeded,"direct evaluation published a state above its numeric quota");
            const auto date=program.first_zero(input,horizon.v,0);
            require(date.status==Status::never&&mpz_cmp(date.steps.v,horizon.v)==0,
                    "rejecting a state changed its independent STOP proof");
        }
        const auto exact=program.evaluate(input,horizon.v,0);
        require(same(exact.values,expected)&&mpz_cmp_ui(exact.steps.v,steps)==0,
                "a previous quota refusal changed the unrestricted state");
    }
    const Z zero;
    Program identity(2,{});
    bool exceeded=false;
    try{Scope quota(8,4);identity.evaluate(Vector{Z(7),Z(3)},zero.v);}
    catch(const Exceeded&){exceeded=true;}
    require(exceeded,"direct evaluation skipped the aggregate quota at T=0");
}

static void binomial_budget_selftest(){
    using d0::numeric_limit::binomial_exceeds;
    const Z central(2000000),signed_top("-1000000");
    require(binomial_exceeds(central.v,1000000,1u<<20),"central binomial missed early quota rejection");
    require(binomial_exceeds(signed_top.v,1000000,1u<<20),"signed central binomial missed early quota rejection");
    Z n,exact;
    for(long top=-24;top<=48;++top){
        mpz_set_si(n.v,top);
        for(unsigned long k=0;k<=48;++k){
            mpz_bin_ui(exact.v,n.v,k);
            const auto width=mpz_sgn(exact.v)?mpz_sizeinbase(exact.v,2):0;
            require(binomial_exceeds(n.v,k,0)==(width!=0),"zero threshold misclassified a binomial");
            for(std::uint64_t quota=1;quota<=64;++quota)
                require(!binomial_exceeds(n.v,k,quota)||width>quota,"binomial preflight rejected a fitting result");
        }
    }
}

static void selftest(){
    numeric_budget_selftest();
    binomial_budget_selftest();
    dynamic_state_horizon_selftest();
    dynamic_companion_budget_selftest();
    dynamic_trace_selftest();
    dynamic_retry_selftest();
    stop_prefix_selftest();
    stop_state_tier_selftest();
    failed_date_state_probe_selftest();
    late_materialization_budget_selftest();
    next_materialization_budget_selftest();
    flat_retention_budget_selftest();
    dominant_wide_date_selftest();
    std::mt19937_64 rng(20261021);std::size_t queries=0,bounded=0,promotions=0;
    for(std::size_t trial=0;trial<12000;++trial){
        std::size_t n=1+static_cast<std::size_t>(rng()%12),m=static_cast<std::size_t>(rng()%14);
        std::vector<pid_row> rows;rows.reserve(m);
        for(std::size_t pc=0;pc<m;++pc){std::vector<unsigned long> vars(n);for(std::size_t i=0;i<n;++i)vars[i]=static_cast<unsigned long>(i);
            std::shuffle(vars.begin(),vars.end(),rng);pid_row r{};r.size[0]=static_cast<unsigned>(1+(n>1?rng()%2:0));
            std::size_t left=n-r.size[0];r.size[1]=static_cast<unsigned>(rng()%(std::min<std::size_t>(2,left)+1));left-=r.size[1];
            r.size[2]=static_cast<unsigned>(rng()%(std::min<std::size_t>(2,left)+1));std::size_t at=0;
            for(unsigned role=0;role<3;++role)for(unsigned j=0;j<r.size[role];++j)r.variable[role][j]=vars[at++];rows.push_back(r);
        }
        Vector x(n);for(auto&z:x){mpz_set_ui(z.v,static_cast<unsigned long>(rng()%31));if(trial%7==0){mpz_mul_2exp(z.v,z.v,64);mpz_add_ui(z.v,z.v,static_cast<unsigned long>(rng()%17));}}
        Z horizon(static_cast<unsigned long>(rng()%65));std::size_t stop=static_cast<std::size_t>(rng()%(n+1));unsigned long expected_steps=0;
        auto expected=oracle(rows,x,mpz_get_ui(horizon.v),stop,expected_steps);
        for(unsigned profile:{0u,1u,2u}){d0::l0::Limits lim;lim.uint64_tier=profile!=0;lim.accelerate=profile==2;
            if(profile==2&&trial>=1200)continue;
            d0::l0::Program p(n,rows,lim);auto got=p.evaluate(x,horizon.v,stop<n?std::optional<std::size_t>(stop):std::nullopt);
            require(same(got.values,expected),"literal state mismatch");require(mpz_cmp_ui(got.steps.v,expected_steps)==0,"literal steps mismatch");
            promotions+=p.statistics().promotions;++queries;
            if(stop<n){auto zero=p.first_zero(x,horizon.v,stop);bool found=mpz_sgn(expected[stop].v)==0;
                if((zero.status==d0::l0::Status::found)!=found){std::cerr<<"bounded mismatch trial="<<trial<<" profile="<<profile<<" n="<<n<<" T="<<horizon.str()<<" stop="<<stop<<" got="<<static_cast<unsigned>(zero.status)<<" at="<<zero.steps.str()<<" expected="<<expected_steps<<" cert="<<static_cast<unsigned>(p.certificate().kind)<<'\n';for(const auto&v:x)std::cerr<<v.str()<<' ';std::cerr<<'\n';for(const auto&r:rows){for(unsigned role=0;role<3;++role){std::cerr<<'[';for(unsigned j=0;j<r.size[role];++j)std::cerr<<r.variable[role][j]<<',';std::cerr<<']';}std::cerr<<'\n';}throw std::runtime_error("bounded status mismatch");}
                if(found)require(mpz_cmp_ui(zero.steps.v,expected_steps)==0,"bounded first zero mismatch");++bounded;
            }
            auto data=p.export_state();d0::l0::Program copy(n,rows,lim);copy.import_state(data);require(copy.export_state()==data,"snapshot roundtrip mismatch");
            if(profile==2&&trial%12==0){
                auto shared=std::make_shared<d0::l0::Ledger>();Z long_t(129);
                for(unsigned sample=0;sample<4;++sample){Vector varied=x;for(std::size_t j=0;j<n;++j){if((j+sample)%3==0)mpz_set_ui(varied[j].v,0);else mpz_add_ui(varied[j].v,varied[j].v,sample+1);}
                    unsigned long oracle_steps=0;const auto reference=oracle(rows,varied,129,n,oracle_steps);p.evaluate(varied,long_t.v);auto snapshot=p.export_state();d0::l0::Program restored(n,rows,lim,shared);restored.import_state(snapshot);require(restored.export_state()==snapshot,"shared multi-matrix import changed its word");const auto bytes=shared->bytes(),nodes=shared->nodes();auto actual=restored.evaluate(varied,long_t.v);require(same(actual.values,reference),"shared multi-matrix import changed its result");require(shared->bytes()==bytes&&shared->nodes()==nodes,"hot restored shared knowledge grew");
                    auto proofs=shared->export_state();d0::l0::Ledger verified;verified.import_state(proofs);require(verified.export_state()==proofs,"committed global matrix IDs were not canonical");
                }
            }
        }
    }
    // The consumed amount can own many limbs; empty and occupied outputs
    // must give the same full-pass result for both choices of the minimum.
    for(unsigned sources:{1u,2u})for(unsigned targets:{0u,1u,2u})for(unsigned occupied=0;occupied<4;++occupied)for(unsigned order=0;order<3;++order){
        pid_row r{};r.size[0]=sources;r.variable[0][0]=0;r.variable[0][1]=1;r.size[2]=targets;r.variable[2][0]=2;r.variable[2][1]=3;
        Vector input(4);mpz_setbit(input[0].v,8192);input[1]=input[0];if(order==1)mpz_add_ui(input[0].v,input[0].v,9);if(order==2)mpz_add_ui(input[1].v,input[1].v,9);if(occupied&1)mpz_set_ui(input[2].v,7);if(occupied&2)mpz_set_ui(input[3].v,11);
        unsigned long elapsed;auto expected=oracle({r},input,3,4,elapsed);d0::l0::Program wide_amount(4,{r});Z t(3);auto actual=wide_amount.evaluate(input,t.v);require(same(actual.values,expected),"large consumed amount mismatch");
    }
    // Both width boundaries exercise real high operands, never an index cast.
    for(std::size_t n:{std::size_t(256),std::size_t(257),std::size_t(65536),std::size_t(65537)}){
        pid_row r{};r.size[0]=1;r.variable[0][0]=static_cast<unsigned long>(n-1);r.size[2]=1;r.variable[2][0]=0;
        d0::l0::Program p(n,{r});Vector x(n);mpz_set_ui(x.back().v,7);Z t(1);auto got=p.evaluate(x,t.v);
        require(mpz_cmp_ui(got.values[0].v,7)==0&&!mpz_sgn(got.values.back().v),"wide index mismatch");
    }
    // Full-pass observation: an emptied variable is restored within the pass.
    pid_row a{},b{};a.size[0]=b.size[0]=1;a.size[2]=b.size[2]=1;
    a.variable[0][0]=0;a.variable[2][0]=1;b.variable[0][0]=1;b.variable[2][0]=0;
    d0::l0::Program p(2,{a,b});Vector x(2);mpz_set_ui(x[0].v,1);Z huge;mpz_setbit(huge.v,4096);
    auto z=p.first_zero(x,huge.v,0);require(z.status==d0::l0::Status::never,"full pass NEVER mismatch");
    d0::l0::Certificate core;core.kind=d0::l0::ProofKind::core_bounded;core.weights={Z(1),Z(1)};
    require(p.set_certificate(core),"valid CORE certificate rejected");require(p.first_zero(x,huge.v,0).status==d0::l0::Status::never,"CORE cycle mismatch");
    require(!p.set_certificate(d0::l0::Certificate())&&p.certificate().kind==d0::l0::ProofKind::core_bounded,"NONE certificate replaced a cooked domain");
    auto exact=p.evaluate(x,huge.v,0);require(same(exact.values,x)&&mpz_cmp(exact.steps.v,huge.v)==0&&!exact.terminated,"huge exact recurrent mismatch");
    auto row=[](std::initializer_list<unsigned long>s,std::initializer_list<unsigned long>g,std::initializer_list<unsigned long>t){pid_row r{};unsigned j=0;for(auto v:s)r.variable[0][j++]=v;r.size[0]=j;j=0;for(auto v:g)r.variable[1][j++]=v;r.size[1]=j;j=0;for(auto v:t)r.variable[2][j++]=v;r.size[2]=j;return r;};
    std::vector<pid_row> direct_permanent{row({0,1},{2},{3}),row({4},{},{5,6}),row({5},{},{4}),row({6},{},{4})};
    d0::l0::Program direct_stop(7,direct_permanent);require(direct_stop.prepare_flat(),"direct permanent case was not Flat");Vector direct_input{Z(1),Z(1),Z(),Z(),Z(1),Z(),Z()};Z direct_t(4096);
    const auto direct_zero=direct_stop.first_zero(direct_input,direct_t.v,0);require(direct_zero.status==d0::l0::Status::never&&mpz_cmp(direct_zero.steps.v,direct_t.v)==0,"direct permanent bounded STOP failed");
    auto direct_full=direct_stop.evaluate(direct_input,direct_t.v,0);Z direct_expected;mpz_setbit(direct_expected.v,4096);require(direct_full.status==d0::l0::Status::never&&mpz_cmp(direct_full.values[4].v,direct_expected.v)==0,"direct permanent full output was skipped");
    {
        const std::vector<pid_row> clock{row({3},{},{}),row({0,2},{1},{3}),
                                        row({1,2},{3},{0}),row({3},{},{1})};
        for(unsigned long fuel:{500ul,505ul,506ul}){
            const Vector input{Z(2),Z(3),Z(fuel),Z()};
            unsigned long steps=0;
            const auto expected=oracle(clock,input,4096,2,steps);
            d0::l0::Program full(4,clock),date(4,clock);
            require(full.prepare_flat()&&date.prepare_flat(),"two-phase direct STOP fixture");
            const auto actual=full.evaluate(input,direct_t.v,2);
            const auto checked_date=date.first_zero(input,direct_t.v,2);
            require(actual.terminated&&mpz_cmp_ui(actual.steps.v,steps)==0&&
                    mpz_cmp_ui(actual.first_zero.v,steps)==0&&same(actual.values,expected)&&
                    checked_date.status==d0::l0::Status::found&&mpz_cmp_ui(checked_date.steps.v,steps)==0,
                    "direct STOP changed at the reused phase");
            for(const auto& stats:{full.statistics(),date.statistics()})
                require(stats.literal_passes+stats.bounded_passes+mpz_get_ui(stats.jumped_passes.v)==steps,
                        "direct STOP counted the reused phase twice");
        }
    }
    std::vector<pid_row> dead{row({0,1},{},{2}),row({3},{},{4,5}),row({4},{},{3}),row({5},{},{3}),row({3},{1},{}),row({2},{},{1})};
    d0::l0::Program dead_program(6,dead);Vector dead_input(6);dead_input[0]=huge;mpz_set_ui(dead_input[1].v,1);mpz_set_ui(dead_input[3].v,1);Z dead_t=huge;mpz_add_ui(dead_t.v,dead_t.v,1);
    auto dead_zero=dead_program.first_zero(dead_input,dead_t.v,3);require(dead_zero.status==d0::l0::Status::found&&mpz_cmp(dead_zero.steps.v,dead_t.v)==0,"dead observer first zero mismatch");
    auto dead_result=dead_program.evaluate(dead_input,dead_t.v);Vector dead_expected(6);mpz_set_ui(dead_expected[1].v,1);require(same(dead_result.values,dead_expected)&&mpz_cmp(dead_result.steps.v,dead_t.v)==0,"dead observer final finite mismatch");
    auto dead_snapshot=dead_program.export_state();d0::l0::Program restored_dead(6,dead);restored_dead.import_state(dead_snapshot);require(restored_dead.export_state()==dead_snapshot,"calendar roundtrip mismatch");
    auto hot=restored_dead.evaluate(dead_input,dead_t.v);require(same(hot.values,dead_expected),"loaded calendar hot mismatch");
    auto merged=restored_dead.merge_state(dead_snapshot);d0::l0::Program merged_dead(6,dead);merged_dead.import_state(merged);require(same(merged_dead.evaluate(dead_input,dead_t.v).values,dead_expected),"merged calendar mismatch");
    Z immutable_big;mpz_setbit(immutable_big.v,8192);Vector dead_seven=dead_input;dead_seven.push_back(immutable_big);Vector expected_seven=dead_expected;expected_seven.push_back(immutable_big);d0::l0::Program surviving_big(7,dead);
    auto survived=surviving_big.evaluate(dead_seven,dead_t.v);require(same(survived.values,expected_seven),"live replay with surviving BIG mismatch");
    std::vector<pid_row> bounded_rows{row({0,1},{},{2,3}),row({2},{},{0,1})};d0::l0::Program bounded_program(4,bounded_rows);Vector bounded_input{Z(1),Z(1),Z(),Z(7)};
    auto bounded_certificate=bounded_program.certificate();require(bounded_certificate.kind==d0::l0::ProofKind::core_bounded,"CORE certificate was not classified");
    auto bounded_result=bounded_program.evaluate(bounded_input,huge.v);Vector bounded_expected=bounded_input;mpz_add(bounded_expected[3].v,bounded_expected[3].v,huge.v);require(same(bounded_result.values,bounded_expected),"CORE emissions cycle mismatch");
    d0::l0::Limits no_cache;no_cache.regions=no_cache.cache_bytes=no_cache.matrix_cells=no_cache.work=no_cache.cycle_states=0;
    d0::l0::Program uncached_core(4,bounded_rows,no_cache);require(uncached_core.set_certificate(bounded_certificate),"uncached CORE certificate rejected");
    bounded_input[3]=Z();auto uncached_zero=uncached_core.first_zero(bounded_input,huge.v,0);require(uncached_zero.status==d0::l0::Status::never&&mpz_cmp_ui(uncached_zero.steps.v,4)<=0,"CORE cycle requires a cache");
    std::vector<pid_row> swap_rows{row({0},{},{2}),row({1},{},{0}),row({2},{},{1})};d0::l0::Program uncached_swap(3,swap_rows,no_cache);
    d0::l0::Certificate swap_certificate;swap_certificate.kind=d0::l0::ProofKind::core_bounded;swap_certificate.weights={Z(1),Z(1),Z(1)};require(uncached_swap.set_certificate(swap_certificate),"swap certificate rejected");
    auto swap_zero=uncached_swap.first_zero(Vector{Z(1),Z(2),Z()},huge.v,0);require(swap_zero.status==d0::l0::Status::never&&mpz_cmp_ui(swap_zero.steps.v,4)<=0,"uncached period-two CORE mismatch");
    std::vector<pid_row> doubling_rows{row({0},{},{1,2}),row({1},{},{0}),row({2},{},{0})};d0::l0::Limits small_power;small_power.power_bits=32;d0::l0::Program doubling(3,doubling_rows,small_power);Z doubling_t(4097);auto doubled=doubling.evaluate(Vector{Z(1),Z(),Z()},doubling_t.v);Z doubling_expected;mpz_setbit(doubling_expected.v,4097);require(same(doubled.values,Vector{doubling_expected,Z(),Z()}),"requested output was limited by a cache budget");require(doubling.statistics().literal_passes<64,"requested output fell back to scalar iteration");
    std::vector<pid_row> blocked_rows{row({0,1},{3},{2})};Vector blocked_input{huge,huge,Z(),Z()};d0::l0::Certificate blocked_certificate;blocked_certificate.kind=d0::l0::ProofKind::total_flow;blocked_certificate.weights={Z(1),Z(),Z(),Z()};
    d0::l0::Program uncached_blocked(4,blocked_rows,no_cache);require(uncached_blocked.set_certificate(blocked_certificate),"blocked total-flow certificate rejected");require(uncached_blocked.first_zero(blocked_input,huge.v,0).status==d0::l0::Status::never,"uncached total-flow cycle mismatch");
    blocked_certificate.kind=d0::l0::ProofKind::rate_flow;d0::l0::Program scoped_blocked(4,blocked_rows,no_cache);require(scoped_blocked.set_certificate(blocked_certificate),"blocked RATE certificate rejected");auto scoped_zero=scoped_blocked.first_zero(blocked_input,huge.v,0);require(scoped_zero.status==d0::l0::Status::never&&mpz_cmp_ui(scoped_zero.steps.v,4)<0,"exact blocked RATE core did not prove NEVER");
    std::vector<pid_row> scoped_rows{row({0,1},{},{2}),row({2},{},{0}),row({1},{},{3,4}),row({3},{},{1}),row({4},{},{1}),row({5},{},{7,8}),row({6},{},{5}),row({7},{},{6})};
    d0::l0::Program scoped_classifier(9,scoped_rows);auto rate=scoped_classifier.certificate();require(rate.kind==d0::l0::ProofKind::rate_flow,"RATE observer case classified differently");d0::l0::Program scoped_observer(9,scoped_rows,no_cache);require(scoped_observer.set_certificate(rate),"RATE observer certificate rejected");Z observer;mpz_mul(observer.v,huge.v,huge.v);Vector observer_input{Z(1),Z(),Z(),Z(),Z(),Z(1),Z(2),Z(),observer};
    for(std::size_t stop:{std::size_t(0),std::size_t(5),std::size_t(6)}){auto zero=scoped_observer.first_zero(observer_input,huge.v,stop);require(zero.status==d0::l0::Status::never&&mpz_cmp_ui(zero.steps.v,10)<0,"RATE exact period-two core did not prove NEVER");}
    scoped_rows.resize(5);d0::l0::Program active_classifier(5,scoped_rows);auto active_rate=active_classifier.certificate();d0::l0::Program active_scoped(5,scoped_rows,no_cache);require(active_scoped.set_certificate(active_rate),"active RATE certificate rejected");Z scoped_t;mpz_setbit(scoped_t.v,256);auto active_zero=active_scoped.first_zero(Vector{Z(1),Z(3),Z(),Z(),Z()},scoped_t.v,0);require(active_zero.status==d0::l0::Status::up_to&&mpz_cmp(active_zero.steps.v,scoped_t.v)==0,"BIG consumed RATE state claimed global NEVER");
    const auto global_core=p.first_zero_global(x,0);require(global_core&&global_core->status==d0::l0::Status::never,"global CORE decision failed");
    d0::l0::Program global_fixed(3,{row({0,1},{},{2}),row({2},{},{0,1})});Vector global_fixed_input{huge,huge,Z()};
    const auto fixed_zero=global_fixed.first_zero_global(global_fixed_input,0);const auto fixed_stats=global_fixed.statistics();require(fixed_zero&&fixed_zero->status==d0::l0::Status::never&&mpz_cmp_ui(fixed_zero->steps.v,1)==0&&fixed_stats.literal_passes==1&&!fixed_stats.bounded_passes&&!fixed_stats.cache_bytes,"global CORE fixed probe built an unnecessary quotient");
    std::vector<pid_row> global_flag_rows{row({0},{4},{}),row({0,1},{},{2}),row({2},{},{0,3}),row({3},{},{1,4})};
    d0::l0::Program global_flags(5,global_flag_rows);Vector global_flag_input{Z(5),Z(6),Z(),Z(),Z()};require(global_flags.certificate().kind==d0::l0::ProofKind::core_bounded,"global guard flag fixture lost CORE proof");const auto flag_zero=global_flags.first_zero_global(global_flag_input,0);require(flag_zero&&flag_zero->status==d0::l0::Status::found&&mpz_cmp_ui(flag_zero->steps.v,2)==0,"global CORE probe ignored a newly positive external guard");global_flag_input[4]=Z(1);const auto first_flag_zero=global_flags.first_zero_global(global_flag_input,0);require(first_flag_zero&&first_flag_zero->status==d0::l0::Status::found&&mpz_cmp_ui(first_flag_zero->steps.v,1)==0,"global CORE first-pass STOP shifted");
    d0::l0::Program global_dead_program(6,dead);const auto global_dead=global_dead_program.first_zero_global(dead_input,3);require(global_dead&&global_dead->status==d0::l0::Status::found&&mpz_cmp(global_dead->steps.v,dead_t.v)==0,"global TOTAL first zero failed");
    require(!scoped_blocked.first_zero_global(blocked_input,0),"RATE supplied an unsupported global decision");
    d0::l0::Program unclassified_global(5,scoped_rows,no_cache);require(!unclassified_global.first_zero_global(Vector{Z(1),Z(3),Z(),Z(),Z()},0),"missing proof supplied a global decision");
    d0::l0::Program readonly_global(4,{row({0,1},{},{2})});Vector readonly_input{Z(1),Z(1),Z(),Z(7)};const auto untouched=readonly_global.export_state();
    const auto readonly_zero=readonly_global.first_zero_global(readonly_input,3);require(readonly_zero&&readonly_zero->status==d0::l0::Status::never&&!mpz_sgn(readonly_zero->steps.v)&&readonly_global.export_state()==untouched,"readonly global decision cooked a proof");
    readonly_input[0]=Z();const auto initial_zero=readonly_global.first_zero_global(readonly_input,0);require(initial_zero&&initial_zero->status==d0::l0::Status::found&&!mpz_sgn(initial_zero->steps.v)&&readonly_global.export_state()==untouched,"initial global zero cooked a proof");
    bool invalid_global=false;mpz_set_si(readonly_input[3].v,-1);try{readonly_global.first_zero_global(readonly_input,0);}catch(const std::invalid_argument&){invalid_global=true;}require(invalid_global&&readonly_global.export_state()==untouched,"global validation followed the early answer");
    auto ledger=std::make_shared<d0::l0::Ledger>();d0::l0::Program shared_program(2,{a,b},d0::l0::Limits(),ledger);Z short_t(32);shared_program.evaluate(x,short_t.v);
    auto proof_snapshot=ledger->export_state(),program_snapshot=shared_program.export_state();require(ledger->bytes()>0,"global proof ledger stayed empty");auto reloaded_ledger=std::make_shared<d0::l0::Ledger>();reloaded_ledger->import_state(proof_snapshot);
    d0::l0::Program reloaded_program(2,{a,b},d0::l0::Limits(),reloaded_ledger);reloaded_program.import_state(program_snapshot);
    require(ledger->nodes()==reloaded_ledger->nodes()&&ledger->bytes()==reloaded_ledger->bytes(),"loaded global ledger accounting differs");auto before_bytes=reloaded_ledger->bytes();reloaded_program.evaluate(x,short_t.v);require(reloaded_ledger->bytes()==before_bytes,"hot loaded global proof grew");
    auto empty_ledger=std::make_shared<d0::l0::Ledger>();d0::l0::Program inserted_program(2,{a,b},d0::l0::Limits(),empty_ledger);inserted_program.import_state(program_snapshot);require(empty_ledger->export_state()==proof_snapshot,"staged import changed new global proofs");auto inserted_bytes=empty_ledger->bytes();inserted_program.evaluate(x,short_t.v);require(empty_ledger->bytes()==inserted_bytes,"newly committed clock pointers were not stable");
    const auto base=d0::l0::Ledger::validated_base(proof_snapshot,ledger->max_nodes(),ledger->max_bytes());
    auto left=base->mount(),right=base->mount();
    require(left->base_bytes()==base->bytes()&&right->bytes()==base->bytes(),"mounted global L0 quotas differ");
    d0::l0::Program left_program(2,{a,b},d0::l0::Limits(),left);
    d0::l0::Program right_program(2,{a,b},d0::l0::Limits(),right);
    for(auto* mounted:{&left_program,&right_program}){
        mounted->import_state(program_snapshot);
        require(same(mounted->evaluate(x,short_t.v).values,x),"shared global L0 state changed");
        require(mounted->first_zero(x,short_t.v,0).status!=d0::l0::Status::found,"shared global L0 STOP changed");
        require(mounted->retained_bytes()<mounted->statistics().cache_bytes,"shared proof counted in plan memory");
    }
    require(left->local_proof_count()==0&&right->local_proof_count()==0,"mounted L0 proof admitted twice");
    const auto left_bytes=left->bytes(),right_bytes=right->bytes(),base_bytes=base->bytes();
    require(left->reserve(1,64)&&left->bytes()==left_bytes+64&&right->bytes()==right_bytes&&base->bytes()==base_bytes,"L0 mount changed another quota");
    require(base->export_state()==proof_snapshot&&right->export_state()==proof_snapshot,"mounted L0 export lost base proofs");
    const auto empty_base=d0::l0::Ledger::validated_base({},ledger->max_nodes(),ledger->max_bytes());
    auto appended=empty_base->mount();
    d0::l0::Program appended_program(2,{a,b},d0::l0::Limits(),appended);
    appended_program.import_state(program_snapshot);
    const auto last=appended->local_proof_count();
    require(last&&appended->export_local_state()==proof_snapshot,"local L0 delta lost staged proofs");
    require(appended->export_local_state(last)==empty_base->export_state(),"local L0 delta re-exported saved proofs");
    auto valid_calendar=dead_program.export_state();require(valid_calendar.size()>4&&valid_calendar.substr(valid_calendar.size()-4)==std::string("\3\1\1\0",4),"atomic test requires an uncooked Flat snapshot");auto corrupt_calendar=valid_calendar.substr(0,valid_calendar.size()-4);corrupt_calendar.append("\3\1\1\1\x63",5);
    d0::l0::Program atomic_calendar(6,dead,d0::l0::Limits(),empty_ledger);const auto clean_plan=atomic_calendar.export_state(),clean_proofs=empty_ledger->export_state();const auto clean_nodes=empty_ledger->nodes(),clean_bytes=empty_ledger->bytes();bool rejected=false;try{atomic_calendar.import_state(corrupt_calendar);}catch(const std::invalid_argument&){rejected=true;}
    require(rejected&&atomic_calendar.export_state()==clean_plan&&empty_ledger->export_state()==clean_proofs&&empty_ledger->nodes()==clean_nodes&&empty_ledger->bytes()==clean_bytes,"late corrupt snapshot mutated shared knowledge");atomic_calendar.import_state(valid_calendar);auto atomic_zero=atomic_calendar.first_zero(dead_input,dead_t.v,3);require(atomic_zero.status==d0::l0::Status::found&&mpz_cmp(atomic_zero.steps.v,dead_t.v)==0,"valid import after rollback failed");
    d0::l0::Program already_flat(2,{a,b});require(already_flat.prepare_flat(),"atomic test Flat cooking failed");auto cooked_flat=already_flat.export_state();rejected=false;try{already_flat.import_state(cooked_flat);}catch(const std::invalid_argument&){rejected=true;}require(rejected&&already_flat.export_state()==cooked_flat,"restore replaced a populated Flat plan");
    d0::l0::Limits tiny_flat;
    tiny_flat.cache_bytes=64;
    d0::l0::Program refused_flat(2,{a,b},tiny_flat);
    require(!refused_flat.prepare_flat(),"standalone Flat cooking exceeded the retained byte profile");

    stable_core_selftest();
    bounded_ray_selftest();
    std::cout<<"{\"status\":\"PASS\",\"queries\":"<<queries<<",\"bounded_queries\":"<<bounded<<",\"promotions\":"<<promotions<<"}\n";
}
static void protocol(){
    std::size_t n=0,m=0;std::string ts;long long stop=-1;unsigned mode=0;
    while(std::cin>>n>>m>>ts>>stop>>mode){
        std::vector<pid_row> rows(m);for(auto&r:rows)for(unsigned role=0;role<3;++role){std::cin>>r.size[role];if(r.size[role]>2)throw std::invalid_argument("arity");for(unsigned j=0;j<r.size[role];++j)std::cin>>r.variable[role][j];}
        Vector x(n);for(auto&z:x){std::string s;std::cin>>s;if(mpz_set_str(z.v,s.c_str(),10))throw std::invalid_argument("integer");}
        Z t(ts);
        auto ledger=mode==3?std::make_shared<d0::l0::Ledger>():nullptr;
        d0::l0::Program p(n,rows,d0::l0::Limits(),std::move(ledger));
        const bool forced=mode==4||mode==5;if(forced)p.prepare_flat();
        if(mode==3){std::string hex;std::cin>>hex;if(hex.size()%2)throw std::invalid_argument("odd cache hex");std::string bytes;bytes.reserve(hex.size()/2);auto digit=[](char c)->unsigned{if(c>='0'&&c<='9')return static_cast<unsigned>(c-'0');if(c>='a'&&c<='f')return static_cast<unsigned>(c-'a'+10);throw std::invalid_argument("invalid cache hex");};for(std::size_t j=0;j<hex.size();j+=2)bytes.push_back(static_cast<char>(digit(hex[j])*16+digit(hex[j+1])));p.import_state(bytes);}
        if(mode==6){if(stop<0)throw std::invalid_argument("missing global stop");auto z=p.first_zero_global(x,static_cast<std::size_t>(stop));if(z)std::cout<<static_cast<unsigned>(z->status)<<' '<<z->steps.str()<<'\n';else std::cout<<"3 0\n";}
        else if(mode==1||mode==5){if(stop<0)throw std::invalid_argument("missing stop");auto z=p.first_zero(x,t.v,static_cast<std::size_t>(stop));std::cout<<static_cast<unsigned>(z.status)<<' '<<z.steps.str()<<'\n';}
        else{auto r=p.evaluate(x,t.v,stop<0?std::nullopt:std::optional<std::size_t>(static_cast<std::size_t>(stop)));
            std::cout<<static_cast<unsigned>(r.status)<<' '<<r.steps.str();for(const auto&z:r.values)std::cout<<' '<<z.str();std::cout<<'\n';}
        if(mode==2||mode==3||forced){const auto state=p.export_state();const char*digits="0123456789abcdef";for(unsigned char c:state)std::cout<<digits[c>>4]<<digits[c&15];std::cout<<'\n';if(forced)std::cout<<(p.flat_available()?1:0)<<'\n';}
    }
}
static void stats_json(const d0::l0::Program&p,const std::shared_ptr<d0::l0::Ledger>&ledger){const auto s=p.statistics();std::cout<<"{\"regions\":"<<s.cache_regions<<",\"calendar_records\":"<<s.calendar_records<<",\"calendar_words\":"<<s.calendar_words<<",\"calendar_orbits\":"<<s.calendar_orbits<<",\"calendar_proofs\":"<<s.calendar_proofs<<",\"cache_bytes\":"<<s.cache_bytes<<",\"ledger_nodes\":"<<ledger->nodes()<<",\"ledger_bytes\":"<<ledger->bytes()<<",\"gmp_live_bytes\":"<<gmp_live<<",\"gmp_peak_bytes\":"<<gmp_peak<<",\"rss_bytes\":"<<rss()<<",\"literal_passes\":"<<s.literal_passes<<",\"bounded_passes\":"<<s.bounded_passes<<",\"jumped_passes\":\""<<s.jumped_passes.str()<<"\",\"flat\":"<<(p.flat_available()?1:0)<<",\"linear_depth\":"<<p.linear_depth()<<"}\n";}
static void session(bool profiled=false,bool require_end=false){
    std::size_t n=0,m=0;if(!(std::cin>>n>>m)){if(require_end)throw std::invalid_argument("missing session header");return;}std::size_t nodes=65536,bytes=8u<<20;if(profiled&&!(std::cin>>nodes>>bytes))throw std::invalid_argument("truncated session ledger profile");std::vector<pid_row> rows(m);
    for(auto&r:rows)for(unsigned role=0;role<3;++role){std::cin>>r.size[role];if(r.size[role]>2)throw std::invalid_argument("arity");for(unsigned j=0;j<r.size[role];++j)std::cin>>r.variable[role][j];}
    auto ledger=std::make_shared<d0::l0::Ledger>(nodes,bytes);auto began=std::chrono::steady_clock::now();d0::l0::Program p(n,rows,d0::l0::Limits(),ledger);const auto cooked=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();
    std::string command;while(std::cin>>command){
        if(command=="Q")return;
        if(command=="C"){began=std::chrono::steady_clock::now();const bool ready=p.prepare_flat();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();std::cout<<"{\"flat\":"<<ready<<",\"ns\":"<<elapsed<<"}\n";std::cout.flush();continue;}
        if(command=="L"){
            unsigned depth;if(!(std::cin>>depth))throw std::invalid_argument("missing linear depth");
            const auto live=gmp_live;gmp_peak=live;began=std::chrono::steady_clock::now();
            const bool ready=p.prepare_linear(depth);
            const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();
            std::cout<<"{\"linear\":"<<ready<<",\"depth\":"<<p.linear_depth()<<",\"ns\":"<<elapsed
                     <<",\"gmp_peak_delta\":"<<(gmp_peak-live)<<"}\n";std::cout.flush();continue;
        }
        if(command=="F"||command=="E"){
            unsigned depth=0,kind=0;
            if(command=="E"&&!(std::cin>>depth))throw std::invalid_argument("missing extended depth");
            if(!(std::cin>>kind))throw std::invalid_argument("missing certificate kind");
            const auto live=gmp_live;gmp_peak=live;began=std::chrono::steady_clock::now();
            const bool ready=command=="F"?p.prepare_phase(kind):p.prepare_extended(depth,kind);
            const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();
            std::cout<<"{\"admitted\":"<<ready<<",\"ns\":"<<elapsed<<",\"ledger_bytes\":"<<ledger->bytes()
                     <<",\"gmp_peak_delta\":"<<(gmp_peak-live)<<"}\n";std::cout.flush();continue;
        }
        if(command=="N"){
            unsigned stage,depth;if(!(std::cin>>stage>>depth))throw std::invalid_argument("missing next stage or depth");
            const auto live=gmp_live;gmp_peak=live;began=std::chrono::steady_clock::now();
            const auto kind=p.prepare_next(stage,depth);
            const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();
            std::cout<<"{\"kind\":"<<kind<<",\"stage\":"<<p.next_stage()<<",\"depth\":"<<p.next_depth()
                     <<",\"ns\":"<<elapsed<<",\"ledger_bytes\":"<<ledger->bytes()
                     <<",\"gmp_peak_delta\":"<<(gmp_peak-live)<<"}\n";std::cout.flush();continue;
        }
        if(command=="V"){
            const auto saved=p.export_state();
            d0::l0::Program restored(n,rows,d0::l0::Limits(),std::make_shared<d0::l0::Ledger>(nodes,bytes));
            restored.import_state(saved);
            require(restored.export_state()==saved,"next calendar snapshot changed on native roundtrip");
            std::cout<<"{\"stage\":"<<restored.next_stage()<<",\"depth\":"<<restored.next_depth()<<"}\n";
            std::cout.flush();continue;
        }
        if(command=="G"||command=="J"||command=="H"){
            Vector values;
            if(command=="G"){
                values.resize(n);
                for(auto& value:values){
                    std::string token;
                    if(!(std::cin>>token)||mpz_set_str(value.v,token.c_str(),10))
                        throw std::invalid_argument("invalid guard preparation input");
                }
            }
            const auto live=gmp_live;
            gmp_peak=live;
            began=std::chrono::steady_clock::now();
            const auto kind=command=="G"?p.prepare_guards(values):
                            command=="J"?p.prepare_composed_face():p.prepare_history_four();
            const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(
                std::chrono::steady_clock::now()-began).count();
            std::cout<<"{\"kind\":"<<kind<<",\"ns\":"<<elapsed<<",\"ledger_nodes\":"<<ledger->nodes()
                     <<",\"ledger_bytes\":"<<ledger->bytes()<<",\"gmp_peak_delta\":"<<(gmp_peak-live)<<"}\n";
            std::cout.flush();continue;
        }
        if(command=="Y"){
            const auto live=gmp_live;gmp_peak=live;began=std::chrono::steady_clock::now();
            const auto kind=p.prepare_late();
            const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();
            std::cout<<"{\"kind\":"<<kind<<",\"ns\":"<<elapsed<<",\"ledger_bytes\":"<<ledger->bytes()
                     <<",\"gmp_peak_delta\":"<<(gmp_peak-live)<<"}\n";std::cout.flush();continue;
        }
        if(command=="S"){stats_json(p,ledger);std::cout.flush();continue;}
        if(command=="I"){std::cout<<"{\"constructor_ns\":"<<cooked<<"}\n";std::cout.flush();continue;}
        if(command=="K"){unsigned long repeats;std::cin>>repeats;if(!repeats)throw std::invalid_argument("zero constructor repeats");std::size_t checksum=0;began=std::chrono::steady_clock::now();for(unsigned long j=0;j<repeats;++j){d0::l0::Program instance(n,rows,d0::l0::Limits(),ledger);checksum+=instance.width();}const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();std::cout<<"{\"ns\":"<<elapsed<<",\"repeats\":"<<repeats<<",\"checksum\":"<<checksum<<"}\n";std::cout.flush();continue;}
        if(command=="X"||command=="P"){const auto state=command=="X"?p.export_state():ledger->export_state();const char*digits="0123456789abcdef";for(unsigned char c:state)std::cout<<digits[c>>4]<<digits[c&15];std::cout<<'\n';std::cout.flush();continue;}
        if(command!="R"&&command!="B"&&command!="Z")throw std::invalid_argument("unknown session command");
        unsigned long repeats=1;if(command=="B")std::cin>>repeats;std::string ts;long long stop=-1;unsigned mode=0;std::cin>>ts>>stop>>mode;Z t(ts);Vector x(n);for(auto&z:x){std::string s;std::cin>>s;if(mpz_set_str(z.v,s.c_str(),10))throw std::invalid_argument("integer");}
        if(!repeats)throw std::invalid_argument("zero benchmark repeats");const auto observed=stop<0?std::nullopt:std::optional<std::size_t>(static_cast<std::size_t>(stop));gmp_peak=gmp_live;const auto initial_memory=gmp_live;began=std::chrono::steady_clock::now();Z checksum;unsigned status=0;
        if(command=="Z"){
            if(!observed||(mode!=1&&mode!=2))throw std::invalid_argument("invalid late date request");
            const auto answer=p.try_late_date(x,mode==1?t.v:nullptr,*observed);
            const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();
            std::cout<<(answer?static_cast<unsigned>(answer->status):3u)<<' '
                     <<(answer?answer->steps.str():"0")<<' '<<(gmp_peak-initial_memory)<<' '<<elapsed<<'\n';
            std::cout.flush();continue;
        }
        if(mode==1){if(!observed)throw std::invalid_argument("missing stop");d0::l0::Zero last;for(unsigned long j=0;j<repeats;++j)last=p.first_zero(x,t.v,*observed);const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();checksum=last.steps;status=static_cast<unsigned>(last.status);
            if(command=="R")std::cout<<status<<' '<<last.steps.str()<<'\n';else std::cout<<"{\"ns\":"<<elapsed<<",\"repeats\":"<<repeats<<",\"status\":"<<status<<",\"checksum\":"<<mpz_fdiv_ui(checksum.v,1000000007)<<",\"gmp_peak_delta\":"<<(gmp_peak-initial_memory)<<"}\n";
        }else if(mode==2){if(!observed)throw std::invalid_argument("missing global session stop");std::optional<d0::l0::Zero> last;for(unsigned long j=0;j<repeats;++j)last=p.first_zero_global(x,*observed);const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();if(last){checksum=last->steps;status=static_cast<unsigned>(last->status);}else status=3;
            if(command=="R")std::cout<<status<<' '<<checksum.str()<<'\n';else std::cout<<"{\"ns\":"<<elapsed<<",\"repeats\":"<<repeats<<",\"status\":"<<status<<",\"checksum\":"<<mpz_fdiv_ui(checksum.v,1000000007)<<",\"gmp_peak_delta\":"<<(gmp_peak-initial_memory)<<"}\n";
        }else{d0::l0::Result last;for(unsigned long j=0;j<repeats;++j)last=p.evaluate(x,t.v,observed);const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-began).count();checksum=last.steps;for(const auto&v:last.values)mpz_add(checksum.v,checksum.v,v.v);status=static_cast<unsigned>(last.status);
            if(command=="R"){std::cout<<status<<' '<<last.steps.str();for(const auto&v:last.values)std::cout<<' '<<v.str();std::cout<<'\n';}else std::cout<<"{\"ns\":"<<elapsed<<",\"repeats\":"<<repeats<<",\"status\":"<<status<<",\"checksum\":"<<mpz_fdiv_ui(checksum.v,1000000007)<<",\"gmp_peak_delta\":"<<(gmp_peak-initial_memory)<<"}\n";
        }std::cout.flush();
    }
    if(require_end)throw std::invalid_argument("truncated session before Q");
}
static void session_batch(){
    unsigned cases=0;
    if(!(std::cin>>cases)||!cases||cases>16)
        throw std::invalid_argument("session batch requires 1 to 16 cases");
    for(unsigned index=0;index<cases;++index){
        try{session(false,true);}
        catch(const std::exception& error){
            throw std::runtime_error("session batch case "+std::to_string(index)+": "+error.what());
        }
    }
    std::string extra;
    if(std::cin>>extra)throw std::invalid_argument("trailing session batch data");
}
static void batch(bool profiled=false,bool admissions=false){
    std::size_t n=0,m=0,queries=0;unsigned forced=0;
    while(std::cin>>n>>m>>queries>>forced){
        std::size_t ledger_nodes=65536,ledger_bytes=8u<<20;if(profiled&&!(std::cin>>ledger_nodes>>ledger_bytes))throw std::invalid_argument("truncated batch ledger profile");if(forced>3)throw std::invalid_argument("invalid batch cooking flag");std::vector<pid_row> rows(m);for(auto&r:rows)for(unsigned role=0;role<3;++role){std::cin>>r.size[role];if(r.size[role]>2)throw std::invalid_argument("arity");for(unsigned j=0;j<r.size[role];++j)std::cin>>r.variable[role][j];}
        auto ledger=std::make_shared<d0::l0::Ledger>(ledger_nodes,ledger_bytes);d0::l0::Program plan(n,rows,d0::l0::Limits(),ledger);
        if(admissions){
            if(queries||forced<2)throw std::invalid_argument("invalid census request");
            const auto live=gmp_live;gmp_peak=live;const auto start=std::chrono::steady_clock::now();
            const bool ready=plan.prepare_linear(forced-1);
            const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-start).count();
            std::cout<<ready<<' '<<plan.linear_depth()<<' '<<elapsed<<' '<<ledger->bytes()<<' '<<(gmp_peak-live)<<'\n';
            continue;
        }
        if(forced==1)plan.prepare_flat();else if(forced>1&&!plan.prepare_linear(forced-1))throw std::invalid_argument("linear batch admission failed");
        for(std::size_t query=0;query<queries;++query){std::string ts;long long stop=-1;unsigned mode=0;if(!(std::cin>>ts>>stop>>mode))throw std::invalid_argument("truncated batch query");Z t(ts);Vector x(n);for(auto&z:x){std::string value;if(!(std::cin>>value)||mpz_set_str(z.v,value.c_str(),10))throw std::invalid_argument("batch integer");}
            if(mode==1){if(stop<0)throw std::invalid_argument("missing batch stop");auto result=plan.first_zero(x,t.v,static_cast<std::size_t>(stop));std::cout<<static_cast<unsigned>(result.status)<<' '<<result.steps.str()<<'\n';}
            else if(mode==2){if(stop<0)throw std::invalid_argument("missing global batch stop");auto result=plan.first_zero_global(x,static_cast<std::size_t>(stop));if(result)std::cout<<static_cast<unsigned>(result->status)<<' '<<result->steps.str()<<'\n';else std::cout<<"3 0\n";}
            else if(mode==0){auto result=plan.evaluate(x,t.v,stop<0?std::nullopt:std::optional<std::size_t>(static_cast<std::size_t>(stop)));std::cout<<static_cast<unsigned>(result.status)<<' '<<result.steps.str();for(const auto&v:result.values)std::cout<<' '<<v.str();std::cout<<'\n';}
            else throw std::invalid_argument("invalid batch query mode");
        }std::cout.flush();
    }
}
static std::string unhex(const std::string&hex){if(hex.size()%2)throw std::invalid_argument("odd cache hex");auto digit=[](char c)->unsigned{if(c>='0'&&c<='9')return static_cast<unsigned>(c-'0');if(c>='a'&&c<='f')return static_cast<unsigned>(c-'a'+10);throw std::invalid_argument("invalid cache hex");};std::string data;data.reserve(hex.size()/2);for(std::size_t j=0;j<hex.size();j+=2)data.push_back(static_cast<char>(16*digit(hex[j])+digit(hex[j+1])));return data;}
static void ledger_protocol(){
    using d0::l0::Ledger;
    std::string command,hex;
    while(std::cin>>command>>hex){
        auto input=unhex(hex);
        std::string result;
        if(command=="I"){
            Ledger ledger;
            ledger.import_state(input);
            result=ledger.export_state();
        }else if(command=="M"||command=="R"){
            std::string right;
            std::cin>>right;
            if(command=="M")result=Ledger::merge_states(input,unhex(right));
            else{
                const Ledger profile;
                const auto prior=Ledger::validated_base(input,profile.max_nodes(),profile.max_bytes());
                const auto old=prior->export_state();
                const auto refreshed=Ledger::validated_base(unhex(right),profile.max_nodes(),profile.max_bytes(),prior.get());
                require(prior->export_state()==old,"L0 refresh changed the previous proof base");
                result=refreshed->mount()->export_state();
            }
        }else throw std::invalid_argument("unknown ledger command");
        const char*digits="0123456789abcdef";
        for(unsigned char c:result)std::cout<<digits[c>>4]<<digits[c&15];
        std::cout<<'\n';
        std::cout.flush();
    }
}
#include "l0_four_census_test.hpp"
#include "l0_next_census_test.hpp"
#include "l0_structure_census_test.hpp"
static void sampled_flat_selftest(){
    using namespace d0::l0;
    const auto make=[](std::initializer_list<unsigned long> sources,
                       std::initializer_list<unsigned long> guards,
                       std::initializer_list<unsigned long> targets){
        pid_row row{};
        unsigned role=0;
        for(auto list:{sources,guards,targets}){
            for(auto v:list)row.variable[role][row.size[role]++]=v;
            ++role;
        }
        return row;
    };
    const auto delta=make({0,1},{},{2});
    const auto refill=make({2},{},{0,1});
    const std::vector<pid_row> flat={delta,refill,delta,refill};
    const std::vector<pid_row> branching={
        make({0},{1,2},{3,4}),make({1,5},{},{4,6}),make({3,4},{},{0,5}),
        make({5},{4},{3,7}),make({5,6},{0},{1,2}),make({0,8},{9},{})
    };
    const auto flat_base=classify_control(3,flat);
    const auto flat_candidate=classify_flat_candidate(3,flat);
    require(flat_base.flat()&&flat_base.label==flat_candidate.label&&flat_candidate.all_clocks(),
            "sampled witness declined a flat original tape");
    const auto rejected=classify_flat_candidate(10,branching);
    require(rejected.reason=="CONTROL_NONFLAT_WITNESS"&&rejected.regions.empty()&&
            !rejected.counters.count("queries"),"sampled witness did not avoid graph compilation");
    const auto full=classify_control(10,branching);
    require(!full.flat()&&full.counters.count("queries"),"sampled witness replaced the full classifier");
}

int main(int argc,char**argv){
    mp_set_memory_functions(tracked_alloc,tracked_realloc,tracked_free);
    try{
        const std::string mode=argc>1?argv[1]:"";
        if(mode=="--protocol")protocol();
        else if(mode=="--session")session();
        else if(mode=="--session-profile")session(true);
        else if(mode=="--session-batch")session_batch();
        else if(mode=="--batch")batch();
        else if(mode=="--batch-profile")batch(true);
        else if(mode=="--linear-census")batch(true,true);
        else if(mode=="--four-census")four_census();
        else if(mode=="--next-census")next_census();
        else if(mode=="--guard-census")structure_census(StructureRoute::guards);
        else if(mode=="--face-census")structure_census(StructureRoute::face);
        else if(mode=="--history-four-census")structure_census(StructureRoute::history_four);
        else if(mode=="--late-census")structure_census(StructureRoute::late);
        else if(mode=="--ledger")ledger_protocol();
        else if(mode=="--stable-core")stable_core_selftest();
        else if(mode=="--bounded-ray")bounded_ray_selftest();
        else if(mode=="--sampled-flat")sampled_flat_selftest();
        else if(mode=="--numeric-budget")numeric_budget_selftest();
        else if(mode=="--stop-state-tier")stop_state_tier_selftest();
        else if(mode=="--binomial-budget")binomial_budget_selftest();
        else selftest();
        return 0;
    }catch(const std::exception& e){
        std::cerr<<e.what()<<'\n';
        return 1;
    }
}
