#include "d0.hpp"
#include "console.hpp"
#include "console_terminal.hpp"
#include "instruction_limit.hpp"
#include "worker_process.hpp"
#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <random>
#include <sstream>
#include <stdexcept>
#include <streambuf>
#include <string>
#include <string_view>
#include <utility>
#include <unordered_map>
#ifndef _WIN32
#include <sys/stat.h>
#endif

using d0::Z;

struct RequestBudget {
    static constexpr std::size_t max_line = 4u << 20;
    // The compiler wire adds a one-byte tag outside this payload limit.
    static constexpr std::size_t max_tagged_request = max_line + 1;
    static constexpr std::size_t max_cells = 1u << 20;
    static constexpr std::size_t max_repetitions = 1u << 20;
    std::size_t instructions = d0::instruction_limit::default_max_instructions;
    std::uint64_t bits = d0::numeric_limit::console_bits;
    std::size_t response_bytes = 4u << 20;
    bool enabled = true;
    bool supervised = true;
};

template<class Integer=std::size_t> static Integer index(std::string_view s) {
    if (!s.empty() && s.front() == '+') s.remove_prefix(1);
    if (s.empty() || s.front() == '-')
        throw std::invalid_argument("expected nonnegative index");
    Integer value = 0;
    const auto result = std::from_chars(s.data(), s.data() + s.size(), value);
    if (result.ec == std::errc::result_out_of_range)
        throw std::out_of_range("index too large");
    if (result.ec != std::errc{} || result.ptr != s.data() + s.size())
        throw std::invalid_argument("expected nonnegative index");
    return value;
}
class TextRequest {
    static constexpr auto whitespace=" \t\n\r\v\f";
    std::string_view remaining;
public:
    explicit TextRequest(std::string_view source):remaining(source){}

    std::string_view tail(){
        const auto first=remaining.find_first_not_of(whitespace);
        if(first==remaining.npos)remaining={};
        else remaining.remove_prefix(first);
        return remaining;
    }

    bool next(std::string_view& word){
        if(tail().empty())return false;
        const auto count=std::min(remaining.find_first_of(whitespace),remaining.size());
        word=remaining.substr(0,count);
        remaining.remove_prefix(count);
        return true;
    }
};

static std::string_view token(TextRequest& in){
    std::string_view word;
    if(!in.next(word))throw std::invalid_argument("missing argument");
    return word;
}
static Z input_integer(std::string_view text,std::uint64_t bits) {
    if (bits) {
        const auto start=text.find_first_not_of('0',text.front()=='-'?1:0);
        // A decimal integer with d significant digits has at least 3(d-1)+1 bits.
        if (start!=std::string::npos && text.size()-start-1>(bits-1)/3)
            throw std::length_error("input integer bit limit exceeded");
    }
    Z value{std::string(text)};
    if (bits && mpz_sizeinbase(value.v,2) > bits)
        throw std::length_error("input integer bit limit exceeded");
    return value;
}
static std::uint64_t metadata_bits(bool bounded) {
    // Preserve compact metadata even when the state quota is small. An explicit
    // larger bit budget may extend it, within the independent request byte cap.
    return bounded ? std::max(d0::numeric_limit::console_bits, d0::numeric_limit::bits) : 0;
}
static Z number(TextRequest& in,bool bounded){return input_integer(token(in),metadata_bits(bounded));}
static std::size_t size(TextRequest& in){return index(token(in));}
static void end(TextRequest& in){if(!in.tail().empty())throw std::invalid_argument("extra argument");}
static std::string json_integer(const Z& value) {
    d0::numeric_limit::check_integer(value.v);
    return value.str();
}
static void vector_json(std::ostream& response,const d0::Vector& v,bool quantities=true,std::size_t count=std::numeric_limits<std::size_t>::max()){
    count=std::min(count,v.size());
    response<<'[';
    for(std::size_t i=0;i<count;++i){
        if(i)response<<',';
        response<<(quantities?json_integer(v[i]):v[i].str());
    }
    response<<']';
}
static void indices_json(std::ostream& response,const std::vector<std::size_t>& v){response<<'[';for(std::size_t i=0;i<v.size();++i){if(i)response<<',';response<<v[i];}response<<']';}
class PublishedIds {
    using Id = d0::RecoveryId;
    using Kind = d0::RecoveryKind;
    struct Domain {
        std::size_t expired=0;
        std::vector<std::size_t> local;
        std::unordered_map<std::size_t,std::size_t> published;
    };
    std::array<Domain,5> domains;
    std::vector<Id> additions;
public:
    std::size_t lookup(Kind kind,std::size_t id)const{
        const auto& domain=domains[static_cast<std::size_t>(kind)];
        if(id<domain.expired)throw std::out_of_range("identifier expired when the GMP worker restarted");
        id-=domain.expired;
        const auto& local=domain.local;
        if(id>=local.size()){
            if(kind==Kind::word)throw std::out_of_range("unknown word");
            if(kind==Kind::prepared)throw std::out_of_range("unknown handle");
            throw std::out_of_range("unknown analysis");
        }
        return local[id];
    }
    std::size_t publish(Kind kind,std::size_t local){
        auto& domain=domains[static_cast<std::size_t>(kind)];
        const auto found=domain.published.find(local);
        if(found!=domain.published.end())return found->second;
        const auto id=domain.expired+domain.local.size();
        additions.push_back({kind,local});
        domain.local.push_back(local);
        domain.published.emplace(local,id);
        return id;
    }
    const std::vector<Id>& pending()const{return additions;}
    void accept(){additions.clear();}
    void reject(){
        for(auto it=additions.rbegin();it!=additions.rend();++it){
            auto& domain=domains[static_cast<std::size_t>(it->kind)];
            domain.published.erase(it->id);domain.local.pop_back();
        }
        accept();
    }
    void import(const std::vector<Id>& ids){
        for(const auto& id:ids){
            if(id.kind==Kind::guarded_word_prepared)continue;
            const auto count=domains[static_cast<std::size_t>(id.kind)].local.size();
            if(publish(id.kind,id.id)!=count)throw std::runtime_error("aliased recovery identifiers");
        }
        accept();
    }
    void expire(const std::size_t* counts){
        for(std::size_t i=0;i<domains.size();++i)domains[i].expired=counts[i];
    }
    void publish_loaded(const d0::Stats& stats){
        const auto publish_domain=[&](Kind kind,std::size_t count){
            for(std::size_t id=0;id<count;++id)publish(kind,id);
        };
        publish_domain(Kind::analysis,stats.recipes);publish_domain(Kind::word,stats.words);
        publish_domain(Kind::prepared,stats.handles);
        publish_domain(Kind::matrix,stats.matrices);publish_domain(Kind::support,stats.supports);
    }
};
using RecoveryKind=d0::RecoveryKind;
static std::size_t publish(PublishedIds* ids,RecoveryKind kind,std::size_t local){
    return ids?ids->publish(kind,local):local;
}
static void matrix_json(std::ostream& response,const d0::Matrix& m){response<<'[';for(std::size_t i=0;i<m.n;++i){if(i)response<<',';response<<'[';for(std::size_t j=0;j<m.n;++j){if(j)response<<',';response<<json_integer(m.a[i*m.n+j]);}response<<']';}response<<']';}
static void prepared_json(std::ostream& response,const d0::Prepared& p,PublishedIds* ids){
    const auto id=publish(ids,RecoveryKind::prepared,p.id);
    const auto matrix=p.guarded?p.matrix_id:publish(ids,RecoveryKind::matrix,p.matrix_id);
    const auto support=p.guarded?p.support_id:publish(ids,RecoveryKind::support,p.support_id);
    response<<"{\"id\":"<<id<<",\"guarded\":"<<(p.guarded?"true":"false")<<",\"width\":"<<p.width<<",\"active\":";
    indices_json(response,p.active);
    response<<",\"matrix_id\":"<<matrix<<",\"support_id\":"<<support<<",\"matrix\":";
    matrix_json(response,p.matrix);
    response<<",\"support\":";vector_json(response,p.support,false);response<<'}';
}
static void row_json(std::ostream& response,const pid_row& row){response<<'[';for(unsigned role=0;role<3;++role){if(role)response<<',';response<<'[';for(unsigned i=0;i<row.size[role];++i){if(i)response<<',';response<<row.variable[role][i];}response<<']';}response<<']';}
static void analysis_json(std::ostream& response,const d0::Analysis& a,PublishedIds* ids,const d0::ChildAnalysis* child=nullptr){
    response<<"{\"id\":"<<publish(ids,RecoveryKind::analysis,a.id)<<",\"width\":"<<a.width<<",\"complete\":"<<(a.complete?"true":"false")<<",\"available\":"<<(a.available?"true":"false")<<",\"readonly\":";indices_json(response,a.readonly);response<<",\"parts\":[";
    for(std::size_t i=0;i<a.components.size();++i){if(i)response<<',';const auto& p=a.components[i];const auto* family=p.family==d0::Family::pending_call?"call":p.family==d0::Family::pending_delta?"delta":"D0";response<<"{\"word_id\":"<<publish(ids,RecoveryKind::word,p.word_id)<<",\"prepared_id\":";if(p.prepared_id==static_cast<std::size_t>(-1))response<<"null";else response<<publish(ids,RecoveryKind::prepared,p.prepared_id);response<<",\"family\":\""<<family<<"\",\"guarded\":"<<(p.family==d0::Family::guarded?"true":"false")<<",\"supported\":"<<(p.supported?"true":"false")<<",\"nonrenewable\":"<<(p.nonrenewable?"true":"false")<<",\"finitely_replenished\":"<<(p.finitely_replenished?"true":"false")<<",\"deltas\":"<<p.deltas<<",\"calls\":"<<p.calls<<",\"direct_calls\":"<<p.direct_calls<<",\"map\":";indices_json(response,p.map);response<<",\"owned\":";indices_json(response,p.owned);response<<",\"parameters\":";indices_json(response,p.parameters);response<<",\"owned_local\":";indices_json(response,p.owned_local);response<<",\"parameters_local\":";indices_json(response,p.parameters_local);response<<'}';}
    response<<']';if(child){response<<",\"map\":";indices_json(response,child->map);response<<",\"header\":";row_json(response,child->header);}response<<'}';
}
static void projection_json(std::ostream& response,const d0::Projection& out,bool evaluated=false,const Z* first=nullptr,bool terminated=false){response<<"{\"width\":"<<out.width<<",\"steps\":"<<out.steps.str()<<",\"complete\":"<<(out.complete?"true":"false")<<",\"indices\":";indices_json(response,out.indices);response<<",\"values\":";vector_json(response,out.values);if(evaluated){response<<",\"terminated\":"<<(terminated?"true":"false")<<",\"first_zero\":";if(first)response<<first->str();else response<<"null";}response<<'}';}
static d0::Vector read_values(TextRequest& in,std::size_t count,bool bounded) {
    if (bounded && count > RequestBudget::max_cells)
        throw std::length_error("input element limit exceeded");
    const auto bits=d0::numeric_limit::bits;
    d0::Vector values;
    values.reserve(std::min<std::size_t>(count,256));
    for (std::size_t i=0;i<count;++i) values.push_back(input_integer(token(in),bits));
    return values;
}
static d0::Vector values(TextRequest& in,bool bounded){
    return read_values(in,size(in),bounded);
}
static void check_repetitions(std::size_t repetitions,bool bounded) {
    if (!repetitions) throw std::invalid_argument("repetitions must be positive");
    if (bounded && repetitions > RequestBudget::max_repetitions)
        throw std::length_error("repetition limit exceeded");
}

static void error_json(std::ostream& response,const std::string& message,std::string_view kind={}){
    response<<"{\"error\":\"";
    for(char c:message){if(c=='"'||c=='\\')response<<'\\';if(static_cast<unsigned char>(c)<32)response<<' ';else response<<c;}
    response<<'"';
    if(!kind.empty())response<<",\"error_kind\":\""<<kind<<'"';
    response<<'}';
}
static pid_limits limits_from(TextRequest& in,std::string_view bound){
    pid_limits limits{};
    for(unsigned i=0;i<4;++i){
        if(i)bound=token(in);
        if(bound=="-")continue;
        auto n=index(bound);
        if(n>std::numeric_limits<unsigned long>::max())throw std::invalid_argument("limit too large");
        limits.value[i]=static_cast<unsigned long>(n);
        limits.mask|=1u<<i;
    }
    return limits;
}
static void memory_profile_fields(std::ostream& response,const d0::Engine& engine,
                                  std::size_t recovery_sqlite=0){
    const auto memory=engine.memory_profile();
    response<<"\"retained\":"<<memory.retained<<",\"instruction_rows\":"<<memory.instruction_rows
            <<",\"hierarchy_events\":"<<memory.hierarchy_events<<",\"recipes\":"<<memory.recipes
            <<",\"indexes\":"<<memory.indexes<<",\"activities\":"<<memory.activities
            <<",\"recovery_sqlite\":"<<recovery_sqlite;
}

static void run(d0::Engine& engine,std::string_view line,std::ostream& response,bool bounded,
                PublishedIds* ids,std::optional<d0::Engine>* staged_load,bool* service_saved){
    TextRequest in(line);auto op=token(in);
    const auto identifier=[&](RecoveryKind kind){
        const auto number=size(in);
        return ids?ids->lookup(kind,number):number;
    };
    const auto analysis=[&]{return identifier(RecoveryKind::analysis);};
    const auto word_id=[&]{return identifier(RecoveryKind::word);};
    const auto handle=[&]{return identifier(RecoveryKind::prepared);};
    if(op=="cook"||op=="analyze"){
        auto pid=number(in,bounded);pid_limits limits{};std::string_view bound;
        if(in.next(bound))limits=limits_from(in,bound);
        end(in);if(op=="cook")prepared_json(response,engine.cook(pid.v,&limits),ids);else analysis_json(response,engine.analyze(pid.v,&limits),ids);
    }else if(op=="memoryprofile"){
        end(in);
        response<<'{';
        memory_profile_fields(response,engine);
        response<<",\"recovery_journal\":0,\"supervisor_ids\":0}";
    }else if(op=="analysis"){
        auto id=analysis();end(in);analysis_json(response,engine.describe_analysis(id),ids);
    }else if(op=="hierarchyworkers"){
        auto workers=size(in);end(in);response<<"{\"workers\":"<<workers<<'}';
        engine.set_hierarchy_workers(workers);
    }else if(op=="child"){
        auto id=analysis(),part=size(in),call=size(in);end(in);auto child=engine.child(id,part,call);analysis_json(response,child.analysis,ids,&child);
    }else if(op=="preparechildren"){
        const auto id=analysis(),max_links=size(in);end(in);
        const auto prepared=engine.prepare_children(id,max_links);
        response<<"{\"prepared\":"<<prepared<<'}';
    }else if(op=="applyd0"||op=="applyl0"||op=="applyknown"){
        auto id=analysis();auto t=number(in,bounded);auto v=values(in,bounded);end(in);if(op=="applyl0"){auto out=engine.apply_analyzed(id,v,t.v);response<<"{\"values\":";vector_json(response,out);response<<'}';}else projection_json(response,op=="applyd0"?engine.apply_d0(id,v,t.v):engine.apply_known(id,v,t.v));
    }else if(op=="deltaprofile"){
        auto word=word_id();end(in);auto projection=engine.finite_delta_projection(word);response<<"{\"eligible\":"<<(!projection.empty()?"true":"false")<<",\"finite\":";indices_json(response,engine.finite_delta_rows(word));response<<",\"projection\":";indices_json(response,projection);response<<'}';
    }else if(op=="benchanalyze"){
        auto pid=number(in,bounded);auto repetitions=size(in);end(in);check_repetitions(repetitions,bounded);pid_limits limits={{0,0,0,0},1u<<PID_DEPTH};std::chrono::nanoseconds elapsed(0);std::size_t width=0;for(std::size_t i=0;i<repetitions;++i){d0::Engine fresh;const auto start=std::chrono::steady_clock::now();auto result=fresh.analyze(pid.v,&limits);const auto finish=std::chrono::steady_clock::now();elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start);width=result.width;}response<<"{\"width\":"<<width<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed.count()<<",\"ns_per_analyze\":"<<std::setprecision(17)<<static_cast<double>(elapsed.count())/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchfirstl0"){
        auto pid=number(in,bounded);auto t=number(in,bounded);auto stop=size(in),repetitions=size(in);auto v=values(in,bounded);end(in);check_repetitions(repetitions,bounded);pid_limits limits={{0,0,0,0},1u<<PID_DEPTH};std::chrono::nanoseconds apply_elapsed(0),zero_elapsed(0);d0::Vector result;Z step;bool found=false;
        for(std::size_t i=0;i<repetitions;++i){
            {d0::Engine fresh;const auto a=fresh.analyze(pid.v,&limits);const auto start=std::chrono::steady_clock::now();result=fresh.apply_analyzed(a.id,v,t.v);const auto finish=std::chrono::steady_clock::now();apply_elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start);}
            {d0::Engine fresh;const auto a=fresh.analyze(pid.v,&limits);const auto start=std::chrono::steady_clock::now();found=fresh.first_zero_known(a.id,v,stop,step);const auto finish=std::chrono::steady_clock::now();zero_elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start);}
        }
        response<<"{\"values\":";vector_json(response,result);response<<",\"step\":";if(found)response<<step.str();else response<<"null";response<<",\"repetitions\":"<<repetitions<<",\"ns_per_first_apply\":"<<std::setprecision(17)<<static_cast<double>(apply_elapsed.count())/static_cast<double>(repetitions)<<",\"ns_per_first_zero\":"<<static_cast<double>(zero_elapsed.count())/static_cast<double>(repetitions)<<'}';
    }else if(op=="supplyfinite"){
        auto word=word_id(),variable=size(in);end(in);response<<"{\"finite\":"<<(engine.supply_finite(word,variable)?"true":"false")<<'}';
    }else if(op=="activitysupply"){
        auto word=word_id();auto mask=number(in,bounded);auto variable=size(in);end(in);auto out=engine.activity_supply(word,mask.v,variable);response<<"{\"infinite\":"<<(out.infinite?"true":"false")<<",\"supply\":["<<out.pass.str()<<',';if(out.pc==static_cast<std::size_t>(-1))response<<-1;else response<<out.pc;response<<"]}";
    }else if(op=="activitycycle"){
        auto word=word_id();auto mask=number(in,bounded);end(in);auto out=engine.activity_cycle(word,mask.v);response<<"{\"activity\":"<<out.str()<<'}';
    }else if(op=="activityfinite"){
        auto word=word_id();end(in);response<<"{\"finite\":";indices_json(response,engine.finite_activity_rows(word));response<<'}';
    }else if(op=="lastsupply"){
        auto word=word_id();auto mask=number(in,bounded);auto variable=size(in);end(in);Z pass;std::size_t pc=0;auto found=engine.last_supply(word,mask.v,variable,pass,pc);response<<"{\"supply\":["<<pass.str()<<',';if(found)response<<pc;else response<<-1;response<<"]}";
    }else if(op=="firstevent"||op=="finiteevent"){
        auto word=word_id();auto mask=number(in,bounded);Z horizon,delay;std::string_view limit;bool has_horizon=in.next(limit);if(has_horizon)horizon=input_integer(limit,metadata_bits(bounded));end(in);std::size_t pc=0;auto found=op=="firstevent"?engine.first_event(word,mask.v,delay,pc,has_horizon?horizon.v:nullptr):engine.finite_event(word,mask.v,delay,pc,has_horizon?horizon.v:nullptr);response<<"{\"event\":";if(found)response<<'['<<delay.str()<<','<<pc<<']';else response<<"null";response<<'}';
    }else if(op=="firstzerountil"){
        auto id=analysis();auto horizon=number(in,bounded);auto variable=size(in);auto v=values(in,bounded);end(in);
        auto result=engine.first_zero_known_until(id,v,horizon.v,variable);
        const char* status=result.status==d0::BoundedStatus::found?"FOUND":
                           result.status==d0::BoundedStatus::never?"NEVER":"UP_TO";
        response<<"{\"status\":\""<<status<<"\",\"steps\":"<<result.steps.str()<<'}';
    }else if(op=="firstzeroglobal"){
        auto id=analysis(),variable=size(in);auto v=values(in,bounded);end(in);auto result=engine.first_zero_global(id,v,variable);
        if(!result)response<<"{\"status\":\"UNAVAILABLE\"}";
        else response<<"{\"status\":\""<<(result->status==d0::BoundedStatus::found?"FOUND":"NEVER")<<"\",\"steps\":"<<result->steps.str()<<'}';
    }else if(op=="firstzeroknown"){
        auto id=analysis(),variable=size(in);auto v=values(in,bounded);end(in);Z step;auto found=engine.first_zero_known(id,v,variable,step);response<<"{\"step\":";if(found)response<<step.str();else response<<"null";response<<'}';
    }else if(op=="firstzerol0"){
        auto id=analysis();auto mask=number(in,bounded);auto variable=size(in);end(in);std::size_t step=0;auto exists=engine.first_zero_analyzed(id,mask.v,variable,step);response<<"{\"step\":";if(exists)response<<step;else response<<"null";response<<'}';
    }else if(op=="maskl0"){
        auto id=analysis();auto mask=number(in,bounded);auto t=number(in,bounded);end(in);auto out=engine.mask_after_analyzed(id,mask.v,t.v);response<<"{\"mask\":"<<out.str()<<'}';
    }else if(op=="evaluatel0"){
        auto id=analysis();auto t=number(in,bounded);auto stop=size(in);auto v=values(in,bounded);end(in);auto out=engine.evaluate_analyzed(id,v,t.v,stop);response<<"{\"values\":";vector_json(response,out.values);response<<",\"steps\":"<<out.steps.str()<<",\"terminated\":"<<(out.terminated?"true":"false")<<",\"first_zero\":";if(out.has_first_zero)response<<out.first_zero.str();else response<<"null";response<<'}';
    }else if(op=="evaluateknown"){
        auto id=analysis();auto t=number(in,bounded);auto stop=size(in);auto v=values(in,bounded);end(in);auto out=engine.evaluate_known(id,v,t.v,stop);projection_json(response,out.projection,true,out.has_first_zero?&out.first_zero:nullptr,out.terminated);
    }else if(op=="matrix"){
        d0::Matrix m;m.n=size(in);if(m.n && m.n>std::numeric_limits<std::size_t>::max()/m.n)throw std::length_error("matrix dimension overflow");m.a=read_values(in,m.n*m.n,bounded);end(in);prepared_json(response,engine.from_matrix(m),ids);
    }else if(op=="apply"){
        auto id=handle();auto t=number(in,bounded);auto v=values(in,bounded);end(in);auto out=engine.apply(id,v,t.v);response<<"{\"values\":";vector_json(response,out);response<<'}';
    }else if(op=="benchl0"||op=="benchd0"||op=="benchknown"){
        auto id=analysis();auto t=number(in,bounded);auto repetitions=size(in);auto v=values(in,bounded);end(in);check_repetitions(repetitions,bounded);d0::Vector result;d0::Projection projection;if(op=="benchl0")result=engine.apply_analyzed(id,v,t.v);else projection=op=="benchd0"?engine.apply_d0(id,v,t.v):engine.apply_known(id,v,t.v);
        const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i){if(op=="benchl0")result=engine.apply_analyzed(id,v,t.v);else projection=op=="benchd0"?engine.apply_d0(id,v,t.v):engine.apply_known(id,v,t.v);}const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();
        response<<"{\"values\":";vector_json(response,op=="benchl0"?result:projection.values);if(op!="benchl0"){response<<",\"indices\":";indices_json(response,projection.indices);}response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_apply\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchlastsupply"){
        auto word=word_id();auto mask=number(in,bounded);auto variable=size(in),repetitions=size(in);end(in);check_repetitions(repetitions,bounded);Z pass;std::size_t pc=0;auto found=engine.last_supply(word,mask.v,variable,pass,pc);const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)found=engine.last_supply(word,mask.v,variable,pass,pc);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();response<<"{\"supply\":["<<pass.str()<<',';if(found)response<<pc;else response<<-1;response<<"],\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_query\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchfirstevent"){
        auto word=word_id();auto mask=number(in,bounded);auto repetitions=size(in);end(in);check_repetitions(repetitions,bounded);Z delay;std::size_t pc=0;auto found=engine.first_event(word,mask.v,delay,pc);const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)found=engine.first_event(word,mask.v,delay,pc);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();response<<"{\"event\":";if(found)response<<'['<<delay.str()<<','<<pc<<']';else response<<"null";response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_query\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchfirstzeroknown"){
        auto id=analysis(),variable=size(in),repetitions=size(in);auto v=values(in,bounded);end(in);check_repetitions(repetitions,bounded);Z step;auto found=engine.first_zero_known(id,v,variable,step);const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)found=engine.first_zero_known(id,v,variable,step);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();response<<"{\"step\":";if(found)response<<step.str();else response<<"null";response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_query\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="bench"){
        auto id=handle();auto t=number(in,bounded);auto repetitions=size(in);auto v=values(in,bounded);end(in);check_repetitions(repetitions,bounded);auto out=engine.apply(id,v,t.v);
        const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)out=engine.apply(id,v,t.v);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();
        response<<"{\"values\":";vector_json(response,out);response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_apply\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="evaluate"){
        auto id=handle();auto t=number(in,bounded);auto stop=size(in);auto v=values(in,bounded);end(in);auto r=engine.evaluate_exact(id,v,t.v,stop);response<<"{\"values\":";vector_json(response,r.values);response<<",\"steps\":"<<r.steps.str()<<",\"terminated\":"<<(r.terminated?"true":"false")<<",\"first_zero\":";if(r.has_first_zero)response<<r.first_zero.str();else response<<"null";response<<'}';
    }else if(op=="matrixfor"){
        auto id=handle();auto mask=number(in,bounded);end(in);auto m=engine.matrix_for(id,mask.v);response<<"{\"matrix\":";matrix_json(response,m);response<<'}';
    }else if(op=="powerfor"){
        auto id=handle();auto mask=number(in,bounded);auto t=number(in,bounded);end(in);auto m=engine.power_for(id,mask.v,t.v);response<<"{\"matrix\":";matrix_json(response,m);response<<'}';
    }else if(op=="describe"){
        auto id=handle();end(in);prepared_json(response,engine.describe(id),ids);
    }else if(op=="power"){
        auto id=handle();auto t=number(in,bounded);end(in);auto m=engine.power(id,t.v);response<<"{\"matrix\":";matrix_json(response,m);response<<'}';
    }else if(op=="benchpower"){
        auto id=handle();auto t=number(in,bounded);auto repetitions=size(in);end(in);check_repetitions(repetitions,bounded);const auto descriptor=engine.describe(id);if(descriptor.guarded)throw std::invalid_argument("guarded power requires an input mask");const auto matrix=descriptor.matrix;d0::Matrix out;long long elapsed=0;
        for(std::size_t i=0;i<repetitions;++i){d0::Engine fresh;const auto prepared=fresh.from_matrix(matrix);const auto start=std::chrono::steady_clock::now();out=fresh.power(prepared.id,t.v);const auto finish=std::chrono::steady_clock::now();elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();}
        response<<"{\"matrix\":";matrix_json(response,out);response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_power\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="initial"||op=="cycle"){
        auto id=handle();auto mask=number(in,bounded);end(in);auto m=op=="initial"?engine.initial_matrix(id,mask.v):engine.cycle_matrix(id,mask.v);response<<"{\"matrix\":";matrix_json(response,m);response<<'}';
    }else if(op=="trajectory"){
        auto id=handle();auto mask=number(in,bounded);end(in);auto r=engine.trajectory(id,mask.v);response<<"{\"states\":";vector_json(response,r.states,false);response<<",\"prefix\":";vector_json(response,r.states,false,r.prefix);response<<",\"cycle\":";vector_json(response,r.cycle,false);response<<",\"phase\":"<<r.phase<<'}';
    }else if(op=="mask"){
        auto id=handle();auto mask=number(in,bounded);auto t=number(in,bounded);end(in);auto out=engine.mask_after(id,mask.v,t.v);response<<"{\"mask\":"<<out.str()<<'}';
    }else if(op=="firstzero"){
        auto id=handle();auto mask=number(in,bounded);auto var=size(in);end(in);Z step;bool exists=engine.first_zero_exact(id,mask.v,var,step);response<<"{\"step\":";if(exists)response<<step.str();else response<<"null";response<<'}';
    }else if(op=="save"||op=="servicecheckpoint"||op=="load"||op=="loadselected"||op=="loadselectedlearned"){
        std::vector<d0::ProgramRequest> requests;
        const bool selected=op=="loadselected"||op=="loadselectedlearned";
        if(selected){
            const auto count=size(in);
            if(bounded&&count>RequestBudget::max_cells)throw std::length_error("request count limit exceeded");
            for(std::size_t i=0;i<count;++i){auto pid=number(in,bounded);auto limits=limits_from(in,token(in));requests.push_back({std::move(pid),limits});}
        }
        const auto tail=in.tail();std::string path(tail.substr(0,tail.find('\n')));const auto last=path.find_last_not_of(" \t\r\n");if(last==std::string::npos)throw std::invalid_argument("missing database path");path.resize(last+1);if(path.front()=='"'){if(path.size()<2||path.back()!='"')throw std::invalid_argument("invalid quoted database path");path=path.substr(1,path.size()-2);}if(path.empty())throw std::invalid_argument("missing database path");
        if(op=="save"){
            response<<"{\"saved\":true}";
            engine.save(path);
        }else if(op=="servicecheckpoint"){
            const auto result=engine.checkpoint_service(path);
            response<<"{\"saved\":"<<(result.written?"true":"false")<<",\"full\":"<<(result.full?"true":"false")
                    <<",\"bytes\":"<<result.bytes<<'}';
            if(service_saved)*service_saved=result.written;
        }else{
            if(!engine.empty())throw std::invalid_argument("load requires an empty engine");
            d0::Engine candidate;
            candidate.set_hierarchy_workers(engine.hierarchy_workers());
            if(selected){
                const auto loaded=candidate.load_selected(path,requests,op=="loadselectedlearned");
                response<<"{\"loaded\":"<<loaded<<'}';
            }else{
                if(staged_load)candidate.track_recovery_cache(true);
                candidate.load(path);
                response<<"{\"loaded\":true,\"handles\":"<<candidate.stats().handles<<'}';
            }
            if(ids)ids->publish_loaded(candidate.stats());
            if(staged_load){
                staged_load->emplace();
                staged_load->value().swap(candidate);
            }else engine.swap(candidate);
        }
    }else if(op=="stats"){
        end(in);auto s=engine.stats();response<<"{\"handles\":"<<s.handles<<",\"matrices\":"<<s.matrices<<",\"supports\":"<<s.supports<<",\"nodes\":"<<s.nodes<<",\"successor_computations\":"<<s.successor_computations<<",\"matrix_products\":"<<s.matrix_products<<",\"power_hits\":"<<s.power_hits<<",\"power_misses\":"<<s.power_misses<<",\"compiles\":"<<s.compiles<<",\"cook_hits\":"<<s.cook_hits<<",\"guarded_programs\":"<<s.guarded_programs<<",\"symbolic_states\":"<<s.symbolic_states<<",\"symbolic_advances\":"<<s.symbolic_advances<<",\"words\":"<<s.words<<",\"recipes\":"<<s.recipes<<",\"analyses\":"<<s.analyses<<",\"analysis_hits\":"<<s.analysis_hits<<",\"word_hits\":"<<s.word_hits<<",\"word_compiles\":"<<s.word_compiles<<",\"child_analyses\":"<<s.child_analyses<<",\"child_hits\":"<<s.child_hits<<",\"child_body_hits\":"<<s.child_body_hits<<",\"event_plans\":"<<s.event_plans<<",\"event_searches\":"<<s.event_searches<<",\"event_hits\":"<<s.event_hits<<",\"observations\":"<<s.observations<<",\"observation_hits\":"<<s.observation_hits<<",\"event_cache_hits\":"<<s.event_cache_hits<<",\"nonrenewable\":"<<s.event_plans<<",\"event_observations\":"<<s.observations<<",\"finite_plans\":"<<s.finite_plans<<",\"finite_hits\":"<<s.finite_hits<<",\"finite_observations\":"<<s.finite_observations<<",\"finite_links\":"<<s.finite_links<<",\"finite_prefixes\":"<<s.finite_prefixes<<",\"finite_supplies\":"<<s.finite_supplies<<",\"transient_plans\":"<<s.transient_plans<<",\"transient_rows\":"<<s.transient_rows<<",\"finite_fusions\":"<<s.finite_fusions<<",\"finite_zeros\":"<<s.finite_zeros<<",\"gather_graphs\":"<<s.gather_graphs<<",\"finite_delta_plans\":"<<s.finite_delta_plans<<",\"finite_delta_hits\":"<<s.finite_delta_hits<<",\"finite_delta_observations\":"<<s.finite_delta_observations<<",\"finite_delta_projections\":"<<s.finite_delta_projections<<",\"finite_delta_operators\":"<<s.finite_delta_operators<<",\"finite_delta_endpoints\":"<<s.finite_delta_endpoints<<",\"resources\":"<<s.resources<<",\"resource_nodes\":"<<s.resource_nodes<<",\"resource_operators\":"<<s.resource_operators<<",\"reductions\":"<<s.reductions<<",\"reduction_modes\":"<<s.reduction_modes<<",\"generic_plans\":"<<s.generic_plans<<",\"generic_regions\":"<<s.generic_regions<<",\"generic_cache_bytes\":"<<s.generic_cache_bytes<<",\"generic_ledger_nodes\":"<<s.generic_ledger_nodes<<",\"generic_ledger_bytes\":"<<s.generic_ledger_bytes<<",\"dynamic_queries\":"<<s.dynamic_queries<<",\"dynamic_jumps\":"<<s.dynamic_jumps<<",\"dynamic_proofs\":"<<s.dynamic_proofs<<'}';
    }else throw std::invalid_argument("unknown operation");
}
// Keep exceptions local to one response. Small lines reuse their storage.
class ResponseBuffer final : public std::streambuf {
    std::string data;
    std::size_t limit=0;

    void reserve_room(std::size_t length) const {
        if (limit && length > limit-data.size())
            throw std::length_error("response byte limit exceeded");
    }

    std::streamsize xsputn(const char* text, std::streamsize count) override {
        reserve_room(static_cast<std::size_t>(count));
        data.append(text, static_cast<std::size_t>(count));
        return count;
    }

    int_type overflow(int_type character) override {
        if (!traits_type::eq_int_type(character, traits_type::eof())) {
            reserve_room(1);
            data.push_back(traits_type::to_char_type(character));
        }
        return traits_type::not_eof(character);
    }

public:
    void reset(std::size_t maximum=0) { data.clear(); limit=maximum; }
    const std::string& body()const{return data;}
    char* append_space(std::size_t length) {
        reserve_room(length);
        const auto start=data.size();
        data.resize(start+length);
        return data.data()+start;
    }
    void release_large() {
        if (data.capacity() > 64 * 1024) std::string{}.swap(data);
    }

    void publish(std::ostream& output) {
        output << data << '\n';
        release_large();
    }
};

static constexpr std::size_t compiler_width=8;
static constexpr std::size_t compiler_batch_width=1u<<18;
static constexpr std::size_t compiler_state_bits=1u<<20;
static constexpr std::size_t compiler_frame_limit=d0::worker::frame_limit-64;

template<class Word>
static Word compiler_word(std::string_view& bytes){
    if(bytes.size()<sizeof(Word))throw std::invalid_argument("truncated compiler integer");
    Word value=0;
    for(std::size_t i=0;i<sizeof(Word);++i)
        value|=Word(static_cast<unsigned char>(bytes[i]))<<(8*i);
    bytes.remove_prefix(sizeof(Word));
    return value;
}

template<class Word>
static void compiler_word(char* bytes,Word value){
    for(std::size_t i=0;i<sizeof(Word);++i)
        bytes[i]=static_cast<char>(value>>(8*i));
}

struct CompilerBatchHeader {
    std::uint64_t handle;
    std::uint32_t width;
    std::uint8_t count;
};

static constexpr auto compiler_batch_header_bytes=sizeof(std::uint64_t)+sizeof(std::uint32_t)+1;

static CompilerBatchHeader compiler_batch_header(std::string_view& bytes){
    const CompilerBatchHeader header{compiler_word<std::uint64_t>(bytes),
        compiler_word<std::uint32_t>(bytes),compiler_word<std::uint8_t>(bytes)};
    if(!header.count||header.count>d0::worker::block_lines)
        throw std::invalid_argument("invalid compiler batch count");
    if(header.width>compiler_batch_width)throw std::invalid_argument("invalid compiler width");
    return header;
}

static std::size_t compiler_magnitude_bytes(mpz_srcptr value){
    return mpz_sgn(value)?(mpz_sizeinbase(value,2)-1)/8+1:0;
}

static std::size_t compiler_response_limit(const RequestBudget& budget){
    return budget.enabled?std::min(compiler_frame_limit,budget.response_bytes):compiler_frame_limit;
}

template<class ValueAt>
static void compiler_state(ResponseBuffer& response,std::size_t width,const RequestBudget& budget,
                           bool wide_frame,ValueAt value_at){
    if(width>(wide_frame?compiler_batch_width:compiler_width))
        throw std::runtime_error("invalid compiler state width");
    std::array<std::size_t,compiler_width> lengths{};
    const bool small_width=width<=lengths.size();
    bool compact=true;
    for(std::size_t i=0;i<width;++i){
        const auto value=value_at(i);
        d0::numeric_limit::check_integer(value);
        if(mpz_sgn(value)<0)throw std::runtime_error("negative compiler state");
        const auto length=compiler_magnitude_bytes(value);
        if(small_width)lengths[i]=length;
        compact=compact&&length<=8;
    }
    const auto limit=compiler_response_limit(budget);
    if(compact){
        const auto total=1+width*8;
        if(total>limit)throw std::length_error("response byte limit exceeded");
        auto* bytes=response.append_space(total);
        bytes[0]='U';
        for(std::size_t i=0;i<width;++i){
            const auto value=value_at(i);
            std::uint64_t word=0;
            if(mpz_fits_ulong_p(value))word=mpz_get_ui(value);
            else mpz_export(&word,nullptr,1,sizeof(word),0,0,value);
            compiler_word(bytes+1+8*i,word);
        }
        return;
    }
    const auto header_bytes=wide_frame?1u:2u;
    const auto length_at=[&](std::size_t i){
        return small_width?lengths[i]:compiler_magnitude_bytes(value_at(i));
    };
    std::size_t total=header_bytes+width*4;
    for(std::size_t i=0;i<width;++i){
        const auto length=length_at(i);
        if(total>limit||length>limit-total)throw std::length_error("response byte limit exceeded");
        total+=length;
    }
    auto* bytes=response.append_space(total);
    bytes[0]=wide_frame?'W':'L';
    if(!wide_frame)bytes[1]=static_cast<char>(width);
    auto* position=bytes+header_bytes;
    for(std::size_t i=0;i<width;++i){
        const auto length=length_at(i);
        compiler_word(position,static_cast<std::uint32_t>(length));
        position+=sizeof(std::uint32_t);
        if(length)mpz_export(position,nullptr,-1,1,0,0,value_at(i));
        position+=length;
    }
}

static std::string_view compiler_selection(std::string_view& bytes,std::size_t width){
    const auto count=compiler_word<std::uint32_t>(bytes);
    if(count>compiler_batch_width||count>bytes.size()/sizeof(std::uint32_t))
        throw std::invalid_argument("invalid compiler output count");
    const auto selected=bytes.substr(0,count*sizeof(std::uint32_t));
    bytes.remove_prefix(selected.size());
    auto indices=selected;
    while(!indices.empty()){
        if(compiler_word<std::uint32_t>(indices)>=width)
            throw std::out_of_range("invalid compiler output index");
    }
    return selected;
}

static void compiler_projected_state(ResponseBuffer& response,const d0::Vector& state,
                                     const RequestBudget& budget,std::string_view indices){
    // Preserve the binary response budget of the complete state. This
    // computes its size without exporting any of the omitted magnitudes.
    const auto limit=compiler_response_limit(budget);
    // The compiler adapter has a whole-state quota of its own, tighter than
    // the engine's aggregate budget. Match that limit before omitting values.
    auto remaining=std::max<std::uint64_t>(compiler_state_bits,budget.bits);
    std::size_t total=(state.size()<=compiler_width?2:1)+state.size()*4;
    bool compact=true;
    for(const auto& cell:state){
        d0::numeric_limit::check_integer(cell.v);
        const auto sign=mpz_sgn(cell.v);
        if(sign<0)throw std::runtime_error("negative compiler state");
        const auto bits=mpz_sizeinbase(cell.v,2);
        if(budget.enabled){
            if(bits>remaining)throw std::length_error("compiler result bit budget exceeded");
            remaining-=bits;
        }
        const auto length=sign?(bits-1)/8+1:0;
        compact=compact&&length<=8;
        total=total>limit||length>limit-total?limit+1:total+length;
    }
    if((compact?1+state.size()*8:total)>limit)
        throw std::length_error("response byte limit exceeded");
    compiler_state(response,indices.size()/sizeof(std::uint32_t),budget,true,
        [&](std::size_t i)->mpz_srcptr{
            auto field=indices.substr(i*sizeof(std::uint32_t));
            return state[compiler_word<std::uint32_t>(field)].v;
        });
}

static void run_compiler_apply(d0::Engine& engine,std::string_view bytes,ResponseBuffer& response,
                               const RequestBudget& budget,PublishedIds& ids,std::string* fault_line,
                               const CompilerBatchHeader* batch){
    const bool projected=!batch&&!bytes.empty()&&bytes.front()=='P';
    std::uint64_t handle=0;
    std::size_t width=0;
    std::string_view selected;
    if(projected){
        bytes.remove_prefix(1);
        handle=compiler_word<std::uint64_t>(bytes);
        width=compiler_word<std::uint32_t>(bytes);
        if(width>compiler_batch_width)throw std::invalid_argument("invalid compiler width");
        selected=compiler_selection(bytes,width);
    }
    if(bytes.empty()||(bytes.front()!='U'&&bytes.front()!='L'))
        throw std::invalid_argument("invalid compiler apply request");
    const bool compact=bytes.front()=='U';
    bytes.remove_prefix(1);
    if(!projected)handle=batch?batch->handle:compiler_word<std::uint64_t>(bytes);
    if(handle>std::numeric_limits<std::size_t>::max())throw std::out_of_range("index too large");
    if(compact&&bytes.size()%8)throw std::invalid_argument("invalid compiler width");
    if(!projected)width=batch?batch->width:compact?bytes.size()/8:compiler_word<std::uint8_t>(bytes);
    if(width>((batch||projected)?compiler_batch_width:compiler_width)||(compact&&width!=bytes.size()/8))
        throw std::invalid_argument("invalid compiler width");
    if(!compact&&width>bytes.size()/sizeof(std::uint32_t))
        throw std::invalid_argument("truncated compiler integer");
    const auto limit=budget.enabled?budget.bits:0;
    const auto limit_bytes=limit?(limit-1)/8+1:0;
    const auto high_bits=limit%8;
    // Only narrow machine-word inputs may retain storage between requests.
    static thread_local d0::Vector compact_values;
    d0::Vector temporary;
    auto& values=compact&&width<=compiler_width?compact_values:temporary;
    values.resize(width);
    for(auto& value:values){
        if(compact){
            const auto word=compiler_word<std::uint64_t>(bytes);
            if(limit&&limit<64&&(word>>limit))
                throw std::length_error("input integer bit limit exceeded");
            if(word<=std::numeric_limits<unsigned long>::max())mpz_set_ui(value.v,static_cast<unsigned long>(word));
            else mpz_import(value.v,1,1,sizeof(word),0,0,&word);
        }else{
            const auto size=compiler_word<std::uint32_t>(bytes);
            if(size>bytes.size()||(size&&bytes[size-1]=='\0'))
                throw std::invalid_argument("invalid compiler magnitude");
            if(limit&&(size>limit_bytes||(size==limit_bytes&&high_bits&&
               (static_cast<unsigned char>(bytes[size-1])>>high_bits))))
                throw std::length_error("input integer bit limit exceeded");
            if(size)mpz_import(value.v,size,-1,1,0,0,bytes.data());
            bytes.remove_prefix(size);
        }
    }
    if(!bytes.empty())throw std::invalid_argument("extra compiler argument");
    if(fault_line){
        *fault_line="applyl0 "+std::to_string(handle)+" 1 "+std::to_string(width);
        for(const auto& value:values)*fault_line+=" "+value.str();
        d0::worker::inject_failure(*fault_line,"before_request");
    }
    static const Z once(1);
    const auto id=ids.lookup(RecoveryKind::analysis,static_cast<std::size_t>(handle));
    const auto state=engine.apply_analyzed(id,values,once.v);
    if(projected)compiler_projected_state(response,state,budget,selected);
    else compiler_state(response,state.size(),budget,batch!=nullptr,
        [&](std::size_t i)->mpz_srcptr{return state[i].v;});
}

static bool is_worker_operation(std::string_view line,std::string_view operation);

static bool respond(d0::Engine& engine, std::string_view line,
                    ResponseBuffer& buffer, std::ostream& response,
                    const RequestBudget& budget, bool long_line=false, PublishedIds* ids=nullptr,
                    std::optional<d0::Engine>* staged_load=nullptr,bool typed=false,
                    std::string* fault_line=nullptr,const CompilerBatchHeader* batch=nullptr,
                    bool* service_saved=nullptr) {
    buffer.reset(budget.enabled?budget.response_bytes:0);
    try {
        const auto maximum=typed?RequestBudget::max_tagged_request:RequestBudget::max_line;
        if (long_line || (budget.enabled && line.size()>maximum))
            throw std::length_error("request byte limit exceeded");
        const d0::instruction_limit::Scope instructions(budget.enabled?budget.instructions:0);
        const d0::numeric_limit::Scope numeric(budget.enabled?budget.bits:0);
        if(typed)run_compiler_apply(engine,line,buffer,budget,*ids,fault_line,batch);
        else{
            if(line.find('\0')!=line.npos)throw std::invalid_argument("invalid request");
            run(engine,line,response,budget.enabled,ids,staged_load,service_saved);
        }
    } catch (const std::bad_alloc&) {
        if(ids)d0::worker::allocation_failed();
        throw;
    } catch (const std::exception& error) {
        buffer.reset();
        response.clear();
        const bool rejected=!typed&&dynamic_cast<const d0::InvalidCacheData*>(&error)&&
            (is_worker_operation(line,"load")||is_worker_operation(line,"loadselected")||
             is_worker_operation(line,"loadselectedlearned"));
        error_json(response,error.what(),rejected?"invalid_cache_data":"");
        return false;
    }
    return true;
}

class RequestLines {
    std::istream& input;
    bool discard = false;
public:
    explicit RequestLines(std::istream& input) : input(input) {}

    bool read_unlimited(std::string& line) {
        d0::console::discard_framed_tail(input,discard);
        return bool(std::getline(input,line));
    }

    bool read(std::string& line, bool& too_long, std::size_t maximum=RequestBudget::max_line) {
        return d0::console::read_framed_line(input,line,too_long,discard,maximum);
    }
};

static int read_budget(int argc,char** argv,RequestBudget& budget) {
    int argument=1;
    bool customized=false;
    for (;argument<argc;++argument) {
        const std::string_view name=argv[argument];
        if(name=="--in-process"){budget.supervised=false;continue;}
        if (name=="--unbounded") {
            if (!budget.enabled || customized) throw std::invalid_argument("conflicting budget options");
            budget.enabled=false;
            continue;
        }
        const bool instructions=name=="--max-instructions";
        const bool bits=name=="--max-bits";
        if (!instructions && !bits && name!="--max-response-bytes") break;
        if (!budget.enabled || ++argument==argc) throw std::invalid_argument("invalid budget option");
        const auto value=index<std::uint64_t>(argv[argument]);
        if (!bits && value > std::numeric_limits<std::size_t>::max())
            throw std::out_of_range("index too large");
        if (!value) throw std::invalid_argument("budget must be positive");
        if (instructions) budget.instructions=static_cast<std::size_t>(value);
        else if (bits) budget.bits=value;
        else budget.response_bytes=static_cast<std::size_t>(value);
        customized=true;
    }
    return argument;
}

static constexpr std::size_t recovery_domains=static_cast<std::size_t>(RecoveryKind::guarded_word_prepared)+1;
using d0::worker::RecoveryLimit;
// Preserve the old bound on the number of expanded IDs sent to Engine on restore.
static constexpr std::size_t recovery_id_limit=d0::worker::journal_limit/sizeof(d0::RecoveryId);
using IdRanges=std::array<std::string_view,recovery_domains>;

static void append_id(std::string& bytes,std::size_t value){
    do{
        const auto digit=static_cast<unsigned char>(value&127);
        value>>=7;
        bytes.push_back(static_cast<char>(digit|(value?128:0)));
    }while(value);
}

static std::size_t read_id(std::string_view& bytes){
    constexpr auto digits=std::numeric_limits<std::size_t>::digits;
    std::size_t value=0;
    for(unsigned shift=0;shift<digits&&!bytes.empty();shift+=7){
        const auto digit=static_cast<unsigned char>(bytes.front());
        bytes.remove_prefix(1);
        const auto part=static_cast<std::size_t>(digit&127);
        if(part>(std::numeric_limits<std::size_t>::max()>>shift))
            throw std::runtime_error("recovery identifier overflow");
        value|=part<<shift;
        if(!(digit&128)){
            if(shift&&!part)throw std::runtime_error("noncanonical recovery identifier");
            return value;
        }
    }
    throw std::runtime_error("truncated recovery identifier");
}

struct CompilerBatch {
    CompilerBatchHeader header;
    std::array<std::string_view,d0::worker::block_lines> suffixes;

    explicit CompilerBatch(std::string_view bytes):header(compiler_batch_header(bytes)){
        // Validate the envelope before forwarding any row. Individual rows
        // can still fail validation and publish an error in their position.
        for(std::size_t i=0;i<header.count;++i){
            suffixes[i]=bytes;
            d0::worker::field(bytes);
        }
        d0::worker::complete(bytes);
    }

    std::string request(std::size_t remaining,std::size_t first)const{
        std::string message(1,'K');
        message.reserve(message.size()+sizeof(remaining)+compiler_batch_header_bytes+suffixes[first].size());
        append_id(message,remaining);
        const auto offset=message.size();
        message.resize(offset+compiler_batch_header_bytes);
        auto* bytes=message.data()+offset;
        compiler_word(bytes,header.handle);
        compiler_word(bytes+sizeof header.handle,header.width);
        bytes[compiler_batch_header_bytes-1]=static_cast<char>(header.count-first);
        message.append(suffixes[first]);
        return message;
    }
};

static IdRanges group_ids(std::string_view encoded){
    using namespace d0::worker;
    IdRanges result{};
    if(!encoded.empty()){
        for(auto& range:result)range=field(encoded);
        complete(encoded);
    }
    return result;
}

template<class Use>
static void visit_ids(const IdRanges& groups,Use use){
    for(std::size_t kind=0;kind<groups.size();++kind){
        auto range=groups[kind];
        while(!range.empty())use(kind,read_id(range));
    }
}

static std::string pack_ids(const std::array<std::string,recovery_domains>& groups){
    return d0::worker::pack('I',{groups[0],groups[1],groups[2],groups[3],groups[4],groups[5]}).substr(1);
}

static std::string encode_ids(const std::vector<d0::RecoveryId>& ids){
    if(ids.empty())return {};
    std::array<std::string,recovery_domains> groups;
    for(const auto& id:ids)append_id(groups.at(static_cast<std::size_t>(id.kind)),id.id);
    return pack_ids(groups);
}

static std::vector<d0::RecoveryId> decode_ids(std::string_view encoded){
    std::vector<d0::RecoveryId> ids;
    const auto groups=group_ids(encoded);
    std::size_t count=0;
    for(const auto group:groups)
        count+=static_cast<std::size_t>(std::count_if(group.begin(),group.end(),
            [](unsigned char digit){return !(digit&128);}));
    if(count>recovery_id_limit)throw RecoveryLimit(RecoveryLimit::identifiers);
    ids.reserve(count);
    visit_ids(groups,[&](std::size_t kind,std::size_t id){
        ids.push_back({static_cast<RecoveryKind>(kind),id});
    });
    return ids;
}

class RecoveryManifest {
    std::array<std::string,recovery_domains> groups;
    std::array<std::size_t,recovery_domains> counts{};
    const bool persistent=d0::RecoveryCache::available();
    std::size_t size=0,count=0;
public:
    template<class Commit>
    void accept(std::string_view encoded,Commit commit){
        auto added=group_ids(encoded);
        std::array<std::size_t,recovery_domains> additions{};
        visit_ids(added,[&](std::size_t kind,std::size_t){++additions[kind];});
        std::size_t bytes=0,added_count=0;
        if(persistent){
            for(std::size_t i=0;i<groups.size();++i){
                bytes+=added[i].size();
                added_count+=additions[i];
            }
            if(bytes>d0::worker::journal_limit-size||added_count>recovery_id_limit-count)
                throw RecoveryLimit(RecoveryLimit::identifiers);
            for(std::size_t i=0;i<groups.size();++i)
                if(!added[i].empty())groups[i].reserve(groups[i].size()+added[i].size());
        }else for(std::size_t i=0;i<counts.size();++i){
            if(additions[i]>std::numeric_limits<std::size_t>::max()-counts[i])
                throw RecoveryLimit(RecoveryLimit::identifiers);
        }
        commit();
        if(persistent){
            for(std::size_t i=0;i<groups.size();++i)if(!added[i].empty())groups[i].append(added[i]);
            size+=bytes;
            count+=added_count;
        }else for(std::size_t i=0;i<counts.size();++i)counts[i]+=additions[i];
    }

    std::string encoded()const{
        if(persistent)return size?pack_ids(groups):std::string{};
        std::string encoded;
        for(const auto expired:counts)append_id(encoded,expired);
        return encoded;
    }
    std::size_t retained_bytes()const noexcept{
        std::size_t bytes=sizeof(*this);
        for(const auto& group:groups)bytes+=group.capacity();
        return bytes;
    }
};

static bool is_worker_operation(std::string_view line,std::string_view operation){
    const auto first=line.find_first_not_of(" \t\r");
    if(first==line.npos)return false;
    line.remove_prefix(first);
    return line.substr(0,line.find_first_of(" \t\r"))==operation;
}

static bool evaluation_row(std::string_view line){
    return is_worker_operation(line,"applyl0")||is_worker_operation(line,"evaluatel0");
}

static std::string_view recovery_error_kind(const std::exception& error){
    const auto* limit=dynamic_cast<const RecoveryLimit*>(&error);
    return limit?limit->code():std::string_view{};
}

static std::string response_error(const std::string& message,std::string_view kind={}){
    std::ostringstream output;
    error_json(output,message,kind);
    return output.str();
}

static std::filesystem::path recovery_base_file(const std::filesystem::path& directory,unsigned base){
    return directory/(base?"anchor-1.sqlite":"anchor-0.sqlite");
}

static std::filesystem::path make_recovery_directory(){
    const auto* configured=std::getenv("PID_WORKER_RECOVERY_DIR");
    const auto root=configured?std::filesystem::u8path(configured):std::filesystem::temp_directory_path();
    std::random_device random;
    for(unsigned attempt=0;attempt<8;++attempt){
        std::ostringstream name;
        name<<"pid-gmp-"<<std::hex<<random()<<'-'<<random()<<'-'<<random()<<'-'<<random();
        auto path=root/name.str();
#ifdef _WIN32
        if(std::filesystem::create_directory(path))return path;
#else
        if(::mkdir(path.c_str(),0700)==0)return path;
        if(errno!=EEXIST)break;
#endif
    }
    throw std::runtime_error("cannot create a private GMP recovery directory");
}

static int technical_worker(){
    using namespace d0::worker;
    d0::Engine engine;
    std::optional<d0::RecoveryCache> cache;
    if(d0::RecoveryCache::available()){
        cache.emplace();
        engine.track_recovery_cache(true);
    }
    PublishedIds ids;
    ResponseBuffer buffer;
    std::ostream response(&buffer);
    response.exceptions(std::ios::badbit|std::ios::failbit);
    std::string message;
    if(!read_frame(std::cin,message))return 0;
    std::string_view settings(message);
    RequestBudget budget;
    budget.enabled=field(settings)=="1";
    budget.instructions=index(field(settings));
    budget.bits=index<std::uint64_t>(field(settings));
    budget.response_bytes=index(field(settings));
    auto recovery_directory=std::filesystem::u8path(field(settings));
    const auto saved_base=field(settings);
    std::optional<unsigned> active_base;
    if(!saved_base.empty()){
        if(!cache||recovery_directory.empty()||(saved_base!="0"&&saved_base!="1"))
            throw std::runtime_error("invalid GMP recovery base");
        active_base=saved_base=="1"?1:0;
        cache->restore_base(recovery_base_file(recovery_directory,*active_base).u8string());
    }
    complete(settings);
    write_frame(std::cout,"pid-tree-v1:worker2");
    const auto* cut=std::getenv("PID_TEST_WORKER_REQUEST");
    const auto* boundary=std::getenv("PID_TEST_WORKER_BOUNDARY");
    const auto answer=[&](std::string_view line,bool too_long,std::size_t& remaining,bool typed=false,
                          const CompilerBatchHeader* batch=nullptr){
        std::string fault_line;
        if(!typed)inject_failure(line,"before_request");
        std::optional<d0::Engine> staged_load;
        bool service_saved=false;
        const auto good=respond(engine,line,buffer,response,budget,too_long,
            &ids,cache?&staged_load:nullptr,typed,typed&&cut&&boundary?&fault_line:nullptr,batch,&service_saved);
        const auto fault_request=typed?std::string_view(fault_line):line;
        d0::RecoveryCheckpoint checkpoint;
        std::optional<unsigned> proposed_base;
        if(!good)ids.reject();
        // A successful save may have side effects outside the recovery DB.
        // The client may see a lost response, so the supervisor never replays it.
        if(cut&&boundary)inject_failure(fault_request,"before_checkpoint");
        if(cache){
            try{
                auto& current=staged_load?*staged_load:engine;
                if(staged_load)current.track_recovery_cache(true);
                const bool force_full=cut&&boundary&&fault_request==cut&&
                    std::string_view(boundary)=="journal_full";
                const bool interrupt_base=failure_at(fault_request,"after_reanchor");
                const bool anchor_load=good&&staged_load&&!recovery_directory.empty();
                checkpoint=current.checkpoint_recovery(*cache,ids.pending(),force_full?0:remaining,!anchor_load);
                if(good&&!checkpoint.journal_full&&!recovery_directory.empty()&&
                        (anchor_load||(service_saved&&(force_full||interrupt_base||remaining<journal_limit/2)))){
                    const auto candidate=active_base?1-*active_base:0;
                    const auto file=recovery_base_file(recovery_directory,candidate);
                    try{
                        std::filesystem::remove(file);
                        for(const auto* suffix:{"-journal","-wal","-shm"}){
                            auto sidecar=file;
                            sidecar+=suffix;
                            std::filesystem::remove(sidecar);
                        }
                        cache->save_base(file.u8string());
                        proposed_base=candidate;
                    }catch(const std::bad_alloc&){throw;}
                    catch(const std::exception&){
                        // A service save can succeed even if no new base can be made.
                        // A staged load without row capture needs the base to recover.
                        if(anchor_load)throw;
                    }
                    if(proposed_base&&interrupt_base)allocation_failed();
                }
            }catch(const std::bad_alloc&){allocation_failed();}
            catch(const std::exception& e){
                ids.reject();
                write_frame(std::cout,pack('F',{e.what(),recovery_error_kind(e)}));
                return false;
            }
            if(checkpoint.journal_full){
                ids.reject();
                const RecoveryLimit error(RecoveryLimit::journal);
                write_frame(std::cout,pack('F',{error.what(),error.code()}));
                return false;
            }
            if(staged_load)engine.swap(*staged_load);
        }else checkpoint.ids=ids.pending();
        ids.accept();
        if(cut&&boundary)inject_failure(fault_request,"after_checkpoint");
        std::string workers;
        if(good&&!typed&&is_worker_operation(line,"hierarchyworkers")){
            TextRequest input(line);
            token(input);
            workers=token(input);
        }
        if(!checkpoint.changes.empty())
            remaining-=std::min(remaining,checkpoint.changes.size()+Journal::overhead);
        const auto answer=pack(good?'A':'E',{buffer.body(),proposed_base?std::string_view{}:checkpoint.changes,
            encode_ids(checkpoint.ids),workers,proposed_base?(*proposed_base?"1":"0"):""});
        if(cut&&boundary&&fault_request==cut&&std::string_view(boundary)=="partial_response"){
            const auto bytes=size_bytes(answer.size());
            std::cout.write(bytes.data(),bytes.size());
            std::cout.write(answer.data(),std::min<std::size_t>(8,answer.size())).flush();
            allocation_failed();
        }
        write_frame(std::cout,answer);
        if(proposed_base)active_base=proposed_base;
        return true;
    };
    while(read_frame(std::cin,message)){
        if(message.empty())throw std::runtime_error("empty worker message");
        const auto command=message[0];
        std::string_view payload(message.data()+1,message.size()-1);
        if(command=='J'){
            if(cache)cache->replay(payload);
            write_frame(std::cout,"J");
        }else if(command=='D'){
            if(!recovery_directory.empty())throw std::runtime_error("duplicate GMP recovery directory");
            recovery_directory=std::filesystem::u8path(field(payload));
            complete(payload);
            write_frame(std::cout,"D");
        }else if(command=='R'){
            const auto workers=index(field(payload));
            auto saved=field(payload);
            const auto has_state=field(payload)=="1";
            complete(payload);
            if(!cache){
                std::array<std::size_t,recovery_domains> counts{};
                for(auto& count:counts)count=read_id(saved);
                complete(saved);
                ids.expire(counts.data());
            }else if(has_state||active_base)ids.import(engine.restore_recovery(*cache,decode_ids(saved),true));
            engine.set_hierarchy_workers(workers);
            write_frame(std::cout,"R");
        }else if(command=='G'){
            auto remaining=index(field(payload));
            while(!payload.empty()){
                const auto line=field(payload);
                if(!evaluation_row(line))
                    write_frame(std::cout,pack('E',{response_error("expected applyl0 or evaluatel0 in block"),{}, {}, {}, {}}));
                else if(!answer(line,false,remaining))return 0;
            }
        }else if(command=='Q'){
            const auto line=field(payload);
            const bool too_long=field(payload)=="1";
            auto remaining=index(field(payload));
            complete(payload);
            if(!answer(line,too_long,remaining))return 0;
        }else if(command=='V'){
            auto remaining=read_id(payload);
            if(!answer(payload,false,remaining,true))return 0;
        }else if(command=='M'){
            complete(payload);
            std::ostringstream result;
            result<<'{';
            memory_profile_fields(result,engine,cache?cache->retained_bytes():0);
            result<<'}';
            write_frame(std::cout,result.str());
        }else if(command=='K'){
            auto remaining=read_id(payload);
            const auto header=compiler_batch_header(payload);
            for(unsigned i=0;i<header.count;++i){
                const auto line=field(payload);
                if(!answer(line,false,remaining,true,&header))return 0;
            }
            complete(payload);
            buffer.release_large();
            if(message.capacity()>64*1024)std::string{}.swap(message);
        }else throw std::runtime_error("unknown worker message");
    }
    return 0;
}

class TechnicalSession {
    d0::worker::Process process;
    d0::worker::Journal journal;
    RecoveryManifest identities;
    std::filesystem::path recovery_directory;
    std::optional<unsigned> active_base;
    std::size_t workers=1;
    const char* executable;
    const RequestBudget& budget;
    bool compiler_wire=false;

    void start(){
        using namespace d0::worker;
        process.start(executable,"--pid-technical-worker");
        process.send(pack('B',{budget.enabled?"1":"0",std::to_string(budget.instructions),
            std::to_string(budget.bits),std::to_string(budget.response_bytes),recovery_directory.u8string(),
            active_base?(*active_base?"1":"0"):""}).substr(1));
        if(process.receive()!="pid-tree-v1:worker2")throw std::runtime_error("incompatible GMP worker");
        journal.replay([&](std::string_view rows){
            std::string frame="J";
            frame.append(rows);
            process.send(frame);
            if(process.receive()!="J")throw std::runtime_error("cannot restore GMP journal");
        });
        process.send(pack('R',{std::to_string(workers),identities.encoded(),journal.empty()?"0":"1"}));
        if(process.receive()!="R")throw std::runtime_error("cannot restore GMP identifiers");
    }

    void open_recovery_directory(){
        if(!d0::RecoveryCache::available()||!recovery_directory.empty())return;
        try{recovery_directory=make_recovery_directory();}
        catch(const std::runtime_error&){return;}
        if(process.running()){
            process.send(d0::worker::pack('D',{recovery_directory.u8string()}));
            if(process.receive()!="D")throw std::runtime_error("cannot configure GMP recovery directory");
        }
    }

    std::size_t request_budget()const{
        const auto remaining=journal.remaining();
        return remaining>d0::worker::Journal::overhead?remaining-d0::worker::Journal::overhead:0;
    }

    bool receive(bool typed=false){
        using namespace d0::worker;
        const auto message=process.receive();
        if(!message.empty()&&message[0]=='F'){
            auto payload=std::string_view(message).substr(1);
            const auto error=field(payload);
            const auto kind=field(payload);
            complete(payload);
            if(kind=="recovery_journal_full")throw RecoveryLimit(RecoveryLimit::journal);
            if(kind=="recovery_identifier_limit")throw RecoveryLimit(RecoveryLimit::identifiers);
            throw std::runtime_error(std::string(error));
        }
        if(message.empty()||(message[0]!='A'&&message[0]!='E'))throw std::runtime_error("invalid GMP response");
        auto payload=std::string_view(message).substr(1);
        const auto body=field(payload),change=field(payload);
        const auto encoded=field(payload);
        const auto new_workers=field(payload);
        const auto proposed_base=field(payload);
        complete(payload);
        const auto next_workers=new_workers.empty()?workers:index(new_workers);
        std::optional<unsigned> next_base;
        if(!proposed_base.empty()){
            const auto candidate=active_base?1-*active_base:0;
            if(message[0]!='A'||!change.empty()||recovery_directory.empty()||proposed_base!=(candidate?"1":"0")||
                !std::filesystem::is_regular_file(recovery_base_file(recovery_directory,candidate)))
                throw std::runtime_error("invalid GMP recovery base confirmation");
            next_base=candidate;
        }
        const auto confirm=[&]{
            if(next_base){
                // The working database and the base share SQLite object IDs,
                // so confirmed public identifiers do not need to be remapped.
                journal.clear();
                if(active_base){
                    std::error_code ignored;
                    std::filesystem::remove(recovery_base_file(recovery_directory,*active_base),ignored);
                }
                active_base=next_base;
            }else journal.append(change);
        };
        if(encoded.empty())confirm();
        else identities.accept(encoded,confirm);
        workers=next_workers;
        if(typed&&message[0]=='A')publish_frame(body);
        else publish_text(body);
        return message[0]=='A';
    }

    static void publish_frame(std::string_view body){
        const auto size=d0::worker::size_bytes(body.size());
        std::cout.write(size.data(),size.size());
        std::cout.write(body.data(),static_cast<std::streamsize>(body.size()));
    }

    template<class Pack>
    void answer_rows(std::size_t count,bool first_output,bool typed,Pack pack){
        std::size_t row=0;
        const auto fail_suffix=[&](const std::string& error){
            process.stop();
            const auto reply=response_error(error);
            for(;row<count;++row)publish_text(reply);
        };
        while(row<count){
            std::string request;
            try{
                if(!process.running())start();
                request=pack(request_budget(),row);
            }catch(const std::exception& error){
                fail_suffix(std::string("cannot prepare GMP batch: ")+error.what());
                return;
            }
            try{process.send(request);}
            catch(const std::exception& error){
                fail_suffix(std::string("GMP batch submission not confirmed: ")+error.what());
                return;
            }
            try{
                for(;row<count;++row){
                    receive(typed);
                    if(first_output)std::cout.flush();
                    first_output=false;
                }
            }catch(const std::exception& error){
                // Earlier rows reached publication. Only skip the row whose
                // reply was lost, then restart on the known remaining suffix.
                process.stop();
                publish_text(response_error(error.what(),recovery_error_kind(error)));
                std::cout.flush();
                first_output=false;
                ++row;
            }
        }
    }
public:
    TechnicalSession(const char* path,const RequestBudget& limits):executable(path),budget(limits){}
    ~TechnicalSession(){
        process.finish();
        if(!recovery_directory.empty()){
            std::error_code ignored;
            std::filesystem::remove_all(recovery_directory,ignored);
        }
    }
    void enable_compiler_wire() noexcept {compiler_wire=true;}
    void publish_text(std::string_view text){
        if(compiler_wire){
            if(text.size()>=compiler_frame_limit)throw std::length_error("compiler response frame limit exceeded");
            const auto size=d0::worker::size_bytes(text.size()+1);
            std::cout.write(size.data(),size.size()).put('J');
            std::cout.write(text.data(),static_cast<std::streamsize>(text.size()));
        }else std::cout<<text<<'\n';
    }
    bool answer(std::string_view line,bool too_long=false,bool typed=false){
        using namespace d0::worker;
        bool submitted_save=false;
        try{
            if(!typed&&!too_long&&(is_worker_operation(line,"servicecheckpoint")||is_worker_operation(line,"load")||
                is_worker_operation(line,"loadselected")||is_worker_operation(line,"loadselectedlearned")))
                open_recovery_directory();
            if(!process.running())start();
            TextRequest in(line);
            std::string_view op;
            if(!typed&&!too_long&&in.next(op)&&op=="memoryprofile"&&in.tail().empty()){
                process.send("M");
                auto profile=process.receive();
                if(profile.empty()||profile.back()!='}')throw std::runtime_error("invalid GMP memory profile");
                profile.pop_back();
                std::ostringstream result;
                result<<profile<<",\"recovery_journal\":"<<journal.bytes()
                      <<",\"supervisor_ids\":"<<identities.retained_bytes()<<'}';
                publish_text(result.str());
                return true;
            }
            if(typed){
                std::string request(1,'V');
                append_id(request,request_budget());
                request.append(line);
                process.send(request);
            }else{
                const auto request=pack('Q',{line,too_long?"1":"0",std::to_string(request_budget())});
                submitted_save=is_worker_operation(line,"save")||is_worker_operation(line,"servicecheckpoint");
                process.send(request);
            }
            return receive(typed);
        }catch(const std::exception& e){
            process.stop();
            std::string message=e.what();
            if(submitted_save)message+="; the SQLite save may have committed";
            publish_text(response_error(message,recovery_error_kind(e)));
            return false;
        }
    }

    void answer_block(const std::vector<std::string_view>& rows,bool first_output){
        answer_rows(rows.size(),first_output,false,[&](std::size_t remaining,std::size_t row){
            return d0::worker::pack_block(remaining,rows,row);
        });
    }

    void answer_compiler_batch(const CompilerBatch& batch){
        answer_rows(batch.header.count,true,true,[&](std::size_t remaining,std::size_t row){
            return batch.request(remaining,row);
        });
    }
};

static std::size_t evaluation_block_size(std::string_view header){
    TextRequest command(header);
    if(token(command)!="applymany")throw std::invalid_argument("invalid evaluation block header");
    const auto count=size(command);
    end(command);
    if(count>d0::worker::block_lines)throw std::length_error("worker block row limit exceeded");
    return count;
}

template<class ReadRow,class PublishRow,class RunBlock>
static void evaluation_block(std::size_t count,ReadRow read,PublishRow publish,RunBlock run_block){
    std::vector<std::string> rows(count);
    std::vector<std::string_view> block;
    block.reserve(count);
    bool first_output=true;
    const auto emit=[&]{
        if(block.empty())return;
        run_block(block,first_output);
        first_output=false;
        block.clear();
    };
    std::size_t left=d0::worker::block_bytes;
    for(auto& row:rows){
        bool overflow=false;
        const char* error=nullptr;
        if(!read(row,overflow,left))error="incomplete evaluation block";
        else if(overflow)error="worker block byte limit exceeded";
        else{
            left-=row.size();
            if(!evaluation_row(row))error="expected applyl0 or evaluatel0 in block";
        }
        if(error){
            emit();
            publish(response_error(error));
            std::cout.flush();
            first_output=false;
        }else block.push_back(row);
    }
    emit();
}

static bool read_compiler_frame(std::string& frame,const RequestBudget& budget){
    std::array<char,4> head;
    if(!std::cin.read(head.data(),head.size())){
        if(std::cin.eof()&&!std::cin.gcount())return false;
        throw std::runtime_error("incomplete compiler frame header");
    }
    const auto length=d0::worker::read_size(head.data());
    if(!length)throw std::invalid_argument("empty compiler frame");
    if(length>(budget.enabled?RequestBudget::max_tagged_request:compiler_frame_limit))
        throw std::length_error("compiler request frame limit exceeded");
    if(length>d0::worker::block_bytes&&std::cin.peek()=='B')
        throw std::length_error("compiler binary block byte limit exceeded");
    frame.resize(length);
    if(!std::cin.read(frame.data(),static_cast<std::streamsize>(length)))
        throw std::runtime_error("incomplete compiler frame body");
    return true;
}

static int run_compiler_wire(TechnicalSession& session,const RequestBudget& budget){
#ifdef _WIN32
    if(_setmode(_fileno(stdin),_O_BINARY)==-1||_setmode(_fileno(stdout),_O_BINARY)==-1)
        throw std::runtime_error("cannot set binary compiler streams");
#endif
    session.enable_compiler_wire();
    const auto publish=[&](std::string_view reply){session.publish_text(reply);};
    const auto run_block=[&](const std::vector<std::string_view>& rows,bool first){session.answer_block(rows,first);};
    bool batch_enabled=false,projection_enabled=false;
    std::string frame;
    while(read_compiler_frame(frame,budget)){
        const char tag=frame.front();
        std::string_view payload(frame);
        payload.remove_prefix(1);
        if(tag=='U'||tag=='L'||(tag=='P'&&projection_enabled))session.answer(frame,false,true);
        else if(tag=='B'&&batch_enabled)session.answer_compiler_batch(CompilerBatch(payload));
        else if(tag=='M'){
            constexpr auto maximum=d0::worker::block_bytes+d0::worker::block_lines+128;
            if(payload.size()>maximum)throw std::length_error("worker block byte limit exceeded");
            const auto line_end=payload.find('\n');
            const auto count=evaluation_block_size(payload.substr(0,line_end));
            if(line_end==payload.npos)payload={};
            else payload.remove_prefix(line_end+1);
            const auto actual=std::count(payload.begin(),payload.end(),'\n')+
                (!payload.empty()&&payload.back()!='\n');
            if(static_cast<std::size_t>(actual)>count)throw std::invalid_argument("extra compiler block rows");
            if(!count)publish("{\"applymany\":true}");
            else evaluation_block(count,[&](std::string& row,bool& overflow,std::size_t left){
                if(payload.empty())return false;
                const auto end=payload.find('\n');
                const auto body=payload.substr(0,end);
                overflow=body.size()>left;
                if(!overflow)row.assign(body);
                if(end==payload.npos)payload={};
                else payload.remove_prefix(end+1);
                return true;
            },publish,run_block);
        }else if(tag=='T'){
            try{
                if(payload.find('\n')!=payload.npos)throw std::invalid_argument("expected a single compiler command");
                if(payload=="compilerbatch 1"){
                    batch_enabled=true;
                    publish("{\"compilerbatch\":1}");
                }else if(payload=="compilerproject 1"){
                    projection_enabled=true;
                    publish("{\"compilerproject\":1}");
                }else if(is_worker_operation(payload,"applymany")){
                    if(evaluation_block_size(payload))throw std::invalid_argument("expected a compiler block frame");
                    publish("{\"applymany\":true}");
                }else session.answer(payload);
            }catch(const std::exception& error){publish(response_error(error.what()));}
        }else publish(response_error("unknown compiler frame"));
        std::cout.flush();
        if(frame.capacity()>64*1024)std::string{}.swap(frame);
    }
    return 0;
}

static bool console_default(std::string_view executable){
#ifdef D0_INTERACTIVE_DEFAULT
    (void)executable;
    return true;
#else
    const auto separator=executable.find_last_of("/\\");
    if(separator!=executable.npos)executable.remove_prefix(separator+1);
    return executable=="console.exe"||executable=="console";
#endif
}

static int run_console_cli(int argc,char** argv,bool public_console,bool tty){
    const auto usage=[public_console]{
        if(public_console)std::cerr<<"usage: console [-D0 | -L0] [--db PATH] [--batch FILE]\n";
        else std::cerr<<"usage: d0 [--interactive] [-D0 | -L0] [--db PATH]\n";
        return 2;
    };
    std::string_view db_name,batch_name;
    auto mode=d0::console::Mode::canonical;
    bool interactive=false;
    for(int i=1;i<argc;++i){
        const std::string_view arg=argv[i];
        if(!public_console&&arg=="--interactive"&&!interactive){
            interactive=true;
            continue;
        }
        if(const auto selected=d0::console::parse_mode(arg)){
            if(mode!=d0::console::Mode::canonical)return usage();
            mode=*selected;
            continue;
        }
        const auto assignment=arg.find('=');
        const auto option=arg.substr(0,assignment);
        auto* target=option=="--db"?&db_name:
            public_console&&option=="--batch"?&batch_name:nullptr;
        if(!target||!target->empty())return usage();
        if(assignment==arg.npos){
            if(++i==argc)return usage();
            const std::string_view value=argv[i];
            if((public_console&&value.substr(0,2)=="--")||d0::console::parse_mode(value))return usage();
            *target=value;
        }else{
            *target=arg.substr(assignment+1);
        }
        if(target->empty())return usage();
    }
    std::string path;
    try{if(!db_name.empty())path=std::filesystem::u8path(db_name.begin(),db_name.end()).u8string();}
    catch(const std::exception& error){std::cerr<<"SQLite: "<<error.what()<<'\n';return 2;}
    if(batch_name.empty())return d0::console::run_recovered(argv[0],path,tty,nullptr,mode);
    std::ifstream input;
    std::filesystem::path batch_path;
    try{
        batch_path=std::filesystem::u8path(batch_name.begin(),batch_name.end());
        input.open(batch_path,std::ios::binary);
    }
    catch(const std::exception& error){std::cerr<<"Batch file: "<<error.what()<<'\n';return 1;}
    if(!input){std::cerr<<"Cannot open batch file: "<<batch_name<<'\n';return 1;}
    std::error_code file_type_error;
    d0::console::BatchInput batch{input,true,std::filesystem::is_regular_file(batch_path,file_type_error)};
    return d0::console::run_recovered(argv[0],path,false,&batch,mode);
}

static int frontend(int argc,char** argv){
    std::ios::sync_with_stdio(false);std::cin.tie(nullptr);
    if(argc==2&&(std::string_view(argv[1])=="--pid-technical-worker"||
                 std::string_view(argv[1])=="--pid-console-worker")){
        try{
            d0::worker::prepare_process();
            return std::string_view(argv[1])=="--pid-technical-worker"?
                technical_worker():d0::console::run_worker();
        }catch(const std::bad_alloc&){d0::worker::allocation_failed();}
        catch(const std::exception& e){std::cerr<<"GMP worker: "<<e.what()<<'\n';return 1;}
    }
    const bool tty=d0::console::terminal();
    if(argc>0&&console_default(argv[0]))return run_console_cli(argc,argv,true,tty);
    if(argc==1&&tty)return d0::console::run_recovered(argv[0],{},tty);
    if(argc>1&&(std::string_view(argv[1])=="--interactive"||std::string_view(argv[1])=="--db"||
               d0::console::parse_mode(argv[1])))
        return run_console_cli(argc,argv,false,tty);
    RequestBudget budget;
    int argument;
    try { argument=read_budget(argc,argv,budget); }
    catch (const std::exception& error) {
        error_json(std::cout,error.what());
        std::cout<<'\n';
        return 1;
    }
    std::optional<d0::Engine> engine;
    std::optional<TechnicalSession> session;
    if(budget.supervised)session.emplace(argv[0],budget);
    else engine.emplace();
    ResponseBuffer buffer;
    std::ostream response(&buffer);
    response.exceptions(std::ios::badbit | std::ios::failbit);
    const auto answer=[&](const std::string& line,bool too_long){
        if(session)return session->answer(too_long?std::string_view{}:std::string_view(line),too_long);
        const bool ok=respond(*engine,line,buffer,response,budget,too_long);
        buffer.publish(std::cout);
        return ok;
    };
    if (argument < argc && !(argument+1==argc && std::string_view(argv[argument])=="--batch")) {
        std::string line;
        for (int i=argument;i<argc;++i) {
            if (i>argument) line+=' ';
            line += argv[i];
            if (budget.enabled && line.size()>RequestBudget::max_line) break;
        }
        return answer(line,false) ? 0 : 1;
    }
    std::string line;
    bool too_long=false;
    RequestLines requests(std::cin);
    // A compiler client sends its first binary frame only after reading this acknowledgement.
    bool can_negotiate=session&&argument+1==argc&&std::string_view(argv[argument])=="--batch";
    while (budget.enabled?requests.read(line,too_long):requests.read_unlimited(line)) {
        if(std::exchange(can_negotiate,false)&&!too_long&&(line=="compilerwire 1"||line=="compilerwire 1\r")){
            std::cout<<"{\"compilerwire\":1}\n"<<std::flush;
            try{return run_compiler_wire(*session,budget);}
            catch(const std::exception& error){std::cerr<<"GMP compiler wire: "<<error.what()<<'\n';return 1;}
        }
        if (too_long) {
            std::cout<<response_error("request byte limit exceeded")<<'\n'<<std::flush;
            continue;
        }
        if (line.find_first_not_of(" \t\r") == std::string::npos) continue;
        if(is_worker_operation(line,"applymany")){
            std::size_t count=0;
            try{count=evaluation_block_size(line);}
            catch(const std::exception& error){
                std::cout<<response_error(error.what())<<'\n'<<std::flush;
                continue;
            }
            if(!count){std::cout<<"{\"applymany\":true}\n"<<std::flush;continue;}
            const auto run_block=[&](const std::vector<std::string_view>& rows,bool first_output){
                if(session)session->answer_block(rows,first_output);
                else{
                    for(const auto row:rows){
                        respond(*engine,row,buffer,response,budget);
                        buffer.publish(std::cout);
                        if(first_output)std::cout.flush();
                        first_output=false;
                    }
                }
            };
            evaluation_block(count,[&](std::string& row,bool& overflow,std::size_t left){
                return requests.read(row,overflow,left);
            },[](std::string_view reply){std::cout<<reply<<'\n';},run_block);
        }else answer(line,too_long);
        std::cout.flush();
        if (line.capacity()>64*1024) std::string{}.swap(line);
    }
    return 0;
}

#ifdef _WIN32
int wmain(int argc,wchar_t** argv){
    std::vector<std::string> arguments;
    std::vector<char*> encoded;
    arguments.reserve(argc);
    encoded.reserve(argc+1);
    try{
        for(int i=0;i<argc;++i)arguments.push_back(d0::worker::utf8(argv[i]));
        for(auto& argument:arguments)encoded.push_back(argument.data());
        encoded.push_back(nullptr);
        return frontend(argc,encoded.data());
    }catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
}
#else
int main(int argc,char** argv){return frontend(argc,argv);}
#endif
