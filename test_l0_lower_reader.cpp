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
static std::optional<unsigned long> literal_global(const std::vector<pid_row>&rows,Vector x,std::size_t stop,ProofKind kind){
    std::vector<unsigned char> consumed(x.size(),0);for(const auto&r:rows)for(unsigned j=0;j<r.size[0];++j)consumed[r.variable[0][j]]=1;std::set<std::string> seen;unsigned long events=0;
    for(unsigned long date=0;date<10000;++date){if(!nonzero(x[stop]))return date;std::string key;if(kind==ProofKind::total_flow)key=std::to_string(events)+":";for(std::size_t j=0;j<x.size();++j){if(kind==ProofKind::core_bounded&&consumed[j])key+=x[j].str()+",";key+=nonzero(x[j])?'1':'0';}if(!seen.insert(key).second)return std::nullopt;
        for(const auto&r:rows){bool enabled=true;for(unsigned j=0;j<r.size[1];++j)enabled=enabled&&nonzero(x[r.variable[1][j]]);if(!enabled)continue;Z q=x[r.variable[0][0]];if(r.size[0]==2&&mpz_cmp(q.v,x[r.variable[0][1]].v)>0)q=x[r.variable[0][1]];if(r.size[0]==2&&nonzero(q))++events;for(unsigned j=0;j<r.size[0];++j)mpz_sub(x[r.variable[0][j]].v,x[r.variable[0][j]].v,q.v);for(unsigned j=0;j<r.size[2];++j)mpz_add(x[r.variable[2][j]].v,x[r.variable[2][j]].v,q.v);}
    }throw std::logic_error("independent global oracle exhausted");
}
static void loaded_global_properties(){std::mt19937_64 rng(2026102231);std::size_t words=0,queries=0;
    for(unsigned trial=0;trial<3000;++trial){const std::size_t n=1+rng()%6,m=rng()%9;std::vector<pid_row>rows;for(std::size_t pc=0;pc<m;++pc){std::vector<unsigned long>names(n);for(std::size_t j=0;j<n;++j)names[j]=static_cast<unsigned long>(j);std::shuffle(names.begin(),names.end(),rng);pid_row r{};const auto ns=1+rng()%std::min<std::size_t>(n,2),ng=rng()%(std::min<std::size_t>(2,n-ns)+1),nt=rng()%(std::min<std::size_t>(2,n-ns-ng)+1);std::size_t at=0;for(unsigned role=0;role<3;++role){r.size[role]=static_cast<unsigned>(role==0?ns:role==1?ng:nt);for(unsigned j=0;j<r.size[role];++j)r.variable[role][j]=names[at++];}rows.push_back(r);}Program plan(n,rows);auto certificate=plan.certificate();if(certificate.kind!=ProofKind::total_flow&&certificate.kind!=ProofKind::core_bounded)continue;const auto wire=plan.export_state();Program loaded(n,rows);loaded.import_state(wire);require(loaded.export_state()==wire,"early loaded proof altered wire");
        for(unsigned sample=0;sample<4;++sample){Vector x(n);for(auto&v:x)mpz_set_ui(v.v,static_cast<unsigned long>(rng()%4));for(std::size_t stop=0;stop<n;++stop){const auto expected=literal_global(rows,x,stop,certificate.kind);for(auto*p:{&plan,&loaded}){const auto result=p->first_zero_global(x,stop);require(static_cast<bool>(result),"loaded global proof disappeared");require((result->status==Status::found)==static_cast<bool>(expected),"loaded global proof differs from literal quotient");if(expected)require(mpz_cmp_ui(result->steps.v,*expected)==0,"loaded global FOUND date differs");}++queries;}}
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
int main(){try{packed_flags_test();loaded_global_properties();std::mt19937_64 random(2026102229);std::size_t checked=0,proved=0,programs=0;Z huge;mpz_setbit(huge.v,4096);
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
