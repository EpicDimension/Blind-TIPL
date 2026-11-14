#include "d0.hpp"
#include "numeric_limit.hpp"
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
}
int main() {
    using namespace d0;
    Engine engine; Z t(9ul); Vector x(4);for(auto& v:x)mpz_set_ui(v.v,7);
    Matrix original=sample(4,2), caller=original;
    const auto first=engine.from_matrix(caller);
    const auto base=engine.stats().matrices;
    for(unsigned i=0;i<100;++i){const auto hit=engine.from_matrix(caller);
        require(hit.matrix_id==first.matrix_id);require(engine.stats().matrices==base);}
    // Profiles belong to Engine. Mutable caller metadata may be stale or false.
    caller.profiled=true;caller.fits64=true;caller.maximum=0;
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
        require(same(engine.describe(first.id).matrix.a,original.a));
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
        mpz_set_ui(jordan.a[n-1].v,1);const auto prepared=engine.from_matrix(jordan);
        for(unsigned bits:{129u,4097u,16385u,65537u}){
            Z horizon;mpz_setbit(horizon.v,bits);mpz_add_ui(horizon.v,horizon.v,17);
            for(unsigned neighbour=0;neighbour<2;++neighbour){
                if(neighbour)mpz_add_ui(horizon.v,horizon.v,1);
                const auto powered=engine.power(prepared.id,horizon.v);
                require(powered.n==n);
                for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){
                    const auto value=powered.a[i*n+j].v;
                    if(i==0&&j+1==n)require(mpz_cmp(value,horizon.v)==0);
                    else require(mpz_cmp_ui(value,i==j?1ul:0ul)==0);
                }
                Vector input(n,Z(1ul));auto expected=input;
                mpz_add(expected[0].v,expected[0].v,horizon.v);
                require(same(engine.apply(prepared.id,input,horizon.v),expected));
                require(same(engine.apply(prepared.id,input,horizon.v),expected));
            }
        }
    }
    std::cout<<"PASS matrix ownership, 1024 rehash inputs and huge exponent keys\n";
}
