/* Included in the L0 control compiler after its cone and matrix helpers. */
bool affine_geometric_recipe(ControlRecipe& recipe,Work& work){
    const auto n=recipe.matrix.size(),cells=times(n,n);
    if(!n)return false;
    const auto multiply=[&](const Mat& before,std::size_t live){
        work.charge(times(n,cells));
        work.space(times(live,cells),0,work.limits.clock_bits);
        return matmul(before,recipe.matrix);
    };
    auto tail=recipe.matrix;
    for(std::size_t k=1;k<n;++k){
        tail=multiply(tail,3);
        if(bits(tail)>work.limits.clock_bits)return false;
    }
    std::vector<Mat> powers;
    powers.reserve(7);
    powers.push_back(std::move(tail));
    for(std::size_t period:{1u,2u}){
        while(powers.size()<=3*period){
            auto next=multiply(powers.back(),powers.size()+2);
            if(bits(next)>work.limits.clock_bits)return false;
            powers.push_back(std::move(next));
        }
        const auto& a=powers[0];const auto& b=powers[period];
        const auto& c=powers[2*period];const auto& d=powers[3*period];
        work.charge(times(4,cells));
        Z gain,x,y,remainder,scaled;
        bool matches=true;
        for(std::size_t i=0;i<n&&matches;++i)for(std::size_t j=0;j<n;++j){
            mpz_add(x.v,a[i][j].v,c[i][j].v);mpz_submul_ui(x.v,b[i][j].v,2);
            mpz_add(y.v,b[i][j].v,d[i][j].v);mpz_submul_ui(y.v,c[i][j].v,2);
            if(!mpz_sgn(x.v))matches=!mpz_sgn(y.v);
            else if(!mpz_sgn(gain.v)){
                mpz_tdiv_qr(gain.v,remainder.v,y.v,x.v);
                matches=mpz_cmp_ui(gain.v,1)>0&&!mpz_sgn(remainder.v);
            }else{
                mpz_mul(scaled.v,gain.v,x.v);matches=mpz_cmp(scaled.v,y.v)==0;
            }
            if(!matches)break;
        }
        if(!matches||!mpz_sgn(gain.v))continue;
        Z shift,scale;
        mpz_sub_ui(shift.v,gain.v,1);mpz_mul(scale.v,shift.v,shift.v);
        std::vector<ControlClock> clocks;
        clocks.reserve(recipe.forms.size());
        auto cost=std::size_t(0);
        for(const auto& form:recipe.forms){
            work.charge(times(3*period,cells));
            work.space(plus(times(powers.size()+2,cells),times(clocks.size()+1,3*n*period)),0,
                       work.limits.clock_bits);
            ControlClock clock;clock.warm=n;clock.period=period;clock.factor=gain;
            for(std::size_t r=0;r<period;++r){
                auto arow=rowmul(form,powers[r]);
                auto brow=rowmul(form,powers[r+period]);
                auto crow=rowmul(form,powers[r+2*period]);
                for(std::size_t j=0;j<n;++j){
                    auto& aa=arow[j];auto& bb=brow[j];auto& cc=crow[j];
                    mpz_add(cc.v,cc.v,aa.v);mpz_submul_ui(cc.v,bb.v,2);
                    mpz_sub(bb.v,bb.v,aa.v);mpz_mul(bb.v,bb.v,scale.v);mpz_submul(bb.v,shift.v,cc.v);
                    mpz_mul(aa.v,aa.v,scale.v);mpz_sub(aa.v,aa.v,cc.v);
                }
                if(std::max({bits(arow),bits(brow),bits(crow)})>work.limits.clock_bits)return false;
                clock.bases.push_back(std::move(arow));
                clock.drifts.push_back(std::move(brow));
                clock.seconds.push_back(std::move(crow));
            }
            cost=plus(cost,plus(128,plus(matbytes(clock.bases),plus(matbytes(clock.drifts),matbytes(clock.seconds)))));
            clocks.push_back(std::move(clock));
        }
        work.retained_bytes=plus(work.retained_bytes,cost);
        work.space();
        recipe.warm=n;recipe.period=period;recipe.clocks=std::move(clocks);
        recipe.affine_geometric=recipe.admitted=true;
        return true;
    }
    return false;
}

bool early_affine_geometric(const ControlRecipe& recipe,Work& work){
    std::map<Vector,std::size_t,ControlRowLess> forms;
    for(std::size_t i=0;i<recipe.forms.size();++i)forms.emplace(recipe.forms[i],i);
    struct Danger {const ControlClock* clock;std::size_t residue;unsigned relation;};
    std::vector<Danger> dangers;
    for(const auto& predicate:recipe.predicates){
        if(predicate.relation==2||(predicate.relation==0&&row_nonnegative(predicate.form)))continue;
        const auto& clock=recipe.clocks[forms.at(predicate.form)];
        for(std::size_t r=0;r<clock.period;++r)if(!row_nonnegative(clock.drifts[r]))
            dangers.push_back({&clock,r,predicate.relation});
    }
    if(dangers.empty())return true;
    Cone cone;
    for(const auto& predicate:recipe.predicates)if(!impose(cone,predicate,predicate.form))return true;
    for(const auto& predicate:recipe.predicates){
        const auto& clock=recipe.clocks[forms.at(predicate.form)];
        for(std::size_t r=0;r<clock.period;++r){
            const auto& c=clock.seconds[r];
            if(predicate.relation==2){
                if(!equality(cone,clock.bases[r])||!equality(cone,clock.drifts[r])||!equality(cone,c))return true;
            }else if(!inequality(cone,c,false))return true;
        }
    }
    for(const auto& danger:dangers){
        const auto& clock=*danger.clock;
        const auto r=danger.residue;
        auto late=cone;
        if(!equality(late,clock.seconds[r])||!inequality(late,neg(clock.drifts[r]),true))continue;
        auto threshold=clock.bases[r];
        for(std::size_t j=0;j<threshold.size();++j)mpz_addmul_ui(threshold[j].v,clock.drifts[r][j].v,16);
        if(inequality(late,std::move(threshold),danger.relation==1)&&work.feasible(std::move(late))!=0)return false;
    }
    return true;
}
