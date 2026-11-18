/* Isolated production admission and original-PC checks for the tail64 census. */
static void next_census(){
    using namespace d0::l0;
    using Clock=std::chrono::steady_clock;
    const auto ns=[](Clock::time_point start){
        return std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now()-start).count();
    };
    std::size_t word,width,count;
    unsigned stage,depth,checks,repeats;
    while(std::cin>>word){
        if(!(std::cin>>width>>count>>stage>>depth>>checks>>repeats)||stage>6||depth>3||checks>1)
            throw std::invalid_argument("invalid next census header");
        std::vector<pid_row> rows(count);
        for(auto& row:rows)for(unsigned role=0;role<3;++role){
            if(!(std::cin>>row.size[role])||row.size[role]>2)
                throw std::invalid_argument("invalid next census row arity");
            for(unsigned j=0;j<row.size[role];++j){
                if(!(std::cin>>row.variable[role][j])||row.variable[role][j]>=width)
                    throw std::invalid_argument("invalid next census row variable");
            }
        }
        try{
            auto ledger=std::make_shared<Ledger>();
            const auto live=gmp_live;
            gmp_peak=live;
            auto start=Clock::now();
            Program plan(width,rows,Limits(),ledger);
            const auto constructor=ns(start);
            start=Clock::now();
            const auto kind=plan.prepare_next(stage,depth);
            const auto cook=ns(start);
            const auto retained=gmp_live-live,peak=gmp_peak-live;
            const auto admitted_stage=plan.next_stage(),admitted_depth=plan.next_depth();
            const auto admitted_nodes=ledger->nodes(),admitted_bytes=ledger->bytes();
            std::size_t tested_state=0,tested_bounded=0,tested_global=0,late=0;
            std::vector<std::string> dates;
            if(checks)for(unsigned entry=0;entry<5;++entry){
                Vector x(width);
                for(std::size_t i=0;i<width;++i){
                    const auto n=static_cast<unsigned long>((word%97+i*23+entry*31)%97);
                    if(!entry)mpz_set_ui(x[i].v,1+(n%13));
                    else if(entry==1)mpz_set_ui(x[i].v,n%5?1:0);
                    else if(entry==2)mpz_set_ui(x[i].v,n%9);
                    else if(entry==3)mpz_set_ui(x[i].v,n%2?0:1+n%17);
                    else if(n%3)mpz_setbit(x[i].v,65+n%23);
                }
                const unsigned long horizon=257;
                std::vector<unsigned long> first(width,horizon+1);
                std::vector<Vector> states;
                states.push_back(x);
                for(unsigned long step=0;step<=horizon;++step){
                    for(std::size_t stop=0;stop<width;++stop)
                        if(first[stop]>horizon&&!mpz_sgn(states.back()[stop].v))first[stop]=step;
                    if(step<horizon){
                        unsigned long elapsed=0;
                        states.push_back(oracle(rows,states.back(),1,width,elapsed));
                    }
                }
                for(unsigned long t:{0ul,1ul,3ul,31ul,horizon})for(std::size_t stop=0;stop<=width;++stop){
                    const auto variable=stop<width?std::optional<std::size_t>(stop):std::nullopt;
                    const bool found=variable&&first[stop]<=t;
                    const auto step=found?first[stop]:t;
                    const Z limit(t);
                    const auto state=plan.evaluate(x,limit.v,variable);
                    require(state.terminated==found&&mpz_cmp_ui(state.steps.v,step)==0&&
                            same(state.values,states[step]),"next census literal state mismatch");
                    ++tested_state;
                    if(variable){
                        const auto date=plan.first_zero(x,limit.v,stop);
                        require((date.status==Status::found)==found&&(!found||mpz_cmp_ui(date.steps.v,step)==0),
                                "next census literal bounded date mismatch");
                        ++tested_bounded;
                    }
                }
                if(kind&&entry<4)for(std::size_t stop=0;stop<width;++stop){
                    const auto date=plan.first_zero_global(x,stop);
                    require(date&&date->status!=Status::up_to,"next census certificate did not decide globally");
                    if(first[stop]<=horizon){
                        require(date->status==Status::found&&mpz_cmp_ui(date->steps.v,first[stop])==0,
                                "next census literal global date mismatch");
                    }else if(date->status==Status::found){
                        require(mpz_cmp_ui(date->steps.v,horizon)>0&&mpz_cmp_ui(date->steps.v,100000)<=0,
                                "next census late date outside oracle budget");
                        unsigned long elapsed=0;
                        const auto end=oracle(rows,x,mpz_get_ui(date->steps.v),stop,elapsed);
                        require(!mpz_sgn(end[stop].v)&&mpz_cmp_ui(date->steps.v,elapsed)==0,
                                "next census literal late date mismatch");
                        ++late;
                    }
                    dates.push_back(date->status==Status::found?date->steps.str():"-");
                    ++tested_global;
                }
            }
            long long warm_state=0,warm_date=0;
            std::size_t warm_bytes=0;
            if(repeats&&width&&!rows.empty()){
                Vector x(width);
                for(std::size_t i=0;i<width;++i)mpz_set_ui(x[i].v,1+static_cast<unsigned long>((word%97+i*23)%13));
                const Z limit(1025);
                const auto stop=static_cast<std::size_t>(rows.front().variable[0][0]);
                const auto run_state=[&]{return plan.evaluate(x,limit.v);};
                const auto run_date=[&]{return plan.first_zero_global(x,stop);};
                auto state=run_state();
                start=Clock::now();
                for(unsigned i=0;i<repeats;++i)state=run_state();
                warm_state=ns(start);
                if(kind){
                    auto date=run_date();
                    start=Clock::now();
                    for(unsigned i=0;i<repeats;++i)date=run_date();
                    warm_date=ns(start);
                    require(bool(date),"next census warmed certificate was lost");
                }
                unsigned long elapsed=0;
                const auto reference=oracle(rows,x,1025,width,elapsed);
                require(mpz_cmp(state.steps.v,limit.v)==0&&same(state.values,reference),
                        "next census warmed state disagrees with literal evaluation");
                warm_bytes=ledger->bytes();
            }
            std::cout<<word<<' '<<admitted_stage<<' '<<kind<<' '<<admitted_depth<<' '<<constructor<<' '<<cook<<' '
                     <<admitted_nodes<<' '<<retained<<' '<<peak<<' '<<tested_state<<' '<<tested_bounded<<' '
                     <<tested_global<<' '<<late<<' '<<warm_state<<' '<<warm_date<<' '<<warm_bytes<<' ';
            for(const auto& date:dates)std::cout<<date<<',';
            std::cout<<'_'<<' '<<admitted_bytes<<'\n';
        }catch(const std::exception& e){
            throw std::runtime_error("next census WordID "+std::to_string(word)+": "+e.what());
        }
    }
    if(!std::cin.eof())throw std::invalid_argument("invalid next census WordID");
}
