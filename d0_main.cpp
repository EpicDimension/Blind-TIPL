#include "d0.hpp"
#include "console.hpp"
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>

using d0::Z;
static std::size_t index(const std::string& s) {
    std::size_t used=0;if(s.empty()||s[0]=='-')throw std::invalid_argument("expected nonnegative index");
    const auto v=std::stoull(s,&used);if(used!=s.size()||v>std::numeric_limits<std::size_t>::max())throw std::invalid_argument("index too large");return static_cast<std::size_t>(v);
}
static std::string token(std::istringstream& in) {std::string s;if(!(in>>s))throw std::invalid_argument("missing argument");return s;}
static Z number(std::istringstream& in){return Z(token(in));}
static std::size_t size(std::istringstream& in){return index(token(in));}
static void end(std::istringstream& in){std::string extra;if(in>>extra)throw std::invalid_argument("extra argument");}
static void vector_json(const d0::Vector& v){std::cout<<'[';for(std::size_t i=0;i<v.size();++i){if(i)std::cout<<',';std::cout<<v[i].str();}std::cout<<']';}
static void indices_json(const std::vector<std::size_t>& v){std::cout<<'[';for(std::size_t i=0;i<v.size();++i){if(i)std::cout<<',';std::cout<<v[i];}std::cout<<']';}
static void matrix_json(const d0::Matrix& m){std::cout<<'[';for(std::size_t i=0;i<m.n;++i){if(i)std::cout<<',';std::cout<<'[';for(std::size_t j=0;j<m.n;++j){if(j)std::cout<<',';std::cout<<m.a[i*m.n+j].str();}std::cout<<']';}std::cout<<']';}
static void prepared_json(const d0::Prepared& p){std::cout<<"{\"id\":"<<p.id<<",\"guarded\":"<<(p.guarded?"true":"false")<<",\"width\":"<<p.width<<",\"active\":";indices_json(p.active);std::cout<<",\"matrix_id\":"<<p.matrix_id<<",\"support_id\":"<<p.support_id<<",\"matrix\":";matrix_json(p.matrix);std::cout<<",\"support\":";vector_json(p.support);std::cout<<'}';}
static void row_json(const pid_row& row){std::cout<<'[';for(unsigned role=0;role<3;++role){if(role)std::cout<<',';std::cout<<'[';for(unsigned i=0;i<row.size[role];++i){if(i)std::cout<<',';std::cout<<row.variable[role][i];}std::cout<<']';}std::cout<<']';}
static void analysis_json(const d0::Analysis& a,const d0::ChildAnalysis* child=nullptr){
    std::cout<<"{\"id\":"<<a.id<<",\"width\":"<<a.width<<",\"complete\":"<<(a.complete?"true":"false")<<",\"available\":"<<(a.available?"true":"false")<<",\"readonly\":";indices_json(a.readonly);std::cout<<",\"parts\":[";
    for(std::size_t i=0;i<a.components.size();++i){if(i)std::cout<<',';const auto& p=a.components[i];const auto* family=p.family==d0::Family::pending_call?"call":p.family==d0::Family::pending_delta?"delta":"D0";std::cout<<"{\"word_id\":"<<p.word_id<<",\"prepared_id\":";if(p.prepared_id==static_cast<std::size_t>(-1))std::cout<<"null";else std::cout<<p.prepared_id;std::cout<<",\"family\":\""<<family<<"\",\"guarded\":"<<(p.family==d0::Family::guarded?"true":"false")<<",\"supported\":"<<(p.supported?"true":"false")<<",\"nonrenewable\":"<<(p.nonrenewable?"true":"false")<<",\"finitely_replenished\":"<<(p.finitely_replenished?"true":"false")<<",\"deltas\":"<<p.deltas<<",\"calls\":"<<p.calls<<",\"direct_calls\":"<<p.direct_calls<<",\"map\":";indices_json(p.map);std::cout<<",\"owned\":";indices_json(p.owned);std::cout<<",\"parameters\":";indices_json(p.parameters);std::cout<<",\"owned_local\":";indices_json(p.owned_local);std::cout<<",\"parameters_local\":";indices_json(p.parameters_local);std::cout<<'}';}
    std::cout<<']';if(child){std::cout<<",\"map\":";indices_json(child->map);std::cout<<",\"header\":";row_json(child->header);}std::cout<<'}';
}
static void projection_json(const d0::Projection& out,bool evaluated=false,const Z* first=nullptr,bool terminated=false){std::cout<<"{\"width\":"<<out.width<<",\"steps\":"<<out.steps.str()<<",\"complete\":"<<(out.complete?"true":"false")<<",\"indices\":";indices_json(out.indices);std::cout<<",\"values\":";vector_json(out.values);if(evaluated){std::cout<<",\"terminated\":"<<(terminated?"true":"false")<<",\"first_zero\":";if(first)std::cout<<first->str();else std::cout<<"null";}std::cout<<'}';}
static d0::Vector values(std::istringstream& in){auto n=size(in);d0::Vector v;v.reserve(n);for(std::size_t i=0;i<n;++i)v.push_back(number(in));return v;}
static void error_json(const std::string& message){std::cout<<"{\"error\":\"";for(char c:message){if(c=='"'||c=='\\')std::cout<<'\\';if(static_cast<unsigned char>(c)<32)std::cout<<' ';else std::cout<<c;}std::cout<<"\"}";}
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
static void run(d0::Engine& engine,const std::string& line){
    std::istringstream in(line);auto op=token(in);
    if(op=="cook"||op=="analyze"){
        auto pid=number(in);pid_limits limits{};std::string bound;
        if(in>>bound)limits=limits_from(in,std::move(bound));
        end(in);if(op=="cook")prepared_json(engine.cook(pid.v,&limits));else analysis_json(engine.analyze(pid.v,&limits));
    }else if(op=="analysis"){
        auto id=size(in);end(in);analysis_json(engine.describe_analysis(id));
    }else if(op=="hierarchyworkers"){
        auto workers=size(in);end(in);engine.set_hierarchy_workers(workers);
        std::cout<<"{\"workers\":"<<workers<<'}';
    }else if(op=="child"){
        auto id=size(in),part=size(in),call=size(in);end(in);auto child=engine.child(id,part,call);analysis_json(child.analysis,&child);
    }else if(op=="preparechildren"){
        const auto id=size(in),max_links=size(in);end(in);
        const auto prepared=engine.prepare_children(id,max_links);
        std::cout<<"{\"prepared\":"<<prepared<<'}';
    }else if(op=="applyd0"||op=="applyl0"||op=="applyknown"){
        auto id=size(in);auto t=number(in);auto v=values(in);end(in);if(op=="applyl0"){auto out=engine.apply_analyzed(id,v,t.v);std::cout<<"{\"values\":";vector_json(out);std::cout<<'}';}else projection_json(op=="applyd0"?engine.apply_d0(id,v,t.v):engine.apply_known(id,v,t.v));
    }else if(op=="deltaprofile"){
        auto word=size(in);end(in);auto projection=engine.finite_delta_projection(word);std::cout<<"{\"eligible\":"<<(!projection.empty()?"true":"false")<<",\"finite\":";indices_json(engine.finite_delta_rows(word));std::cout<<",\"projection\":";indices_json(projection);std::cout<<'}';
    }else if(op=="benchanalyze"){
        auto pid=number(in);auto repetitions=size(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");pid_limits limits={{0,0,0,0},1u<<PID_DEPTH};std::chrono::nanoseconds elapsed(0);std::size_t width=0;for(std::size_t i=0;i<repetitions;++i){d0::Engine fresh;const auto start=std::chrono::steady_clock::now();auto analysis=fresh.analyze(pid.v,&limits);const auto finish=std::chrono::steady_clock::now();elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start);width=analysis.width;}std::cout<<"{\"width\":"<<width<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed.count()<<",\"ns_per_analyze\":"<<std::setprecision(17)<<static_cast<double>(elapsed.count())/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchfirstl0"){
        auto pid=number(in);auto t=number(in);auto stop=size(in),repetitions=size(in);auto v=values(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");pid_limits limits={{0,0,0,0},1u<<PID_DEPTH};std::chrono::nanoseconds apply_elapsed(0),zero_elapsed(0);d0::Vector result;Z step;bool found=false;
        for(std::size_t i=0;i<repetitions;++i){
            {d0::Engine fresh;const auto a=fresh.analyze(pid.v,&limits);const auto start=std::chrono::steady_clock::now();result=fresh.apply_analyzed(a.id,v,t.v);const auto finish=std::chrono::steady_clock::now();apply_elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start);}
            {d0::Engine fresh;const auto a=fresh.analyze(pid.v,&limits);const auto start=std::chrono::steady_clock::now();found=fresh.first_zero_known(a.id,v,stop,step);const auto finish=std::chrono::steady_clock::now();zero_elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start);}
        }
        std::cout<<"{\"values\":";vector_json(result);std::cout<<",\"step\":";if(found)std::cout<<step.str();else std::cout<<"null";std::cout<<",\"repetitions\":"<<repetitions<<",\"ns_per_first_apply\":"<<std::setprecision(17)<<static_cast<double>(apply_elapsed.count())/static_cast<double>(repetitions)<<",\"ns_per_first_zero\":"<<static_cast<double>(zero_elapsed.count())/static_cast<double>(repetitions)<<'}';
    }else if(op=="supplyfinite"){
        auto word=size(in),variable=size(in);end(in);std::cout<<"{\"finite\":"<<(engine.supply_finite(word,variable)?"true":"false")<<'}';
    }else if(op=="activitysupply"){
        auto word=size(in);auto mask=number(in);auto variable=size(in);end(in);auto out=engine.activity_supply(word,mask.v,variable);std::cout<<"{\"infinite\":"<<(out.infinite?"true":"false")<<",\"supply\":["<<out.pass.str()<<',';if(out.pc==static_cast<std::size_t>(-1))std::cout<<-1;else std::cout<<out.pc;std::cout<<"]}";
    }else if(op=="activitycycle"){
        auto word=size(in);auto mask=number(in);end(in);auto out=engine.activity_cycle(word,mask.v);std::cout<<"{\"activity\":"<<out.str()<<'}';
    }else if(op=="activityfinite"){
        auto word=size(in);end(in);std::cout<<"{\"finite\":";indices_json(engine.finite_activity_rows(word));std::cout<<'}';
    }else if(op=="lastsupply"){
        auto word=size(in);auto mask=number(in);auto variable=size(in);end(in);Z pass;std::size_t pc=0;auto found=engine.last_supply(word,mask.v,variable,pass,pc);std::cout<<"{\"supply\":["<<pass.str()<<',';if(found)std::cout<<pc;else std::cout<<-1;std::cout<<"]}";
    }else if(op=="firstevent"||op=="finiteevent"){
        auto word=size(in);auto mask=number(in);Z horizon,delay;std::string limit;bool bounded=static_cast<bool>(in>>limit);if(bounded)horizon=Z(limit);end(in);std::size_t pc=0;auto found=op=="firstevent"?engine.first_event(word,mask.v,delay,pc,bounded?horizon.v:nullptr):engine.finite_event(word,mask.v,delay,pc,bounded?horizon.v:nullptr);std::cout<<"{\"event\":";if(found)std::cout<<'['<<delay.str()<<','<<pc<<']';else std::cout<<"null";std::cout<<'}';
    }else if(op=="firstzerountil"){
        auto id=size(in);auto horizon=number(in);auto variable=size(in);auto v=values(in);end(in);
        auto result=engine.first_zero_known_until(id,v,horizon.v,variable);
        const char* status=result.status==d0::BoundedStatus::found?"FOUND":
                           result.status==d0::BoundedStatus::never?"NEVER":"UP_TO";
        std::cout<<"{\"status\":\""<<status<<"\",\"steps\":"<<result.steps.str()<<'}';
    }else if(op=="firstzeroglobal"){
        auto id=size(in),variable=size(in);auto v=values(in);end(in);auto result=engine.first_zero_global(id,v,variable);
        if(!result)std::cout<<"{\"status\":\"UNAVAILABLE\"}";
        else std::cout<<"{\"status\":\""<<(result->status==d0::BoundedStatus::found?"FOUND":"NEVER")<<"\",\"steps\":"<<result->steps.str()<<'}';
    }else if(op=="firstzeroknown"){
        auto id=size(in),variable=size(in);auto v=values(in);end(in);Z step;auto found=engine.first_zero_known(id,v,variable,step);std::cout<<"{\"step\":";if(found)std::cout<<step.str();else std::cout<<"null";std::cout<<'}';
    }else if(op=="firstzerol0"){
        auto id=size(in);auto mask=number(in);auto variable=size(in);end(in);std::size_t step=0;auto exists=engine.first_zero_analyzed(id,mask.v,variable,step);std::cout<<"{\"step\":";if(exists)std::cout<<step;else std::cout<<"null";std::cout<<'}';
    }else if(op=="maskl0"){
        auto id=size(in);auto mask=number(in);auto t=number(in);end(in);auto out=engine.mask_after_analyzed(id,mask.v,t.v);std::cout<<"{\"mask\":"<<out.str()<<'}';
    }else if(op=="evaluatel0"){
        auto id=size(in);auto t=number(in);auto stop=size(in);auto v=values(in);end(in);auto out=engine.evaluate_analyzed(id,v,t.v,stop);std::cout<<"{\"values\":";vector_json(out.values);std::cout<<",\"steps\":"<<out.steps.str()<<",\"terminated\":"<<(out.terminated?"true":"false")<<",\"first_zero\":";if(out.has_first_zero)std::cout<<out.first_zero.str();else std::cout<<"null";std::cout<<'}';
    }else if(op=="evaluateknown"){
        auto id=size(in);auto t=number(in);auto stop=size(in);auto v=values(in);end(in);auto out=engine.evaluate_known(id,v,t.v,stop);projection_json(out.projection,true,out.has_first_zero?&out.first_zero:nullptr,out.terminated);
    }else if(op=="matrix"){
        d0::Matrix m;m.n=size(in);if(m.n && m.n>std::numeric_limits<std::size_t>::max()/m.n)throw std::length_error("matrix dimension overflow");m.a.reserve(m.n*m.n);for(std::size_t i=0;i<m.n*m.n;++i)m.a.push_back(number(in));end(in);prepared_json(engine.from_matrix(m));
    }else if(op=="apply"){
        auto id=size(in);auto t=number(in);auto v=values(in);end(in);auto out=engine.apply(id,v,t.v);std::cout<<"{\"values\":";vector_json(out);std::cout<<'}';
    }else if(op=="benchl0"||op=="benchd0"||op=="benchknown"){
        auto id=size(in);auto t=number(in);auto repetitions=size(in);auto v=values(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");d0::Vector result;d0::Projection projection;if(op=="benchl0")result=engine.apply_analyzed(id,v,t.v);else projection=op=="benchd0"?engine.apply_d0(id,v,t.v):engine.apply_known(id,v,t.v);
        const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i){if(op=="benchl0")result=engine.apply_analyzed(id,v,t.v);else projection=op=="benchd0"?engine.apply_d0(id,v,t.v):engine.apply_known(id,v,t.v);}const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();
        std::cout<<"{\"values\":";vector_json(op=="benchl0"?result:projection.values);if(op!="benchl0"){std::cout<<",\"indices\":";indices_json(projection.indices);}std::cout<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_apply\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchlastsupply"){
        auto word=size(in);auto mask=number(in);auto variable=size(in),repetitions=size(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");Z pass;std::size_t pc=0;auto found=engine.last_supply(word,mask.v,variable,pass,pc);const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)found=engine.last_supply(word,mask.v,variable,pass,pc);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();std::cout<<"{\"supply\":["<<pass.str()<<',';if(found)std::cout<<pc;else std::cout<<-1;std::cout<<"],\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_query\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchfirstevent"){
        auto word=size(in);auto mask=number(in);auto repetitions=size(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");Z delay;std::size_t pc=0;auto found=engine.first_event(word,mask.v,delay,pc);const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)found=engine.first_event(word,mask.v,delay,pc);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();std::cout<<"{\"event\":";if(found)std::cout<<'['<<delay.str()<<','<<pc<<']';else std::cout<<"null";std::cout<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_query\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="benchfirstzeroknown"){
        auto id=size(in),variable=size(in),repetitions=size(in);auto v=values(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");Z step;auto found=engine.first_zero_known(id,v,variable,step);const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)found=engine.first_zero_known(id,v,variable,step);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();std::cout<<"{\"step\":";if(found)std::cout<<step.str();else std::cout<<"null";std::cout<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_query\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="bench"){
        auto id=size(in);auto t=number(in);auto repetitions=size(in);auto v=values(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");auto out=engine.apply(id,v,t.v);
        const auto start=std::chrono::steady_clock::now();for(std::size_t i=0;i<repetitions;++i)out=engine.apply(id,v,t.v);const auto finish=std::chrono::steady_clock::now();const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();
        std::cout<<"{\"values\":";vector_json(out);std::cout<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_apply\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="evaluate"){
        auto id=size(in);auto t=number(in);auto stop=size(in);auto v=values(in);end(in);auto r=engine.evaluate_exact(id,v,t.v,stop);std::cout<<"{\"values\":";vector_json(r.values);std::cout<<",\"steps\":"<<r.steps.str()<<",\"terminated\":"<<(r.terminated?"true":"false")<<",\"first_zero\":";if(r.has_first_zero)std::cout<<r.first_zero.str();else std::cout<<"null";std::cout<<'}';
    }else if(op=="matrixfor"){
        auto id=size(in);auto mask=number(in);end(in);auto m=engine.matrix_for(id,mask.v);std::cout<<"{\"matrix\":";matrix_json(m);std::cout<<'}';
    }else if(op=="powerfor"){
        auto id=size(in);auto mask=number(in);auto t=number(in);end(in);auto m=engine.power_for(id,mask.v,t.v);std::cout<<"{\"matrix\":";matrix_json(m);std::cout<<'}';
    }else if(op=="describe"){
        auto id=size(in);end(in);prepared_json(engine.describe(id));
    }else if(op=="power"){
        auto id=size(in);auto t=number(in);end(in);auto m=engine.power(id,t.v);std::cout<<"{\"matrix\":";matrix_json(m);std::cout<<'}';
    }else if(op=="benchpower"){
        auto id=size(in);auto t=number(in);auto repetitions=size(in);end(in);if(!repetitions)throw std::invalid_argument("repetitions must be positive");const auto descriptor=engine.describe(id);if(descriptor.guarded)throw std::invalid_argument("guarded power requires an input mask");const auto matrix=descriptor.matrix;d0::Matrix out;long long elapsed=0;
        for(std::size_t i=0;i<repetitions;++i){d0::Engine fresh;const auto prepared=fresh.from_matrix(matrix);const auto start=std::chrono::steady_clock::now();out=fresh.power(prepared.id,t.v);const auto finish=std::chrono::steady_clock::now();elapsed+=std::chrono::duration_cast<std::chrono::nanoseconds>(finish-start).count();}
        std::cout<<"{\"matrix\":";matrix_json(out);std::cout<<",\"repetitions\":"<<repetitions<<",\"nanoseconds\":"<<elapsed<<",\"ns_per_power\":"<<std::setprecision(17)<<static_cast<double>(elapsed)/static_cast<double>(repetitions)<<'}';
    }else if(op=="initial"||op=="cycle"){
        auto id=size(in);auto mask=number(in);end(in);auto m=op=="initial"?engine.initial_matrix(id,mask.v):engine.cycle_matrix(id,mask.v);std::cout<<"{\"matrix\":";matrix_json(m);std::cout<<'}';
    }else if(op=="trajectory"){
        auto id=size(in);auto mask=number(in);end(in);auto r=engine.trajectory(id,mask.v);std::cout<<"{\"states\":";vector_json(r.states);std::cout<<",\"prefix\":[";for(std::size_t i=0;i<r.prefix;++i){if(i)std::cout<<',';std::cout<<r.states[i].str();}std::cout<<"],\"cycle\":";vector_json(r.cycle);std::cout<<",\"phase\":"<<r.phase<<'}';
    }else if(op=="mask"){
        auto id=size(in);auto mask=number(in);auto t=number(in);end(in);auto out=engine.mask_after(id,mask.v,t.v);std::cout<<"{\"mask\":"<<out.str()<<'}';
    }else if(op=="firstzero"){
        auto id=size(in);auto mask=number(in);auto var=size(in);end(in);Z step;bool exists=engine.first_zero_exact(id,mask.v,var,step);std::cout<<"{\"step\":";if(exists)std::cout<<step.str();else std::cout<<"null";std::cout<<'}';
    }else if(op=="save"||op=="load"||op=="loadselected"||op=="loadselectedlearned"){
        std::vector<d0::ProgramRequest> requests;
        const bool selected=op=="loadselected"||op=="loadselectedlearned";
        if(selected){
            const auto count=size(in);
            for(std::size_t i=0;i<count;++i){auto pid=number(in);auto limits=limits_from(in,token(in));requests.push_back({std::move(pid),limits});}
        }
        std::string path;std::getline(in>>std::ws,path);const auto last=path.find_last_not_of(" \t\r\n");if(last==std::string::npos)throw std::invalid_argument("missing database path");path.resize(last+1);if(path.front()=='"'){if(path.size()<2||path.back()!='"')throw std::invalid_argument("invalid quoted database path");path=path.substr(1,path.size()-2);}if(path.empty())throw std::invalid_argument("missing database path");
        if(op=="save"){engine.save(path);std::cout<<"{\"saved\":true}";}
        else if(selected){
            const auto loaded=engine.load_selected(path,requests,op=="loadselectedlearned");
            std::cout<<"{\"loaded\":"<<loaded<<'}';
        }
        else{engine.load(path);std::cout<<"{\"loaded\":true,\"handles\":"<<engine.stats().handles<<'}';}
    }else if(op=="stats"){
        end(in);auto s=engine.stats();std::cout<<"{\"handles\":"<<s.handles<<",\"matrices\":"<<s.matrices<<",\"supports\":"<<s.supports<<",\"nodes\":"<<s.nodes<<",\"successor_computations\":"<<s.successor_computations<<",\"matrix_products\":"<<s.matrix_products<<",\"power_hits\":"<<s.power_hits<<",\"power_misses\":"<<s.power_misses<<",\"compiles\":"<<s.compiles<<",\"cook_hits\":"<<s.cook_hits<<",\"guarded_programs\":"<<s.guarded_programs<<",\"symbolic_states\":"<<s.symbolic_states<<",\"symbolic_advances\":"<<s.symbolic_advances<<",\"words\":"<<s.words<<",\"recipes\":"<<s.recipes<<",\"analyses\":"<<s.analyses<<",\"analysis_hits\":"<<s.analysis_hits<<",\"word_hits\":"<<s.word_hits<<",\"word_compiles\":"<<s.word_compiles<<",\"child_analyses\":"<<s.child_analyses<<",\"child_hits\":"<<s.child_hits<<",\"child_body_hits\":"<<s.child_body_hits<<",\"event_plans\":"<<s.event_plans<<",\"event_searches\":"<<s.event_searches<<",\"event_hits\":"<<s.event_hits<<",\"observations\":"<<s.observations<<",\"observation_hits\":"<<s.observation_hits<<",\"event_cache_hits\":"<<s.event_cache_hits<<",\"nonrenewable\":"<<s.event_plans<<",\"event_observations\":"<<s.observations<<",\"finite_plans\":"<<s.finite_plans<<",\"finite_hits\":"<<s.finite_hits<<",\"finite_observations\":"<<s.finite_observations<<",\"finite_links\":"<<s.finite_links<<",\"finite_prefixes\":"<<s.finite_prefixes<<",\"finite_supplies\":"<<s.finite_supplies<<",\"transient_plans\":"<<s.transient_plans<<",\"transient_rows\":"<<s.transient_rows<<",\"finite_fusions\":"<<s.finite_fusions<<",\"finite_zeros\":"<<s.finite_zeros<<",\"gather_graphs\":"<<s.gather_graphs<<",\"finite_delta_plans\":"<<s.finite_delta_plans<<",\"finite_delta_hits\":"<<s.finite_delta_hits<<",\"finite_delta_observations\":"<<s.finite_delta_observations<<",\"finite_delta_projections\":"<<s.finite_delta_projections<<",\"finite_delta_operators\":"<<s.finite_delta_operators<<",\"finite_delta_endpoints\":"<<s.finite_delta_endpoints<<",\"resources\":"<<s.resources<<",\"resource_nodes\":"<<s.resource_nodes<<",\"resource_operators\":"<<s.resource_operators<<",\"reductions\":"<<s.reductions<<",\"reduction_modes\":"<<s.reduction_modes<<",\"generic_plans\":"<<s.generic_plans<<",\"generic_regions\":"<<s.generic_regions<<",\"generic_cache_bytes\":"<<s.generic_cache_bytes<<",\"generic_ledger_nodes\":"<<s.generic_ledger_nodes<<",\"generic_ledger_bytes\":"<<s.generic_ledger_bytes<<",\"dynamic_queries\":"<<s.dynamic_queries<<",\"dynamic_jumps\":"<<s.dynamic_jumps<<",\"dynamic_proofs\":"<<s.dynamic_proofs<<'}';
    }else throw std::invalid_argument("unknown operation");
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
    if(argc>1 && !(argc==2 && std::string(argv[1])=="--batch")){std::string line;for(int i=1;i<argc;++i){if(i>1)line+=' ';line+=argv[i];}try{run(engine,line);std::cout<<'\n';return 0;}catch(const std::exception& e){error_json(e.what());std::cout<<'\n';return 1;}}
    std::string line;while(std::getline(std::cin,line)){if(line.find_first_not_of(" \t\r")==std::string::npos)continue;try{run(engine,line);}catch(const std::exception& e){error_json(e.what());}std::cout<<'\n';std::cout.flush();}return 0;
}
