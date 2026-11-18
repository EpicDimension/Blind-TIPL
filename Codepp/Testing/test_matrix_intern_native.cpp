#include "d0.hpp"
#include "numeric_limit.hpp"
#include <atomic>
#include <chrono>
#include <iostream>
#include <stdexcept>

namespace {
using namespace d0;
Matrix sample(std::size_t n, unsigned long seed) {
    Matrix m; m.n=n; m.a.resize(n*n);
    for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j)
        mpz_set_ui(m.a[i*n+j].v,i==j?seed+1:(i+1==j?1:0));
    return m;
}
bool same(const Vector& a,const Vector& b) {
    if(a.size()!=b.size())return false;
    for(std::size_t i=0;i<a.size();++i)if(mpz_cmp(a[i].v,b[i].v))return false;
    return true;
}
Vector literal(const Matrix& m,Vector x,unsigned steps) {
    while(steps--){Vector y(m.n);for(std::size_t i=0;i<m.n;++i)
        for(std::size_t j=0;j<m.n;++j)mpz_addmul(y[i].v,m.a[i*m.n+j].v,x[j].v);
        x.swap(y);
    }
    return x;
}
void require(bool value){if(!value)throw std::runtime_error("matrix interning changed an owned value");}
template<class Operation> bool limited(Operation action) {
    try { action(); }
    catch(const std::runtime_error& error) {
        return std::string(error.what()).find("limite numerico")!=std::string::npos;
    }
    return false;
}

void* (*gmp_allocate)(std::size_t)=nullptr;
void* (*gmp_reallocate)(void*,std::size_t,std::size_t)=nullptr;
std::atomic<bool> warm_lane_probe{false};
std::atomic<std::size_t> worker_allocations{0};
thread_local bool lane_probe_caller=false;

void observe_lane_allocation(){
    if(!lane_probe_caller)++worker_allocations;
    if(warm_lane_probe.load()){
        // Deterministically exceed the worker admission threshold during warmup.
        const auto deadline=std::chrono::steady_clock::now()+std::chrono::microseconds(75);
        while(std::chrono::steady_clock::now()<deadline){}
    }
}

void* lane_probe_allocate(std::size_t size){
    observe_lane_allocation();
    return gmp_allocate(size);
}

void* lane_probe_reallocate(void* ptr,std::size_t before,std::size_t size){
    observe_lane_allocation();
    return gmp_reallocate(ptr,before,size);
}

void test_hierarchy_lane_numeric_limit(){
    void (*release)(void*,std::size_t)=nullptr;
    lane_probe_caller=true;
    mp_get_memory_functions(&gmp_allocate,&gmp_reallocate,&release);
    mp_set_memory_functions(lane_probe_allocate,lane_probe_reallocate,release);
    const auto check=[](bool exact){
        if(!exact)throw std::runtime_error("hierarchy lane changed a numeric limit decision");
    };
    // Each child makes three copies of its input. The parent then clears them.
    // The large root input and the final state fit 80 bits, but its child output does not.
    const Z pid("130031116875272325590660787736313"), t(1ul), big("1099511627776");
    constexpr std::size_t width=15, stop=14;
    Vector small(width), expected(width);
    small[0]=small[7]=Z(4ul);
    small[2]=small[9]=small[stop]=Z(1ul);
    expected[1]=expected[8]=Z(4ul);
    for(std::size_t workers:{1,2})for(bool stopping:{false,true}){
        Engine engine;
        engine.set_hierarchy_workers(workers);
        const auto id=engine.analyze(pid.v).id;
        const auto query=[&](const Vector& input){
            if(!stopping){check(same(engine.apply_analyzed(id,input,t.v),expected));return;}
            const auto result=engine.evaluate_analyzed(id,input,t.v,stop);
            check(same(result.values,expected)&&result.terminated&&result.has_first_zero&&
                  mpz_cmp_ui(result.steps.v,1)==0&&mpz_cmp_ui(result.first_zero.v,1)==0);
        };
        {
            const numeric_limit::Scope scope(64,8192);
            warm_lane_probe=workers>1;
            query(small);
            query(small);
            warm_lane_probe=false;
        }
        worker_allocations=0;
        for(std::size_t source:{2,9}){
            auto input=small;
            input[source]=big;
            const numeric_limit::Scope scope(64,80);
            check(limited([&]{query(input);}));
        }
        check((worker_allocations.load()>0)==(workers>1));
        {
            const numeric_limit::Scope scope(64,80);
            query(small);
        }
        {
            const numeric_limit::Scope scope(64,8192);
            auto input=small;
            input[9]=big;
            query(input);
        }
    }
}
}
int main() {
    using namespace d0;
    test_hierarchy_lane_numeric_limit();
    Engine engine; Z t(9ul); Vector x(4);for(auto& v:x)mpz_set_ui(v.v,7);
    Matrix original=sample(4,2), caller=original;
    const auto first=engine.from_matrix(caller);
    const auto base=engine.stats().matrices;
    for(unsigned i=0;i<100;++i){const auto hit=engine.from_matrix(caller);
        require(hit.matrix_id==first.matrix_id);require(engine.stats().matrices==base);}
    // Profiles belong to Engine. Mutable caller metadata may be stale or false.
    caller.profiled=true;caller.fits64=true;caller.maximum=0;
    caller.max_bits=1;caller.total_bits=1;
    caller.offsets={0};caller.columns={99};caller.small={0};
    mpz_set_ui(caller.a[0].v,19);
    const auto changed=engine.from_matrix(caller);
    require(changed.matrix_id!=first.matrix_id);
    require(same(engine.apply(first.id,x,t.v),literal(original,x,9)));
    require(same(engine.apply(changed.id,x,t.v),literal(caller,x,9)));
    // A public Matrix can carry forged metadata, while the Engine profile is
    // safe to reuse under a smaller limit than the one used to prepare it.
    {
        const numeric_limit::Scope limit(4);
        bool caller_rejected=false, compiled_rejected=false;
        Engine separate;
        try{separate.from_matrix(caller);}catch(const std::runtime_error&){caller_rejected=true;}
        try{engine.describe(changed.id);}catch(const std::runtime_error&){compiled_rejected=true;}
        require(caller_rejected&&compiled_rejected);
        bool direct_rejected=false;
        const Z mask(15ul);
        try{engine.matrix_for(changed.id,mask.v);}catch(const std::runtime_error&){direct_rejected=true;}
        require(direct_rejected);
        require(same(engine.describe(first.id).matrix.a,original.a));
        require(same(engine.matrix_for(first.id,mask.v).a,original.a));
    }
    // Rehash the borrowed-key index and destroy all temporary inputs.
    for(unsigned long seed=20;seed<1044;++seed){auto temporary=sample(4,seed);
        const auto prepared=engine.from_matrix(temporary);
        require(same(engine.apply(prepared.id,x,t.v),literal(temporary,x,9)));}
    require(engine.from_matrix(original).matrix_id==first.matrix_id);
    require(same(engine.apply(first.id,x,t.v),literal(original,x,9)));
    // Sparse compaction and a completely inactive coordinate preserve A^T.
    Matrix sparse=sample(4,3);for(std::size_t i=0;i<4;++i){
        mpz_set_ui(sparse.a[2*4+i].v,0);mpz_set_ui(sparse.a[i*4+2].v,0);}
    const auto compact=engine.from_matrix(sparse);
    require(compact.active.size()==3);
    require(same(engine.apply(compact.id,x,t.v),literal(sparse,x,9)));
    Matrix zeros;zeros.n=4;zeros.a.resize(16);
    const auto empty=engine.from_matrix(zeros);
    require(empty.active.empty());
    for(const Prepared* handle:{&first,&compact,&empty}){
        const auto before=engine.stats();
        for(unsigned long bits:{0ul,5ul,15ul}){
            const Z mask(bits);
            auto direct=engine.matrix_for(handle->id,mask.v);
            require(direct.n==handle->width&&same(direct.a,handle->matrix.a));
            const auto described=engine.describe(handle->id);
            require(same(described.support,handle->support)&&described.active==handle->active);
            mpz_set_ui(direct.a.front().v,73);
            require(same(engine.matrix_for(handle->id,mask.v).a,handle->matrix.a));
        }
        const auto after=engine.stats();
        require(before.matrices==after.matrices&&before.supports==after.supports&&
                before.successor_computations==after.successor_computations);
        for(long bits:{-1l,16l}){
            bool mask_rejected=false;
            Z outside;mpz_set_si(outside.v,bits);
            try{engine.matrix_for(handle->id,outside.v);}
            catch(const std::invalid_argument&){mask_rejected=true;}
            require(mask_rejected);
        }
    }
    {
        const pid_limits limits{{0,0,0,0},(1u<<PID_DEPTH)|(1u<<PID_DELTAS)};
        const Z guarded_pid(5ul), closed(5ul), open(7ul);
        const auto guarded=engine.cook(guarded_pid.v,&limits);
        require(guarded.guarded);
        const auto disabled=engine.matrix_for(guarded.id,closed.v);
        const auto enabled=engine.matrix_for(guarded.id,open.v);
        require(disabled.n==3&&enabled.n==3);
        require(same(literal(disabled,{Z(2ul),Z(),Z(7ul)},1),{Z(2ul),Z(),Z(7ul)}));
        require(same(literal(enabled,{Z(2ul),Z(1ul),Z(7ul)},1),{Z(),Z(1ul),Z(9ul)}));
        const auto before=engine.stats();
        require(same(engine.matrix_for(guarded.id,closed.v).a,disabled.a));
        require(same(engine.matrix_for(guarded.id,open.v).a,enabled.a));
        require(engine.stats().matrices==before.matrices&&
                engine.stats().symbolic_advances==before.symbolic_advances);
    }
    // A rank-one matrix can have a 64-bit factor even if some entries
    // and intermediate products require multiple GMP limbs.
    const Z one(1ul), two(2ul), no(0ul), huge_horizon("18446744073709551616");
    for(const char* boundary:{"4294967295","4294967296","18446744073709551615",
                             "18446744073709551616"}){
        const Z coefficient(boundary);
        for(bool unit:{true,false}){
            const Z root=unit?one:two;
            const Vector u{root,no,coefficient,root,root}, v{one,coefficient,no,no,no};
            Matrix rank;rank.n=u.size();rank.a.resize(rank.n*rank.n);
            for(std::size_t i=0;i<rank.n;++i)for(std::size_t j=0;j<rank.n;++j)
                mpz_mul(rank.a[i*rank.n+j].v,u[i].v,v[j].v);
            const auto prepared=engine.from_matrix(rank);
            for(const Z* input:{&no,&one,&huge_horizon}){
                const Vector values{one,*input,no,no,no};
                const auto expected=literal(rank,values,2);
                const auto& steps=unit?huge_horizon:two;
                require(same(engine.apply(prepared.id,values,steps.v),expected));
                require(same(engine.apply(prepared.id,values,steps.v),expected));
            }
        }
    }
    // Cached cubic powers can share equal entries, while the public copy owns
    // every entry independently and remains writable after the cache is used.
    Matrix cubic;
    cubic.n=3;
    for(unsigned long cell:{2ul,1ul,1ul,1ul,1ul,0ul,0ul,0ul,1ul})cubic.a.emplace_back(cell);
    const auto cubic_plan=engine.from_matrix(cubic);
    Z long_run(8201ul);
    const auto expected_power=engine.power(cubic_plan.id,long_run.v);
    require(mpz_cmp(expected_power.a[1].v,expected_power.a[2].v)==0);
    auto copy=engine.power(cubic_plan.id,long_run.v);
    const auto misses=engine.stats().power_misses;
    for(auto& cell:copy.a)mpz_set_ui(cell.v,77);
    require(same(engine.power(cubic_plan.id,long_run.v).a,expected_power.a));
    require(engine.stats().power_misses==misses);
    require(same(engine.apply(cubic_plan.id,Vector(3,Z(1ul)),long_run.v),
                 literal(cubic,Vector(3,Z(1ul)),8201)));
    // Huge exponents remain modest exact outputs for N^2=0. Exercise binary
    // cache keys, their final partial machine word, hits and neighbouring keys.
    for(std::size_t n:{std::size_t(4),std::size_t(8),std::size_t(16)}){
        Matrix jordan; jordan.n=n;jordan.a.resize(n*n);
        for(std::size_t i=0;i<n;++i)mpz_set_ui(jordan.a[i*n+i].v,1);
        // Two source columns share the sink and must not share scratch values.
        mpz_set_ui(jordan.a[n-2].v,1);
        mpz_set_ui(jordan.a[n-1].v,1);
        const auto prepared=engine.from_matrix(jordan);
        for(unsigned bits:{129u,4097u,16385u,65537u}){
            Z horizon;mpz_setbit(horizon.v,bits);mpz_add_ui(horizon.v,horizon.v,17);
            for(unsigned neighbour=0;neighbour<2;++neighbour){
                if(neighbour)mpz_add_ui(horizon.v,horizon.v,1);
                const auto powered=engine.power(prepared.id,horizon.v);
                require(powered.n==n);
                for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){
                    const auto value=powered.a[i*n+j].v;
                    if(i==0&&j>=n-2)require(mpz_cmp(value,horizon.v)==0);
                    else require(mpz_cmp_ui(value,i==j?1ul:0ul)==0);
                }
                Vector input(n,Z(1ul));auto expected=input;
                mpz_addmul_ui(expected[0].v,horizon.v,2);
                require(same(engine.apply(prepared.id,input,horizon.v),expected));
                require(same(engine.apply(prepared.id,input,horizon.v),expected));
            }
        }
    }
    {
        Matrix compact_limit;
        compact_limit.n=2;
        compact_limit.a={Z(3ul), Z(), Z(), Z()};
        const auto prepared=engine.from_matrix(compact_limit);
        const auto exact=engine.power(prepared.id,two.v);
        require(mpz_cmp_ui(exact.a.front().v,9)==0);
        {
            const numeric_limit::Scope scope(4,7);
            require(same(engine.power(prepared.id,two.v).a,exact.a));
        }
        {
            const numeric_limit::Scope scope(4,6);
            require(limited([&]{engine.power(prepared.id,two.v);}));
            require(same(engine.power(prepared.id,one.v).a,compact_limit.a));
        }
        {
            const numeric_limit::Scope scope(3,7);
            require(limited([&]{engine.power(prepared.id,two.v);}));
        }
        {
            const numeric_limit::Scope scope(0,1);
            require(same(engine.power(prepared.id,two.v).a,exact.a));
        }
        Matrix fanout;
        fanout.n=3;
        fanout.a={Z(), Z(), Z(), one, Z(), Z(), one, Z(), Z()};
        const auto fanout_id=engine.from_matrix(fanout).id;
        const Vector initial{Z(4ul), Z(), Z()}, expected{Z(), Z(4ul), Z(4ul)};
        {
            const numeric_limit::Scope scope(3,7);
            const Z horizon("79228162514264337593543950336");
            const auto stopped=engine.evaluate_exact(fanout_id,initial,horizon.v,0);
            require(same(stopped.values,expected)&&stopped.terminated&&stopped.has_first_zero&&
                    mpz_cmp_ui(stopped.steps.v,1)==0&&mpz_cmp_ui(stopped.first_zero.v,1)==0);
        }
        {
            const numeric_limit::Scope scope(3,6);
            require(limited([&]{engine.apply(fanout_id,initial,one.v);}));
            require(same(engine.apply(fanout_id,initial,no.v),initial));
        }
    }
    std::cout<<"PASS matrix ownership, 1024 rehash inputs and huge exponent keys\n";
}
