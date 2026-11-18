#include "d0.hpp"

#include <chrono>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string>
#include <utility>

namespace {

using Clock = std::chrono::steady_clock;
using d0::Vector;
using d0::Z;

struct Query {
    Z pid, horizon;
    pid_limits limits{};
    Vector input, state, stopped;
    std::size_t stop;
    Z first;
    bool found;
};

Vector read_vector(std::size_t width){
    Vector result;
    result.reserve(width);
    for(std::size_t i=0;i<width;++i){
        std::string token;
        if(!(std::cin>>token))throw std::runtime_error("missing vector element");
        result.emplace_back(token);
    }
    return result;
}

Query read_query(){
    Query query;
    std::string pid, horizon, first;
    std::size_t width;
    if(!(std::cin>>pid>>horizon>>width>>query.stop>>first))
        throw std::runtime_error("missing query header");
    for(unsigned i=0;i<4;++i){
        std::string bound;
        if(!(std::cin>>bound))throw std::runtime_error("missing limit");
        if(bound=="-")continue;
        query.limits.mask|=1u<<i;
        query.limits.value[i]=std::stoul(bound);
    }
    query.pid=Z(pid);
    query.horizon=Z(horizon);
    query.found=first!="-";
    query.first=query.found?Z(first):query.horizon;
    query.input=read_vector(width);
    query.state=read_vector(width);
    query.stopped=read_vector(width);
    return query;
}

void check_state(const Vector& actual,const Vector& oracle){
    if(actual.size()!=oracle.size())throw std::runtime_error("wrong width");
    for(std::size_t i=0;i<actual.size();++i)
        if(mpz_cmp(actual[i].v,oracle[i].v))throw std::runtime_error("wrong state");
}

int check(const Vector& actual,const Query& query){
    check_state(actual,query.state);
    return 0;
}

int check(const d0::ExactEvaluation& actual,const Query& query){
    check_state(actual.values,query.stopped);
    if(actual.terminated!=query.found||mpz_cmp(actual.steps.v,query.first.v)||
       (query.found&&(!actual.has_first_zero||mpz_cmp(actual.first_zero.v,query.first.v)))||
       (!query.found&&actual.has_first_zero&&mpz_cmp(actual.first_zero.v,query.horizon.v)<=0))
        throw std::runtime_error("wrong state with STOP");
    return actual.has_first_zero?1:0;
}

int check(const d0::BoundedZero& actual,const Query& query){
    if(actual.status==d0::BoundedStatus::found){
        if(!query.found||mpz_cmp(actual.steps.v,query.first.v))
            throw std::runtime_error("wrong bounded date");
        return 1;
    }
    if(query.found||(actual.status==d0::BoundedStatus::up_to&&mpz_cmp(actual.steps.v,query.horizon.v)))
        throw std::runtime_error("missed bounded date");
    return actual.status==d0::BoundedStatus::never?2:0;
}

template<class Function>
auto timed(Function operation){
    const auto start=Clock::now();
    auto answer=operation();
    const auto end=Clock::now();
    return std::make_pair(std::move(answer),
        static_cast<std::int64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(end-start).count()));
}

std::pair<int,std::int64_t> adaptive_query(char mode,d0::Engine& engine,
                                            std::size_t id,const Query& query){
    const auto measure_query=[&](auto run){
        const auto [answer,ns]=timed(run);
        return std::make_pair(check(answer,query),ns);
    };
    if(mode=='s')return measure_query([&]{return engine.apply_analyzed(id,query.input,query.horizon.v);});
    if(mode=='c')return measure_query([&]{return engine.evaluate_analyzed(id,query.input,query.horizon.v,query.stop);});
    if(mode=='d')return measure_query([&]{return engine.first_zero_known_until(id,query.input,query.horizon.v,query.stop);});
    throw std::runtime_error("unknown adaptive query mode");
}

void adaptive_sequence(std::size_t count){
    char phase,mode;
    std::string path;
    if(!count||!(std::cin>>phase>>std::quoted(path)>>mode)||(phase!='w'&&phase!='r'))
        throw std::runtime_error("invalid adaptive sequence header");
    auto first=read_query();
    d0::Engine engine;
    const auto [analysis,startup]=timed([&]{
        if(phase=='r'&&engine.load_selected(path,{{first.pid,first.limits}},true)!=1)
            throw std::runtime_error("missing saved adaptive root");
        return engine.analyze(first.pid.v,&first.limits);
    });
    std::vector<std::pair<int,std::int64_t>> samples;
    samples.reserve(count);
    const auto record=[&](const Query& query){
        if(query.input.size()!=analysis.width||mpz_cmp(query.pid.v,first.pid.v)||
           query.limits.mask!=first.limits.mask)
            throw std::runtime_error("adaptive sequence changed root");
        for(unsigned j=0;j<4;++j)
            if((first.limits.mask&(1u<<j))&&query.limits.value[j]!=first.limits.value[j])
                throw std::runtime_error("adaptive sequence changed limits");
        samples.push_back(adaptive_query(mode,engine,analysis.id,query));
    };
    record(first);
    for(std::size_t i=1;i<count;++i){
        if(!(std::cin>>mode))throw std::runtime_error("missing adaptive query mode");
        record(read_query());
    }
    const auto save=phase=='w'?timed([&]{engine.save(path);return 0;}).second:0;
    std::cout<<startup<<' '<<save;
    for(const auto& [status,ns]:samples)std::cout<<' '<<status<<' '<<ns;
    std::cout<<'\n';
}

template<class Function>
void measure(d0::Engine& engine,const Query& query,std::size_t repeats,bool memory,
             std::int64_t cook,Function run){
    if(memory){
        const auto before=engine.retained_bytes();
        const auto status=check(run(),query);
        const auto after_first=engine.retained_bytes();
        for(std::size_t i=0;i<repeats;++i)check(run(),query);
        std::cout<<0<<' '<<0<<' '<<0<<' '<<status<<' '<<before<<' '<<after_first<<' '
                 <<engine.retained_bytes()<<'\n';
        return;
    }
    std::int64_t first_ns;
    int status;
    {
        const auto first=timed(run);
        first_ns=first.second;
        status=check(first.first,query);
    }
    std::int64_t hot=0;
    for(std::size_t i=0;i<repeats;++i){
        const auto sample=timed(run);
        hot+=sample.second;
        check(sample.first,query);
    }
    std::cout<<cook<<' '<<first_ns<<' '<<hot<<' '<<status<<" 0 0 0\n";
}

} // namespace

int main()try{
    std::ios::sync_with_stdio(false);
    char mode;
    unsigned memory;
    std::size_t repeats;
    while(std::cin>>mode>>memory>>repeats){
        if(mode=='a'){adaptive_sequence(repeats);continue;}
        const auto query=read_query();
        d0::Engine engine;
        const auto build=[&]{return engine.analyze(query.pid.v,&query.limits);};
        const auto [analysis,cook]=memory?std::make_pair(build(),std::int64_t{0}):timed(build);
        if(analysis.width!=query.input.size())throw std::runtime_error("wrong cooked width");
        const auto id=analysis.id;
        if(mode=='s')measure(engine,query,repeats,memory!=0,cook,[&]{
            return engine.apply_analyzed(id,query.input,query.horizon.v);
        });
        else if(mode=='c')measure(engine,query,repeats,memory!=0,cook,[&]{
            return engine.evaluate_analyzed(id,query.input,query.horizon.v,query.stop);
        });
        else if(mode=='d')measure(engine,query,repeats,memory!=0,cook,[&]{
            return engine.first_zero_known_until(id,query.input,query.horizon.v,query.stop);
        });
        else throw std::runtime_error("unknown query mode");
    }
    return std::cin.eof()?0:1;
}catch(const std::exception& error){
    std::cerr<<error.what()<<'\n';
    return 2;
}
