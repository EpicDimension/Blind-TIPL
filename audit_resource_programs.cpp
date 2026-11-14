#include "d0.hpp"
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

using d0::Z;
using d0::Vector;
constexpr std::size_t missing=std::numeric_limits<std::size_t>::max();
const std::vector<std::size_t> horizons={0,1,2,3,7,31,257};
static std::uint64_t rng_state=2026102045ull;
static std::uint64_t next_random(){auto z=(rng_state+=0x9e3779b97f4a7c15ull);z=(z^(z>>30))*0xbf58476d1ce4e5b9ull;z=(z^(z>>27))*0x94d049bb133111ebull;return z^(z>>31);}
static bool same(const Vector& a,const Vector& b){if(a.size()!=b.size())return false;for(std::size_t i=0;i<a.size();++i)if(mpz_cmp(a[i].v,b[i].v))return false;return true;}
static int emit(int kind,const pid_row* row,void* context){if(kind||!row)return 1;static_cast<std::vector<pid_row>*>(context)->push_back(*row);return 0;}

/* This literal pass deliberately uses a copied amount and no production pass,
   mask, matrix, finite-supply, reduction or threshold helpers. */
static void literal(const std::vector<pid_row>& rows,Vector& values){
    for(const auto& row:rows){
        bool enabled=true;
        for(unsigned j=0;j<row.size[1];++j)if(!mpz_sgn(values[row.variable[1][j]].v)){enabled=false;break;}
        if(!enabled)continue;
        Z amount=values[row.variable[0][0]];
        if(row.size[0]==2&&mpz_cmp(values[row.variable[0][1]].v,amount.v)<0)amount=values[row.variable[0][1]];
        for(unsigned j=0;j<row.size[0];++j)mpz_sub(values[row.variable[0][j]].v,values[row.variable[0][j]].v,amount.v);
        for(unsigned j=0;j<row.size[2];++j)mpz_add(values[row.variable[2][j]].v,values[row.variable[2][j]].v,amount.v);
    }
}

struct Oracle{std::vector<Vector> snapshots;std::vector<std::size_t> first;bool repeated=false;};
static Oracle oracle(const std::vector<pid_row>& rows,const Vector& input){
    Oracle result;result.snapshots.resize(horizons.size());result.first.assign(input.size(),missing);
    auto values=input,checkpoint=input;std::size_t power=1,length=0,time=0,at=0;
    for(std::size_t j=0;j<input.size();++j)if(!mpz_sgn(input[j].v))result.first[j]=0;
    result.snapshots[at++]=values;
    while(time<horizons.back()){
        literal(rows,values);++time;++length;
        for(std::size_t j=0;j<values.size();++j)if(result.first[j]==missing&&!mpz_sgn(values[j].v))result.first[j]=time;
        if(at<horizons.size()&&time==horizons[at])result.snapshots[at++]=values;
        if(same(values,checkpoint)){
            result.repeated=true;
            std::vector<std::size_t> residuals;
            std::size_t last=0;
            for(std::size_t i=at;i<horizons.size();++i){auto rest=(horizons[i]-time)%length;residuals.push_back(rest);last=std::max(last,rest);}
            auto cycle=values;
            for(std::size_t rest=0;rest<=last;++rest){
                for(std::size_t i=at;i<horizons.size();++i)if(residuals[i-at]==rest)result.snapshots[i]=cycle;
                if(rest<last)literal(rows,cycle);
            }
            break;
        }
        if(length==power){checkpoint=values;power*=2;length=0;}
    }
    return result;
}

static std::uint64_t fingerprint=14695981039346656037ull;
static bool new_only=false;
static std::vector<unsigned char> census_map;
static std::uint64_t census_start=0;
static void hash_number(std::uint64_t x){for(unsigned i=0;i<8;++i){fingerprint^=(x>>(8*i))&255u;fingerprint*=1099511628211ull;}}
static void hash_z(const Z& z){auto size=mpz_size(z.v);hash_number(static_cast<std::uint64_t>(size));for(std::size_t i=0;i<size;++i)hash_number(static_cast<std::uint64_t>(mpz_getlimbn(z.v,static_cast<mp_size_t>(i))));}
struct Totals{std::uint64_t candidates=0,complete=0,new_families=0,inputs=0,apply=0,zero_hits=0,zero_never=0,zero_unresolved=0,warm=0,map_checks=0;};
static void report(const Totals& s,double seconds,bool final){
    std::cout<<"{\"status\":\""<<(final?"PASS":"RUNNING")<<"\",\"new_only\":"<<(new_only?"true":"false")<<",\"candidates\":"<<s.candidates<<",\"complete\":"<<s.complete<<",\"new_families\":"<<s.new_families<<",\"inputs\":"<<s.inputs<<",\"apply_checks\":"<<s.apply<<",\"first_zero_hits\":"<<s.zero_hits<<",\"certified_never\":"<<s.zero_never<<",\"beyond_257_not_validated\":"<<s.zero_unresolved<<",\"warm_checks\":"<<s.warm<<",\"census_map_checks\":"<<s.map_checks<<",\"result_fnv64\":\""<<fingerprint<<"\",\"seconds\":"<<seconds<<"}"<<std::endl;
}
int main(int argc,char** argv){
    if(argc<4){std::cerr<<"usage: auditor start count samples [progress_interval]\n";return 2;}
    const auto start=std::stoull(argv[1]),count=std::stoull(argv[2]);const auto samples=std::stoull(argv[3]);
    const auto progress=argc>4?std::stoull(argv[4]):16384ull;
    new_only=argc>5&&std::string(argv[5])=="new";
    if(argc>7){std::ifstream stream(argv[6],std::ios::binary);if(!stream)throw std::runtime_error("cannot open census map");census_map.assign(std::istreambuf_iterator<char>(stream),std::istreambuf_iterator<char>());census_start=std::stoull(argv[7]);}
    pid_limits limits={};limits.mask=1u<<PID_DEPTH;limits.value[PID_DEPTH]=0;
    Totals totals;auto begin=std::chrono::steady_clock::now();std::uint64_t current_pid=start;unsigned current_sample=0;std::string stage="start";
    try{
        for(std::uint64_t offset=0;offset<count;++offset){
            current_pid=start+offset;stage="analyze";Z number(std::to_string(current_pid));d0::Engine engine;auto analysis=engine.analyze(number.v,&limits);++totals.candidates;
            if(!census_map.empty()){stage="census classification";if(current_pid<census_start||(current_pid-census_start)/4>=census_map.size())throw std::runtime_error("PID outside reference census map");auto index=current_pid-census_start;auto expected=(census_map[static_cast<std::size_t>(index/4)]>>(2*(index%4)))&3u;unsigned actual=analysis.complete?0u:2u;if(!analysis.complete)for(const auto& part:analysis.components)if(part.supported){actual=1;break;}if(actual!=expected)throw std::runtime_error("coverage classification changed expected="+std::to_string(expected)+" actual="+std::to_string(actual));++totals.map_checks;}
            if(analysis.complete){
                ++totals.complete;bool extended=false;for(const auto& c:analysis.components)if(c.supported&&c.deltas&&!c.nonrenewable&&!c.finitely_replenished)extended=true;if(extended)++totals.new_families;
                if(new_only&&!extended)continue;
                std::vector<pid_row> rows;if(pid_decode(number.v,&limits,emit,&rows)!=PID_OK)throw std::runtime_error("literal decoder failed");
                std::vector<bool> consumed(analysis.width);for(const auto& row:rows)for(unsigned j=0;j<row.size[0];++j)consumed[row.variable[0][j]]=true;
                for(unsigned sample=0;sample<samples;++sample){
                    current_sample=sample;stage="oracle";Vector values(analysis.width);
                    if(sample<3){for(std::size_t j=0;j<values.size();++j){auto x=next_random();mpz_set_ui(values[j].v,static_cast<unsigned long>(sample==1?1+x%7:x%8));if(sample==2&&j==offset%std::max<std::size_t>(1,values.size())){std::uint64_t limbs[2]={next_random(),next_random()};mpz_import(values[j].v,2,-1,sizeof(std::uint64_t),0,0,limbs);mpz_setbit(values[j].v,127);}}}
                    else if(!values.empty()){auto first=offset%values.size();mpz_set_ui(values[first].v,static_cast<unsigned long>(1+next_random()%7));if(sample>=4&&values.size()>1){auto second=(offset/values.size())%values.size();if(second==first)second=(second+1)%values.size();mpz_set_ui(values[second].v,static_cast<unsigned long>(1+next_random()%7));}}
                    auto expected=oracle(rows,values);++totals.inputs;hash_number(current_pid);hash_number(sample);
                    for(std::size_t i=0;i<horizons.size();++i){stage="apply";Z time(static_cast<unsigned long>(horizons[i]));auto actual=engine.apply_analyzed(analysis.id,values,time.v);if(!same(actual,expected.snapshots[i]))throw std::runtime_error("apply mismatch T="+std::to_string(horizons[i]));++totals.apply;hash_number(horizons[i]);for(const auto& value:actual)hash_z(value);}
                    stage="warm";Z warm_time(31ul);auto warm=engine.apply_analyzed(analysis.id,values,warm_time.v);if(!same(warm,expected.snapshots[5]))throw std::runtime_error("warm reuse mismatch");++totals.warm;
                    for(std::size_t variable=0;variable<values.size();++variable){stage="zero variable="+std::to_string(variable);Z first;auto found=engine.first_zero_known(analysis.id,values,variable,first);auto hit=expected.first[variable];if(hit!=missing){if(!found||mpz_cmp_ui(first.v,static_cast<unsigned long>(hit)))throw std::runtime_error("first-zero hit mismatch expected="+std::to_string(hit)+(found?" actual="+first.str():" NEVER"));++totals.zero_hits;}else if(expected.repeated||!consumed[variable]){if(found)throw std::runtime_error("first-zero false hit for certified NEVER");++totals.zero_never;}else{if(found&&mpz_cmp_ui(first.v,257)<=0)throw std::runtime_error("predicted zero within checked horizon");++totals.zero_unresolved;}hash_number(variable);hash_number(found);if(found)hash_z(first);}
                }
            }
            if(progress&&(offset+1)%progress==0)report(totals,std::chrono::duration<double>(std::chrono::steady_clock::now()-begin).count(),false);
        }
        report(totals,std::chrono::duration<double>(std::chrono::steady_clock::now()-begin).count(),true);
    }catch(const std::exception& e){std::cerr<<"{\"status\":\"FAIL\",\"pid\":"<<current_pid<<",\"sample\":"<<current_sample<<",\"stage\":\""<<stage<<"\",\"error\":\""<<e.what()<<"\"}"<<std::endl;return 1;}
    return 0;
}
