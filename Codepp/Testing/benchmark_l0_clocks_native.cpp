/* BUILD experiment for the exact clock certificate kernel. */
#include "l0_generic.cpp"
#define main allocation_audit_original_main
#include "audit_l0_memory_native.cpp"
#undef main
#include <chrono>
#include <string_view>
using namespace d0::l0;
using d0::Z;using d0::Vector;
Z old_sum_mod(const Z&factor,const Z&count,const Z&m){Z out;if(!nonzero(count)||mpz_cmp_ui(m.v,1)==0)return out;if(!nonzero(factor)){mpz_set_ui(out.v,1);mpz_mod(out.v,out.v,m.v);return out;}if(mpz_cmp_ui(factor.v,1)==0){mpz_mod(out.v,count.v,m.v);return out;}Z power=factor,part(1),acc_power(1),e=count,tmp;mpz_mod(power.v,power.v,m.v);while(nonzero(e)){if(mpz_odd_p(e.v)){mpz_mul(tmp.v,acc_power.v,part.v);mpz_add(out.v,out.v,tmp.v);mpz_mod(out.v,out.v,m.v);mpz_mul(acc_power.v,acc_power.v,power.v);mpz_mod(acc_power.v,acc_power.v,m.v);}mpz_fdiv_q_2exp(e.v,e.v,1);if(!nonzero(e))break;mpz_mul(tmp.v,power.v,part.v);mpz_add(part.v,part.v,tmp.v);mpz_mod(part.v,part.v,m.v);mpz_mul(power.v,power.v,power.v);mpz_mod(power.v,power.v,m.v);}return out;}

int main(int argc, char** argv){
    const bool verify = argc == 2 && std::string_view(argv[1]) == "--verify";
    if(argc > 1 && !verify){
        std::cerr << "usage: benchmark_l0_clocks_native [--verify]\n";
        return 1;
    }
    if(verify) std::cin.tie(nullptr);
    mp_set_memory_functions(allocation_audit::gmp_allocate,allocation_audit::gmp_reallocate,allocation_audit::gmp_release);try{
    std::size_t n,bits,repeats;unsigned simple;
    while(std::cin>>n>>bits>>simple>>repeats){
        if(!n||n>128||simple>5||!repeats)throw std::invalid_argument("invalid clock fixture");Dense matrix(n,Vector(n));Vector reader(n);
        auto read=[](Z&z){std::string value;if(!(std::cin>>value)||mpz_set_str(z.v,value.c_str(),10))throw std::invalid_argument("truncated clock fixture");};
        for(auto&row:matrix)for(auto&z:row)read(z);for(auto&z:reader)read(z);
        std::optional<Clock> result;Region region;Vector warm,output;Z at;
        if(simple>=2){read(at);output.resize(n);if(simple<4){region.matrix=matrix;const auto units=identity(n);for(const auto&unit:units){auto clock=certify_clock(matrix,unit,bits);if(!clock||clock->period!=1)throw std::invalid_argument("group fixture lacks scalar outputs");region.warm=std::max(region.warm,clock->warm);region.outputs.push_back(std::make_shared<Clock>(std::move(*clock)));}warm=reader;for(std::size_t h=0;h<region.warm;++h)warm=matvec(matrix,warm);}}
        const auto cpp=allocation_audit::cpp_live,gmp=allocation_audit::gmp_live;allocation_audit::cpp_peak=cpp;allocation_audit::gmp_peak=gmp;
        const auto start=std::chrono::steady_clock::now();
        for(std::size_t j=0;j<repeats;++j){if(simple<2)result=simple?simple_clock(matrix,reader,bits,true):certify_clock(matrix,reader,bits);else if(simple==2){for(std::size_t i=0;i<n;++i)if(!clock_value(*region.outputs[i],reader,at,output[i]))throw std::runtime_error("old output failed");}else if(simple==3){if(!grouped_clock_outputs(region,reader,warm,at,output))throw std::runtime_error("grouped output failed");}else output[0]=simple==4?old_sum_mod(matrix[0][0],reader[0],at):sum_mod(matrix[0][0],reader[0],at);}
        const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-start).count();
        const auto extra=allocation_audit::cpp_peak-cpp+allocation_audit::gmp_peak-gmp;
        const auto wire=simple<2?wire_clock(result?&*result:nullptr):wire_form(output);const char*digits="0123456789abcdef";std::string hex;hex.reserve(2*wire.size());for(unsigned char b:wire){hex.push_back(digits[b>>4]);hex.push_back(digits[b&15]);}
        if(verify) std::cout << hex << '\n';
        else std::cout<<"{\"ns\":"<<elapsed<<",\"repeats\":"<<repeats<<",\"peak_extra_bytes\":"<<extra<<",\"wire\":\""<<hex<<"\"}\n"<<std::flush;
    }return 0;
}catch(const std::exception&e){std::cerr<<e.what()<<'\n';return 1;}}
