/* Admission probes using the production Word and Ledger. */
enum class StructureRoute { guards, face, history_four, late };

static void structure_census(StructureRoute route) {
    using namespace d0::l0;
    using Clock = std::chrono::steady_clock;
    const auto ns = [](Clock::time_point start) {
        return std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now()-start).count();
    };
    std::size_t word,width,count,queries;
    while(std::cin>>word) {
        const bool guards=route==StructureRoute::guards;
        if(!(std::cin>>width>>count>>queries)||!width||!queries||(!guards&&queries!=1))
            throw std::invalid_argument("invalid structural census header");
        std::vector<pid_row> rows(count);
        for(auto& row:rows)for(unsigned role=0;role<3;++role) {
            if(!(std::cin>>row.size[role])||row.size[role]>2)
                throw std::invalid_argument("invalid structural census row arity");
            for(unsigned j=0;j<row.size[role];++j)
                if(!(std::cin>>row.variable[role][j])||row.variable[role][j]>=width)
                    throw std::invalid_argument("invalid structural census row variable");
        }
        auto ledger=std::make_shared<Ledger>();
        const auto live=gmp_live;
        gmp_peak=live;
        auto start=Clock::now();
        Program plan(width,rows,Limits(),ledger);
        const auto constructor=ns(start);
        long long cooking=0, first_cook=0;
        std::vector<unsigned> kinds;
        kinds.reserve(queries);
        Vector values(width);
        for(std::size_t query=0;query<queries;++query) {
            if(guards)for(auto& value:values) {
                unsigned bit;
                if(!(std::cin>>bit)||bit>1)throw std::invalid_argument("invalid immutable guard value");
                mpz_set_ui(value.v,bit);
            }
            start=Clock::now();
            if(guards)kinds.push_back(plan.prepare_guards(values));
            else if(route==StructureRoute::face)kinds.push_back(plan.prepare_composed_face());
            else if(route==StructureRoute::history_four)kinds.push_back(plan.prepare_history_four());
            else kinds.push_back(plan.prepare_late());
            const auto elapsed=ns(start);
            if(query==0)first_cook=elapsed;
            cooking+=elapsed;
        }
        std::cout<<word<<' '<<constructor<<' '<<cooking<<' '<<ledger->nodes()<<' '<<ledger->bytes()
                 <<' '<<plan.retained_bytes()<<' '<<gmp_peak-live<<' '<<first_cook;
        for(auto kind:kinds)std::cout<<' '<<kind;
        std::cout<<'\n';
    }
    if(!std::cin.eof())throw std::invalid_argument("invalid structural census WordID");
}
