#ifndef PID_L0_CONTROL_HPP
#define PID_L0_CONTROL_HPP
#include "d0.hpp"
#include <array>
#include <map>
#include <set>

namespace d0 { namespace l0 {
using ControlMatrix = std::vector<Vector>;
struct ControlRowLess {bool operator()(const Vector&,const Vector&) const;};
struct ControlLimits {
    std::size_t leaves=128, queries=50000, pairs=256, rows=128;
    std::size_t coefficient_bits=128, cells=65536, work=4000000;
    std::size_t cached_cones=4096, clock_bits=2048, bytes=16u<<20;
};
struct ControlCone {
    std::map<Vector,bool,ControlRowLess> inequalities;
    std::set<Vector,ControlRowLess> equalities;
};
struct ControlDecision {Vector form;bool positive=false;};
struct ControlRegion {
    ControlMatrix matrix;
    ControlCone cone;
    std::set<Vector,ControlRowLess> postwrite;
    std::vector<unsigned char> decisions;
    std::vector<ControlDecision> face_tests;
};
struct ControlClock {
    std::size_t warm=0, period=1;
    Z factor;
    ControlMatrix bases,drifts;
    ControlMatrix seconds;
};
struct ControlPredicate {Vector form;unsigned relation=0;}; /* 0 >=0, 1 >0, 2 ==0 */
struct ControlRecipe {
    std::vector<std::size_t> nodes;
    ControlMatrix matrix;
    std::vector<ControlPredicate> predicates;
    ControlMatrix readers,forms;
    std::vector<ControlClock> clocks;
    std::size_t warm=0,period=0;
    bool admitted=false;
    bool quadratic=false,terminal=false;
    int algebra_a=0,algebra_b=0;
};
struct ControlReport {
    std::string label="DEFERRED",reason;
    std::vector<std::size_t> names;
    std::vector<ControlRegion> regions;
    Vector adjacency;
    std::vector<std::vector<std::size_t>> components,cycles,complex_cycles;
    std::vector<ControlRecipe> recipes;
    std::map<std::string,std::size_t> counters;
    ControlLimits profile;
    std::vector<std::array<std::size_t,3>> histories;
    std::size_t prefix=0;
    unsigned depth=1,stage=0,kind=0;
    bool face=false;
    bool closed()const{return label!="DEFERRED";}
    bool flat()const{return label=="CLOSED_FLAT"||label=="CLOSED_ACYCLIC";}
    bool all_clocks()const;
};
ControlReport classify_control(std::size_t width,const std::vector<pid_row>&,
                               const ControlLimits& = ControlLimits());
ControlReport classify_extended_control(std::size_t width,const std::vector<pid_row>&);
ControlReport classify_next_control(std::size_t width,const std::vector<pid_row>&,
                                    unsigned stage=0,unsigned depth=0);
/* Runtime admission only: a proved nonflat subgraph may stop the search.
   Such a report is DEFERRED, never a purported closed partial graph. */
ControlReport classify_flat_candidate(std::size_t width,const std::vector<pid_row>&,
                                      const ControlLimits& = ControlLimits());
/* Lift a closed nonflat graph. On success recipes use the current original
   policy at each lifted node; cycle node IDs index the returned histories. */
std::vector<std::pair<std::size_t,std::size_t>> refine_control_pairs(ControlReport&,bool extended=false);
bool control_accepts(const ControlCone&,const Vector&);
} }
#endif
