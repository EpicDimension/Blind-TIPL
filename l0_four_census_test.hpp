/* Test driver for isolated admissions in the four-group tail64 census. */
static void four_census(){
    std::size_t word,width,count;
    unsigned depth,mask;
    while(std::cin>>word){
        if(!(std::cin>>width>>count>>depth>>mask)||depth>2||!mask||mask>15)
            throw std::invalid_argument("invalid four-group census header");
        std::vector<pid_row> rows(count);
        for(auto& row:rows)for(unsigned role=0;role<3;++role){
            if(!(std::cin>>row.size[role])||row.size[role]>2)
                throw std::invalid_argument("invalid four-group census row arity");
            for(unsigned j=0;j<row.size[role];++j){
                if(!(std::cin>>row.variable[role][j]))
                    throw std::invalid_argument("truncated four-group census row");
            }
        }
        auto ledger=std::make_shared<d0::l0::Ledger>();
        d0::l0::Program plan(width,rows,d0::l0::Limits(),ledger);
        const auto live=gmp_live;
        gmp_peak=live;
        const auto start=std::chrono::steady_clock::now();
        unsigned kind=0;
        if((mask&3)==3){
            if(plan.prepare_phase())kind=plan.phase_kind();
        }else if((mask&1)&&plan.prepare_phase(1))kind=1;
        else if((mask&2)&&plan.prepare_phase(2))kind=2;
        if(!kind){
            if((mask&12)==12){
                if(plan.prepare_extended(depth,0))kind=plan.extended_depth(2)?3:4;
            }else if((mask&4)&&plan.prepare_extended(depth,2))kind=3;
            else if((mask&8)&&plan.prepare_extended(depth,3))kind=4;
        }
        const auto ns=std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now()-start).count();
        std::cout<<word<<' '<<kind<<' '<<ns<<' '<<ledger->nodes()<<' '
                 <<ledger->bytes()<<' '<<gmp_peak-live<<'\n';
    }
    if(!std::cin.eof())throw std::invalid_argument("invalid four-group census WordID");
}
