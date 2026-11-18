#define main finite_returns_native_fixture_main
#include "test_finite_returns_native.cpp"
#undef main
#include <sstream>
#include <unordered_set>
namespace return_codec_test {
using d0::Z;using d0::Matrix;using d0::Vector;
using RectRows=std::vector<std::vector<std::pair<std::size_t,Z>>>;
constexpr auto pending=static_cast<std::size_t>(-1);
static Z size_number(std::size_t n){return pid_finite_returns::detail::size(n);}
static bool zero(const Z&z){return mpz_sgn(z.v)==0;}
static bool one(const Z&z){return mpz_cmp_ui(z.v,1)==0;}
struct Tree {unsigned kind=0;Z value;std::vector<Tree>items;Tree()=default;explicit Tree(const Z&z):kind(1),value(z){}explicit Tree(std::size_t n):kind(1),value(size_number(n)){}explicit Tree(std::vector<Tree>v):kind(3),items(std::move(v)){}};
static Tree tuple(std::initializer_list<Tree>v){return Tree(std::vector<Tree>(v));}
static const std::vector<Tree>&fields(const Tree&t,std::size_t n=pending){if(t.kind!=3||(n!=pending&&t.items.size()!=n))throw std::invalid_argument("test tuple");return t.items;}
static const Z&natural_tree(const Tree&t){if(t.kind!=1||mpz_sgn(t.value.v)<0)throw std::invalid_argument("test natural");return t.value;}
static std::size_t tree_size(const Tree&t){return pid_finite_returns::detail::index(natural_tree(t));}
static std::string tree_blob(const Tree&t){if(!t.kind)return "N ";if(t.kind==1)return "I "+t.value.str()+" ";std::string out="T "+std::to_string(t.items.size())+" ";for(const auto&x:t.items)out+=tree_blob(x);return out;}
template<class T>static void fixture_read(std::istream& in,T& value){
    if(!(in>>value))throw std::runtime_error("truncated return fixture");
}
#include "finite_returns_sqlite.inc"
struct Pool {
    std::map<std::string,std::shared_ptr<const Matrix>>matrices;
    std::map<std::string,std::shared_ptr<d0::SupportGraph>>supports;
    std::shared_ptr<pid_finite_returns::Ops>ops;
    Pool(){ops=std::make_shared<pid_finite_returns::Ops>();ops->intern=[this](Matrix m){auto key=tree_blob(return_matrix_tree(m));auto at=matrices.find(key);if(at==matrices.end())at=matrices.emplace(key,std::make_shared<const Matrix>(std::move(m))).first;return ReturnKernel{at->second,at->second.get()};};
        ops->support=[this](const Vector&columns){auto key=tree_blob(return_vector_tree(columns));auto at=supports.find(key);if(at==supports.end())at=supports.emplace(key,std::make_shared<d0::SupportGraph>()).first;return at->second;};}
};
struct Operator {Matrix matrix;RectRows debit;};
static std::size_t fir_profiles(const ReturnNative&plan){std::size_t count=0;for(const auto&mode:plan.modes)if(mode.second->fir)for(const auto&item:*mode.second->fir)count+=item.second.has_value();for(const auto&face:plan.faces)count+=fir_profiles(*face.second);return count;}
}
int main(int argc,char**argv)try{
    if(argc==2&&std::string(argv[1])=="--sizes"){std::cout<<"{\"Spec\":"<<sizeof(pid_finite_returns::Spec)<<",\"Plan\":"<<sizeof(pid_finite_returns::Plan)<<",\"Matrix\":"<<sizeof(d0::Matrix)<<",\"Mode\":"<<sizeof(pid_finite_returns::Plan::Mode)<<",\"Kernel\":"<<sizeof(pid_finite_returns::Kernel)<<",\"SupportGraph\":"<<sizeof(d0::SupportGraph)<<"}\n";return 0;}
    using namespace return_codec_test;
    if(argc<2||argc>3)throw std::invalid_argument("expected fixture path and optional certificate path");
    std::ifstream in(argv[1]);
    if(!in)throw std::runtime_error("cannot open return fixture");
    const bool verify_specs=argc==3;
    std::ifstream specs;
    if(verify_specs){
        specs.open(argv[2]);
        if(!specs)throw std::runtime_error("cannot open return certificates");
    }
    std::size_t n,m,kind,queries,cases=0,records_count=0,query_count=0,fir_rebuilt=0;
    std::string text,spec_text;
    {
        pid_finite_returns::Rows a(3);a[0].size[0]=a[0].size[2]=2;a[0].variable[0][0]=0;a[0].variable[0][1]=1;a[0].variable[2][0]=2;a[0].variable[2][1]=3;
        for(unsigned i=1;i<3;++i){a[i].size[0]=a[i].size[2]=1;a[i].variable[0][0]=i+1;a[i].variable[2][0]=0;}auto b=a;std::swap(b[1],b[2]);Pool shared;
        auto sa=pid_finite_returns::recognize(4,a),sb=pid_finite_returns::recognize(4,b);ReturnNative pa(a,4,*sa,shared.ops),pb(b,4,*sb,shared.ops);
        ReturnNative::Mode ma(&pa,{0}),mb(&pb,{0});Vector probe(5),fuel(1);mpz_set_ui(probe[0].v,1);Z mask(1ul),cap(3ul);ma.walk(mask,std::nullopt,0,probe,fuel,cap);
        if(ma.graph!=mb.graph||ma.graph->zero_times.at(0).empty()||mb.raw_first_zero(mask,0)||shared.supports.size()!=1)throw std::runtime_error("equal matrices failed to share graph/first-zero cache");
    }
    std::map<unsigned,std::size_t>slots;
    while((in>>std::ws)&&!in.eof()){
        fixture_read(in,n);fixture_read(in,m);fixture_read(in,kind);fixture_read(in,queries);
        if(!n||!m||kind>4)throw std::runtime_error("invalid return fixture header");
        if(verify_specs&&!std::getline(specs,spec_text))throw std::runtime_error("truncated return certificates");
        if(verify_specs&&!spec_text.empty()&&spec_text.back()=='\r')spec_text.pop_back();
        pid_finite_returns::Rows rows(m);
        for(auto& r:rows)for(unsigned role=0;role<3;++role){
            fixture_read(in,r.size[role]);
            if(r.size[role]>2||(role==0&&!r.size[role]))throw std::runtime_error("invalid return fixture role");
            for(unsigned j=0;j<r.size[role];++j){
                fixture_read(in,r.variable[role][j]);
                if(r.variable[role][j]>=n)throw std::runtime_error("invalid return fixture coordinate");
            }
        }
        if(!kind){
            if(queries||(verify_specs&&spec_text!="N "))throw std::runtime_error("invalid rejected return fixture");
            continue;
        }
        auto certificate=pid_finite_returns::recognize(n,rows);if(!certificate||certificate->kind!=kind)throw std::runtime_error("invalid native test certificate");Pool pool;ReturnNative plan(rows,n,*certificate,pool.ops);std::vector<std::pair<Vector,Z>>requests;
        if(verify_specs&&tree_blob(return_spec_tree(plan))!=spec_text)throw std::runtime_error("Python/native ReturnSpec data mismatch case "+std::to_string(cases));
        for(std::size_t q=0;q<queries;++q){Vector values(n);for(auto&v:values){fixture_read(in,text);v=Z(text);}fixture_read(in,text);Z T(text);requests.emplace_back(values,T);for(unsigned clause=0;clause<2;++clause)for(std::size_t i=0;i<n;++i)fixture_read(in,text);plan.apply(values,T);for(std::size_t i=0;i<n;++i){Z answer;plan.first_zero(values,i,answer);}}
        std::vector<Operator>operators;std::vector<ReturnRecord>records;
        auto save_op=[&](const Matrix&m0,const RectRows&debit){operators.push_back({m0,debit});return operators.size()-1;};
        return_records(plan,save_op,[&](unsigned slot,const Tree&key,const Tree&value){records.push_back({slot,key,value});++slots[slot];});
        ReturnNative fresh(rows,n,*certificate,pool.ops);restore_return_records(fresh,records,[&](ReturnNative&p,std::size_t id){const auto&op=operators.at(id);return return_join_operator(p,op.matrix,op.debit);});
        auto original_fir=fir_profiles(plan);if(fir_profiles(fresh))throw std::runtime_error("query-independent FIR profile unexpectedly serialized");
        if(tree_blob(return_spec_tree(fresh))!=tree_blob(return_spec_tree(plan)))throw std::runtime_error("restored certificate mismatch");
        for(const auto&request:requests){auto a=plan.apply(request.first,request.second),b=fresh.apply(request.first,request.second);for(std::size_t i=0;i<n;++i){if(mpz_cmp(a[i].v,b[i].v))throw std::runtime_error("restored state mismatch");Z x,y;auto hx=plan.first_zero(request.first,i,x),hy=fresh.first_zero(request.first,i,y);if(hx!=hy||(hx&&mpz_cmp(x.v,y.v)))throw std::runtime_error("restored zero mismatch");}++query_count;}
        if(original_fir){if(!fir_profiles(fresh))throw std::runtime_error("FIR profile was not derived after cache load");++fir_rebuilt;}
        records_count+=records.size();++cases;
    }
    if(!in.eof()||!query_count||!records_count)throw std::runtime_error("return fixture did not exercise cached requests");
    if(verify_specs&&std::getline(specs,spec_text))throw std::runtime_error("extra return certificates");
    std::cout<<"PASS native return cache records "<<cases<<" words "<<query_count<<" requests "<<records_count<<" records "<<fir_rebuilt<<" FIR profiles rebuilt after load, slots";for(const auto&x:slots)std::cout<<" "<<x.first<<":"<<x.second;std::cout<<"\n";return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<"\n";return 1;}
