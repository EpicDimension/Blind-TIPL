#ifndef L0_TOPOLOGY_HPP
#define L0_TOPOLOGY_HPP

#include "pid.h"
#include <array>
#include <cstddef>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace d0 { namespace l0 {

// Potential positive production paths. These are descriptive metadata, not
// independent components, actual execution paths, or acceleration certificates.
struct Topology {
    std::size_t width = 0, instructions = 0, deltas = 0;
    std::string broad;
    std::optional<std::array<std::string, 2>> d1_banks;
    std::vector<std::vector<std::size_t>> ordinary_cycles;
    std::vector<std::size_t> delta_producer_returns;
    std::vector<std::vector<std::size_t>> delta_return_groups;
    std::vector<std::size_t> mutable_guards, monotone_guards, immutable_guards;
    std::vector<std::pair<std::size_t, std::vector<std::size_t>>> delta_writes;
};

Topology describe_topology(std::size_t width, const std::vector<pid_row>& program);

} }
#endif
