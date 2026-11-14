// Exact structural L0 coverage census. No numerical cooking or global pool.
// Build: cl /nologo /std:c++17 /EHsc /O2 census_l0.cpp /Febuild/census_l0.exe
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
using U=std::uint64_t;
constexpr unsigned MAXV=64, MAXR=16;
enum Family { D0, NR, FINITE, RESOURCES, REDUCED, PENDING, NFAMILY };
enum Future { RAW_R, PAIR_D0, PAIR_R, FINITE_R, RESIDUAL_ONE, RESIDUAL_MANY, NFUTURE };
const char* families[]={"D0","strict_NR","finite_delta","resources","reduced","pending"};
const char* future_names[]={"raw_resources","pair_to_D0","pair_to_resources","finite_supply_resources","residual_one_delta","residual_multiple_deltas"};
unsigned pop(U value) { unsigned n=0; for(;value;value&=value-1) ++n; return n; }
unsigned first(U value) { unsigned n=0; while(!(value&1)) { value>>=1; ++n; } return n; }
struct Row { U src=0,guard=0,dst=0; };
struct Word { std::array<Row,MAXR> rows{}; unsigned count=0,width=0; };
Word decode(U cursor) {
    if(!cursor) throw std::runtime_error("PID must be positive");
    Word word;
    while(cursor) {
        if(word.count==MAXR) throw std::runtime_error("row bound exceeded");
        unsigned sid=unsigned((cursor-1)%18); cursor=(cursor-1)/18;
        unsigned sizes[]={1+sid%2,(sid/2)%3,sid/6};
        U roles[3]={}, previous=0; unsigned available=word.width;
        for(unsigned group=0;group<3;++group) {
            unsigned remaining=sizes[group],start=0,used=0;
            while(remaining && start!=available) {
                unsigned radix=available-start+1,choice=unsigned(cursor%radix); cursor/=radix;
                if(!choice) break;
                start+=choice;
                unsigned rank=start-1,v=0;
                for(;v<word.width;++v) if(!(previous&(U(1)<<v))) { if(!rank) break; --rank; }
                if(v==word.width) throw std::runtime_error("operand rank");
                roles[group]|=U(1)<<v; --remaining; ++used;
            }
            previous|=roles[group];
            while(remaining--) {
                if(word.width==MAXV) throw std::runtime_error("variable bound exceeded");
                roles[group]|=U(1)<<word.width++;
            }
            available-=used;
        }
        word.rows[word.count++]={roles[0],roles[1],roles[2]};
    }
    return word;
}
struct UF {
    std::array<unsigned,MAXV> parent{};
    UF() { for(unsigned i=0;i<MAXV;++i) parent[i]=i; }
    unsigned find(unsigned a) { while(parent[a]!=a) { parent[a]=parent[parent[a]];a=parent[a]; }return a; }
    void unite(unsigned a,unsigned b) { a=find(a);b=find(b); if(a!=b) parent[b]=a; }
};
U finite_closure(const Word& w,U selected_rows) {
    std::array<U,MAXV> producers{};
    for(unsigned i=0;i<w.count;++i) if(selected_rows&(U(1)<<i))
        for(U bits=w.rows[i].dst;bits;bits&=bits-1) producers[first(bits)]|=U(1)<<i;
    U finite=0,before;
    do {
        before=finite;
        for(unsigned i=0;i<w.count;++i) if((selected_rows&(U(1)<<i)) && !(finite&(U(1)<<i))) {
            bool yes=true;
            for(U bits=w.rows[i].src;bits;bits&=bits-1) if(producers[first(bits)]&~finite) {yes=false;break;}
            if(yes) finite|=U(1)<<i;
        }
    } while(before!=finite);
    return finite;
}
bool resource_cover(const Word& w,U selected_rows,U reserve) {
    for(unsigned i=0;i<w.count;++i) if((selected_rows&(U(1)<<i)) && pop(w.rows[i].src)==2 && !(w.rows[i].src&reserve)) return false;
    return true;
}
Future future(const Word& w,U selected_rows,U finite) {
    U src=0,dst=0;unsigned ndelta=0;
    for(unsigned i=0;i<w.count;++i) if(selected_rows&(U(1)<<i)) {src|=w.rows[i].src;dst|=w.rows[i].dst;ndelta+=pop(w.rows[i].src)==2;}
    if(resource_cover(w,selected_rows,src&~dst)) return RAW_R;
    // Every consumed synchronized pair has the same nonempty source-PC
    // signature and identical destination-PC signatures. Source arity <=2
    // makes distinct such pairs disjoint. Guards do not invalidate contraction.
    std::array<U,MAXV> spc{},tpc{};
    for(unsigned i=0;i<w.count;++i) if(selected_rows&(U(1)<<i)) {
        for(U bits=w.rows[i].src;bits;bits&=bits-1) spc[first(bits)]|=U(1)<<i;
        for(U bits=w.rows[i].dst;bits;bits&=bits-1) tpc[first(bits)]|=U(1)<<i;
    }
    std::array<unsigned,MAXV> representative{};
    for(unsigned i=0;i<w.width;++i) representative[i]=i;
    bool changed=false;
    for(unsigned a=0;a<w.width;++a) if(spc[a]) for(unsigned b=a+1;b<w.width;++b)
        if(spc[a]==spc[b] && tpc[a]==tpc[b]) { representative[b]=a;changed=true; }
    if(changed) {
        Word reduced=w;U reduced_src=0,reduced_dst=0;bool has_delta=false;
        for(unsigned i=0;i<w.count;++i) if(selected_rows&(U(1)<<i)) {
            Row out;
            for(U bits=w.rows[i].src;bits;bits&=bits-1) out.src|=U(1)<<representative[first(bits)];
            for(U bits=w.rows[i].dst;bits;bits&=bits-1) out.dst|=U(1)<<representative[first(bits)];
            reduced.rows[i]=out;reduced_src|=out.src;reduced_dst|=out.dst;has_delta|=pop(out.src)==2;
        }
        if(!has_delta) return PAIR_D0;
        if(resource_cover(reduced,selected_rows,reduced_src&~reduced_dst)) return PAIR_R;
    }
    U finite_supplied=src&~dst;
    for(unsigned variable=0;variable<w.width;++variable) if(!(tpc[variable]&~finite)) finite_supplied|=U(1)<<variable;
    if(resource_cover(w,selected_rows,finite_supplied)) return FINITE_R;
    return ndelta==1 ? RESIDUAL_ONE : RESIDUAL_MANY;
}
bool finite_resource_cover(const Word& w,U selected) {
    U finite=finite_closure(w,selected),reserve=0;
    std::array<U,MAXV> producers{};
    for(unsigned pc=0;pc<w.count;++pc) if(selected&(U(1)<<pc))
        for(U bits=w.rows[pc].dst;bits;bits&=bits-1) producers[first(bits)]|=U(1)<<pc;
    for(unsigned v=0;v<w.width;++v) if(!(producers[v]&~finite)) reserve|=U(1)<<v;
    return resource_cover(w,selected,reserve);
}
Family extended_family(const Word& w,U selected) {
    if(finite_resource_cover(w,selected)) return RESOURCES;
    Word reduced;reduced.width=w.width;U zero=0;
    for(unsigned pc=0;pc<w.count;++pc) if(selected&(U(1)<<pc)) {
        const Row& row=w.rows[pc];
        if(zero&(row.src|row.guard)) continue;
        reduced.rows[reduced.count++]=row;
        zero&=~row.dst;
        if(pop(row.src)==1 && !row.guard) zero|=row.src;
    }
    bool changed=reduced.count!=pop(selected);
    std::array<U,MAXV> spc{},tpc{};
    for(unsigned pc=0;pc<reduced.count;++pc) {
        for(U bits=reduced.rows[pc].src;bits;bits&=bits-1) spc[first(bits)]|=U(1)<<pc;
        for(U bits=reduced.rows[pc].dst;bits;bits&=bits-1) tpc[first(bits)]|=U(1)<<pc;
    }
    std::array<unsigned,MAXV> representative{};
    for(unsigned v=0;v<w.width;++v) representative[v]=v;
    for(unsigned v=0;v<w.width;++v) for(unsigned u=0;u<v;++u)
        if(spc[v] && spc[u]==spc[v] && tpc[u]==tpc[v]) {representative[v]=u;changed=true;break;}
    for(unsigned pc=0;pc<reduced.count;++pc) {
        Row out;
        for(U bits=reduced.rows[pc].src;bits;bits&=bits-1) out.src|=U(1)<<representative[first(bits)];
        for(U bits=reduced.rows[pc].guard;bits;bits&=bits-1) out.guard|=U(1)<<representative[first(bits)];
        for(U bits=reduced.rows[pc].dst;bits;bits&=bits-1) out.dst|=U(1)<<representative[first(bits)];
        reduced.rows[pc]=out;
    }
    return changed && finite_resource_cover(reduced,(U(1)<<reduced.count)-1) ? REDUCED : PENDING;
}

struct Result {
    std::array<U,NFAMILY> components{};
    std::array<U,NFUTURE> pending_groups{};
    unsigned rows=0,width=0,deltas=0,conditions=0,code=0;
    U pending_all_finite_reserve=0,pending_raw_reserve=0,pending_self_feedback=0,pending_upstream_cycle=0;
    std::array<U,3> pending_delta_finite_sources{};
    std::array<U,4> pending_feedback_cycle{};
    std::array<U,4> residual_dead_cut_study{};
    bool all_pending_finite_reserve=true,all_pending_resources_or_pair=true;
    // code: 0 complete D0; 1 complete D0/NR; 2 complete with finite;
    // 3 partial (some solved components); 4 no solved component.
};
Result classify(const Word& w,bool study_dead=true) {
    Result out;out.rows=w.count;out.width=w.width;
    U writes=0,targets=0;
    for(unsigned i=0;i<w.count;++i) {writes|=w.rows[i].src|w.rows[i].dst;targets|=w.rows[i].dst;out.deltas+=pop(w.rows[i].src)==2;out.conditions+=pop(w.rows[i].guard);}
    UF uf;
    for(unsigned i=0;i<w.count;++i) {
        U touched=(w.rows[i].src|w.rows[i].dst|w.rows[i].guard)&writes;
        unsigned a=first(w.rows[i].src);
        for(;touched;touched&=touched-1) uf.unite(a,first(touched));
    }
    std::array<U,MAXV> groups{};
    for(unsigned i=0;i<w.count;++i) groups[uf.find(first(w.rows[i].src))]|=U(1)<<i;
    U finite=0;bool computed=false;
    for(U selected:groups) if(selected) {
        U deltas=0;bool nr=true;
        for(unsigned i=0;i<w.count;++i) if((selected&(U(1)<<i))&&pop(w.rows[i].src)==2) {
            deltas|=U(1)<<i;nr&=!(w.rows[i].src&targets);
        }
        if(!deltas) ++out.components[D0];
        else if(nr) ++out.components[NR];
        else {
            if(!computed) {finite=finite_closure(w,(U(1)<<w.count)-1);computed=true;}
            if(!(deltas&~finite)) ++out.components[FINITE];
            else if(Family next=extended_family(w,selected);next!=PENDING) ++out.components[next];
            else {
                ++out.components[PENDING];Future group=future(w,selected,finite);++out.pending_groups[group];
                U finite_supplied=0,sources=0,produced=0;
                std::array<U,MAXV> producer_rows{},reach{};
                for(unsigned i=0;i<w.count;++i) if(selected&(U(1)<<i)) {
                    sources|=w.rows[i].src;produced|=w.rows[i].dst;
                    for(U bits=w.rows[i].dst;bits;bits&=bits-1) producer_rows[first(bits)]|=U(1)<<i;
                    for(U bits=w.rows[i].src;bits;bits&=bits-1) reach[first(bits)]|=w.rows[i].dst;
                }
                for(unsigned v=0;v<w.width;++v) if(!(producer_rows[v]&~finite)) finite_supplied|=U(1)<<v;
                bool rf=true;U delta_sources=0;
                for(unsigned i=0;i<w.count;++i) if(deltas&(U(1)<<i)) {
                    unsigned nfinite=pop(w.rows[i].src&finite_supplied);++out.pending_delta_finite_sources[nfinite];rf&=nfinite!=0;delta_sources|=w.rows[i].src;
                }
                out.pending_all_finite_reserve+=rf;out.pending_raw_reserve+=group==RAW_R;
                out.all_pending_finite_reserve&=rf;
                out.all_pending_resources_or_pair&=rf || group==PAIR_D0 || group==PAIR_R;
                for(unsigned k=0;k<w.width;++k) for(unsigned v=0;v<w.width;++v) if(reach[v]&(U(1)<<k)) reach[v]|=reach[k];
                bool feedback=false,upstream_cycle=false;
                for(unsigned i=0;i<w.count;++i) if(deltas&(U(1)<<i)) {
                    U reachable=w.rows[i].dst;for(U bits=w.rows[i].dst;bits;bits&=bits-1) reachable|=reach[first(bits)];
                    feedback|=bool(reachable&w.rows[i].src);
                }
                for(unsigned v=0;v<w.width;++v) if((reach[v]&(U(1)<<v)) && (reach[v]&delta_sources)) upstream_cycle=true;
                out.pending_self_feedback+=feedback;out.pending_upstream_cycle+=upstream_cycle;
                ++out.pending_feedback_cycle[unsigned(feedback)+2*unsigned(upstream_cycle)];
                if(study_dead && (group==RESIDUAL_ONE || group==RESIDUAL_MANY)) {
                    Word reduced;reduced.width=w.width;U zeros=0;bool dead_delta=false;
                    for(unsigned i=0;i<w.count;++i) if(selected&(U(1)<<i)) {
                        const Row& row=w.rows[i];
                        if(zeros&(row.src|row.guard)) {dead_delta|=pop(row.src)==2;continue;}
                        reduced.rows[reduced.count++]=row;
                        zeros&=~row.dst;
                        if(pop(row.src)==1 && !row.guard) zeros|=row.src;
                    }
                    unsigned category=0;
                    if(dead_delta) {
                        Result result=classify(reduced,false);
                        category=result.code<3?1:result.all_pending_resources_or_pair?2:3;
                    }
                    ++out.residual_dead_cut_study[category];
                }
            }
        }
    }
    if(out.components[PENDING]) out.code=(out.components[D0]+out.components[NR]+out.components[FINITE]+out.components[RESOURCES]+out.components[REDUCED])?3:4;
    else out.code=(out.components[FINITE]||out.components[RESOURCES]||out.components[REDUCED])?2:out.components[NR]?1:0;
    return out;
}
void array_json(std::ostream& out,const U* a,unsigned size,const char** labels) {
    out<<'{';for(unsigned i=0;i<size;++i) {if(i)out<<',';out<<'"'<<labels[i]<<"\":"<<a[i];}out<<'}';
}
void result_json(std::ostream& out,U pid,const Word& w,const Result& r,bool show_word) {
    out<<"{\"pid\":"<<pid<<",\"code\":"<<r.code<<",\"width\":"<<r.width<<",\"rows\":"<<r.rows<<",\"deltas\":"<<r.deltas<<",\"conditions\":"<<r.conditions<<",\"components\":";
    array_json(out,r.components.data(),NFAMILY,families);out<<",\"pending_groups\":";array_json(out,r.pending_groups.data(),NFUTURE,future_names);
    out<<",\"pending_all_finite_reserve\":"<<r.pending_all_finite_reserve<<",\"pending_raw_reserve\":"<<r.pending_raw_reserve<<",\"pending_self_feedback\":"<<r.pending_self_feedback<<",\"pending_upstream_cycle\":"<<r.pending_upstream_cycle;
    out<<",\"pending_delta_finite_sources\":["<<r.pending_delta_finite_sources[0]<<','<<r.pending_delta_finite_sources[1]<<','<<r.pending_delta_finite_sources[2]<<']';
    out<<",\"pending_feedback_cycle\":["<<r.pending_feedback_cycle[0]<<','<<r.pending_feedback_cycle[1]<<','<<r.pending_feedback_cycle[2]<<','<<r.pending_feedback_cycle[3]<<']';
    out<<",\"residual_dead_cut_study\":["<<r.residual_dead_cut_study[0]<<','<<r.residual_dead_cut_study[1]<<','<<r.residual_dead_cut_study[2]<<','<<r.residual_dead_cut_study[3]<<']';
    if(show_word) {out<<",\"program\":[";for(unsigned i=0;i<w.count;++i) {if(i)out<<',';out<<'[';U masks[]={w.rows[i].src,w.rows[i].guard,w.rows[i].dst};for(unsigned g=0;g<3;++g){if(g)out<<',';out<<'[';bool initial=true;for(U bits=masks[g];bits;bits&=bits-1){if(!initial)out<<',';initial=false;out<<first(bits);}out<<']';}out<<']';}out<<']';}
    out<<'}';
}
}
int main(int argc,char** argv) try {
    if(argc>=2 && std::string(argv[1])=="--inspect") {
        for(int i=2;i<argc;++i) {U pid=std::stoull(argv[i]);Word w=decode(pid);result_json(std::cout,pid,w,classify(w),true);std::cout<<'\n';}return 0;
    }
    if(argc<3) throw std::runtime_error("usage: census_l0 START STOP [REPORT.json] [MAP.bin]; interval [START,STOP)");
    U start=std::stoull(argv[1]),stop=std::stoull(argv[2]);
    if(!start || stop<start || stop>(U(1)<<32)) throw std::runtime_error("require 1 <= START <= STOP <= 2^32");
    const char* codes[]={"complete_D0","complete_NR","complete_extended","partial","pending"};
    std::array<U,5> counts{};std::array<U,NFAMILY> components{};std::array<U,NFUTURE> pending_groups{};
    std::array<std::vector<U>,NFUTURE> examples;std::array<U,MAXR+1> lengths{},delta_counts{};std::array<U,MAXV+1> widths{};
    std::array<U,MAXR+1> pending_delta_counts{};U guarded=0,component_programs=0,unconditional_d0=0;
    std::array<U,18> instruction_shapes{};
    U pending_rf=0,pending_raw=0,pending_feedback=0,pending_cycle=0,programs_new_rf=0,programs_new_rf_pair=0;
    std::array<U,3> pending_delta_finite_sources{};
    std::array<U,4> pending_feedback_cycle{};
    std::array<U,4> residual_dead_cut_study{};
    std::array<U,1<<NFUTURE> pending_program_group_masks{};
    std::vector<unsigned char> map;
    if(argc>=5) map.assign(std::size_t((stop-start+3)/4),0);
    auto begin=std::chrono::steady_clock::now();
    for(U pid=start;pid<stop;++pid) {
        Word w=decode(pid);Result r=classify(w);++counts[r.code];++lengths[r.rows];++widths[r.width];++delta_counts[r.deltas];guarded+=r.conditions!=0;
        unconditional_d0+=!r.deltas&&!r.conditions;
        for(unsigned i=0;i<w.count;++i) ++instruction_shapes[(pop(w.rows[i].src)-1)+2*pop(w.rows[i].guard)+6*pop(w.rows[i].dst)];
        U nparts=0;for(unsigned i=0;i<NFAMILY;++i) {components[i]+=r.components[i];nparts+=r.components[i];}component_programs+=nparts>1;
        if(r.code>=3) {++pending_delta_counts[r.deltas];programs_new_rf+=r.all_pending_finite_reserve;programs_new_rf_pair+=r.all_pending_resources_or_pair;}
        pending_rf+=r.pending_all_finite_reserve;pending_raw+=r.pending_raw_reserve;pending_feedback+=r.pending_self_feedback;pending_cycle+=r.pending_upstream_cycle;
        for(unsigned i=0;i<3;++i)pending_delta_finite_sources[i]+=r.pending_delta_finite_sources[i];
        for(unsigned i=0;i<4;++i)pending_feedback_cycle[i]+=r.pending_feedback_cycle[i];
        for(unsigned i=0;i<4;++i)residual_dead_cut_study[i]+=r.residual_dead_cut_study[i];
        unsigned group_mask=0;
        for(unsigned i=0;i<NFUTURE;++i) if(r.pending_groups[i]) {group_mask|=1U<<i;pending_groups[i]+=r.pending_groups[i];if(examples[i].size()<20)examples[i].push_back(pid);}
        ++pending_program_group_masks[group_mask];
        if(!map.empty()) {unsigned status=r.code<3?0:r.code==3?1:2;U index=pid-start;map[std::size_t(index/4)]|=static_cast<unsigned char>(status<<(2*(index%4)));}
    }
    double seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-begin).count();
    if(argc>=5) {std::ofstream binary(argv[4],std::ios::binary);binary.write(reinterpret_cast<const char*>(map.data()),std::streamsize(map.size()));if(!binary)throw std::runtime_error("map write failed");}
    std::ofstream file;if(argc>=4)file.open(argv[3]);std::ostream& out=argc>=4?file:std::cout;
    out<<"{\"format\":\"pid-l0-structural-census-v2\",\"namespace\":\"L0 unlimited deltas/variables, depth=0\",\"interval\":{\"start_inclusive\":"<<start<<",\"stop_exclusive\":"<<stop<<"},\"total\":"<<stop-start<<",\"seconds\":"<<seconds<<",\"programs_per_second\":"<<(seconds?(stop-start)/seconds:0)<<",\"programs\":";
    array_json(out,counts.data(),5,codes);out<<",\"complete\":"<<counts[0]+counts[1]+counts[2]<<",\"not_complete\":"<<counts[3]+counts[4]<<",\"components\":";array_json(out,components.data(),NFAMILY,families);
    out<<",\"pending_component_groups\":";array_json(out,pending_groups.data(),NFUTURE,future_names);out<<",\"programs_with_multiple_components\":"<<component_programs<<",\"programs_with_conditions\":"<<guarded;
    out<<",\"D0_unconditional_programs\":"<<unconditional_d0<<",\"D0_conditional_programs\":"<<counts[0]-unconditional_d0<<",\"instruction_shapes\":[";
    for(unsigned i=0;i<18;++i){if(i)out<<',';out<<instruction_shapes[i];}out<<']';
    out<<",\"pending_component_flags\":{\"all_deltas_at_least_one_finite_source\":"<<pending_rf<<",\"all_deltas_at_least_one_unproduced_source\":"<<pending_raw<<",\"some_delta_self_feedback_numeric\":"<<pending_feedback<<",\"some_numeric_cycle_upstream_of_delta\":"<<pending_cycle<<"},\"pending_delta_finite_source_counts\":["<<pending_delta_finite_sources[0]<<','<<pending_delta_finite_sources[1]<<','<<pending_delta_finite_sources[2]<<"],\"not_complete_programs_becoming_complete_with_RF\":"<<programs_new_rf<<",\"not_complete_programs_becoming_complete_with_RF_and_pairs\":"<<programs_new_rf_pair;
    out<<",\"pending_feedback_cycle\":["<<pending_feedback_cycle[0]<<','<<pending_feedback_cycle[1]<<','<<pending_feedback_cycle[2]<<','<<pending_feedback_cycle[3]<<']';
    out<<",\"residual_dead_cut_study\":["<<residual_dead_cut_study[0]<<','<<residual_dead_cut_study[1]<<','<<residual_dead_cut_study[2]<<','<<residual_dead_cut_study[3]<<']';
    auto histogram=[&](const char* label,const U* histogram,unsigned size) {out<<",\""<<label<<"\":{";bool initial=true;for(unsigned i=0;i<size;++i)if(histogram[i]){if(!initial)out<<',';initial=false;out<<'"'<<i<<"\":"<<histogram[i];}out<<'}';};
    histogram("row_counts",lengths.data(),MAXR+1);histogram("width_counts",widths.data(),MAXV+1);histogram("delta_counts",delta_counts.data(),MAXR+1);histogram("not_complete_delta_counts",pending_delta_counts.data(),MAXR+1);
    histogram("pending_program_group_masks",pending_program_group_masks.data(),1<<NFUTURE);
    out<<",\"pending_examples\":{";for(unsigned i=0;i<NFUTURE;++i){if(i)out<<',';out<<'"'<<future_names[i]<<"\":[";for(unsigned j=0;j<examples[i].size();++j){if(j)out<<',';U pid=examples[i][j];Word w=decode(pid);result_json(out,pid,w,classify(w),true);}out<<']';}out<<'}';
    out<<",\"map\":{\"bytes\":"<<map.size()<<",\"encoding\":\"2-bit little-order slots: 0=complete, 1=partial, 2=pending; unused tail slots zero\"}}\n";
    if(!out)throw std::runtime_error("report write failed");
    std::cerr<<"count="<<stop-start<<" complete="<<counts[0]+counts[1]+counts[2]<<" not_complete="<<counts[3]+counts[4]<<" seconds="<<seconds<<'\n';
    return 0;
} catch(const std::exception& error) {std::cerr<<error.what()<<'\n';return 1;}
