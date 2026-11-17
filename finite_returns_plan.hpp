#ifndef PID_FINITE_RETURNS_PLAN_HPP
#define PID_FINITE_RETURNS_PLAN_HPP
namespace pid_finite_returns {
class Plan {
    using B=d0::Z;using V=d0::Vector;using Mat=d0::Matrix;
    using Changed=std::function<void(const d0::SupportGraph*)>;
    std::shared_ptr<const Rows> owned_rows;
    Changed changed_;
    void changed(const d0::SupportGraph* support=nullptr)const{if(changed_)changed_(support);}
public:
    struct Mode;
    const Rows& rows;
    std::size_t width;
    Spec spec;
    std::shared_ptr<const Ops> ops;
    std::map<std::vector<int>,std::shared_ptr<Mode>> modes;
    std::map<std::string,std::shared_ptr<Plan>> faces;
    std::map<std::string,Kernel> ordinary_faces;
    std::map<std::string,std::optional<std::size_t>> guard_events;
    std::unique_ptr<MonomialDescriptor> monomial;
    Plan(const Rows&r,std::size_t n,Spec s,std::shared_ptr<const Ops>o={},Changed notify={})
        :changed_(std::move(notify)),rows(r),width(n),spec(std::move(s)),ops(std::move(o)){
        if(!spec.kind||spec.width!=n)throw std::invalid_argument("finite return certificate dimensions");
    }
    Plan(Rows&&r,std::size_t n,Spec s,std::shared_ptr<const Ops>o={},Changed notify={})
        :owned_rows(std::make_shared<const Rows>(std::move(r))),changed_(std::move(notify)),
         rows(*owned_rows),width(n),spec(std::move(s)),ops(std::move(o)){
        if(!spec.kind||spec.width!=n)throw std::invalid_argument("finite return certificate dimensions");
    }
    V apply(const V&values,const B&steps){
        check(values);
        if(mpz_sgn(steps.v)<0)throw std::invalid_argument("negative finite-return horizon");
        if(detail::zero(steps))return values;
        if(spec.kind==2)return mono().apply(values,steps);
        Result result;
        switch(spec.kind){
        case 1:result=comparable(values,steps,std::nullopt);break;
        case 3:result=euclid(values,steps,std::nullopt);break;
        case 4:result=guarded(values,steps,std::nullopt);break;
        default:throw std::logic_error("finite return kind");
        }
        d0::numeric_limit::check_state(result.values);
        return std::move(result.values);
    }
    V apply(const V&values,mpz_srcptr steps){B t;mpz_set(t.v,steps);return apply(values,t);}
    bool first_zero(const V&values,std::size_t variable,B&answer){check(values);if(variable>=width)throw std::out_of_range("finite return variable");
        if(detail::zero(values[variable])){mpz_set_ui(answer.v,0);return true;}bool consumed=false;for(const auto&r:rows)for(unsigned k=0;k<r.size[0];++k)consumed|=r.variable[0][k]==variable;if(!consumed)return false;
        // The caller's quota applies to real inputs, not to internal states
        // or algebra used solely to prove a date.
        d0::numeric_limit::Scope comparisons(0);
        if(spec.kind==2)return mono().first_zero(values,variable,answer);Result r;
        if(spec.kind==1)r=comparable(values,std::nullopt,variable);else if(spec.kind==3)r=euclid(values,std::nullopt,variable);else if(spec.kind==4)r=guarded(values,std::nullopt,variable);else throw std::logic_error("finite return kind");
        if(!r.zero)return false;answer=std::move(*r.zero);return true;
    }
    MonomialDescriptor&monomial_descriptor(){return mono();}
    std::shared_ptr<Plan>face_for(const B&positive){using namespace detail;B allowed;for(auto v:spec.guards)set(allowed,v);B excess;mpz_com(excess.v,allowed.v);mpz_and(excess.v,excess.v,positive.v);
        if(spec.kind!=4||mpz_sgn(positive.v)<0||!zero(excess))throw std::invalid_argument("invalid terminal guard face");auto id=key(positive.v);auto f=faces.find(id);if(f!=faces.end())return f->second;if(ordinary_faces.count(id))return {};
        Rows frozen;for(auto r:rows){bool enabled=true;for(unsigned k=0;k<r.size[1];++k)enabled&=bit(positive,r.variable[1][k]);if(enabled){r.size[1]=0;frozen.push_back(r);}}
        auto certificate=recognize(width,frozen);if(certificate){auto p=std::make_shared<Plan>(std::move(frozen),width,std::move(*certificate),ops,changed_);faces.emplace(id,p);changed();return p;}
        for(const auto&r:frozen)if(r.size[0]==2)throw std::logic_error("terminal guard face not admitted");ordinary_faces.emplace(id,intern(ops,matrix(frozen,width)));changed();return {};
    }
    std::optional<std::size_t>guard_event_for(const B&mask0){using namespace detail;B positive;std::set<std::size_t>writes;for(const auto&r:rows)for(unsigned k=0;k<r.size[2];++k)writes.insert(r.variable[2][k]);std::vector<std::size_t>inactive;
        for(auto v:spec.guards)if(bit(mask0,v))set(positive,v);else if(writes.count(v))inactive.push_back(v);if(spec.kind!=4||inactive.empty())throw std::invalid_argument("invalid terminal guard clock source");return guard_event(mask0,positive,inactive);}
private:
    struct Result {V values;std::optional<B> zero;};
    void check(const V&x)const{
        if(x.size()!=width)throw std::invalid_argument("finite return input width");
        for(const auto&v:x)if(mpz_sgn(v.v)<0)throw std::invalid_argument("negative finite return input");
        d0::numeric_limit::check_state(x);
    }
    MonomialDescriptor&mono(){
        if(!monomial){
            d0::numeric_limit::Scope structural(0);
            monomial=std::make_unique<MonomialDescriptor>(rows,width,spec.pc,spec.p,spec.q,spec.a,spec.b);
            changed();
        }
        return *monomial;
    }
    Result euclid(V values,std::optional<B>steps,std::optional<std::size_t>variable){using namespace detail;B elapsed;const auto&matrices=*spec.euclid;
        auto one=[&](){values=literal(rows,std::move(values)).values;mpz_add_ui(elapsed.v,elapsed.v,1);if(steps)mpz_sub_ui(steps->v,steps->v,1);return variable&&zero(values[*variable]);};
        for(std::size_t k=0;k<spec.warmup;++k){if(steps&&zero(*steps))return {values,{}};if(one())return {{},elapsed};}
        auto first=rows[spec.pc].variable[0][spec.orientation],second=rows[spec.pc].variable[0][1-spec.orientation];
        while(!steps||!zero(*steps)){auto cut=mv(matrices.pre,values);auto a=cut[first],b=cut[second];
            if(zero(a)||zero(b)){auto count=steps?minimum(size(spec.tail_h),*steps):size(spec.tail_h);auto n=index(count);for(std::size_t k=0;k<n;++k){values=mv(matrices.background,values);elapsed=elapsed+num(1);if(steps)*steps=*steps-num(1);else if(zero(values[*variable]))return {{},elapsed};}return {values,{}};}
            if(a>=b){if(one())return {{},elapsed};continue;}B length=(b-num(1))/a;if(steps)length=minimum(length,*steps);
            auto count=index(minimum(size(spec.polynomial),length));for(std::size_t k=0;k<count;++k){values=mv(matrices.repeat,values);elapsed=elapsed+num(1);length=length-num(1);if(steps)*steps=*steps-num(1);else if(zero(values[*variable]))return {{},elapsed};}
            if(zero(length))continue;auto next=mv(matrices.repeat,values),following=mv(matrices.repeat,next);V d(width),dd(width);
            for(std::size_t i=0;i<width;++i){d[i]=next[i]-values[i];dd[i]=following[i]-num(2)*next[i]+values[i];}
            if(variable){auto root=quadratic(values[*variable],d[*variable],dd[*variable],length);if(root)return {{},elapsed+*root};}
            B triangle=length*(length-num(1))/num(2);for(std::size_t i=0;i<width;++i)values[i]=values[i]+length*d[i]+triangle*dd[i];elapsed=elapsed+length;if(steps)*steps=*steps-length;
        }return {values,{}};
    }
    std::optional<std::size_t>guard_event(const B&mask,const B&positive,const std::vector<std::size_t>&inactive){
        using namespace detail;
        B bits=mask,previous;
        for(std::size_t delay=1;delay<=2*width+2;++delay){
            mpz_set(previous.v,bits.v);
            for(const auto& row:rows){
                bool enabled=true;
                for(unsigned k=0;k<row.size[1];++k)enabled&=bit(positive,row.variable[1][k]);
                for(unsigned k=0;k<row.size[0];++k)enabled&=bit(bits,row.variable[0][k]);
                if(!enabled)continue;
                if(row.size[0]==1)clear(bits,row.variable[0][0]);
                for(unsigned k=0;k<row.size[2];++k)set(bits,row.variable[2][k]);
            }
            for(auto v:inactive)if(bit(bits,v))return delay;
            // The enabled guards are frozen, so this pass will repeat the same mask.
            if(bits==previous)return {};
        }
        return {};
    }
    Result guarded(V values,std::optional<B>steps,std::optional<std::size_t>variable){using namespace detail;B elapsed;std::set<std::size_t>writes;for(const auto&r:rows)for(unsigned k=0;k<r.size[2];++k)writes.insert(r.variable[2][k]);
        for(;;){B positive;std::vector<std::size_t>inactive;for(auto v:spec.guards)if(!zero(values[v]))set(positive,v);else if(writes.count(v))inactive.push_back(v);std::optional<std::size_t>event;
            if(!inactive.empty()){auto mask0=mask(values,width);auto id=key(mask0.v);auto at=guard_events.find(id);if(at==guard_events.end()){at=guard_events.emplace(id,guard_event(mask0,positive,inactive)).first;changed();}event=at->second;}
            if(event){auto count=steps?minimum(size(*event),*steps):size(*event);auto n=index(count);for(std::size_t k=0;k<n;++k){values=literal(rows,std::move(values)).values;mpz_add_ui(elapsed.v,elapsed.v,1);if(variable&&zero(values[*variable]))return {{},elapsed};}
                if(steps){*steps=*steps-count;if(zero(*steps))return {values,{}};}continue;}
            auto id=key(positive.v);auto f=faces.find(id);auto ordinary=ordinary_faces.find(id);
            if(f==faces.end()&&ordinary==ordinary_faces.end()){Rows frozen;for(auto r:rows){bool enabled=true;for(unsigned k=0;k<r.size[1];++k)enabled&=bit(positive,r.variable[1][k]);if(enabled){r.size[1]=0;frozen.push_back(r);}}
                auto certificate=recognize(width,frozen);if(certificate)f=faces.emplace(id,std::make_shared<Plan>(std::move(frozen),width,std::move(*certificate),ops,changed_)).first;
                else{for(const auto&r:frozen)if(r.size[0]==2)throw std::logic_error("terminal guard certificate face not admitted");ordinary=ordinary_faces.emplace(id,intern(ops,matrix(frozen,width))).first;}
                changed();}
            if(f!=faces.end()){if(!variable)return {f->second->apply(values,*steps),{}};B answer;if(!f->second->first_zero(values,*variable,answer))return {{},{}};return {{},elapsed+answer};}
            const auto&kernel=ordinary->second;if(!variable)return {detail::apply(ops,kernel,values,*steps),{}};
            auto m=mask(values,width);B answer;if(ops&&ops->zero){if(!ops->zero(kernel,m.v,*variable,answer))return {{},{}};return {{},elapsed+answer};}
            std::set<std::string>seen;for(std::size_t k=0;seen.insert(key(m.v)).second;++k){if(!bit(m,*variable))return {{},elapsed+size(k)};B following;
                for(std::size_t i=0;i<width;++i)for(std::size_t j=0;j<width;++j)if(bit(m,j)&&!zero(kernel.matrix->a[i*width+j])){set(following,i);break;}m=std::move(following);}
            return {{},{}};
        }
    }

public:
    using Cycle=d0::SupportCycle;
    using Node=d0::SupportNode;
    struct Edge {B following;Kernel kernel;};
    struct Route {std::size_t prefix=0,period=0;B cycle_mask;std::optional<std::size_t>zero;};
    struct Capped {
        B cap;
        std::map<const Mat*,std::vector<Mat>>powers;
        explicit Capped(const B&c):cap(c){}
        const Mat&power(const Kernel&k,std::size_t bit0){using namespace detail;auto&sq=powers[k.matrix.get()];if(sq.empty()){sq.push_back(*k.matrix);for(auto&v:sq[0].a)if(v>cap)v=cap;}
            while(sq.size()<=bit0)sq.push_back(mm(sq.back(),sq.back(),&cap));return sq[bit0];}
        V apply(const Kernel&k,V x,B count){using namespace detail;
            if(mpz_cmp_ui(count.v,1)==0)return mv(*k.matrix,x,&cap);
            clip(x,cap);std::size_t bit0=0;while(!zero(count)){if(mpz_odd_p(count.v))x=mv(power(k,bit0),x,&cap);mpz_fdiv_q_2exp(count.v,count.v,1);++bit0;}return x;}
    };
    struct Mode {
        Plan*plan;
        std::vector<int>signs;
        B larger;
        std::size_t count,width,size,lag;
        std::map<std::string,Edge>edges;
        std::map<std::pair<std::string,std::size_t>,Edge>blocks;
        std::shared_ptr<d0::SupportGraph>graph;
        std::optional<V>shared_columns;
        std::optional<Kernel>fixed;
        std::unique_ptr<std::map<const Mat*,std::optional<pid_positive_fir::Clock>>>fir;
        explicit Mode(Plan*p,const std::vector<int>&s):plan(p),signs(s),count(s.size()),width(p->width),size(p->width),lag(0){using namespace detail;
            for(const auto&row:p->spec.gamma)for(const auto&channel:row)lag=std::max(lag,channel.size()-1);
            if(count>std::numeric_limits<std::size_t>::max()-size||(count&&lag>(std::numeric_limits<std::size_t>::max()-size-count)/count))throw std::length_error("return history extent exceeds address space");size+=count*lag;
            for(std::size_t j=0;j<count;++j)if(signs[j])set(larger,p->spec.banks[j][signs[j]>0?0:1]);bool guarded=false;for(const auto&r:p->rows)guarded|=r.size[1]!=0;
            if(!guarded){auto e=edge(B());fixed=e.kernel;V columns(width);auto n=e.kernel.matrix->n;for(std::size_t i=0;i<width;++i)for(std::size_t j=0;j<width;++j)if(!zero(e.kernel.matrix->a[i*n+j]))set(columns[j],i);shared_columns=columns;if(p->ops&&p->ops->support)graph=p->ops->support(columns);}
            if(!graph)graph=std::make_shared<d0::SupportGraph>();}
        Edge edge(const B&mask0){using namespace detail;if(fixed){B following;for(std::size_t j=0;j<width;++j)if(bit(mask0,j))mpz_ior(following.v,following.v,(*shared_columns)[j].v);return {following,*fixed};}
            auto id=key(mask0.v);auto found=edges.find(id);if(found!=edges.end())return found->second;
            auto n=size+count;Mat lifted=eye(n);std::vector<V>symbolic(size,V(size));for(std::size_t i=0;i<size;++i)mpz_set_ui(symbolic[i][i].v,1);std::vector<V>flows(count),debits(count,V(size));B following=mask0;
            std::map<std::size_t,std::size_t>positions;for(std::size_t j=0;j<count;++j)positions[plan->spec.pcs[j]]=j;
            for(std::size_t pc=0;pc<plan->rows.size();++pc){const auto&r=plan->rows[pc];V amount;bool positive=false;
                if(r.size[0]==2){auto j=positions.at(pc);for(std::size_t i=0;i<count;++i)for(std::size_t age=0;age<plan->spec.gamma[j][i].size();++age){const auto&c=plan->spec.gamma[j][i][age];if(zero(c))continue;
                        const auto&term=age?symbolic[width+(age-1)*count+i]:flows[i];if(term.empty())throw std::logic_error("noncausal current-pass return");for(std::size_t k=0;k<size;++k)mpz_addmul(debits[j][k].v,c.v,term[k].v);}
                    auto source=plan->spec.banks[j][signs[j]>0?1:0];amount=symbolic[source];positive=bit(following,source);flows[j]=amount;
                    for(unsigned k=0;k<2;++k){symbolic[r.variable[0][k]]=V(size);clear(following,r.variable[0][k]);}}
                else{bool enabled=true;for(unsigned k=0;k<r.size[1];++k)enabled&=bit(following,r.variable[1][k])||bit(larger,r.variable[1][k]);if(!enabled)continue;
                    auto source=r.variable[0][0];amount=symbolic[source];positive=bit(following,source);symbolic[source]=V(size);clear(following,source);}
                for(unsigned k=0;k<r.size[2];++k){auto v=r.variable[2][k];for(std::size_t z=0;z<size;++z)symbolic[v][z]=symbolic[v][z]+amount[z];if(positive)set(following,v);}}
            for(std::size_t age=lag;age>1;--age)for(std::size_t j=0;j<count;++j){symbolic[width+(age-1)*count+j]=V(size);mpz_set_ui(symbolic[width+(age-1)*count+j][width+(age-2)*count+j].v,1);}
            if(lag)for(std::size_t j=0;j<count;++j)symbolic[width+j]=flows[j];
            for(std::size_t i=0;i<size;++i)for(std::size_t j=0;j<size;++j)lifted.a[i*n+j]=std::move(symbolic[i][j]);
            for(std::size_t i=0;i<count;++i)for(std::size_t j=0;j<size;++j)lifted.a[(size+i)*n+j]=std::move(debits[i][j]);
            auto& saved=edges.emplace(std::move(id),Edge{following,intern(plan->ops,std::move(lifted))}).first->second;
            plan->changed();return saved;
        }
        const Edge&block(const B&mask0,std::size_t steps){using namespace detail;auto key0=std::make_pair(key(mask0.v),steps);auto known=blocks.find(key0);if(known!=blocks.end())return known->second;
            Edge answer;if(!steps)answer={mask0,intern(plan->ops,eye(size+count))};else if(steps==1)answer=edge(mask0);else{const auto&first=block(mask0,steps/2);const auto&second=block(first.following,steps-steps/2);answer.following=second.following;answer.kernel=intern(plan->ops,mm(*second.kernel.matrix,*first.kernel.matrix));}
            auto& saved=blocks.emplace(std::move(key0),std::move(answer)).first->second;
            plan->changed();return saved;
        }
        Route walk(const B&start,const std::optional<B>&limit,const std::optional<std::size_t>&variable,const V&input,const V&fuel,const B&cap){using namespace detail;
            B current=start;std::vector<B>states;std::map<std::string,std::size_t>seen;V debit(count);Capped capped(cap);
            const bool has_fuel=any(fuel);std::optional<V> probe;
            auto&nodes=graph->nodes;while(!nodes.count(key(current.v))&&!seen.count(key(current.v))){if(variable&&!bit(current,*variable)&&!bit(larger,*variable))return {states.size(),0,B(),states.size()};if(limit&&size_t_equal(*limit,states.size()))return {states.size(),0,B(),{}};
                seen.emplace(key(current.v),states.size());states.push_back(current);const auto&e=edge(current);current=e.following;
                if(has_fuel){auto advance0=dot(e.kernel,probe?*probe:input,num(1),&capped);probe=std::move(advance0.first);debit=add(debit,advance0.second,&cap);if(crosses(fuel,debit))return {states.size(),0,B(),{}};}}
            if(!states.empty())plan->changed(shared_columns&&plan->ops&&plan->ops->support?graph.get():nullptr);
            auto join=nodes.find(key(current.v));if(join==nodes.end()){auto begin=seen.at(key(current.v));auto cycle=std::make_shared<Cycle>();cycle->states.assign(states.begin()+begin,states.end());
                auto smallest=std::min_element(cycle->states.begin(),cycle->states.end(),[](const B&a,const B&b){return a<b;});std::rotate(cycle->states.begin(),smallest,cycle->states.end());
                for(std::size_t phase=0;phase<cycle->states.size();++phase){auto at=cycle->states[phase];nodes.emplace(key(at.v),Node{edge(at).following,0,phase,cycle});}
                states.resize(begin);}
            for(std::size_t k=states.size();k-->0;){auto at=states[k];auto successor=edge(at).following;const auto&next=nodes.at(key(successor.v));nodes.emplace(key(at.v),Node{successor,next.distance+1,next.phase,next.cycle});}
            const auto&node=nodes.at(key(start.v));Route result;result.prefix=node.distance;result.period=node.cycle->states.size();result.cycle_mask=node.cycle->states[node.phase];
            if(variable&&!bit(larger,*variable))result.zero=raw_first_zero(start,*variable);
            return result;
        }
        std::optional<std::size_t>raw_first_zero(const B&start,std::size_t variable){using namespace detail;
            if(!bit(start,variable))return std::size_t(0);
            auto&cache=graph->zero_times[variable];constexpr auto never=std::numeric_limits<std::size_t>::max();
            const auto initial=cache.find(key(start.v));
            if(initial!=cache.end())return initial->second==never?std::nullopt:std::optional<std::size_t>(initial->second);
            plan->changed(shared_columns&&plan->ops&&plan->ops->support?graph.get():nullptr);
            B current=start;std::vector<std::string>path;std::map<std::string,std::size_t>seen;
            for(;;){auto id=key(current.v);if(cache.count(id))break;if(!bit(current,variable)){cache.emplace(id,0);break;}auto repeated=seen.find(id);
                if(repeated!=seen.end()){for(std::size_t i=repeated->second;i<path.size();++i)cache.emplace(path[i],never);path.resize(repeated->second);break;}
                seen.emplace(id,path.size());path.push_back(id);current=graph->nodes.at(id).successor;}
            for(std::size_t i=path.size();i-->0;){const auto&node=graph->nodes.at(path[i]);auto suffix=cache.at(key(node.successor.v));cache.emplace(path[i],suffix==never?never:suffix+1);}
            auto result=cache.at(key(start.v));if(result==never)return {};return result;
        }
        static bool size_t_equal(const B&a,std::size_t b){auto n=detail::size(b);return mpz_cmp(n.v,a.v)==0;}
        std::pair<V,V>dot(const Kernel&k,const V&values,const B&steps,Capped*capped=nullptr){V x=values;x.resize(size+count);auto y=capped?capped->apply(k,std::move(x),steps):detail::apply(plan->ops,k,x,steps);
            V debit;debit.reserve(count);for(std::size_t i=size;i<y.size();++i)debit.push_back(std::move(y[i]));y.resize(size);return {std::move(y),std::move(debit)};}
        std::pair<V,V>advance(const Route&r,const B&mask0,V values,const B&steps,Capped*capped=nullptr){using namespace detail;V debit(count);auto first=minimum(size_t_number(r.prefix),steps);
            if(!zero(first)){auto out=dot(block(mask0,index(first)).kernel,values,num(1),capped);values=std::move(out.first);debit=std::move(out.second);}if(steps<=size_t_number(r.prefix))return {values,debit};
            if(!r.period)throw std::logic_error("finite return bounded route overrun");B remaining=steps-size_t_number(r.prefix),turns=remaining/size_t_number(r.period),tail=remaining%size_t_number(r.period);
            if(!zero(turns)){auto out=dot(block(r.cycle_mask,r.period).kernel,values,turns,capped);values=std::move(out.first);debit=add(debit,out.second,capped?&capped->cap:nullptr);}
            if(!zero(tail)){auto out=dot(block(r.cycle_mask,index(tail)).kernel,values,num(1),capped);values=std::move(out.first);debit=add(debit,out.second,capped?&capped->cap:nullptr);}return {values,debit};
        }
        static B size_t_number(std::size_t n){return detail::size(n);}
        std::optional<B>event(const Route&r,const B&mask0,const V&values,const V&fuel,const std::optional<B>&limit,const B&cap){using namespace detail;
            if(!any(fuel)||(limit&&zero(*limit)))return {};Capped capped(cap);auto spent=[&](const B&k){return advance(r,mask0,values,k,&capped).second;};auto hits=[&](const B&k){return crosses(fuel,spent(k));};
            B lower=num(1),upper,mu=size_t_number(r.prefix),period=size_t_number(r.period);
            if(!r.period||(limit&&*limit<=mu)){upper=limit?minimum(mu,*limit):mu;if(!hits(upper))return {};}
            else if(r.prefix&&hits(mu))upper=mu;
            else{auto initial=advance(r,mask0,values,mu,&capped);V remaining=fuel;for(std::size_t j=0;j<count;++j)remaining[j]=zero(fuel[j])?num(0):maximum(num(0),fuel[j]-initial.second[j]);
                const auto&op=block(r.cycle_mask,r.period).kernel;std::optional<B>turns;if(limit)turns=(*limit-mu)/period;
                auto critical=cycle_event(op,initial.first,remaining,turns,capped);
                if(!critical){if(!limit||*limit==mu+*turns*period)return {};lower=mu+*turns*period+num(1);upper=*limit;if(!hits(upper))return {};}
                else{lower=mu+(*critical-num(1))*period+num(1);upper=mu+*critical*period;}
            }
            while(lower<upper){B middle=(lower+upper)/num(2);if(hits(middle))upper=middle;else lower=middle+num(1);}return lower;
        }
        std::optional<B>cycle_event(const Kernel&op,const V&values,const V&fuel,const std::optional<B>&limit,Capped&capped){using namespace detail;
            if(limit&&zero(*limit))return {};
            if(count==1&&lag){if(!fir)fir=std::make_unique<std::map<const Mat*,std::optional<pid_positive_fir::Clock>>>();auto at=fir->find(op.matrix.get());
                if(at==fir->end())at=fir->emplace(op.matrix.get(),pid_positive_fir::Clock::recognize(*op.matrix,size,width,4)).first;
                if(at->second)return at->second->first_crossing(values,fuel[0],limit);}
            auto early=dot(op,values,size_t_number(size),&capped).second,later=dot(op,values,num(2)*size_t_number(size),&capped).second;
            if(!crosses(fuel,later)){bool grows=false;for(std::size_t j=0;j<count;++j)grows|=!zero(fuel[j])&&later[j]>early[j];if(!grows)return {};}
            auto square_dot=[&](std::size_t bit0,const V&x){V lifted=x;lifted.resize(size+count);auto y=mv(capped.power(op,bit0),lifted,&capped.cap);V debit(y.begin()+size,y.end());y.resize(size);return std::make_pair(std::move(y),std::move(debit));};
            std::size_t bit0=0;if(limit)bit0=mpz_sizeinbase(limit->v,2)-1;else while(!crosses(fuel,square_dot(bit0,values).second))++bit0;
            B elapsed;V state=values,accumulated(count);for(std::size_t j=bit0+1;j-->0;){B n;mpz_setbit(n.v,static_cast<mp_bitcnt_t>(j));if(limit&&elapsed+n>*limit)continue;
                auto following=square_dot(j,state);auto total=add(accumulated,following.second,&capped.cap);if(!crosses(fuel,total)){elapsed=elapsed+n;state=std::move(following.first);accumulated=std::move(total);}}
            if(limit&&elapsed==*limit)return {};return elapsed+num(1);
        }
    };
private:
    V encode(const V&values,const V&gaps,const std::vector<V>&history,std::size_t lag,const B*cap=nullptr){using namespace detail;V state=values;
        for(std::size_t j=0;j<gaps.size();++j){auto coord=spec.banks[j][sign(gaps[j])>0?0:1];B magnitude;mpz_abs(magnitude.v,gaps[j].v);state[coord]=state[coord]-magnitude;}
        for(std::size_t age=1;age<=lag;++age)for(std::size_t j=0;j<gaps.size();++j)state.push_back(age<=history.size()?history[history.size()-age][j]:num(0));if(cap)clip(state,*cap);return state;
    }
    V decode(const V&state,const V&gaps){using namespace detail;V values(state.begin(),state.begin()+width);for(std::size_t j=0;j<gaps.size();++j){auto coord=spec.banks[j][sign(gaps[j])>0?0:1];B magnitude;mpz_abs(magnitude.v,gaps[j].v);values[coord]=values[coord]+magnitude;}return values;}
    std::pair<V,V>replay(V state,V gaps,const B&cap){using namespace detail;auto old=state;auto count=gaps.size();auto lag=(state.size()-width)/count;V flows(count);std::map<std::size_t,std::size_t>positions;for(std::size_t j=0;j<count;++j)positions[spec.pcs[j]]=j;
        auto positive=[&](std::size_t v){for(std::size_t j=0;j<count;++j){if(v==spec.banks[j][0])return !zero(state[v])||sign(gaps[j])>0;if(v==spec.banks[j][1])return !zero(state[v])||sign(gaps[j])<0;}return !zero(state[v]);};
        for(std::size_t pc=0;pc<rows.size();++pc){const auto&r=rows[pc];B q;if(r.size[0]==2){auto j=positions.at(pc);B increment;for(std::size_t i=0;i<count;++i)for(std::size_t age=0;age<spec.gamma[j][i].size();++age){const auto&c=spec.gamma[j][i][age];if(!zero(c)){const auto&f=age?old[width+(age-1)*count+i]:flows[i];increment=minimum(cap,increment+c*f);}}
                auto h=gaps[j];auto u=spec.banks[j][0],v=spec.banks[j][1];q=sign(h)>0?state[v]:minimum(state[u],minimum(cap,state[v]-h));gaps[j]=sign(h)>0?num(1):minimum(num(1),h+increment);
                for(unsigned k=0;k<2;++k)state[r.variable[0][k]]=num(0);flows[j]=q;
            }else{bool enabled=true;for(unsigned k=0;k<r.size[1];++k)enabled&=positive(r.variable[1][k]);if(!enabled)continue;q=state[r.variable[0][0]];state[r.variable[0][0]]=num(0);}
            for(unsigned k=0;k<r.size[2];++k){auto&v=state[r.variable[2][k]];v=minimum(cap,v+q);}}
        if(lag){for(std::size_t j=0;j<count;++j)state[width+j]=flows[j];for(std::size_t age=2;age<=lag;++age)for(std::size_t j=0;j<count;++j)state[width+(age-1)*count+j]=old[width+(age-2)*count+j];}return {state,gaps};
    }
    Result comparable(V values,std::optional<B>steps,std::optional<std::size_t>variable){using namespace detail;B elapsed;std::vector<V>history;V gaps(spec.banks.size());std::vector<bool>oriented;
        for(std::size_t j=0;j<spec.banks.size();++j)oriented.push_back(spec.banks[j][0]==rows[spec.pcs[j]].variable[0][0]);
        for(std::size_t k=0;k<spec.horizon;++k){if(steps&&zero(*steps))return {values,{}};auto one=literal(rows,std::move(values),true);values=std::move(one.values);history.push_back(std::move(one.flows));for(std::size_t j=0;j<gaps.size();++j)gaps[j]=oriented[j]?one.gaps[j]:-one.gaps[j];
            elapsed=elapsed+num(1);if(steps)*steps=*steps-num(1);else if(zero(values[*variable]))return {{},elapsed};}
        std::size_t lag=0;for(const auto&row:spec.gamma)for(const auto&channel:row)lag=std::max(lag,channel.size()-1);std::optional<B>cap;if(variable){cap=num(1);for(const auto&h:gaps)*cap=maximum(*cap,maximum(-h,num(0))+num(1));}
        V state=encode(values,gaps,history,lag,cap?&*cap:nullptr);if(cap)for(auto&h:gaps)h=minimum(num(1),h);
        while(!steps||!zero(*steps)){std::vector<int>signs;for(const auto&h:gaps)signs.push_back(sign(h));auto at=modes.find(signs);if(at==modes.end())at=modes.emplace(signs,std::make_shared<Mode>(this,signs)).first;auto&mode=*at->second;V fuel(gaps.size());
            for(std::size_t j=0;j<gaps.size();++j){bool enabled=false;for(const auto&channel:spec.gamma[j])enabled|=any(channel);if(enabled)fuel[j]=sign(gaps[j])<0?-gaps[j]:num(zero(gaps[j])?1:0);}
            B threshold=num(1);for(const auto&f:fuel)threshold=maximum(threshold,f+num(1));if(cap)threshold=*cap;auto mask0=mask(state,width);V probe=state;clip(probe,threshold);auto route=mode.walk(mask0,steps,variable,probe,fuel,threshold);
            std::optional<B>limit=steps;if(!steps&&route.zero)limit=size(*route.zero);if(!route.period)limit=limit?minimum(*limit,size(route.prefix)):size(route.prefix);
            auto event=mode.event(route,mask0,probe,fuel,limit,threshold);
            if(!event){if(variable)return {{},route.zero?std::optional<B>(elapsed+size(*route.zero)):std::nullopt};auto out=mode.advance(route,mask0,state,*steps);state=std::move(out.first);gaps=add(gaps,out.second);return {decode(state,gaps),{}};}
            if(*event>num(1)){std::optional<Capped>capped;if(cap)capped.emplace(*cap);auto out=mode.advance(route,mask0,state,*event-num(1),capped?&*capped:nullptr);state=std::move(out.first);
                for(std::size_t j=0;j<gaps.size();++j)gaps[j]=!cap||sign(gaps[j])<=0?gaps[j]+out.second[j]:num(1);}
            if(!cap){auto one=literal(rows,decode(state,gaps),true);for(std::size_t j=0;j<gaps.size();++j)gaps[j]=oriented[j]?one.gaps[j]:-one.gaps[j];std::vector<V>past;
                for(std::size_t age=lag;age>0;--age){V flow;for(std::size_t j=0;j<gaps.size();++j)flow.push_back(state[width+(age-1)*gaps.size()+j]);past.push_back(std::move(flow));}past.push_back(std::move(one.flows));state=encode(one.values,gaps,past,lag);
            }else{auto out=replay(std::move(state),std::move(gaps),*cap);state=std::move(out.first);gaps=std::move(out.second);}
            elapsed=elapsed+*event;if(steps)*steps=*steps-*event;else{auto physical=mask(state,width);for(std::size_t j=0;j<gaps.size();++j)if(!zero(gaps[j]))set(physical,spec.banks[j][sign(gaps[j])>0?0:1]);if(!bit(physical,*variable))return {{},elapsed};}
        }return {decode(state,gaps),{}};
    }
};
}
#endif
