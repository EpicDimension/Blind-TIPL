/* Deep shared-prefix ownership test, including graph-independent route lifetimes. */
#include "l0_generic.cpp"
#define main original_generic_test_main
#include "test_l0_generic_native.cpp"
#undef main
using namespace d0::l0;
int main(){try{std::size_t checked=0;
    for(auto n:{std::size_t(65536),std::size_t(100000)})for(bool terminal:{false,true})for(unsigned order=0;order<3;++order){
        auto graph=std::make_unique<EpochGraph>();
        for(std::size_t j=0;j<n;++j){OrbitNode node;node.following=std::min(j+1,n-1);if(terminal&&j+1==n)node.event=CalTerminal{0,0,1};graph->nodes.emplace(j,std::move(node));}
        OrbitReserve reserve=[](std::size_t,std::size_t){return true;};
        for(std::size_t j=n;j>0;--j)graph->close(orbit_value(j-1),reserve);
        std::vector<std::pair<std::size_t,std::shared_ptr<OrbitRoute>>> roots;
        for(auto j:{std::size_t(0),n/3,2*n/3,n-1})roots.emplace_back(j,graph->nodes.at(j).route);
        const auto wire=export_orbit(*graph);require(!wire.empty(),"empty wire");
        for(const auto&root:roots){
            require(root.second->periodic()!=terminal,"route terminal tag differs");
            if(terminal){require(root.second->terminal()==n-1,"terminal mask differs");
                Z boundary;set_size(boundary,n-1-root.first);auto exact=graph->known(orbit_value(root.first),boundary,root.second);
                require(!exact.terminal&&mpz_cmp(exact.words.v,boundary.v)==0,"terminal fired at the wrong word boundary");
                mpz_add_ui(boundary.v,boundary.v,1);auto next=graph->known(orbit_value(root.first),boundary,root.second);
                require(next.terminal&&mpz_cmp_ui(next.words.v,static_cast<unsigned long>(n-1-root.first))==0,"terminal event was not recovered");}
        }

        if(order!=0)graph.reset();
        for(const auto&root:roots)for(unsigned long count:{0ul,1ul,17ul,131071ul}){
            const auto expected=std::min<std::size_t>(root.first+count,n-1);
            require(root.second->after(Z(count))==expected,"external shared route changed");++checked;
        }
        Z huge;mpz_setbit(huge.v,8192);
        for(const auto&root:roots){require(root.second->after(huge)==n-1,"huge external route changed");++checked;}
        if(order==2)std::reverse(roots.begin(),roots.end());
        roots.clear();graph.reset();
    }
    std::cout<<"PASS "<<checked<<" lifetime/navigation checks\n";return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
