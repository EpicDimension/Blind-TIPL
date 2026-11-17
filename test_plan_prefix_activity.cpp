// Independent executable for the standalone headers; no Engine implementation
// or production graph constructor is reused by these oracles.
#include "coexistence.hpp"
#include "d0_activity.hpp"
#include <chrono>
#include <fstream>
#include <iostream>
#include <map>
#include <set>

namespace d0 {
Z::Z(){mpz_init(v);}Z::Z(unsigned long n){mpz_init_set_ui(v,n);}Z::Z(const std::string& s){mpz_init(v);if(mpz_set_str(v,s.c_str(),10))throw std::runtime_error("bad test integer");}
Z::Z(const Z& x){mpz_init_set(v,x.v);}Z::Z(Z&& x)noexcept{mpz_init(v);mpz_swap(v,x.v);}Z::~Z(){mpz_clear(v);}
Z& Z::operator=(const Z& x){mpz_set(v,x.v);return *this;}Z& Z::operator=(Z&& x)noexcept{mpz_swap(v,x.v);return *this;}
std::string Z::str()const{std::string s(mpz_sizeinbase(v,10)+2,'\0');mpz_get_str(&s[0],10,v);s.resize(std::char_traits<char>::length(s.c_str()));return s;}
}
using d0::Z;
struct TestCycle {std::vector<Z> states;};
struct TestNode {Z successor;std::size_t distance=0;std::shared_ptr<TestCycle> cycle;};
struct Graph {
    const std::vector<pid_row>& program;
    std::map<std::string,TestNode> nodes;
    Z successor(const Z& input){
        std::set<unsigned long> positive;for(auto v=mpz_scan1(input.v,0);v!=std::numeric_limits<mp_bitcnt_t>::max();v=mpz_scan1(input.v,v+1))positive.insert(static_cast<unsigned long>(v));
        for(const auto& row:program){bool enabled=positive.count(row.variable[0][0])!=0;for(unsigned j=0;j<row.size[1];++j)enabled&=positive.count(row.variable[1][j])!=0;
            if(enabled){positive.erase(row.variable[0][0]);for(unsigned j=0;j<row.size[2];++j)positive.insert(row.variable[2][j]);}}
        Z out;for(auto v:positive)mpz_setbit(out.v,v);return out;
    }
    void populate(const Z& input){
        std::vector<Z> path,nexts;std::map<std::string,std::size_t> positions;Z state=input;
        while(!nodes.count(state.str())&&!positions.count(state.str())){positions[state.str()]=path.size();path.push_back(state);nexts.push_back(successor(state));state=nexts.back();}
        auto repeated=positions.find(state.str());std::size_t split=path.size();
        if(repeated!=positions.end()){split=repeated->second;auto cycle=std::make_shared<TestCycle>();std::size_t least=split;
            for(std::size_t i=split+1;i<path.size();++i)if(mpz_cmp(path[i].v,path[least].v)<0)least=i;
            for(std::size_t i=0;i<path.size()-split;++i)cycle->states.push_back(path[split+(least-split+i)%(path.size()-split)]);
            for(std::size_t i=split;i<path.size();++i)nodes.emplace(path[i].str(),TestNode{nexts[i],0,cycle});}
        for(std::size_t i=split;i>0;--i){const auto& tail=nodes.at(nexts[i-1].str());nodes.emplace(path[i-1].str(),TestNode{nexts[i-1],tail.distance+1,tail.cycle});}
    }
};
static std::vector<pid_row> rows(std::istream& in,std::size_t count){std::vector<pid_row> out(count);for(auto& row:out)for(unsigned g=0;g<3;++g){in>>row.size[g];if(row.size[g]>2)throw std::runtime_error("bad test row");for(unsigned j=0;j<row.size[g];++j)in>>row.variable[g][j];}return out;}
int main(int argc,char** argv)try{
    const Z zero;
    if(!pid_d0_activity::detail::key(zero.v).empty())throw std::runtime_error("noncanonical activity zero key");
    const bool check_only=argc==4&&std::string(argv[3])=="--check";
    if(argc!=3&&!check_only)throw std::runtime_error("expected fixture and output paths, optionally --check");
    std::ifstream input(argv[1]);std::ofstream output(argv[2]);
    if(!input||!output)throw std::runtime_error("cannot open fixture or report");
    std::size_t prefix_count=0,activity_count=0,queries=0,snapshots=0,spills=0,generic=0,max_clauses=0,max_scratch=0,event_cases=0,max_event_nodes=0,max_event_edges=0;double prefix_ns=0;std::vector<std::vector<pid_row>> cooking;
    char kind;while(input>>kind){std::size_t count;input>>count;
        if(kind=='P'){
            std::size_t expected_steps;std::string expected_keep;input>>expected_steps>>expected_keep;auto program=rows(input,count);
            pid_coexistence::Scratch work;auto begin=std::chrono::steady_clock::now();auto result=pid_coexistence::cook(program,&work);prefix_ns+=std::chrono::duration<double,std::nano>(std::chrono::steady_clock::now()-begin).count();
            Z keep(expected_keep);if(result.steps!=expected_steps||mpz_cmp(result.keep.v,keep.v))throw std::runtime_error("prefix mismatch");pid_coexistence::validate(program,result);
            ++prefix_count;spills+=work.spilled;max_clauses=std::max(max_clauses,work.clauses);max_scratch=std::max(max_scratch,work.scratch);
            std::set<unsigned long> vars;for(const auto& row:program)for(unsigned g=0;g<3;++g)for(unsigned j=0;j<row.size[g];++j)vars.insert(row.variable[g][j]);generic+=vars.size()>64;
            if(!check_only&&cooking.size()<320&&program.size()<=8)cooking.push_back(program);
        }else if(kind=='A'){
            std::size_t width,masks;input>>width>>masks;auto program=rows(input,count);Graph graph{program,{}};
            auto lookup=[&](mpz_srcptr mask)->const TestNode&{Z z;mpz_set(z.v,mask);return graph.nodes.at(z.str());};pid_d0_activity::Queries<decltype(lookup)> query(program,width,lookup);
            for(std::size_t j=0;j<masks;++j){std::string text,active;input>>text>>active;Z mask(text),expected(active);graph.populate(mask);
                if(mpz_cmp(query.cycle_activity(mask.v).v,expected.v))throw std::runtime_error("activity cycle mismatch");
                for(std::size_t v=0;v<width;++v){long long step,pc;input>>step>>pc;auto actual=query.last_supply(mask.v,v);
                    if(step<0){if(!actual.infinite)throw std::runtime_error("infinite supply mismatch");}
                    else if(actual.infinite||actual.steps!=static_cast<std::size_t>(step)||(step&&actual.pc!=static_cast<std::size_t>(pc)))throw std::runtime_error("finite supply mismatch");++queries;}
            }
            auto saved=query.snapshot();pid_d0_activity::Queries<decltype(lookup)> restored(program,width,lookup);restored.restore(saved);++snapshots;
            if(restored.supply_entries()!=query.supply_entries()||restored.cycle_entries()!=query.cycle_entries())throw std::runtime_error("activity snapshot mismatch");
            ++activity_count;
        }else if(kind=='G'){
            std::string expected;input>>expected;auto program=rows(input,count);auto finite=pid_d0_activity::finite_pcs(program);Z bits,want(expected);for(auto pc:finite)mpz_setbit(bits.v,static_cast<mp_bitcnt_t>(pc));if(mpz_cmp(bits.v,want.v))throw std::runtime_error("compact event SCC mismatch");
            auto graph=pid_d0_activity::event_graph(program);max_event_nodes=std::max(max_event_nodes,graph.edges.size());std::size_t edges=0;for(auto row:graph.edges)for(auto pc:row)edges+=pc!=std::numeric_limits<std::size_t>::max();max_event_edges=std::max(max_event_edges,edges);++event_cases;
        }else throw std::runtime_error("unknown fixture kind");
    }
    if(check_only&&(!prefix_count||!queries||!event_cases))throw std::runtime_error("incomplete activity check fixture");
    double median_ns=0;
    if(!cooking.empty()){
        std::vector<double> times;volatile std::size_t sink=0;
        for(unsigned sample=0;sample<13;++sample){auto begin=std::chrono::steady_clock::now();for(unsigned repeat=0;repeat<20;++repeat)for(const auto& program:cooking){auto p=pid_coexistence::cook(program);sink+=p.steps;}times.push_back(std::chrono::duration<double,std::nano>(std::chrono::steady_clock::now()-begin).count()/(20*cooking.size()));}
        std::sort(times.begin(),times.end());median_ns=times[6];
    }
    output<<"{\"status\":\"PASS\",\"prefix_programs\":"<<prefix_count<<",\"activity_programs\":"<<activity_count<<",\"activity_queries\":"<<queries<<",\"snapshots\":"<<snapshots<<",\"exact_inline_spills\":"<<spills<<",\"generic_large_alphabets\":"<<generic<<",\"max_relational_clauses\":"<<max_clauses<<",\"max_scratch_clauses\":"<<max_scratch<<",\"prefix_total_ns\":"<<prefix_ns<<",\"compact_event_programs\":"<<event_cases<<",\"max_event_nodes\":"<<max_event_nodes<<",\"max_event_edges\":"<<max_event_edges<<",\"cooking_median_ns\":"<<median_ns<<"}\n";
    return output?0:1;
}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
