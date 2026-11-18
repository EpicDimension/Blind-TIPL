#include "l0_generic.cpp"
#define main original_generic_test_main
#include "test_l0_generic_native.cpp"
#undef main
using namespace d0::l0;
/* Nonnegative linear lower precondition. Guards need no input assumptions. */
bool lower_monotone(std::size_t n,const std::vector<pid_row>&rows,std::size_t stop,std::size_t max_bits){
    Vector reader(n);mpz_set_ui(reader[stop].v,1);Z sum,available;
    for(auto pc=rows.size();pc>0;--pc){const auto&r=rows[pc-1];mpz_set_ui(sum.v,0);
        for(unsigned j=0;j<r.size[2];++j)mpz_add(sum.v,sum.v,reader[r.variable[2][j]].v);
        if(nonzero(sum)&&mpz_sizeinbase(sum.v,2)>max_bits)return false;
        auto a=r.variable[0][0];
        if(r.size[0]==1){if(!r.size[1]||mpz_cmp(reader[a].v,sum.v)>0)mpz_set(reader[a].v,sum.v);}
        else{
            auto b=r.variable[0][1];if(b==stop)std::swap(a,b);
            available=sum;if(mpz_cmp(reader[a].v,available.v)>0)reader[a]=available;
            mpz_sub(available.v,available.v,reader[a].v);
            if(mpz_cmp(reader[b].v,available.v)>0)reader[b]=available;
        }
    }
    return mpz_cmp_ui(reader[stop].v,1)>=0;
}
bool lower_monotone_bit(std::size_t n,const std::vector<pid_row>&rows,std::size_t stop){
    if(n>64||stop>=n)throw std::invalid_argument("clipped lower-reader width exceeds64");
    const auto wanted=UINT64_C(1)<<stop;auto reader=wanted;
    for(auto pc=rows.size();pc>0;--pc){const auto&r=rows[pc-1];unsigned sum=0;
        for(unsigned j=0;j<r.size[2];++j)sum+=static_cast<unsigned>((reader>>r.variable[2][j])&1);
        const auto a=UINT64_C(1)<<r.variable[0][0];
        if(r.size[0]==1){if(!sum)reader&=~a;else if(!r.size[1])reader|=a;}
        else{const auto b=UINT64_C(1)<<r.variable[0][1],both=a|b;
            if(!sum)reader&=~both;
            else if(sum==1&&(reader&both)==both)reader&=~(r.variable[0][1]==stop?a:b);
        }
        if(!reader)return false;
    }
    return (reader&wanted)!=0;
}

static bool scalar_clipped(std::size_t n,const std::vector<pid_row>&rows,std::size_t stop){
    std::vector<unsigned> c(n,0);c[stop]=1;
    for(auto pc=rows.size();pc>0;--pc){const auto&r=rows[pc-1];unsigned sum=0;for(unsigned j=0;j<r.size[2];++j)sum+=c[r.variable[2][j]];auto a=r.variable[0][0];
        if(r.size[0]==1)c[a]=r.size[1]?std::min(c[a],std::min(sum,1u)):std::min(sum,1u);
        else{auto b=r.variable[0][1];if(b==stop)std::swap(a,b);c[a]=std::min(c[a],sum);sum-=c[a];c[b]=std::min(c[b],sum);}}
    return c[stop]!=0;
}
static std::vector<std::optional<unsigned long>> literal_global(const std::vector<pid_row>&rows,Vector x,ProofKind kind){
    std::vector<unsigned char> consumed(x.size(),0);
    for(const auto&r:rows)for(unsigned j=0;j<r.size[0];++j)consumed[r.variable[0][j]]=1;
    std::vector<std::optional<unsigned long>> dates(x.size());
    auto remaining=x.size();
    std::set<std::string> seen;
    unsigned long events=0;
    for(unsigned long date=0;date<10000;++date){
        // Date queries observe the same path and check zero before a repeat.
        for(std::size_t j=0;j<x.size();++j)if(!dates[j]&&!nonzero(x[j])){dates[j]=date;--remaining;}
        if(!remaining)return dates;
        std::string key;
        if(kind==ProofKind::total_flow)key=std::to_string(events)+":";
        for(std::size_t j=0;j<x.size();++j){
            if(kind==ProofKind::core_bounded&&consumed[j])key+=x[j].str()+",";
            key+=nonzero(x[j])?'1':'0';
        }
        if(!seen.insert(key).second)return dates;
        for(const auto&r:rows){bool enabled=true;for(unsigned j=0;j<r.size[1];++j)enabled=enabled&&nonzero(x[r.variable[1][j]]);if(!enabled)continue;Z q=x[r.variable[0][0]];if(r.size[0]==2&&mpz_cmp(q.v,x[r.variable[0][1]].v)>0)q=x[r.variable[0][1]];if(r.size[0]==2&&nonzero(q))++events;for(unsigned j=0;j<r.size[0];++j)mpz_sub(x[r.variable[0][j]].v,x[r.variable[0][j]].v,q.v);for(unsigned j=0;j<r.size[2];++j)mpz_add(x[r.variable[2][j]].v,x[r.variable[2][j]].v,q.v);}
    }throw std::logic_error("independent global oracle exhausted");
}
static void loaded_global_properties(){std::mt19937_64 rng(2026102231);std::size_t words=0,queries=0;
    for(unsigned trial=0;trial<3000;++trial){const std::size_t n=1+rng()%6,m=rng()%9;std::vector<pid_row>rows;for(std::size_t pc=0;pc<m;++pc){std::vector<unsigned long>names(n);for(std::size_t j=0;j<n;++j)names[j]=static_cast<unsigned long>(j);std::shuffle(names.begin(),names.end(),rng);pid_row r{};const auto ns=1+rng()%std::min<std::size_t>(n,2),ng=rng()%(std::min<std::size_t>(2,n-ns)+1),nt=rng()%(std::min<std::size_t>(2,n-ns-ng)+1);std::size_t at=0;for(unsigned role=0;role<3;++role){r.size[role]=static_cast<unsigned>(role==0?ns:role==1?ng:nt);for(unsigned j=0;j<r.size[role];++j)r.variable[role][j]=names[at++];}rows.push_back(r);}Program plan(n,rows);auto certificate=plan.certificate();if(certificate.kind!=ProofKind::total_flow&&certificate.kind!=ProofKind::core_bounded)continue;const auto wire=plan.export_state();Program loaded(n,rows);loaded.import_state(wire);require(loaded.export_state()==wire,"early loaded proof altered wire");
        for(unsigned sample=0;sample<4;++sample){
            Vector x(n);for(auto&v:x)mpz_set_ui(v.v,static_cast<unsigned long>(rng()%4));
            const auto expected=literal_global(rows,x,certificate.kind);
            for(std::size_t stop=0;stop<n;++stop){
                const auto date=expected[stop];
                for(auto*p:{&plan,&loaded}){
                    const auto result=p->first_zero_global(x,stop);
                    require(static_cast<bool>(result),"loaded global proof disappeared");
                    require((result->status==Status::found)==static_cast<bool>(date),"loaded global proof differs from literal quotient");
                    if(date)require(mpz_cmp_ui(result->steps.v,*date)==0,"loaded global FOUND date differs");
                }
                ++queries;
            }
        }
        ++words;
    }std::cout<<"Global LOAD property PASS "<<words<<" Words / "<<queries<<" queries\n";
}
static pid_row instruction(std::initializer_list<unsigned long> sources,std::initializer_list<unsigned long> guards,std::initializer_list<unsigned long> targets){pid_row r{};unsigned role=0;for(const auto&part:{sources,guards,targets}){r.size[role]=static_cast<unsigned>(part.size());std::copy(part.begin(),part.end(),r.variable[role]);++role;}return r;}
static void packed_flags_test(){
    Z fuel;mpz_setbit(fuel.v,4096);Z horizon(17);
    for(bool positive:{false,true}){
        auto rows=positive?std::vector<pid_row>{instruction({0,1},{},{2}),instruction({2},{},{1})}:std::vector<pid_row>{instruction({0,1},{},{}),instruction({2},{3},{4})};
        Program plan(5,rows);Certificate proof;proof.kind=ProofKind::total_flow;proof.weights.resize(5);mpz_set_ui(proof.weights[0].v,1);require(plan.set_certificate(proof),"test certificate invalid");
        Vector x(5);x[0]=fuel;mpz_set_ui(x[1].v,1);
        for(unsigned i=0;i<100;++i){const auto answer=plan.first_zero_global(x,positive?1:0);require(answer&&answer->status==Status::never,"packed lower global status");}
        
        auto wire=plan.export_state();Program loaded(5,rows);loaded.import_state(wire);
        require(loaded.export_state()==wire,"lower flags changed wire");
        for(unsigned i=0;i<10;++i)loaded.first_zero_global(x,positive?1:0);
        for(unsigned sample=0;sample<30;++sample){Vector values(5);for(unsigned j=0;j<5;++j)mpz_set_ui(values[j].v,(sample*7+j*3)%13);unsigned long date=0;auto expected=oracle(rows,values,17,5,date);auto actual=loaded.evaluate(values,horizon.v);require(same(actual.values,expected),"packed flags changed finite full evaluation");for(std::size_t stop=0;stop<5;++stop){date=0;expected=oracle(rows,values,17,stop,date);const auto zero=loaded.first_zero(values,horizon.v,stop);require((zero.status==Status::found)==!nonzero(expected[stop]),"packed flags changed bounded zero");if(zero.status==Status::found)require(mpz_cmp_ui(zero.steps.v,date)==0,"packed flags changed bounded date");}}
    }
    auto rows=std::vector<pid_row>{instruction({0,1},{},{2}),instruction({2},{},{0,1}),instruction({3},{},{4})};Program core(5,rows);Certificate proof;proof.kind=ProofKind::core_bounded;proof.weights={Z(1),Z(1),Z(2),Z(1),Z()};require(core.set_certificate(proof),"CORE lower test certificate invalid");Vector input={fuel,Z(1),Z(),Z(1),Z()};auto result=core.first_zero_global(input,0);require(result&&result->status==Status::never&&mpz_cmp_ui(result->steps.v,1)==0,"CORE lower first-pass date");Program coreloaded(5,rows);coreloaded.import_state(core.export_state());auto check=coreloaded.first_zero_global(input,0);require(check&&check->status==Status::never&&mpz_cmp_ui(check->steps.v,1)==0,"loaded CORE early metadata");require(coreloaded.statistics().literal_passes==0&&coreloaded.statistics().row_visits==0,"loaded CORE repeated a literal probe");Vector compact_input={Z(1),Z(2),Z(),Z(1),Z()};check=coreloaded.first_zero_global(compact_input,0);require(check&&check->status==Status::never&&mpz_cmp_ui(check->steps.v,1)==0&&coreloaded.statistics().literal_passes==0,"small input ignored cached universal reader");
    for(unsigned sample=0;sample<30;++sample){Vector values(5);for(unsigned j=0;j<5;++j)mpz_set_ui(values[j].v,(sample*7+j*3)%13);unsigned long date=0;auto expected=oracle(rows,values,17,5,date);auto actual=core.evaluate(values,horizon.v);require(same(actual.values,expected),"packed CORE flags changed finite evaluation");}
}
static void affine_geometric_output_and_date_budget(){
    const Z factor(17),divisor(256),count(16),unit(1);
    Z power;
    mpz_pow_ui(power.v,factor.v,16);
    {
        const d0::numeric_limit::Scope quota(64);
        std::optional<Z> shared;
        const auto result=affine_quotient(Z("-1"),Z(),unit,factor,count,divisor,64,true,shared);
        Z expected;
        mpz_sub_ui(expected.v,power.v,1);
        mpz_divexact_ui(expected.v,expected.v,256);
        require(mpz_sizeinbase(power.v,2)>64&&equal(result,expected),"affine quotient exceeded only scratch quota");
    }
    {
        const d0::numeric_limit::Scope quota(4);
        Z affine(7*256);
        mpz_sub(affine.v,affine.v,power.v);
        std::optional<Z> shared;
        const auto cancelled=affine_quotient(affine,Z(),unit,factor,count,divisor,4,true,shared);
        require(mpz_cmp_ui(cancelled.v,7)==0,"affine quotient lost signed cancellation");
        shared.reset();
        const auto no_growth=affine_quotient(power,affine,Z(),factor,unit,divisor,4,true,shared);
        require(mpz_cmp_ui(no_growth.v,7)==0,"linear quotient lost signed cancellation");
        bool failed=false;
        try{affine_quotient(power,Z(),Z(),factor,count,divisor,4,true,shared);}
        catch(const std::runtime_error&){failed=true;}
        require(failed,"linear quotient bypassed a proved output quota");
    }
    {
        const d0::numeric_limit::Scope quota(64);
        Z affine;
        mpz_pow_ui(affine.v,factor.v,40);
        mpz_sub_ui(affine.v,affine.v,40);
        const Z minus_one("-1"),short_horizon(40),long_horizon(42);
        require(!affine_geometric_event(affine,unit,minus_one,factor,3,&short_horizon),"STOP exceeded its window");
        const auto date=affine_geometric_event(affine,unit,minus_one,factor,3,&long_horizon);
        require(date&&mpz_cmp_ui(date->v,40)==0,"STOP inherited the materialized output quota");
    }
}


static void region_cost_deduplicates_exact_forms(){
    for(auto width:std::array<std::size_t,4>{3,4,8,16}){
        const Vector zero(width);
        auto positive=zero,negative=zero,wide=zero;
        mpz_set_ui(positive[0].v,1);
        mpz_set_si(negative[0].v,-1);
        mpz_setbit(wide[1].v,129);
        Region region;
        region.matrix={zero,positive,negative};
        region.matrix.resize(width,positive);
        region.predicates={{positive,true},{wide,true},{zero,false}};
        // Four different forms. Repeated rows and predicates share their
        // coefficient charge; every predicate retains its own fixed charge.
        const auto expected=256+152*3+4*(64+8*width)+2*33+(32+17);
        require(region_cost(region)==expected,"region cost missed an exact duplicate or sign");
        std::reverse(region.matrix.begin(),region.matrix.end());
        std::reverse(region.predicates.begin(),region.predicates.end());
        require(region_cost(region)==expected,"region charge depended on form order");
    }
}

static void bounded_terminal_warm_scan(){
    const std::vector<pid_row> rows{instruction({0,1},{},{}),instruction({2},{},{0})};
    LinearCooked plan;
    plan.names={0,1,2};plan.local={0,1,2};plan.projected=rows;
    plan.policies=1;plan.root=-2;plan.anchors.emplace_back(0,0);
    LinearCycle cycle;
    cycle.kind=3;cycle.terminal=true;cycle.warm=3;cycle.policies={0};
    // At time 3 all entries below have settled. The terminal certificate
    // uses the zero form for coordinates 0 and 2, and a constant bank for 1.
    plan.forms={SharedForm(Vector{Z(),Z(),Z()}),SharedForm(Vector{Z("-1"),Z(1),Z("-1")})};
    plan.readers={{0,0,no_form},{1,0,no_form}};
    cycle.stops={0,1,0};cycle.factors={Z(1)};
    plan.cycles.push_back(std::move(cycle));
    const Vector positive{Z(1),Z(8),Z(1)};
    for(unsigned long horizon=0;horizon<=4;++horizon)for(std::size_t stop=0;stop<3;++stop){
        const Z t(horizon);
        Statistics stats;
        auto result=linear_run(plan,rows,positive,t.v,stop,false,stats);
        unsigned long literal_steps=0;
        auto expected=oracle(rows,positive,horizon,stop,literal_steps);
        const bool found=!nonzero(expected[stop]);
        require(result.terminated==found,"terminal warm scan produced false STOP");
        require(stats.literal_passes<=horizon,"terminal warm scan executed past T");
        require(stats.row_visits==stats.literal_passes*rows.size(),"terminal warm scan row visits");
        if(found)require(mpz_cmp_ui(result.steps.v,literal_steps)==0,"terminal warm scan STOP date");
        else if(horizon<3)require(result.status==Status::up_to&&mpz_cmp_ui(result.steps.v,horizon)==0,
                                  "truncated warm scan must report UP_TO");
        else require(result.status==Status::never,"completed terminal witness must report NEVER");
    }
    Statistics stats;
    const Z t(0);
    const auto initial=linear_run(plan,rows,Vector{Z(),Z(8),Z(1)},t.v,0,false,stats);
    require(initial.terminated&&!nonzero(initial.steps)&&!stats.literal_passes,"initial zero must read no rows");
}

static void independent_negative_clock_budget(){
    const std::vector<pid_row> bad{instruction({0},{},{1,2}),
        instruction({1},{},{0}),instruction({2},{},{1})};
    auto same_word=bad;same_word.push_back(instruction({2},{},{1}));
    const std::vector<pid_row> good{instruction({0},{},{1}),instruction({1},{},{0}),
        instruction({2},{},{0}),instruction({0},{},{2})};
    Limits limits;limits.dynamic=false;limits.probe_after=1;
    auto ledger=std::make_shared<Ledger>(65536,16384);
    const Vector x{Z(4),Z(7),Z(2)};
    const Z horizon(33);
    for(const auto& rows:{bad,same_word}){
        Program plan(3,rows,limits,ledger);
        unsigned long steps=0;
        const auto expected=oracle(rows,x,33,3,steps);
        const auto result=plan.evaluate(x,horizon.v);
        require(same(result.values,expected),"clock rejection changed state");
        const auto stats=plan.statistics();
        require(stats.clock_failures==1,"fixture did not exercise negative clock");
        require(ledger->local_proof_count()==0,"runtime clock rejection entered durable proof cache");
        require(ledger->rejected_clock_bytes()&&ledger->rejected_clock_bytes()<=1024,"bad negative cache charge");
        if(rows.size()==bad.size())require(stats.clock_checks==1,"first negative proof not tested");
        else require(!stats.clock_checks&&stats.clock_rejection_hits==1,"shared negative proof recomputed");
    }
    Program admitted(3,good,limits,ledger);
    unsigned long steps=0;
    const auto expected=oracle(good,x,33,3,steps);
    require(same(admitted.evaluate(x,horizon.v).values,expected)&&ledger->local_proof_count(),
            "positive clock admission failed after negative proofs");
    RejectedClocks bounded;
    constexpr std::size_t collision_hash=7;
    const std::string reader_key(100,'r');
    const auto reader=[&]() -> const std::string& {return reader_key;};
    const auto contains=[&](const std::string& matrix,std::size_t bits){
        return bounded.contains(collision_hash,[&]() -> const std::string& {return matrix;},reader,bits);
    };
    for(std::size_t i=0;i<200;++i){
        bounded.remember(collision_hash,std::to_string(i),reader_key,2048,16384);
        require(bounded.bytes()<=1024,"negative clock cache exceeded its quota");
    }
    require(!contains("0",2048),"negative clock cache did not evict");
    require(contains("199",2048),"negative clock cache missed newest record");
    require(!contains("200",2048),"clock rejection trusted a colliding matrix hash");
    require(!bounded.contains(collision_hash,[]{return "199";},[]{return "other";},2048),
            "clock rejection trusted a colliding reader hash");
    require(!contains("199",128),"clock rejection ignored bit profile");
}

static void exact_prefix_pass_accounting(){
    const std::vector<pid_row> rows{instruction({0,1},{},{2}),instruction({2},{},{0})};
    const Z horizon(300);
    Limits limits;limits.dynamic=false;limits.probe_after=1;
    for(const auto bank:{301ul,290ul})for(const bool dates:{false,true}){
        Program plan(3,rows,limits);
        const Vector input{Z(1),Z(bank),Z()};
        unsigned long steps=0;
        const auto expected=oracle(rows,input,300,1,steps);
        const bool should_stop=!nonzero(expected[1]);
        if(dates){
            const auto result=plan.first_zero(input,horizon.v,1);
            require((result.status==Status::found)==should_stop&&mpz_cmp_ui(result.steps.v,steps)==0,
                    "resumed date does not match literal boundary");
        }else{
            const auto result=plan.evaluate(input,horizon.v,1);
            require(result.terminated==should_stop&&mpz_cmp_ui(result.steps.v,steps)==0&&same(result.values,expected),
                    "resumed state does not match literal boundary");
        }
        const auto stats=plan.statistics();
        Z counted(stats.jumped_passes);
        mpz_add_ui(counted.v,counted.v,static_cast<unsigned long>(stats.literal_passes+stats.bounded_passes));
        require(mpz_cmp_ui(counted.v,steps)==0,"same exact pass credited twice");
        require(!stats.probe_literal_passes&&!stats.probe_bounded_passes&&!nonzero(stats.probe_jumped_passes),
                "exact first pass must be resumed, not discarded");
    }
}

int main(){try{region_cost_deduplicates_exact_forms();affine_geometric_output_and_date_budget();bounded_terminal_warm_scan();independent_negative_clock_budget();exact_prefix_pass_accounting();packed_flags_test();loaded_global_properties();std::mt19937_64 random(2026102229);std::size_t checked=0,proved=0,programs=0;Z huge;mpz_setbit(huge.v,4096);
    for(unsigned trial=0;trial<12000;++trial){std::size_t n=trial%9==0?63+random()%2:1+random()%16,m=random()%13;std::vector<pid_row> rows;
        for(std::size_t pc=0;pc<m;++pc){std::vector<std::size_t> vars(n);for(std::size_t j=0;j<n;++j)vars[j]=j;std::shuffle(vars.begin(),vars.end(),random);pid_row r{};const auto ns=1+random()%std::min<std::size_t>(n,2);const auto ng=random()%3==0?random()%(std::min<std::size_t>(2,n-ns)+1):0;const auto nt=random()%(std::min<std::size_t>(2,n-ns-ng)+1);std::size_t at=0;
            for(unsigned role=0;role<3;++role){r.size[role]=static_cast<unsigned>(role==0?ns:role==1?ng:nt);for(unsigned j=0;j<r.size[role];++j)r.variable[role][j]=static_cast<unsigned long>(vars[at++]);}rows.push_back(r);}
        const auto packed=lower_monotone_bits(n,rows);std::vector<bool> properties(n);for(std::size_t v=0;v<n;++v){properties[v]=lower_monotone(n,rows,v,2048)||bool((packed>>v)&1);require(bool((packed>>v)&1)==lower_monotone_bit(n,rows,v),"single packed reader differs");require(bool((packed>>v)&1)==scalar_clipped(n,rows,v),"bit-parallel clipped reader differs");proved+=properties[v];}
        for(unsigned input=0;input<8;++input){Vector values(n);for(auto&v:values){const auto amount=static_cast<unsigned long>(random()%7);if(input==7&&amount>2){v=huge;mpz_add_ui(v.v,v.v,amount);}else mpz_set_ui(v.v,amount);}
            unsigned long steps=0;auto output=oracle(rows,values,1,n,steps);for(std::size_t v=0;v<n;++v)if(properties[v]){require(mpz_cmp(output[v].v,values[v].v)>=0,"proved lower reader decreased");++checked;}}
        ++programs;
    }
    std::cout<<"PASS "<<programs<<" Words, "<<proved<<" universal readers, "<<checked<<" literal comparisons\n";return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
