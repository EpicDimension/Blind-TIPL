/* Internal: exact finite-support calendar. Included inside l0_generic.cpp's
   anonymous namespace; no public ABI and no dependency on study prototypes. */
struct CalGuard {std::size_t variable,reader;bool expected;};
struct CalAction {
    std::size_t phase=0,pc=0;bool enabled=false,left=true;
    std::vector<CalGuard> guards;std::optional<std::size_t> comparison;
    std::vector<std::pair<std::size_t,std::size_t>> promotions;
};
struct EpochGraph;
struct CalData {
    FrozenRows matrix,forms;std::vector<CalAction> actions;
    std::vector<std::optional<std::size_t>> stops;
    std::size_t width=0,phases=1,warm=0;
    std::vector<std::shared_ptr<Clock>> clocks,outputs;
    bool proved=false;
};
using EpochMap=std::map<std::string,std::shared_ptr<EpochGraph>>;
struct CalWord {
    std::shared_ptr<CalData> data;
    std::shared_ptr<EpochMap> epoch_data;
    FrozenRows& matrix;FrozenRows& forms;std::vector<CalAction>& actions;
    std::vector<std::optional<std::size_t>>& stops;
    std::size_t& width;std::size_t& phases;std::size_t& warm;
    std::vector<std::shared_ptr<Clock>>& clocks;std::vector<std::shared_ptr<Clock>>& outputs;bool&proved;
    std::vector<Predicate> tests;std::vector<unsigned char> choices;
    std::optional<std::size_t> stop;
    std::size_t orbit_ident=0;
    explicit CalWord(std::shared_ptr<CalData> payload=std::make_shared<CalData>(),
                     std::shared_ptr<EpochMap> graphs={}):
        data(std::move(payload)),epoch_data(std::move(graphs)),matrix(data->matrix),forms(data->forms),actions(data->actions),stops(data->stops),width(data->width),phases(data->phases),warm(data->warm),clocks(data->clocks),outputs(data->outputs),proved(data->proved){}
    CalWord(const CalWord&other):CalWord(other.data,other.epoch_data){tests=other.tests;choices=other.choices;stop=other.stop;orbit_ident=other.orbit_ident;}
    CalWord(CalWord&&other)noexcept:CalWord(std::move(other.data),std::move(other.epoch_data)){tests=std::move(other.tests);choices=std::move(other.choices);stop=other.stop;orbit_ident=other.orbit_ident;}
    CalWord&operator=(const CalWord&)=delete;
    // Build a separate value so the references can bind to the interned data
    // without replacing a live CalWord through an existing pointer.
    CalWord with_data(std::shared_ptr<CalData>payload)&&{
        CalWord result(std::move(payload),std::move(epoch_data));
        result.tests=std::move(tests);
        result.choices=std::move(choices);
        result.stop=stop;
        result.orbit_ident=orbit_ident;
        return result;
    }
    const EpochMap& epochs()const{if(epoch_data)return *epoch_data;static const EpochMap empty;return empty;}
};
std::size_t hash_cal_data(const CalData&word)noexcept{
    std::size_t hash=word.width;
    const auto add=[&](std::size_t value){hash^=value+static_cast<std::size_t>(0x9e3779b9u)+(hash<<6)+(hash>>2);};
    add(word.phases);
    for(const auto*matrix:{&word.matrix,&word.forms}){add(matrix->size());for(const auto&row:*matrix)add(hash_form(row));}
    add(word.actions.size());
    for(const auto&a:word.actions){
        add(a.phase);add(a.pc);add(a.enabled);add(a.left);add(a.guards.size());
        for(const auto&g:a.guards){add(g.variable);add(g.reader);add(g.expected);}
        add(a.comparison.has_value());if(a.comparison)add(*a.comparison);
        add(a.promotions.size());for(const auto&p:a.promotions){add(p.first);add(p.second);}
    }
    add(word.stops.size());for(const auto&stop:word.stops){add(stop.has_value());if(stop)add(*stop);}
    return hash;
}
bool same_cal_data(const CalData&a,const CalData&b){
    if(a.width!=b.width||a.phases!=b.phases||a.matrix.size()!=b.matrix.size()||
       a.forms.size()!=b.forms.size()||a.actions.size()!=b.actions.size()||a.stops!=b.stops)return false;
    for(std::size_t i=0;i<a.matrix.size();++i)if(!same_vector(a.matrix[i],b.matrix[i]))return false;
    for(std::size_t i=0;i<a.forms.size();++i)if(!same_vector(a.forms[i],b.forms[i]))return false;
    for(std::size_t i=0;i<a.actions.size();++i){
        const auto&x=a.actions[i];const auto&y=b.actions[i];
        if(x.phase!=y.phase||x.pc!=y.pc||x.enabled!=y.enabled||x.left!=y.left||
           x.comparison!=y.comparison||x.promotions!=y.promotions||x.guards.size()!=y.guards.size())return false;
        for(std::size_t j=0;j<x.guards.size();++j){
            const auto&g=x.guards[j];const auto&h=y.guards[j];
            if(g.variable!=h.variable||g.reader!=h.reader||g.expected!=h.expected)return false;
        }
    }
    return true;
}
bool bit(const Z&mask,std::size_t i){return mpz_tstbit(mask.v,static_cast<mp_bitcnt_t>(i))!=0;}
void bit_set(Z&mask,std::size_t i){mpz_setbit(mask.v,static_cast<mp_bitcnt_t>(i));}
void bit_clear(Z&mask,std::size_t i){mpz_clrbit(mask.v,static_cast<mp_bitcnt_t>(i));}
const Vector& calendar_input(std::optional<Vector>& workspace,const Vector& finite,const Z& cap){
    if(!workspace){
        workspace.emplace();workspace->reserve(finite.size()+1);
        workspace->insert(workspace->end(),finite.begin(),finite.end());workspace->push_back(cap);
    }
    return *workspace;
}
CalWord compile_cal(std::size_t n,const std::vector<pid_row>&rows,const Vector&finite,
        const Z&initial_mask,const Z&cap,std::optional<std::size_t>stop,std::size_t phases,
        const std::vector<unsigned char>* choices=nullptr,const Vector* input=nullptr){
    CalWord out;auto&matrix=out.matrix.stage();out.width=n;out.phases=phases;matrix=identity(n+1);out.stop=stop;
    std::optional<Vector> workspace;Z mask=initial_mask;
    std::unordered_multimap<std::size_t,std::size_t> readers;std::size_t cursor=0;
    auto reader=[&](const Vector&row){
        const auto hash=hash_form(row);
        const auto range=readers.equal_range(hash);
        for(auto it=range.first;it!=range.second;++it)
            if(same_vector(row,out.forms[it->second]))return it->second;
        const auto id=out.forms.size();
        out.forms.push_back(row);
        readers.emplace(hash,id);
        return id;
    };
    auto test=[&](Vector form){normalize(form);if(is_zero(form))return false;bool pos;
        if(choices){if(cursor==choices->size()||(*choices)[cursor]>1)throw std::invalid_argument("invalid calendar PC decisions");pos=(*choices)[cursor++]!=0;}
        else pos=dot_sign(form,input?*input:calendar_input(workspace,finite,cap))>0;
        out.tests.push_back(Predicate{std::move(form),pos});out.choices.push_back(static_cast<unsigned char>(pos));return pos;};
    for(std::size_t phase=0;phase<phases;++phase){
        for(std::size_t pc=0;pc<rows.size();++pc){const auto&r=rows[pc];CalAction action;action.phase=phase;action.pc=pc;
            bool symbolic_zero=false;for(unsigned j=0;j<r.size[0];++j)if(is_zero(matrix[r.variable[0][j]])){symbolic_zero=true;break;}
            if(symbolic_zero){out.actions.push_back(std::move(action));continue;}
            action.enabled=true;
            for(unsigned j=0;j<r.size[1];++j){auto v=r.variable[1][j];bool pos=bit(mask,v)||test(matrix[v]);action.guards.push_back(CalGuard{v,reader(matrix[v]),pos});if(!pos){action.enabled=false;break;}}
            if(action.enabled){auto source=r.variable[0][0];
                if(r.size[0]==2){auto other=r.variable[0][1];if(bit(mask,source)&&bit(mask,other))throw std::invalid_argument("calendar has two BIG delta banks");
                    auto diff=subtract(matrix[source],matrix[other]);action.left=bit(mask,source)||bit(mask,other)?bit(mask,other):!test(diff);
                    action.comparison=reader(diff);if(!action.left)source=other;
                }
                const bool qbig=bit(mask,source);
                transfer_form(matrix,r,source);
                for(unsigned j=0;j<r.size[2];++j){auto v=r.variable[2][j];
                    auto above=matrix[v];mpz_sub_ui(above.back().v,above.back().v,1);
                    if(bit(mask,v)||qbig||test(above))bit_set(mask,v);
                    action.promotions.emplace_back(v,reader(above));
                }
                if(r.size[0]==1)bit_clear(mask,source);
            }out.actions.push_back(std::move(action));
        }
        out.stops.push_back(stop?std::optional<std::size_t>(reader(matrix[*stop])):std::nullopt);
    }
    if(choices&&cursor!=choices->size())throw std::invalid_argument("extra calendar PC decisions");return out;
}
template<class Rows> std::optional<Clock> simple_clock(const Rows&matrix,const Vector&reader,std::size_t bits,bool constant_one=false,const ClockMagnitude*known=nullptr){
    const auto n=matrix.size();std::vector<Vector> rows{reader};auto ensure=[&](std::size_t last){while(rows.size()<=last){auto next=rowmul(rows.back(),matrix);if(!bounded_bits(next,bits))return false;rows.push_back(std::move(next));}return true;};
    if(!clock_workspace_fits(matrix,reader,bits,n+2,known)&&!ensure(n+2))return std::nullopt;
    for(std::size_t h:{std::size_t(0),n}){if(!ensure(h+2))return std::nullopt;auto b=subtract(rows[h+1],rows[h]),c=subtract(rows[h+2],rows[h+1]);Z factor;
        if(is_zero(b)){if(!is_zero(c))continue;if(constant_one)mpz_set_ui(factor.v,1);}
        else{std::size_t j=0;while(!nonzero(b[j]))++j;if(!mpz_divisible_p(c[j].v,b[j].v))continue;mpz_divexact(factor.v,c[j].v,b[j].v);if(mpz_sgn(factor.v)<0)continue;
            bool valid=true;Z product;for(std::size_t k=0;k<n;++k){mpz_mul(product.v,factor.v,b[k].v);if(!equal(product,c[k])){valid=false;break;}}if(!valid)continue;}
        Clock clock;clock.warm=h;clock.factor=factor;clock.bases.push_back(rows[h]);clock.drifts.push_back(std::move(b));return clock;
    }return std::nullopt;
}
void prepare_cal(CalWord&word,std::size_t bits){
    const auto magnitude=clock_magnitude(word.matrix);
    word.clocks.reserve(word.forms.size());
    for(const auto&form:word.forms){
        auto clock=simple_clock(word.matrix,form,bits,true,&magnitude);
        if(!clock){std::vector<std::shared_ptr<Clock>>().swap(word.clocks);word.warm=0;return;}
        word.warm=std::max(word.warm,clock->warm);word.clocks.push_back(std::make_shared<Clock>(std::move(*clock)));
    }
    word.proved=true;word.outputs.reserve(word.width);Vector unit(word.width+1);
    for(std::size_t i=0;i<word.width;++i){
        if(i)mpz_set_ui(unit[i-1].v,0);mpz_set_ui(unit[i].v,1);
        auto clock=simple_clock(word.matrix,unit,bits,false,&magnitude);word.outputs.push_back(clock?std::make_shared<Clock>(std::move(*clock)):nullptr);
    }
}
std::size_t calendar_record_cost(const CalWord&word,bool include_word=true){
    std::unordered_set<const Vector*,FormPointerHash,FormPointerEqual> rows;
    std::size_t cost=128+128*word.tests.size();
    for(const auto* source:{&word.matrix,&word.forms})
        for(const auto& row:*source)if(rows.insert(&row).second&&include_word)cost+=form_cost(row);
    for(const auto& test:word.tests)if(rows.insert(&test.form).second)cost+=form_cost(test.form);
    if(!include_word)return cost;
    cost+=512+544*word.actions.size();
    Vector unit(word.width+1);
    for(std::size_t j=0;j<word.outputs.size();++j){
        if(j)mpz_set_ui(unit[j-1].v,0);mpz_set_ui(unit[j].v,1);
        cost+=proof_cost(word.outputs[j]?&*word.outputs[j]:nullptr,unit);
    }
    if(word.proved){cost+=64;for(const auto&clock:word.clocks)cost+=32+(nonzero(clock->factor)?(mpz_sizeinbase(clock->factor.v,2)+7)/8:0);}return cost;
}
struct CalTerminal {std::size_t phase=0,pc=0;unsigned kind=0;};
std::optional<CalTerminal> tag_step(const CalWord&word,const std::vector<pid_row>&rows,Z&mask,const std::vector<int>& signs,std::optional<std::size_t>stop){
    for(std::size_t at=0;at<word.actions.size();++at){const auto&a=word.actions[at];const auto&r=rows[a.pc];
        for(const auto&g:a.guards){const bool big=bit(mask,g.variable);if((!big&&signs[g.reader]<0)||(big||signs[g.reader]>0)!=g.expected)return CalTerminal{a.phase,a.pc,2};}
        if(a.enabled){bool qbig=false;if(r.size[0]==1){qbig=bit(mask,r.variable[0][0]);bit_clear(mask,r.variable[0][0]);}
            else{const bool ba=bit(mask,r.variable[0][0]),bb=bit(mask,r.variable[0][1]);if(ba&&bb)return CalTerminal{a.phase,a.pc,3};
                const bool left=ba||bb?bb:signs[*a.comparison]<=0;if(left!=a.left)return CalTerminal{a.phase,a.pc,2};}
            for(const auto&p:a.promotions)if(qbig||signs[p.second]>0)bit_set(mask,p.first);
        }
        const bool end=at+1==word.actions.size()||word.actions[at+1].phase!=a.phase;
        if(end&&stop&&!bit(mask,*stop)){const auto s=signs[*word.stops[a.phase]];if(s<=0)return CalTerminal{a.phase,a.pc,s==0?1u:3u};}
    }
    // Empty programs still have a full-pass boundary.
    if(word.actions.empty()&&stop&&!bit(mask,*stop)&&signs[*word.stops.back()]<=0)return CalTerminal{0,0,1};
    return std::nullopt;
}
int scalar_sign(const Z&a,const Z&d,const Z&factor,const Z&at){
    if(!nonzero(at)||!nonzero(d))return mpz_sgn(a.v);
    if(mpz_sgn(a.v)==mpz_sgn(d.v)||!nonzero(a))return mpz_sgn(d.v);
    Z cap,denom;mpz_abs(cap.v,a.v);mpz_abs(denom.v,d.v);mpz_cdiv_q(cap.v,cap.v,denom.v);mpz_add_ui(cap.v,cap.v,1);
    auto sum=scalar_sum_cap(factor,at.v,cap);mpz_mul(sum.v,sum.v,d.v);mpz_add(sum.v,sum.v,a.v);return mpz_sgn(sum.v);
}
void scalar_events(const Z&a,const Z&d,const Z&factor,const Z&length,std::vector<Z>& events){
    if(mpz_cmp_ui(length.v,1)<=0||!nonzero(d))return;Z end=length;mpz_sub_ui(end.v,end.v,1);
    if(!nonzero(factor)){Z after;mpz_add(after.v,a.v,d.v);if(mpz_sgn(after.v)!=mpz_sgn(a.v))events.emplace_back(1);return;}
    if(!nonzero(a)){events.emplace_back(1);return;}if(mpz_sgn(a.v)==mpz_sgn(d.v))return;
    Z target,denom;mpz_abs(target.v,a.v);mpz_abs(denom.v,d.v);mpz_cdiv_q(target.v,target.v,denom.v);
    auto cross=sum_index(factor,target,end);if(!cross)return;events.push_back(*cross);
    if(scalar_sign(a,d,factor,*cross)==0){mpz_add_ui(cross->v,cross->v,1);if(mpz_cmp(cross->v,length.v)<0)events.push_back(std::move(*cross));}
}
struct CalAnswer {Z mask,words;std::optional<CalTerminal> terminal;bool valid=false;std::size_t operations=0;};
using OrbitReserve=std::function<bool(std::size_t,std::size_t)>;
using OrbitMask=std::uint64_t;
using OrbitPath=std::vector<OrbitMask>;
OrbitMask orbit_mask(const Z&mask){OrbitMask value;if(!to_u64(mask,value))throw std::invalid_argument("calendar mask exceeds the compact cache width");return value;}
Z orbit_value(OrbitMask mask){Z value;set_u64(value,mask);return value;}
std::size_t orbit_edge_cost(const Z&mask,const Z&following){
    const auto bits=(nonzero(mask)?mpz_sizeinbase(mask.v,2):0)+(nonzero(following)?mpz_sizeinbase(following.v,2):0);
    return 256+(bits+7)/8;
}
struct OrbitRoute {
    enum class Kind:unsigned char {cycle,terminal,fixed,prefix,prefix_fixed,prefix_terminal};
    Kind kind;
    explicit OrbitRoute(Kind type):kind(type){}
    std::size_t distance()const;
    const OrbitRoute* tail()const;
    bool periodic()const;
    OrbitMask terminal()const;
    OrbitMask after(const Z&count)const;
    OrbitMask after_extended(const Z&count)const;
};
struct OrbitCycle final:OrbitRoute {
    std::size_t phase;
    std::shared_ptr<OrbitPath> states;
    OrbitCycle(std::shared_ptr<OrbitPath> path,std::size_t at):OrbitRoute(Kind::cycle),phase(at),states(std::move(path)){}
};
struct OrbitTerminal final:OrbitRoute {
    OrbitMask mask;
    explicit OrbitTerminal(OrbitMask value):OrbitRoute(Kind::terminal),mask(value){}
};
struct OrbitFixed final:OrbitRoute {
    OrbitMask mask;explicit OrbitFixed(OrbitMask value):OrbitRoute(Kind::fixed),mask(value){}
};
struct OrbitPrefix final:OrbitRoute {
    std::size_t length,offset;
    std::shared_ptr<OrbitPath> segment;
    // The immutable join chain owns end; constant prefixes store their mask instead.
    std::shared_ptr<OrbitRoute> join;union{const OrbitRoute* end;OrbitMask fixed;};
    ~OrbitPrefix(){while(join&&join.use_count()==1&&join->kind>=Kind::prefix){auto next=std::move(static_cast<OrbitPrefix*>(join.get())->join);join.reset();join=std::move(next);}}
    OrbitPrefix(std::size_t distance,std::size_t at,std::shared_ptr<OrbitPath> path,
                std::shared_ptr<OrbitRoute> next,const OrbitRoute* tail):
        OrbitRoute(tail->kind==Kind::fixed?Kind::prefix_fixed:tail->kind==Kind::terminal?Kind::prefix_terminal:Kind::prefix),length(distance),offset(at),segment(std::move(path)),join(std::move(next)){
        if(kind==Kind::prefix_fixed)fixed=static_cast<const OrbitFixed*>(tail)->mask;else if(kind==Kind::prefix_terminal)fixed=static_cast<const OrbitTerminal*>(tail)->mask;else end=tail;
    }
    OrbitPrefix(std::size_t distance,std::size_t at,std::shared_ptr<OrbitPath> path,
                std::shared_ptr<OrbitRoute> next,OrbitMask value,bool terminal=false):
        OrbitRoute(terminal?Kind::prefix_terminal:Kind::prefix_fixed),length(distance),offset(at),segment(std::move(path)),join(std::move(next)),fixed(value){}
};
std::size_t OrbitRoute::distance()const{return kind>=Kind::prefix?static_cast<const OrbitPrefix*>(this)->length:0;}
const OrbitRoute*OrbitRoute::tail()const{return kind>=Kind::prefix_fixed?nullptr:kind==Kind::prefix?static_cast<const OrbitPrefix*>(this)->end:this;}
bool OrbitRoute::periodic()const{return kind!=Kind::terminal&&kind!=Kind::prefix_terminal;}
OrbitMask OrbitRoute::terminal()const{if(kind==Kind::prefix_terminal)return static_cast<const OrbitPrefix*>(this)->fixed;if(kind==Kind::terminal)return static_cast<const OrbitTerminal*>(this)->mask;throw std::logic_error("cycle has no terminal mask");}
int orbit_compare(const Z&count,std::size_t value){if(value<=std::numeric_limits<unsigned long>::max())return mpz_cmp_ui(count.v,static_cast<unsigned long>(value));Z threshold;set_size(threshold,value);return mpz_cmp(count.v,threshold.v);}
std::size_t orbit_remainder(const Z&count,std::size_t period){if(period<=std::numeric_limits<unsigned long>::max())return mpz_fdiv_ui(count.v,static_cast<unsigned long>(period));Z divisor,remainder;set_size(divisor,period);mpz_mod(remainder.v,count.v,divisor.v);std::size_t value=0,words=0;mpz_export(&value,&words,1,sizeof value,0,0,remainder.v);return value;}
inline OrbitMask OrbitRoute::after(const Z&count)const{
    if(kind==Kind::fixed)return static_cast<const OrbitFixed*>(this)->mask;
    if(kind==Kind::terminal)return static_cast<const OrbitTerminal*>(this)->mask;
    if(kind>=Kind::prefix_fixed){const auto&prefix=*static_cast<const OrbitPrefix*>(this);
        if(prefix.length<=std::numeric_limits<unsigned long>::max()&&mpz_cmp_ui(count.v,static_cast<unsigned long>(prefix.length))>=0)return prefix.fixed;}
    return after_extended(count);
}
OrbitMask OrbitRoute::after_extended(const Z&count)const{
    const auto prefix=distance();
    if(orbit_compare(count,prefix)>=0){if(kind>=Kind::prefix_fixed)return static_cast<const OrbitPrefix*>(this)->fixed;const auto*last=tail();if(last->kind==Kind::terminal)return static_cast<const OrbitTerminal*>(last)->mask;
        if(last->kind==Kind::fixed)return static_cast<const OrbitFixed*>(last)->mask;
        const auto&loop=*static_cast<const OrbitCycle*>(last);const auto period=loop.states->size();
        const auto remainder=orbit_remainder(count,period);return (*loop.states)[(loop.phase+remainder+period-prefix%period)%period];}
    std::size_t remaining=0,words=0;mpz_export(&remaining,&words,1,sizeof remaining,0,0,count.v);const OrbitRoute*route=this;
    for(;;){if(route->kind<Kind::prefix)throw std::logic_error("short orbit prefix reached its tail");const auto&part=*static_cast<const OrbitPrefix*>(route);const auto size=part.segment->size()-part.offset;
        if(remaining<size)return (*part.segment)[part.offset+remaining];remaining-=size;route=part.join.get();}
}

// kind zero represents absence; every real terminal produced by tag_step is 1..3.
struct OrbitEvent {
    CalTerminal value;
    OrbitEvent()=default;
    OrbitEvent(const CalTerminal&event):value(event){}
    OrbitEvent(const std::optional<CalTerminal>&event){if(event)value=*event;}
    bool has_value()const{return value.kind!=0;}
    explicit operator bool()const{return has_value();}
    operator std::optional<CalTerminal>()const{return has_value()?std::optional<CalTerminal>(value):std::nullopt;}
};
struct OrbitNode {OrbitMask following=0;OrbitEvent event;std::shared_ptr<OrbitRoute> route;};
struct EpochGraph {
    std::map<OrbitMask,OrbitNode> nodes;std::vector<int> signs;
    std::size_t computations=0,hits=0,route_hits=0;
    std::pair<Z,std::optional<CalTerminal>> next(const CalWord&word,const std::vector<pid_row>&rows,
                const Z&mask,const OrbitReserve&reserve,std::size_t max_nodes){
        if(word.width>64)throw std::invalid_argument("calendar word exceeds the compact cache width");const auto key=orbit_mask(mask);
        auto hit=nodes.find(key);if(hit!=nodes.end()){++hits;return {orbit_value(hit->second.following),hit->second.event};}
        Z following=mask;auto event=tag_step(word,rows,following,signs,word.stop);++computations;
        const auto following_key=orbit_mask(following);if(nodes.size()<max_nodes&&reserve(1,orbit_edge_cost(mask,following)))nodes.emplace(key,OrbitNode{following_key,event,{}});return {std::move(following),event};
    }
    void prefix(OrbitPath&&path,const std::shared_ptr<OrbitRoute>&join,const OrbitReserve&reserve){
        if(path.empty()||!join)return;for(const auto mask:path)if(!nodes.count(mask))return;
        if(!reserve(0,144*path.size()+64))return;
        // Retain the exact-sized path when possible without keeping spare capacity.
        auto segment=path.capacity()==path.size()?std::make_shared<OrbitPath>(std::move(path)):
                                                 std::make_shared<OrbitPath>(path);
        auto child=join;
        const bool fixed=join->kind>=OrbitRoute::Kind::prefix_fixed;
        const auto end=fixed?nullptr:join->kind==OrbitRoute::Kind::prefix?static_cast<const OrbitPrefix*>(join.get())->end:join.get();
        const auto value=fixed?static_cast<const OrbitPrefix*>(join.get())->fixed:0;
        for(std::size_t j=segment->size();j>0;--j){std::shared_ptr<OrbitRoute> route;
            if(fixed)route=std::make_shared<OrbitPrefix>(child->distance()+1,j-1,segment,join,value,join->kind==OrbitRoute::Kind::prefix_terminal);
            else route=std::make_shared<OrbitPrefix>(child->distance()+1,j-1,segment,join,end);
            nodes[(*segment)[j-1]].route=route;child=std::move(route);}
    }
    std::shared_ptr<OrbitRoute> cycle(const OrbitPath&path,std::size_t split,const OrbitReserve&reserve){
        const auto length=path.size()-split;for(std::size_t j=split;j<path.size();++j)if(!nodes.count(path[j]))return {};
        if(!reserve(0,144*length+64))return {};if(length==1){auto route=std::make_shared<OrbitFixed>(path[split]);nodes[path[split]].route=route;return route;}auto shared=std::make_shared<OrbitPath>(path.begin()+split,path.end());std::size_t first=0;
        for(std::size_t j=1;j<shared->size();++j)if((*shared)[j]<(*shared)[first])first=j;std::rotate(shared->begin(),shared->begin()+first,shared->end());
        for(std::size_t j=0;j<shared->size();++j)nodes[(*shared)[j]].route=std::make_shared<OrbitCycle>(shared,j);return nodes[path[split]].route;
    }
    void close(OrbitMask current,const OrbitReserve&reserve,const std::set<OrbitMask>*allowed=nullptr){
        OrbitPath path;std::map<OrbitMask,std::size_t> positions;
        for(;;){auto key=current;auto node=nodes.find(key);if(node==nodes.end()||(allowed&&!allowed->count(key)))return;
            if(node->second.route){prefix(std::move(path),node->second.route,reserve);return;}
            auto repeated=positions.find(key);if(repeated!=positions.end()){
                auto join=cycle(path,repeated->second,reserve);
                path.resize(repeated->second);
                prefix(std::move(path),join,reserve);
                return;
            }
            if(node->second.event){if(reserve(0,128)){node->second.route=std::make_shared<OrbitTerminal>(current);}prefix(std::move(path),node->second.route,reserve);return;}
            positions.emplace(key,path.size());path.push_back(current);current=node->second.following;
        }
    }
    void close(const Z&start,const OrbitReserve&reserve){close(orbit_mask(start),reserve);}
    void restore_closed(const std::set<OrbitMask>&allowed,const OrbitReserve&reserve){
        // Heads first prevent sorted masks from splitting a retained prefix.
        std::set<OrbitMask> incoming;
        for(const auto mask:allowed){const auto&node=nodes.at(mask);if(!node.event&&allowed.count(node.following))incoming.insert(node.following);}
        for(const auto mask:allowed)if(!incoming.count(mask)&&!nodes.at(mask).route)close(mask,reserve,&allowed);
        for(const auto mask:allowed)if(!nodes.at(mask).route)close(mask,reserve,&allowed);
        for(const auto mask:allowed)if(!nodes.at(mask).route)throw std::invalid_argument("calendar closed routes exceed budget");
    }
    CalAnswer known(const Z&,const Z&count,const std::shared_ptr<OrbitRoute>&route){
        ++route_hits;CalAnswer out;out.valid=true;if(!route->periodic()&&orbit_compare(count,route->distance())>0){out.mask=orbit_value(route->terminal());set_size(out.words,route->distance());out.terminal=nodes.at(route->terminal()).event;}
        else{out.mask=orbit_value(route->after(count));out.words=count;}return out;
    }
    CalAnswer run(const CalWord&word,const std::vector<pid_row>&rows,const Z&start,const Z&length,
                  const OrbitReserve&reserve,std::size_t max_nodes){
        CalAnswer out;out.mask=start;out.valid=true;OrbitMask checkpoint=orbit_mask(start);std::size_t power=1,period=0;
        while(mpz_cmp(out.words.v,length.v)<0){auto node=nodes.find(orbit_mask(out.mask));if(node!=nodes.end()&&node->second.route){Z remaining;mpz_sub(remaining.v,length.v,out.words.v);auto tail=known(out.mask,remaining,node->second.route);mpz_add(tail.words.v,tail.words.v,out.words.v);tail.operations=out.operations;close(start,reserve);return tail;}
            Z before=out.mask;auto edge=next(word,rows,out.mask,reserve,max_nodes);out.mask=std::move(edge.first);++out.operations;
            if(edge.second){out.mask=std::move(before);out.terminal=edge.second;close(start,reserve);return out;}
            mpz_add_ui(out.words.v,out.words.v,1);++period;
            if(checkpoint==orbit_mask(out.mask)){close(start,reserve);Z remaining;mpz_sub(remaining.v,length.v,out.words.v);const auto tail=orbit_remainder(remaining,period);
                for(std::size_t j=0;j<tail;++j){auto follow=next(word,rows,out.mask,reserve,max_nodes);out.mask=std::move(follow.first);++out.operations;if(follow.second)throw std::logic_error("terminal inside cached checked orbit");}out.words=length;return out;}
            if(period==power){checkpoint=orbit_mask(out.mask);if(power<=std::numeric_limits<std::size_t>::max()/2)power*=2;period=0;}
        }close(start,reserve);return out;
    }
};
void wire_orbit_mask(std::string&out,OrbitMask mask){
    if constexpr(sizeof(OrbitMask)<=sizeof(std::size_t))wire_int(out,static_cast<std::size_t>(mask));
    else{
        out.push_back(1);
        std::size_t bytes=0;
        for(auto remaining=mask;remaining;remaining>>=8)++bytes;
        wire_u(out,bytes);
        for(std::size_t j=0;j<bytes;++j){out.push_back(static_cast<char>(mask&255));mask>>=8;}
    }
}
std::string export_orbit(const EpochGraph&graph){
    std::string out;
    wire_tuple(out,3);
    wire_int(out,1);
    wire_tuple(out,graph.nodes.size());
    std::size_t closed=0;
    for(const auto& [mask,node]:graph.nodes){
        wire_tuple(out,3);
        wire_orbit_mask(out,mask);
        wire_orbit_mask(out,node.following);
        wire_int(out,node.event?1:0);
        if(node.route)++closed;
    }
    wire_tuple(out,closed);
    for(const auto& [mask,node]:graph.nodes)if(node.route)wire_orbit_mask(out,mask);
    return out;
}
CalAnswer epoch_orbit(const CalWord&word,const std::vector<pid_row>&rows,const Z&start,
        const std::vector<int>&signs,const Z&length,std::optional<std::size_t>stop){
    CalAnswer out;out.mask=start;out.valid=true;if(!nonzero(length))return out;
    Z tortoise=start;std::size_t power=1,period=0;
    while(mpz_cmp(out.words.v,length.v)<0){Z before=out.mask;auto terminal=tag_step(word,rows,out.mask,signs,stop);++out.operations;
        if(terminal){out.mask=std::move(before);out.terminal=terminal;return out;}
        mpz_add_ui(out.words.v,out.words.v,1);++period;
        if(equal(tortoise,out.mask)){
            Z remain;mpz_sub(remain.v,length.v,out.words.v);Z divisor;set_size(divisor,period);mpz_mod(remain.v,remain.v,divisor.v);
            while(nonzero(remain)){auto unexpected=tag_step(word,rows,out.mask,signs,stop);++out.operations;if(unexpected)throw std::logic_error("checked tag cycle acquired a terminal");mpz_sub_ui(remain.v,remain.v,1);}
            out.words=length;return out;
        }
        if(period==power){tortoise=out.mask;if(power<=std::numeric_limits<std::size_t>::max()/2)power*=2;period=0;}
    }return out;
}
CalAnswer calendar(CalWord&word,const std::vector<pid_row>&rows,const Vector&initial,
        const Z&mask,const Z&length,std::optional<std::size_t>stop,
        const OrbitReserve&reserve,std::size_t max_nodes){
    CalAnswer out;out.mask=mask;if(!word.proved)return out;out.valid=true;Vector current=initial;
    for(std::size_t j=0;j<word.warm&&mpz_cmp_ui(length.v,static_cast<unsigned long>(j))>0;++j){
        std::vector<int> signs;for(const auto&form:word.forms){const auto value=dot(form,current);signs.push_back(mpz_sgn(value.v));}Z before=out.mask;
        auto terminal=tag_step(word,rows,out.mask,signs,stop);++out.operations;if(terminal){out.mask=std::move(before);out.terminal=terminal;return out;}
        current=matvec(word.matrix,current);mpz_add_ui(out.words.v,out.words.v,1);
    }
    if(equal(out.words,length))return out;auto next=matvec(word.matrix,current);auto drift=subtract(next,current);
    std::vector<std::pair<Z,Z>> coefficients;std::vector<Z> events{Z()};Z remain;mpz_sub(remain.v,length.v,out.words.v);events.push_back(remain);
    for(std::size_t j=0;j<word.forms.size();++j){auto a=dot(word.forms[j],current),d=dot(word.forms[j],drift);scalar_events(a,d,word.clocks[j]->factor,remain,events);coefficients.emplace_back(std::move(a),std::move(d));}
    std::sort(events.begin(),events.end(),[](const Z&a,const Z&b){return mpz_cmp(a.v,b.v)<0;});events.erase(std::unique(events.begin(),events.end(),[](const Z&a,const Z&b){return equal(a,b);}),events.end());
    const Z warm=out.words;
    for(std::size_t e=0;e+1<events.size();++e){std::vector<int> signs;for(std::size_t j=0;j<coefficients.size();++j)signs.push_back(scalar_sign(coefficients[j].first,coefficients[j].second,word.clocks[j]->factor,events[e]));
        Z count;mpz_sub(count.v,events[e+1].v,events[e].v);EpochGraph* graph=nullptr;
        if(word.epoch_data){
            auto& epochs=*word.epoch_data;std::string key;for(auto s:signs)key.push_back(static_cast<char>(s+1));auto hit=epochs.find(key);
            if(hit==epochs.end()&&reserve(1,1024+8*signs.size())){
                auto created=std::make_shared<EpochGraph>();created->signs=signs;
                hit=epochs.emplace(std::move(key),std::move(created)).first;
            }
            if(hit!=epochs.end())graph=hit->second.get();
        }
        auto part=graph?graph->run(word,rows,out.mask,count,reserve,max_nodes):epoch_orbit(word,rows,out.mask,signs,count,stop);
        out.operations+=part.operations;out.mask=std::move(part.mask);
        if(part.terminal){mpz_add(out.words.v,warm.v,events[e].v);mpz_add(out.words.v,out.words.v,part.words.v);out.terminal=part.terminal;return out;}
    }out.words=length;return out;
}
Dense mod_product(const Dense&a,const Dense&b,const Z&m){const auto n=a.size();Dense out(n,Vector(n));
    for(std::size_t i=0;i<n;++i)for(std::size_t k=0;k<n;++k)if(nonzero(a[i][k]))for(std::size_t j=0;j<n;++j)if(nonzero(b[k][j]))mpz_addmul(out[i][j].v,a[i][k].v,b[k][j].v);
    for(auto&row:out)for(auto&z:row)mpz_mod(z.v,z.v,m.v);return out;
}
Vector mod_apply(Dense matrix,Vector x,const Z&count,const Z&m){for(auto&z:x)mpz_mod(z.v,z.v,m.v);for(auto&row:matrix)for(auto&z:row)mpz_mod(z.v,z.v,m.v);Z e=count;
    while(nonzero(e)){if(mpz_odd_p(e.v)){x=matvec(matrix,x);for(auto&z:x)mpz_mod(z.v,z.v,m.v);}mpz_fdiv_q_2exp(e.v,e.v,1);if(nonzero(e))matrix=mod_product(matrix,matrix,m);}return x;
}
Z sum_mod(const Z&factor,const Z&count,const Z&modulus);
Vector recover_cal(const CalWord&word,const Vector&synthetic,const Z&count,const Z&mask,const Z&cap);
struct NumericRecipe {Dense matrix;Z count;};
Vector support_product(const Vector&a,const Vector&b){Vector out(a.size());for(std::size_t i=0;i<a.size();++i)for(std::size_t j=0;j<a.size();++j)if(bit(a[i],j))mpz_ior(out[i].v,out[i].v,b[j].v);return out;}
Z support_pull(const Dense&matrix,const Z&count,const Z&needed){const auto n=matrix.size();Vector support(n);for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j)if(nonzero(matrix[i][j]))bit_set(support[i],j);
    Z live=needed,e=count;while(nonzero(e)){if(mpz_odd_p(e.v)){Z out;for(std::size_t i=0;i<n;++i)if(bit(live,i))mpz_ior(out.v,out.v,support[i].v);live=std::move(out);}mpz_fdiv_q_2exp(e.v,e.v,1);if(!nonzero(e))break;
        auto squared=support_product(support,support);bool fixed=true;for(std::size_t i=0;i<n;++i)if(!equal(support[i],squared[i])){fixed=false;break;}support=std::move(squared);
        if(fixed){Z out;for(std::size_t i=0;i<n;++i)if(bit(live,i))mpz_ior(out.v,out.v,support[i].v);return out;}
    }return live;
}
Z support_closure(const Dense&matrix,const Z&needed){Z live=needed;bool changed=true;while(changed){changed=false;for(std::size_t i=0;i<matrix.size();++i)if(bit(live,i))for(std::size_t j=0;j<matrix.size();++j)if(nonzero(matrix[i][j])&&!bit(live,j)){bit_set(live,j);changed=true;}}return live;}
std::optional<Vector> exact_apply_budget(Dense matrix,Vector x,const Z&count,std::size_t maxbits){
    // Replay is optional. Keep its materialization within the request quota
    // and let the caller take another exact route if the replay is too wide.
    if(numeric_limit::bits&&numeric_limit::bits<maxbits)
        maxbits=static_cast<std::size_t>(numeric_limit::bits);
    if(!nonzero(count))return x;auto once=matvec(matrix,x);bool fixed=true;for(std::size_t j=0;j<x.size();++j)if(!equal(once[j],x[j])){fixed=false;break;}if(fixed)return x;
    if(mpz_cmp_ui(count.v,256)>0&&matrix.size()<=16){
        auto difference=matrix;for(std::size_t j=0;j<matrix.size();++j)mpz_sub_ui(difference[j][j].v,difference[j][j].v,1);
        std::vector<Vector> chain{x};bool nilpotent=false;
        for(std::size_t degree=1;degree<=matrix.size();++degree){auto next=matvec(difference,chain.back());if(is_zero(next)){nilpotent=true;break;}chain.push_back(std::move(next));}
        if(nilpotent){Vector out(x.size());Z coefficient(1),term;
            for(std::size_t degree=0;degree<chain.size();++degree){if(degree){mpz_sub_ui(term.v,count.v,static_cast<unsigned long>(degree-1));mpz_mul(coefficient.v,coefficient.v,term.v);mpz_divexact_ui(coefficient.v,coefficient.v,static_cast<unsigned long>(degree));}
                for(std::size_t j=0;j<out.size();++j)mpz_addmul(out[j].v,coefficient.v,chain[degree][j].v);}
            for(const auto&z:out)if(nonzero(z)&&mpz_sizeinbase(z.v,2)>maxbits)return std::nullopt;return out;
        }
    }
    Z exponent=count;while(nonzero(exponent)){if(mpz_odd_p(exponent.v)){x=matvec(matrix,x);for(const auto&z:x)if(nonzero(z)&&mpz_sizeinbase(z.v,2)>maxbits)return std::nullopt;}
        mpz_fdiv_q_2exp(exponent.v,exponent.v,1);if(!nonzero(exponent))break;
        std::size_t maximum=0;for(const auto&row:matrix)for(const auto&z:row)if(nonzero(z))maximum=std::max(maximum,mpz_sizeinbase(z.v,2));
        if(maximum>maxbits/2)return std::nullopt;Dense next(matrix.size());for(std::size_t j=0;j<matrix.size();++j){next[j]=rowmul(matrix[j],matrix);if(!bounded_bits(next[j],maxbits))return std::nullopt;}matrix=std::move(next);
    }return x;
}
std::optional<Vector> replay_live(const std::vector<NumericRecipe>&recipes,const Vector&input,const Z&cap,std::size_t maxbits){
    struct Need {Z before,after,active;};std::vector<Need> needs(recipes.size());Z live;for(std::size_t j=0;j<input.size();++j)bit_set(live,j);
    for(std::size_t at=recipes.size();at>0;--at){auto&need=needs[at-1];need.after=live;need.active=support_closure(recipes[at-1].matrix,live);need.before=support_pull(recipes[at-1].matrix,recipes[at-1].count,live);live=need.before;}
    Vector current=input;current.push_back(cap);
    for(std::size_t at=0;at<recipes.size();++at){const auto&need=needs[at];std::vector<std::size_t> indices;for(std::size_t j=0;j<current.size();++j)if(bit(need.active,j))indices.push_back(j);
        Dense matrix(indices.size(),Vector(indices.size()));Vector values(indices.size());for(std::size_t i=0;i<indices.size();++i){if(bit(need.before,indices[i]))values[i]=current[indices[i]];for(std::size_t j=0;j<indices.size();++j)matrix[i][j]=recipes[at].matrix[indices[i]][indices[j]];}
        auto out=exact_apply_budget(std::move(matrix),std::move(values),recipes[at].count,maxbits);if(!out)return std::nullopt;
        for(auto&z:current)mpz_set_ui(z.v,0);for(std::size_t j=0;j<indices.size();++j)if(bit(need.after,indices[j]))current[indices[j]]=std::move((*out)[j]);
    }
    current.resize(input.size());for(const auto&z:current)if(mpz_sgn(z.v)<0)return std::nullopt;return current;
}
