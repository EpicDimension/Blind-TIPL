#include "l0_topology.hpp"
#include <algorithm>
#include <stdexcept>

namespace d0 { namespace l0 {
namespace {
using Index = std::size_t;
using Graph = std::vector<std::vector<Index>>;

void canonical(Graph& graph) {
    for (auto& row : graph) {
        std::sort(row.begin(), row.end());
        row.erase(std::unique(row.begin(), row.end()), row.end());
    }
}

struct Components {
    std::vector<Index> ids;
    Graph groups, reverse;
};

Components components(const Graph& graph) {
    const auto n = graph.size();
    Components result;
    result.reverse.resize(n);
    for (Index source = 0; source < n; ++source)
        for (auto target : graph[source]) result.reverse[target].push_back(source);
    std::vector<unsigned char> visited(n, 0);
    std::vector<Index> order;
    order.reserve(n);
    std::vector<std::pair<Index, Index>> stack;
    for (Index start = 0; start < n; ++start) {
        if (visited[start]) continue;
        visited[start] = 1;
        stack.emplace_back(start, 0);
        while (!stack.empty()) {
            auto& current = stack.back();
            if (current.second == graph[current.first].size()) {
                order.push_back(current.first);
                stack.pop_back();
                continue;
            }
            auto target = graph[current.first][current.second++];
            if (!visited[target]) {
                visited[target] = 1;
                stack.emplace_back(target, 0);
            }
        }
    }
    std::fill(visited.begin(), visited.end(), 0);
    std::vector<Index> pending;
    for (auto it = order.rbegin(); it != order.rend(); ++it) {
        auto start = *it;
        if (visited[start]) continue;
        std::vector<Index> group;
        pending.push_back(start);
        visited[start] = 1;
        while (!pending.empty()) {
            auto node = pending.back();
            pending.pop_back();
            group.push_back(node);
            for (auto target : result.reverse[node]) {
                if (!visited[target]) {
                    visited[target] = 1;
                    pending.push_back(target);
                }
            }
        }
        std::sort(group.begin(), group.end());
        result.groups.push_back(std::move(group));
    }
    std::sort(result.groups.begin(), result.groups.end());
    result.ids.resize(n);
    for (Index i = 0; i < result.groups.size(); ++i)
        for (auto variable : result.groups[i]) result.ids[variable] = i;
    return result;
}

std::vector<unsigned char> reach(const Graph& graph, std::vector<Index> pending) {
    std::vector<unsigned char> found(graph.size(), 0);
    for (auto node : pending) found[node] = 1;
    for (Index cursor = 0; cursor < pending.size(); ++cursor) {
        for (auto target : graph[pending[cursor]]) {
            if (!found[target]) {
                found[target] = 1;
                pending.push_back(target);
            }
        }
    }
    return found;
}

bool intersects(const std::vector<unsigned char>& left,
                const std::vector<unsigned char>& right) {
    for (Index i = 0; i < left.size(); ++i) if (left[i] && right[i]) return true;
    return false;
}
}

Topology describe_topology(Index width, const std::vector<pid_row>& program) {
    Topology result;
    result.width = width;
    result.instructions = program.size();
    Graph ordinary(width), producer(width);
    std::vector<unsigned char> consumed(width, 0), targets(width, 0), guards(width, 0);
    std::vector<Index> deltas, bank_starts;
    for (Index pc = 0; pc < program.size(); ++pc) {
        const auto& row = program[pc];
        if (!row.size[0] || row.size[0] > 2 || row.size[1] > 2 || row.size[2] > 2)
            throw std::invalid_argument("invalid L0 row arity");
        std::vector<Index> used;
        for (unsigned role = 0; role < 3; ++role) {
            for (unsigned i = 0; i < row.size[role]; ++i) {
                auto variable = static_cast<Index>(row.variable[role][i]);
                if (variable >= width || std::find(used.begin(), used.end(), variable) != used.end())
                    throw std::invalid_argument("invalid L0 row variable");
                used.push_back(variable);
                (role == 0 ? consumed : role == 1 ? guards : targets)[variable] = 1;
            }
        }
        for (unsigned i = 0; i < row.size[0]; ++i) {
            auto source = static_cast<Index>(row.variable[0][i]);
            for (unsigned j = 0; j < row.size[2]; ++j) {
                auto target = static_cast<Index>(row.variable[2][j]);
                producer[source].push_back(target);
                if (row.size[0] == 1) ordinary[source].push_back(target);
            }
        }
        if (row.size[0] == 2) {
            deltas.push_back(pc);
            bank_starts.push_back(static_cast<Index>(row.variable[0][0]));
            bank_starts.push_back(static_cast<Index>(row.variable[0][1]));
            std::vector<Index> writes;
            for (unsigned role : {0U, 2U})
                for (unsigned i = 0; i < row.size[role]; ++i)
                    writes.push_back(static_cast<Index>(row.variable[role][i]));
            std::sort(writes.begin(), writes.end());
            result.delta_writes.emplace_back(pc, std::move(writes));
        }
    }
    canonical(ordinary);
    canonical(producer);
    auto normal = components(ordinary), all = components(producer);
    std::vector<unsigned char> cyclic(width, 0);
    for (const auto& group : normal.groups) {
        if (group.size() > 1 || std::binary_search(ordinary[group[0]].begin(),
                                                  ordinary[group[0]].end(), group[0])) {
            result.ordinary_cycles.push_back(group);
            for (auto variable : group) cyclic[variable] = 1;
        }
    }
    auto ancestors = reach(normal.reverse, bank_starts);
    bool background = intersects(cyclic, ancestors);
    std::vector<std::vector<Index>> delta_groups(all.groups.size());
    for (auto pc : deltas) {
        const auto& row = program[pc];
        bool returned = false;
        for (unsigned i = 0; i < row.size[0]; ++i) {
            auto source = static_cast<Index>(row.variable[0][i]);
            bool bank_return = false;
            for (unsigned j = 0; j < row.size[2]; ++j)
                if (all.ids[source] == all.ids[static_cast<Index>(row.variable[2][j])]) bank_return = true;
            if (bank_return) {
                returned = true;
                auto& group = delta_groups[all.ids[source]];
                if (group.empty() || group.back() != pc) group.push_back(pc);
            }
        }
        if (returned) result.delta_producer_returns.push_back(pc);
    }
    for (auto& group : delta_groups)
        if (!group.empty()) result.delta_return_groups.push_back(std::move(group));
    std::sort(result.delta_return_groups.begin(), result.delta_return_groups.end());
    result.deltas = deltas.size();
    result.broad = deltas.empty() ? "D0" :
        background && !result.delta_producer_returns.empty() ? "background_cycle_and_delta_producer_return" :
        background ? "background_cycle_without_delta_producer_return" :
        !result.delta_producer_returns.empty() ? "delta_producer_return_without_background_cycle" :
        "no_producer_recurrence";
    if (deltas.size() == 1) {
        const auto& row = program[deltas[0]];
        std::vector<Index> starts;
        for (unsigned j = 0; j < row.size[2]; ++j) starts.push_back(static_cast<Index>(row.variable[2][j]));
        auto returned = reach(ordinary, starts);
        std::array<std::string, 2> labels;
        for (unsigned i = 0; i < 2; ++i) {
            auto bank = static_cast<Index>(row.variable[0][i]);
            if (returned[bank]) labels[i] = "R";
            if (intersects(cyclic, reach(normal.reverse, {bank}))) labels[i] += "E";
            if (labels[i].empty()) labels[i] = "N";
        }
        std::sort(labels.begin(), labels.end());
        result.d1_banks = std::move(labels);
    }
    for (Index variable = 0; variable < width; ++variable) {
        if (!guards[variable]) continue;
        if (consumed[variable]) result.mutable_guards.push_back(variable);
        else if (targets[variable]) result.monotone_guards.push_back(variable);
        else result.immutable_guards.push_back(variable);
    }
    return result;
}
} }
