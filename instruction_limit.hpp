#ifndef PID_INSTRUCTION_LIMIT_HPP
#define PID_INSTRUCTION_LIMIT_HPP

#include <cstddef>
#include <stdexcept>

namespace d0::instruction_limit {

inline constexpr std::size_t default_max_instructions = 100000;
inline thread_local std::size_t max_instructions = 0;

class Exceeded : public std::length_error {
public:
    Exceeded() : std::length_error("instruction limit exceeded") {}
};

class Scope {
    std::size_t previous;
public:
    explicit Scope(std::size_t limit = default_max_instructions) : previous(max_instructions) {
        max_instructions = limit;
    }
    ~Scope() { max_instructions = previous; }
    Scope(const Scope&) = delete;
    Scope& operator=(const Scope&) = delete;
};

}
#endif
