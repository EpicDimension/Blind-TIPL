#ifndef PID_FINITE_RETURNS_RECOGNIZE_HPP
#define PID_FINITE_RETURNS_RECOGNIZE_HPP
namespace pid_finite_returns { namespace detail {
inline bool valid_roles(const pid_row& row, std::size_t width) {
    if (!row.size[0]) return false;
    unsigned long variables[6];
    auto end = variables;
    for (unsigned role = 0; role < 3; ++role) {
        if (row.size[role] > 2) return false;
        for (unsigned j = 0; j < row.size[role]; ++j) {
            const auto v = row.variable[role][j];
            if (v >= width || std::find(variables, end, v) != end) return false;
            *end++ = v;
        }
    }
    return true;
}
struct Private {std::vector<std::size_t> pcs;Banks banks;};
inline std::optional<Private> private_banks(const Rows&rows){Private p;std::set<std::size_t>owned;
    for(std::size_t i=0;i<rows.size();++i)if(rows[i].size[0]==2){p.pcs.push_back(i);p.banks.push_back({rows[i].variable[0][0],rows[i].variable[0][1]});for(auto v:p.banks.back())if(!owned.insert(v).second)return {};}
    if(p.pcs.empty())return {};for(const auto&r:rows)if(r.size[0]==1&&owned.count(r.variable[0][0]))return {};return p;
}
inline std::set<std::size_t> return_core(const Rows&rows,const Banks&banks){std::set<std::size_t>needed,selected;for(const auto&p:banks)needed.insert(p.begin(),p.end());bool changed=true;
    while(changed){changed=false;for(std::size_t pc=0;pc<rows.size();++pc){const auto&r=rows[pc];bool hit=false;for(unsigned role:{0u,2u})for(unsigned k=0;k<r.size[role];++k)hit|=needed.count(r.variable[role][k])!=0;
        if(hit){selected.insert(pc);for(unsigned role:{0u,1u})for(unsigned k=0;k<r.size[role];++k)changed|=needed.insert(r.variable[role][k]).second;}}}return selected;
}
inline std::optional<std::size_t> finite_events(const Rows&rows,const Banks&banks,const std::set<std::size_t>&selected){
    std::map<std::size_t,std::vector<std::size_t>>consumers;std::map<std::size_t,std::set<std::size_t>>edges,parents;std::set<std::size_t>bankset,anc;
    for(const auto&p:banks)bankset.insert(p.begin(),p.end());for(auto pc:selected)if(rows[pc].size[0]==1){consumers[rows[pc].variable[0][0]].push_back(pc);edges[pc];parents[pc];}
    for(auto&e:edges){auto pc=e.first;for(unsigned k=0;k<rows[pc].size[2];++k){auto v=rows[pc].variable[2][k];if(bankset.count(v))anc.insert(pc);auto at=consumers.find(v);if(at!=consumers.end()){auto q=std::upper_bound(at->second.begin(),at->second.end(),pc);auto nxt=q==at->second.end()?at->second.front():*q;e.second.insert(nxt);parents[nxt].insert(pc);}}}
    std::vector<std::size_t>todo(anc.begin(),anc.end());for(std::size_t i=0;i<todo.size();++i)for(auto p:parents[todo[i]])if(anc.insert(p).second)todo.push_back(p);
    std::map<std::size_t,std::size_t>degree;for(auto v:anc)degree[v]=0;for(auto v:anc)for(auto q:edges[v])if(anc.count(q))++degree[q];todo.clear();for(const auto&d:degree)if(!d.second)todo.push_back(d.first);
    std::map<std::size_t,std::size_t>latest;for(auto pc:anc)latest[pc]=1;
    for(std::size_t i=0;i<todo.size();++i)for(auto q:edges[todo[i]])if(anc.count(q)){latest[q]=std::max(latest[q],latest[todo[i]]+static_cast<std::size_t>(q<todo[i]));if(!--degree[q])todo.push_back(q);}
    if(todo.size()!=anc.size())return {};std::map<std::size_t,std::size_t>bank_pc;
    for(std::size_t pc=0;pc<rows.size();++pc)if(rows[pc].size[0]==2)for(unsigned k=0;k<2;++k)bank_pc[rows[pc].variable[0][k]]=pc;
    std::size_t horizon=1;for(auto pc:anc)for(unsigned k=0;k<rows[pc].size[2];++k){auto at=bank_pc.find(rows[pc].variable[2][k]);if(at!=bank_pc.end())horizon=std::max(horizon,latest[pc]+static_cast<std::size_t>(pc>at->second));}return horizon;
}
using Channels=std::vector<std::vector<std::vector<std::array<B,2>>>>;
inline std::pair<std::size_t,Channels> kernels(const Rows&rows,std::size_t width,const Private&p,const std::set<std::size_t>&selected,std::size_t h){
    auto count=p.pcs.size();Channels result(count,std::vector<std::vector<std::array<B,2>>>(count));std::map<std::size_t,std::size_t>positions;for(std::size_t j=0;j<count;++j)positions[p.pcs[j]]=j;
    for(std::size_t injected=0;injected<count;++injected){V x(width);std::vector<std::array<B,2>>previous(count);
        for(std::size_t lag=0;lag<h+2;++lag)for(std::size_t pc=0;pc<rows.size();++pc){const auto&r=rows[pc];if(r.size[0]==2){auto j=positions.at(pc);std::array<B,2>current{x[p.banks[j][0]],x[p.banks[j][1]]};
            result[j][injected].push_back({current[0]-previous[j][0],current[1]-previous[j][1]});previous[j]=std::move(current);if(!lag&&pc==p.pcs[injected])for(unsigned k=0;k<r.size[2];++k){auto&v=x[r.variable[2][k]];v=v+num(1);}}
            else if(selected.count(pc)){B q=x[r.variable[0][0]];mpz_set_ui(x[r.variable[0][0]].v,0);for(unsigned k=0;k<r.size[2];++k){auto&v=x[r.variable[2][k]];v=v+q;}}}
    }
    std::size_t last=0;for(const auto&row:result)for(const auto&channel:row){if(!zero(channel.back()[0])||!zero(channel.back()[1]))throw std::logic_error("finite impulse certificate mismatch");for(std::size_t age=0;age<channel.size();++age)if(!zero(channel[age][0])||!zero(channel[age][1]))last=std::max(last,age);}
    for(auto&row:result)for(auto&channel:row)channel.resize(last+1);return {h,std::move(result)};
}
inline std::optional<Spec> potential_ages(const Rows&rows,std::size_t width){
    auto priv=private_banks(rows);if(!priv||priv->pcs.size()!=1||!dag(rows))return {};std::set<std::size_t>consumed,guards;
    for(const auto&r:rows){for(unsigned k=0;k<r.size[0];++k)consumed.insert(r.variable[0][k]);for(unsigned k=0;k<r.size[1];++k)guards.insert(r.variable[1][k]);}
    for(auto g:guards)if(consumed.count(g))return {};auto pc=priv->pcs[0];Rows ordinary(rows.begin()+pc+1,rows.end());ordinary.insert(ordinary.end(),rows.begin(),rows.begin()+pc);
    std::map<std::size_t,std::vector<std::size_t>>consumers,arrivals;for(std::size_t i=0;i<ordinary.size();++i){consumers[ordinary[i].variable[0][0]].push_back(i);for(unsigned k=0;k<ordinary[i].size[2];++k)arrivals[ordinary[i].variable[2][k]].push_back(i);}
    using Dist=std::pair<std::size_t,std::ptrdiff_t>;std::vector<std::optional<Dist>>distances(ordinary.size());auto inf=width+1;auto order=dag(ordinary);if(!order)return {};
    for(auto v:*order){const auto&producers=arrivals[v];std::vector<std::size_t>minimum(producers.size()+1,inf);std::vector<std::ptrdiff_t>maximum(producers.size()+1,-1);
        for(std::size_t z=producers.size();z-->0;){minimum[z]=minimum[z+1];maximum[z]=maximum[z+1];auto found=distances[producers[z]];if(found){minimum[z]=std::min(minimum[z],found->first);maximum[z]=std::max(maximum[z],found->second);}}
        bool injection=false;for(unsigned k=0;k<rows[pc].size[2];++k)injection|=rows[pc].variable[2][k]==v;std::size_t lo=injection?0:inf,cursor=0;std::ptrdiff_t hi=injection?0:-1;
        for(auto event:consumers[v]){while(cursor<producers.size()&&producers[cursor]<event){auto found=distances[producers[cursor++]];if(found){lo=std::min(lo,found->first);hi=std::max(hi,found->second);}}
            auto lower=std::min(lo,minimum[cursor]+1);auto upper=std::max(hi,maximum[cursor]>=0?maximum[cursor]+1:-1);if(lower<inf)distances[event]=Dist{lower,upper};}
    }
    std::array<std::size_t,2>ages{};for(unsigned k=0;k<2;++k){auto v=priv->banks[0][k];std::size_t lo=inf;std::ptrdiff_t hi=-1;for(auto q:arrivals[v])if(distances[q]){lo=std::min(lo,distances[q]->first);hi=std::max(hi,distances[q]->second);}if(hi>=0){if(lo!=static_cast<std::size_t>(hi))return {};ages[k]=lo+1;}}
    Spec s;s.kind=4;s.width=width;s.pc=pc;s.p=ages[0];s.q=ages[1];s.guards.assign(guards.begin(),guards.end());return s;
}
inline std::optional<Spec> euclid_certificate(const Rows&rows,std::size_t width,std::size_t pc){
    Rows rotated(rows.begin()+pc,rows.end());rotated.insert(rotated.end(),rows.begin(),rows.begin()+pc);Rows ordinary(rotated.begin()+1,rotated.end());auto a=matrix(ordinary,width);auto f=fixed(a);if(!f)return {};auto h=f->first;V v(width);
    for(unsigned k=0;k<rows[pc].size[2];++k)v[rows[pc].variable[2][k]]=num(1);for(unsigned k=0;k<2;++k)v[rows[pc].variable[0][k]]=num(-1);auto packet=mv(a,v);std::vector<V>vectors;
    for(std::size_t j=0;j<width;++j){V column(width);for(std::size_t i=0;i<width;++i)column[i]=f->second.a[i*width+j];vectors.push_back(std::move(column));}
    for(std::size_t k=0;k<h+1;++k){vectors.push_back(packet);packet=mv(a,packet);}
    for(std::size_t o=0;o<2;++o){auto first=rows[pc].variable[0][o],second=rows[pc].variable[0][1-o];auto m0=matrix(rotated,width,static_cast<int>(o)),m1=matrix(rotated,width,static_cast<int>(1-o));bool valid=true;
        for(const auto&w:vectors){auto x0=mv(m0,w),x1=mv(m1,w);if(x0[first]!=w[first]||x0[second]!=w[second]-w[first]||x1[first]!=w[second]||x1[second]!=w[first]-w[second]){valid=false;break;}}
        if(!valid)continue;auto repeat=matrix(rows,width,static_cast<int>(o));auto minus=subtract(repeat,eye(width));auto cube=mm(minus,mm(minus,minus));auto power=eye(width);
        for(std::size_t prefix=0;prefix<width+2;++prefix){if(empty(mm(power,cube))){Rows background;for(const auto&r:rows)if(r.size[0]==1)background.push_back(r);auto back=matrix(background,width);auto tail=fixed(back);if(!tail)return {};
            auto matrices=std::make_shared<EuclidMatrices>();matrices->repeat=std::move(repeat);matrices->swap=matrix(rows,width,static_cast<int>(1-o));matrices->pre=matrix(Rows(rows.begin(),rows.begin()+pc),width);matrices->background=std::move(back);
            Spec s;s.kind=3;s.width=width;s.pc=pc;s.orientation=o;s.warmup=h;s.polynomial=prefix;s.euclid=std::move(matrices);s.tail_h=tail->first;return s;}
            power=mm(repeat,power);}
    }return {};
}
} // detail
inline std::optional<Spec> recognize(std::size_t width,const Rows&rows){using namespace detail;
    bool guarded = false;
    std::size_t delta_count = 0, delta_pc = 0;
    for (std::size_t pc = 0; pc < rows.size(); ++pc) {
        const auto& row = rows[pc];
        if (!valid_roles(row, width)) return {};
        guarded |= row.size[1] != 0;
        if (row.size[0] == 2) {
            ++delta_count;
            delta_pc = pc;
        }
    }
    if(!delta_count)return {};auto priv=private_banks(rows);if(guarded){auto p=potential_ages(rows,width);if(p)return p;}
    if(priv){auto selected=return_core(rows,priv->banks);bool core_guard=false;for(auto pc:selected)core_guard|=rows[pc].size[1]!=0;
        auto external=core_guard?std::optional<std::size_t>{}:finite_events(rows,priv->banks,selected);
        if(external){auto k=kernels(rows,width,*priv,selected,*external);Spec s;s.kind=1;s.width=width;s.pcs=priv->pcs;s.horizon=k.first;bool comparable=true;
            for(std::size_t j=0;j<priv->banks.size();++j){bool positive=true,negative=true;std::vector<V>differences;for(const auto&channel:k.second[j]){V d;for(const auto&pair:channel){d.push_back(pair[0]-pair[1]);positive&=sign(d.back())>=0;negative&=sign(d.back())<=0;}differences.push_back(std::move(d));}
                if(positive)s.banks.push_back(priv->banks[j]);else if(negative){s.banks.push_back({priv->banks[j][1],priv->banks[j][0]});for(auto&d:differences)for(auto&v:d)v=-v;}else{comparable=false;break;}s.gamma.push_back(std::move(differences));}
            if(comparable)return s;
            if(priv->pcs.size()==1&&!guarded&&dag(rows)){std::array<std::vector<std::pair<std::size_t,B>>,2>channels;for(std::size_t age=0;age<k.second[0][0].size();++age)for(unsigned j=0;j<2;++j)if(!zero(k.second[0][0][age][j]))channels[j].push_back({age,k.second[0][0][age][j]});
                if(channels[0].size()==1&&channels[1].size()==1&&channels[0][0].first&&channels[1][0].first){Spec m;m.kind=2;m.width=width;m.pc=priv->pcs[0];m.banks=priv->banks;m.p=channels[0][0].first;m.q=channels[1][0].first;m.a=channels[0][0].second;m.b=channels[1][0].second;return m;}}
        }}
    if(!guarded&&delta_count==1&&dag(rows))return euclid_certificate(rows,width,delta_pc);return {};
}
}
#endif
