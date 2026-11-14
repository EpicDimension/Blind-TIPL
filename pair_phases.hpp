/* Included inside namespace d0, after ResourcePlan and Recipe. */
#ifndef PID_PAIR_PHASES_HPP
#define PID_PAIR_PHASES_HPP
struct PairPhaseNode {
    Z next;
    std::size_t barrier=pending,distance=pending,phase=0;
    std::shared_ptr<Cycle> cycle;
    std::shared_ptr<ResourceOperator> op;
};
struct PairPhase {
    std::string mode;
    Z active;
    std::unordered_map<std::string,PairPhaseNode> nodes;
    std::map<std::string,ResourceCycle> blocks;
};
struct PairPhasePlan {
    std::size_t width=0;
    std::vector<std::pair<std::size_t,std::size_t>> pairs;
    std::vector<std::size_t> resources,lookup,rindex;
    Vector weights,lower_weights;
    bool unary=false;
    std::map<std::pair<std::string,std::string>,std::shared_ptr<PairPhase>> phases;
};
struct PairPhaseRoute {
    std::vector<Z> prefix;
    std::shared_ptr<Cycle> cycle;
    std::size_t phase=0;
    Z terminal;
    bool barrier=false;
};
#endif
