#include "d0.hpp"
#include <chrono>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>

using Clock = std::chrono::steady_clock;
static std::int64_t elapsed(Clock::time_point a, Clock::time_point b) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(b-a).count();
}
static void stats(const d0::Stats& s) {
    std::cout << "{\"compiles\":" << s.compiles << ",\"cook_hits\":" << s.cook_hits
      << ",\"words\":" << s.words << ",\"recipes\":" << s.recipes
      << ",\"word_compiles\":" << s.word_compiles << ",\"symbolic_states\":" << s.symbolic_states
      << ",\"symbolic_advances\":" << s.symbolic_advances << ",\"finite_plans\":" << s.finite_plans
      << ",\"event_searches\":" << s.event_searches << ",\"event_cache_hits\":" << s.event_cache_hits
      << ",\"finite_hits\":" << s.finite_hits << ",\"finite_links\":" << s.finite_links
      << ",\"finite_observations\":" << s.finite_observations << ",\"nodes\":" << s.nodes
      << ",\"matrices\":" << s.matrices << '}';
}
static std::string next(std::istringstream& in) {
    std::string s; if (!(in >> s)) throw std::invalid_argument("missing token"); return s;
}
static std::size_t count(std::istringstream& in) {
    return static_cast<std::size_t>(std::stoull(next(in)));
}
static void run(const std::string& line) {
    std::istringstream in(line);
    const auto op = next(in);
    const d0::Z pid(next(in));
    const auto repetitions = count(in);
    if (!repetitions) throw std::invalid_argument("zero repetitions");
    const pid_limits limits = {{0,0,0,0}, (1u<<PID_DEPTH)|(1u<<PID_DELTAS)};
    if (op == "cook") {
        std::int64_t total=0; std::size_t sink=0;
        for (std::size_t i=0;i<repetitions;++i) {
            d0::Engine engine;
            const auto a=Clock::now(); auto p=engine.cook(pid.v,&limits); const auto b=Clock::now();
            total+=elapsed(a,b); sink+=p.width;
        }
        d0::Engine engine; auto p=engine.cook(pid.v,&limits);
        const auto before=engine.stats(); const auto a=Clock::now();
        for (std::size_t i=0;i<repetitions;++i) {p=engine.cook(pid.v,&limits); sink+=p.width;}
        const auto b=Clock::now();
        std::cout << "{\"cold_cook_ns\":" << static_cast<double>(total)/static_cast<double>(repetitions)
          << ",\"hit_cook_ns\":" << static_cast<double>(elapsed(a,b))/static_cast<double>(repetitions)
          << ",\"repetitions\":" << repetitions << ",\"sink\":" << sink << ",\"before\":";
        stats(before); std::cout << ",\"after\":"; stats(engine.stats()); std::cout << '}';
    } else if (op == "learn") {
        d0::Engine engine; engine.cook(pid.v,&limits);
        std::cout << "{\"after_cook\":";stats(engine.stats());
        const auto a=Clock::now();const auto finite=engine.supply_finite(0,0);const auto b=Clock::now();
        std::cout << ",\"finite_structure_ns\":" << elapsed(a,b) << ",\"finite_source\":"
          << (finite?"true":"false") << ",\"after_structure\":";stats(engine.stats());
        std::cout << ",\"masks\":[";bool first=true;std::string token;
        while (in>>token) {
            const d0::Z mask(token);d0::Z delay;std::size_t pc=0;
            const auto c=Clock::now();const auto found=engine.finite_event(0,mask.v,delay,pc);const auto d=Clock::now();
            if (!first) std::cout << ',';first=false;
            std::cout << "{\"mask\":\"" << token << "\",\"first_event_ns\":" << elapsed(c,d)
              << ",\"event\":";
            if(found) std::cout << '[' << delay.str() << ',' << pc << ']';else std::cout << "null";
            std::cout << ",\"after_first\":";stats(engine.stats());
            const auto e=Clock::now();for(std::size_t i=0;i<repetitions;++i)engine.finite_event(0,mask.v,delay,pc);
            const auto f=Clock::now();
            std::cout << ",\"warm_event_ns\":" << static_cast<double>(elapsed(e,f))/static_cast<double>(repetitions)
              << ",\"after_repeat\":";stats(engine.stats());std::cout << '}';
        }
        std::cout << ']';
        const auto old=engine.stats();engine.cook(pid.v,&limits);
        std::cout << ",\"before_recook\":";stats(old);std::cout << ",\"after_recook\":";stats(engine.stats());
        std::cout << '}';
    } else throw std::invalid_argument("unknown operation");
}
int main() {
    std::cout << std::setprecision(17);std::string line;
    while(std::getline(std::cin,line)) {
        if(line.empty())continue;
        try {run(line);std::cout << '\n';}
        catch(const std::exception& e) {std::cerr<<e.what()<<'\n';return 1;}
    }
}
