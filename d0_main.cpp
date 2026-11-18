#include "d0.hpp"
#include "console.hpp"
#include <charconv>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <streambuf>
#include <string>
#include <string_view>
#include <utility>

using d0::Z;
static std::size_t index(std::string_view s) {
    if (!s.empty() && s.front() == '+') s.remove_prefix(1);
    if (s.empty() || s.front() == '-')
        throw std::invalid_argument("expected nonnegative index");
    std::size_t value = 0;
    const auto result = std::from_chars(s.data(), s.data() + s.size(), value);
    if (result.ec == std::errc::result_out_of_range)
        throw std::out_of_range("index too large");
    if (result.ec != std::errc{} || result.ptr != s.data() + s.size())
        throw std::invalid_argument("expected nonnegative index");
    return value;
}
static std::string token(std::istringstream& in) {std::string s;if(!(in>>s))throw std::invalid_argument("missing argument");return s;}
static Z number(std::istringstream& in){return Z(token(in));}
static std::size_t size(std::istringstream& in){return index(token(in));}
static void end(std::istringstream& in){std::string extra;if(in>>extra)throw std::invalid_argument("extra argument");}
static void vector_json(std::ostream& response,const d0::Vector& v){response<<'[';for(std::size_t i=0;i<v.size();++i){if(i)response<<',';response<<v[i].str();}response<<']';}
static void indices_json(std::ostream& response,const std::vector<std::size_t>& v){response<<'[';for(std::size_t i=0;i<v.size();++i){if(i)response<<',';response<<v[i];}response<<']';}
static void matrix_json(std::ostream& response,const d0::Matrix& m){response<<'[';for(std::size_t i=0;i<m.n;++i){if(i)response<<',';response<<'[';for(std::size_t j=0;j<m.n;++j){if(j)response<<',';response<<m.a[i*m.n+j].str();}response<<']';}response<<']';}
static void prepared_json(std::ostream& response,const d0::Prepared& p){response<<"{\"id\":"<<p.id<<",\"guarded\":"<<(p.guarded?"true":"false")<<",\"width\":"<<p.width<<",\"active\":";indices_json(response,p.active);response<<",\"matrix_id\":"<<p.matrix_id<<",\"support_id\":"<<p.support_id<<",\"matrix\":";matrix_json(response,p.matrix);response<<",\"support\":";vector_json(response,p.support);response<<'}';}
static void row_json(std::ostream& response,const pid_row& row){response<<'[';for(unsigned role=0;role<3;++role){if(role)response<<',';response<<'[';for(unsigned i=0;i<row.size[role];++i){if(i)response<<',';response<<row.variable[role][i];}response<<']';}response<<']';}
static void analysis_json(std::ostream& response,const d0::Analysis& a,const d0::ChildAnalysis* child=nullptr){
    response<<"{\"id\":"<<a.id<<",\"width\":"<<a.width<<",\"complete\":"<<(a.complete?"true":"false")<<",\"available\":"<<(a.available?"true":"false")<<",\"readonly\":";indices_json(response,a.readonly);response<<",\"parts\":[";
    for(std::size_t i=0;i<a.components.size();++i){if(i)response<<',';const auto& p=a.components[i];const auto* family=p.family==d0::Family::pending_call?"call":p.family==d0::Family::pending_delta?"delta":"D0";response<<"{\"word_id\":"<<p.word_id<<",\"prepared_id\":";if(p.prepared_id==static_cast<std::size_t>(-1))response<<"null";else response<<p.prepared_id;response<<",\"family\":\""<<family<<"\",\"guarded\":"<<(p.family==d0::Family::guarded?"true":"false")<<",\"supported\":"<<(p.supported?"true":"false")<<",\"nonrenewable\":"<<(p.nonrenewable?"true":"false")<<",\"finitely_replenished\":"<<(p.finitely_replenished?"true":"false")<<",\"deltas\":"<<p.deltas<<",\"calls\":"<<p.calls<<",\"direct_calls\":"<<p.direct_calls<<",\"map\":";indices_json(response,p.map);response<<",\"owned\":";indices_json(response,p.owned);response<<",\"parameters\":";indices_json(response,p.parameters);response<<",\"owned_local\":";indices_json(response,p.owned_local);response<<",\"parameters_local\":";indices_json(response,p.parameters_local);response<<'}';}
    response<<']';if(child){response<<",\"map\":";indices_json(response,child->map);response<<",\"header\":";row_json(response,child->header);}response<<'}';
}
static void projection_json(std::ostream& response,const d0::Projection& out,bool evaluated=false,const Z* first=nullptr,bool terminated=false){response<<"{\"width\":"<<out.width<<",\"steps\":"<<out.steps.str()<<",\"complete\":"<<(out.complete?"true":"false")<<",\"indices\":";indices_json(response,out.indices);response<<",\"values\":";vector_json(response,out.values);if(evaluated){response<<",\"terminated\":"<<(terminated?"true":"false")<<",\"first_zero\":";if(first)response<<first->str();else response<<"null";}response<<'}';}
static d0::Vector values(std::istringstream& in){auto n=size(in);d0::Vector v;v.reserve(n);for(std::size_t i=0;i<n;++i)v.push_back(number(in));return v;}
static void error_json(std::ostream& response,const std::string& message){response<<"{\"error\":\"";for(char c:message){if(c=='"'||c=='\\')response<<'\\';if(static_cast<unsigned char>(c)<32)response<<' ';else response<<c;}response<<"\"}";}
static pid_limits limits_from(std::istringstream& in,std::string bound){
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
static void run(d0::Engine& engine,const std::string& line,std::ostream& response){
    std::istringstream in(line);auto op=token(in);
    if(op=="cook"||op=="analyze"){
        auto pid=number(in);pid_limits limits{};std::string bound;
        if(in>>bound)limits=limits_from(in,std::move(bound));
        end(in);if(op=="cook")prepared_json(response,engine.cook(pid.v,&limits));else analysis_json(response,engine.analyze(pid.v,&limits));
    }else if(op=="analysis"){
        auto id=size(in);end(in);analysis_json(response,engine.describe_analysis(id));
    }else if(op=="hierarchyworkers"){
        auto workers=size(in);end(in);engine.set_hierarchy_workers(workers);
        response<<"{\"workers\":"<<workers<<'}';
    }else if(op=="child"){
        auto id=size(in),part=size(in),call=size(in);end(in);auto child=engine.child(id,part,call);analysis_json(response,child.analysis,&child);
    }else if(op=="preparechildren"){
        const auto id=size(in),max_links=size(in);end(in);
        const auto prepared=engine.prepare_children(id,max_links);
        response<<"{\"prepared\":"<<prepared<<'}';
    }else if(op=="applyd0"||op=="applyl0"||op=="applyknown"){
        auto id=size(in);auto t=number(in);auto v=values(in);end(in);if(op=="applyl0"){auto out=engine.apply_analyzed(id,v,t.v);response<<"{\"values\":";vector_json(response,out);response<<'}';}else projection_json(response,op=="applyd0"?engine.apply_d0(id,v,t.v):engine.apply_known(id,v,t.v));
    }else if(op=="deltaprofile"){
        auto word=size(in);end(in);auto projection=engine.finite_delta_projection(word);response<<"{\"eligible\":"<<(!projection.empty()?"true":"false")<<",\"finite\":";indices_json(response,engine.finite_delta_rows(word));response<<",\"projection\":";indices_json(response,projection);response<<'}';
    }else if(op=="benchanalyze"){
        auto pid=number(in);auto repetitions=size(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");pid_limits limits={{0,0,0,0},1u<<PID_DEPTH};std::chrono::nanoseconds elapsed(0);std::size_t width=0;for(std::size_t i=0;i<repetitions;++i){d0::Engine fresh;const auto start=std::chrono::steady_clock::now();auto analysis=fresh.analyze(pid.v,&limits);const auto finish=std::chrono::steady_clock::now();elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start);width=analysis.width;}response<<"{\"width\":"<<width<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed.count()<<",\"ns_per_analyze\":"<<std::setprecision(17)<<static_cast<double>(elapsed.count())/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchfirstl0"){
        auto pid=number(in);auto t=number(in);auto stop=size(in),repetitions=size(in);auto v=values(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");pid_limits limits={{0,0,0,0},1u<<PID_DEPTH};std::chrono::nanoseconds apply_elapsed(0),zero_elapsed(0);d0::Vector result;Z step;bool found=false;
        for(std::size_t i=0;i<repetitions;++i){
            {d0::Engine fresh;const auto a=fresh.analyze(pid.v,&limits);const auto start=std::chrono::steady_clock::now();result=fresh.apply_analyzed(a.id,v,t.v);const auto finish=std::chrono::steady_clock::now();apply_elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start);}
            {d0::Engine fresh;const auto a=fresh.analyze(pid.v,&limits);const auto start=std::chrono::steady_clock::now();found=fresh.first_zero_known(a.id,v,stop,step);const auto finish=std::chrono::steady_clock::now();zero_elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start);}
        }
        response<<"{\"values\":";vector_json(response,result);response<<",\"step\":";if(found)response<<step.str();else response<<"null";response<<",\"repetitions\":"<<repetitions<<",\"ns_per_first_apply\":"<<std::setprecision(17)<<static_cast<double>(apply_elapsed.count())/static_cast<double>(repetitions)<<",\"ns_per_first_zero\":"<<static_cast<double>(zero_elapsed.count())/static_cast<double>(repetitions)<<'}';
    }else if(op=="supplyfinite"){
        auto word=size(in),variable=size(in);end(in);response<<"{\"finite\":"<<(engine.supply_finite(word,variable)?"true":"false")<<'}';
    }else if(op=="activitysupply"){
        auto word=size(in);auto mask=number(in);auto variable=size(in);end(in);auto out=engine.activity_supply(word,mask.v,variable);response<<"{\"infinite\":"<<(out.infinite?"true":"false")<<",\"supply\":["<<out.pass.str()<<',';if(out.pc==static_cast<std::size_t>(-1))response<<-1;else response<<out.pc;response<<"]}";
    }else if(op=="activitycycle"){
        auto word=size(in);auto mask=number(in);end(in);auto out=engine.activity_cycle(word,mask.v);response<<"{\"activity\":"<<out.str()<<'}';
    }else if(op=="activityfinite"){
        auto word=size(in);end(in);response<<"{\"finite\":";indices_json(response,engine.finite_activity_rows(word));response<<'}';
    }else if(op=="lastsupply"){
        auto word=size(in);auto mask=number(in);auto variable=size(in);end(in);Z pass;std::size_t pc=0;auto found=engine.last_supply(word,mask.v,variable,pass,pc);response<<"{\"supply\":["<<pass.str()<<',';if(found)response<<pc;else response<<-1;response<<"]}";
    }else if(op=="firstevent"||op=="finiteevent"){
        auto word=size(in);auto mask=number(in);Z horizon,delay;std::string limit;bool bounded=static_cast<bool>(in>>limit);if(bounded)horizon=Z(limit);end(in);std::size_t pc=0;auto found=op=="firstevent"?engine.first_event(word,mask.v,delay,pc,bounded?horizon.v:nullptr):engine.finite_event(word,mask.v,delay,pc,bounded?horizon.v:nullptr);response<<"{\"event\":";if(found)response<<'['<<delay.str()<<','<<pc<<']';else response<<"null";response<<'}';
    }else if(op=="firstzerountil"){
        auto id=size(in);auto horizon=number(in);auto variable=size(in);auto v=values(in);end(in);
        auto result=engine.first_zero_known_until(id,v,horizon.v,variable);
        const char* status=result.status==d0::BoundedStatus::found?"FOUND":
                           result.status==d0::BoundedStatus::never?"NEVER":"UP_TO";
        response<<"{\"status\":\""<<status<<"\",\"steps\":"<<result.steps.str()<<'}';
    }else if(op=="firstzeroglobal"){
        auto id=size(in),variable=size(in);auto v=values(in);end(in);auto result=engine.first_zero_global(id,v,variable);
        if(!result)response<<"{\"status\":\"UNAVAILABLE\"}";
        else response<<"{\"status\":\""<<(result->status==d0::BoundedStatus::found?"FOUND":"NEVER")<<"\",\"steps\":"<<result->steps.str()<<'}';
    }else if(op=="firstzeroknown"){
        auto id=size(in),variable=size(in);auto v=values(in);end(in);Z step;auto found=engine.first_zero_known(id,v,variable,step);response<<"{\"step\":";if(found)response<<step.str();else response<<"null";response<<'}';
    }else if(op=="firstzerol0"){
        auto id=size(in);auto mask=number(in);auto variable=size(in);end(in);std::size_t step=0;auto exists=engine.first_zero_analyzed(id,mask.v,variable,step);response<<"{\"step\":";if(exists)response<<step;else response<<"null";response<<'}';
    }else if(op=="maskl0"){
        auto id=size(in);auto mask=number(in);auto t=number(in);end(in);auto out=engine.mask_after_analyzed(id,mask.v,t.v);response<<"{\"mask\":"<<out.str()<<'}';
    }else if(op=="evaluatel0"){
        auto id=size(in);auto t=number(in);auto stop=size(in);auto v=values(in);end(in);auto out=engine.evaluate_analyzed(id,v,t.v,stop);response<<"{\"values\":";vector_json(response,out.values);response<<",\"steps\":"<<out.steps.str()<<",\"terminated\":"<<(out.terminated?"true":"false")<<",\"first_zero\":";if(out.has_first_zero)response<<out.first_zero.str();else response<<"null";response<<'}';
    }else if(op=="evaluateknown"){
        auto id=size(in);auto t=number(in);auto stop=size(in);auto v=values(in);end(in);auto out=engine.evaluate_known(id,v,t.v,stop);projection_json(response,out.projection,true,out.has_first_zero?&out.first_zero:nullptr,out.terminated);
    }else if(op=="matrix"){
        d0::Matrix m;m.n=size(in);if(m.n && m.n>std::numeric_limits<std::size_t>::max()/m.n)throw std::length_error("matrix dimension overflow");m.a.reserve(m.n*m.n);for(std::size_t i=0;i<m.n*m.n;++i)m.a.push_back(number(in));end(in);prepared_json(response,engine.from_matrix(m));
    }else if(op=="apply"){
        auto id=size(in);auto t=number(in);auto v=values(in);end(in);auto out=engine.apply(id,v,t.v);response<<"{\"values\":";vector_json(response,out);response<<'}';
    }else if(op=="benchl0"||op=="benchd0"||op=="benchknown"){
        auto id=size(in);auto t=number(in);auto repetitions=size(in);auto v=values(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");d0::Vector result;d0::Projection projection;if(op=="benchl0")result=engine.apply_analyzed(id,v,t.v);else projection=op=="benchd0"?engine.apply_d0(id,v,t.v):engine.apply_known(id,v,t.v);
        const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i){if(op=="benchl0")result=engine.apply_analyzed(id,v,t.v);else projection=op=="benchd0"?engine.apply_d0(id,v,t.v):engine.apply_known(id,v,t.v);}const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();
        response<<"{\"values\":";vector_json(response,op=="benchl0"?result:projection.values);if(op!="benchl0"){response<<",\"indices\":";indices_json(response,projection.indices);}response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_apply\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchlastsupply"){
        auto word=size(in);auto mask=number(in);auto variable=size(in),repetitions=size(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");Z pass;std::size_t pc=0;auto found=engine.last_supply(word,mask.v,variable,pass,pc);const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)found=engine.last_supply(word,mask.v,variable,pass,pc);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();response<<"{\"supply\":["<<pass.str()<<',';if(found)response<<pc;else response<<-1;response<<"],\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_query\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchfirstevent"){
        auto word=size(in);auto mask=number(in);auto repetitions=size(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");Z delay;std::size_t pc=0;auto found=engine.first_event(word,mask.v,delay,pc);const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)found=engine.first_event(word,mask.v,delay,pc);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();response<<"{\"event\":";if(found)response<<'['<<delay.str()<<','<<pc<<']';else response<<"null";response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_query\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchfirstzeroknown"){
        auto id=size(in),variable=size(in),repetitions=size(in);auto v=values(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");Z step;auto found=engine.first_zero_known(id,v,variable,step);const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)found=engine.first_zero_known(id,v,variable,step);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();response<<"{\"step\":";if(found)response<<step.str();else response<<"null";response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_query\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="bench"){
        auto id=size(in);auto t=number(in);auto repetitions=size(in);auto v=values(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");auto out=engine.apply(id,v,t.v);
        const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)out=engine.apply(id,v,t.v);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();
        response<<"{\"values\":";vector_json(response,out);response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_apply\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="evaluate"){
        auto id=size(in);auto t=number(in);auto stop=size(in);auto v=values(in);end(in);auto r=engine.evaluate_exact(id,v,t.v,stop);response<<"{\"values\":";vector_json(response,r.values);response<<",\"steps\":"<<r.steps.str()<<",\"terminated\":"<<(r.terminated?"true":"false")<<",\"first_zero\":";if(r.has_first_zero)response<<r.first_zero.str();else response<<"null";response<<'}';
    }else if(op=="matrixfor"){
        auto id=size(in);auto mask=number(in);end(in);auto m=engine.matrix_for(id,mask.v);response<<"{\"matrix\":";matrix_json(response,m);response<<'}';
    }else if(op=="powerfor"){
        auto id=size(in);auto mask=number(in);auto t=number(in);end(in);auto m=engine.power_for(id,mask.v,t.v);response<<"{\"matrix\":";matrix_json(response,m);response<<'}';
    }else if(op=="describe"){
        auto id=size(in);end(in);prepared_json(response,engine.describe(id));
    }else if(op=="power"){
        auto id=size(in);auto t=number(in);end(in);auto m=engine.power(id,t.v);response<<"{\"matrix\":";matrix_json(response,m);response<<'}';
    }else if(op=="benchpower"){
        auto id=size(in);auto t=number(in);auto repetitions=size(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");const auto descriptor=engine.describe(id);if(descriptor.guarded)throw std::invalid_argument("guarded power requires an input mask");const auto matrix=descriptor.matrix;d0::Matrix out;long long elapsed=0;
        for(std::size_t i=0;i<repetitions;++i){d0::Engine fresh;const auto prepared=fresh.from_matrix(matrix);const auto start=std::chrono::steady_clock::now();out=fresh.power(prepared.id,t.v);const auto finish=std::chrono::steady_clock::now();elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();}
        response<<"{\"matrix\":";matrix_json(response,out);response<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_power\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="initial"||op=="cycle"){
        auto id=size(in);auto mask=number(in);end(in);auto m=op=="initial"?engine.initial_matrix(id,mask.v):engine.cycle_matrix(id,mask.v);response<<"{\"matrix\":";matrix_json(response,m);response<<'}';
    }else if(op=="trajectory"){
        auto id=size(in);auto mask=number(in);end(in);auto r=engine.trajectory(id,mask.v);response<<"{\"states\":";vector_json(response,r.states);response<<",\"prefix\":[";for(std::size_t i=0;i<r.prefix;++i){if(i)response<<',';response<<r.states[i].str();}response<<"],\"cycle\":";vector_json(response,r.cycle);response<<",\"phase\":"<<r.phase<<'}';
    }else if(op=="mask"){
        auto id=size(in);auto mask=number(in);auto t=number(in);end(in);auto out=engine.mask_after(id,mask.v,t.v);response<<"{\"mask\":"<<out.str()<<'}';
    }else if(op=="firstzero"){
        auto id=size(in);auto mask=number(in);auto var=size(in);end(in);Z step;bool exists=engine.first_zero_exact(id,mask.v,var,step);response<<"{\"step\":";if(exists)response<<step.str();else response<<"null";response<<'}';
    }else if(op=="save"||op=="load"||op=="loadselected"||op=="loadselectedlearned"){
        std::vector<d0::ProgramRequest> requests;
        const bool selected=op=="loadselected"||op=="loadselectedlearned";
        if(selected){
            const auto count=size(in);
            for(std::size_t i=0;i<count;++i){auto pid=number(in);auto limits=limits_from(in,token(in));requests.push_back({std::move(pid),limits});}
        }
        std::string path;std::getline(in>>std::ws,path);const auto last=path.find_last_not_of(" \t\r\n");if(last==std::string::npos)throw std::invalid_argument("missing database path");path.resize(last+1);if(path.front()=='"'){if(path.size()<2||path.back()!='"')throw std::invalid_argument("invalid quoted database path");path=path.substr(1,path.size()-2);}if(path.empty())throw std::invalid_argument("missing database path");
        if(op=="save"){engine.save(path);response<<"{\"saved\":true}";}
        else if(selected){
            const auto loaded=engine.load_selected(path,requests,op=="loadselectedlearned");
            response<<"{\"loaded\":"<<loaded<<'}';
        }
        else{engine.load(path);response<<"{\"loaded\":true,\"handles\":"<<engine.stats().handles<<'}';}
    }else if(op=="stats"){
        end(in);auto s=engine.stats();response<<"{\"handles\":"<<s.handles<<",\"matrices\":"<<s.matrices<<",\"supports\":"<<s.supports<<",\"nodes\":"<<s.nodes<<",\"successor_computations\":"<<s.successor_computations<<",\"matrix_products\":"<<s.matrix_products<<",\"power_hits\":"<<s.power_hits<<",\"power_misses\":"<<s.power_misses<<",\"compiles\":"<<s.compiles<<",\"cook_hits\":"<<s.cook_hits<<",\"guarded_programs\":"<<s.guarded_programs<<",\"symbolic_states\":"<<s.symbolic_states<<",\"symbolic_advances\":"<<s.symbolic_advances<<",\"words\":"<<s.words<<",\"recipes\":"<<s.recipes<<",\"analyses\":"<<s.analyses<<",\"analysis_hits\":"<<s.analysis_hits<<",\"word_hits\":"<<s.word_hits<<",\"word_compiles\":"<<s.word_compiles<<",\"child_analyses\":"<<s.child_analyses<<",\"child_hits\":"<<s.child_hits<<",\"child_body_hits\":"<<s.child_body_hits<<",\"event_plans\":"<<s.event_plans<<",\"event_searches\":"<<s.event_searches<<",\"event_hits\":"<<s.event_hits<<",\"observations\":"<<s.observations<<",\"observation_hits\":"<<s.observation_hits<<",\"event_cache_hits\":"<<s.event_cache_hits<<",\"nonrenewable\":"<<s.event_plans<<",\"event_observations\":"<<s.observations<<",\"finite_plans\":"<<s.finite_plans<<",\"finite_hits\":"<<s.finite_hits<<",\"finite_observations\":"<<s.finite_observations<<",\"finite_links\":"<<s.finite_links<<",\"finite_prefixes\":"<<s.finite_prefixes<<",\"finite_supplies\":"<<s.finite_supplies<<",\"transient_plans\":"<<s.transient_plans<<",\"transient_rows\":"<<s.transient_rows<<",\"finite_fusions\":"<<s.finite_fusions<<",\"finite_zeros\":"<<s.finite_zeros<<",\"gather_graphs\":"<<s.gather_graphs<<",\"finite_delta_plans\":"<<s.finite_delta_plans<<",\"finite_delta_hits\":"<<s.finite_delta_hits<<",\"finite_delta_observations\":"<<s.finite_delta_observations<<",\"finite_delta_projections\":"<<s.finite_delta_projections<<",\"finite_delta_operators\":"<<s.finite_delta_operators<<",\"finite_delta_endpoints\":"<<s.finite_delta_endpoints<<",\"resources\":"<<s.resources<<",\"resource_nodes\":"<<s.resource_nodes<<",\"resource_operators\":"<<s.resource_operators<<",\"reductions\":"<<s.reductions<<",\"reduction_modes\":"<<s.reduction_modes<<",\"generic_plans\":"<<s.generic_plans<<",\"generic_regions\":"<<s.generic_regions<<",\"generic_cache_bytes\":"<<s.generic_cache_bytes<<",\"generic_ledger_nodes\":"<<s.generic_ledger_nodes<<",\"generic_ledger_bytes\":"<<s.generic_ledger_bytes<<",\"dynamic_queries\":"<<s.dynamic_queries<<",\"dynamic_jumps\":"<<s.dynamic_jumps<<",\"dynamic_proofs\":"<<s.dynamic_proofs<<'}';
    }else throw std::invalid_argument("unknown operation");
}
// Keep exceptions local to one response. Small lines reuse their storage.
class ResponseBuffer final : public std::streambuf {
    std::string data;

    std::streamsize xsputn(const char* text, std::streamsize count) override {
        data.append(text, static_cast<std::size_t>(count));
        return count;
    }

    int_type overflow(int_type character) override {
        if (!traits_type::eq_int_type(character, traits_type::eof()))
            data.push_back(traits_type::to_char_type(character));
        return traits_type::not_eof(character);
    }

public:
    void clear() { data.clear(); }

    void publish(std::ostream& output) {
        output << data << '\n';
        if (data.capacity() > 64 * 1024) std::string{}.swap(data);
    }
};

static bool respond(d0::Engine& engine, const std::string& line,
                    ResponseBuffer& buffer, std::ostream& response) {
    buffer.clear();
    try {
        run(engine,line,response);
    } catch (const std::exception& error) {
        buffer.clear();
        response.clear();
        error_json(response,error.what());
        buffer.publish(std::cout);
        return false;
    }
    buffer.publish(std::cout);
    return true;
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
        if(public_console)std::cerr<<"usage: console [--db PATH] [--batch FILE]\n";
        else std::cerr<<"usage: d0 [--interactive] [--db PATH]\n";
        return 2;
    };
    std::string_view db_name,batch_name;
    bool interactive=false;
    for(int i=1;i<argc;++i){
        const std::string_view arg=argv[i];
        if(!public_console&&arg=="--interactive"&&!interactive){
            interactive=true;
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
            if(public_console&&value.substr(0,2)=="--")return usage();
            *target=value;
        }else{
            *target=arg.substr(assignment+1);
        }
        if(target->empty())return usage();
    }
    std::string path;
    try{if(!db_name.empty())path=std::filesystem::path(db_name).u8string();}
    catch(const std::exception& error){std::cerr<<"SQLite: "<<error.what()<<'\n';return 2;}
    if(batch_name.empty())return d0::console::run(path,tty);
    std::ifstream input;
    try{input.open(std::filesystem::path(batch_name),std::ios::binary);}
    catch(const std::exception& error){std::cerr<<"Batch file: "<<error.what()<<'\n';return 1;}
    if(!input){std::cerr<<"Cannot open batch file: "<<batch_name<<'\n';return 1;}
    d0::console::BatchInput batch{input};
    return d0::console::run(path,false,&batch);
}

int main(int argc,char** argv){
    std::ios::sync_with_stdio(false);std::cin.tie(nullptr);
    const bool tty=d0::console::terminal();
    if(argc>0&&console_default(argv[0]))return run_console_cli(argc,argv,true,tty);
    if(argc==1&&tty)return d0::console::run({},tty);
    if(argc>1&&(std::string_view(argv[1])=="--interactive"||std::string_view(argv[1])=="--db"))
        return run_console_cli(argc,argv,false,tty);
    d0::Engine engine;
    ResponseBuffer buffer;
    std::ostream response(&buffer);
    response.exceptions(std::ios::badbit | std::ios::failbit);
    if (argc > 1 && !(argc == 2 && std::string_view(argv[1]) == "--batch")) {
        std::string line;
        for (int i = 1; i < argc; ++i) {
            if (i > 1) line += ' ';
            line += argv[i];
        }
        return respond(engine,line,buffer,response) ? 0 : 1;
    }
    std::string line;
    while (std::getline(std::cin,line)) {
        if (line.find_first_not_of(" \t\r") == std::string::npos) continue;
        respond(engine,line,buffer,response);
        std::cout.flush();
    }
    return 0;
}
