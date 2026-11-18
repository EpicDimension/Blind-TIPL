#include "l0_topology.hpp"
#include <iostream>
#include <stdexcept>

namespace {
template<class T> void vector(const std::vector<T>& values) {
    std::cout << '[';
    bool comma = false;
    for (const auto& value : values) {
        if (comma) std::cout << ',';
        std::cout << value;
        comma = true;
    }
    std::cout << ']';
}
void groups(const std::vector<std::vector<std::size_t>>& values) {
    std::cout << '[';
    bool comma = false;
    for (const auto& value : values) {
        if (comma) std::cout << ',';
        vector(value);
        comma = true;
    }
    std::cout << ']';
}
void emit(const d0::l0::Topology& t) {
    std::cout << "{\"width\":" << t.width << ",\"instructions\":" << t.instructions
              << ",\"deltas\":" << t.deltas << ",\"broad\":\"" << t.broad
              << "\",\"d1_banks\":";
    if (t.d1_banks) std::cout << "[\"" << (*t.d1_banks)[0] << "\",\"" << (*t.d1_banks)[1] << "\"]";
    else std::cout << "null";
    std::cout << ",\"ordinary_cycles\":";
    groups(t.ordinary_cycles);
    std::cout << ",\"delta_producer_returns\":";
    vector(t.delta_producer_returns);
    std::cout << ",\"delta_return_groups\":";
    groups(t.delta_return_groups);
    std::cout << ",\"mutable_guards\":";
    vector(t.mutable_guards);
    std::cout << ",\"monotone_guards\":";
    vector(t.monotone_guards);
    std::cout << ",\"immutable_guards\":";
    vector(t.immutable_guards);
    std::cout << ",\"delta_writes\":[";
    bool comma = false;
    for (const auto& item : t.delta_writes) {
        if (comma) std::cout << ',';
        std::cout << '[' << item.first << ',';
        vector(item.second);
        std::cout << ']';
        comma = true;
    }
    std::cout << "],\"meaning\":\"potential producer topology; not a termination or speed certificate\"}\n";
}
}

int main() {
    std::size_t width, count;
    while (std::cin >> width >> count) {
        std::vector<pid_row> rows(count);
        for (auto& row : rows) {
            for (unsigned role = 0; role < 3; ++role) {
                std::cin >> row.size[role];
                if (row.size[role] > 2) return 2;
                for (unsigned i = 0; i < row.size[role]; ++i) std::cin >> row.variable[role][i];
            }
        }
        if (!std::cin) return 2;
        try { emit(d0::l0::describe_topology(width, rows)); }
        catch (const std::invalid_argument&) { std::cout << "{\"invalid\":true}\n"; }
    }
    return 0;
}
