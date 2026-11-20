/* Retained graph snapshots must reload under their original admission budget. */
#include "l0_generic.cpp"
#define main original_generic_test_main
#include "test_l0_generic_native.cpp"
#undef main
#include <random>
#include <type_traits>
using namespace d0::l0;
static void calendar_payload_ownership(){
    static_assert(!std::is_move_assignable_v<CalWord>);
    std::optional<CalWord> word(std::in_place);
    const std::weak_ptr<CalData> previous=word->data;
    auto shared=std::make_shared<CalData>();
    auto epochs=std::make_shared<EpochMap>();
    shared->width=11;
    word->epoch_data=epochs;
    word->choices={1,0};
    word->stop=3;
    word->orbit_ident=5;
    word.emplace(std::move(*word).with_data(shared));
    require(previous.expired() && word->data==shared && &word->matrix==&shared->matrix && word->width==11,
            "calendar references do not follow the shared payload");
    require(word->epoch_data==epochs&&word->choices==std::vector<unsigned char>{1,0}&&
            word->stop==3&&word->orbit_ident==5,"sharing changed the calendar record");
}
struct Budget {
    std::size_t nodes=0,bytes=0,maximum=0;
    bool reserve(std::size_t count,std::size_t cost){if(cost>maximum-bytes)return false;nodes+=count;bytes+=cost;return true;}
};
static std::size_t graph_check(EpochGraph&original,Budget&saved){
    std::set<OrbitMask> closed;for(const auto&node:original.nodes)if(node.second.route)closed.insert(node.first);
    EpochGraph restored;Budget current;current.maximum=saved.maximum;
    for(const auto&entry:original.nodes){const auto size=orbit_edge_cost(orbit_value(entry.first),orbit_value(entry.second.following));require(current.reserve(1,size),"edges exceed original profile");OrbitNode node;node.following=entry.second.following;node.event=entry.second.event;restored.nodes.emplace(entry.first,std::move(node));}
    OrbitReserve reserve=[&](std::size_t n,std::size_t bytes){return current.reserve(n,bytes);};restored.restore_closed(closed,reserve);
    require(current.bytes<=saved.bytes,"canonical restore charges more than original");
    require(export_orbit(original)==export_orbit(restored),"restored OPEN/closed wire differs");
    static const std::array<Z,4> horizons{Z(0),Z(1),Z(7),Z(129)};
    for(const auto mask:closed){
        const auto& live=*original.nodes.at(mask).route;
        const auto& loaded=*restored.nodes.at(mask).route;
        for(const auto& t:horizons)require(live.after(t)==loaded.after(t),"restored navigation differs");
    }
    return closed.size()*4;
}
int main(){try{
    calendar_payload_ownership();
    for(const auto mask:std::array<OrbitMask,8>{0,1,255,256,(UINT64_C(1)<<32)-1,
            UINT64_C(1)<<32,UINT64_C(1)<<63,std::numeric_limits<OrbitMask>::max()}){
        std::string legacy,compact;
        wire_z(legacy,orbit_value(mask));
        wire_orbit_mask(compact,mask);
        require(legacy==compact,"compact orbit mask changed the wire");
        WireReader reader{compact};
        require(orbit_mask(reader.z())==mask&&reader.at==compact.size(),"compact orbit mask did not roundtrip");
    }
    // A real pre-fix native snapshot: its 0->0 edge used to cost one extra byte.
    const auto zero_snapshot=unhex("030501010403060101020101030306010200020103000001010200100102000801030000010102000103000300030003010100030501010203010302030301000200010101010102030203030304010101010001010102000201010100030303040101010200010001000101010100030103020302010001000101010301030301000302010002000303010101030103030100010001000301010003010100");
    const auto old_proofs=unhex("03070101020103000001010256180300030003000300");
    pid_row delta{};delta.size[0]=2;delta.variable[0][0]=0;delta.variable[0][1]=1;delta.size[2]=1;delta.variable[2][0]=2;
    for(auto maximum:{std::size_t(6230),std::size_t(6229),std::size_t(6228)}){
        auto ledger=std::make_shared<d0::l0::Ledger>(65536,maximum);if(maximum==6230)ledger->import_state(old_proofs);
        d0::l0::Program plan(3,{delta},d0::l0::Limits(),ledger);const auto empty=plan.export_state(),proofs=ledger->export_state();bool rejected=false;
        try{plan.import_state(zero_snapshot);}catch(const std::invalid_argument&){rejected=true;}
        if(maximum>=6229){require(!rejected&&ledger->bytes()==6229&&ledger->nodes()==5&&plan.export_state()==zero_snapshot,"old zero-mask snapshot did not reload canonically");if(maximum==6230)require(ledger->export_state()==old_proofs,"canonical edge charge changed proof wire");}
        else require(rejected&&ledger->bytes()==0&&ledger->nodes()==0&&plan.export_state()==empty&&ledger->export_state()==proofs,"failed edge-budget import changed shared knowledge");
    }
    for(const auto pair:{std::pair<unsigned long,unsigned long>{0,0},{0,1},{1,0},{0,127},{127,0},{0,128},{128,0},{1,128}}){
        const auto bit_length=[](unsigned long x){std::size_t bits=0;while(x){++bits;x>>=1;}return bits;};
        require(orbit_edge_cost(Z(pair.first),Z(pair.second))==256+(bit_length(pair.first)+bit_length(pair.second)+7)/8,"natural zero edge charge differs");
    }
    std::size_t checked=0;EpochGraph example;Budget budget;budget.maximum=3000;
    for(const auto edge:{std::pair<OrbitMask,OrbitMask>{12,23},{13,49},{23,23},{28,2},{33,28},{37,33},{38,12}}){
        auto a=orbit_value(edge.first),b=orbit_value(edge.second);require(budget.reserve(1,orbit_edge_cost(a,b)),"fixture edge budget");OrbitNode node;node.following=edge.second;if(edge.first==13||edge.first==28)node.event=CalTerminal{0,0,1};example.nodes.emplace(edge.first,std::move(node));}
    OrbitReserve reserve=[&](std::size_t n,std::size_t bytes){return budget.reserve(n,bytes);};for(const auto root:{38ul,37ul,13ul})example.close(Z(root),reserve);
    require(budget.bytes==2973,"counterexample changed");checked+=graph_check(example,budget);
    std::mt19937_64 random(202610223331ull);
    for(unsigned trial=0;trial<10000;++trial){const auto n=std::size_t(1+random()%128);EpochGraph graph;Budget saved;saved.maximum=n*258+random()%(n*190+1);
        for(std::size_t j=0;j<n;++j){OrbitNode node;node.following=random()%n;if(random()%7==0)node.event=CalTerminal{0,0,1};const auto size=orbit_edge_cost(orbit_value(j),orbit_value(node.following));require(saved.reserve(1,size),"random edge budget");graph.nodes.emplace(j,std::move(node));}
        OrbitReserve charge=[&](std::size_t nodes,std::size_t bytes){return saved.reserve(nodes,bytes);};for(std::size_t k=0;k<n*2;++k)graph.close(random()%n,charge);
        checked+=graph_check(graph,saved);
    }
    std::cout<<"PASS 10001 graph budgets; "<<checked<<" navigation checks\n";return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
