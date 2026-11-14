/* BUILD experiment: global cycle interning, identical SupportNode ABI.
   Never linked into the production evaluator. */
#define main d0_unused_memory_audit_main
#include "audit_l0_memory_native.cpp"
#undef main
#include <chrono>
#include <map>
#include <set>
#include <array>

namespace {
using d0::Z;using d0::SupportCycle;using d0::SupportNode;using d0::SupportGraph;
std::string mask_key(mpz_srcptr z){if(!mpz_sgn(z))return {};std::string out((mpz_sizeinbase(z,2)+7)/8,'\0');std::size_t n=0;mpz_export(&out[0],&n,-1,1,0,0,z);return out;}
void write_size(std::string&out,std::size_t n){while(n>=128){out.push_back(static_cast<char>((n&127)|128));n>>=7;}out.push_back(static_cast<char>(n));}
std::string cycle_key(const d0::Vector&states){std::string out;write_size(out,states.size());for(const auto&state:states){auto key=mask_key(state.v);write_size(out,key.size());out+=key;}return out;}
struct FixtureNode {Z mask,successor;std::size_t distance=0,phase=0,cycle=0;};
struct Fixture {std::vector<d0::Vector> cycles;std::vector<FixtureNode> nodes;};
using CyclePool=std::unordered_map<std::string,std::shared_ptr<SupportCycle>>;
Z natural(){std::string text;if(!(std::cin>>text))throw std::invalid_argument("truncated cycle fixture");Z out(text);if(mpz_sgn(out.v)<0)throw std::invalid_argument("negative fixture mask");return out;}
}
int main(int argc,char**argv){mp_set_memory_functions(allocation_audit::gmp_allocate,allocation_audit::gmp_reallocate,allocation_audit::gmp_release);try{
    const std::string mode=argc>1?argv[1]:"--plain";const bool share=mode=="--intern",adaptive=mode=="--adaptive";std::size_t count;if(!(std::cin>>count))return 0;const bool witness=count>1&&(mode=="--witness"||adaptive);std::vector<Fixture> inputs(count);
    for(auto&input:inputs){std::size_t cycles,nodes;std::cin>>cycles>>nodes;input.cycles.resize(cycles);input.nodes.resize(nodes);for(auto&cycle:input.cycles){std::size_t length;std::cin>>length;cycle.reserve(length);for(std::size_t j=0;j<length;++j)cycle.push_back(natural());}
        for(auto&node:input.nodes){node.mask=natural();node.successor=natural();std::cin>>node.distance>>node.phase>>node.cycle;if(node.cycle>=cycles||node.phase>=input.cycles[node.cycle].size())throw std::invalid_argument("invalid fixture cycle reference");}}
    std::vector<SupportGraph> graphs(count);const auto base=allocation_audit::live();auto start=std::chrono::steady_clock::now();std::unique_ptr<CyclePool> pool;if(share)pool=std::make_unique<CyclePool>();std::size_t made=0,credit=0;std::array<std::uint64_t,4> candidate_bits{};mpz_srcptr witness_min=nullptr,witness_max=nullptr;
    for(std::size_t g=0;g<count;++g){std::vector<std::shared_ptr<SupportCycle>> cycles;cycles.reserve(inputs[g].cycles.size());for(const auto&states:inputs[g].cycles){std::shared_ptr<SupportCycle> cycle;std::string key;if(pool){key=cycle_key(states);auto found=pool->find(key);if(found!=pool->end())cycle=found->second;}
            if(!cycle&&witness&&g&&witness_min&&mpz_cmp(states.front().v,witness_min)>=0&&mpz_cmp(states.front().v,witness_max)<=0){auto first=mask_key(states.front().v);const auto hash=std::hash<std::string>{}(first);if(candidate_bits[(hash>>6)&3]&(std::uint64_t(1)<<(hash&63)))for(std::size_t old=0;old<std::min<std::size_t>(g,8);++old){const auto found=graphs[old].nodes.find(first);if(found==graphs[old].nodes.end()||found->second.distance||found->second.phase)continue;const auto&candidate=found->second.cycle;if(candidate->states.size()!=states.size())continue;bool equal=true;for(std::size_t i=0;i<states.size();++i)if(mpz_cmp(states[i].v,candidate->states[i].v)){equal=false;break;}if(equal){cycle=candidate;break;}}}
            const bool hit=static_cast<bool>(cycle);if(!cycle){cycle=std::make_shared<SupportCycle>();cycle->states=states;++made;}
            if(share){pool->emplace(std::move(key),cycle);}
            else if(adaptive){if(hit){credit+=40+16*states.size();for(const auto&z:states)if(mpz_sgn(z.v))credit+=8*((mpz_sizeinbase(z.v,2)+63)/64);}
                if(!pool&&credit>=1024){pool=std::make_unique<CyclePool>();pool->reserve(16);credit-=512;}
                if(pool&&pool->size()<512){if(key.empty())key=cycle_key(states);const auto cost=192+2*key.size();if(credit>=cost&&pool->find(key)==pool->end()){pool->emplace(std::move(key),cycle);credit-=cost;}}}
            cycles.push_back(std::move(cycle));}
        for(const auto&source:inputs[g].nodes){SupportNode node;node.successor=source.successor;node.distance=source.distance;node.phase=source.phase;node.cycle=cycles[source.cycle];graphs[g].nodes.emplace(mask_key(source.mask.v),std::move(node));}
        if(witness&&g<8)for(const auto&cycle:cycles){const auto first=cycle->states.front().v;if(!witness_min||mpz_cmp(first,witness_min)<0)witness_min=first;if(!witness_max||mpz_cmp(first,witness_max)>0)witness_max=first;const auto hash=std::hash<std::string>{}(mask_key(first));candidate_bits[(hash>>6)&3]|=std::uint64_t(1)<<(hash&63);}}
    const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-start).count();const auto live=allocation_audit::live();std::size_t nodes=0;std::uint64_t checksum=0;
    for(const auto&graph:graphs){nodes+=graph.nodes.size();for(const auto&entry:graph.nodes){const auto&node=entry.second;const auto next=graph.nodes.find(mask_key(node.successor.v));if(next==graph.nodes.end())throw std::runtime_error("fixture graph is incomplete");if(node.distance){if(next->second.distance+1!=node.distance||next->second.phase!=node.phase||next->second.cycle!=node.cycle)throw std::runtime_error("prefix identity changed");}else if(mpz_cmp(node.successor.v,node.cycle->states[(node.phase+1)%node.cycle->states.size()].v))throw std::runtime_error("cycle edge changed");}}
    start=std::chrono::steady_clock::now();for(unsigned round=0;round<64;++round)for(std::size_t g=0;g<count;++g){if(inputs[g].nodes.empty())continue;auto key=mask_key(inputs[g].nodes[round%inputs[g].nodes.size()].mask.v);for(unsigned step=0;step<4;++step){const auto&node=graphs[g].nodes.at(key);checksum+=node.distance+node.phase+mpz_get_ui(node.cycle->states[node.phase].v);key=mask_key(node.successor.v);}}
    const auto hot=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-start).count();
    std::cout<<"{\"status\":\"PASS\",\"mode\":\""<<mode<<"\",\"intern\":"<<share<<",\"graphs\":"<<count<<",\"nodes\":"<<nodes<<",\"new_cycles\":"<<made<<",\"pool_entries\":"<<(pool?pool->size():0)<<",\"credit\":"<<credit<<",\"cold_ns\":"<<elapsed<<",\"retained_requested_bytes\":"<<(live-base)<<",\"hot_ns\":"<<hot<<",\"hot_growth_bytes\":"<<(allocation_audit::live()-live)<<",\"checksum\":"<<checksum<<"}\n";return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
