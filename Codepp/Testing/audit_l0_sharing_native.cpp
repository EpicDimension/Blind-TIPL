/* Test-only retained-object census. The build copies the production source
   and changes only class access in that copy; production ABI is untouched. */
#include "l0_generic.cpp"
#define main allocation_audit_original_main
#include "audit_l0_memory_native.cpp"
#undef main
#include <unordered_set>

namespace sharing_audit {
using namespace d0::l0;
struct Group {std::size_t count=0,bytes=0,unique=0,unique_bytes=0,key_bytes=0;};
struct Rows {
    std::set<const d0::Vector*> addresses;
    std::map<std::string,std::size_t> values;
    Group all;
    static std::size_t size(const d0::Vector&r){std::size_t n=sizeof r+r.capacity()*sizeof(d0::Z);for(const auto&z:r)n+=static_cast<std::size_t>(z.v[0]._mp_alloc)*sizeof(mp_limb_t);return n;}
    void add(const d0::Vector&r){if(r.empty()||!addresses.insert(&r).second)return;const auto bytes=size(r);auto key=wire_form(r);++all.count;all.bytes+=bytes;auto inserted=values.emplace(std::move(key),bytes);if(inserted.second){++all.unique;all.unique_bytes+=bytes;all.key_bytes+=inserted.first->first.size();}}
};
struct Scan {
    Rows rows,matrix_rows,word_forms,predicate_forms,clock_rows,trie_rows;Group clocks,matrices,trie,actions;
    std::set<const Clock*> seen_clocks;
    std::set<const CalData*> seen_words;
    std::set<const void*> seen_matrices;
    std::map<std::string,std::size_t> clock_values,matrix_values,trie_values,action_values;
    static std::size_t clock_size(const Clock&c){std::size_t n=sizeof c+static_cast<std::size_t>(c.factor.v[0]._mp_alloc)*sizeof(mp_limb_t);for(const auto*part:{&c.bases,&c.drifts}){n+=part->allocated_bytes();for(const auto&r:*part)n+=Rows::size(r)-sizeof(d0::Vector);}return n;}
    static std::size_t matrix_storage(const Dense&m){return sizeof m+(m.capacity()-m.size())*sizeof(d0::Vector);}
    static std::size_t matrix_storage(const FrozenRows&m){return sizeof m+m.size()*sizeof(SharedForm);}
    template<class MatrixRows>void matrix(const MatrixRows&m){if(m.empty()||!seen_matrices.insert(&m).second)return;std::size_t n=matrix_storage(m);std::string wire;wire_tuple(wire,m.size());for(const auto&r:m){n+=Rows::size(r);rows.add(r);matrix_rows.add(r);wire+=wire_form(r);}++matrices.count;matrices.bytes+=n;auto found=matrix_values.emplace(std::move(wire),n);if(found.second){++matrices.unique;matrices.unique_bytes+=n;matrices.key_bytes+=found.first->first.size();}}
    void clock(const Clock*c){if(!c||!seen_clocks.insert(c).second)return;const auto n=clock_size(*c);++clocks.count;clocks.bytes+=n;auto found=clock_values.emplace(wire_clock(c),n);if(found.second){++clocks.unique;clocks.unique_bytes+=n;clocks.key_bytes+=found.first->first.size();}for(const auto*part:{&c->bases,&c->drifts})for(const auto&r:*part){rows.add(r);clock_rows.add(r);}}
    void nodes(const std::vector<BinaryNode>&ns){for(const auto&node:ns){rows.add(node.form);trie_rows.add(node.form);++trie.count;trie.bytes+=sizeof node+Rows::size(node.form)-sizeof node.form;auto found=trie_values.emplace(wire_form(node.form),Rows::size(node.form));if(found.second){++trie.unique;trie.unique_bytes+=Rows::size(node.form);trie.key_bytes+=found.first->first.size();}}}
    void word(const CalWord&w){for(const auto&p:w.tests){rows.add(p.form);predicate_forms.add(p.form);}if(!seen_words.insert(w.data.get()).second)return;matrix(w.matrix);for(const auto&r:w.forms){rows.add(r);word_forms.add(r);}for(const auto&c:w.clocks)clock(c.get());for(const auto&c:w.outputs)clock(c.get());
        for(const auto&a:w.actions){std::string key;wire_tuple(key,8);wire_int(key,a.phase);wire_int(key,a.pc);wire_int(key,a.enabled);wire_int(key,a.left);wire_tuple(key,a.guards.size());for(const auto&g:a.guards){wire_tuple(key,3);wire_int(key,g.variable);wire_int(key,g.reader);wire_int(key,g.expected);}wire_tuple(key,a.comparison?1:0);if(a.comparison)wire_int(key,*a.comparison);wire_tuple(key,a.promotions.size());for(const auto&p:a.promotions){wire_tuple(key,2);wire_int(key,p.first);wire_int(key,p.second);}wire_int(key,0);const auto n=sizeof a+a.guards.capacity()*sizeof(CalGuard)+a.promotions.capacity()*sizeof(std::pair<std::size_t,std::size_t>);++actions.count;actions.bytes+=n;auto added=action_values.emplace(std::move(key),n);if(added.second){++actions.unique;actions.unique_bytes+=n;actions.key_bytes+=added.first->first.size();}}
    }
    void program(const Program&p){const auto&state=*p.impl;nodes(state.nodes);nodes(state.cal_nodes);for(const auto&leaf:state.leaves){matrix(leaf.matrix);for(const auto&pred:leaf.predicates){rows.add(pred.form);predicate_forms.add(pred.form);}for(const auto&c:leaf.clocks)clock(c.get());for(const auto&c:leaf.outputs)clock(c.get());}for(const auto&entry:state.proof_cache)clock(entry.second.get());for(const auto&w:state.cal_records)word(w);if(state.flat){nodes(state.flat->nodes);for(const auto&cycle:state.flat->cycles)word(cycle.word);for(const auto&entry:state.flat->full)matrix(entry.second);}}
    void ledger(const Ledger&l){for(const auto&entry:l.impl->proofs)clock(entry.second.get());}
};
static void json(const char*name,const Group&g){std::cout<<'"'<<name<<"\":{\"occurrences\":"<<g.count<<",\"requested_bytes\":"<<g.bytes<<",\"unique_values\":"<<g.unique<<",\"unique_requested_bytes\":"<<g.unique_bytes<<",\"binary_key_bytes\":"<<g.key_bytes<<'}';}
}

int main(){mp_set_memory_functions(allocation_audit::gmp_allocate,allocation_audit::gmp_reallocate,allocation_audit::gmp_release);try{
    std::size_t budget,count;while(std::cin>>budget>>count){auto ledger=std::make_shared<d0::l0::Ledger>(65536,budget);std::vector<d0::l0::Program> plans;std::vector<d0::Vector> inputs;plans.reserve(count);
        for(std::size_t c=0;c<count;++c){std::size_t n,m;std::cin>>n>>m;std::vector<pid_row> rows(m);for(auto&r:rows)for(unsigned role=0;role<3;++role){std::cin>>r.size[role];if(r.size[role]>2)throw std::invalid_argument("arity");for(unsigned j=0;j<r.size[role];++j)std::cin>>r.variable[role][j];}d0::Vector x(n);for(auto&v:x){std::string s;std::cin>>s;if(mpz_set_str(v.v,s.c_str(),10))throw std::invalid_argument("integer");}plans.emplace_back(n,rows,d0::l0::Limits(),ledger);plans.back().certificate();inputs.push_back(std::move(x));}
        const auto base=allocation_audit::live();d0::Z horizon(129);for(std::size_t c=0;c<count;++c){plans[c].prepare_flat();for(unsigned round=0;round<4;++round){auto x=inputs[c];for(auto&v:x)mpz_mul_ui(v.v,v.v,round+1);plans[c].evaluate(x,horizon.v);}}
        const auto warm=allocation_audit::live();sharing_audit::Scan scan;for(const auto&p:plans)scan.program(p);scan.ledger(*ledger);
        std::cout<<"{\"words\":"<<count<<",\"budget\":"<<budget<<",\"retained_growth_bytes\":"<<(warm-base)<<",\"ledger_bytes\":"<<ledger->bytes()<<',';sharing_audit::json("rows",scan.rows.all);std::cout<<',';sharing_audit::json("clocks",scan.clocks);std::cout<<',';sharing_audit::json("matrices",scan.matrices);std::cout<<',';sharing_audit::json("trie_forms",scan.trie);std::cout<<',';sharing_audit::json("matrix_rows",scan.matrix_rows.all);std::cout<<',';sharing_audit::json("word_forms",scan.word_forms.all);std::cout<<',';sharing_audit::json("predicate_rows",scan.predicate_forms.all);std::cout<<',';sharing_audit::json("clock_rows",scan.clock_rows.all);std::cout<<',';sharing_audit::json("trie_rows",scan.trie_rows.all);std::cout<<',';sharing_audit::json("actions",scan.actions);std::cout<<"}\n"<<std::flush;
    }return 0;}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
